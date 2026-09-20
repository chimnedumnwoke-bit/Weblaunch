"""Encryption at rest for secrets (spec §18.6): TOTP secrets now, connector credentials and
OAuth refresh tokens from M2/M8 onward. All through the same Fernet key, sourced only from the
environment — never hard-coded, never derived from something guessable.
"""

from __future__ import annotations

import os

from cryptography.fernet import Fernet, InvalidToken


class CryptoConfigError(Exception):
    """The crypto key is missing or malformed. Startup MUST abort, never fall back."""


def load_key_from_env(var_name: str = "SCOUT_CRYPTO_KEY") -> bytes:
    raw = os.environ.get(var_name)
    if not raw:
        raise CryptoConfigError(
            f"{var_name} is not set. Generate one with "
            '`python -c "from cryptography.fernet import Fernet; '
            'print(Fernet.generate_key().decode())"` and set it in the environment '
            "(spec §18.6: secrets only via environment or Docker secrets)."
        )
    key = raw.encode("ascii")
    try:
        Fernet(key)
    except (ValueError, TypeError) as exc:
        raise CryptoConfigError(f"{var_name} is not a valid Fernet key: {exc}") from exc
    return key


def encrypt(plaintext: str, key: bytes) -> bytes:
    return Fernet(key).encrypt(plaintext.encode("utf-8"))


def decrypt(token: bytes, key: bytes) -> str:
    try:
        return Fernet(key).decrypt(token).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("failed to decrypt: invalid token or wrong key") from exc
