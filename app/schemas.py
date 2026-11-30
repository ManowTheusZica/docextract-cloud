from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, EmailStr, Field


class UserCreate(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class UserOut(BaseModel):
    id: int
    email: EmailStr

    model_config = {"from_attributes": True}


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class FieldOut(BaseModel):
    key: str
    value: str
    confidence: float

    model_config = {"from_attributes": True}


class DocumentOut(BaseModel):
    id: int
    filename: str
    sha256: str | None = None
    size_bytes: int = 0
    status: str
    pages: int
    text_chars: int
    error: str | None = None
    created_at: datetime
    fields: list[FieldOut] = []

    model_config = {"from_attributes": True}


class JobOut(BaseModel):
    id: int
    document_id: int
    status: str
    error: str | None = None
    created_at: datetime
    finished_at: datetime | None = None

    model_config = {"from_attributes": True}


# ------------------------------------------------------------------ v3: SaaS


class OrgCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)


class OrgOut(BaseModel):
    id: int
    name: str
    slug: str
    plan: str
    role: str | None = None

    model_config = {"from_attributes": True}


class OrgUpdate(BaseModel):
    name: str = Field(min_length=2, max_length=120)


class MemberOut(BaseModel):
    user_id: int
    email: EmailStr
    role: str
    created_at: datetime


class MemberUpdate(BaseModel):
    role: str


class InviteCreate(BaseModel):
    email: EmailStr
    role: str = "member"


class InviteOut(BaseModel):
    id: int
    email: EmailStr
    role: str
    expires_at: datetime
    accepted_at: datetime | None = None
    token: str | None = None  # devolvido apenas na criacao


class InviteAccept(BaseModel):
    token: str


class ApiKeyCreate(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    role: str = "member"


class ApiKeyOut(BaseModel):
    id: int
    name: str
    prefix: str
    role: str
    created_at: datetime
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None

    model_config = {"from_attributes": True}


class ApiKeyCriada(ApiKeyOut):
    key: str


class WebhookCreate(BaseModel):
    url: str = Field(min_length=8, max_length=500)
    events: str = "document.processed"


class WebhookUpdate(BaseModel):
    url: str | None = None
    events: str | None = None
    active: bool | None = None


class WebhookOut(BaseModel):
    id: int
    url: str
    events: str
    active: bool
    last_status: int | None = None
    secret: str

    model_config = {"from_attributes": True}


class DeliveryOut(BaseModel):
    id: int
    event: str
    status_code: int | None = None
    ok: bool
    attempts: int
    error: str | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class CheckoutIn(BaseModel):
    plano: str = "pro"
