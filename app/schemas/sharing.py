from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal
import uuid

from pydantic import BaseModel, Field


class SharePermissionsSchema(BaseModel):
    can_view: bool = True
    can_submit_payment: bool = True
    can_request_approval: bool = False


class ShareVisibilitySchema(BaseModel):
    show_installments: bool = True
    show_activities: bool = True
    show_interest: bool = True
    show_notes: bool = True


class ShareLinkCreate(BaseModel):
    target_type: Literal["loan", "entity", "group"]
    target_id: str
    title: str = Field(min_length=2, max_length=200)
    permissions: SharePermissionsSchema = Field(
        default_factory=SharePermissionsSchema
    )
    visibility: ShareVisibilitySchema = Field(
        default_factory=ShareVisibilitySchema
    )
    pin: str | None = Field(default=None, max_length=32)
    expires_at: date | None = None


class ShareLinkUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=200)
    permissions: SharePermissionsSchema | None = None
    visibility: ShareVisibilitySchema | None = None
    pin: str | None = Field(default=None, max_length=32)
    expires_at: date | None = None


class ShareLinkOut(BaseModel):
    id: uuid.UUID
    token: str
    target_type: str
    target_id: str
    title: str
    permissions: SharePermissionsSchema
    visibility: ShareVisibilitySchema
    has_pin: bool
    expires_at: date | None = None
    active: bool
    access_count: int
    created_at: datetime


class ShareUnlockRequest(BaseModel):
    pin: str = Field(min_length=1, max_length=32)


class ShareUnlockResponse(BaseModel):
    share_token: str


class PublicShareViewOut(BaseModel):
    title: str
    target_type: str
    permissions: SharePermissionsSchema
    visibility: ShareVisibilitySchema
    loans: list[dict]


class PublicPaymentSubmitRequest(BaseModel):
    loan_id: uuid.UUID
    amount: Decimal = Field(gt=0)
    method: Literal["pix", "ted", "boleto", "cash"] = "pix"
    receipt_name: str = "comprovante.pdf"
    receipt_url: str | None = None
    notes: str | None = None


class PublicLoanRequestCreate(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    principal_amount: Decimal = Field(gt=0)
    notes: str | None = None
