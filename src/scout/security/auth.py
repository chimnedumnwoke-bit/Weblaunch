"""Authentication (spec §18.2): argon2id passwords, mandatory TOTP, server-side sessions.

``authenticate`` is the single choke point for login. It is written so that a caller cannot
accidentally produce ``LoginResult.SUCCESS`` without both a correct password AND a correct TOTP
code — there is no code path that returns SUCCESS from password alone. TOTP is not optional and
is never skipped for any role, including OWNER (spec §3.1: "TOTP mandatory").
"""

from __future__ import annotations

import secrets
from enum import StrEnum

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

from scout.security.crypto import decrypt

_hasher = PasswordHasher()  # argon2-cffi defaults to the Argon2id variant.


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except VerifyMismatchError:
        return False


def generate_totp_secret() -> str:
    return pyotp.random_base32()


def verify_totp(secret: str, code: str) -> bool:
    return pyotp.TOTP(secret).verify(code, valid_window=1)


def generate_session_token() -> str:
    """Opaque, unguessable server-side session identifier (spec §18.2: server-side sessions)."""
    return secrets.token_urlsafe(32)


class LoginResult(StrEnum):
    SUCCESS = "success"
    INVALID_CREDENTIALS = "invalid_credentials"
    TOTP_REQUIRED = "totp_required"
    INVALID_TOTP = "invalid_totp"
    ACCOUNT_INACTIVE = "account_inactive"


def authenticate(
    *,
    password: str,
    password_hash: str,
    totp_code: str | None,
    totp_secret_enc: bytes,
    crypto_key: bytes,
    active: bool = True,
) -> LoginResult:
    """Evaluate one login attempt. Never returns SUCCESS unless both factors check out."""
    if not active:
        return LoginResult.ACCOUNT_INACTIVE
    if not verify_password(password_hash, password):
        return LoginResult.INVALID_CREDENTIALS
    if not totp_code:
        return LoginResult.TOTP_REQUIRED
    secret = decrypt(totp_secret_enc, crypto_key)
    if not verify_totp(secret, totp_code):
        return LoginResult.INVALID_TOTP
    return LoginResult.SUCCESS
