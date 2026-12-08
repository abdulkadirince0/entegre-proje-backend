from typing import Annotated

from fastapi import APIRouter, Depends, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from . import service
from .schemas import AuthSession, LoginRequest, RegisterRequest, RegisterResponse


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
