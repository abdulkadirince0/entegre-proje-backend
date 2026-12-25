import json
import re
from typing import Optional, Dict, Any
from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from app.modules.chat.schemas import (
    AIExecutionMetrics, ChatAction, ChatActions, InputAction, MAX_CHAT_ACTIONS,
    PetitionDraftAction, VisualAnalysis, attachment_name,
)

_CHAT_ACTION_ADAPTER = TypeAdapter(ChatAction)

DRAFT_OFFERS = {
    "petition_draft": "Dilekçe taslağı hazırlamamı ister misiniz?",
    "contact_form": "E-posta taslağı hazırlamamı ister misiniz?",
}


def draft_requested(message: str, draft_type: str, previous_summary: str) -> bool:
    """Yalnızca belirli taslak isteğini veya bekleyen teklifin açık onayını kabul et."""
    normalized = " ".join(message.lower().replace("i̇", "i").replace(",", " ").split()).strip(" .!?")
    if re.search(r"\b(istemiyorum|hayır|vazgeçtim|hazırlama|yazma|oluşturma|gerek yok|don't|no)\b", normalized):
        return False
    offer = DRAFT_OFFERS[draft_type]
    if previous_summary.endswith(f"Bekleyen soru: {offer}"):
        if re.fullmatch(r"(?:evet |tamam )?(evet|olur|tamam|onaylıyorum|hazırla|yaz|oluştur|yes)( lütfen)?", normalized):
            return True
    if re.search(r"\b(nasıl yazılır|nasıl hazırlanır|yazmak istemiyorum|istemem)\b", normalized):
        return False
    document = r"dilekçe|petition" if draft_type == "petition_draft" else r"e-?posta|e-?mail|mail"
    return bool(
        re.search(rf"\b(?:{document})", normalized)
        and re.search(
            r"\b(?:hazırla|hazırlar|hazırlayabilir|oluştur|oluşturur|oluşturabilir|yaz|yazabilir|"
            r"düzenle|istiyorum|yazar|write|draft|prepare)\b", normalized,
        )
    )


def image_reference_formatter(attachments):
    image_names = {
        item["attachment_id"].lower(): attachment_name(item["attachment_id"])
        for item in attachments if item.get("attachment_id")
    }
    pattern = re.compile(
        r"(?:Görsel\s*-\s*)?\b(" + "|".join(map(re.escape, image_names)) + r")\b",
        re.IGNORECASE,
    ) if image_names else None

    def format_references(value):
        if pattern is None:
            return value
        if isinstance(value, str):
            return pattern.sub(lambda match: image_names[match.group(1).lower()], value)
        if isinstance(value, list):
            return [format_references(item) for item in value]
        if isinstance(value, dict):
            return {
                key: item if key in {"reference", "url", "portal_url"} else format_references(item)
                for key, item in value.items()
            }
        return value

    return format_references


class ChatProvidersUnavailable(RuntimeError):
    def __init__(self, metrics: AIExecutionMetrics):
        super().__init__("Sohbet sağlayıcıları yanıt veremedi.")
        self.metrics = metrics


class QuotaExceededError(Exception):
    """API kota aşımı veya rate limit (HTTP 429) durumunda fırlatılır."""
    def __init__(self, message: str, provider: str, model: str, status_code: int = 429):
        super().__init__(message)
        self.provider = provider
        self.model = model
        self.status_code = status_code


class ProviderAPIError(Exception):
    """Sağlayıcıdan dönen diğer genel API hataları."""
    def __init__(self, message: str, provider: str, model: str, status_code: int = 500):
        super().__init__(message)
        self.provider = provider
        self.model = model
        self.status_code = status_code


class ProviderResult(BaseModel):
    """Sağlayıcı çağrısından dönen normalize edilmiş sonuç."""
    response_text: str
    model_summary: str
    user_summary: Dict[str, str] = Field(default_factory=lambda: {"summary": "", "process": ""})
    provider: str
    model: str
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    total_tokens: Optional[int] = None
    latency_ms: float = 0.0
    visual_analysis: Optional[VisualAnalysis] = None
    actions: ChatActions = Field(default_factory=list)
    title: Optional[str] = None


def petition_intro(response: str, body: str) -> str:
    body_parts = body.split()
    if body_parts:
        body_pattern = r"\s+".join(map(re.escape, body_parts))
        response = re.sub(body_pattern, "", response).strip()
    return response or "Dilekçe taslağınız hazır."


def _empty_user_summary() -> Dict[str, str]:
    return {"summary": "", "process": ""}


def _normalize_raw_user_summary(raw: Any) -> Dict[str, str]:
    if isinstance(raw, dict):
        summary_val = raw.get("summary")
        process_val = raw.get("process")
        return {
            "summary": summary_val.strip() if isinstance(summary_val, str) else "",
            "process": process_val.strip() if isinstance(process_val, str) else "",
        }
    if isinstance(raw, str):
        return {"summary": "", "process": raw.strip()}
    return _empty_user_summary()


def extract_and_parse_json(
    text: str, default_model_summary: str = "", *, enforce_case_rules: bool = False,
) -> Dict[str, Any]:
    """Modelden dönen metni akıllıca JSON olarak ayrıştırır; markdown bloklarını temizler."""
    default_model_summary = default_model_summary.partition("\nGörsel kanıt bağlamı:\n")[0]
    if not text:
        return {
            "response": "", "model_summary": default_model_summary,
            "user_summary": _empty_user_summary(), "actions": [], "title": None,
        }

    def normalize(data: Dict[str, Any]) -> Dict[str, Any]:
        response = str(data.get("response") or "").strip()
        raw_actions = data.get("actions", [data.get("action")])
        original_body = None
        actions: list[ChatAction] = []
        seen: set[str] = set()
        has_draft = False
        pending = ""
        for raw_action in raw_actions if isinstance(raw_actions, list) else []:
            try:
                action = _CHAT_ACTION_ADAPTER.validate_python(raw_action)
            except ValidationError:
                continue
            if isinstance(action, InputAction):
                actions = [action]
                break
            is_draft = action.type in {"contact_form", "petition_draft"}
            if enforce_case_rules or "case_ready" in data or "draft_consent" in data:
                if data.get("case_ready") is not True:
                    pending = "Ürün veya hizmeti, yaşadığınız sorunu ve elinizdeki kanıtları paylaşabilir misiniz?"
                    continue
                if is_draft and data.get("draft_consent") != action.type:
                    pending = DRAFT_OFFERS[action.type]
                    continue
            if action.type in seen or (is_draft and has_draft):
                continue
            actions.append(action)
            if isinstance(action, PetitionDraftAction) and isinstance(raw_action, dict):
                original_body = raw_action.get("petition_body")
            seen.add(action.type)
            has_draft |= is_draft
        actions = actions[:MAX_CHAT_ACTIONS]
        if len(actions) == 2:
            types = {action.type for action in actions}
            permitted_pairs = {
                frozenset({"flowchart", "contact_form"}),
                frozenset({"flowchart", "petition_draft"}),
                frozenset({"case_strength", "flowchart"}),
            }
            if frozenset(types) not in permitted_pairs:
                actions = [actions[0]]
        if pending and not any(isinstance(action, InputAction) for action in actions):
            response = pending
        for action in actions:
            if isinstance(action, PetitionDraftAction):
                if isinstance(original_body, str) and original_body != action.petition_body:
                    response = petition_intro(response, original_body)
                response = petition_intro(response, action.petition_body)
        raw_title = data.get("title")
        title = " ".join(raw_title.split())[:50].strip() if isinstance(raw_title, str) else ""
        memory = data.get("model_summary") or data.get("assistant_summary") or data.get("summary")
        model_summary = memory.strip() if isinstance(memory, str) and memory.strip() else default_model_summary
        user_summary = _normalize_raw_user_summary(data.get("user_summary"))
        if pending and response == pending:
            model_summary = f"{default_model_summary}\nBekleyen soru: {pending}".strip()
            user_summary = {
                "summary": user_summary["summary"],
                "process": "" if pending in DRAFT_OFFERS.values() else "- Ürün, sorun ve kanıt bilgileri bekleniyor.",
            }
        return {
            "response": response,
            "model_summary": model_summary,
            "user_summary": user_summary,
            "actions": [action.model_dump() for action in actions],
            "title": title or None,
        }

    cleaned = text.strip()
    # Markdown kod bloklarını temizle (```json ... ``` veya ``` ... ```)
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    cleaned = cleaned.strip()

    # 1. Doğrudan JSON ayrıştırma dene
    try:
        data = json.loads(cleaned)
        if isinstance(data, dict):
            return normalize(data)
    except Exception:
        pass

    # 2. Metin içinde ilk { ... } bloğunu regex ile bul
    match = re.search(r"\{[\s\S]*\}", cleaned)
    if match:
        try:
            data = json.loads(match.group(0))
            if isinstance(data, dict):
                return normalize(data)
        except Exception:
            pass

    # Yarım kalan JSON'daki özel bağlamı düz metin yanıtı olarak gösterme.
    if re.search(r'"(?:model_summary|assistant_summary|summary)"\s*:', cleaned):
        cleaned = ""
    # 3. Model JSON formatına uymadıysa düz metni cevap olarak kabul et, özeti koru
    return {
        "response": cleaned,
        "model_summary": default_model_summary,
        "user_summary": _empty_user_summary(),
        "actions": [],
        "title": None,
    }
