from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, Field, SecretStr, StringConstraints, field_validator


Email = Annotated[str, StringConstraints(
    strip_whitespace=True, max_length=254, pattern=r"^[^\s@]+@[^\s@.]+(?:\.[^\s@.]+)+$",
)]
ProfileText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class LoginRequest(BaseModel):
    email: Email = Field(examples=["kullanici@gmail.com"])
    password: SecretStr = Field(min_length=1, max_length=256, examples=["GucluSifre123!"])


class RefreshRequest(BaseModel):
    refresh_token: SecretStr = Field(
        min_length=1, max_length=4096, description="Girişten veya son yenilemeden dönen refresh token",
    )

    @field_validator("refresh_token")
    @classmethod
    def reject_blank_token(cls, token: SecretStr) -> SecretStr:
        if not token.get_secret_value().strip():
            raise ValueError("Refresh token boş olamaz.")
        return token


class RegisterRequest(LoginRequest):
    full_name: ProfileText = Field(examples=["Ahmet Yılmaz"])
    age: int = Field(ge=1, le=120, strict=True, examples=[25])
    gender: ProfileText = Field(examples=["belirtmek istemiyorum"])
    password: SecretStr = Field(min_length=8, max_length=256, examples=["GucluSifre123!"])


class AuthUser(BaseModel):
    id: UUID
    email: str | None = None
    full_name: str | None = None
    age: int | None = None
    gender: str | None = None


class AuthSession(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int
    user: AuthUser


class RegisterResponse(BaseModel):
    user: AuthUser
    session: AuthSession | None = None
    email_confirmation_required: bool
