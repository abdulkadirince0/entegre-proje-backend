import logging
from hashlib import sha256
from uuid import UUID

import httpx
from fastapi import HTTPException

from app.core.config import settings


logger = logging.getLogger(__name__)
EVIDENCE_BUCKET = "consumer-case-evidence"
CASE_FIELDS = "id,title,status,reference_number,submitted_on,next_step,follow_up_on,created_at,updated_at"
EVIDENCE_FIELDS = "id,kind,filename,media_type,size_bytes,created_at"


def token_digest(token: str) -> str:
    return sha256(token.encode()).hexdigest()


async def request(method: str, path: str, *, allow_missing: bool = False, **kwargs) -> httpx.Response:
    key = settings.SUPABASE_KEY
    if not settings.SUPABASE_URL or not key:
        raise HTTPException(503, "Başvuru dosyası servisi yapılandırılmamış.")
    base = settings.SUPABASE_URL.rstrip("/").removesuffix("/rest/v1")
    headers = {"apikey": key}
    if not key.startswith("sb_secret_"):
        headers["Authorization"] = f"Bearer {key}"
    headers.update(kwargs.pop("headers", {}))
    try:
        async with httpx.AsyncClient(timeout=settings.REQUEST_TIMEOUT_SECONDS) as client:
            response = await client.request(method, f"{base}{path}", headers=headers, **kwargs)
            if allow_missing and response.status_code == 404:
                return response
            response.raise_for_status()
            return response
    except httpx.HTTPError as exc:
        logger.warning("Başvuru depolama isteği başarısız (%s).", type(exc).__name__)
        raise HTTPException(503, "Başvuru dosyası servisi şu anda yanıt veremiyor.") from exc


async def read_case(case_id: UUID, token: str) -> dict:
    response = await request("GET", "/rest/v1/consumer_cases", params={
        "id": f"eq.{case_id}", "access_token_hash": f"eq.{token_digest(token)}",
        "select": CASE_FIELDS, "limit": 1,
    })
    rows = response.json()
    if not rows:
        raise HTTPException(404, "Başvuru dosyası bulunamadı.")
    return rows[0]
