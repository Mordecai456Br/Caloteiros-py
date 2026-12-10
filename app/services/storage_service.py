from __future__ import annotations

import os
import re
from urllib.parse import quote
import uuid

import httpx

from app.core.config import settings
from app.core.exceptions import AppException


def upload_receipt_to_supabase(
    *,
    workspace_id: uuid.UUID,
    filename: str,
    content: bytes,
    content_type: str = "application/octet-stream",
) -> dict[str, str]:
    base_name = os.path.basename(filename.replace("\\", "/"))
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", base_name).strip("._")
    if not safe_name:
        safe_name = "receipt.bin"
    object_path = f"{workspace_id}/{uuid.uuid4()}-{safe_name}"
    encoded_path = quote(object_path, safe="/")
    public_url = (
        f"{settings.SUPABASE_URL.rstrip('/')}/storage/v1/object/public/"
        f"{settings.SUPABASE_STORAGE_BUCKET}/{encoded_path}"
    )

    if not settings.SUPABASE_SERVICE_ROLE_KEY:
        if settings.APP_ENV == "test":
            return {
                "receipt_key": object_path,
                "receipt_name": safe_name,
                "receipt_url": public_url,
            }
        raise AppException(
            status_code=503,
            code="STORAGE_NOT_CONFIGURED",
            message="Armazenamento de comprovantes não configurado.",
        )

    upload_url = (
        f"{settings.SUPABASE_URL.rstrip('/')}/storage/v1/object/"
        f"{settings.SUPABASE_STORAGE_BUCKET}/{encoded_path}"
    )
    headers = {
        "Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}",
        "apikey": settings.SUPABASE_SERVICE_ROLE_KEY,
        "Content-Type": content_type,
    }
    try:
        response = httpx.post(
            upload_url,
            content=content,
            headers=headers,
            timeout=10.0,
        )
        if response.status_code not in (200, 201):
            raise AppException(
                status_code=502,
                code="STORAGE_UPLOAD_FAILED",
                message="Falha ao enviar comprovante para o Supabase Storage.",
                details={"status": response.status_code},
            )
    except httpx.HTTPError as exc:
        raise AppException(
            status_code=502,
            code="STORAGE_UNAVAILABLE",
            message="Supabase Storage indisponível no momento.",
        ) from exc

    return {
        "receipt_key": object_path,
        "receipt_name": filename,
        "receipt_url": public_url,
    }
