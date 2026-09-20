"""Engine, session factory and the row-level-security session-variable helper (spec §18.2).

Two roles, two env vars, on purpose:

* ``DATABASE_URL`` — the migration/owner role (superuser in the docker-compose dev setup).
  Alembic uses this. It owns the tables and therefore bypasses RLS, which is correct for
  schema management and wrong for serving requests.
* ``DATABASE_URL_APP`` — the least-privilege ``scout_app`` role the API and worker connect
  as. RLS policies apply to it. There is deliberately no fallback from one to the other:
  falling back to the owner role would silently defeat row-level security.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    pass


_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        url = os.environ.get("DATABASE_URL_APP")
        if not url:
            raise RuntimeError(
                "DATABASE_URL_APP is not set. The application MUST connect as the "
                "least-privilege scout_app role, not the migration/owner role, or "
                "row-level security is silently bypassed (spec §18.2)."
            )
        _engine = create_engine(url, pool_pre_ping=True)
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    global _session_factory
    if _session_factory is None:
        _session_factory = sessionmaker(bind=get_engine(), expire_on_commit=False)
    return _session_factory


def reset_engine_for_tests() -> None:
    """Test-only: drop the cached engine/session factory so a new DATABASE_URL_APP is picked
    up. Never called from application code.
    """
    global _engine, _session_factory
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _session_factory = None


@contextmanager
def rls_session(*, user_id: str | None, role: str) -> Iterator[Session]:
    """A session with ``scout.user_id``/``scout.role`` set for this transaction only.

    Spec §18.2: "every request sets scout.user_id and scout.role for the transaction;
    policies filter ... Application code MUST NOT be the only enforcement layer." Uses
    ``set_config(..., true)`` (transaction-local) rather than a bare ``SET LOCAL`` string so
    the values are bound parameters, not interpolated SQL.
    """
    factory = get_session_factory()
    with factory() as session, session.begin():
        session.execute(
            text("SELECT set_config('scout.user_id', :uid, true)"), {"uid": user_id or ""}
        )
        session.execute(text("SELECT set_config('scout.role', :role, true)"), {"role": role})
        yield session


@contextmanager
def service_session() -> Iterator[Session]:
    """A session running as the trusted internal SERVICE role with no user_id — for workers,
    the scheduler, and bootstrap operations (e.g. creating the first membership row for a new
    workspace) that RLS policies explicitly carve out for SERVICE (spec §2: "SERVICE ... no UI
    login", i.e. internal-only, not subject to workspace ACL by human identity).
    """
    with rls_session(user_id=None, role="SERVICE") as session:
        yield session
