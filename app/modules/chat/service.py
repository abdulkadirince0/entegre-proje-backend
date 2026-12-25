import json
import logging
import re
import uuid
from typing import Any, Optional
from fastapi import HTTPException
from pydantic import ValidationError

from app.modules.chat.schemas import (
    ChatActions,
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
    UserSummary,
    attachment_name,
)
from app.modules.chat.providers.director import director
from app.modules.chat.providers.base import ChatProvidersUnavailable, DRAFT_OFFERS, draft_requested, image_reference_formatter
from app.modules.chat.supabase_service import SupabaseService

logger = logging.getLogger("chat_service")


_CHAT_LOG_NOISE = (
    "önerildi",
    "yanıt vermedi",
    "cevap vermedi",
    "tekrar soruldu",
    "onay istendi",
)

_ACTION_PROCESS_LABELS = {
    "contact_form": "E-posta taslağı oluşturuldu.",
    "petition_draft": "Dilekçe taslağı oluşturuldu.",
    "flowchart": "Hukuki yol haritası oluşturuldu.",
    "case_strength": "Vaka gücü değerlendirmesi yapıldı.",
    "input": "Kullanıcıdan ek bilgi bekleniyor.",
}


def parse_user_summary(raw: Any) -> UserSummary:
    """Supabase veya bellekten gelen ham user_summary değerini iki bölümlü yapıya çevirir."""
    if isinstance(raw, UserSummary):
        return raw
    if isinstance(raw, dict):
        return UserSummary(
            summary=str(raw.get("summary") or "").strip(),
            process=str(raw.get("process") or "").strip(),
        )
    if isinstance(raw, str):
        text = raw.strip()
        if text.startswith("{"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return UserSummary(
                        summary=str(parsed.get("summary") or "").strip(),
                        process=str(parsed.get("process") or "").strip(),
                    )
            except ValueError:
                pass
        if text:
            return UserSummary(summary="", process=text)
    return UserSummary()


def serialize_user_summary(user_summary: UserSummary) -> str:
    """İki bölümlü user_summary yapısını Supabase chats.user_summary alanı için JSON metnine çevirir."""
    return json.dumps(
        {"summary": user_summary.summary, "process": user_summary.process},
        ensure_ascii=False,
    )


def format_user_summary_markdown(user_summary: UserSummary) -> str:
    """Eski istemciler için summary ve process alanlarını tek Markdown metninde birleştirir."""
    parts = [p.strip() for p in (user_summary.summary, user_summary.process) if p and p.strip()]
    return "\n\n".join(parts)


def _format_general_summary(raw_summary: str) -> str:
    cleaned = raw_summary.strip()
    if not cleaned:
        return ""
    body = re.sub(r"^\s*#{1,6}\s*Genel Değerlendirme\s*", "", cleaned, flags=re.IGNORECASE).strip()
    if not body:
        return ""
    return f"### Genel Değerlendirme\n{body}"


def _clean_process_bullet(line: str) -> Optional[str]:
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return None
    event = re.sub(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)", "", stripped)
    event = " ".join(event.split())
    if not event:
        return None
    lower = event.lower()
    if any(noise in lower for noise in _CHAT_LOG_NOISE):
        return None
    words = event.split()
    if len(words) > 12:
        event = " ".join(words[:12]).rstrip(",.;:") + "."
    return event


def _process_category(bullet: str) -> str:
    lower = bullet.lower()
    if any(k in lower for k in ("e-posta", "eposta", "iletişim formu")):
        return "cat:email_draft"
    if "dilekçe" in lower:
        return "cat:petition_draft"
    if any(k in lower for k in ("yol haritası", "akış")):
        return "cat:flowchart"
    if "vaka gücü" in lower:
        return "cat:case_strength"
    if any(k in lower for k in ("görsel", "fotoğraf", "fatura")):
        return "cat:image_analysis"
    if "bekleniyor" in lower:
        return "cat:pending_info"
    return f"text:{re.sub(r'[^a-zçğıöşü0-9]+', '', lower)}"


def extend_user_summary(
    previous: Any,
    generated: Any,
    actions: ChatActions,
    response: str,
    *,
    has_image: bool = False,
) -> UserSummary:
    """Önceki ve güncel tur verilerinden tekilleştirilmiş Markdown user_summary üretir."""
    prev_us = parse_user_summary(previous)
    gen_us = parse_user_summary(generated)

    summary_text = _format_general_summary(gen_us.summary) or _format_general_summary(prev_us.summary)

    raw_bullets: list[str] = []
    for source_text in (prev_us.process, gen_us.process):
        for line in source_text.splitlines():
            cleaned = _clean_process_bullet(line)
            if cleaned:
                raw_bullets.append(cleaned)

    if has_image:
        raw_bullets.append("Belge veya ürün görseli analiz edildi.")

    for action in actions:
        label = _ACTION_PROCESS_LABELS.get(action.type)
        if label:
            raw_bullets.append(label)

    # Aynı türdeki adımları tekilleştirerek yalnızca en güncel durumunu tut
    deduped: dict[str, str] = {}
    for bullet in raw_bullets:
        key = _process_category(bullet)
        if key in deduped:
            del deduped[key]
        deduped[key] = bullet

    process_text = ""
    if deduped:
        bullets_md = "\n".join(f"- {item}" for item in deduped.values())
        process_text = f"### Süreç ve Çıktılar\n{bullets_md}"

    return UserSummary(summary=summary_text, process=process_text)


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
        model_summary = request.summary or ""
        previous_user_summary = parse_user_summary(None)
        image_context = []
        if not SupabaseService.is_configured():
            raise HTTPException(503, "Sohbet depolama servisi yapılandırılmamış.")

        if chat_id:
            chat_record = await SupabaseService.get_chat(chat_id, user_id=user_id)
            if not chat_record:
                raise HTTPException(404, "Sohbet bulunamadı.")
            model_summary = chat_record.get("model_summary") or ""
            previous_user_summary = parse_user_summary(chat_record.get("user_summary"))

        message_id = str(uuid.uuid4())
        attachment_id = str(uuid.uuid4()) if image_bytes else None
        model_context = model_summary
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
            model_context = f"{model_summary}\nGörsel kanıt bağlamı:\n{context}"
        result, metrics = await director.execute_chat(
            message=message,
            model_summary=model_context,
            image_base64=request.image_base64,
            image_url=request.image_url,
            image_bytes=image_bytes,
            image_mime_type=image_mime_type,
            generate_title=new_chat,
        )
        format_references = image_reference_formatter(image_context)
        result.response_text = format_references(result.response_text)
        result.user_summary = {
            "summary": format_references(result.user_summary.get("summary", "")),
            "process": format_references(result.user_summary.get("process", "")),
        }
        if result.model_summary == model_context or not result.model_summary.strip():
            result.model_summary = model_summary
        if metrics.status != "success" or not result.response_text.strip():
            raise ChatProvidersUnavailable(metrics.model_copy(update={
                "status": "failed",
                "error_type": metrics.error_type or "empty_provider_response",
            }))
        if image_bytes and not result.visual_analysis:
            raise RuntimeError("Görsel analiz kaydı oluşturulamadı.")

        for action in result.actions:
            if action.type in DRAFT_OFFERS and not draft_requested(message, action.type, model_summary if chat_id else ""):
                result.actions = [item for item in result.actions if item.type != action.type]
                result.response_text = DRAFT_OFFERS[action.type]
                result.user_summary = {"summary": result.user_summary.get("summary", ""), "process": ""}
                result.model_summary = model_summary
                break
        offer_lines = {f"Bekleyen soru: {offer}" for offer in DRAFT_OFFERS.values()}
        result.model_summary = "\n".join(line for line in result.model_summary.splitlines() if line not in offer_lines)
        for question in DRAFT_OFFERS.values():
            if result.response_text.endswith(question):
                result.model_summary = f"{result.model_summary}\nBekleyen soru: {question}".strip()
        user_summary = extend_user_summary(
            previous_user_summary,
            result.user_summary,
            result.actions,
            result.response_text,
            has_image=bool(image_bytes),
        )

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
                summary=format_user_summary_markdown(user_summary),
                user_summary=user_summary,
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

        if not await SupabaseService.update_chat_summary(
            chat_id=chat_id,
            model_summary=result.model_summary,
            user_summary=serialize_user_summary(user_summary),
        ):
            logger.warning("Sohbet özetleri kaydedilemedi. Sohbet kimliği %s", chat_id)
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
        items = []
        for row in raw_chats:
            us = parse_user_summary(row.get("user_summary"))
            items.append(
                ChatItem(**{
                    **row,
                    "summary": format_user_summary_markdown(us),
                    "user_summary": us,
                })
            )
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
