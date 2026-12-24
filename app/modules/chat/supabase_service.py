import json
import logging
import uuid
import httpx
from fastapi import HTTPException
from urllib.parse import quote
from typing import Optional, Dict, Any, List

from app.core.config import settings
from app.modules.chat.providers.base import image_reference_formatter, petition_intro
from app.modules.chat.schemas import AIExecutionMetrics, PetitionDraftAction, attachment_name
from pydantic import ValidationError

logger = logging.getLogger("supabase_service")


def _missing_chat_column(response: httpx.Response) -> bool:
    return response.status_code == 400 and response.json().get("code") in ("PGRST204", "42703")


def _read_chat_memory(row: Dict[str, Any]) -> Dict[str, Any]:
    """Geçiş tamamlanana kadar önceki şemadaki özel bağlamı da okuyabil."""
    if "model_summary" in row:
        return row
    legacy = row.get("summary") or ""
    if isinstance(legacy, str) and legacy.startswith('{"chat_memory_v1":'):
        try:
            memory = json.loads(legacy)["chat_memory_v1"]
            if isinstance(memory.get("assistant_summary"), str) and isinstance(memory.get("user_summary"), str):
                return {**row, "model_summary": memory["assistant_summary"], "user_summary": memory["user_summary"]}
        except (ValueError, AttributeError, KeyError):
            pass
    return {**row, "model_summary": row.get("assistant_summary") or legacy}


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
    def _project_base_url(cls) -> str:
        return settings.SUPABASE_URL.rstrip("/").removesuffix("/rest/v1")

    @classmethod
    async def get_chat(cls, chat_id: str, *, user_id: str) -> Optional[Dict[str, Any]]:
        """Sohbeti ID'ye göre getirir (Güncel sohbet hafızasını almak için)."""
        if not cls.is_configured() or not cls.is_valid_uuid(chat_id) or not cls.is_valid_uuid(user_id):
            return None

        url = f"{cls._clean_base_url()}/chats?id=eq.{chat_id}&user_id=eq.{user_id}&select=*"
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.get(url, headers=cls._get_headers())
                if res.status_code == 200:
                    records = res.json()
                    if records and len(records) > 0:
                        return _read_chat_memory(records[0])
                else:
                    logger.warning(f"Supabase get_chat hatası: {res.status_code} - {res.text}")
        except Exception as e:
            logger.error(f"Supabase get_chat bağlantı hatası: {str(e)}")
        return None

    @classmethod
    async def create_chat(cls, *, user_id: str, title: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Yeni bir sohbet kaydı oluşturur ve oluşturulan kaydı döner."""
        if not cls.is_configured() or not cls.is_valid_uuid(user_id):
            return None

        url = f"{cls._clean_base_url()}/chats"
        payload = {
            "title": (title or "Yeni Danışma")[:100],
            "model_summary": "",
            "user_summary": "",
        }
        payload["user_id"] = user_id

        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.post(url, json=payload, headers=cls._get_headers())
                if _missing_chat_column(res):
                    res = await client.post(
                        url, json={"title": payload["title"], "user_id": user_id}, headers=cls._get_headers(),
                    )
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
    async def update_chat_summary(cls, chat_id: str, model_summary: str, user_summary: str) -> bool:
        """İki özeti aynı Supabase isteğinde birlikte günceller."""
        if not cls.is_configured() or not chat_id:
            return False

        url = f"{cls._clean_base_url()}/chats?id=eq.{chat_id}"
        payload = {
            "model_summary": model_summary,
            "user_summary": user_summary,
        }
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.patch(url, json=payload, headers=cls._get_headers())
                if _missing_chat_column(res):
                    legacy = {"assistant_summary": model_summary, "user_summary": user_summary}
                    res = await client.patch(url, json=legacy, headers=cls._get_headers())
                    if _missing_chat_column(res):
                        res = await client.patch(
                            url, json={"summary": json.dumps({"chat_memory_v1": legacy}, ensure_ascii=False)},
                            headers=cls._get_headers(),
                        )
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
    async def save_messages(cls, chat_id: str, messages: List[Dict[str, str]]) -> bool:
        """Bir sohbet turunun mesajlarını tek veritabanı işlemiyle kaydeder."""
        if not cls.is_configured() or not chat_id:
            return False

        next_sequence = await cls.get_next_sequence(chat_id)
        url = f"{cls._clean_base_url()}/messages"
        payload = [
            {**message, "chat_id": chat_id, "sequence": next_sequence + index}
            for index, message in enumerate(messages)
        ]
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.post(url, json=payload, headers=cls._get_headers())
                if res.status_code in (200, 201, 204):
                    return True
                else:
                    logger.warning("Supabase mesaj kaydı başarısız: HTTP %s", res.status_code)
        except Exception as e:
            logger.error(f"Supabase mesaj kaydı bağlantı hatası: {e}")
        return False

    @classmethod
    async def upload_chat_image(cls, storage_path: str, data: bytes, mime_type: str) -> bool:
        """Doğrulanmış görsel baytlarını özel chat-images bucket'ına yükler."""
        if not cls.is_configured():
            return False
        bucket = quote(settings.CHAT_IMAGE_BUCKET, safe="")
        encoded_path = quote(storage_path, safe="/")
        url = f"{cls._project_base_url()}/storage/v1/object/{bucket}/{encoded_path}"
        headers = cls._get_headers()
        headers["Content-Type"] = mime_type
        headers["x-upsert"] = "false"
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                res = await client.post(url, content=data, headers=headers)
            if res.status_code in (200, 201):
                return True
            logger.warning(f"Supabase Storage upload hatası: {res.status_code} - {res.text}")
        except Exception as exc:
            logger.error(f"Supabase Storage bağlantı hatası: {exc}")
        return False

    @classmethod
    async def delete_chat_image(cls, storage_path: str) -> bool:
        if not cls.is_configured():
            return False
        bucket = quote(settings.CHAT_IMAGE_BUCKET, safe="")
        url = f"{cls._project_base_url()}/storage/v1/object/{bucket}"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                res = await client.request(
                    "DELETE",
                    url,
                    json={"prefixes": [storage_path]},
                    headers=cls._get_headers(),
                )
            return res.status_code in (200, 204)
        except Exception as exc:
            logger.error(f"Supabase Storage silme hatası: {exc}")
            return False

    @classmethod
    async def create_attachment(
        cls,
        attachment_id: str,
        message_id: str,
        chat_id: str,
        storage_path: str,
        mime_type: str,
        file_name: str,
        file_size: int,
    ) -> Optional[Dict[str, Any]]:
        if not cls.is_configured():
            return None
        payload = {
            "id": attachment_id,
            "message_id": message_id,
            "chat_id": chat_id,
            "storage_path": storage_path,
            "mime_type": mime_type,
            "file_name": file_name,
            "file_size": file_size,
        }
        url = f"{cls._clean_base_url()}/attachments"
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.post(url, json=payload, headers=cls._get_headers())
            if res.status_code in (200, 201):
                records = res.json()
                return records[0] if records else None
            logger.warning(f"Supabase attachment kayıt hatası: {res.status_code} - {res.text}")
        except Exception as exc:
            logger.error(f"Supabase attachment bağlantı hatası: {exc}")
        return None

    @classmethod
    async def create_attachment_analysis(
        cls,
        attachment_id: str,
        model: str,
        result: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        if not cls.is_configured():
            return None
        payload = {"attachment_id": attachment_id, "model": model, "result": result}
        url = f"{cls._clean_base_url()}/attachment_analyses"
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.post(url, json=payload, headers=cls._get_headers())
            if res.status_code in (200, 201):
                records = res.json()
                return records[0] if records else None
            logger.warning(f"Supabase analiz kayıt hatası: {res.status_code} - {res.text}")
        except Exception as exc:
            logger.error(f"Supabase analiz bağlantı hatası: {exc}")
        return None

    @classmethod
    async def delete_attachment(cls, attachment_id: str) -> bool:
        if not cls.is_configured():
            return False
        url = f"{cls._clean_base_url()}/attachments?id=eq.{attachment_id}"
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.delete(url, headers=cls._get_headers())
            return res.status_code in (200, 204)
        except Exception as exc:
            logger.error(f"Supabase attachment silme hatası: {exc}")
            return False

    @classmethod
    async def delete_messages(cls, message_ids: List[str]) -> bool:
        if not cls.is_configured():
            return False
        ids = ",".join(message_ids)
        url = f"{cls._clean_base_url()}/messages?id=in.({ids})"
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.delete(url, headers=cls._get_headers())
            return res.status_code in (200, 204)
        except Exception as exc:
            logger.error(f"Supabase mesaj silme hatası: {exc}")
            return False

    @classmethod
    async def create_signed_image_url(cls, storage_path: str) -> Optional[str]:
        if not cls.is_configured():
            return None
        bucket = quote(settings.CHAT_IMAGE_BUCKET, safe="")
        encoded_path = quote(storage_path, safe="/")
        url = f"{cls._project_base_url()}/storage/v1/object/sign/{bucket}/{encoded_path}"
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.post(
                    url,
                    json={"expiresIn": settings.CHAT_IMAGE_SIGNED_URL_TTL_SECONDS},
                    headers=cls._get_headers(),
                )
            if res.status_code == 200:
                signed = res.json().get("signedURL") or res.json().get("signedUrl")
                if signed:
                    if signed.startswith("/object/"):
                        signed = f"/storage/v1{signed}"
                    return f"{cls._project_base_url()}{signed}"
        except Exception as exc:
            logger.error(f"Supabase signed URL hatası: {exc}")
        return None

    @classmethod
    async def get_chat_attachments(cls, chat_id: str, *, strict: bool = False) -> List[Dict[str, Any]]:
        if not cls.is_configured() or not cls.is_valid_uuid(chat_id):
            return []
        url = (
            f"{cls._clean_base_url()}/attachments?chat_id=eq.{chat_id}"
            "&select=*,attachment_analyses(*)&order=created_at.asc"
        )
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.get(url, headers=cls._get_headers())
            res.raise_for_status()
            items = res.json()
            for item in items:
                analyses = item.pop("attachment_analyses", []) or []
                item["analysis"] = analyses[0] if isinstance(analyses, list) else analyses
                if not item["analysis"]:
                    item["analysis"] = None
                item["type"] = "image"
                item["url"] = await cls.create_signed_image_url(item["storage_path"])
            return items
        except Exception as exc:
            logger.error(f"Supabase attachment listeleme hatası: {exc}")
            if strict:
                raise HTTPException(503, "Sohbet görselleri alınamadı.") from exc
            return []

    @classmethod
    async def get_chat_image_context(cls, chat_id: str) -> List[Dict[str, Any]]:
        """Sohbetteki tüm görsellerin metadata ve analiz bağlamını döndürür."""
        if not cls.is_configured() or not cls.is_valid_uuid(chat_id):
            return []
        url = (
            f"{cls._clean_base_url()}/attachments?chat_id=eq.{chat_id}"
            "&select=id,created_at,attachment_analyses(result,created_at)&order=created_at.asc"
        )
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.get(url, headers=cls._get_headers())
            if res.status_code != 200:
                return []
            context = []
            for item in res.json():
                analyses = item.pop("attachment_analyses", []) or []
                analysis = analyses[0] if isinstance(analyses, list) and analyses else None
                context.append({
                    "attachment_id": str(item["id"]),
                    "name": attachment_name(str(item["id"])),
                    "created_at": item.get("created_at"),
                    "analysis": analysis.get("result") if isinstance(analysis, dict) else None,
                })
            return context
        except Exception as exc:
            logger.error(f"Sohbet görsel bağlamı alınamadı: {exc}")
            return []

    @classmethod
    async def hydrate_action_references(
        cls,
        chat_id: str,
        action: Dict[str, Any],
        attachments: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Case strength action'ındaki attachment ID'lerini signed URL ve isimlere dönüştürür."""
        if not isinstance(action, dict) or action.get("type") != "case_strength":
            return action

        if attachments is None:
            attachments = await cls.get_chat_attachments(chat_id)
        by_id = {
            str(item["id"]): item
            for item in attachments
            if item.get("id") is not None
        }

        def hydrate_finding(finding: Any) -> Any:
            if not isinstance(finding, dict):
                return finding
            reference = finding.get("reference")
            if not isinstance(reference, str) or not reference.strip():
                finding["reference"] = None
                return finding

            references = []
            seen = set()
            for raw_id in reference.split(","):
                attachment_id = raw_id.strip()
                if not attachment_id or attachment_id in seen:
                    continue
                seen.add(attachment_id)
                attachment = by_id.get(attachment_id)
                if not attachment:
                    continue
                signed_url = attachment.get("url")
                if not signed_url:
                    continue
                references.append({
                    "attachment_id": attachment_id,
                    "name": attachment_name(attachment_id),
                    "url": signed_url,
                })
            finding["reference"] = references or None
            return finding

        action["positives"] = [
            hydrate_finding(finding)
            for finding in action.get("positives", [])
        ]
        action["negatives"] = [
            hydrate_finding(finding)
            for finding in action.get("negatives", [])
        ]
        return action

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
        user_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """Supabase chats tablosundaki sohbetleri güncellenme sırasına göre listeler."""
        if not cls.is_configured() or not cls.is_valid_uuid(user_id):
            return []

        url = f"{cls._clean_base_url()}/chats?select=id,user_id,title,user_summary,created_at,updated_at&order=updated_at.desc&limit={limit}&offset={offset}"
        url += f"&user_id=eq.{user_id}"

        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.get(url, headers=cls._get_headers())
                if _missing_chat_column(res):
                    legacy_url = url.replace("title,user_summary,created_at", "title,summary,created_at")
                    res = await client.get(legacy_url, headers=cls._get_headers())
                    if res.status_code == 200:
                        return [_read_chat_memory(item) for item in res.json()]
                if res.status_code == 200:
                    return res.json()
                logger.warning(f"Supabase list_chats hatası: {res.status_code} - {res.text}")
        except Exception as e:
            logger.error(f"Supabase list_chats bağlantı hatası: {str(e)}")
        return []

    @classmethod
    async def get_latest_visual_analysis(cls, chat_id: str) -> Optional[Dict[str, Any]]:
        url = f"{cls._clean_base_url()}/attachment_analyses"
        params = {
            "select": "result,attachments!inner(chat_id)",
            "attachments.chat_id": f"eq.{chat_id}",
            "order": "created_at.desc",
            "limit": 1,
        }
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.get(url, params=params, headers=cls._get_headers())
            if res.status_code == 200:
                records = res.json()
                return records[0]["result"] if records else None
        except (httpx.HTTPError, ValueError, KeyError):
            logger.warning("Son görsel analizi alınamadı.")
        return None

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
                    messages = res.json()
                    attachments = await cls.get_chat_attachments(chat_id)
                    format_references = image_reference_formatter([
                        {"attachment_id": item["id"]} for item in attachments
                    ])
                    by_message: Dict[str, List[Dict[str, Any]]] = {}
                    for attachment in attachments:
                        by_message.setdefault(str(attachment["message_id"]), []).append(attachment)
                    assistant_message = None
                    for message in messages:
                        if not message.get("type"):
                            message["type"] = "message"
                        if message["type"] == "action":
                            message["content"] = json.loads(message["content"])
                            action = message["content"]
                            if isinstance(action, dict) and action.get("type") == "petition_draft":
                                try:
                                    message["content"] = PetitionDraftAction.model_validate(action).model_dump()
                                except ValidationError:
                                    # Eksik tarihî aksiyonu geçmişten silmeden göster.
                                    pass
                            if assistant_message and isinstance(action, dict) and action.get("type") == "petition_draft":
                                body = action.get("petition_body")
                                if isinstance(body, str) and isinstance(assistant_message["content"], str):
                                    assistant_message["content"] = petition_intro(assistant_message["content"], body)
                            message["content"] = await cls.hydrate_action_references(
                                chat_id,
                                message["content"],
                                attachments,
                            )
                            message["content"] = format_references(message["content"])
                        else:
                            assistant_message = message if message["role"] == "assistant" else None
                            if assistant_message:
                                message["content"] = format_references(message["content"])
                        message["attachments"] = by_message.get(str(message["id"]), [])
                    return messages
                logger.warning(f"Supabase get_chat_messages hatası: {res.status_code} - {res.text}")
        except Exception as e:
            logger.error(f"Supabase get_chat_messages bağlantı hatası: {str(e)}")
        return []

    @classmethod
    async def delete_chat(cls, chat_id: str, *, user_id: str) -> bool:
        """Belirli bir chat_id kaydını siler (ON DELETE CASCADE ile mesajlar da silinir)."""
        if not cls.is_configured() or not cls.is_valid_uuid(chat_id) or not cls.is_valid_uuid(user_id):
            return False

        url = f"{cls._clean_base_url()}/chats?id=eq.{chat_id}&user_id=eq.{user_id}"
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                res = await client.delete(url, headers=cls._get_headers())
                if res.status_code == 200:
                    return bool(res.json())
                logger.warning(f"Supabase delete_chat hatası: {res.status_code} - {res.text}")
        except Exception as e:
            logger.error(f"Supabase delete_chat bağlantı hatası: {str(e)}")
        return False
