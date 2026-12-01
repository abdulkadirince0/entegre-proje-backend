import logging
import uuid
import httpx
from typing import Optional, Dict, Any, List

from app.core.config import settings
from app.modules.chat.schemas import AIExecutionMetrics

logger = logging.getLogger("supabase_service")


class SupabaseService:
    """Supabase PostgREST REST API istemcisi.
    
    chats, messages ve ai_request_logs tablolarıyla asenkron ve güvenli
    şekilde doğrudan haberleşir.
    """

    @classmethod
    def is_configured(cls) -> bool:
        """Supabase URL ve Key ayarlarının tanımlı olup olmadığını kontrol eder."""
        return bool(settings.SUPABASE_URL and settings.SUPABASE_KEY)

    @staticmethod
    def is_valid_uuid(value: Optional[str]) -> bool:
        """Verilen string'in geçerli bir UUID olup olmadığını kontrol eder."""
        if not value:
            return False
        try:
            uuid.UUID(str(value))
            return True
        except ValueError:
            return False

    @classmethod
    def _get_headers(cls) -> Dict[str, str]:
        key = settings.SUPABASE_KEY
        return {
            "apikey": key,
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Prefer": "return=representation",
        }

    @classmethod
    def _clean_base_url(cls) -> str:
        url = settings.SUPABASE_URL.rstrip("/")
        if not url.endswith("/rest/v1"):
            url = f"{url}/rest/v1"
        return url

    @classmethod
    async def get_chat(cls, chat_id: str) -> Optional[Dict[str, Any]]:
        """Sohbeti ID'ye göre getirir (Güncel summary'yi almak için)."""
        if not cls.is_configured() or not cls.is_valid_uuid(chat_id):
            return None

        url = f"{cls._clean_base_url()}/chats?id=eq.{chat_id}&select=*"
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.get(url, headers=cls._get_headers())
                if res.status_code == 200:
                    records = res.json()
                    if records and len(records) > 0:
                        return records[0]
                else:
                    logger.warning(f"Supabase get_chat hatası: {res.status_code} - {res.text}")
        except Exception as e:
            logger.error(f"Supabase get_chat bağlantı hatası: {str(e)}")
        return None

    @classmethod
    async def create_chat(cls, title: Optional[str] = None, user_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Yeni bir sohbet kaydı oluşturur ve oluşturulan kaydı döner."""
        if not cls.is_configured():
            return None

        url = f"{cls._clean_base_url()}/chats"
        payload = {
            "title": (title or "Yeni Danışma")[:100],
            "summary": "",
        }
        if user_id:
            payload["user_id"] = user_id

        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.post(url, json=payload, headers=cls._get_headers())
                if res.status_code in (200, 201):
                    records = res.json()
                    if records and len(records) > 0:
                        return records[0]
                else:
                    logger.warning(f"Supabase create_chat hatası: {res.status_code} - {res.text}")
        except Exception as e:
            logger.error(f"Supabase create_chat bağlantı hatası: {str(e)}")
        return None

    @classmethod
    async def update_chat_summary(cls, chat_id: str, summary: str) -> bool:
        """Sohbetin summary (hafıza) alanını ve updated_at zamanını günceller."""
        if not cls.is_configured() or not chat_id:
            return False

        url = f"{cls._clean_base_url()}/chats?id=eq.{chat_id}"
        payload = {
            "summary": summary,
        }
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.patch(url, json=payload, headers=cls._get_headers())
                if res.status_code in (200, 204):
                    return True
                else:
                    logger.warning(f"Supabase update_chat_summary hatası: {res.status_code} - {res.text}")
        except Exception as e:
            logger.error(f"Supabase update_chat_summary bağlantı hatası: {str(e)}")
        return False

    @classmethod
    async def get_next_sequence(cls, chat_id: str) -> int:
        """İlgili sohbet için bir sonraki mesaj sıra numarasını (1'den başlayarak) döner."""
        if not cls.is_configured() or not chat_id:
            return 1

        url = (
            f"{cls._clean_base_url()}/messages"
            f"?chat_id=eq.{chat_id}&select=sequence&order=sequence.desc&limit=1"
        )
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.get(url, headers=cls._get_headers())
                if res.status_code == 200:
                    records = res.json()
                    if records and records[0].get("sequence") is not None:
                        return int(records[0]["sequence"]) + 1
                    return 1
        except Exception as e:
            logger.error(f"Supabase get_next_sequence bağlantı hatası: {str(e)}")
        return 1

    @classmethod
    async def save_message(cls, chat_id: str, role: str, content: str) -> bool:
        """Kullanıcı veya asistan mesajını sohbete özel sıra numarasıyla kaydeder."""
        if not cls.is_configured() or not chat_id:
            return False

        next_sequence = await cls.get_next_sequence(chat_id)
        url = f"{cls._clean_base_url()}/messages"
        payload = {
            "chat_id": chat_id,
            "role": role,
            "content": content,
            "sequence": next_sequence,
        }
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.post(url, json=payload, headers=cls._get_headers())
                if res.status_code in (200, 201, 204):
                    return True
                else:
                    logger.warning(f"Supabase save_message hatası: {res.status_code} - {res.text}")
        except Exception as e:
            logger.error(f"Supabase save_message bağlantı hatası: {str(e)}")
        return False

    @classmethod
    async def log_ai_request(cls, chat_id: Optional[str], metrics: AIExecutionMetrics) -> bool:
        """Her AI çağrısının telemetri ve hata verisini ai_request_logs tablosuna kaydeder."""
        if not cls.is_configured():
            return False

        url = f"{cls._clean_base_url()}/ai_request_logs"
        payload = {
            "chat_id": chat_id,
            "provider": metrics.provider,
            "model": metrics.model,
            "input_tokens": metrics.input_tokens,
            "output_tokens": metrics.output_tokens,
            "total_tokens": metrics.total_tokens,
            "latency_ms": metrics.latency_ms,
            "status": metrics.status,
            "error_type": metrics.error_type,
            "attempts_count": metrics.attempts_count,
        }
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.post(url, json=payload, headers=cls._get_headers())
                if res.status_code in (200, 201, 204):
                    return True
                else:
                    logger.warning(f"Supabase log_ai_request hatası: {res.status_code} - {res.text}")
        except Exception as e:
            logger.error(f"Supabase log_ai_request bağlantı hatası: {str(e)}")
        return False

    @classmethod
    async def list_chats(
        cls,
        user_id: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """Supabase chats tablosundaki sohbetleri güncellenme sırasına göre listeler."""
        if not cls.is_configured():
            return []

        url = f"{cls._clean_base_url()}/chats?select=*&order=updated_at.desc&limit={limit}&offset={offset}"
        if user_id:
            url += f"&user_id=eq.{user_id}"

        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.get(url, headers=cls._get_headers())
                if res.status_code == 200:
                    return res.json()
                logger.warning(f"Supabase list_chats hatası: {res.status_code} - {res.text}")
        except Exception as e:
            logger.error(f"Supabase list_chats bağlantı hatası: {str(e)}")
        return []

    @classmethod
    async def get_chat_messages(cls, chat_id: str) -> List[Dict[str, Any]]:
        """Belirli bir chat_id'ye ait mesajları sequence sırasına göre getirir."""
        if not cls.is_configured() or not cls.is_valid_uuid(chat_id):
            return []

        url = f"{cls._clean_base_url()}/messages?chat_id=eq.{chat_id}&select=*&order=sequence.asc"
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.get(url, headers=cls._get_headers())
                if res.status_code == 200:
                    return res.json()
                logger.warning(f"Supabase get_chat_messages hatası: {res.status_code} - {res.text}")
        except Exception as e:
            logger.error(f"Supabase get_chat_messages bağlantı hatası: {str(e)}")
        return []

    @classmethod
    async def delete_chat(cls, chat_id: str) -> bool:
        """Belirli bir chat_id kaydını siler (ON DELETE CASCADE ile mesajlar da silinir)."""
        if not cls.is_configured() or not cls.is_valid_uuid(chat_id):
            return False

        url = f"{cls._clean_base_url()}/chats?id=eq.{chat_id}"
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.delete(url, headers=cls._get_headers())
                if res.status_code in (200, 204):
                    if res.status_code == 200:
                        deleted = res.json()
                        return len(deleted) > 0
                    return True
                logger.warning(f"Supabase delete_chat hatası: {res.status_code} - {res.text}")
        except Exception as e:
            logger.error(f"Supabase delete_chat bağlantı hatası: {str(e)}")
        return False
