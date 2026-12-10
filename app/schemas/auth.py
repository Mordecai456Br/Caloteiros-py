from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
import uuid

from pydantic import BaseModel, Field

EmailField = Annotated[
    str,
    Field(
        min_length=5,
        max_length=160,
        pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$",
    ),
]


class RegisterRequest(BaseModel):
    name: str = Field(min_length=3, max_length=120)
    email: EmailField
    phone: str = Field(default="", max_length=30)
    password: str = Field(min_length=6, max_length=128)


class LoginRequest(BaseModel):
    email: EmailField
    password: str = Field(min_length=1)


class RefreshRequest(BaseModel):
    refresh_token: str


class LogoutRequest(BaseModel):
    refresh_token: str


class UserAccountOut(BaseModel):
    id: uuid.UUID
    name: str
    email: str
    phone: str
    role: Literal["admin", "debtor"]
    linked_entity_id: uuid.UUID | None = None
    workspace_id: uuid.UUID
    status: str


class AuthResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    user: UserAccountOut


class UpdateProfileRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    email: EmailField | None = None
    phone: str | None = Field(default=None, max_length=30)


class AccountRequestOut(BaseModel):
    id: uuid.UUID
    name: str
    email: str
    phone: str
    status: Literal["pending", "approved", "rejected"]
    requested_at: datetime
    reviewed_at: datetime | None = None


class WorkspaceMemberOut(BaseModel):
    id: uuid.UUID
    name: str
    email: str
    role: Literal["admin", "editor", "viewer"]
    status: Literal["active", "pending"]
    invited_at: datetime


class InviteMemberRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: EmailField
    role: Literal["admin", "editor", "viewer"] = "editor"


class UpdateMemberRoleRequest(BaseModel):
    role: Literal["admin", "editor", "viewer"]
