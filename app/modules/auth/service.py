from uuid import UUID

import httpx
from fastapi import HTTPException
from pydantic import ValidationError

from app.core.config import settings
from .schemas import AuthSession, AuthUser, LoginRequest, RefreshRequest, RegisterRequest, RegisterResponse


_REFRESH_ENDPOINT = "token?grant_type=refresh_token"


def unauthorized(detail: str) -> HTTPException:
    return HTTPException(401, detail, headers={"WWW-Authenticate": "Bearer"})


async def _auth_request(
    method: str, endpoint: str, *, data: dict | None = None, token: str | None = None,
) -> dict:
    if not settings.SUPABASE_URL or not settings.SUPABASE_AUTH_PUBLIC_KEY:
        raise HTTPException(503, "Kimlik doğrulama servisi yapılandırılmamış.")
    base = settings.SUPABASE_URL.rstrip("/").removesuffix("/rest/v1")
    headers = {"apikey": settings.SUPABASE_AUTH_PUBLIC_KEY}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        async with httpx.AsyncClient(timeout=settings.REQUEST_TIMEOUT_SECONDS) as client:
            response = await client.request(method, f"{base}/auth/v1/{endpoint}", json=data, headers=headers)
    except httpx.RequestError as exc:
        raise HTTPException(503, "Kimlik doğrulama servisi şu anda yanıt veremiyor.") from exc

    if response.status_code == 429:
        raise HTTPException(429, "Çok fazla deneme yapıldı. Biraz sonra tekrar deneyin.")
    if response.status_code >= 500:
        raise HTTPException(503, "Kimlik doğrulama servisi şu anda yanıt veremiyor.")
    if token and response.status_code in (400, 401, 403):
        raise unauthorized("Oturum geçersiz veya süresi dolmuş.")
    try:
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("invalid response")
    except ValueError as exc:
        raise HTTPException(502, "Kimlik doğrulama servisi geçersiz yanıt verdi.") from exc
    if response.is_success:
        return payload
    if endpoint == _REFRESH_ENDPOINT:
        error_code = payload.get("error_code")
        if response.status_code == 409 or error_code == "conflict":
            raise HTTPException(409, "Oturum yenileme çakıştı. Biraz sonra tekrar deneyin.")
        if error_code == "request_timeout":
            raise HTTPException(503, "Kimlik doğrulama servisi şu anda yanıt veremiyor.")
        if response.status_code in (400, 401, 403, 422) or error_code in (
            "refresh_token_not_found", "refresh_token_already_used", "session_expired", "session_not_found",
        ):
            raise unauthorized("Oturum yenilenemedi. Tekrar giriş yapın.")
        raise HTTPException(502, "Oturum yenileme isteği tamamlanamadı.")
    if endpoint.startswith("token") and response.status_code in (400, 401, 403, 422):
        if payload.get("error_code") == "email_not_confirmed":
            raise HTTPException(403, "Önce e-posta adresini doğrulayın.")
        raise unauthorized("E-posta veya şifre hatalı.")
    if endpoint == "signup" and response.status_code in (400, 422):
        error_code = payload.get("error_code")
        if error_code in ("user_already_exists", "email_exists"):
            raise HTTPException(409, "Bu e-posta adresi zaten kayıtlı.")
        if error_code == "email_address_invalid":
            raise HTTPException(400, "Geçersiz veya kabul edilmeyen e-posta adresi.")
        if error_code == "weak_password":
            raise HTTPException(400, "Şifre güvenlik gereksinimlerini karşılamıyor.")
        if error_code == "signup_disabled":
            raise HTTPException(403, "Yeni kullanıcı kaydı şu anda kapalı.")
        raise HTTPException(400, "Kayıt tamamlanamadı. Bilgilerinizi kontrol edin.")
    raise HTTPException(502, "Kimlik doğrulama isteği tamamlanamadı.")


def _user(payload: dict) -> AuthUser:
    metadata = payload.get("user_metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    return AuthUser(
        id=payload.get("id"), email=payload.get("email"), full_name=metadata.get("full_name"),
        age=metadata.get("age"), gender=metadata.get("gender"),
    )


def _session(payload: dict, user: AuthUser) -> AuthSession:
    return AuthSession.model_validate({**payload, "user": user})


async def register(request: RegisterRequest) -> RegisterResponse:
    payload = await _auth_request("POST", "signup", data={
        "email": request.email, "password": request.password.get_secret_value(),
        "data": {"full_name": request.full_name, "age": request.age, "gender": request.gender},
    })
    try:
        user = _user(payload.get("user") or payload)
        session = _session(payload, user) if payload.get("access_token") else None
        return RegisterResponse(user=user, session=session, email_confirmation_required=session is None)
    except (ValidationError, AttributeError) as exc:
        raise HTTPException(502, "Kayıt yanıtı okunamadı.") from exc


async def login(request: LoginRequest) -> AuthSession:
    payload = await _auth_request("POST", "token?grant_type=password", data={
        "email": request.email, "password": request.password.get_secret_value(),
    })
    return _read_session(payload)


async def refresh(request: RefreshRequest) -> AuthSession:
    payload = await _auth_request("POST", _REFRESH_ENDPOINT, data={
        "refresh_token": request.refresh_token.get_secret_value(),
    })
    return _read_session(payload)


def _read_session(payload: dict) -> AuthSession:
    try:
        return _session(payload, _user(payload.get("user") or {}))
    except (ValidationError, AttributeError) as exc:
        raise HTTPException(502, "Oturum yanıtı okunamadı.") from exc


async def verified_user_id(token: str) -> str:
    payload = await _auth_request("GET", "user", token=token)
    try:
        return str(UUID(str(payload.get("id"))))
    except ValueError as exc:
        raise unauthorized("Oturum kullanıcısı doğrulanamadı.") from exc
