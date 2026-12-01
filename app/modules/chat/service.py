import logging
from typing import Optional

from app.modules.chat.schemas import (
    ChatMessageRequest,
    ChatMessageResponse,
    ProviderPoolStatusResponse,
    ChatItem,
    ChatListResponse,
    ChatMessageItem,
    ChatMessagesResponse,
    ChatDeleteResponse,
)
from app.modules.chat.providers.director import director
from app.modules.chat.supabase_service import SupabaseService

logger = logging.getLogger("chat_service")


class ChatService:
    @classmethod
    async def handle_message(cls, request: ChatMessageRequest) -> ChatMessageResponse:
        """Kullanıcı mesajını alır, Supabase ile senkronize eder ve AI yanıtını üretir."""
        message = request.message.strip()
        chat_id = request.chat_id
        summary = ""

        # 1. Supabase Giriş Senkronizasyonu
        if SupabaseService.is_configured():
            if chat_id:
                chat_record = await SupabaseService.get_chat(chat_id)
                if chat_record:
                    summary = chat_record.get("summary") or ""
            else:
                # chat_id yoksa yeni sohbet oluştur
                title = message[:50] + ("..." if len(message) > 50 else "")
                new_chat = await SupabaseService.create_chat(title=title)
                if new_chat:
                    chat_id = str(new_chat.get("id"))

            # Kullanıcı mesajını Supabase messages tablosuna kaydet
            if chat_id:
                await SupabaseService.save_message(
                    chat_id=chat_id,
                    role="user",
                    content=message,
                )

        # 2. AI Sağlayıcı Havuzu (Yönetmen) Üzerinden Yanıtı Üret
        result, metrics = await director.execute_chat(
            message=message,
            summary=summary,
            image_base64=request.image_base64,
            image_url=request.image_url,
        )

        # 3. Supabase Çıkış Senkronizasyonu
        if SupabaseService.is_configured():
            if chat_id:
                # Asistan yanıtını messages tablosuna kaydet
                await SupabaseService.save_message(
                    chat_id=chat_id,
                    role="assistant",
                    content=result.response_text,
                )
                # Sohbet hafızasını (summary) güncelle
                await SupabaseService.update_chat_summary(
                    chat_id=chat_id,
                    summary=result.summary_text,
                )

            # Telemetri ve token metriklerini ai_request_logs tablosuna kaydet
            await SupabaseService.log_ai_request(chat_id=chat_id, metrics=metrics)

        return ChatMessageResponse(
            success=True,
            response=result.response_text,
            summary=result.summary_text,
            metrics=metrics,
            chat_id=chat_id,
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
        user_id: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> ChatListResponse:
        """Tüm sohbetleri (isteğe bağlı olarak user_id'ye göre) listeler."""
        raw_chats = await SupabaseService.list_chats(user_id=user_id, limit=limit, offset=offset)
        items = [ChatItem(**row) for row in raw_chats]
        return ChatListResponse(success=True, count=len(items), chats=items)

    @classmethod
    async def get_chat_messages(cls, chat_id: str) -> Optional[ChatMessagesResponse]:
        """Sohbet varsa mesajlarını sıra numarasıyla döner; sohbet yoksa None döner."""
        chat = await SupabaseService.get_chat(chat_id)
        if not chat:
            return None
        raw_messages = await SupabaseService.get_chat_messages(chat_id)
        items = [ChatMessageItem(**row) for row in raw_messages]
        return ChatMessagesResponse(success=True, chat_id=chat_id, count=len(items), messages=items)

    @classmethod
    async def delete_chat(cls, chat_id: str) -> Optional[ChatDeleteResponse]:
        """Belirtilen sohbeti ve bağlı mesajları siler; bulunamazsa None döner."""
        deleted = await SupabaseService.delete_chat(chat_id)
        if not deleted:
            return None
        return ChatDeleteResponse(
            success=True,
            message="Sohbet ve ilişkili mesajlar başarıyla silindi.",
            chat_id=chat_id,
        )
