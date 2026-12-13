import json
import re
from typing import Optional, Dict, Any
from pydantic import BaseModel, TypeAdapter, ValidationError
from app.modules.chat.schemas import AIExecutionMetrics, VisualAnalysis, ChatAction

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
    action: Optional[ChatAction] = None


def extract_and_parse_json(text: str, default_summary: str = "") -> Dict[str, Any]:
    """Modelden dönen metni akıllıca JSON olarak ayrıştırır; markdown bloklarını temizler."""
    if not text:
        return {"response": "", "summary": default_summary, "action": None}

    def normalize(data: Dict[str, Any]) -> Dict[str, Any]:
        action = data.get("action")
        normalized_action = None
        if isinstance(action, dict):
            try:
                normalized_action = _CHAT_ACTION_ADAPTER.validate_python(action).model_dump()
            except ValidationError:
                normalized_action = None
        return {
            "response": str(data.get("response", "")).strip(),
            "summary": str(data.get("summary", default_summary)).strip(),
            "action": normalized_action,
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
        "action": None,
    }
