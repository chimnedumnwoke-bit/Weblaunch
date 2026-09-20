"""Server-side session and pending-login storage (spec §18.2).

Timeouts are the exact values spec §18.2 states in prose ("idle (30 min) and absolute (12 h)
timeouts"), not config — unlike tier weights, thresholds and predicates, session timeouts are
not in CLAUDE.md's "config over code" list, so they are named constants here rather than a new
config file inventing configurability the spec never asked for.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from scout.db.models import PendingLogin, SessionRecord, User
from scout.security.auth import generate_session_token

PENDING_LOGIN_TTL = timedelta(minutes=5)
SESSION_IDLE_TIMEOUT = timedelta(minutes=30)
SESSION_ABSOLUTE_TIMEOUT = timedelta(hours=12)


def create_pending_login(session: Session, *, user_id: uuid.UUID) -> str:
    token = generate_session_token()
    now = datetime.now(UTC)
    session.add(
        PendingLogin(
            token=token, user_id=user_id, created_at=now, expires_at=now + PENDING_LOGIN_TTL
        )
    )
    session.flush()
    return token


def consume_pending_login(session: Session, *, token: str) -> uuid.UUID | None:
    """Look up and delete a pending login in one step (single use). Returns None if the token
    is unknown or expired.
    """
    row = session.execute(
        select(PendingLogin).where(PendingLogin.token == token)
    ).scalar_one_or_none()
    if row is None:
        return None
    session.execute(delete(PendingLogin).where(PendingLogin.token == token))
    if row.expires_at < datetime.now(UTC):
        return None
    return row.user_id


def create_session(session: Session, *, user_id: uuid.UUID, role: str) -> str:
    session_id = generate_session_token()
    now = datetime.now(UTC)
    session.add(
        SessionRecord(
            id=session_id,
            user_id=user_id,
            role=role,
            created_at=now,
            last_seen_at=now,
            expires_at=now + SESSION_ABSOLUTE_TIMEOUT,
        )
    )
    session.flush()
    return session_id


@dataclass(frozen=True)
class ActiveSession:
    session_id: str
    user_id: uuid.UUID
    role: str


def touch_session(session: Session, *, session_id: str) -> ActiveSession | None:
    """Validate a session against both timeouts and slide the idle window forward.

    Returns None (and, for an idle-expired or absolute-expired session, deletes the row) if
    the session is not currently valid — the caller must treat that exactly like "no session".
    """
    row = session.execute(
        select(SessionRecord).where(SessionRecord.id == session_id)
    ).scalar_one_or_none()
    if row is None:
        return None

    now = datetime.now(UTC)
    idle_for = now - row.last_seen_at
    if now >= row.expires_at or idle_for >= SESSION_IDLE_TIMEOUT:
        session.execute(delete(SessionRecord).where(SessionRecord.id == session_id))
        return None

    row.last_seen_at = now
    session.flush()
    return ActiveSession(session_id=row.id, user_id=row.user_id, role=row.role)


def delete_session(session: Session, *, session_id: str) -> None:
    session.execute(delete(SessionRecord).where(SessionRecord.id == session_id))


def get_user_by_email(session: Session, *, email: str) -> User | None:
    return session.execute(select(User).where(User.email == email)).scalar_one_or_none()


def get_user(session: Session, *, user_id: uuid.UUID) -> User | None:
    return session.execute(select(User).where(User.id == user_id)).scalar_one_or_none()
