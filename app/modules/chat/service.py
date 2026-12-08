import logging
import json
import uuid
from typing import Optional
from fastapi import HTTPException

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
)
from app.modules.chat.providers.director import director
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
        summary = request.summary or ""
        attachment_record = None
        analysis_record = None
        message_id = None
        attachment_id = None
        storage_path = None
        if not SupabaseService.is_configured():
            raise HTTPException(503, "Sohbet depolama servisi yapılandırılmamış.")

        # 1. Supabase Giriş Senkronizasyonu
        if SupabaseService.is_configured():
            if chat_id:
                chat_record = await SupabaseService.get_chat(chat_id, user_id=user_id)
                if chat_record:
                    summary = chat_record.get("summary") or ""
                else:
                    raise HTTPException(404, "Sohbet bulunamadı.")
            else:
                # chat_id yoksa yeni sohbet oluştur
                title = message[:50] + ("..." if len(message) > 50 else "")
                new_chat = await SupabaseService.create_chat(title=title, user_id=user_id)
                if not new_chat or not new_chat.get("id"):
                    raise HTTPException(503, "Sohbet kaydı oluşturulamadı.")
                chat_id = str(new_chat["id"])

            # Kullanıcı mesajını Supabase messages tablosuna kaydet
            if chat_id:
                if image_bytes:
                    message_id = str(uuid.uuid4())
                    attachment_id = str(uuid.uuid4())
                    extension = {
                        "image/jpeg": "jpg",
                        "image/png": "png",
                        "image/webp": "webp",
                    }.get(image_mime_type or "", "img")
                    storage_path = f"chats/{chat_id}/{message_id}/{attachment_id}.{extension}"
                    saved = await SupabaseService.save_message(
                        chat_id=chat_id,
                        role="user",
                        content=message,
                        message_id=message_id,
                    )
                    if not saved:
                        raise RuntimeError("Görselli kullanıcı mesajı veritabanına kaydedilemedi.")
                    uploaded = await SupabaseService.upload_chat_image(
                        storage_path=storage_path,
                        data=image_bytes,
                        mime_type=image_mime_type or "application/octet-stream",
                    )
                    if not uploaded:
                        await SupabaseService.delete_message(message_id)
                        raise RuntimeError("Görsel Storage alanına yüklenemedi; analiz başlatılmadı.")
                    attachment_record = await SupabaseService.create_attachment(
                        attachment_id=attachment_id,
                        message_id=message_id,
                        chat_id=chat_id,
                        storage_path=storage_path,
                        mime_type=image_mime_type or "application/octet-stream",
                        file_name=image_file_name or f"image.{extension}",
                        file_size=len(image_bytes),
                    )
                    if not attachment_record:
                        await SupabaseService.delete_chat_image(storage_path)
                        await SupabaseService.delete_message(message_id)
                        raise RuntimeError("Görsel metadata kaydı oluşturulamadı; yükleme geri alındı.")
                else:
                    saved = await SupabaseService.save_message(
                        chat_id=chat_id,
                        role="user",
                        content=message,
                    )
                    if not saved:
                        raise HTTPException(503, "Mesaj kaydedilemedi.")

        # 2. AI Sağlayıcı Havuzu (Yönetmen) Üzerinden Yanıtı Üret
        model_summary = summary
        if chat_id and SupabaseService.is_valid_uuid(chat_id) and SupabaseService.is_configured() and not (image_bytes or request.image_base64 or request.image_url):
            latest_analysis = await SupabaseService.get_latest_visual_analysis(chat_id)
            if latest_analysis:
                context = json.dumps(latest_analysis, ensure_ascii=False)[:2400]
                model_summary = f"{summary}\nÖnceki görselin kayıtlı gözlemleri: {context}"
        try:
            result, metrics = await director.execute_chat(
                message=message,
                summary=model_summary,
                image_base64=request.image_base64,
                image_url=request.image_url,
                image_bytes=image_bytes,
                image_mime_type=image_mime_type,
            )
        except Exception:
            if attachment_record:
                await SupabaseService.delete_attachment(str(attachment_record["id"]))
            if storage_path:
                await SupabaseService.delete_chat_image(storage_path)
            if message_id:
                await SupabaseService.delete_message(message_id)
            raise

        # 3. Supabase Çıkış Senkronizasyonu
        if SupabaseService.is_configured():
            if chat_id:
                if attachment_record:
                    if result.visual_analysis:
                        analysis_record = await SupabaseService.create_attachment_analysis(
                            attachment_id=str(attachment_record["id"]),
                            model=metrics.model,
                            result=result.visual_analysis.model_dump(),
                        )
                    if not analysis_record:
                        await SupabaseService.delete_attachment(str(attachment_record["id"]))
                        await SupabaseService.delete_chat_image(str(storage_path))
                        if message_id:
                            await SupabaseService.delete_message(message_id)
                        raise RuntimeError("Görsel analiz kaydı oluşturulamadı; işlem geri alındı.")

                # Asistan yanıtını messages tablosuna kaydet
                assistant_saved = await SupabaseService.save_message(
                    chat_id=chat_id,
                    role="assistant",
                    content=result.response_text,
                    message_type="message",
                )
                if not assistant_saved:
                    if attachment_record:
                        await SupabaseService.delete_message(str(message_id))
                        await SupabaseService.delete_chat_image(str(storage_path))
                    raise HTTPException(503, "Asistan yanıtı kaydedilemedi.")
                if result.action:
                    action_saved = await SupabaseService.save_message(
                        chat_id=chat_id,
                        role="assistant",
                        content=json.dumps(
                            result.action.model_dump(mode="json"),
                            ensure_ascii=False,
                        ),
                        message_type="action",
                    )
                    if not action_saved:
                        raise HTTPException(503, "Asistan aksiyonu kaydedilemedi.")
                # Sohbet hafızasını (summary) güncelle
                await SupabaseService.update_chat_summary(
                    chat_id=chat_id,
                    summary=result.summary_text,
                )

            # Telemetri ve token metriklerini ai_request_logs tablosuna kaydet
            await SupabaseService.log_ai_request(chat_id=chat_id, metrics=metrics)

        attachments = []
        if attachment_record:
            attachment_payload = dict(attachment_record)
            attachment_payload["type"] = "image"
            attachment_payload["url"] = await SupabaseService.create_signed_image_url(
                attachment_payload["storage_path"]
            )
            attachment_payload["analysis"] = analysis_record
            attachments.append(AttachmentItem(**attachment_payload))

        return ChatMessageResponse(
            success=True,
            response=result.response_text,
            summary=result.summary_text,
            action=result.action,
            metrics=metrics,
            chat_id=chat_id,
            attachments=attachments,
        )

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
