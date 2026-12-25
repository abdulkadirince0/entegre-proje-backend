import re
from typing import Annotated, Optional, List, Dict, Any, Literal, Union
from fastapi import UploadFile
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, computed_field, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema


class AIExecutionMetrics(BaseModel):
    """Her AI çağrısında toplanan performans ve telemetri metrikleri."""
    provider: str = Field(..., description="Kullanılan AI sağlayıcısı (gemini, groq, openrouter)")
    model: str = Field(..., description="Kullanılan model adı")
    input_tokens: Optional[int] = Field(None, description="Giriş token sayısı")
    output_tokens: Optional[int] = Field(None, description="Çıkış token sayısı")
    total_tokens: Optional[int] = Field(None, description="Toplam token")
    latency_ms: float = Field(..., description="İstek tamamlanma süresi (milisaniye)")
    status: str = Field(..., description="Sonuç durumu: success veya failed")
    error_type: Optional[str] = Field(None, description="Hata türü (quota_exceeded, timeout, auth_error vb.)")
    attempts_count: int = Field(1, description="Başarılı olana kadar yapılan toplam deneme / rotasyon sayısı")


class ChatContextFields(BaseModel):
    chat_id: Optional[str] = Field(
        None,
        description="Devam eden sohbetin kimliği. Yeni sohbet için bu alanı göndermeyin."
    )
    summary: Optional[str] = Field(
        None,
        description="Eski istemciler için ilk mesajdaki isteğe bağlı bağlam. Devam eden sohbetlerde chat_id yeterlidir.",
        json_schema_extra={"deprecated": True},
    )


class ChatMessageRequest(ChatContextFields):
    """application/json ile gönderilen sohbet mesajı."""

    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] = Field(
        description="Kullanıcının gönderdiği soru veya mesaj",
        examples=["Telefonum arızalandı. Haklarım neler?"],
    )
    image_base64: Optional[str] = Field(
        None,
        description="Eski istemciler için Base64 girdisi. Kalıcı görsel analizi için multipart image alanını kullanın.",
        json_schema_extra={"deprecated": True},
    )
    image_url: Optional[str] = Field(
        None,
        description="Eski istemciler için metin olarak iletilen URL. Dosya yüklemesi için multipart image alanını kullanın.",
        json_schema_extra={"deprecated": True},
    )


class ChatMultipartMessageRequest(ChatContextFields):
    """multipart/form-data ile gönderilen metin ve/veya tek görsel."""

    model_config = ConfigDict(
        json_schema_extra={
            "anyOf": [
                {"required": ["message"], "properties": {"message": {"minLength": 1}}},
                {"required": ["image"]},
            ]
        }
    )
    message: str = Field("", description="Mesaj metni. Görsel gönderildiğinde boş bırakılabilir.")
    conversation_id: Optional[str] = Field(None, description="chat_id alanının alternatif adı.")
    image: UploadFile | SkipJsonSchema[None] = Field(
        default_factory=lambda: None,
        description="Tek JPEG, PNG veya WebP dosyası. En fazla 8 MB.",
        json_schema_extra={"format": "binary"},
    )


class ContactChannels(BaseModel):
    """Şirketle iletişim kurulabilecek doğrulanmış kanal bilgileri."""
    web: Optional[str] = Field(None, description="Şirket web sitesi veya iletişim sayfası")
    phone: Optional[str] = Field(None, description="Telefon numarası")
    whatsapp: Optional[str] = Field(None, description="WhatsApp iletişim adresi veya numarası")
    email: Optional[str] = Field(None, description="Şirket e-posta adresi")


class ContactFormAction(BaseModel):
    """Kullanıcıya hazırlanan şirket iletişim e-postası aksiyonu."""
    type: Literal["contact_form"] = "contact_form"
    company: str = Field(..., min_length=1, description="İletişime geçilecek şirket adı")
    domain: Optional[str] = Field(
        None,
        description="Şirketin doğrulanmış alan adı; protokol ve yol içermeyen biçimde (ör. example.com)",
    )
    email: Optional[str] = Field(None, min_length=1, description="Doğrulanmış alıcı e-postası veya null")
    subject: str = Field(..., min_length=1, description="E-posta konusu")
    body: str = Field(..., min_length=1, description="Hazırlanan e-posta metni")
    contacts: Optional[ContactChannels] = Field(None, description="Ek doğrulanmış iletişim kanalları")


class InputField(BaseModel):
    name: str = Field(..., pattern=r"^[a-z][a-z0-9]*(_[a-z0-9]+)*$", description="Sabit snake_case alan anahtarı")
    label: str = Field(..., min_length=1, description="Kullanıcıya gösterilecek alan etiketi")
    placeholder: str = Field(..., min_length=1, description="Kullanıcıya yol gösterecek örnek veya ipucu")


class InputAction(BaseModel):
    """Yanıt veya işlem için kullanıcıdan gerekli ek bilgileri toplama aksiyonu."""
    type: Literal["input"] = "input"
    fields: List[InputField] = Field(..., min_length=1, description="Kullanıcıdan istenecek alanlar")


class FlowchartStep(BaseModel):
    step: int = Field(..., ge=1, description="Adımın 1'den başlayan sıra numarası")
    title: str = Field(..., min_length=1, description="Akış adımının kısa başlığı")
    description: str = Field(..., min_length=1, description="Akış adımının açıklaması")


class FlowchartAction(BaseModel):
    """Arayüzde adım adım gösterilecek sıralı akış şeması aksiyonu."""
    type: Literal["flowchart"] = "flowchart"
    title: str = Field("İzlenecek adımlar", min_length=1, description="Akış şemasının başlığı")
    steps: List[FlowchartStep] = Field(..., min_length=1, description="Sıralı akış adımları")

    @field_validator("steps", mode="before")
    @classmethod
    def number_steps(cls, value):
        if isinstance(value, list):
            return [
                {**entry, "step": index} if isinstance(entry, dict) else entry
                for index, entry in enumerate(value, start=1)
            ]
        return value


class PetitionDraftAction(BaseModel):
    """Kullanıcının inceleyip tamamlayabileceği resmî başvuru taslağı."""
    type: Literal["petition_draft"] = "petition_draft"
    authority_title: str = Field(..., min_length=1, description="Başvurunun muhatabı")
    subject: str = Field(..., min_length=1, description="Başvuru konusu")
    petition_body: str = Field(..., min_length=1, description="Markdown dilekçe metni")
    placeholders: List["PetitionPlaceholder"] = Field(
        default_factory=list,
        description="Dilekçede kullanılan standart anahtar ve etiketler",
    )
    portal_url: Optional[str] = Field(None, description="Doğrulanmış resmî başvuru bağlantısı")

    @model_validator(mode="before")
    @classmethod
    def normalize_placeholders(cls, value):
        if not isinstance(value, dict) or not isinstance(value.get("petition_body"), str):
            return value
        aliases = {label.lower().replace("i̇", "i"): key for key, label in PETITION_LABELS.items()}
        aliases.update({
            "t.c. kimlik no": "identity_number", "tc kimlik no": "identity_number",
            "telefon": "phone_number", "e-posta adresi": "email",
        })

        def normalize(match):
            original = match.group(1).strip().lower().replace("i̇", "i")
            if original in {"ad soyad", "ad_soyad", "full_name"}:
                return "[name] [surname]"
            key = aliases.get(original, original)
            if key in PETITION_LABELS:
                return f"[{key}]"
            raise ValueError("Standart dışı dilekçe alanı.")

        body = re.sub(r"\{\{?([^{}\n]+)\}\}?", r"[\1]", value["petition_body"])
        body = re.sub(r"\[\[([^\[\]\n]+)\]\]", r"[\1]", body)
        body = re.sub(r"\[([^\[\]\n]+)\](?!\()", normalize, body)
        keys = dict.fromkeys(re.findall(r"\[([a-z_]+)\](?!\()", body))
        return {
            **value,
            "petition_body": body,
            "placeholders": [{"key": key, "label": PETITION_LABELS[key]} for key in keys if key in PETITION_LABELS],
        }

    @field_validator("portal_url", mode="before")
    @classmethod
    def only_official_portals(cls, value):
        if isinstance(value, str):
            canonical = value.strip().rstrip("/")
            if canonical in {
                "https://www.turkiye.gov.tr/tuketici-sikayeti-uygulamasi",
                "https://tuketicisikayeti.ticaret.gov.tr",
                "https://www.cimer.gov.tr",
                "https://cimer.gov.tr",
            }:
                return value.strip()
        return None


class PetitionPlaceholder(BaseModel):
    """Frontend tarafından doldurulacak standart dilekçe alanı."""
    key: Literal[
        "name",
        "surname",
        "identity_number",
        "phone_number",
        "address",
        "email",
        "date",
        "signature",
    ]
    label: str = Field(..., min_length=1)


PETITION_LABELS = {
    "name": "Ad", "surname": "Soyad", "identity_number": "T.C. Kimlik Numarası",
    "phone_number": "Telefon Numarası", "address": "Adres", "email": "E-posta",
    "date": "Tarih", "signature": "İmza",
}


class EvidenceReference(BaseModel):
    """Frontend tarafından görüntülenebilir kanıt referansı."""
    attachment_id: str
    name: str
    url: Optional[str] = None


class CaseStrengthFinding(BaseModel):
    """Davayı destekleyen veya zayıflatan tek bulgu."""
    description: str = Field(..., min_length=1)
    reference: Optional[Union[str, List[EvidenceReference]]] = None


class CaseStrengthAction(BaseModel):
    """Mevcut dava bağlamına göre tarafsız kuvvet değerlendirmesi."""
    type: Literal["case_strength"] = "case_strength"
    rate: int = Field(..., ge=0, le=100)
    explanation: str = Field(..., min_length=1, description="Markdown biçiminde vaka değerlendirmesi")
    positives: List[CaseStrengthFinding] = Field(default_factory=list)
    negatives: List[CaseStrengthFinding] = Field(default_factory=list)
    recommendations: str = Field(..., min_length=1, description="Markdown biçiminde öneriler")


PetitionDraftAction.model_rebuild()


ChatAction = Annotated[
    Union[
        ContactFormAction,
        InputAction,
        FlowchartAction,
        PetitionDraftAction,
        CaseStrengthAction,
    ],
    Field(discriminator="type"),
]
MAX_CHAT_ACTIONS = 2
ChatActions = Annotated[List[ChatAction], Field(max_length=MAX_CHAT_ACTIONS)]


class UserSummary(BaseModel):
    """Kullanıcıya gösterilecek iki bölümlü Markdown vaka ve süreç özeti."""
    summary: str = Field(
        "",
        description="### Genel Değerlendirme başlığı altında vaka ve hukuki/pratik durum özeti (Markdown)",
    )
    process: str = Field(
        "",
        description="### Süreç ve Çıktılar başlığı altında tekilleştirilmiş somut adımlar ve çıktılar (Markdown)",
    )


class ChatMessageResponse(BaseModel):
    """Hakkım Var asistanının kullanıcıya yanıtı ve güncellenmiş hafıza."""
    success: bool = Field(True, description="İşlem başarılı mı?")
    response: str = Field(..., description="Kullanıcıya gösterilecek asistan yanıtı")
    summary: str = Field(..., description="Eski istemciler için birleştirilmiş Markdown özeti", json_schema_extra={"deprecated": True})
    user_summary: UserSummary = Field(
        default_factory=UserSummary,
        description="Kullanıcıya gösterilecek iki bölümlü Markdown özeti (summary + process)",
    )
    actions: ChatActions = Field(
        description="Gösterim sırasına göre en fazla iki aksiyon. Aksiyon gerekmiyorsa boş liste.",
    )
    metrics: AIExecutionMetrics = Field(..., description="İstek telemetri ve token metrikleri")
    chat_id: Optional[str] = Field(None, description="İlgili sohbet ID")
    title: Optional[str] = Field(None, description="İlk yanıtta kaydedilen sohbet başlığı")
    attachments: List["AttachmentItem"] = Field(
        default_factory=list,
        description="Bu mesajla kaydedilen görseller"
    )


class VisualIssue(BaseModel):
    type: str
    location: str
    severity: str


class VisualAnalysis(BaseModel):
    description: str = Field(min_length=1)
    detected_issues: List[VisualIssue]
    observations: List[str]
    limitations: List[str]


class AttachmentAnalysisItem(BaseModel):
    id: str
    model: str
    result: Dict[str, Any]
    created_at: str


def attachment_name(attachment_id: str) -> str:
    return f"Görsel - {attachment_id[-8:]}"


class AttachmentDetails(BaseModel):
    id: str
    message_id: str
    type: str = "image"
    url: Optional[str] = None
    mime_type: str
    file_name: str
    file_size: int
    created_at: str

    @computed_field(description="Görsel - {ek kimliğinin son sekiz karakteri}")
    @property
    def name(self) -> str:
        return attachment_name(self.id)


class AttachmentItem(AttachmentDetails):
    analysis: Optional[AttachmentAnalysisItem] = None


class ChatAttachmentAnalysis(BaseModel):
    id: str
    model: str
    result: VisualAnalysis
    created_at: str

    @field_validator("result", mode="before")
    @classmethod
    def decode_result(cls, value):
        if isinstance(value, str):
            return VisualAnalysis.model_validate_json(value)
        return value


class ChatAttachmentItem(AttachmentDetails):
    analysis: Optional[ChatAttachmentAnalysis] = None


class ChatAttachmentsResponse(BaseModel):
    success: bool = True
    chat_id: str
    count: int
    attachments: List[ChatAttachmentItem]


class ProviderStatus(BaseModel):
    """Aktif AI sağlayıcılarının durumu ve anahtar havuzları."""
    provider: str
    total_keys: int
    active_key_index: int
    available_models: List[str]
    is_available: bool


class ProviderPoolStatusResponse(BaseModel):
    """Tüm AI sağlayıcı havuzunun anlık durum raporu."""
    active_provider: str
    providers: List[ProviderStatus]


class ChatItem(BaseModel):
    """Supabase chats tablosundaki tekil sohbet kaydı."""
    id: str
    user_id: Optional[str] = None
    title: str
    summary: Optional[str] = Field("", description="Eski istemciler için birleştirilmiş Markdown özeti", json_schema_extra={"deprecated": True})
    user_summary: UserSummary = Field(
        default_factory=UserSummary,
        description="Kullanıcıya gösterilecek iki bölümlü Markdown özeti (summary + process)",
    )
    created_at: str
    updated_at: str


class ChatListResponse(BaseModel):
    """Sohbet listesi yanıt modeli."""
    success: bool = True
    count: int
    chats: List[ChatItem]


class ChatMessageItem(BaseModel):
    """Supabase messages tablosundaki tekil mesaj kaydı."""
    id: str
    chat_id: str
    role: str
    content: Union[str, Dict[str, Any]]
    created_at: str
    sequence: int
    type: Literal["message", "action"] = "message"
    attachments: List[AttachmentItem] = Field(default_factory=list)


class ChatMessagesResponse(BaseModel):
    """Belirli bir sohbete ait mesaj geçmişi yanıt modeli."""
    success: bool = True
    chat_id: str
    count: int
    messages: List[ChatMessageItem]


class ChatDeleteResponse(BaseModel):
    """Sohbet silme işlemi yanıt modeli."""
    success: bool = True
    message: str
    chat_id: str
