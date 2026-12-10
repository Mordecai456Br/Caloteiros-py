from __future__ import annotations

import base64
from datetime import date, timedelta
import uuid

from app.core.security import hash_password
from app.models.auth import AuthAccount, Workspace


def _seed_admin(
    db_session,
    email: str = "admin@howny.dev",
    password: str = "secret123",
):
    ws = Workspace(name="Workspace Principal")
    db_session.add(ws)
    db_session.flush()
    acc = AuthAccount(
        name="Admin Principal",
        email=email,
        phone="11999999999",
        password_hash=hash_password(password),
        role="admin",
        is_global_admin=True,
        workspace_id=ws.id,
        status="active",
    )
    db_session.add(acc)
    db_session.flush()
    ws.owner_account_id = acc.id
    db_session.commit()
    return ws, acc


def _login(client, email: str, password: str):
    res = client.post(
        "/auth/login", json={"email": email, "password": password}
    )
    assert res.status_code == 200, res.text
    return res.json()


def test_auth_register_approval_fresh_workspace_refresh_logout_and_reopen(
    client, db_session
):
    _seed_admin(db_session)

    # 1. Register -> pending AccountRequest
    reg = client.post(
        "/auth/register",
        json={
            "name": "Novo Operador",
            "email": "novo@howny.dev",
            "phone": "11988887777",
            "password": "password123",
        },
    )
    assert reg.status_code == 201, reg.text
    req_id = reg.json()["id"]
    assert reg.json()["status"] == "pending"

    # 2. Pending user cannot login
    blocked = client.post(
        "/auth/login",
        json={"email": "novo@howny.dev", "password": "password123"},
    )
    assert blocked.status_code == 403

    # 3. Admin approves -> creates fresh empty workspace
    admin_auth = _login(client, "admin@howny.dev", "secret123")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    reqs = client.get("/account-requests", headers=admin_headers)
    assert reqs.status_code == 200
    assert len(reqs.json()) == 1

    approved = client.post(
        f"/account-requests/{req_id}/approve", headers=admin_headers
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"

    # 4. New user logs in with fresh empty dashboard
    new_auth = _login(client, "novo@howny.dev", "password123")
    new_headers = {"Authorization": f"Bearer {new_auth['access_token']}"}
    dash = client.get("/dashboard", headers=new_headers)
    assert dash.status_code == 200
    assert dash.json()["active_loans_count"] == 0
    assert dash.json()["outstanding_balance"] == 0.0

    # 5. Refresh token rotation
    refreshed = client.post(
        "/auth/refresh", json={"refresh_token": new_auth["refresh_token"]}
    )
    assert refreshed.status_code == 200
    new_refresh = refreshed.json()["refresh_token"]

    # 6. Admin reopens request -> suspends account and revokes tokens
    reopened = client.post(
        f"/account-requests/{req_id}/reopen", headers=admin_headers
    )
    assert reopened.status_code == 200
    assert reopened.json()["status"] == "pending"

    after_reopen = client.post(
        "/auth/refresh", json={"refresh_token": new_refresh}
    )
    assert after_reopen.status_code in (401, 403)

    # 7. Logout revokes admin refresh token
    out = client.post(
        "/auth/logout", json={"refresh_token": admin_auth["refresh_token"]}
    )
    assert out.status_code == 200
    revoked_try = client.post(
        "/auth/refresh", json={"refresh_token": admin_auth["refresh_token"]}
    )
    assert revoked_try.status_code == 401


def test_debtor_rbac_isolation(client, db_session):
    ws, _ = _seed_admin(db_session)
    admin_auth = _login(client, "admin@howny.dev", "secret123")
    admin_h = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    # Create two entities and one loan each
    e1 = client.post(
        "/entities",
        headers=admin_h,
        json={"name": "Devedor Um", "email": "d1@howny.dev"},
    ).json()
    e2 = client.post(
        "/entities",
        headers=admin_h,
        json={"name": "Devedor Dois", "email": "d2@howny.dev"},
    ).json()

    due = (date.today() + timedelta(days=30)).isoformat()
    l1 = client.post(
        "/v2/loans",
        headers=admin_h,
        json={
            "title": "Empréstimo D1",
            "entity_id": e1["id"],
            "principal_amount": 500,
            "interest_rate": 10,
            "first_due_date": due,
        },
    ).json()
    l2 = client.post(
        "/v2/loans",
        headers=admin_h,
        json={
            "title": "Empréstimo D2",
            "entity_id": e2["id"],
            "principal_amount": 800,
            "interest_rate": 10,
            "first_due_date": due,
        },
    ).json()

    # Seed debtor AuthAccount linked to e1
    debtor = AuthAccount(
        name="Devedor Um",
        email="debtor1@howny.dev",
        phone="",
        password_hash=hash_password("debtor123"),
        role="debtor",
        linked_entity_id=uuid.UUID(e1["id"]),
        workspace_id=ws.id,
        status="active",
    )
    db_session.add(debtor)
    db_session.commit()

    debtor_auth = _login(client, "debtor1@howny.dev", "debtor123")
    debtor_h = {"Authorization": f"Bearer {debtor_auth['access_token']}"}

    loans = client.get("/v2/loans", headers=debtor_h).json()
    assert [ln["id"] for ln in loans] == [l1["id"]]

    # Cannot access l2 or create entities
    assert (
        client.get(f"/v2/loans/{l2['id']}", headers=debtor_h).status_code
        == 403
    )
    assert (
        client.post(
            "/entities", headers=debtor_h, json={"name": "Invasor"}
        ).status_code
        == 403
    )


def test_entities_groups_categories_delete_rules(client, db_session):
    _seed_admin(db_session)
    token = _login(client, "admin@howny.dev", "secret123")["access_token"]
    h = {"Authorization": f"Bearer {token}"}

    grp = client.post(
        "/groups",
        headers=h,
        json={"name": "Turma A", "description": "Grupo A"},
    ).json()
    cat = client.post(
        "/categories", headers=h, json={"name": "Família"}
    ).json()
    ent = client.post(
        "/entities",
        headers=h,
        json={"name": "João Silva", "group_id": grp["id"]},
    ).json()

    due = (date.today() + timedelta(days=30)).isoformat()
    loan = client.post(
        "/v2/loans",
        headers=h,
        json={
            "title": "Equipamento",
            "entity_id": ent["id"],
            "group_id": grp["id"],
            "category_id": cat["id"],
            "principal_amount": 1000,
            "interest_rate": 0,
            "first_due_date": due,
        },
    ).json()

    # Entity with loan cannot be deleted (409)
    assert (
        client.delete(f"/entities/{ent['id']}", headers=h).status_code == 409
    )

    # Deleting group & category unlinks them from loan
    assert client.delete(f"/groups/{grp['id']}", headers=h).status_code == 200
    assert (
        client.delete(f"/categories/{cat['id']}", headers=h).status_code == 200
    )
    updated_loan = client.get(f"/v2/loans/{loan['id']}", headers=h).json()
    assert updated_loan["group_id"] is None
    assert updated_loan["category_id"] is None


def test_loans_pricing_snapshots_payments_surplus_and_sharing(
    client, db_session
):
    _seed_admin(db_session)
    token = _login(client, "admin@howny.dev", "secret123")["access_token"]
    h = {"Authorization": f"Bearer {token}"}

    ent = client.post("/entities", headers=h, json={"name": "Maria"}).json()
    due = (date.today() + timedelta(days=30)).isoformat()

    # Create loan using agreed_total (800 -> 1000 = 25% interest)
    loan = client.post(
        "/v2/loans",
        headers=h,
        json={
            "title": "Notebook",
            "entity_id": ent["id"],
            "principal_amount": 800,
            "agreed_total": 1000,
            "modality": "installments",
            "installments_count": 2,
            "first_due_date": due,
        },
    ).json()
    assert float(loan["interest_rate"]) == 25.0
    assert float(loan["total_amount"]) == 1000.0
    assert len(loan["installments"]) == 2

    # Edit loan -> creates snapshot
    edited = client.patch(
        f"/v2/loans/{loan['id']}",
        headers=h,
        json={"title": "Notebook Pro", "agreed_total": 800},
    ).json()
    assert edited["title"] == "Notebook Pro"
    assert len(edited["previous_versions"]) == 1
    ver_id = edited["previous_versions"][0]["id"]

    # Register two payments: 300 + 900 (surplus over 800!)
    p1 = client.post(
        "/v2/payments",
        headers=h,
        json={"loan_id": loan["id"], "amount": 300, "method": "pix"},
    ).json()
    p2 = client.post(
        "/v2/payments",
        headers=h,
        json={"loan_id": loan["id"], "amount": 900, "method": "pix"},
    ).json()

    assert (
        client.post(
            f"/v2/payments/{p1['id']}/review",
            headers=h,
            json={"decision": "confirmed"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/v2/payments/{p2['id']}/review",
            headers=h,
            json={"decision": "confirmed"},
        ).status_code
        == 200
    )

    settled_loan = client.get(f"/v2/loans/{loan['id']}", headers=h).json()
    assert settled_loan["status"] == "settled"
    assert float(settled_loan["outstanding_balance"]) == 0.0

    # Free status change on payment -> reversed -> loan becomes active again
    rev = client.patch(
        f"/v2/payments/{p2['id']}/status",
        headers=h,
        json={"status": "reversed", "reason": "Estorno"},
    ).json()
    assert rev["status"] == "reversed"
    reopened_loan = client.get(f"/v2/loans/{loan['id']}", headers=h).json()
    assert float(reopened_loan["outstanding_balance"]) == 500.0

    # Restore snapshot version
    restored = client.post(
        f"/v2/loans/{loan['id']}/versions/{ver_id}/restore", headers=h
    ).json()
    assert restored["title"] == "Notebook"
    assert float(restored["total_amount"]) == 1000.0

    # Receipt storage upload fallback
    up = client.post(
        "/storage/receipts",
        headers=h,
        json={
            "filename": "pix.pdf",
            "content_base64": base64.b64encode(b"pdf-bytes").decode("ascii"),
            "content_type": "application/pdf",
        },
    )
    assert up.status_code == 200
    assert up.json()["receipt_key"].endswith("pix.pdf")

    # Share link with PIN + visibility
    link = client.post(
        "/share-links",
        headers=h,
        json={
            "target_type": "loan",
            "target_id": loan["id"],
            "title": "Portal da Maria",
            "pin": "1234",
            "permissions": {
                "can_view": True,
                "can_submit_payment": True,
                "can_request_approval": True,
            },
            "visibility": {
                "show_installments": False,
                "show_activities": False,
                "show_interest": False,
                "show_notes": False,
            },
        },
    ).json()
    token = link["token"]

    # Locked without PIN
    assert client.get(f"/public/share/{token}").status_code == 401
    # Wrong PIN
    assert (
        client.post(
            f"/public/share/{token}/unlock", json={"pin": "0000"}
        ).status_code
        == 401
    )
    # Unlock
    unlock = client.post(
        f"/public/share/{token}/unlock", json={"pin": "1234"}
    ).json()
    pub_h = {"X-Share-Token": unlock["share_token"]}
    pub_view = client.get(f"/public/share/{token}", headers=pub_h).json()
    assert len(pub_view["loans"]) == 1
    assert "installments" not in pub_view["loans"][0]
    assert "interest_rate" not in pub_view["loans"][0]

    # Public payment submit & loan request
    pub_pay = client.post(
        f"/public/share/{token}/payments",
        headers=pub_h,
        json={"loan_id": loan["id"], "amount": 150, "method": "pix"},
    )
    assert pub_pay.status_code == 201
    pub_req = client.post(
        f"/public/share/{token}/loan-requests",
        headers=pub_h,
        json={"title": "Novo Pedido", "principal_amount": 400},
    )
    assert pub_req.status_code == 201
    assert pub_req.json()["status"] == "awaiting_approval"

    # Global search & notifications
    search = client.get("/search?q=Notebook", headers=h).json()
    assert len(search["loans"]) >= 1
    notifs = client.get("/notifications", headers=h).json()
    assert len(notifs) >= 1
    assert client.post("/notifications/read-all", headers=h).status_code == 200


def test_spa_serving_and_client_key_enforcement(client):
    from pathlib import Path
    from fastapi.testclient import TestClient
    from app.main import app

    # Without X-Client-Key, /api/* (except /api/health) returns 403
    raw_client = TestClient(app, base_url="http://testserver")
    blocked = raw_client.get("/api/v2/loans")
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "INVALID_CLIENT_KEY"

    # Frontend SPA route returns index.html when frontend_dist is built
    dist_index = (
        Path(__file__).resolve().parent.parent
        / "frontend_dist"
        / "index.html"
    )
    if dist_index.is_file():
        spa_res = raw_client.get("/loans")
        assert spa_res.status_code == 200
        assert "text/html" in spa_res.headers["content-type"]
