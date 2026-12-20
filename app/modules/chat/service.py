import logging
import json
import uuid
from typing import Optional
from fastapi import HTTPException
from pydantic import ValidationError

from app.modules.chat.schemas import (
    ChatMessageRequest,
    ChatMessageResponse,
    ProviderPoolStatusResponse,
    ChatItem,
    ChatListResponse,
    ChatMessageItem,
    ChatMessagesResponse,
    ChatDeleteResponse,
    AttachmentItem,
    CaseStrengthAction,
    ChatAttachmentAnalysis,
    ChatAttachmentItem,
    ChatAttachmentsResponse,
)
from app.modules.chat.providers.director import director
from app.modules.chat.providers.base import ChatProvidersUnavailable
from app.modules.chat.supabase_service import SupabaseService

logger = logging.getLogger("chat_service")


class ChatService:
    @classmethod
    async def handle_message(
        cls,
        request: ChatMessageRequest,
        *,
        user_id: str,
        image_bytes: Optional[bytes] = None,
        image_mime_type: Optional[str] = None,
        image_file_name: Optional[str] = None,
    ) -> ChatMessageResponse:
        """Kullanıcı mesajını alır, Supabase ile senkronize eder ve AI yanıtını üretir."""
        message = request.message.strip()
        chat_id = request.chat_id
        new_chat = chat_id is None
        summary = request.summary or ""
        if not SupabaseService.is_configured():
            raise HTTPException(503, "Sohbet depolama servisi yapılandırılmamış.")

        if chat_id:
            chat_record = await SupabaseService.get_chat(chat_id, user_id=user_id)
            if not chat_record:
                raise HTTPException(404, "Sohbet bulunamadı.")
            summary = chat_record.get("summary") or ""

        message_id = str(uuid.uuid4())
        attachment_id = str(uuid.uuid4()) if image_bytes else None
        model_summary = summary
        if SupabaseService.is_valid_uuid(chat_id):
            image_context = await SupabaseService.get_chat_image_context(chat_id)
            if image_bytes and attachment_id:
                image_context.append({
                    "attachment_id": attachment_id,
                    "created_at": None,
                    "analysis": None,
                    "source": "current_upload",
                })
            if image_context:
                context = json.dumps(image_context, ensure_ascii=False)
                model_summary = f"{summary}\nGörsel kanıt bağlamı:\n{context}"
        elif image_bytes and attachment_id:
            image_context = [{
                "attachment_id": attachment_id,
                "created_at": None,
                "analysis": None,
                "source": "current_upload",
            }]
            context = json.dumps(image_context, ensure_ascii=False)
            model_summary = f"{summary}\nGörsel kanıt bağlamı:\n{context}"
        result, metrics = await director.execute_chat(
            message=message,
            summary=model_summary,
            image_base64=request.image_base64,
            image_url=request.image_url,
            image_bytes=image_bytes,
            image_mime_type=image_mime_type,
            generate_title=new_chat,
        )
        if metrics.status != "success" or not result.response_text.strip():
            raise ChatProvidersUnavailable(metrics.model_copy(update={
                "status": "failed",
                "error_type": metrics.error_type or "empty_provider_response",
            }))
        if image_bytes and not result.visual_analysis:
            raise RuntimeError("Görsel analiz kaydı oluşturulamadı.")

        title = None
        if new_chat:
            title = result.title or (message[:50] + ("..." if len(message) > 50 else ""))
            chat_record = await SupabaseService.create_chat(title=title, user_id=user_id)
            if not chat_record or not chat_record.get("id"):
                raise HTTPException(503, "Sohbet kaydı oluşturulamadı.")
            chat_id = str(chat_record["id"])

        messages = [
            {"id": message_id, "role": "user", "content": message, "type": "message"},
            {"id": str(uuid.uuid4()), "role": "assistant", "content": result.response_text, "type": "message"},
        ]
        for action in result.actions:
            messages.append({
                "id": str(uuid.uuid4()),
                "role": "assistant",
                "content": json.dumps(action.model_dump(mode="json"), ensure_ascii=False),
                "type": "action",
            })

        attachments = []
        storage_path = None
        message_write_attempted = False
        try:
            if image_bytes:
                mime_type = image_mime_type or "application/octet-stream"
                extension = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}.get(mime_type, "img")
                storage_path = f"chats/{chat_id}/{message_id}/{attachment_id}.{extension}"
                uploaded = await SupabaseService.upload_chat_image(
                    storage_path=storage_path,
                    data=image_bytes,
                    mime_type=mime_type,
                )
                if not uploaded:
                    raise RuntimeError("Görsel depolama alanına yüklenemedi.")

            message_write_attempted = True
            if not await SupabaseService.save_messages(chat_id, messages):
                raise HTTPException(503, "Sohbet mesajları kaydedilemedi.")

            if storage_path:
                attachment_record = await SupabaseService.create_attachment(
                    attachment_id=attachment_id,
                    message_id=message_id,
                    chat_id=chat_id,
                    storage_path=storage_path,
                    mime_type=mime_type,
                    file_name=image_file_name or f"image.{extension}",
                    file_size=len(image_bytes),
                )
                if not attachment_record:
                    raise RuntimeError("Görsel metadata kaydı oluşturulamadı.")
                analysis_record = await SupabaseService.create_attachment_analysis(
                    attachment_id=str(attachment_record["id"]),
                    model=metrics.model,
                    result=result.visual_analysis.model_dump(),
                )
                if not analysis_record:
                    raise RuntimeError("Görsel analiz kaydı oluşturulamadı.")
                attachments.append(AttachmentItem(**{
                    **attachment_record,
                    "type": "image",
                    "url": await SupabaseService.create_signed_image_url(storage_path),
                    "analysis": analysis_record,
                }))

            hydrated_actions = []
            for action in result.actions:
                action_data = action.model_dump(mode="json")
                if action.type == "case_strength":
                    action_data = await SupabaseService.hydrate_action_references(
                        chat_id,
                        action_data,
                    )
                    action = CaseStrengthAction.model_validate(action_data)
                hydrated_actions.append(action)

            response = ChatMessageResponse(
                success=True,
                response=result.response_text,
                summary=result.summary_text,
                actions=hydrated_actions,
                metrics=metrics,
                chat_id=chat_id,
                title=title,
                attachments=attachments,
            )
        except Exception:
            if new_chat:
                await SupabaseService.delete_chat(chat_id, user_id=user_id)
            elif message_write_attempted:
                await SupabaseService.delete_messages([row["id"] for row in messages])
            if storage_path:
                await SupabaseService.delete_chat_image(storage_path)
            raise

        await SupabaseService.update_chat_summary(chat_id=chat_id, summary=result.summary_text)
        await SupabaseService.log_ai_request(chat_id=chat_id, metrics=metrics)
        return response

    @classmethod
    def get_providers_status(cls) -> ProviderPoolStatusResponse:
        """Aktif sağlayıcı havuzlarının durumunu döner."""
        director.reload_keys_from_settings()
        statuses = director.get_provider_status()
        
        active_p = "none"
        for s in statuses:
            if s.is_available:
                active_p = s.provider
                break

        return ProviderPoolStatusResponse(
            active_provider=active_p,
            providers=statuses,
        )

    @classmethod
    async def list_chats(
        cls,
        user_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> ChatListResponse:
        """Yalnızca doğrulanmış kullanıcının sohbetlerini listeler."""
        raw_chats = await SupabaseService.list_chats(user_id=user_id, limit=limit, offset=offset)
        items = [ChatItem(**row) for row in raw_chats]
        return ChatListResponse(success=True, count=len(items), chats=items)

    @classmethod
    async def get_chat_messages(cls, chat_id: str, *, user_id: str) -> Optional[ChatMessagesResponse]:
        """Sohbet varsa mesajlarını sıra numarasıyla döner; sohbet yoksa None döner."""
        chat = await SupabaseService.get_chat(chat_id, user_id=user_id)
        if not chat:
            return None
        raw_messages = await SupabaseService.get_chat_messages(chat_id)
        items = [ChatMessageItem(**row) for row in raw_messages]
        return ChatMessagesResponse(success=True, chat_id=chat_id, count=len(items), messages=items)

    @classmethod
    async def list_chat_attachments(cls, chat_id: str, *, user_id: str) -> ChatAttachmentsResponse:
        if not await SupabaseService.get_chat(chat_id, user_id=user_id):
            raise HTTPException(404, "Sohbet bulunamadı.")
        rows = await SupabaseService.get_chat_attachments(chat_id, strict=True)
        items = []
        for row in rows:
            analysis = None
            if row.get("analysis"):
                try:
                    analysis = ChatAttachmentAnalysis.model_validate(row["analysis"])
                except ValidationError:
                    logger.warning("Görsel analiz biçimi geçersiz. Ek kimliği %s", row.get("id"))
            items.append(ChatAttachmentItem.model_validate({**row, "analysis": analysis}))
        return ChatAttachmentsResponse(chat_id=chat_id, count=len(items), attachments=items)

    @classmethod
    async def delete_chat(cls, chat_id: str, *, user_id: str) -> Optional[ChatDeleteResponse]:
        """Belirtilen sohbeti ve bağlı mesajları siler; bulunamazsa None döner."""
        deleted = await SupabaseService.delete_chat(chat_id, user_id=user_id)
        if not deleted:
            return None
        return ChatDeleteResponse(
            success=True,
            message="Sohbet ve ilişkili mesajlar başarıyla silindi.",
            chat_id=chat_id,
        )
