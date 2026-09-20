"""Tests for Fernet-based secret encryption (spec §18.6)."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from scout.security.crypto import CryptoConfigError, decrypt, encrypt, load_key_from_env


def test_roundtrip() -> None:
    key = Fernet.generate_key()
    token = encrypt("super-secret-value", key)
    assert token != b"super-secret-value"
    assert decrypt(token, key) == "super-secret-value"


def test_decrypt_with_wrong_key_fails() -> None:
    key_a = Fernet.generate_key()
    key_b = Fernet.generate_key()
    token = encrypt("secret", key_a)
    with pytest.raises(ValueError, match="decrypt"):
        decrypt(token, key_b)


def test_load_key_from_env_missing_aborts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SCOUT_CRYPTO_KEY", raising=False)
    with pytest.raises(CryptoConfigError):
        load_key_from_env()


def test_load_key_from_env_present(monkeypatch: pytest.MonkeyPatch) -> None:
    key = Fernet.generate_key()
    monkeypatch.setenv("SCOUT_CRYPTO_KEY", key.decode("ascii"))
    loaded = load_key_from_env()
    assert decrypt(encrypt("x", loaded), loaded) == "x"


def test_load_key_from_env_malformed_aborts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCOUT_CRYPTO_KEY", "not-a-valid-fernet-key")
    with pytest.raises(CryptoConfigError):
        load_key_from_env()
