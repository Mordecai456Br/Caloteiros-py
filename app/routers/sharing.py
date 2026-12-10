from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import secrets
import uuid

from fastapi import APIRouter, Depends, Header, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.exceptions import AppException
from app.core.security import (
    create_jwt,
    decode_jwt,
    hash_password,
    require_admin,
    verify_password,
)
from app.models.auth import AuthAccount
from app.models.loan import Loan, LoanStatus
from app.models.payment import Payment
from app.models.sharing import ActivityEvent, Notification, ShareLink
from app.models.taxonomy import Group
from app.models.user import User
from app.schemas.sharing import (
    PublicLoanRequestCreate,
    PublicPaymentSubmitRequest,
    PublicShareViewOut,
    ShareLinkCreate,
    ShareLinkOut,
    ShareLinkUpdate,
    SharePermissionsSchema,
    ShareUnlockRequest,
    ShareUnlockResponse,
    ShareVisibilitySchema,
)
from app.services.finance_engine import (
    q2,
    rebuild_installments,
    record_activity,
)

router = APIRouter(tags=["sharing"])


def _to_share_out(link: ShareLink) -> ShareLinkOut:
    return ShareLinkOut(
        id=link.id,
        token=link.token,
        target_type=link.target_type,
        target_id=link.target_id,
        title=link.title,
        permissions=SharePermissionsSchema.model_validate_json(
            link.permissions_json
        ),
        visibility=ShareVisibilitySchema.model_validate_json(
            link.visibility_json
        ),
        has_pin=bool(link.pin_hash),
        expires_at=link.expires_at,
        active=link.active,
        access_count=link.access_count,
        created_at=link.created_at,
    )


def _resolve_share_link(
    db: Session, token: str
) -> tuple[ShareLink, SharePermissionsSchema, ShareVisibilitySchema]:
    link = db.scalar(select(ShareLink).where(ShareLink.token == token))
    if not link:
        raise AppException(
            status_code=404,
            code="SHARE_LINK_NOT_FOUND",
            message="Link de compartilhamento não encontrado.",
        )
    if not link.active:
        raise AppException(
            status_code=403,
            code="SHARE_LINK_INACTIVE",
            message="Este link de compartilhamento foi desativado.",
        )
    if link.expires_at and link.expires_at < date.today():
        raise AppException(
            status_code=403,
            code="SHARE_LINK_EXPIRED",
            message="Este link de compartilhamento expirou.",
        )
    perms = SharePermissionsSchema.model_validate_json(link.permissions_json)
    vis = ShareVisibilitySchema.model_validate_json(link.visibility_json)
    return link, perms, vis


def _verify_share_unlock(link: ShareLink, x_share_token: str | None) -> None:
    if not link.pin_hash:
        return
    if not x_share_token:
        raise AppException(
            status_code=401,
            code="SHARE_PIN_REQUIRED",
            message="PIN necessário para acessar este link.",
        )
    payload = decode_jwt(x_share_token)
    if (
        payload.get("type") != "share_unlock"
        or payload.get("share_token") != link.token
        or payload.get("pin_version") != link.pin_version
    ):
        raise AppException(
            status_code=401,
            code="INVALID_SHARE_TOKEN",
            message="Token de desbloqueio inválido para este link.",
        )


def _validate_share_target(
    db: Session, workspace_id: uuid.UUID, target_type: str, target_id: str
) -> uuid.UUID:
    try:
        target_uuid = uuid.UUID(target_id)
    except ValueError as exc:
        raise AppException(
            status_code=422,
            code="INVALID_TARGET_ID",
            message="Identificador de destino inválido.",
        ) from exc

    if target_type == "loan":
        found = db.scalar(
            select(Loan.id).where(
                Loan.id == target_uuid,
                Loan.workspace_id == workspace_id,
                Loan.archived_at.is_(None),
            )
        )
    elif target_type == "entity":
        found = db.scalar(
            select(User.id).where(
                User.id == target_uuid,
                User.workspace_id == workspace_id,
            )
        )
    elif target_type == "group":
        found = db.scalar(
            select(Group.id).where(
                Group.id == target_uuid,
                Group.workspace_id == workspace_id,
            )
        )
    else:
        found = None

    if not found:
        raise AppException(
            status_code=404,
            code="SHARE_TARGET_NOT_FOUND",
            message="Recurso alvo não encontrado neste workspace.",
        )
    return target_uuid


def _target_loans(db: Session, link: ShareLink) -> list[Loan]:
    stmt = select(Loan).where(
        Loan.workspace_id == link.workspace_id,
        Loan.archived_at.is_(None),
    )
    try:
        target_uuid = uuid.UUID(link.target_id)
    except ValueError:
        return []

    if link.target_type == "loan":
        stmt = stmt.where(Loan.id == target_uuid)
    elif link.target_type == "entity":
        stmt = stmt.where(Loan.entity_id == target_uuid)
    elif link.target_type == "group":
        stmt = stmt.where(Loan.group_id == target_uuid)
    else:
        return []

    return list(db.scalars(stmt.order_by(Loan.load_date.desc())))


# ---------------------------------------------------------------------------
# Admin Share Link CRUD
# ---------------------------------------------------------------------------


@router.get("/share-links", response_model=list[ShareLinkOut])
def list_share_links(
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rows = list(
        db.scalars(
            select(ShareLink)
            .where(ShareLink.workspace_id == account.workspace_id)
            .order_by(ShareLink.created_at.desc())
        )
    )
    return [_to_share_out(r) for r in rows]


@router.post(
    "/share-links",
    response_model=ShareLinkOut,
    status_code=status.HTTP_201_CREATED,
)
def create_share_link(
    payload: ShareLinkCreate,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    _validate_share_target(
        db, account.workspace_id, payload.target_type, payload.target_id
    )
    token = secrets.token_urlsafe(12)
    pin_hash = (
        hash_password(payload.pin.strip())
        if payload.pin and payload.pin.strip()
        else None
    )
    link = ShareLink(
        workspace_id=account.workspace_id,
        token=token,
        target_type=payload.target_type,
        target_id=payload.target_id,
        title=payload.title.strip(),
        permissions_json=payload.permissions.model_dump_json(),
        visibility_json=payload.visibility.model_dump_json(),
        pin_hash=pin_hash,
        expires_at=payload.expires_at,
        active=True,
    )
    db.add(link)
    db.commit()
    db.refresh(link)
    return _to_share_out(link)


@router.patch("/share-links/{link_id}", response_model=ShareLinkOut)
def update_share_link(
    link_id: uuid.UUID,
    payload: ShareLinkUpdate,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    link = db.scalar(
        select(ShareLink).where(
            ShareLink.id == link_id,
            ShareLink.workspace_id == account.workspace_id,
        )
    )
    if not link:
        raise AppException(
            status_code=404,
            code="SHARE_LINK_NOT_FOUND",
            message="Link não encontrado.",
        )

    data = payload.model_dump(exclude_unset=True)
    if "title" in data and data["title"] is not None:
        link.title = data["title"].strip()
    if "permissions" in data and payload.permissions is not None:
        link.permissions_json = payload.permissions.model_dump_json()
    if "visibility" in data and payload.visibility is not None:
        link.visibility_json = payload.visibility.model_dump_json()
    if "expires_at" in data:
        link.expires_at = data["expires_at"]
    if "pin" in data:
        raw_pin = (data["pin"] or "").strip()
        link.pin_hash = hash_password(raw_pin) if raw_pin else None
        link.pin_version += 1
        link.failed_pin_attempts = 0
        link.locked_until = None

    db.commit()
    db.refresh(link)
    return _to_share_out(link)


@router.post("/share-links/{link_id}/toggle", response_model=ShareLinkOut)
def toggle_share_link(
    link_id: uuid.UUID,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    link = db.scalar(
        select(ShareLink).where(
            ShareLink.id == link_id,
            ShareLink.workspace_id == account.workspace_id,
        )
    )
    if not link:
        raise AppException(
            status_code=404,
            code="SHARE_LINK_NOT_FOUND",
            message="Link não encontrado.",
        )
    link.active = not link.active
    db.commit()
    db.refresh(link)
    return _to_share_out(link)


@router.delete("/share-links/{link_id}")
def delete_share_link(
    link_id: uuid.UUID,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    link = db.scalar(
        select(ShareLink).where(
            ShareLink.id == link_id,
            ShareLink.workspace_id == account.workspace_id,
        )
    )
    if not link:
        raise AppException(
            status_code=404,
            code="SHARE_LINK_NOT_FOUND",
            message="Link não encontrado.",
        )
    db.delete(link)
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------------------
# Public Portal
# ---------------------------------------------------------------------------


@router.post(
    "/public/share/{token}/unlock", response_model=ShareUnlockResponse
)
def unlock_share_link(
    token: str,
    payload: ShareUnlockRequest,
    db: Session = Depends(get_db),
):
    link, _, _ = _resolve_share_link(db, token)
    now = datetime.now(timezone.utc)
    if link.locked_until is not None:
        locked_until = (
            link.locked_until.replace(tzinfo=timezone.utc)
            if link.locked_until.tzinfo is None
            else link.locked_until
        )
        if locked_until > now:
            raise AppException(
                status_code=401,
                code="INVALID_PIN",
                message="PIN incorreto ou bloqueado temporariamente.",
            )

    if link.pin_hash and not verify_password(
        payload.pin.strip(), link.pin_hash
    ):
        link.failed_pin_attempts += 1
        if link.failed_pin_attempts >= 5:
            link.locked_until = now + timedelta(minutes=15)
        db.commit()
        raise AppException(
            status_code=401,
            code="INVALID_PIN",
            message="PIN incorreto ou bloqueado temporariamente.",
        )

    if link.failed_pin_attempts or link.locked_until is not None:
        link.failed_pin_attempts = 0
        link.locked_until = None
        db.commit()

    share_token = create_jwt(
        {
            "type": "share_unlock",
            "share_token": link.token,
            "pin_version": link.pin_version,
        },
        timedelta(minutes=settings.SHARE_TOKEN_EXPIRE_MINUTES),
    )
    return ShareUnlockResponse(share_token=share_token)


@router.get("/public/share/{token}", response_model=PublicShareViewOut)
def view_public_share(
    token: str,
    x_share_token: str | None = Header(default=None, alias="X-Share-Token"),
    db: Session = Depends(get_db),
):
    link, perms, vis = _resolve_share_link(db, token)
    _verify_share_unlock(link, x_share_token)
    if not perms.can_view:
        raise AppException(
            status_code=403,
            code="FORBIDDEN",
            message="Este link não permite visualização.",
        )

    link.access_count += 1
    db.commit()

    loans = _target_loans(db, link)
    serialized_loans: list[dict] = []
    for ln in loans:
        outstanding = q2(
            max(
                Decimal("0.00"),
                Decimal(str(ln.total_to_receive))
                - Decimal(str(ln.amount_received or 0)),
            )
        )
        item: dict = {
            "id": str(ln.id),
            "code": ln.code,
            "title": ln.title,
            "principal_amount": float(ln.principal_amount),
            "total_amount": float(ln.total_to_receive),
            "outstanding_balance": float(outstanding),
            "status": ln.ui_status,
            "modality": ln.modality,
        }
        if vis.show_interest:
            item["interest_rate"] = float(ln.interest_rate)
        if vis.show_notes:
            item["notes"] = ln.notes
        if vis.show_installments:
            sorted_insts = sorted(ln.installments, key=lambda x: x.number)
            item["installments"] = [
                {
                    "id": i.id,
                    "number": i.number,
                    "due_date": i.due_date.isoformat(),
                    "amount": float(i.amount),
                    "paid_amount": float(i.paid_amount),
                    "status": i.ui_status,
                }
                for i in sorted_insts
            ]
        if vis.show_activities:
            acts = list(
                db.scalars(
                    select(ActivityEvent)
                    .where(
                        ActivityEvent.subject_type == "loan",
                        ActivityEvent.subject_id == str(ln.id),
                    )
                    .order_by(ActivityEvent.created_at.desc())
                )
            )
            item["activities"] = [
                {
                    "id": str(a.id),
                    "timestamp": a.created_at.isoformat(),
                    "title": a.title,
                    "description": a.description,
                }
                for a in acts
            ]
        serialized_loans.append(item)

    return PublicShareViewOut(
        title=link.title,
        target_type=link.target_type,
        permissions=perms,
        visibility=vis,
        loans=serialized_loans,
    )


@router.post(
    "/public/share/{token}/payments",
    status_code=status.HTTP_201_CREATED,
)
def submit_public_payment(
    token: str,
    payload: PublicPaymentSubmitRequest,
    x_share_token: str | None = Header(default=None, alias="X-Share-Token"),
    db: Session = Depends(get_db),
):
    link, perms, _ = _resolve_share_link(db, token)
    _verify_share_unlock(link, x_share_token)
    if not perms.can_submit_payment:
        raise AppException(
            status_code=403,
            code="FORBIDDEN",
            message="Este link não permite informar pagamentos.",
        )

    loans = _target_loans(db, link)
    loan = next((ln for ln in loans if ln.id == payload.loan_id), None)
    if not loan:
        raise AppException(
            status_code=404,
            code="LOAN_NOT_FOUND",
            message="Empréstimo não pertence a este compartilhamento.",
        )

    code = f"PAG-{secrets.randbelow(9000) + 1000}"
    payment = Payment(
        workspace_id=link.workspace_id,
        loan_id=loan.id,
        entity_id=loan.entity_id,
        code=code,
        amount=q2(payload.amount),
        received_at=date.today(),
        method=payload.method,
        status="pending_confirmation",
        receipt_name=payload.receipt_name,
        receipt_url=payload.receipt_url,
        receipt_key="",
        sender_pix_key="",
        description=payload.notes,
    )
    db.add(payment)
    db.flush()

    record_activity(
        db,
        workspace_id=link.workspace_id,
        subject_type="payment",
        subject_id=str(payment.id),
        title="Pagamento informado via link público",
        description=f"Valor: R$ {payment.amount}",
        actor="Devedor (Link)",
        event_type="info",
    )
    db.add(
        Notification(
            workspace_id=link.workspace_id,
            type="payment_reported",
            title="Pagamento informado via portal",
            description=(
                f"{payment.code} (R$ {payment.amount}) aguarda confirmação."
            ),
            target_path=f"/payments/{payment.id}/review",
            read=False,
        )
    )
    db.commit()
    db.refresh(payment)
    return {
        "id": str(payment.id),
        "code": payment.code,
        "status": payment.status,
    }


@router.post(
    "/public/share/{token}/loan-requests",
    status_code=status.HTTP_201_CREATED,
)
def submit_public_loan_request(
    token: str,
    payload: PublicLoanRequestCreate,
    x_share_token: str | None = Header(default=None, alias="X-Share-Token"),
    db: Session = Depends(get_db),
):
    link, perms, _ = _resolve_share_link(db, token)
    _verify_share_unlock(link, x_share_token)
    if not perms.can_request_approval:
        raise AppException(
            status_code=403,
            code="FORBIDDEN",
            message="Este link não permite solicitar empréstimos.",
        )

    target_uuid = _validate_share_target(
        db, link.workspace_id, link.target_type, link.target_id
    )
    entity_id: uuid.UUID | None = None
    group_id: uuid.UUID | None = None
    if link.target_type == "entity":
        entity_id = target_uuid
    elif link.target_type == "loan":
        ref = db.get(Loan, target_uuid)
        entity_id = ref.entity_id if ref else None
        group_id = ref.group_id if ref else None
    elif link.target_type == "group":
        group_id = target_uuid
        if payload.requester_entity_id is None:
            raise AppException(
                status_code=422,
                code="REQUESTER_ENTITY_REQUIRED",
                message="Informe qual pessoa do grupo está solicitando.",
            )
        member = db.scalar(
            select(User).where(
                User.id == payload.requester_entity_id,
                User.workspace_id == link.workspace_id,
                User.group_id == group_id,
            )
        )
        if not member:
            raise AppException(
                status_code=403,
                code="ENTITY_NOT_IN_GROUP",
                message="Pessoa informada não pertence a este grupo.",
            )
        entity_id = member.id

    if not entity_id:
        raise AppException(
            status_code=400,
            code="ENTITY_NOT_RESOLVED",
            message=(
                "Não foi possível identificar a pessoa para a solicitação."
            ),
        )

    code = f"EMP-{secrets.randbelow(9000) + 1000}"
    principal = q2(payload.principal_amount)
    loan = Loan(
        workspace_id=link.workspace_id,
        code=code,
        title=payload.title.strip(),
        entity_id=entity_id,
        group_id=group_id,
        principal_amount=principal,
        interest_rate=Decimal("0.00"),
        total_to_receive=principal,
        amount_received=Decimal("0.00"),
        modality="single",
        frequency=None,
        installments_count=1,
        load_date=date.today(),
        notes=payload.notes,
        ui_status="awaiting_approval",
        status=LoanStatus.OPEN,
    )
    db.add(loan)
    db.flush()
    rebuild_installments(
        db, loan, principal, 1, date.today() + timedelta(days=30), None
    )
    record_activity(
        db,
        workspace_id=link.workspace_id,
        subject_type="loan",
        subject_id=str(loan.id),
        title="Solicitação de empréstimo via portal",
        description=f"{loan.title} no valor de R$ {principal}.",
        actor="Devedor (Link)",
        event_type="info",
    )
    db.add(
        Notification(
            workspace_id=link.workspace_id,
            type="loan_request",
            title="Nova solicitação de empréstimo",
            description=f"{loan.title} (R$ {principal}) aguarda aprovação.",
            target_path=f"/loans/{loan.id}",
            read=False,
        )
    )
    db.commit()
    db.refresh(loan)
    return {"id": str(loan.id), "code": loan.code, "status": loan.ui_status}
