"""POST /auth/login, POST /auth/totp, POST /auth/logout (spec §22).

Two-step login, matching the two endpoints the spec names separately: `/auth/login` verifies
the password and returns a short-lived `pending_token` (spec §18.2: TOTP is mandatory, so a
password alone MUST NOT be enough to reach an authenticated session — see
tests/unit/test_auth.py::test_password_alone_never_succeeds for the property this enforces);
`/auth/totp` verifies the TOTP code against that pending token and only then opens a real
server-side session.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, EmailStr
from sqlalchemy.orm import Session

from scout.api.deps import SESSION_COOKIE_NAME, get_anonymous_db, get_current_session
from scout.db import audit_service, session_service
from scout.security.auth import verify_password, verify_totp
from scout.security.crypto import decrypt

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class LoginResponse(BaseModel):
    pending_token: str


class TotpRequest(BaseModel):
    pending_token: str
    code: str


@router.post("/login", response_model=LoginResponse)
def login(
    body: LoginRequest,
    request: Request,
    db: Session = Depends(get_anonymous_db),
) -> LoginResponse:
    user = session_service.get_user_by_email(db, email=body.email)

    if user is None or not user.active or not verify_password(user.password_hash, body.password):
        audit_service.append(
            db,
            actor_type="anonymous",
            actor_id=None,
            action="login_failed",
            data={"email": body.email},
        )
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid credentials")

    pending_token = session_service.create_pending_login(db, user_id=user.id)
    audit_service.append(
        db,
        actor_type="user",
        actor_id=str(user.id),
        action="login_password_verified_totp_pending",
    )
    return LoginResponse(pending_token=pending_token)


@router.post("/totp", status_code=status.HTTP_204_NO_CONTENT)
def submit_totp(
    body: TotpRequest,
    response: Response,
    request: Request,
    db: Session = Depends(get_anonymous_db),
) -> None:
    crypto_key: bytes = request.app.state.crypto_key
    user_id = session_service.consume_pending_login(db, token=body.pending_token)
    if user_id is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "login not pending or expired")

    user = session_service.get_user(db, user_id=user_id)
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "login not pending or expired")

    secret = decrypt(user.totp_secret_enc, crypto_key)
    if not verify_totp(secret, body.code):
        audit_service.append(
            db, actor_type="user", actor_id=str(user.id), action="login_totp_failed"
        )
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid TOTP code")

    session_id = session_service.create_session(db, user_id=user.id, role=user.role)
    audit_service.append(db, actor_type="user", actor_id=str(user.id), action="login_success")

    response.set_cookie(
        SESSION_COOKIE_NAME,
        session_id,
        httponly=True,
        secure=True,
        samesite="lax",
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    response: Response,
    db: Session = Depends(get_anonymous_db),
    active: session_service.ActiveSession = Depends(get_current_session),
) -> None:
    session_service.delete_session(db, session_id=active.session_id)
    audit_service.append(
        db, actor_type="user", actor_id=str(active.user_id), action="logout"
    )
    response.delete_cookie(SESSION_COOKIE_NAME)
