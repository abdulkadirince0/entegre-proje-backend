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
    ChatAttachmentAnalysis,
    ChatAttachmentItem,
    ChatAttachmentsResponse,
    attachment_name,
)
from app.modules.chat.providers.director import director
from app.modules.chat.providers.base import ChatProvidersUnavailable, DRAFT_OFFERS, draft_requested, image_reference_formatter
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
        user_summary = ""
        image_context = []
        if not SupabaseService.is_configured():
            raise HTTPException(503, "Sohbet depolama servisi yapılandırılmamış.")

        if chat_id:
            chat_record = await SupabaseService.get_chat(chat_id, user_id=user_id)
            if not chat_record:
                raise HTTPException(404, "Sohbet bulunamadı.")
            summary = chat_record.get("assistant_summary")
            if summary is None:
                summary = chat_record.get("summary") or ""
            user_summary = chat_record.get("user_summary") or ""

        message_id = str(uuid.uuid4())
        attachment_id = str(uuid.uuid4()) if image_bytes else None
        model_summary = summary
        if SupabaseService.is_valid_uuid(chat_id):
            image_context = await SupabaseService.get_chat_image_context(chat_id)
        if attachment_id:
            image_context.append({
                "attachment_id": attachment_id,
                "name": attachment_name(attachment_id),
                "created_at": None,
                "analysis": None,
                "source": "current_upload",
            })
        if image_context:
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
            user_summary=user_summary,
        )
        format_references = image_reference_formatter(image_context)
        result.response_text = format_references(result.response_text)
        result.user_summary = format_references(result.user_summary)
        if result.summary_text == model_summary:
            result.summary_text = summary
        if metrics.status != "success" or not result.response_text.strip():
            raise ChatProvidersUnavailable(metrics.model_copy(update={
                "status": "failed",
                "error_type": metrics.error_type or "empty_provider_response",
            }))
        if image_bytes and not result.visual_analysis:
            raise RuntimeError("Görsel analiz kaydı oluşturulamadı.")

        for action in result.actions:
            if action.type in DRAFT_OFFERS and not draft_requested(message, action.type, summary if chat_id else ""):
                result.actions = [item for item in result.actions if item.type != action.type]
                result.response_text = DRAFT_OFFERS[action.type]
                result.user_summary = user_summary
                result.summary_text = summary
                break
        offer_lines = {f"Bekleyen soru: {offer}" for offer in DRAFT_OFFERS.values()}
        result.summary_text = "\n".join(line for line in result.summary_text.splitlines() if line not in offer_lines)
        for question in DRAFT_OFFERS.values():
            if result.response_text.endswith(question):
                result.summary_text = f"{result.summary_text}\nBekleyen soru: {question}".strip()
                if question not in result.user_summary:
                    result.user_summary = f"{result.user_summary}\n- {question}".strip()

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
                "content": json.dumps(format_references(action.model_dump(mode="json")), ensure_ascii=False),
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
                action_data = format_references(action.model_dump(mode="json"))
                if action.type == "case_strength":
                    action_data = await SupabaseService.hydrate_action_references(
                        chat_id,
                        action_data,
                    )
                action = type(action).model_validate(action_data)
                hydrated_actions.append(action)

            response = ChatMessageResponse(
                success=True,
                response=result.response_text,
                summary=result.user_summary,
                user_summary=result.user_summary,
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

        await SupabaseService.update_chat_summary(
            chat_id=chat_id, summary=result.summary_text, user_summary=result.user_summary,
        )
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
        items = [
            ChatItem(**{**row, "summary": row.get("user_summary") or "", "user_summary": row.get("user_summary") or ""})
            for row in raw_chats
        ]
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
