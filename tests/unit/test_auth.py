"""Auth tests, written before the implementation (CLAUDE.md rule 3 covers security-critical
paths broadly; login is the M0 acceptance gate: "login requires TOTP" must never be bypassable).

Covers: argon2id password hashing, mandatory TOTP (spec §3.1, §18.2 — "TOTP mandatory for all
users"), and that the two checks cannot be reordered or short-circuited into a TOTP-less login.
"""

from __future__ import annotations

import pyotp
import pytest
from cryptography.fernet import Fernet

from scout.security.auth import (
    LoginResult,
    authenticate,
    generate_totp_secret,
    hash_password,
    verify_password,
)


@pytest.fixture()
def crypto_key() -> bytes:
    return Fernet.generate_key()


def test_hash_password_uses_argon2id() -> None:
    hashed = hash_password("correct horse battery staple")
    assert hashed.startswith("$argon2id$")


def test_verify_password_roundtrip() -> None:
    hashed = hash_password("correct horse battery staple")
    assert verify_password(hashed, "correct horse battery staple")
    assert not verify_password(hashed, "wrong password")


def test_password_alone_never_succeeds(crypto_key: bytes) -> None:
    """The single most important M0 property: correct password + no TOTP code != success."""
    password = "correct horse battery staple"
    hashed = hash_password(password)
    secret = generate_totp_secret()
    from scout.security.crypto import encrypt

    enc = encrypt(secret, crypto_key)

    result = authenticate(
        password=password,
        password_hash=hashed,
        totp_code=None,
        totp_secret_enc=enc,
        crypto_key=crypto_key,
    )
    assert result is LoginResult.TOTP_REQUIRED
    assert result is not LoginResult.SUCCESS


def test_correct_password_and_totp_succeeds(crypto_key: bytes) -> None:
    password = "correct horse battery staple"
    hashed = hash_password(password)
    secret = generate_totp_secret()
    from scout.security.crypto import encrypt

    enc = encrypt(secret, crypto_key)
    code = pyotp.TOTP(secret).now()

    result = authenticate(
        password=password,
        password_hash=hashed,
        totp_code=code,
        totp_secret_enc=enc,
        crypto_key=crypto_key,
    )
    assert result is LoginResult.SUCCESS


def test_wrong_password_fails_even_with_correct_totp(crypto_key: bytes) -> None:
    hashed = hash_password("correct horse battery staple")
    secret = generate_totp_secret()
    from scout.security.crypto import encrypt

    enc = encrypt(secret, crypto_key)
    code = pyotp.TOTP(secret).now()

    result = authenticate(
        password="wrong password",
        password_hash=hashed,
        totp_code=code,
        totp_secret_enc=enc,
        crypto_key=crypto_key,
    )
    assert result is LoginResult.INVALID_CREDENTIALS


def test_correct_password_wrong_totp_fails(crypto_key: bytes) -> None:
    password = "correct horse battery staple"
    hashed = hash_password(password)
    secret = generate_totp_secret()
    from scout.security.crypto import encrypt

    enc = encrypt(secret, crypto_key)

    result = authenticate(
        password=password,
        password_hash=hashed,
        totp_code="000000",
        totp_secret_enc=enc,
        crypto_key=crypto_key,
    )
    assert result is LoginResult.INVALID_TOTP


def test_inactive_account_never_succeeds(crypto_key: bytes) -> None:
    password = "correct horse battery staple"
    hashed = hash_password(password)
    secret = generate_totp_secret()
    from scout.security.crypto import encrypt

    enc = encrypt(secret, crypto_key)
    code = pyotp.TOTP(secret).now()

    result = authenticate(
        password=password,
        password_hash=hashed,
        totp_code=code,
        totp_secret_enc=enc,
        crypto_key=crypto_key,
        active=False,
    )
    assert result is LoginResult.ACCOUNT_INACTIVE


def test_generate_totp_secret_is_usable_by_pyotp() -> None:
    secret = generate_totp_secret()
    totp = pyotp.TOTP(secret)
    assert totp.verify(totp.now())
