from typing import Optional, List, Dict, Any
from pydantic import BaseModel, Field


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


class ChatMessageRequest(BaseModel):
    """Kullanıcıdan gelen mesaj ve isteğe bağlı sohbet kimliği."""
    message: str = Field(
        ...,
        description="Kullanıcının gönderdiği son soru veya mesaj",
        examples=["Satın aldığım telefon 3 gün sonra arızalandı, satıcı iade almıyor. Haklarım neler?"]
    )
    chat_id: Optional[str] = Field(
        None,
        description="Supabase chats tablosundaki sohbet ID'si (Yeni sohbette null bırakılır, sonraki mesajlarda dönen ID verilir)"
    )
    summary: Optional[str] = Field(
        None,
        description="Supabase kullanılmayan istemciler için önceki sohbet özeti"
    )
    image_base64: Optional[str] = Field(
        None,
        description="İsteğe bağlı görsel analizi (Şu anlık boş bırakabilirsiniz)"
    )
    image_url: Optional[str] = Field(
        None,
        description="İsteğe bağlı görsel URL (Şu anlık boş bırakabilirsiniz)"
    )


class ChatMessageResponse(BaseModel):
    """Hakkım Var asistanının kullanıcıya yanıtı ve güncellenmiş hafıza."""
    success: bool = Field(True, description="İşlem başarılı mı?")
    response: str = Field(..., description="Kullanıcıya gösterilecek asistan yanıtı")
    summary: str = Field(..., description="Güncellenmiş sohbet özeti (backend tarafından Supabase'de saklanır)")
    metrics: AIExecutionMetrics = Field(..., description="İstek telemetri ve token metrikleri")
    chat_id: Optional[str] = Field(None, description="İlgili sohbet ID")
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


class AttachmentItem(BaseModel):
    id: str
    message_id: str
    type: str = "image"
    url: Optional[str] = None
    mime_type: str
    file_name: str
    file_size: int
    created_at: str
    analysis: Optional[AttachmentAnalysisItem] = None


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
    summary: Optional[str] = ""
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
    content: str
    created_at: str
    sequence: int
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
