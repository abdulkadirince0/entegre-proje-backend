from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from . import service
from .schemas import AuthSession, LoginRequest, RefreshRequest, RegisterRequest, RegisterResponse


router = APIRouter(prefix="/auth", tags=["Kimlik Doğrulama"])
_bearer = HTTPBearer(scheme_name="SupabaseAccessToken", auto_error=False)


async def require_user_id(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> str:
    if credentials is None:
        raise service.unauthorized("Bu işlem için giriş yapın.")
    return await service.verified_user_id(credentials.credentials)


@router.post("/register", status_code=201, response_model=RegisterResponse, summary="E-posta ile kayıt ol")
async def register(request: RegisterRequest, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return await service.register(request)


@router.post("/login", response_model=AuthSession, summary="E-posta ve şifre ile giriş yap")
async def login(request: LoginRequest, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return await service.login(request)


@router.post(
    "/refresh",
    response_model=AuthSession,
    summary="Oturum tokenlarını yenile",
    description="Son refresh tokenı JSON gövdesinde gönderin. Dönen iki tokenı birlikte güncelleyin.",
    responses={
        401: {"description": "Oturum yenilenemedi. Tekrar giriş gerekir."},
        409: {"description": "Oturum yenileme çakıştı."},
        429: {"description": "Yenileme istek sınırı aşıldı."},
        502: {"description": "Kimlik doğrulama servisinden geçersiz yanıt alındı."},
        503: {"description": "Kimlik doğrulama servisi kullanılamıyor."},
    },
)
async def refresh(request: RefreshRequest, response: Response):
    response.headers["Cache-Control"] = "no-store"
    try:
        return await service.refresh(request)
    except HTTPException as exc:
        raise HTTPException(exc.status_code, exc.detail, headers={
            **(exc.headers or {}),
            "Cache-Control": "no-store",
        }) from exc
