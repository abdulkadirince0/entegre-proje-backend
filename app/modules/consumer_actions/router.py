from datetime import datetime, timezone
from secrets import token_urlsafe
from typing import Annotated
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.modules.chat.image_utils import ImageValidationError, validate_chat_image

from . import drafts, store
from .schemas import (
    ApplicationPreparation, CaseCreate, CaseUpdate, ConsumerCase, ContactDraft,
    ContactRequest, CreatedCase, DocumentDraft, DocumentRequest, EvidenceItem,
    EvidenceKind, RefundEstimate, RefundRequest, ShortText,
)


router = APIRouter(prefix="/consumer-actions", tags=["Tüketici İşlemleri"])
case_bearer = HTTPBearer(scheme_name="ConsumerCaseToken", auto_error=False)
MAX_EVIDENCE_BYTES = 8 * 1024 * 1024
GUIDE_URL = "https://tuketici.ticaret.gov.tr/yayinlar/tuketici-bilgi-rehberi/tuketici-hakem-heyetleri-hakkinda-bilgilendirme"


@router.post("/contact-form", response_model=ContactDraft, summary="Satıcıya iletişim taslağı hazırla")
async def contact_form(request: ContactRequest):
    return drafts.contact_form(request)


@router.post("/generate-document", response_model=DocumentDraft, summary="Tüketici talebi veya başvuru metni oluştur")
async def generate_document(request: DocumentRequest):
    return drafts.generate_document(request)


@router.post("/calculate-refund", response_model=RefundEstimate, summary="İade veya bedel indirimi tutarını hesapla")
async def calculate_refund(request: RefundRequest):
    return drafts.calculate_refund(request)


@router.post("/cases", response_model=CreatedCase, status_code=201, summary="Takip dosyası oluştur")
async def create_case(request: CaseCreate, response: Response):
    token = token_urlsafe(32)
    row = await store.request(
        "POST", "/rest/v1/consumer_cases",
        params={"select": store.CASE_FIELDS}, headers={"Prefer": "return=representation"},
        json={"title": request.title, "access_token_hash": store.token_digest(token)},
    )
    response.headers["Cache-Control"] = "no-store"
    return {**row.json()[0], "access_token": token}


async def _authorized_case(
    case_id: UUID, response: Response,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(case_bearer)],
) -> ConsumerCase:
    if not credentials:
        raise HTTPException(401, "Dosya erişim anahtarı gerekli.", headers={"WWW-Authenticate": "Bearer"})
    response.headers["Cache-Control"] = "no-store"
    return ConsumerCase.model_validate(await store.read_case(case_id, credentials.credentials))


AuthorizedCase = Annotated[ConsumerCase, Depends(_authorized_case)]


@router.get("/cases/{case_id}", response_model=ConsumerCase, summary="Başvuru takibini görüntüle")
async def track_case(case: AuthorizedCase):
    return case


@router.patch("/cases/{case_id}", response_model=ConsumerCase, summary="Başvurunun takip bilgilerini güncelle")
async def update_case(request: CaseUpdate, case: AuthorizedCase):
    row = await store.request(
        "PATCH", "/rest/v1/consumer_cases", params={"id": f"eq.{case.id}", "select": store.CASE_FIELDS},
        headers={"Prefer": "return=representation"},
        json={**request.model_dump(mode="json", exclude_unset=True), "updated_at": datetime.now(timezone.utc).isoformat()},
    )
    if not row.json():
        raise HTTPException(404, "Başvuru dosyası bulunamadı.")
    return row.json()[0]


@router.get("/cases/{case_id}/start-application", response_model=ApplicationPreparation, summary="Resmî başvuru için hazırlık listesi")
async def start_application(case: AuthorizedCase):
    evidence = await store.request("HEAD", "/rest/v1/consumer_case_evidence", params={
        "case_id": f"eq.{case.id}", "select": "id",
    }, headers={"Prefer": "count=exact"})
    count = int(evidence.headers["content-range"].rsplit("/", 1)[-1])
    return ApplicationPreparation(
        case_id=case.id,
        checklist=[
            "Uyuşmazlığın özetini ve somut talebini hazırla.",
            "Fatura, fiş, görsel ve yazışma gibi ilgili kanıtları kontrol et.",
            "Dilekçe taslağını gözden geçir ve resmî formun istediği bilgileri başvuru kanalında tamamla.",
            "Başvuru koşullarını resmî rehberden kontrol et ve başvurunu TÜBİS üzerinden kendin gönder.",
        ],
        evidence_count=count, official_url="https://tuketicisikayeti.ticaret.gov.tr", guide_url=GUIDE_URL,
    )


@router.get("/cases/{case_id}/evidence", response_model=list[EvidenceItem], summary="Dosyaya bağlı kanıtları listele")
async def list_evidence(case: AuthorizedCase, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
    rows = await store.request("GET", "/rest/v1/consumer_case_evidence", params={
        "case_id": f"eq.{case.id}", "select": store.EVIDENCE_FIELDS,
        "order": "created_at.desc,id", "limit": limit, "offset": offset,
    })
    return rows.json()


def _object_path(case_id: UUID, evidence_id: UUID) -> str:
    return f"/storage/v1/object/{store.EVIDENCE_BUCKET}/{case_id}/{evidence_id}"


@router.post(
    "/cases/{case_id}/evidence", status_code=201, response_model=EvidenceItem, summary="Dosyaya kanıt yükle",
    openapi_extra={"requestBody": {"required": True, "content": {
        media: {"schema": {"type": "string", "format": "binary"}}
        for media in ("application/pdf", "image/jpeg", "image/png", "image/webp")
    }}},
)
async def collect_evidence(
    request: Request, case: AuthorizedCase,
    kind: EvidenceKind, filename: Annotated[ShortText, Query()],
):
    media_type = request.headers.get("content-type", "").split(";", 1)[0].lower().strip()
    if media_type not in ("application/pdf", "image/jpeg", "image/png", "image/webp"):
        raise HTTPException(415, "PDF, JPEG, PNG veya WebP dosyası gönderin.")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_EVIDENCE_BYTES:
            raise HTTPException(413, "Kanıt boyutu en fazla 8 MB olabilir.")
        data.extend(chunk)
    contents = bytes(data)
    if media_type == "application/pdf":
        if not contents.startswith(b"%PDF-") or not contents.rstrip().endswith(b"%%EOF"):
            raise HTTPException(415, "Dosya geçerli bir PDF başlığı veya son işareti içermiyor.")
    else:
        try:
            validate_chat_image(contents, media_type, MAX_EVIDENCE_BYTES, 24_000_000)
        except ImageValidationError as exc:
            raise HTTPException(415, str(exc)) from exc

    evidence_id = uuid4()
    path = _object_path(case.id, evidence_id)
    await store.request("POST", path, content=contents, headers={"Content-Type": media_type, "x-upsert": "false"})
    try:
        row = await store.request(
            "POST", "/rest/v1/consumer_case_evidence", params={"select": store.EVIDENCE_FIELDS},
            headers={"Prefer": "return=representation"}, json={
                "id": str(evidence_id), "case_id": str(case.id), "kind": kind, "filename": filename,
                "media_type": media_type, "size_bytes": len(contents),
            },
        )
    except HTTPException:
        try:
            await store.request("DELETE", path, allow_missing=True)
        except HTTPException:
            store.logger.warning("Başarısız kanıt kaydının depolama temizliği tamamlanamadı.")
        raise
    return row.json()[0]


@router.get("/cases/{case_id}/evidence/{evidence_id}", summary="Kanıtı dosya olarak indir", response_class=Response)
async def download_evidence(case: AuthorizedCase, evidence_id: UUID):
    rows = await store.request("GET", "/rest/v1/consumer_case_evidence", params={
        "case_id": f"eq.{case.id}", "id": f"eq.{evidence_id}", "select": "filename,media_type",
    })
    if not rows.json():
        raise HTTPException(404, "Kanıt bulunamadı.")
    item = rows.json()[0]
    path = _object_path(case.id, evidence_id).replace("/object/", "/object/authenticated/", 1)
    file = await store.request("GET", path, allow_missing=True)
    if file.status_code == 404:
        raise HTTPException(404, "Kanıt dosyası depoda bulunamadı.")
    return Response(file.content, media_type=item["media_type"], headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(item['filename'], safe='')}",
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
    })
