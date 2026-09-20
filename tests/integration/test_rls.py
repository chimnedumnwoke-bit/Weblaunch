"""Row-level security tests against the M0 baseline (spec §18.2, §19.1 rule 5).

The RLS skeleton in M0 covers `workspaces` and `workspace_members` only — full ledger-wide
coverage (workspace_claims, outputs, notes, signals, ...) is M1 scope, once those tables exist.
This is the workspace-level analogue of ADV-13 (spec §23.2): "User outside a workspace requests
its claims via API, search and export -> No rows returned."

All assertions run through `scout_app` (via scout.db.base.rls_session/service_session), the
same least-privilege role the API connects as — never the superuser, which would silently
bypass RLS and produce a false pass.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from scout.db import base as db_base
from tests.integration.conftest import make_user, make_workspace

pytestmark = pytest.mark.integration


def test_member_can_see_own_workspace(superuser_session: Session, crypto_key: bytes) -> None:
    owner = make_user(superuser_session, crypto_key=crypto_key, role="OWNER")
    ws = make_workspace(superuser_session, owner_id=owner)

    with db_base.rls_session(user_id=str(owner), role="OWNER") as session:
        rows = session.execute(
            text("SELECT id FROM workspaces WHERE id = :id"), {"id": ws}
        ).fetchall()
    assert [r.id for r in rows] == [ws]


def test_non_member_cannot_see_other_workspace(
    superuser_session: Session, crypto_key: bytes
) -> None:
    owner_a = make_user(superuser_session, crypto_key=crypto_key, role="OWNER")
    ws_a = make_workspace(superuser_session, owner_id=owner_a)
    owner_b = make_user(superuser_session, crypto_key=crypto_key, role="OWNER")

    with db_base.rls_session(user_id=str(owner_b), role="OWNER") as session:
        rows = session.execute(
            text("SELECT id FROM workspaces WHERE id = :id"), {"id": ws_a}
        ).fetchall()
    assert rows == []


def test_non_member_select_star_never_returns_other_workspaces(
    superuser_session: Session, crypto_key: bytes
) -> None:
    owner_a = make_user(superuser_session, crypto_key=crypto_key, role="OWNER")
    make_workspace(superuser_session, owner_id=owner_a, code="WS-A")
    owner_b = make_user(superuser_session, crypto_key=crypto_key, role="OWNER")
    ws_b = make_workspace(superuser_session, owner_id=owner_b, code="WS-B")

    with db_base.rls_session(user_id=str(owner_b), role="OWNER") as session:
        rows = session.execute(text("SELECT id FROM workspaces")).fetchall()
    assert [r.id for r in rows] == [ws_b]


def test_non_member_update_affects_zero_rows(
    superuser_session: Session, crypto_key: bytes
) -> None:
    owner_a = make_user(superuser_session, crypto_key=crypto_key, role="OWNER")
    ws_a = make_workspace(superuser_session, owner_id=owner_a)
    owner_b = make_user(superuser_session, crypto_key=crypto_key, role="OWNER")

    with db_base.rls_session(user_id=str(owner_b), role="OWNER") as session:
        result = session.execute(
            text("UPDATE workspaces SET name = 'pwned' WHERE id = :id"), {"id": ws_a}
        )
    assert result.rowcount == 0

    with db_base.service_session() as session:
        name = session.execute(
            text("SELECT name FROM workspaces WHERE id = :id"), {"id": ws_a}
        ).scalar_one()
    assert name != "pwned"


def test_non_member_delete_affects_zero_rows(
    superuser_session: Session, crypto_key: bytes
) -> None:
    owner_a = make_user(superuser_session, crypto_key=crypto_key, role="OWNER")
    ws_a = make_workspace(superuser_session, owner_id=owner_a)
    owner_b = make_user(superuser_session, crypto_key=crypto_key, role="OWNER")

    with db_base.rls_session(user_id=str(owner_b), role="OWNER") as session:
        result = session.execute(text("DELETE FROM workspaces WHERE id = :id"), {"id": ws_a})
    assert result.rowcount == 0


def test_non_member_cannot_see_other_workspaces_membership_list(
    superuser_session: Session, crypto_key: bytes
) -> None:
    owner_a = make_user(superuser_session, crypto_key=crypto_key, role="OWNER")
    ws_a = make_workspace(superuser_session, owner_id=owner_a)
    owner_b = make_user(superuser_session, crypto_key=crypto_key, role="OWNER")

    with db_base.rls_session(user_id=str(owner_b), role="OWNER") as session:
        rows = session.execute(
            text("SELECT user_id FROM workspace_members WHERE workspace_id = :ws"), {"ws": ws_a}
        ).fetchall()
    assert rows == []


def test_workspace_insert_requires_created_by_self(
    superuser_session: Session, crypto_key: bytes
) -> None:
    owner = make_user(superuser_session, crypto_key=crypto_key, role="OWNER")
    someone_else = uuid.uuid4()
    new_ws_id = uuid.uuid4()

    with (
        pytest.raises(DBAPIError, match="row-level security"),
        db_base.rls_session(user_id=str(owner), role="OWNER") as session,
    ):
        session.execute(
            text(
                "INSERT INTO workspaces (id, code, name, kind, purpose, created_by) "
                "VALUES (:id, :code, :name, 'LIVE', 'test', :created_by)"
            ),
            {
                "id": new_ws_id,
                "code": f"WS-{new_ws_id.hex[:8]}",
                "name": "should fail",
                "created_by": someone_else,
            },
        )
        session.commit()


def test_workspace_insert_succeeds_for_own_created_by(
    superuser_session: Session, crypto_key: bytes
) -> None:
    owner = make_user(superuser_session, crypto_key=crypto_key, role="OWNER")
    new_ws_id = uuid.uuid4()

    with db_base.rls_session(user_id=str(owner), role="OWNER") as session:
        session.execute(
            text(
                "INSERT INTO workspaces (id, code, name, kind, purpose, created_by) "
                "VALUES (:id, :code, :name, 'LIVE', 'test', :created_by)"
            ),
            {
                "id": new_ws_id,
                "code": f"WS-{new_ws_id.hex[:8]}",
                "name": "should succeed",
                "created_by": owner,
            },
        )

    with db_base.rls_session(user_id=str(owner), role="OWNER") as session:
        rows = session.execute(
            text("SELECT id FROM workspaces WHERE id = :id"), {"id": new_ws_id}
        ).fetchall()
    # The workspace row exists, but its creator isn't a member yet (that bootstrap insert is
    # a separate step — see test_service_role_can_bootstrap_workspace_and_membership) so it
    # correctly is not yet visible even to its own creator.
    assert rows == []


def test_service_role_can_bootstrap_workspace_and_membership(crypto_key: bytes) -> None:
    """The one privileged path: SERVICE (the internal worker/scheduler identity, spec §2) may
    create a workspace and its creator's OWNER membership row in the same transaction — the
    bootstrap the application performs after checking RBAC in Python (spec §18.2: RLS is
    enforcement-in-depth alongside, not instead of, application-level RBAC).
    """
    owner = uuid.uuid4()
    ws_id = uuid.uuid4()

    with db_base.service_session() as session:
        session.execute(
            text(
                "INSERT INTO users (id, email, name, role, password_hash, totp_secret_enc) "
                "VALUES (:id, :email, 'Bootstrap Owner', 'OWNER', 'x', :secret)"
            ),
            {"id": owner, "email": f"{owner}@example.test", "secret": b"placeholder"},
        )
        session.execute(
            text(
                "INSERT INTO workspaces (id, code, name, kind, purpose, created_by) "
                "VALUES (:id, :code, :name, 'LIVE', 'test', :created_by)"
            ),
            {"id": ws_id, "code": f"WS-{ws_id.hex[:8]}", "name": "bootstrap", "created_by": owner},
        )
        session.execute(
            text(
                "INSERT INTO workspace_members (workspace_id, user_id, role) "
                "VALUES (:ws, :uid, 'OWNER')"
            ),
            {"ws": ws_id, "uid": owner},
        )

    with db_base.rls_session(user_id=str(owner), role="OWNER") as session:
        rows = session.execute(
            text("SELECT id FROM workspaces WHERE id = :id"), {"id": ws_id}
        ).fetchall()
    assert [r.id for r in rows] == [ws_id]


def test_analyst_member_cannot_add_another_member(
    superuser_session: Session, crypto_key: bytes
) -> None:
    owner = make_user(superuser_session, crypto_key=crypto_key, role="OWNER")
    ws = make_workspace(superuser_session, owner_id=owner)
    analyst = make_user(superuser_session, crypto_key=crypto_key, role="ANALYST")
    superuser_session.execute(
        text(
            "INSERT INTO workspace_members (workspace_id, user_id, role) "
            "VALUES (:ws, :uid, 'ANALYST')"
        ),
        {"ws": ws, "uid": analyst},
    )
    superuser_session.commit()

    third = make_user(superuser_session, crypto_key=crypto_key, role="VIEWER")

    with (
        pytest.raises(DBAPIError, match="row-level security"),
        db_base.rls_session(user_id=str(analyst), role="ANALYST") as session,
    ):
        session.execute(
            text(
                "INSERT INTO workspace_members (workspace_id, user_id, role) "
                "VALUES (:ws, :uid, 'VIEWER')"
            ),
            {"ws": ws, "uid": third},
        )
        session.commit()


def test_owner_member_can_add_another_member(
    superuser_session: Session, crypto_key: bytes
) -> None:
    owner = make_user(superuser_session, crypto_key=crypto_key, role="OWNER")
    ws = make_workspace(superuser_session, owner_id=owner)
    viewer = make_user(superuser_session, crypto_key=crypto_key, role="VIEWER")

    with db_base.rls_session(user_id=str(owner), role="OWNER") as session:
        session.execute(
            text(
                "INSERT INTO workspace_members (workspace_id, user_id, role) "
                "VALUES (:ws, :uid, 'VIEWER')"
            ),
            {"ws": ws, "uid": viewer},
        )

    with db_base.service_session() as session:
        rows = session.execute(
            text("SELECT user_id FROM workspace_members WHERE workspace_id = :ws"), {"ws": ws}
        ).fetchall()
    assert {r.user_id for r in rows} == {owner, viewer}
