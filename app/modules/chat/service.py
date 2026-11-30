import logging
from typing import Optional

from app.modules.chat.schemas import (
    ChatMessageRequest,
    ChatMessageResponse,
    ProviderPoolStatusResponse,
)
from app.modules.chat.providers.director import director
from app.modules.chat.supabase_service import SupabaseService

logger = logging.getLogger("chat_service")


class ChatService:
    @classmethod
    async def handle_message(cls, request: ChatMessageRequest) -> ChatMessageResponse:
        """Kullanıcı mesajını alır, Supabase ile senkronize eder ve AI yanıtını üretir."""
        message = request.message.strip()
        summary = (request.summary or "").strip()
        chat_id = request.chat_id

        # 1. Supabase Giriş Senkronizasyonu
        if SupabaseService.is_configured():
            if chat_id:
                # chat_id varsa ve summary boşsa Supabase'deki güncel hafızayı çek
                chat_record = await SupabaseService.get_chat(chat_id)
                if chat_record and not summary:
                    summary = chat_record.get("summary", "")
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
