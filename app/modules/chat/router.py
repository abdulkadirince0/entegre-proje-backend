from typing import Annotated, Optional
from pathlib import Path
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from app.core.config import settings
from app.modules.auth.router import require_user_id
from app.modules.chat.schemas import (
    AIExecutionMetrics,
    ChatMessageRequest,
    ChatMultipartMessageRequest,
    ChatMessageResponse,
    ProviderPoolStatusResponse,
    ChatListResponse,
    ChatMessagesResponse,
    ChatDeleteResponse,
    ChatAttachmentsResponse,
)
from app.modules.chat.service import ChatService
from app.modules.chat.providers.base import ChatProvidersUnavailable
from app.modules.chat.supabase_service import SupabaseService
from app.modules.chat.image_utils import ImageValidationError, validate_chat_image

router = APIRouter(
    prefix="/chat",
    tags=["Hakkım Var (Tüketici Hakları AI Asistanı)"],
)
logger = logging.getLogger(__name__)
CurrentUser = Annotated[str, Depends(require_user_id)]


@router.post(
    "/message",
    response_model=ChatMessageResponse,
    summary="Hakkım Var Asistanına Mesaj Gönder (POST)",
    description=(
        "JSON veya `multipart/form-data` ile kullanıcının mesajını (`message`) ve isteğe bağlı tek bir "
        "JPEG/PNG/WebP görseli (`image`) alır. Devam eden sohbetlerde önceki hafıza, "
        "`chat_id` ile Supabase'den alınır; istemcinin `summary` göndermesi gerekmez. "
        "Metin mesajları mevcut sağlayıcı havuzunu, dosya yüklemeleri Gemini görsel modellerini kullanır. "
        "Yanıtta asistanın yanıtı, kullanıcıya gösterilecek kronolojik Markdown özeti (`user_summary`) "
        "ve kullanılan model/token telemetrisi döner."
    ),
    responses={
        200: {
            "description": "Asistan başarıyla yanıt üretti ve özet güncellendi.",
        },
        400: {"description": "İstek gövdesi, mesaj veya sohbet kimliği geçersiz."},
        413: {"description": "Görsel dosyası izin verilen boyutu aşıyor."},
        415: {"description": "İstek veya görsel biçimi desteklenmiyor."},
        500: {"model": ChatMessageResponse, "description": "Beklenmeyen sohbet hatası."},
        503: {"description": "Yapay zeka sağlayıcıları veya görsel saklama servisi kullanılamıyor."},
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {"schema": ChatMessageRequest.model_json_schema()},
                "multipart/form-data": {
                    "schema": ChatMultipartMessageRequest.model_json_schema()
                },
            },
        }
    },
)
async def send_chat_message(request: Request, user_id: CurrentUser):
    payload = None
    image_bytes = None
    image_mime_type = None
    image_file_name = None
    try:
        # Fonksiyonun doğrudan çağrıldığı birim testleri ve eski iç kullanım korunur.
        if isinstance(request, ChatMessageRequest):
            payload = request
        else:
            content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if content_type == "multipart/form-data":
                async with request.form(max_files=1, max_fields=5) as form:
                    upload = ChatMultipartMessageRequest.model_validate(dict(form))
                    image = upload.image
                    if image is not None:
                        image_bytes = await image.read(settings.CHAT_IMAGE_MAX_BYTES + 1)
                message = upload.message.strip()
                if image is not None:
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
                    chat_id=upload.chat_id or upload.conversation_id or None,
                    summary=upload.summary or None,
                )
            elif content_type == "application/json":
                payload = ChatMessageRequest.model_validate(await request.json())
            else:
                raise HTTPException(
                    status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                    detail="Content-Type application/json veya multipart/form-data olmalıdır.",
                )

        if payload.chat_id is not None:
            if not SupabaseService.is_valid_uuid(payload.chat_id):
                raise HTTPException(400, "Geçersiz sohbet kimliği.")

        response = await ChatService.handle_message(
            payload,
            user_id=user_id,
            image_bytes=image_bytes,
            image_mime_type=image_mime_type,
            image_file_name=image_file_name,
        )
        return response
    except HTTPException:
        raise
    except ValidationError as exc:
        fields = [
            ".".join(map(str, error["loc"]))
            for error in exc.errors(include_input=False, include_context=False, include_url=False)
            if error["loc"]
        ]
        detail = f"Geçersiz istek alanları: {', '.join(fields)}." if fields else "Geçersiz istek gövdesi."
        raise HTTPException(status_code=400, detail=detail) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="İstek gövdesi okunamadı.") from exc
    except ChatProvidersUnavailable as exc:
        failed = ChatMessageResponse(
            success=False,
            response="Yapay zeka şu anda yanıt veremiyor. Lütfen biraz sonra tekrar deneyin.",
            summary="",
            actions=[],
            chat_id=payload.chat_id if payload else None,
            metrics=exc.metrics,
        )
        return JSONResponse(status_code=503, content=failed.model_dump(mode="json"))
    except Exception:
        logger.error("Sohbet isteği işlenemedi.")
        failed = ChatMessageResponse(
            success=False,
            response="Sohbet işlenirken bir hata oluştu. Lütfen tekrar deneyin.",
            summary="",
            actions=[],
            chat_id=payload.chat_id if payload else None,
            metrics=AIExecutionMetrics(
                provider="none", model="none", latency_ms=0, status="failed",
                input_tokens=0, output_tokens=0, total_tokens=0,
                error_type="chat_processing_failed", attempts_count=0,
            ),
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=failed.model_dump(mode="json"),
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
        "Giriş yapan kullanıcının sohbetlerini en son güncellenenden başlayarak listeler."
    ),
    responses={
        503: {"description": "Supabase yapılandırması tanımlı değil."},
    },
)
async def list_chats(
    user_id: CurrentUser,
    limit: int = Query(50, ge=1, le=200, description="Getirilecek maksimum sohbet sayısı"),
    offset: int = Query(0, ge=0, description="Sayfalama başlangıç sırası"),
):
    err = _validate_chat_access()
    if err:
        return err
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
async def get_chat_messages(chat_id: str, user_id: CurrentUser):
    err = _validate_chat_access(chat_id=chat_id)
    if err:
        return err
    result = await ChatService.get_chat_messages(chat_id, user_id=user_id)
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


@router.get(
    "/chats/{chat_id}/attachments",
    response_model=ChatAttachmentsResponse,
    summary="Sohbet görsellerini analizleriyle getir",
    description="Sohbet sahibine görselleri, süreli imzalı bağlantıları ve kayıtlı analizleri döndürür.",
    responses={
        400: {"description": "Geçersiz sohbet kimliği."},
        401: {"description": "Oturum gerekli."},
        404: {"description": "Sohbet bulunamadı."},
        503: {"description": "Sohbet depolama servisi kullanılamıyor."},
    },
)
async def get_chat_attachments(chat_id: str, user_id: CurrentUser, response: Response):
    err = _validate_chat_access(chat_id=chat_id)
    if err:
        return err
    response.headers["Cache-Control"] = "private, no-store"
    return await ChatService.list_chat_attachments(chat_id, user_id=user_id)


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
async def delete_chat(chat_id: str, user_id: CurrentUser):
    err = _validate_chat_access(chat_id=chat_id)
    if err:
        return err
    result = await ChatService.delete_chat(chat_id, user_id=user_id)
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
