"""End-to-end auth API tests (spec §22): the M0 acceptance criterion "login requires TOTP"
proven through the real HTTP + DB stack, not just the pure `authenticate()` function.
"""

from __future__ import annotations

import pyotp
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from scout.security.auth import generate_totp_secret
from scout.security.crypto import encrypt
from tests.integration.conftest import make_user

pytestmark = pytest.mark.integration


@pytest.fixture()
def crypto_key_env(monkeypatch: pytest.MonkeyPatch) -> bytes:
    key = Fernet.generate_key()
    monkeypatch.setenv("SCOUT_CRYPTO_KEY", key.decode("ascii"))
    return key


@pytest.fixture()
def client(crypto_key_env: bytes) -> TestClient:
    from scout.api.app import create_app

    # https base_url: the session cookie is Secure (spec §18.6), and httpx's cookie jar
    # correctly refuses to send a Secure cookie back over plain http, even against the ASGI
    # transport where "http" vs "https" is otherwise just a URL string.
    return TestClient(create_app(), base_url="https://testserver")


@pytest.fixture()
def user_with_secret(superuser_session: Session, crypto_key_env: bytes) -> tuple[str, str, str]:
    """Returns (email, password, totp_secret) for a freshly-created OWNER user.

    ``make_user`` generates its own TOTP secret internally (encrypted with the fixture's
    per-test key); this overwrites it with a secret this test also knows in plaintext, so it
    can compute valid TOTP codes, still encrypted with the same key the app will decrypt with.
    """
    password = "correct horse battery staple"
    secret = generate_totp_secret()
    user_id = make_user(
        superuser_session, crypto_key=crypto_key_env, role="OWNER", password=password
    )
    superuser_session.execute(
        text("UPDATE users SET totp_secret_enc = :enc WHERE id = :id"),
        {"enc": encrypt(secret, crypto_key_env), "id": user_id},
    )
    superuser_session.commit()
    email = superuser_session.execute(
        text("SELECT email FROM users WHERE id = :id"), {"id": user_id}
    ).scalar_one()
    return email, password, secret


def test_login_requires_totp_password_alone_is_insufficient(
    client: TestClient, user_with_secret: tuple[str, str, str]
) -> None:
    email, password, _secret = user_with_secret

    resp = client.post("/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    assert "pending_token" in resp.json()
    # Crucially: no session cookie yet. Password alone never authenticates.
    assert "scout_session" not in resp.cookies


def test_full_login_flow_succeeds_with_correct_password_and_totp(
    client: TestClient, user_with_secret: tuple[str, str, str]
) -> None:
    email, password, secret = user_with_secret

    login_resp = client.post("/auth/login", json={"email": email, "password": password})
    pending_token = login_resp.json()["pending_token"]

    code = pyotp.TOTP(secret).now()
    totp_resp = client.post("/auth/totp", json={"pending_token": pending_token, "code": code})
    assert totp_resp.status_code == 204
    assert "scout_session" in totp_resp.cookies

    logout_resp = client.post("/auth/logout")
    assert logout_resp.status_code == 204


def test_wrong_password_is_rejected(
    client: TestClient, user_with_secret: tuple[str, str, str]
) -> None:
    email, _password, _secret = user_with_secret
    resp = client.post("/auth/login", json={"email": email, "password": "wrong password"})
    assert resp.status_code == 401


def test_unknown_email_is_rejected_generically(client: TestClient) -> None:
    resp = client.post(
        "/auth/login", json={"email": "nobody@example.com", "password": "whatever"}
    )
    assert resp.status_code == 401


def test_wrong_totp_code_is_rejected(
    client: TestClient, user_with_secret: tuple[str, str, str]
) -> None:
    email, password, _secret = user_with_secret
    login_resp = client.post("/auth/login", json={"email": email, "password": password})
    pending_token = login_resp.json()["pending_token"]

    resp = client.post("/auth/totp", json={"pending_token": pending_token, "code": "000000"})
    assert resp.status_code == 401
    assert "scout_session" not in resp.cookies


def test_pending_token_is_single_use(
    client: TestClient, user_with_secret: tuple[str, str, str]
) -> None:
    email, password, secret = user_with_secret
    login_resp = client.post("/auth/login", json={"email": email, "password": password})
    pending_token = login_resp.json()["pending_token"]
    code = pyotp.TOTP(secret).now()

    first = client.post("/auth/totp", json={"pending_token": pending_token, "code": code})
    assert first.status_code == 204

    second = client.post("/auth/totp", json={"pending_token": pending_token, "code": code})
    assert second.status_code == 401


def test_inactive_account_cannot_login(
    client: TestClient, superuser_session: Session, crypto_key_env: bytes
) -> None:
    password = "correct horse battery staple"
    user_id = make_user(
        superuser_session, crypto_key=crypto_key_env, role="OWNER", password=password
    )
    superuser_session.execute(
        text("UPDATE users SET active = false WHERE id = :id"), {"id": user_id}
    )
    superuser_session.commit()
    email = superuser_session.execute(
        text("SELECT email FROM users WHERE id = :id"), {"id": user_id}
    ).scalar_one()

    resp = client.post("/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 401


def test_logout_without_a_session_is_rejected(client: TestClient) -> None:
    resp = client.post("/auth/logout")
    assert resp.status_code == 401


def test_session_cookie_is_httponly_and_secure(
    client: TestClient, user_with_secret: tuple[str, str, str]
) -> None:
    email, password, secret = user_with_secret
    login_resp = client.post("/auth/login", json={"email": email, "password": password})
    pending_token = login_resp.json()["pending_token"]
    code = pyotp.TOTP(secret).now()

    resp = client.post(
        "/auth/totp", json={"pending_token": pending_token, "code": code}, follow_redirects=False
    )
    set_cookie = resp.headers.get("set-cookie", "")
    assert "httponly" in set_cookie.lower()
    assert "secure" in set_cookie.lower()
