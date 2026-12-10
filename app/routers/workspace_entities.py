from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.exceptions import AppException
from app.core.security import get_current_account, require_admin
from app.models.auth import AuthAccount
from app.models.loan import Loan
from app.models.payment import Payment
from app.models.sharing import Notification
from app.models.taxonomy import Category, Group
from app.models.user import User
from app.services.finance_engine import effective_loan_status
from app.schemas.workspace import (
    CategoryCreate,
    CategoryOut,
    CategoryUpdate,
    EntityCreate,
    EntityOut,
    EntityUpdate,
    GroupCreate,
    GroupOut,
    GroupUpdate,
    NotificationOut,
)

router = APIRouter(tags=["workspace"])


def _debtor_group_id(db: Session, account: AuthAccount) -> uuid.UUID | None:
    if account.role != "debtor" or not account.linked_entity_id:
        return None
    entity = db.get(User, account.linked_entity_id)
    return entity.group_id if entity else None


def _entity_to_out(u: User) -> EntityOut:
    return EntityOut(
        id=u.id,
        name=u.name or "",
        document=u.document or "",
        phone=u.phone or "",
        email=u.email or "",
        group_id=u.group_id,
        created_at=u.created_at,
    )


# ---------------------------------------------------------------------------
# Entities (Debtors / Pessoas)
# ---------------------------------------------------------------------------


@router.get("/entities", response_model=list[EntityOut])
def list_entities(
    q: str | None = Query(default=None),
    group_id: uuid.UUID | None = Query(default=None),
    account: AuthAccount = Depends(get_current_account),
    db: Session = Depends(get_db),
):
    stmt = select(User).where(User.workspace_id == account.workspace_id)
    if account.role == "debtor":
        if not account.linked_entity_id:
            return []
        stmt = stmt.where(User.id == account.linked_entity_id)
    if group_id:
        stmt = stmt.where(User.group_id == group_id)
    if q and q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                User.name.ilike(like),
                User.email.ilike(like),
                User.document.ilike(like),
            )
        )
    rows = list(db.scalars(stmt.order_by(User.created_at.desc())))
    return [_entity_to_out(u) for u in rows]


@router.post(
    "/entities",
    response_model=EntityOut,
    status_code=status.HTTP_201_CREATED,
)
def create_entity(
    payload: EntityCreate,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if payload.group_id is not None:
        grp = db.scalar(
            select(Group).where(
                Group.id == payload.group_id,
                Group.workspace_id == account.workspace_id,
            )
        )
        if not grp:
            raise AppException(
                status_code=404,
                code="GROUP_NOT_FOUND",
                message="Grupo não encontrado.",
            )

    entity = User(
        workspace_id=account.workspace_id,
        name=payload.name.strip(),
        document=payload.document.strip(),
        phone=payload.phone.strip(),
        email=payload.email.strip() or None,
        group_id=payload.group_id,
    )
    db.add(entity)
    db.commit()
    db.refresh(entity)
    return _entity_to_out(entity)


@router.patch("/entities/{entity_id}", response_model=EntityOut)
def update_entity(
    entity_id: uuid.UUID,
    payload: EntityUpdate,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    entity = db.scalar(
        select(User).where(
            User.id == entity_id,
            User.workspace_id == account.workspace_id,
        )
    )
    if not entity:
        raise AppException(
            status_code=404,
            code="ENTITY_NOT_FOUND",
            message="Pessoa não encontrada.",
        )

    data = payload.model_dump(exclude_unset=True)
    if "group_id" in data and data["group_id"] is not None:
        grp = db.scalar(
            select(Group).where(
                Group.id == data["group_id"],
                Group.workspace_id == account.workspace_id,
            )
        )
        if not grp:
            raise AppException(
                status_code=404,
                code="GROUP_NOT_FOUND",
                message="Grupo não encontrado.",
            )
    if "name" in data and data["name"] is not None:
        entity.name = data["name"].strip()
    if "document" in data and data["document"] is not None:
        entity.document = data["document"].strip()
    if "phone" in data and data["phone"] is not None:
        entity.phone = data["phone"].strip()
    if "email" in data:
        entity.email = (data["email"] or "").strip() or None
    if "group_id" in data:
        entity.group_id = data["group_id"]

    db.commit()
    db.refresh(entity)
    return _entity_to_out(entity)


@router.delete("/entities/{entity_id}")
def delete_entity(
    entity_id: uuid.UUID,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    entity = db.scalar(
        select(User).where(
            User.id == entity_id,
            User.workspace_id == account.workspace_id,
        )
    )
    if not entity:
        raise AppException(
            status_code=404,
            code="ENTITY_NOT_FOUND",
            message="Pessoa não encontrada.",
        )

    linked_loan = db.scalar(
        select(Loan.id).where(Loan.entity_id == entity_id).limit(1)
    )
    if linked_loan is not None:
        raise AppException(
            status_code=409,
            code="ENTITY_HAS_LOANS",
            message=(
                "Não é possível excluir uma pessoa que possui empréstimos "
                "vinculados."
            ),
        )

    db.delete(entity)
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------------------
# Groups
# ---------------------------------------------------------------------------


@router.get("/groups", response_model=list[GroupOut])
def list_groups(
    account: AuthAccount = Depends(get_current_account),
    db: Session = Depends(get_db),
):
    stmt = select(Group).where(Group.workspace_id == account.workspace_id)
    if account.role == "debtor":
        gid = _debtor_group_id(db, account)
        if not gid:
            return []
        stmt = stmt.where(Group.id == gid)

    groups = list(db.scalars(stmt.order_by(Group.created_at.desc())))
    counts = dict(
        db.execute(
            select(User.group_id, func.count(User.id))
            .where(
                User.workspace_id == account.workspace_id,
                User.group_id.is_not(None),
            )
            .group_by(User.group_id)
        ).all()
    )
    return [
        GroupOut(
            id=g.id,
            name=g.name,
            description=g.description,
            member_count=int(counts.get(g.id, 0)),
            created_at=g.created_at,
        )
        for g in groups
    ]


@router.post(
    "/groups",
    response_model=GroupOut,
    status_code=status.HTTP_201_CREATED,
)
def create_group(
    payload: GroupCreate,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    group = Group(
        workspace_id=account.workspace_id,
        name=payload.name.strip(),
        description=payload.description.strip(),
    )
    db.add(group)
    db.commit()
    db.refresh(group)
    return GroupOut(
        id=group.id,
        name=group.name,
        description=group.description,
        member_count=0,
        created_at=group.created_at,
    )


@router.patch("/groups/{group_id}", response_model=GroupOut)
def update_group(
    group_id: uuid.UUID,
    payload: GroupUpdate,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    group = db.scalar(
        select(Group).where(
            Group.id == group_id,
            Group.workspace_id == account.workspace_id,
        )
    )
    if not group:
        raise AppException(
            status_code=404,
            code="GROUP_NOT_FOUND",
            message="Grupo não encontrado.",
        )
    if payload.name is not None:
        group.name = payload.name.strip()
    if payload.description is not None:
        group.description = payload.description.strip()
    db.commit()
    db.refresh(group)
    member_count = db.scalar(
        select(func.count(User.id)).where(User.group_id == group.id)
    )
    return GroupOut(
        id=group.id,
        name=group.name,
        description=group.description,
        member_count=int(member_count or 0),
        created_at=group.created_at,
    )


@router.delete("/groups/{group_id}")
def delete_group(
    group_id: uuid.UUID,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    group = db.scalar(
        select(Group).where(
            Group.id == group_id,
            Group.workspace_id == account.workspace_id,
        )
    )
    if not group:
        raise AppException(
            status_code=404,
            code="GROUP_NOT_FOUND",
            message="Grupo não encontrado.",
        )

    db.execute(
        update(User).where(User.group_id == group_id).values(group_id=None)
    )
    db.execute(
        update(Loan).where(Loan.group_id == group_id).values(group_id=None)
    )
    db.delete(group)
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------------------
# Categories
# ---------------------------------------------------------------------------


@router.get("/categories", response_model=list[CategoryOut])
def list_categories(
    account: AuthAccount = Depends(get_current_account),
    db: Session = Depends(get_db),
):
    return list(
        db.scalars(
            select(Category)
            .where(Category.workspace_id == account.workspace_id)
            .order_by(Category.created_at.desc())
        )
    )


@router.post(
    "/categories",
    response_model=CategoryOut,
    status_code=status.HTTP_201_CREATED,
)
def create_category(
    payload: CategoryCreate,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    cat = Category(
        workspace_id=account.workspace_id,
        name=payload.name.strip(),
        description=(
            payload.description.strip() if payload.description else None
        ),
    )
    db.add(cat)
    db.commit()
    db.refresh(cat)
    return cat


@router.patch("/categories/{category_id}", response_model=CategoryOut)
def update_category(
    category_id: uuid.UUID,
    payload: CategoryUpdate,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    cat = db.scalar(
        select(Category).where(
            Category.id == category_id,
            Category.workspace_id == account.workspace_id,
        )
    )
    if not cat:
        raise AppException(
            status_code=404,
            code="CATEGORY_NOT_FOUND",
            message="Categoria não encontrada.",
        )
    if payload.name is not None:
        cat.name = payload.name.strip()
    if payload.description is not None:
        cat.description = payload.description.strip() or None
    db.commit()
    db.refresh(cat)
    return cat


@router.delete("/categories/{category_id}")
def delete_category(
    category_id: uuid.UUID,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    cat = db.scalar(
        select(Category).where(
            Category.id == category_id,
            Category.workspace_id == account.workspace_id,
        )
    )
    if not cat:
        raise AppException(
            status_code=404,
            code="CATEGORY_NOT_FOUND",
            message="Categoria não encontrada.",
        )

    db.execute(
        update(Loan)
        .where(Loan.category_id == category_id)
        .values(category_id=None)
    )
    db.delete(cat)
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------------------
# Notifications
# ---------------------------------------------------------------------------


def _notifications_filter(account: AuthAccount):
    if account.role != "admin":
        return Notification.id.is_(None)
    if account.is_global_admin:
        return or_(
            Notification.workspace_id == account.workspace_id,
            Notification.workspace_id.is_(None),
        )
    return Notification.workspace_id == account.workspace_id


@router.get("/notifications", response_model=list[NotificationOut])
def list_notifications(
    account: AuthAccount = Depends(get_current_account),
    db: Session = Depends(get_db),
):
    return list(
        db.scalars(
            select(Notification)
            .where(_notifications_filter(account))
            .order_by(Notification.created_at.desc())
        )
    )


@router.post(
    "/notifications/{notification_id}/read", response_model=NotificationOut
)
def mark_notification_read(
    notification_id: uuid.UUID,
    account: AuthAccount = Depends(get_current_account),
    db: Session = Depends(get_db),
):
    notif = db.scalar(
        select(Notification).where(
            Notification.id == notification_id,
            _notifications_filter(account),
        )
    )
    if not notif:
        raise AppException(
            status_code=404,
            code="NOTIFICATION_NOT_FOUND",
            message="Notificação não encontrada.",
        )
    notif.read = True
    db.commit()
    db.refresh(notif)
    return notif


@router.post("/notifications/read-all")
def mark_all_notifications_read(
    account: AuthAccount = Depends(get_current_account),
    db: Session = Depends(get_db),
):
    db.execute(
        update(Notification)
        .where(_notifications_filter(account))
        .values(read=True)
    )
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------------------
# Dashboard & Global Search
# ---------------------------------------------------------------------------


@router.get("/dashboard")
def get_dashboard(
    account: AuthAccount = Depends(get_current_account),
    db: Session = Depends(get_db),
):
    loan_stmt = select(Loan).where(
        Loan.workspace_id == account.workspace_id,
        Loan.archived_at.is_(None),
    )
    if account.role == "debtor":
        gid = _debtor_group_id(db, account)
        if account.linked_entity_id and gid:
            loan_stmt = loan_stmt.where(
                or_(
                    Loan.entity_id == account.linked_entity_id,
                    Loan.group_id == gid,
                )
            )
        elif account.linked_entity_id:
            loan_stmt = loan_stmt.where(
                Loan.entity_id == account.linked_entity_id
            )
        else:
            loan_stmt = loan_stmt.where(Loan.id.is_(None))

    loans = list(db.scalars(loan_stmt))
    loan_ids = [ln.id for ln in loans]

    def _outstanding(ln: Loan) -> Decimal:
        tot = Decimal(str(ln.total_to_receive or 0))
        rec = Decimal(str(ln.amount_received or 0))
        return max(Decimal("0.00"), tot - rec)

    outstanding_balance = sum(
        (
            _outstanding(ln)
            for ln in loans
            if effective_loan_status(ln) in ("active", "overdue")
        ),
        Decimal("0.00"),
    )
    overdue_total = sum(
        (
            _outstanding(ln)
            for ln in loans
            if effective_loan_status(ln) == "overdue"
        ),
        Decimal("0.00"),
    )
    active_loans_count = sum(
        1
        for ln in loans
        if effective_loan_status(ln) in ("active", "overdue")
    )
    pending_loan_requests_count = sum(
        1 for ln in loans if effective_loan_status(ln) == "awaiting_approval"
    )

    if loan_ids:
        payments = list(
            db.scalars(select(Payment).where(Payment.loan_id.in_(loan_ids)))
        )
    else:
        payments = []

    received_total = sum(
        (
            Decimal(str(p.amount))
            for p in payments
            if p.status == "confirmed"
        ),
        Decimal("0.00"),
    )
    pending_payments_count = sum(
        1 for p in payments if p.status == "pending_confirmation"
    )

    # Monthly receipts aggregation (YYYY-MM)
    monthly_map: dict[str, Decimal] = {}
    for p in payments:
        if p.status != "confirmed":
            continue
        dt = p.received_at or p.created_at or datetime.now(timezone.utc)
        key = dt.strftime("%Y-%m")
        monthly_map[key] = monthly_map.get(key, Decimal("0.00")) + Decimal(
            str(p.amount)
        )

    monthly_receipts = [
        {"month": k, "amount": float(v)}
        for k, v in sorted(monthly_map.items())
    ]

    return {
        "outstanding_balance": float(outstanding_balance),
        "received_total": float(received_total),
        "overdue_total": float(overdue_total),
        "active_loans_count": active_loans_count,
        "pending_payments_count": pending_payments_count,
        "pending_loan_requests_count": pending_loan_requests_count,
        "monthly_receipts": monthly_receipts,
    }


@router.get("/search")
def global_search(
    q: str = Query(default="", min_length=0),
    account: AuthAccount = Depends(get_current_account),
    db: Session = Depends(get_db),
):
    term = q.strip()
    if not term:
        return {"loans": [], "entities": [], "groups": [], "payments": []}

    like = f"%{term}%"
    gid = _debtor_group_id(db, account) if account.role == "debtor" else None

    # Loans
    loan_stmt = select(Loan).where(
        Loan.workspace_id == account.workspace_id,
        Loan.archived_at.is_(None),
        or_(Loan.title.ilike(like), Loan.code.ilike(like)),
    )
    if account.role == "debtor":
        if account.linked_entity_id and gid:
            loan_stmt = loan_stmt.where(
                or_(
                    Loan.entity_id == account.linked_entity_id,
                    Loan.group_id == gid,
                )
            )
        elif account.linked_entity_id:
            loan_stmt = loan_stmt.where(
                Loan.entity_id == account.linked_entity_id
            )
        else:
            loan_stmt = loan_stmt.where(Loan.id.is_(None))
    loans = [
        {
            "id": str(ln.id),
            "code": ln.code,
            "title": ln.title,
            "status": ln.ui_status,
        }
        for ln in db.scalars(loan_stmt.limit(10))
    ]

    # Entities
    entity_stmt = select(User).where(
        User.workspace_id == account.workspace_id,
        or_(User.name.ilike(like), User.email.ilike(like)),
    )
    if account.role == "debtor":
        if account.linked_entity_id:
            entity_stmt = entity_stmt.where(
                User.id == account.linked_entity_id
            )
        else:
            entity_stmt = entity_stmt.where(User.id.is_(None))
    entities = [
        {"id": str(u.id), "name": u.name, "email": u.email}
        for u in db.scalars(entity_stmt.limit(10))
    ]

    # Groups
    group_stmt = select(Group).where(
        Group.workspace_id == account.workspace_id,
        Group.name.ilike(like),
    )
    if account.role == "debtor":
        if gid:
            group_stmt = group_stmt.where(Group.id == gid)
        else:
            group_stmt = group_stmt.where(Group.id.is_(None))
    groups = [
        {"id": str(g.id), "name": g.name}
        for g in db.scalars(group_stmt.limit(10))
    ]

    # Payments
    pay_stmt = (
        select(Payment)
        .join(Loan, Payment.loan_id == Loan.id)
        .where(
            Loan.workspace_id == account.workspace_id,
            or_(Payment.code.ilike(like), Payment.receipt_name.ilike(like)),
        )
    )
    if account.role == "debtor":
        if account.linked_entity_id and gid:
            pay_stmt = pay_stmt.where(
                or_(
                    Loan.entity_id == account.linked_entity_id,
                    Loan.group_id == gid,
                )
            )
        elif account.linked_entity_id:
            pay_stmt = pay_stmt.where(
                Loan.entity_id == account.linked_entity_id
            )
        else:
            pay_stmt = pay_stmt.where(Loan.id.is_(None))
    payments = [
        {
            "id": str(p.id),
            "code": p.code,
            "amount": float(p.amount),
            "status": p.status,
            "loan_id": str(p.loan_id),
        }
        for p in db.scalars(pay_stmt.limit(10))
    ]

    return {
        "loans": loans,
        "entities": entities,
        "groups": groups,
        "payments": payments,
    }
