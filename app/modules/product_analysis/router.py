import logging
import re

from fastapi import APIRouter, status
from fastapi.responses import JSONResponse
import httpx

from app.modules.product_analysis.schemas import (
    ProductAnalysisResponse,
    ProductAnalysisError,
    BarcodeAnalysisRequest,
)
from app.modules.product_analysis.service import ProductAnalysisService

router = APIRouter(
    prefix="/products",
    tags=["Ürün ve İçerik Analizi (Barkod Modülü)"],
)
logger = logging.getLogger(__name__)


def _error(status_code: int, barcode: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=ProductAnalysisError(barcode=barcode, message=message).model_dump(mode="json"),
    )


@router.post(
    "/analyze",
    response_model=ProductAnalysisResponse,
    summary="Barkod Göndererek Ürün Analizi (POST)",
    description=(
        "Kamera veya barkod okuyucudan okutulan barkod numarasını alır. "
        "Open Food Facts servisinden ürünü sorgulayarak içindekiler, besin değerleri, "
        "sağlık puanları (Nutri-Score, NOVA), alerjenler ve yüksek çözünürlüklü görselleri temiz veri olarak döner."
    ),
    responses={
        200: {
            "description": "Ürün başarıyla bulundu ve analiz edildi.",
            "content": {
                "application/json": {
                    "example": {
                        "success": True,
                        "message": "Ürün bilgileri başarıyla getirildi ve analiz edildi.",
                        "barcode": "8690504135913",
                        "data": {
                            "barcode": "8690504135913",
                            "product_name": "Ülker Çikolatalı Gofret",
                            "brand": "Ülker",
                            "quantity": "36 g",
                            "quantity_value": 36,
                            "quantity_unit": "g",
                            "markets": ["en:turkey"],
                            "nutrition": {
                                "label_basis": "100g",
                                "label_values": {"sugars": {"value": 38, "unit": "g"}}
                            },
                            "source": {
                                "name": "Open Food Facts",
                                "product_url": "https://world.openfoodfacts.org/product/8690504135913",
                                "missing_sections": []
                            },
                            "images": {
                                "front_url": "https://images.openfoodfacts.org/.../front_tr.81.400.jpg",
                                "ingredients_url": "https://images.openfoodfacts.org/.../ingredients_tr.58.400.jpg",
                                "nutrition_url": "https://images.openfoodfacts.org/.../nutrition_tr.11.400.jpg"
                            },
                            "health_scores": {
                                "nutriscore_grade": "E",
                                "nutriscore_description": "Çok düşük besin kalitesi"
                            }
                        }
                    }
                }
            }
        },
        400: {"model": ProductAnalysisError, "description": "Barkod boş veya rakam dışı karakter içeriyor."},
        404: {
            "model": ProductAnalysisError,
            "description": "Verilen barkod ile eşleşen bir ürün bulunamadı.",
            "content": {
                "application/json": {
                    "example": {
                        "success": False,
                        "message": "Bu barkoda ait ürün bulunamadı.",
                        "barcode": "0000000000000",
                        "data": None
                    }
                }
            }
        },
        502: {
            "model": ProductAnalysisError,
            "description": "Dış servis (Open Food Facts) ile iletişim kurulamadı.",
            "content": {
                "application/json": {
                    "example": {
                        "success": False,
                        "message": "Open Food Facts servisine ulaşılamadı.",
                        "barcode": "8690504135913",
                        "data": None
                    }
                }
            }
        },
        500: {"model": ProductAnalysisError, "description": "Ürün analizinde beklenmeyen sunucu hatası."},
    },
)
async def analyze_product(request: BarcodeAnalysisRequest):
    barcode = "".join(request.barcode.split())
    if not barcode:
        return _error(status.HTTP_400_BAD_REQUEST, "", "Barkod numarası boş bırakılamaz.")
    if not re.fullmatch(r"[0-9]+", barcode):
        return _error(status.HTTP_400_BAD_REQUEST, barcode, "Barkod yalnızca rakamlardan oluşmalıdır.")

    try:
        product_detail = await ProductAnalysisService.fetch_product_by_barcode(
            barcode=barcode,
            include_raw=request.include_raw,
        )
    except httpx.HTTPError:
        logger.warning("Open Food Facts isteği başarısız oldu.", exc_info=True)
        return _error(status.HTTP_502_BAD_GATEWAY, barcode, "Open Food Facts servisi geçerli bir yanıt veremedi.")
    except Exception:
        logger.exception("Ürün analizi başarısız oldu.")
        return _error(status.HTTP_500_INTERNAL_SERVER_ERROR, barcode, "Ürün analiz edilirken bir hata oluştu.")

    # Ürün bulunamadıysa HTTP 404 döner ve success: false olur!
    if not product_detail:
        return _error(status.HTTP_404_NOT_FOUND, barcode, "Bu barkoda ait ürün bulunamadı.")

    return ProductAnalysisResponse(
        success=True,
        message="Ürün bilgileri başarıyla getirildi ve analiz edildi.",
        barcode=barcode,
        data=product_detail,
    )


# Tarayıcıdan hızlı URL testi yapmak isteyenler için GET desteği (Swagger dokümanında kalabalık yapmaz)
@router.get(
    "/{barcode}",
    response_model=ProductAnalysisResponse,
    include_in_schema=False,
)
async def get_product_by_barcode_legacy(barcode: str):
    return await analyze_product(BarcodeAnalysisRequest(barcode=barcode))
