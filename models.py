from typing import Optional
from pydantic import BaseModel, field_validator


class ConfigIn(BaseModel):
    email: str
    token: str
    token_type: str = "aas-token"
    device: str = ""

    @field_validator("token_type")
    @classmethod
    def validate_token_type(cls, v: str) -> str:
        allowed = {"aas-token", "auth-token"}
        if v not in allowed:
            raise ValueError(f"token_type must be one of: {', '.join(sorted(allowed))}")
        return v

    @field_validator("email")
    @classmethod
    def validate_email(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("email cannot be empty")
        return v

    @field_validator("token")
    @classmethod
    def validate_token(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("token cannot be empty")
        return v


class ConfigOut(BaseModel):
    configured: bool
    email: str
    token_masked: str
    token_type: str
    device: str


class GenerateTokenIn(BaseModel):
    email: str
    password: str
    device: str = "hero2lte"


class ExchangeOAuthIn(BaseModel):
    email: str
    oauthToken: str


class ExchangeEmbeddedIn(BaseModel):
    email: str
    embeddedToken: str


class DownloadIn(BaseModel):
    package: str
    version: str = ""
    device: str = ""


class BulkDownloadIn(BaseModel):
    packages: list[str]
    version: str = ""
    device: str = ""


class ListVersionsIn(BaseModel):
    package: str


class ApkFile(BaseModel):
    name: str
    path: str
    size: int
    modified: int


class QueueItem(BaseModel):
    pkg: str
    status: str
    error: str
