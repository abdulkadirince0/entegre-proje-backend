from io import BytesIO
from typing import Tuple

from PIL import Image, UnidentifiedImageError


ALLOWED_IMAGE_FORMATS = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "WEBP": "image/webp",
}


class ImageValidationError(ValueError):
    """Kullanıcı görseli güvenlik veya biçim kontrolünden geçemedi."""


def validate_chat_image(
    data: bytes,
    declared_mime: str,
    max_bytes: int,
    max_pixels: int,
) -> Tuple[str, str]:
    """Görselin boyutunu ve gerçek dosya imzasını doğrular.

    Dönüş değeri: (normalize MIME type, önerilen dosya uzantısı)
    """
    if not data:
        raise ImageValidationError("Boş görsel dosyası gönderilemez.")
    if len(data) > max_bytes:
        raise ImageValidationError(
            f"Görsel en fazla {max_bytes // (1024 * 1024)} MB olabilir."
        )

    try:
        with Image.open(BytesIO(data)) as image:
            actual_format = (image.format or "").upper()
            actual_mime = ALLOWED_IMAGE_FORMATS.get(actual_format)
            if not actual_mime:
                raise ImageValidationError("Yalnızca JPEG, PNG ve WebP görseller desteklenir.")
            width, height = image.size
            if width <= 0 or height <= 0 or width * height > max_pixels:
                raise ImageValidationError("Görsel çözünürlüğü izin verilen sınırı aşıyor.")
            image.verify()
    except ImageValidationError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise ImageValidationError("Dosya geçerli bir görsel değil.") from exc

    if declared_mime and declared_mime.lower() not in (actual_mime, "application/octet-stream"):
        raise ImageValidationError("Dosyanın MIME türü gerçek görsel biçimiyle eşleşmiyor.")

    extension = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}[actual_mime]
    return actual_mime, extension
