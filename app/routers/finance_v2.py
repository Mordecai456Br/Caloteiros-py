from __future__ import annotations

import base64
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import secrets
import uuid

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.exceptions import AppException
from app.core.security import get_current_account, require_admin
from app.models.auth import AuthAccount
from app.models.loan import Loan, LoanStatus
from app.models.payment import Payment
from app.models.sharing import ActivityEvent, LoanSnapshot, Notification
from app.models.taxonomy import Category, Group
from app.models.user import User
from app.schemas.finance import (
    ActivityEventOut,
    InstallmentUiOut,
    LoanDirectCreate,
    LoanFullUpdate,
    LoanRejectRequest,
    LoanRevertStatusRequest,
    LoanSnapshotOut,
    LoanUiOut,
    PaymentRegisterRequest,
    PaymentReviewRequest,
    PaymentStatusChangeRequest,
    PaymentUiOut,
)
from app.services.finance_engine import (
    compute_pricing,
    effective_installment_status,
    effective_loan_status,
    q2,
    rebuild_installments,
    recalculate_loan,
    record_activity,
)
from app.services.storage_service import upload_receipt_to_supabase

router = APIRouter(tags=["finance-v2"])


class ReceiptUploadRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    content_base64: str = Field(min_length=1)
    content_type: str = "application/pdf"


def _debtor_group_id(db: Session, account: AuthAccount) -> uuid.UUID | None:
    if account.role != "debtor" or not account.linked_entity_id:
        return None
    entity = db.get(User, account.linked_entity_id)
    return entity.group_id if entity else None


def _ensure_loan_access(
    db: Session, account: AuthAccount, loan: Loan | None
) -> Loan:
    if not loan or loan.workspace_id != account.workspace_id:
        raise AppException(
            status_code=404,
            code="LOAN_NOT_FOUND",
            message="Empréstimo não encontrado.",
        )
    if account.role == "debtor":
        gid = _debtor_group_id(db, account)
        allowed = (
            account.linked_entity_id is not None
            and loan.entity_id == account.linked_entity_id
        ) or (gid is not None and loan.group_id == gid)
        if not allowed:
            raise AppException(
                status_code=403,
                code="FORBIDDEN",
                message="Sem permissão para acessar este empréstimo.",
            )
    return loan


def _validate_loan_refs(
    db: Session,
    workspace_id: uuid.UUID,
    *,
    entity_id: uuid.UUID | None = None,
    group_id: uuid.UUID | None = None,
    category_id: uuid.UUID | None = None,
) -> None:
    if entity_id is not None:
        ent = db.scalar(
            select(User.id).where(
                User.id == entity_id,
                User.workspace_id == workspace_id,
            )
        )
        if not ent:
            raise AppException(
                status_code=404,
                code="ENTITY_NOT_FOUND",
                message="Pessoa não encontrada no workspace.",
            )
    if group_id is not None:
        grp = db.scalar(
            select(Group.id).where(
                Group.id == group_id,
                Group.workspace_id == workspace_id,
            )
        )
        if not grp:
            raise AppException(
                status_code=404,
                code="GROUP_NOT_FOUND",
                message="Grupo não encontrado no workspace.",
            )
    if category_id is not None:
        cat = db.scalar(
            select(Category.id).where(
                Category.id == category_id,
                Category.workspace_id == workspace_id,
            )
        )
        if not cat:
            raise AppException(
                status_code=404,
                code="CATEGORY_NOT_FOUND",
                message="Categoria não encontrada no workspace.",
            )


def _loan_to_out(db: Session, loan: Loan) -> LoanUiOut:
    sorted_insts = sorted(loan.installments, key=lambda x: x.number)
    next_due = next(
        (i.due_date for i in sorted_insts if i.ui_status != "paid"),
        sorted_insts[-1].due_date if sorted_insts else loan.load_date,
    )
    outstanding = q2(
        max(
            Decimal("0.00"),
            Decimal(str(loan.total_to_receive))
            - Decimal(str(loan.amount_received or 0)),
        )
    )
    activities = list(
        db.scalars(
            select(ActivityEvent)
            .where(
                ActivityEvent.subject_type == "loan",
                ActivityEvent.subject_id == str(loan.id),
            )
            .order_by(ActivityEvent.created_at.desc())
        )
    )
    snapshots = list(
        db.scalars(
            select(LoanSnapshot)
            .where(LoanSnapshot.loan_id == loan.id)
            .order_by(LoanSnapshot.saved_at.desc())
        )
    )
    parsed_snapshots: list[LoanSnapshotOut] = []
    for snap in snapshots:
        data = json.loads(snap.payload_json)
        parsed_snapshots.append(
            LoanSnapshotOut(
                id=snap.id,
                saved_at=snap.saved_at,
                title=data["title"],
                principal_amount=Decimal(str(data["principal_amount"])),
                interest_rate=Decimal(str(data["interest_rate"])),
                total_amount=Decimal(str(data["total_amount"])),
                modality=data["modality"],
                frequency=data.get("frequency"),
                installments_count=int(data["installments_count"]),
                notes=data.get("notes"),
            )
        )

    return LoanUiOut(
        id=loan.id,
        code=loan.code or f"EMP-{str(loan.id)[:4].upper()}",
        title=loan.title or "Empréstimo",
        entity_id=loan.entity_id or uuid.UUID(int=0),
        group_id=loan.group_id,
        category_id=loan.category_id,
        principal_amount=q2(Decimal(str(loan.principal_amount))),
        interest_rate=q2(Decimal(str(loan.interest_rate))),
        total_amount=q2(Decimal(str(loan.total_to_receive))),
        outstanding_balance=outstanding,
        modality=loan.modality,
        frequency=loan.frequency,
        installments_count=loan.installments_count,
        start_date=loan.load_date,
        next_due_date=next_due,
        status=effective_loan_status(loan),
        notes=loan.notes,
        archived_at=loan.archived_at,
        purge_at=loan.purge_at,
        previous_status=loan.previous_status,
        installments=[
            InstallmentUiOut(
                id=i.id,
                loan_id=i.loan_id,
                number=i.number,
                due_date=i.due_date,
                amount=q2(Decimal(str(i.amount))),
                paid_amount=q2(Decimal(str(i.paid_amount))),
                status=effective_installment_status(i),
            )
            for i in sorted_insts
        ],
        activities=[
            ActivityEventOut(
                id=a.id,
                timestamp=a.created_at,
                title=a.title,
                description=a.description,
                actor=a.actor,
                type=a.type,
            )
            for a in activities
        ],
        previous_versions=parsed_snapshots,
    )


def _payment_to_out(db: Session, p: Payment) -> PaymentUiOut:
    activities = list(
        db.scalars(
            select(ActivityEvent)
            .where(
                ActivityEvent.subject_type == "payment",
                ActivityEvent.subject_id == str(p.id),
            )
            .order_by(ActivityEvent.created_at.desc())
        )
    )
    return PaymentUiOut(
        id=p.id,
        code=p.code or f"PAG-{str(p.id)[:4].upper()}",
        loan_id=p.loan_id or uuid.UUID(int=0),
        entity_id=p.entity_id,
        amount=q2(Decimal(str(p.amount))),
        paid_at=p.received_at,
        reported_at=p.reported_at,
        method=p.method,
        status=p.status,
        receipt_name=p.receipt_name,
        receipt_url=p.receipt_url,
        notes=p.description,
        review_notes=p.review_notes,
        activities=[
            ActivityEventOut(
                id=a.id,
                timestamp=a.created_at,
                title=a.title,
                description=a.description,
                actor=a.actor,
                type=a.type,
            )
            for a in activities
        ],
    )


def _save_loan_snapshot(db: Session, loan: Loan) -> None:
    payload = {
        "title": loan.title or "Empréstimo",
        "principal_amount": str(q2(Decimal(str(loan.principal_amount)))),
        "interest_rate": str(q2(Decimal(str(loan.interest_rate)))),
        "total_amount": str(q2(Decimal(str(loan.total_to_receive)))),
        "modality": loan.modality,
        "frequency": loan.frequency,
        "installments_count": loan.installments_count,
        "notes": loan.notes,
    }
    db.add(
        LoanSnapshot(
            loan_id=loan.id,
            payload_json=json.dumps(payload),
        )
    )


def _record_surplus_if_needed(
    db: Session,
    loan: Loan,
    actor: str,
) -> None:
    confirmed = q2(Decimal(str(loan.amount_received or 0)))
    total = q2(Decimal(str(loan.total_to_receive)))
    if confirmed > total:
        surplus = q2(confirmed - total)
        record_activity(
            db,
            workspace_id=loan.workspace_id,
            subject_type="loan",
            subject_id=str(loan.id),
            title="Pagamento excedente contabilizado",
            description=(
                f"Total confirmado (R$ {confirmed}) superou o acordado "
                f"(R$ {total}) em R$ {surplus}. Empréstimo quitado."
            ),
            actor=actor,
            event_type="success",
        )


# ---------------------------------------------------------------------------
# Loans v2
# ---------------------------------------------------------------------------


@router.get("/v2/loans", response_model=list[LoanUiOut])
def list_loans_v2(
    status_filter: str | None = Query(default=None, alias="status"),
    entity_id: uuid.UUID | None = Query(default=None),
    group_id: uuid.UUID | None = Query(default=None),
    category_id: uuid.UUID | None = Query(default=None),
    archived: bool = Query(default=False),
    q: str | None = Query(default=None),
    account: AuthAccount = Depends(get_current_account),
    db: Session = Depends(get_db),
):
    stmt = select(Loan).where(Loan.workspace_id == account.workspace_id)
    if archived:
        stmt = stmt.where(Loan.archived_at.is_not(None))
    else:
        stmt = stmt.where(Loan.archived_at.is_(None))

    if account.role == "debtor":
        gid = _debtor_group_id(db, account)
        if account.linked_entity_id and gid:
            stmt = stmt.where(
                or_(
                    Loan.entity_id == account.linked_entity_id,
                    Loan.group_id == gid,
                )
            )
        elif account.linked_entity_id:
            stmt = stmt.where(Loan.entity_id == account.linked_entity_id)
        else:
            return []

    if entity_id:
        stmt = stmt.where(Loan.entity_id == entity_id)
    if group_id:
        stmt = stmt.where(Loan.group_id == group_id)
    if category_id:
        stmt = stmt.where(Loan.category_id == category_id)
    if q and q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(Loan.title.ilike(like), Loan.code.ilike(like)))

    loans = list(db.scalars(stmt.order_by(Loan.load_date.desc())))
    if status_filter:
        loans = [
            ln for ln in loans if effective_loan_status(ln) == status_filter
        ]
    return [_loan_to_out(db, ln) for ln in loans]


@router.post(
    "/v2/loans",
    response_model=LoanUiOut,
    status_code=status.HTTP_201_CREATED,
)
def create_loan_v2(
    payload: LoanDirectCreate,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    _validate_loan_refs(
        db,
        account.workspace_id,
        entity_id=payload.entity_id,
        group_id=payload.group_id,
        category_id=payload.category_id,
    )

    rate, total = compute_pricing(
        payload.principal_amount, payload.interest_rate, payload.agreed_total
    )
    inst_count = (
        1 if payload.modality == "single" else payload.installments_count
    )
    frequency = (
        None
        if payload.modality == "single"
        else (payload.frequency or "monthly")
    )
    code = f"EMP-{secrets.randbelow(9000) + 1000}"

    loan = Loan(
        workspace_id=account.workspace_id,
        code=code,
        title=payload.title.strip(),
        entity_id=payload.entity_id,
        group_id=payload.group_id,
        category_id=payload.category_id,
        principal_amount=q2(payload.principal_amount),
        interest_rate=rate,
        total_to_receive=total,
        amount_received=Decimal("0.00"),
        modality=payload.modality,
        frequency=frequency,
        installments_count=inst_count,
        load_date=date.today(),
        notes=payload.notes,
        ui_status="active",
        status=LoanStatus.OPEN,
    )
    db.add(loan)
    db.flush()

    rebuild_installments(
        db, loan, total, inst_count, payload.first_due_date, frequency
    )
    recalculate_loan(db, loan)
    record_activity(
        db,
        workspace_id=account.workspace_id,
        subject_type="loan",
        subject_id=str(loan.id),
        title="Empréstimo criado",
        description=(
            f"{loan.title} ({loan.code}) no valor total de R$ {total}."
        ),
        actor=account.name,
        event_type="info",
    )
    db.commit()
    db.refresh(loan)
    return _loan_to_out(db, loan)


@router.get("/v2/loans/{loan_id}", response_model=LoanUiOut)
def get_loan_v2(
    loan_id: uuid.UUID,
    account: AuthAccount = Depends(get_current_account),
    db: Session = Depends(get_db),
):
    loan = _ensure_loan_access(db, account, db.get(Loan, loan_id))
    return _loan_to_out(db, loan)


@router.patch("/v2/loans/{loan_id}", response_model=LoanUiOut)
def update_loan_v2(
    loan_id: uuid.UUID,
    payload: LoanFullUpdate,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    loan = _ensure_loan_access(db, account, db.get(Loan, loan_id))
    _save_loan_snapshot(db, loan)

    data = payload.model_dump(exclude_unset=True)
    if "principal_amount" in data and data["principal_amount"] is None:
        raise AppException(
            status_code=422,
            code="INVALID_PRINCIPAL",
            message="Valor principal não pode ser nulo.",
        )
    _validate_loan_refs(
        db,
        account.workspace_id,
        entity_id=data.get("entity_id"),
        group_id=data.get("group_id"),
        category_id=data.get("category_id"),
    )
    if "title" in data and data["title"] is not None:
        loan.title = data["title"].strip()
    if "entity_id" in data and data["entity_id"] is not None:
        loan.entity_id = data["entity_id"]
    if "group_id" in data:
        loan.group_id = data["group_id"]
    if "category_id" in data:
        loan.category_id = data["category_id"]
    if "notes" in data:
        loan.notes = data["notes"]

    pricing_changed = any(
        k in data
        for k in ("principal_amount", "interest_rate", "agreed_total")
    )
    schedule_changed = any(
        k in data
        for k in (
            "modality",
            "frequency",
            "installments_count",
            "first_due_date",
        )
    )

    if pricing_changed:
        new_principal = q2(
            Decimal(str(data.get("principal_amount", loan.principal_amount)))
        )
        rate_arg = (
            data.get("interest_rate")
            if "interest_rate" in data
            else (
                None
                if "agreed_total" in data
                else Decimal(str(loan.interest_rate))
            )
        )
        agreed_arg = data.get("agreed_total")
        rate, total = compute_pricing(new_principal, rate_arg, agreed_arg)
        loan.principal_amount = new_principal
        loan.interest_rate = rate
        loan.total_to_receive = total
    else:
        total = q2(Decimal(str(loan.total_to_receive)))

    if pricing_changed or schedule_changed:
        if "modality" in data and data["modality"] is not None:
            loan.modality = data["modality"]
        if loan.modality == "single":
            loan.installments_count = 1
            loan.frequency = None
        else:
            if (
                "installments_count" in data
                and data["installments_count"] is not None
            ):
                loan.installments_count = data["installments_count"]
            if "frequency" in data:
                loan.frequency = data["frequency"] or "monthly"

        sorted_insts = sorted(loan.installments, key=lambda x: x.number)
        first_due = data.get("first_due_date") or (
            sorted_insts[0].due_date if sorted_insts else loan.load_date
        )
        rebuild_installments(
            db,
            loan,
            total,
            loan.installments_count,
            first_due,
            loan.frequency,
        )

    recalculate_loan(db, loan)
    record_activity(
        db,
        workspace_id=account.workspace_id,
        subject_type="loan",
        subject_id=str(loan.id),
        title="Empréstimo atualizado",
        description="Alterações salvas com versão anterior registrada.",
        actor=account.name,
        event_type="info",
    )
    db.commit()
    db.refresh(loan)
    return _loan_to_out(db, loan)


@router.post("/v2/loans/{loan_id}/approve", response_model=LoanUiOut)
def approve_loan_v2(
    loan_id: uuid.UUID,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    loan = _ensure_loan_access(db, account, db.get(Loan, loan_id))
    loan.previous_status = loan.ui_status
    loan.ui_status = "active"
    recalculate_loan(db, loan)
    record_activity(
        db,
        workspace_id=account.workspace_id,
        subject_type="loan",
        subject_id=str(loan.id),
        title="Empréstimo aprovado",
        actor=account.name,
        event_type="success",
    )
    db.commit()
    db.refresh(loan)
    return _loan_to_out(db, loan)


@router.post("/v2/loans/{loan_id}/reject", response_model=LoanUiOut)
def reject_loan_v2(
    loan_id: uuid.UUID,
    payload: LoanRejectRequest,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    loan = _ensure_loan_access(db, account, db.get(Loan, loan_id))
    loan.previous_status = loan.ui_status
    loan.ui_status = "rejected"
    record_activity(
        db,
        workspace_id=account.workspace_id,
        subject_type="loan",
        subject_id=str(loan.id),
        title="Empréstimo recusado",
        description=payload.reason,
        actor=account.name,
        event_type="warning",
    )
    db.commit()
    db.refresh(loan)
    return _loan_to_out(db, loan)


@router.post("/v2/loans/{loan_id}/revert-status", response_model=LoanUiOut)
def revert_loan_status_v2(
    loan_id: uuid.UUID,
    payload: LoanRevertStatusRequest,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    loan = _ensure_loan_access(db, account, db.get(Loan, loan_id))
    loan.previous_status = loan.ui_status
    loan.ui_status = payload.target_status
    if payload.target_status == "active":
        recalculate_loan(db, loan)
    record_activity(
        db,
        workspace_id=account.workspace_id,
        subject_type="loan",
        subject_id=str(loan.id),
        title="Status do empréstimo revertido",
        description=f"Status alterado para {payload.target_status}.",
        actor=account.name,
        event_type="info",
    )
    db.commit()
    db.refresh(loan)
    return _loan_to_out(db, loan)


@router.post("/v2/loans/{loan_id}/archive", response_model=LoanUiOut)
def archive_loan_v2(
    loan_id: uuid.UUID,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    loan = _ensure_loan_access(db, account, db.get(Loan, loan_id))
    now = datetime.now(timezone.utc)
    loan.archived_at = now.isoformat()
    loan.purge_at = now.date() + timedelta(days=30)
    record_activity(
        db,
        workspace_id=account.workspace_id,
        subject_type="loan",
        subject_id=str(loan.id),
        title="Empréstimo arquivado",
        description=f"Exclusão definitiva prevista para {loan.purge_at}.",
        actor=account.name,
        event_type="warning",
    )
    db.commit()
    db.refresh(loan)
    return _loan_to_out(db, loan)


@router.post("/v2/loans/{loan_id}/restore", response_model=LoanUiOut)
def restore_loan_v2(
    loan_id: uuid.UUID,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    loan = _ensure_loan_access(db, account, db.get(Loan, loan_id))
    loan.archived_at = None
    loan.purge_at = None
    record_activity(
        db,
        workspace_id=account.workspace_id,
        subject_type="loan",
        subject_id=str(loan.id),
        title="Empréstimo restaurado",
        actor=account.name,
        event_type="info",
    )
    db.commit()
    db.refresh(loan)
    return _loan_to_out(db, loan)


@router.post(
    "/v2/loans/{loan_id}/versions/{version_id}/restore",
    response_model=LoanUiOut,
)
def restore_loan_version_v2(
    loan_id: uuid.UUID,
    version_id: uuid.UUID,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    loan = _ensure_loan_access(db, account, db.get(Loan, loan_id))
    snap = db.scalar(
        select(LoanSnapshot).where(
            LoanSnapshot.id == version_id,
            LoanSnapshot.loan_id == loan.id,
        )
    )
    if not snap:
        raise AppException(
            status_code=404,
            code="SNAPSHOT_NOT_FOUND",
            message="Versão anterior não encontrada.",
        )

    _save_loan_snapshot(db, loan)
    data = json.loads(snap.payload_json)
    loan.title = data["title"]
    loan.principal_amount = q2(Decimal(str(data["principal_amount"])))
    loan.interest_rate = q2(Decimal(str(data["interest_rate"])))
    loan.total_to_receive = q2(Decimal(str(data["total_amount"])))
    loan.modality = data["modality"]
    loan.frequency = data.get("frequency")
    loan.installments_count = int(data["installments_count"])
    loan.notes = data.get("notes")

    sorted_insts = sorted(loan.installments, key=lambda x: x.number)
    first_due = sorted_insts[0].due_date if sorted_insts else loan.load_date
    rebuild_installments(
        db,
        loan,
        loan.total_to_receive,
        loan.installments_count,
        first_due,
        loan.frequency,
    )
    recalculate_loan(db, loan)
    record_activity(
        db,
        workspace_id=account.workspace_id,
        subject_type="loan",
        subject_id=str(loan.id),
        title="Versão anterior restaurada",
        actor=account.name,
        event_type="info",
    )
    db.commit()
    db.refresh(loan)
    return _loan_to_out(db, loan)


# ---------------------------------------------------------------------------
# Payments v2 & Storage
# ---------------------------------------------------------------------------


@router.get("/v2/payments", response_model=list[PaymentUiOut])
def list_payments_v2(
    status_filter: str | None = Query(default=None, alias="status"),
    loan_id: uuid.UUID | None = Query(default=None),
    account: AuthAccount = Depends(get_current_account),
    db: Session = Depends(get_db),
):
    stmt = (
        select(Payment)
        .join(Loan, Payment.loan_id == Loan.id)
        .where(Loan.workspace_id == account.workspace_id)
    )
    if account.role == "debtor":
        gid = _debtor_group_id(db, account)
        if account.linked_entity_id and gid:
            stmt = stmt.where(
                or_(
                    Loan.entity_id == account.linked_entity_id,
                    Loan.group_id == gid,
                )
            )
        elif account.linked_entity_id:
            stmt = stmt.where(Loan.entity_id == account.linked_entity_id)
        else:
            return []
    if status_filter:
        stmt = stmt.where(Payment.status == status_filter)
    if loan_id:
        stmt = stmt.where(Payment.loan_id == loan_id)

    rows = list(db.scalars(stmt.order_by(Payment.reported_at.desc())))
    return [_payment_to_out(db, p) for p in rows]


@router.post(
    "/v2/payments",
    response_model=PaymentUiOut,
    status_code=status.HTTP_201_CREATED,
)
def register_payment_v2(
    payload: PaymentRegisterRequest,
    account: AuthAccount = Depends(get_current_account),
    db: Session = Depends(get_db),
):
    loan = _ensure_loan_access(db, account, db.get(Loan, payload.loan_id))
    code = f"PAG-{secrets.randbelow(9000) + 1000}"
    payment = Payment(
        workspace_id=account.workspace_id,
        loan_id=loan.id,
        entity_id=loan.entity_id,
        code=code,
        amount=q2(payload.amount),
        received_at=payload.paid_at or date.today(),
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
        workspace_id=account.workspace_id,
        subject_type="payment",
        subject_id=str(payment.id),
        title="Pagamento informado",
        description=(
            f"Valor informado: R$ {payment.amount} ({payment.method})."
        ),
        actor=account.name,
        event_type="info",
    )
    db.add(
        Notification(
            workspace_id=account.workspace_id,
            type="payment_reported",
            title="Pagamento aguardando confirmação",
            description=(
                f"{payment.code} no valor de R$ {payment.amount} "
                "foi informado."
            ),
            target_path=f"/payments/{payment.id}/review",
            read=False,
        )
    )
    db.commit()
    db.refresh(payment)
    return _payment_to_out(db, payment)


@router.get("/v2/payments/{payment_id}", response_model=PaymentUiOut)
def get_payment_v2(
    payment_id: uuid.UUID,
    account: AuthAccount = Depends(get_current_account),
    db: Session = Depends(get_db),
):
    payment = db.get(Payment, payment_id)
    if not payment or not payment.loan_id:
        raise AppException(
            status_code=404,
            code="PAYMENT_NOT_FOUND",
            message="Pagamento não encontrado.",
        )
    _ensure_loan_access(db, account, db.get(Loan, payment.loan_id))
    return _payment_to_out(db, payment)


@router.post("/v2/payments/{payment_id}/review", response_model=PaymentUiOut)
def review_payment_v2(
    payment_id: uuid.UUID,
    payload: PaymentReviewRequest,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    payment = db.get(Payment, payment_id)
    if not payment or not payment.loan_id:
        raise AppException(
            status_code=404,
            code="PAYMENT_NOT_FOUND",
            message="Pagamento não encontrado.",
        )
    loan = _ensure_loan_access(db, account, db.get(Loan, payment.loan_id))

    payment.status = payload.decision
    payment.review_notes = payload.review_notes
    recalculate_loan(db, loan)

    record_activity(
        db,
        workspace_id=account.workspace_id,
        subject_type="payment",
        subject_id=str(payment.id),
        title=(
            "Pagamento confirmado"
            if payload.decision == "confirmed"
            else "Pagamento rejeitado"
        ),
        description=payload.review_notes,
        actor=account.name,
        event_type="success" if payload.decision == "confirmed" else "warning",
    )
    if payload.decision == "confirmed":
        _record_surplus_if_needed(db, loan, account.name)

    db.commit()
    db.refresh(payment)
    return _payment_to_out(db, payment)


@router.patch("/v2/payments/{payment_id}/status", response_model=PaymentUiOut)
def change_payment_status_v2(
    payment_id: uuid.UUID,
    payload: PaymentStatusChangeRequest,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    payment = db.get(Payment, payment_id)
    if not payment or not payment.loan_id:
        raise AppException(
            status_code=404,
            code="PAYMENT_NOT_FOUND",
            message="Pagamento não encontrado.",
        )
    loan = _ensure_loan_access(db, account, db.get(Loan, payment.loan_id))

    prev = payment.status
    payment.status = payload.status
    recalculate_loan(db, loan)

    record_activity(
        db,
        workspace_id=account.workspace_id,
        subject_type="payment",
        subject_id=str(payment.id),
        title="Status do pagamento alterado",
        description=(
            f"De {prev} para {payload.status}."
            + (f" Motivo: {payload.reason}" if payload.reason else "")
        ),
        actor=account.name,
        event_type="info",
    )
    if payload.status == "confirmed":
        _record_surplus_if_needed(db, loan, account.name)

    db.commit()
    db.refresh(payment)
    return _payment_to_out(db, payment)


@router.post("/storage/receipts")
def upload_receipt(
    payload: ReceiptUploadRequest,
    account: AuthAccount = Depends(get_current_account),
):
    try:
        raw = base64.b64decode(payload.content_base64, validate=True)
    except Exception as exc:
        raise AppException(
            status_code=422,
            code="INVALID_BASE64",
            message="Conteúdo base64 inválido para o comprovante.",
        ) from exc

    return upload_receipt_to_supabase(
        workspace_id=str(account.workspace_id),
        filename=payload.filename,
        content=raw,
        content_type=payload.content_type,
    )
