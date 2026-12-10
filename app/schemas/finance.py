from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal
import uuid

from pydantic import BaseModel, Field


class InstallmentUiOut(BaseModel):
    id: int
    loan_id: uuid.UUID
    number: int
    due_date: date
    amount: Decimal
    paid_amount: Decimal
    status: str


class ActivityEventOut(BaseModel):
    id: uuid.UUID
    timestamp: datetime
    title: str
    description: str | None = None
    actor: str
    type: str


class LoanSnapshotOut(BaseModel):
    id: uuid.UUID
    saved_at: datetime
    title: str
    principal_amount: Decimal
    interest_rate: Decimal
    total_amount: Decimal
    modality: str
    frequency: str | None = None
    installments_count: int
    notes: str | None = None


class LoanDirectCreate(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    entity_id: uuid.UUID
    group_id: uuid.UUID | None = None
    category_id: uuid.UUID | None = None
    principal_amount: Decimal = Field(gt=0)
    interest_rate: Decimal | None = Field(default=None, ge=0, le=500)
    agreed_total: Decimal | None = Field(default=None, gt=0)
    modality: Literal["installments", "single"] = "installments"
    frequency: Literal["weekly", "biweekly", "monthly"] | None = "monthly"
    installments_count: int = Field(default=1, ge=1, le=60)
    first_due_date: date
    notes: str | None = None


class LoanFullUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=3, max_length=200)
    entity_id: uuid.UUID | None = None
    group_id: uuid.UUID | None = None
    category_id: uuid.UUID | None = None
    principal_amount: Decimal | None = Field(default=None, gt=0)
    interest_rate: Decimal | None = Field(default=None, ge=0, le=500)
    agreed_total: Decimal | None = Field(default=None, gt=0)
    modality: Literal["installments", "single"] | None = None
    frequency: Literal["weekly", "biweekly", "monthly"] | None = None
    installments_count: int | None = Field(default=None, ge=1, le=60)
    first_due_date: date | None = None
    notes: str | None = None


class LoanRejectRequest(BaseModel):
    reason: str | None = None


class LoanRevertStatusRequest(BaseModel):
    target_status: Literal["awaiting_approval", "active"]


class LoanUiOut(BaseModel):
    id: uuid.UUID
    code: str
    title: str
    entity_id: uuid.UUID
    group_id: uuid.UUID | None = None
    category_id: uuid.UUID | None = None
    principal_amount: Decimal
    interest_rate: Decimal
    total_amount: Decimal
    outstanding_balance: Decimal
    modality: str
    frequency: str | None = None
    installments_count: int
    start_date: date
    next_due_date: date
    status: str
    notes: str | None = None
    archived_at: str | None = None
    purge_at: date | None = None
    previous_status: str | None = None
    installments: list[InstallmentUiOut] = Field(default_factory=list)
    activities: list[ActivityEventOut] = Field(default_factory=list)
    previous_versions: list[LoanSnapshotOut] = Field(default_factory=list)


class PaymentRegisterRequest(BaseModel):
    loan_id: uuid.UUID
    amount: Decimal = Field(gt=0)
    method: Literal["pix", "ted", "cash", "boleto"] = "pix"
    paid_at: date | None = None
    receipt_name: str | None = None
    receipt_url: str | None = None
    notes: str | None = None


class PaymentReviewRequest(BaseModel):
    decision: Literal["confirmed", "rejected"]
    review_notes: str | None = None


class PaymentStatusChangeRequest(BaseModel):
    status: Literal[
        "pending_confirmation", "confirmed", "rejected", "reversed"
    ]
    reason: str | None = None


class PaymentUiOut(BaseModel):
    id: uuid.UUID
    code: str
    loan_id: uuid.UUID
    entity_id: uuid.UUID | None = None
    amount: Decimal
    paid_at: date | None = None
    reported_at: datetime
    method: str
    status: str
    receipt_name: str | None = None
    receipt_url: str | None = None
    notes: str | None = None
    review_notes: str | None = None
    activities: list[ActivityEventOut] = Field(default_factory=list)


class DashboardOut(BaseModel):
    receivable: Decimal
    received: Decimal
    overdue: Decimal
    active_loans_count: int
    pending_payments_count: int
    pending_loans_count: int
    pending_accounts_count: int
    monthly_series: list[dict]


class GlobalSearchOut(BaseModel):
    loans: list[dict]
    payments: list[dict]
    entities: list[dict]
    groups: list[dict]
