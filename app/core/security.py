from __future__ import annotations

import base64
import binascii
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import secrets
import uuid

from fastapi import Depends, Header
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.exceptions import AppException
from app.models.auth import AuthAccount


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        100_000,
    )
    return f"{salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        salt, expected_hex = stored_hash.split("$", 1)
    except ValueError:
        return False
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        100_000,
    )
    return hmac.compare_digest(dk.hex(), expected_hex)


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def create_jwt(payload: dict, expires_delta: timedelta) -> str:
    header = {"alg": "HS256", "typ": "JWT"}
    now = datetime.now(timezone.utc)
    body = {
        **payload,
        "iat": int(now.timestamp()),
        "exp": int((now + expires_delta).timestamp()),
    }
    header_b64 = _b64url_encode(
        json.dumps(header, separators=(",", ":")).encode("utf-8")
    )
    payload_b64 = _b64url_encode(
        json.dumps(body, separators=(",", ":")).encode("utf-8")
    )
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    sig = hmac.new(
        settings.JWT_SECRET.encode("utf-8"),
        signing_input,
        hashlib.sha256,
    ).digest()
    return f"{header_b64}.{payload_b64}.{_b64url_encode(sig)}"


def decode_jwt(token: str) -> dict:
    try:
        header_b64, payload_b64, sig_b64 = token.split(".")
    except ValueError as exc:
        raise AppException(
            status_code=401,
            code="INVALID_TOKEN",
            message="Token de autenticação inválido.",
        ) from exc

    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    expected_sig = hmac.new(
        settings.JWT_SECRET.encode("utf-8"),
        signing_input,
        hashlib.sha256,
    ).digest()
    try:
        decoded_sig = _b64url_decode(sig_b64)
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except (
        binascii.Error,
        ValueError,
        TypeError,
        UnicodeDecodeError,
        json.JSONDecodeError,
    ) as exc:
        raise AppException(
            status_code=401,
            code="INVALID_TOKEN",
            message="Token de autenticação inválido.",
        ) from exc

    if not hmac.compare_digest(decoded_sig, expected_sig):
        raise AppException(
            status_code=401,
            code="INVALID_TOKEN",
            message="Assinatura de token inválida.",
        )

    exp = payload.get("exp")
    if exp is None or datetime.now(timezone.utc).timestamp() > float(exp):
        raise AppException(
            status_code=401,
            code="TOKEN_EXPIRED",
            message="Sessão expirada. Faça login novamente.",
        )
    return payload


def get_current_account(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> AuthAccount:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise AppException(
            status_code=401,
            code="UNAUTHORIZED",
            message="Autenticação necessária.",
        )
    token = authorization.split(" ", 1)[1].strip()
    payload = decode_jwt(token)
    account_id = payload.get("sub")
    if not account_id:
        raise AppException(
            status_code=401,
            code="INVALID_TOKEN",
            message="Token inválido.",
        )
    try:
        account_uuid = uuid.UUID(str(account_id))
    except ValueError as exc:
        raise AppException(
            status_code=401,
            code="INVALID_TOKEN",
            message="Token inválido.",
        ) from exc
    account = db.get(AuthAccount, account_uuid)
    if not account or account.status != "active":
        raise AppException(
            status_code=403,
            code="ACCOUNT_SUSPENDED",
            message="Conta suspensa ou inativa.",
        )
    return account


def require_admin(
    account: AuthAccount = Depends(get_current_account),
) -> AuthAccount:
    if account.role != "admin":
        raise AppException(
            status_code=403,
            code="FORBIDDEN",
            message="Apenas administradores podem realizar esta ação.",
        )
    return account


def require_global_admin(
    account: AuthAccount = Depends(get_current_account),
) -> AuthAccount:
    if account.role != "admin" or not account.is_global_admin:
        raise AppException(
            status_code=403,
            code="FORBIDDEN",
            message="Apenas administradores globais podem realizar esta ação.",
        )
    return account
