from typing import Optional
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.datastructures import UploadFile

from app.core.config import settings
from app.modules.chat.schemas import (
    ChatMessageRequest,
    ChatMessageResponse,
    ProviderPoolStatusResponse,
    ChatListResponse,
    ChatMessagesResponse,
    ChatDeleteResponse,
)
from app.modules.chat.service import ChatService
from app.modules.chat.supabase_service import SupabaseService
from app.modules.chat.image_utils import ImageValidationError, validate_chat_image

router = APIRouter(
    prefix="/chat",
    tags=["Hakkım Var (Tüketici Hakları AI Asistanı)"],
)


@router.post(
    "/message",
    response_model=ChatMessageResponse,
    summary="Hakkım Var Asistanına Mesaj Gönder (POST)",
    description=(
        "JSON veya `multipart/form-data` ile kullanıcının mesajını (`message`) ve isteğe bağlı tek bir "
        "JPEG/PNG/WebP görseli (`image`) alır. Devam eden sohbetlerde önceki hafıza, "
        "`chat_id` ile Supabase'den alınır; istemcinin `summary` göndermesi gerekmez. "
        "Yönetmen (Director) mekanizması ile sırasıyla **Gemini -> Groq -> OpenRouter** sağlayıcılarını "
        "ve tanımlı anahtar havuzlarını dener. Kota aşımı durumunda otomatik olarak sonraki anahtara ve modele geçer. "
        "Yanıtta asistanın hukuki rehberliği, güncellenmiş hafıza özeti ve kullanılan model/token telemetrisi döner."
    ),
    responses={
        200: {
            "description": "Asistan başarıyla yanıt üretti ve özet güncellendi.",
        },
        500: {
            "description": "Tüm AI sağlayıcı havuzları tükendi veya genel bir hata oluştu.",
        },
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {"schema": ChatMessageRequest.model_json_schema()},
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "properties": {
                            "message": {"type": "string"},
                            "chat_id": {"type": "string", "format": "uuid"},
                            "conversation_id": {"type": "string", "format": "uuid"},
                            "summary": {"type": "string"},
                            "image": {"type": "string", "format": "binary"},
                        },
                    }
                },
            },
        }
    },
)
async def send_chat_message(request: Request):
    payload = None
    image_bytes = None
    image_mime_type = None
    image_file_name = None
    try:
        # Fonksiyonun doğrudan çağrıldığı birim testleri ve eski iç kullanım korunur.
        if isinstance(request, ChatMessageRequest):
            payload = request
        else:
            content_type = request.headers.get("content-type", "").lower()
            if content_type.startswith("multipart/form-data"):
                form = await request.form(max_files=1, max_fields=5)
                image = form.get("image")
                message = str(form.get("message") or "").strip()
                if image is not None:
                    if not isinstance(image, UploadFile):
                        raise HTTPException(400, "image alanı bir dosya olmalıdır.")
                    try:
                        image_bytes = await image.read(settings.CHAT_IMAGE_MAX_BYTES + 1)
                    finally:
                        await form.close()
                    if len(image_bytes) > settings.CHAT_IMAGE_MAX_BYTES:
                        raise HTTPException(
                            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                            detail=f"Görsel en fazla {settings.CHAT_IMAGE_MAX_BYTES // (1024 * 1024)} MB olabilir.",
                        )
                    try:
                        image_mime_type, _ = validate_chat_image(
                            data=image_bytes,
                            declared_mime=getattr(image, "content_type", "") or "",
                            max_bytes=settings.CHAT_IMAGE_MAX_BYTES,
                            max_pixels=settings.CHAT_IMAGE_MAX_PIXELS,
                        )
                    except ImageValidationError as exc:
                        raise HTTPException(
                            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                            detail=str(exc),
                        ) from exc
                    image_file_name = Path(getattr(image, "filename", "") or "image").name[:255]
                if not message and image_bytes:
                    message = "Bu görseli tüketici uyuşmazlığı açısından analiz et."
                payload = ChatMessageRequest(
                    message=message,
                    chat_id=form.get("chat_id") or form.get("conversation_id") or None,
                    summary=form.get("summary") or None,
                )
            elif content_type.startswith("application/json"):
                payload = ChatMessageRequest.model_validate(await request.json())
            else:
                raise HTTPException(
                    status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                    detail="Content-Type application/json veya multipart/form-data olmalıdır.",
                )

        if not payload.message.strip():
            raise HTTPException(status_code=400, detail="Mesaj boş olamaz.")
        if image_bytes and payload.chat_id:
            if not SupabaseService.is_valid_uuid(payload.chat_id):
                raise HTTPException(400, "Geçersiz sohbet kimliği.")

        response = await ChatService.handle_message(
            payload,
            image_bytes=image_bytes,
            image_mime_type=image_mime_type,
            image_file_name=image_file_name,
        )
        return response
    except HTTPException:
        raise
    except (ValidationError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "success": False,
                "response": "Şu anda tüm yapay zeka sağlayıcılarımızın kotası dolu veya geçici bir kesinti yaşanıyor. Lütfen az sonra tekrar deneyiniz.",
                "summary": "",
                "chat_id": payload.chat_id if payload else None,
                "metrics": {
                    "provider": "none",
                    "model": "none",
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "total_tokens": 0,
                    "latency_ms": 0.0,
                    "status": "failed",
                    "error_type": "chat_processing_failed",
                    "attempts_count": 0,
                },
            },
        )


@router.get(
    "/providers",
    response_model=ProviderPoolStatusResponse,
    summary="AI Sağlayıcı ve Anahtar Havuzu Durumu (GET)",
    description="Sistemde kayıtlı Gemini, Groq ve OpenRouter sağlayıcılarının, anahtar havuzu büyüklüklerinin ve aktif öncelik durumunun özetini döner.",
)
def get_providers_status():
    return ChatService.get_providers_status()


def _validate_chat_access(chat_id: Optional[str] = None) -> Optional[JSONResponse]:
    """Supabase yapılandırmasını ve varsa chat_id UUID biçimini doğrular."""
    if not SupabaseService.is_configured():
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "success": False,
                "message": "Supabase yapılandırması tanımlı değil.",
            },
        )
    if chat_id is not None and not SupabaseService.is_valid_uuid(chat_id):
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "success": False,
                "message": "Geçersiz chat_id formatı (UUID olmalıdır).",
                "chat_id": chat_id,
            },
        )
    return None


@router.get(
    "/chats",
    response_model=ChatListResponse,
    summary="Sohbet Listesini Getir (GET)",
    description=(
        "Supabase `chats` tablosundaki sohbet kayıtlarını en son güncellenenden başlayarak listeler. "
        "İsteğe bağlı `user_id` sorgu parametresi ile belirli bir kullanıcıya ait sohbetler filtrelenebilir."
    ),
    responses={
        503: {"description": "Supabase yapılandırması tanımlı değil."},
    },
)
async def list_chats(
    user_id: Optional[str] = Query(None, description="Filtrelemek için kullanıcı UUID'si (opsiyonel)"),
    limit: int = Query(50, ge=1, le=200, description="Getirilecek maksimum sohbet sayısı"),
    offset: int = Query(0, ge=0, description="Sayfalama başlangıç sırası"),
):
    err = _validate_chat_access()
    if err:
        return err
    if user_id and not SupabaseService.is_valid_uuid(user_id):
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "success": False,
                "message": "Geçersiz user_id formatı (UUID olmalıdır).",
            },
        )
    return await ChatService.list_chats(user_id=user_id, limit=limit, offset=offset)


@router.get(
    "/chats/{chat_id}/messages",
    response_model=ChatMessagesResponse,
    summary="Sohbete Ait Mesajları Getir (GET)",
    description="Verilen `chat_id`'ye ait tüm mesajları `sequence` sırasına göre artan şekilde getirir.",
    responses={
        400: {"description": "Geçersiz chat_id formatı."},
        404: {"description": "Belirtilen chat_id ile eşleşen sohbet bulunamadı."},
        503: {"description": "Supabase yapılandırması tanımlı değil."},
    },
)
async def get_chat_messages(chat_id: str):
    err = _validate_chat_access(chat_id=chat_id)
    if err:
        return err
    result = await ChatService.get_chat_messages(chat_id)
    if not result:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={
                "success": False,
                "message": "Belirtilen chat_id ile eşleşen sohbet bulunamadı.",
                "chat_id": chat_id,
                "count": 0,
                "messages": [],
            },
        )
    return result


@router.delete(
    "/chats/{chat_id}",
    response_model=ChatDeleteResponse,
    summary="Sohbeti Sil (DELETE)",
    description="Verilen `chat_id` kaydını ve veritabanındaki kademeli silme (`ON DELETE CASCADE`) ile ilişkili tüm mesajlarını siler.",
    responses={
        400: {"description": "Geçersiz chat_id formatı."},
        404: {"description": "Silinecek sohbet bulunamadı."},
        503: {"description": "Supabase yapılandırması tanımlı değil."},
    },
)
async def delete_chat(chat_id: str):
    err = _validate_chat_access(chat_id=chat_id)
    if err:
        return err
    result = await ChatService.delete_chat(chat_id)
    if not result:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={
                "success": False,
                "message": "Silinecek sohbet bulunamadı.",
                "chat_id": chat_id,
            },
        )
    return result
