from __future__ import annotations

from datetime import datetime, timedelta, timezone
import secrets
import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.exceptions import AppException
from app.core.security import (
    create_jwt,
    get_current_account,
    hash_password,
    hash_token,
    require_admin,
    require_global_admin,
    verify_password,
)
from app.models.auth import (
    AccountRequest,
    AuthAccount,
    RefreshToken,
    Workspace,
    WorkspaceMember,
)
from app.models.sharing import Notification
from app.schemas.auth import (
    AccountRequestOut,
    AuthResponse,
    InviteMemberRequest,
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    RegisterRequest,
    UpdateMemberRoleRequest,
    UpdateProfileRequest,
    UserAccountOut,
    WorkspaceMemberOut,
)

router = APIRouter(tags=["auth"])


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _to_user_out(account: AuthAccount) -> UserAccountOut:
    return UserAccountOut(
        id=account.id,
        name=account.name,
        email=account.email,
        phone=account.phone,
        role=account.role,  # type: ignore[arg-type]
        linked_entity_id=account.linked_entity_id,
        workspace_id=account.workspace_id,
        status=account.status,
    )


def _issue_session(db: Session, account: AuthAccount) -> AuthResponse:
    access_token = create_jwt(
        {
            "sub": str(account.id),
            "workspace_id": str(account.workspace_id),
            "role": account.role,
            "type": "access",
        },
        timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES),
    )
    raw_refresh = secrets.token_urlsafe(48)
    refresh_row = RefreshToken(
        account_id=account.id,
        token_hash=hash_token(raw_refresh),
        expires_at=_utcnow() + timedelta(
            days=settings.REFRESH_TOKEN_EXPIRE_DAYS
        ),
    )
    db.add(refresh_row)
    db.commit()
    return AuthResponse(
        access_token=access_token,
        refresh_token=raw_refresh,
        user=_to_user_out(account),
    )


@router.post(
    "/auth/register",
    response_model=AccountRequestOut,
    status_code=status.HTTP_201_CREATED,
)
def register(payload: RegisterRequest, db: Session = Depends(get_db)):
    normalized_email = payload.email.strip().lower()
    existing_account = db.scalar(
        select(AuthAccount).where(
            func.lower(AuthAccount.email) == normalized_email
        )
    )
    if existing_account:
        raise AppException(
            status_code=409,
            code="EMAIL_ALREADY_REGISTERED",
            message="Já existe uma conta cadastrada com este e-mail.",
        )

    existing_pending = db.scalar(
        select(AccountRequest).where(
            func.lower(AccountRequest.email) == normalized_email,
            AccountRequest.status == "pending",
        )
    )
    if existing_pending:
        raise AppException(
            status_code=409,
            code="REQUEST_ALREADY_PENDING",
            message="Já existe uma solicitação pendente para este e-mail.",
        )

    req = AccountRequest(
        name=payload.name.strip(),
        email=normalized_email,
        phone=payload.phone.strip(),
        password_hash=hash_password(payload.password),
        status="pending",
    )
    db.add(req)
    db.add(
        Notification(
            workspace_id=None,
            type="account_request",
            title="Nova solicitação de conta",
            description=(
                f"{req.name} ({req.email}) solicitou acesso ao sistema."
            ),
            target_path="/settings?tab=requests",
            read=False,
        )
    )
    db.commit()
    db.refresh(req)
    return req


@router.post("/auth/login", response_model=AuthResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    normalized_email = payload.email.strip().lower()
    account = db.scalar(
        select(AuthAccount).where(
            func.lower(AuthAccount.email) == normalized_email
        )
    )
    if account and verify_password(payload.password, account.password_hash):
        if account.status != "active":
            raise AppException(
                status_code=403,
                code="ACCOUNT_SUSPENDED",
                message="Sua conta está suspensa ou aguardando reativação.",
            )
        return _issue_session(db, account)

    req = db.scalar(
        select(AccountRequest)
        .where(func.lower(AccountRequest.email) == normalized_email)
        .order_by(AccountRequest.requested_at.desc())
    )
    if req and verify_password(payload.password, req.password_hash):
        if req.status == "pending":
            raise AppException(
                status_code=403,
                code="ACCOUNT_PENDING",
                message=(
                    "Sua conta ainda está pendente de aprovação por um "
                    "administrador."
                ),
            )
        if req.status == "rejected":
            raise AppException(
                status_code=403,
                code="ACCOUNT_REJECTED",
                message="Sua solicitação de conta foi recusada.",
            )

    raise AppException(
        status_code=401,
        code="INVALID_CREDENTIALS",
        message="E-mail ou senha inválidos.",
    )


@router.post("/auth/refresh", response_model=AuthResponse)
def refresh_session(payload: RefreshRequest, db: Session = Depends(get_db)):
    token_hash = hash_token(payload.refresh_token)
    token_row = db.scalar(
        select(RefreshToken)
        .where(
            RefreshToken.token_hash == token_hash,
            RefreshToken.revoked_at.is_(None),
        )
        .with_for_update()
    )
    if not token_row or _as_utc(token_row.expires_at) <= _utcnow():
        raise AppException(
            status_code=401,
            code="INVALID_REFRESH_TOKEN",
            message="Refresh token inválido ou expirado.",
        )

    account = db.get(AuthAccount, token_row.account_id)
    if not account or account.status != "active":
        raise AppException(
            status_code=403,
            code="ACCOUNT_SUSPENDED",
            message="Conta suspensa ou inativa.",
        )

    token_row.revoked_at = _utcnow()
    return _issue_session(db, account)


@router.post("/auth/logout")
def logout(payload: LogoutRequest, db: Session = Depends(get_db)):
    token_hash = hash_token(payload.refresh_token)
    token_row = db.scalar(
        select(RefreshToken)
        .where(
            RefreshToken.token_hash == token_hash,
            RefreshToken.revoked_at.is_(None),
        )
        .with_for_update()
    )
    if token_row:
        token_row.revoked_at = _utcnow()
        db.commit()
    return {"ok": True}


@router.get("/me", response_model=UserAccountOut)
def get_me(account: AuthAccount = Depends(get_current_account)):
    return _to_user_out(account)


@router.patch("/me", response_model=UserAccountOut)
def update_me(
    payload: UpdateProfileRequest,
    account: AuthAccount = Depends(get_current_account),
    db: Session = Depends(get_db),
):
    if payload.email is not None:
        normalized_email = payload.email.strip().lower()
        if normalized_email != account.email.lower():
            duplicate = db.scalar(
                select(AuthAccount).where(
                    func.lower(AuthAccount.email) == normalized_email,
                    AuthAccount.id != account.id,
                )
            )
            if duplicate:
                raise AppException(
                    status_code=409,
                    code="EMAIL_ALREADY_REGISTERED",
                    message="Este e-mail já está em uso por outra conta.",
                )
            account.email = normalized_email

    if payload.name is not None:
        account.name = payload.name.strip()
    if payload.phone is not None:
        account.phone = payload.phone.strip()

    db.commit()
    db.refresh(account)
    return _to_user_out(account)


@router.get("/account-requests", response_model=list[AccountRequestOut])
def list_account_requests(
    _: AuthAccount = Depends(require_global_admin),
    db: Session = Depends(get_db),
):
    return list(
        db.scalars(
            select(AccountRequest).order_by(AccountRequest.requested_at.desc())
        )
    )


@router.post(
    "/account-requests/{request_id}/approve",
    response_model=AccountRequestOut,
)
def approve_account_request(
    request_id: uuid.UUID,
    _: AuthAccount = Depends(require_global_admin),
    db: Session = Depends(get_db),
):
    req = db.get(AccountRequest, request_id)
    if not req:
        raise AppException(
            status_code=404,
            code="ACCOUNT_REQUEST_NOT_FOUND",
            message="Solicitação de conta não encontrada.",
        )

    if req.approved_account_id is not None:
        linked_account = db.get(AuthAccount, req.approved_account_id)
        if not linked_account:
            raise AppException(
                status_code=409,
                code="ACCOUNT_LINK_BROKEN",
                message="A conta vinculada à solicitação não existe mais.",
            )
        linked_account.status = "active"
        linked_account.password_hash = req.password_hash
    else:
        collision = db.scalar(
            select(AuthAccount).where(
                func.lower(AuthAccount.email) == req.email.lower()
            )
        )
        if collision:
            raise AppException(
                status_code=409,
                code="EMAIL_ALREADY_REGISTERED",
                message="Já existe uma conta cadastrada com este e-mail.",
            )

        workspace = Workspace(name=f"Espaço de {req.name}")
        db.add(workspace)
        db.flush()

        new_account = AuthAccount(
            name=req.name,
            email=req.email.lower(),
            phone=req.phone,
            password_hash=req.password_hash,
            role="admin",
            is_global_admin=False,
            workspace_id=workspace.id,
            status="active",
        )
        db.add(new_account)
        db.flush()
        workspace.owner_account_id = new_account.id
        req.approved_account_id = new_account.id

        db.add(
            WorkspaceMember(
                workspace_id=workspace.id,
                name=req.name,
                email=req.email.lower(),
                role="admin",
                status="active",
            )
        )

    req.status = "approved"
    req.reviewed_at = _utcnow()
    db.commit()
    db.refresh(req)
    return req


@router.post(
    "/account-requests/{request_id}/reject",
    response_model=AccountRequestOut,
)
def reject_account_request(
    request_id: uuid.UUID,
    _: AuthAccount = Depends(require_global_admin),
    db: Session = Depends(get_db),
):
    req = db.get(AccountRequest, request_id)
    if not req:
        raise AppException(
            status_code=404,
            code="ACCOUNT_REQUEST_NOT_FOUND",
            message="Solicitação de conta não encontrada.",
        )
    req.status = "rejected"
    req.reviewed_at = _utcnow()
    db.commit()
    db.refresh(req)
    return req


@router.post(
    "/account-requests/{request_id}/reopen",
    response_model=AccountRequestOut,
)
def reopen_account_request(
    request_id: uuid.UUID,
    _: AuthAccount = Depends(require_global_admin),
    db: Session = Depends(get_db),
):
    req = db.get(AccountRequest, request_id)
    if not req:
        raise AppException(
            status_code=404,
            code="ACCOUNT_REQUEST_NOT_FOUND",
            message="Solicitação de conta não encontrada.",
        )

    req.status = "pending"
    req.reviewed_at = None

    account = (
        db.get(AuthAccount, req.approved_account_id)
        if req.approved_account_id is not None
        else None
    )
    if account:
        account.status = "suspended"
        tokens = db.scalars(
            select(RefreshToken).where(
                RefreshToken.account_id == account.id,
                RefreshToken.revoked_at.is_(None),
            )
        )
        now = _utcnow()
        for t in tokens:
            t.revoked_at = now

    db.commit()
    db.refresh(req)
    return req


@router.get("/members", response_model=list[WorkspaceMemberOut])
def list_members(
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    return list(
        db.scalars(
            select(WorkspaceMember)
            .where(WorkspaceMember.workspace_id == account.workspace_id)
            .order_by(WorkspaceMember.invited_at.asc())
        )
    )


@router.post(
    "/members/invite",
    response_model=WorkspaceMemberOut,
    status_code=status.HTTP_201_CREATED,
)
def invite_member(
    payload: InviteMemberRequest,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    normalized_email = payload.email.strip().lower()
    existing = db.scalar(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == account.workspace_id,
            func.lower(WorkspaceMember.email) == normalized_email,
        )
    )
    if existing:
        raise AppException(
            status_code=409,
            code="MEMBER_ALREADY_EXISTS",
            message="Este e-mail já pertence ao workspace.",
        )
    member = WorkspaceMember(
        workspace_id=account.workspace_id,
        name=payload.name.strip(),
        email=normalized_email,
        role=payload.role,
        status="pending",
    )
    db.add(member)
    db.commit()
    db.refresh(member)
    return member


@router.patch("/members/{member_id}", response_model=WorkspaceMemberOut)
def update_member_role(
    member_id: uuid.UUID,
    payload: UpdateMemberRoleRequest,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Atualiza o papel do membro e sincroniza AuthAccount vinculada."""
    member = db.scalar(
        select(WorkspaceMember).where(
            WorkspaceMember.id == member_id,
            WorkspaceMember.workspace_id == account.workspace_id,
        )
    )
    if not member:
        raise AppException(
            status_code=404,
            code="MEMBER_NOT_FOUND",
            message="Membro não encontrado.",
        )
    linked_account = db.scalar(
        select(AuthAccount).where(
            AuthAccount.workspace_id == account.workspace_id,
            func.lower(AuthAccount.email) == member.email.lower(),
        )
    )
    if linked_account:
        ws = db.get(Workspace, account.workspace_id)
        if (
            ws
            and ws.owner_account_id == linked_account.id
            and payload.role != "admin"
        ):
            raise AppException(
                status_code=409,
                code="CANNOT_DOWNGRADE_OWNER",
                message="Não é possível rebaixar o proprietário do espaço.",
            )
        linked_account.role = "admin" if payload.role == "admin" else "debtor"
    member.role = payload.role
    db.commit()
    db.refresh(member)
    return member


@router.delete("/members/{member_id}")
def delete_member(
    member_id: uuid.UUID,
    account: AuthAccount = Depends(require_admin),
    db: Session = Depends(get_db),
):
    member = db.scalar(
        select(WorkspaceMember).where(
            WorkspaceMember.id == member_id,
            WorkspaceMember.workspace_id == account.workspace_id,
        )
    )
    if not member:
        raise AppException(
            status_code=404,
            code="MEMBER_NOT_FOUND",
            message="Membro não encontrado.",
        )
    db.delete(member)
    db.commit()
    return {"ok": True}
