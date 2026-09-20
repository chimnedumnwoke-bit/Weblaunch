"""Fixtures shared by DB-backed integration tests.

Requires a running Postgres with the M0 baseline migration applied (``docker compose up -d db
&& uv run alembic upgrade head``). Tests skip gracefully — never error — if the database is
unreachable, so `pytest -q` stays usable without the stack running; CI always has the stack up
(see .github/workflows/ci.yml) so these tests are never silently skipped there.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from scout.db import base as db_base
from scout.security.auth import generate_totp_secret, hash_password
from scout.security.crypto import encrypt

SUPERUSER_DSN = os.environ.get(
    "DATABASE_URL", "postgresql+psycopg://postgres:scout_dev_password@localhost:5432/scout"
)
APP_DSN = os.environ.get(
    "DATABASE_URL_APP",
    "postgresql+psycopg://scout_app:scout_app_dev_password@localhost:5432/scout",
)


def _database_reachable() -> bool:
    try:
        engine = create_engine(SUPERUSER_DSN)
        with engine.connect() as conn:
            conn.execute(text("SELECT 1 FROM audit_log LIMIT 1"))
        engine.dispose()
        return True
    except Exception:
        return False


@pytest.fixture(scope="session", autouse=True)
def _require_db() -> Iterator[None]:
    if not _database_reachable():
        pytest.skip(
            "Postgres with the M0 baseline migration is not reachable; run "
            "`docker compose up -d db && uv run alembic upgrade head` first.",
            allow_module_level=True,
        )
    yield


@pytest.fixture(scope="session")
def superuser_engine() -> Iterator[Engine]:
    engine = create_engine(SUPERUSER_DSN)
    yield engine
    engine.dispose()


@pytest.fixture()
def superuser_session(superuser_engine: Engine) -> Iterator[Session]:
    factory = sessionmaker(bind=superuser_engine)
    with factory() as session:
        yield session


@pytest.fixture(autouse=True)
def _clean_tables(superuser_session: Session) -> Iterator[None]:
    """Each test starts from an empty ledger (TRUNCATE is a statement-level operation, not
    caught by the row-level append-only triggers, so this is the superuser doing housekeeping
    outside the append-only guarantee, not a demonstration that it can be bypassed).

    Only "root" tables are listed explicitly; CASCADE clears everything that references them
    (claims/evidence/gaps/etc. via `entities`/`sources`/`predicates`; signals/hypotheses/
    outputs/notes/research_runs/opportunities/etc. via `workspaces`).
    """
    superuser_session.execute(
        text(
            "TRUNCATE audit_log, workspace_members, workspaces, users, sessions, "
            "pending_logins, entities, predicates, sources, source_clusters, conflicts, "
            "connectors, jobs RESTART IDENTITY CASCADE"
        )
    )
    superuser_session.commit()
    yield


@pytest.fixture(autouse=True)
def _app_engine_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("DATABASE_URL_APP", APP_DSN)
    db_base.reset_engine_for_tests()
    yield
    db_base.reset_engine_for_tests()


@pytest.fixture()
def crypto_key() -> bytes:
    from cryptography.fernet import Fernet

    return Fernet.generate_key()


def make_user(
    superuser_session: Session,
    *,
    crypto_key: bytes,
    role: str,
    email: str | None = None,
    password: str = "correct horse battery staple",
) -> uuid.UUID:
    user_id = uuid.uuid4()
    secret = generate_totp_secret()
    superuser_session.execute(
        text(
            """
            INSERT INTO users (id, email, name, role, password_hash, totp_secret_enc, active)
            VALUES (:id, :email, :name, :role, :password_hash, :totp_secret_enc, true)
            """
        ),
        {
            "id": user_id,
            "email": email or f"{user_id}@example.com",
            "name": f"Test {role}",
            "role": role,
            "password_hash": hash_password(password),
            "totp_secret_enc": encrypt(secret, crypto_key),
        },
    )
    superuser_session.commit()
    return user_id


def make_workspace(
    superuser_session: Session, *, owner_id: uuid.UUID, code: str | None = None
) -> uuid.UUID:
    ws_id = uuid.uuid4()
    code = code or f"WS-{ws_id.hex[:8]}"
    superuser_session.execute(
        text(
            """
            INSERT INTO workspaces (id, code, name, kind, purpose, created_by)
            VALUES (:id, :code, :name, 'LIVE', 'test', :created_by)
            """
        ),
        {"id": ws_id, "code": code, "name": code, "created_by": owner_id},
    )
    superuser_session.execute(
        text(
            "INSERT INTO workspace_members (workspace_id, user_id, role) "
            "VALUES (:ws, :uid, 'OWNER')"
        ),
        {"ws": ws_id, "uid": owner_id},
    )
    superuser_session.commit()
    return ws_id


@pytest.fixture()
def now() -> datetime:
    return datetime.now(UTC)
