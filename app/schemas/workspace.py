from __future__ import annotations

from datetime import datetime
import uuid

from pydantic import BaseModel, Field, field_validator


def _strip_str(value: object) -> object:
    return value.strip() if isinstance(value, str) else value


class GroupCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    description: str = Field(default="", max_length=500)

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, v: object) -> object:
        return _strip_str(v)


class GroupUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    description: str | None = Field(default=None, max_length=500)

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, v: object) -> object:
        return _strip_str(v)


class GroupOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str
    member_count: int = 0
    created_at: datetime


class CategoryCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    description: str | None = Field(default=None, max_length=500)

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, v: object) -> object:
        return _strip_str(v)


class CategoryUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    description: str | None = Field(default=None, max_length=500)

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, v: object) -> object:
        return _strip_str(v)


class CategoryOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None = None
    created_at: datetime


class EntityCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    document: str = Field(default="", max_length=32)
    phone: str = Field(default="", max_length=30)
    email: str = Field(default="", max_length=120)
    group_id: uuid.UUID | None = None

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, v: object) -> object:
        return _strip_str(v)


class EntityUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    document: str | None = Field(default=None, max_length=32)
    phone: str | None = Field(default=None, max_length=30)
    email: str | None = Field(default=None, max_length=120)
    group_id: uuid.UUID | None = None

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, v: object) -> object:
        return _strip_str(v)


class EntityOut(BaseModel):
    id: uuid.UUID
    name: str
    document: str
    phone: str
    email: str
    group_id: uuid.UUID | None = None
    created_at: datetime


class NotificationOut(BaseModel):
    id: uuid.UUID
    type: str
    title: str
    description: str
    target_path: str
    read: bool
    created_at: datetime
