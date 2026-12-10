from __future__ import annotations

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
    safe_name = filename.replace(" ", "_")
    object_path = f"{workspace_id}/{uuid.uuid4()}-{safe_name}"
    public_url = (
        f"{settings.SUPABASE_URL.rstrip('/')}/storage/v1/object/public/"
        f"{settings.SUPABASE_STORAGE_BUCKET}/{object_path}"
    )

    if not settings.SUPABASE_SERVICE_ROLE_KEY:
        # Local/test fallback when service role key is not configured
        return {
            "receipt_key": object_path,
            "receipt_name": filename,
            "receipt_url": public_url,
        }

    upload_url = (
        f"{settings.SUPABASE_URL.rstrip('/')}/storage/v1/object/"
        f"{settings.SUPABASE_STORAGE_BUCKET}/{object_path}"
    )
    headers = {
        "Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}",
        "apikey": settings.SUPABASE_SERVICE_ROLE_KEY,
        "Content-Type": content_type,
        "x-upsert": "true",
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
