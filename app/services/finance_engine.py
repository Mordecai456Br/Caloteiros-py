from __future__ import annotations

import calendar
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.installment import Installment, InstallmentStatus
from app.models.loan import Loan, LoanStatus
from app.models.payment import Payment
from app.models.sharing import ActivityEvent

TWO_PLACES = Decimal("0.01")


def q2(value: Decimal) -> Decimal:
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def compute_pricing(
    principal: Decimal,
    interest_rate: Decimal | None,
    agreed_total: Decimal | None,
) -> tuple[Decimal, Decimal]:
    if agreed_total is not None:
        total = q2(agreed_total)
        rate = (
            q2(((total - principal) / principal) * Decimal("100"))
            if principal > 0 and total > principal
            else Decimal("0.00")
        )
        return rate, total
    rate = q2(interest_rate or Decimal("0.00"))
    total = q2(principal * (Decimal("1") + rate / Decimal("100")))
    return rate, total


def add_months(base: date, months: int) -> date:
    month_idx = base.month - 1 + months
    year = base.year + month_idx // 12
    month = month_idx % 12 + 1
    day = min(base.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def build_due_dates(
    first_due_date: date,
    count: int,
    frequency: str | None,
) -> list[date]:
    dates: list[date] = []
    for i in range(max(1, count)):
        if i == 0:
            dates.append(first_due_date)
        elif frequency == "weekly":
            dates.append(first_due_date + timedelta(days=7 * i))
        elif frequency == "biweekly":
            dates.append(first_due_date + timedelta(days=14 * i))
        else:
            dates.append(add_months(first_due_date, i))
    return dates


def rebuild_installments(
    db: Session,
    loan: Loan,
    total_amount: Decimal,
    count: int,
    first_due_date: date,
    frequency: str | None,
) -> None:
    for existing in list(loan.installments):
        db.delete(existing)
    db.flush()

    safe_count = max(1, count)
    per_inst = q2(total_amount / Decimal(safe_count))
    due_dates = build_due_dates(first_due_date, safe_count, frequency)

    for idx, due in enumerate(due_dates):
        is_last = idx == safe_count - 1
        amt = (
            q2(total_amount - per_inst * Decimal(safe_count - 1))
            if is_last
            else per_inst
        )
        inst = Installment(
            loan_id=loan.id,
            number=idx + 1,
            amount=amt,
            paid_amount=Decimal("0.00"),
            due_date=due,
            status=InstallmentStatus.OPEN,
            ui_status="pending",
        )
        db.add(inst)
        loan.installments.append(inst)
    db.flush()


def recalculate_loan(db: Session, loan: Loan) -> Decimal:
    db.flush()
    confirmed_payments = list(
        db.scalars(
            select(Payment).where(
                Payment.loan_id == loan.id,
                Payment.status == "confirmed",
            )
        )
    )
    confirmed_total = q2(
        sum(
            (Decimal(str(p.amount)) for p in confirmed_payments),
            Decimal("0.00"),
        )
    )
    loan.amount_received = confirmed_total

    today = date.today()
    remaining = confirmed_total
    sorted_insts = sorted(loan.installments, key=lambda x: x.number)

    for idx, inst in enumerate(sorted_insts):
        is_last = idx == len(sorted_insts) - 1
        inst_amt = q2(Decimal(str(inst.amount)))
        applied = (
            remaining
            if is_last
            else min(inst_amt, max(Decimal("0.00"), remaining))
        )
        inst.paid_amount = q2(max(Decimal("0.00"), applied))
        remaining = q2(max(Decimal("0.00"), remaining - inst.paid_amount))

        if inst.paid_amount >= inst_amt:
            inst.status = InstallmentStatus.PAID
            inst.ui_status = "paid"
        elif inst.paid_amount > Decimal("0.00"):
            inst.status = InstallmentStatus.PARTIALLY_PAID
            inst.ui_status = "overdue" if inst.due_date < today else "partial"
        else:
            inst.status = InstallmentStatus.OPEN
            inst.ui_status = "overdue" if inst.due_date < today else "pending"

    outstanding = q2(
        max(
            Decimal("0.00"),
            Decimal(str(loan.total_to_receive)) - confirmed_total,
        )
    )

    if loan.ui_status not in ("awaiting_approval", "rejected", "cancelled"):
        has_overdue = any(i.ui_status == "overdue" for i in sorted_insts)
        if outstanding <= Decimal("0.00"):
            loan.ui_status = "settled"
            loan.status = LoanStatus.PAID
        elif has_overdue:
            loan.ui_status = "overdue"
            loan.status = LoanStatus.IN_PROGRESS
        else:
            loan.ui_status = "active"
            loan.status = (
                LoanStatus.IN_PROGRESS
                if confirmed_total > Decimal("0.00")
                else LoanStatus.OPEN
            )

    return outstanding


def record_activity(
    db: Session,
    *,
    workspace_id: uuid.UUID | None,
    subject_type: str,
    subject_id: str,
    title: str,
    description: str | None = None,
    actor: str = "Administrador",
    event_type: str = "info",
) -> ActivityEvent:
    ev = ActivityEvent(
        workspace_id=workspace_id,
        subject_type=subject_type,
        subject_id=str(subject_id),
        title=title,
        description=description,
        actor=actor,
        type=event_type,
    )
    db.add(ev)
    return ev
