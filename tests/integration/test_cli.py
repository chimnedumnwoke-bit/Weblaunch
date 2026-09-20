"""CLI tests for `scout init` and `scout verify-ledger` (CLAUDE.md: "create them in M0; keep
them working").
"""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from typer.testing import CliRunner

from scout.cli import app
from scout.db import audit_service
from scout.db import base as db_base
from scout.ledger.audit import verify_chain

pytestmark = pytest.mark.integration

runner = CliRunner()


@pytest.fixture()
def crypto_key_env(monkeypatch: pytest.MonkeyPatch) -> bytes:
    key = Fernet.generate_key()
    monkeypatch.setenv("SCOUT_CRYPTO_KEY", key.decode("ascii"))
    return key


def test_verify_ledger_on_empty_chain_is_ok(crypto_key_env: bytes) -> None:
    result = runner.invoke(app, ["verify-ledger"])
    assert result.exit_code == 0
    assert "OK: hash chain intact" in result.stdout


def test_init_creates_owner_user_and_logs_to_audit_chain(crypto_key_env: bytes) -> None:
    cli_input = (
        "owner@example.com\nOwner One\nCorrectHorseBatteryStaple9!\nCorrectHorseBatteryStaple9!\n"
    )
    result = runner.invoke(app, ["init"], input=cli_input)
    assert result.exit_code == 0, result.stdout
    assert "Created OWNER user owner@example.com" in result.stdout
    assert "TOTP secret" in result.stdout
    assert "otpauth://totp/" in result.stdout

    with db_base.service_session() as session:
        chain = audit_service.fetch_chain(session)
    assert any(row.action == "user_created" for row in chain)
    assert verify_chain(chain).ok


def test_eval_stub_reports_target_milestone(crypto_key_env: bytes) -> None:
    result = runner.invoke(app, ["eval"])
    assert result.exit_code == 2
    assert "M3" in result.stdout


def test_run_stub_reports_target_milestone(crypto_key_env: bytes) -> None:
    result = runner.invoke(app, ["run", "HSG-2026-01"])
    assert result.exit_code == 2
    assert "M4" in result.stdout


def test_workspace_create_stub_reports_target_milestone(crypto_key_env: bytes) -> None:
    result = runner.invoke(app, ["workspace", "create", "fixtures/foo.yaml"])
    assert result.exit_code == 2
    assert "M1" in result.stdout
