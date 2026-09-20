"""FastAPI dependencies: DB sessions and the authenticated-session guard (spec §18.2)."""

from __future__ import annotations

from collections.abc import Iterator

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from scout.db import base as db_base
from scout.db import session_service

SESSION_COOKIE_NAME = "scout_session"


def get_anonymous_db() -> Iterator[Session]:
    """A DB session for pre-authentication endpoints (login, TOTP) — runs as SERVICE since no
    user identity exists yet. `users`, `sessions` and `pending_logins` carry no RLS policy, so
    this grants no more access than any other scout_app session would.
    """
    with db_base.service_session() as session:
        yield session


def get_current_session(
    request: Request, db: Session = Depends(get_anonymous_db)
) -> session_service.ActiveSession:
    session_id = request.cookies.get(SESSION_COOKIE_NAME)
    if not session_id:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not authenticated")
    active = session_service.touch_session(db, session_id=session_id)
    if active is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "session expired or invalid")
    return active
