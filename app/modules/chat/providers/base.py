import json
import re
from typing import Optional, Dict, Any
from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from app.modules.chat.schemas import (
    AIExecutionMetrics, ChatAction, ChatActions, InputAction, MAX_CHAT_ACTIONS,
    PetitionDraftAction, VisualAnalysis,
)

_CHAT_ACTION_ADAPTER = TypeAdapter(ChatAction)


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
    summary_text: str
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


def extract_and_parse_json(text: str, default_summary: str = "") -> Dict[str, Any]:
    """Modelden dönen metni akıllıca JSON olarak ayrıştırır; markdown bloklarını temizler."""
    if not text:
        return {"response": "", "summary": default_summary, "actions": [], "title": None}

    def normalize(data: Dict[str, Any]) -> Dict[str, Any]:
        response = str(data.get("response") or "").strip()
        raw_actions = data.get("actions", [data.get("action")])
        actions: list[ChatAction] = []
        seen: set[str] = set()
        has_draft = False
        for raw_action in raw_actions if isinstance(raw_actions, list) else []:
            try:
                action = _CHAT_ACTION_ADAPTER.validate_python(raw_action)
            except ValidationError:
                continue
            if isinstance(action, InputAction):
                actions = [action]
                break
            is_draft = action.type in {"contact_form", "petition_draft"}
            if action.type in seen or (is_draft and has_draft):
                continue
            actions.append(action)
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
        for action in actions:
            if isinstance(action, PetitionDraftAction):
                response = petition_intro(response, action.petition_body)
        raw_title = data.get("title")
        title = " ".join(raw_title.split())[:50].strip() if isinstance(raw_title, str) else ""
        return {
            "response": response,
            "summary": str(data.get("summary", default_summary)).strip(),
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

    # 3. Model JSON formatına uymadıysa düz metni cevap olarak kabul et, özeti koru
    return {
        "response": cleaned,
        "summary": default_summary,
        "actions": [],
        "title": None,
    }
