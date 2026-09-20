"""The `scout` CLI (spec §22: "CLI mirrors the main operations").

CLAUDE.md requires `scout verify-ledger` and `scout eval` to exist and keep working from M0
onward, growing in what they check/do as later milestones land. The rest of spec §22's CLI
surface is registered here as stubs so the full command surface is discoverable now, each
naming the milestone that will implement it — never guessing at behaviour ahead of its
milestone (CLAUDE.md rule 4).
"""

from __future__ import annotations

import uuid

import pyotp
import typer
from sqlalchemy import select

from scout.config import ConfigError, load_config
from scout.db import audit_service
from scout.db import base as db_base
from scout.db.ledger_models import Claim
from scout.db.models import User
from scout.ledger.audit import verify_chain
from scout.ledger.seed import seed_internal_entities
from scout.ledger.service import compute_claim_confidence
from scout.security.auth import generate_totp_secret, hash_password
from scout.security.crypto import CryptoConfigError, encrypt, load_key_from_env

app = typer.Typer(name="scout", help="Bannerman SCOUT — intelligence and origination system.")
workspace_app = typer.Typer(help="Workspace commands (spec §4.1).")
monitor_app = typer.Typer(help="Monitor commands (spec §14).")
app.add_typer(workspace_app, name="workspace")
app.add_typer(monitor_app, name="monitor")

NOT_YET_IMPLEMENTED = 2


def _stub(command: str, milestone: str, reason: str) -> None:
    typer.echo(f"scout {command}: not implemented until {milestone} ({reason}).")
    raise typer.Exit(code=NOT_YET_IMPLEMENTED)


@app.command()
def init(
    email: str = typer.Option(..., prompt=True, help="Email for the first OWNER account."),
    name: str = typer.Option(..., prompt=True),
    password: str = typer.Option(
        ..., prompt=True, hide_input=True, confirmation_prompt=True
    ),
) -> None:
    """Validate config (spec §0.4) and create the first OWNER account.

    Startup MUST fail loudly on invalid config — this is the first thing every operational
    path does, CLI included, not just the API.
    """
    try:
        load_config()
    except ConfigError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo("Config OK: every config/*.yaml file validated.")

    try:
        crypto_key = load_key_from_env()
    except CryptoConfigError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc

    secret = generate_totp_secret()
    user_id = uuid.uuid4()

    with db_base.service_session() as session:
        session.add(
            User(
                id=user_id,
                email=email,
                name=name,
                role="OWNER",
                password_hash=hash_password(password),
                totp_secret_enc=encrypt(secret, crypto_key),
                active=True,
            )
        )
        audit_service.append(
            session,
            actor_type="user",
            actor_id=str(user_id),
            action="user_created",
            object_type="user",
            object_id=str(user_id),
            data={"role": "OWNER", "via": "scout init"},
        )
        # Spec §8.4: "Bannerman, its principals and its consultant are is_internal entities."
        seed_internal_entities(session)

    uri = pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name="Bannerman SCOUT")
    typer.echo(f"Created OWNER user {email} ({user_id}).")
    typer.echo(f"TOTP secret (store safely, shown once): {secret}")
    typer.echo(f"Add to an authenticator app via this URI:\n  {uri}")
    typer.echo(
        "TOTP is mandatory (spec §18.2) — this account cannot log in until it is set up."
    )


@app.command("verify-ledger")
def verify_ledger() -> None:
    """Recompute confidence, check invariants, and verify the audit hash chain (spec §18.7).

    Spec §11.6: "scout verify-ledger recomputes all claims and fails if any stored value
    differs from the recomputed value." Recompute is read-only — it calls
    :func:`scout.ledger.service.compute_claim_confidence`, the non-mutating half of the
    engine, so verification never writes a row (no status flip, no audit entry, no spurious
    ``claim_confidence_log`` row) itself.

    Invariant checks (I1-I14) beyond the recompute-vs-stored comparison are enforced by DB
    triggers and RLS at write time (see migrations/versions/0003_ledger_core.py and
    tests/integration/test_invariants.py) rather than re-walked here.
    """
    typer.echo("Verifying audit_log hash chain (spec §18.7)...")
    with db_base.service_session() as session:
        chain = audit_service.fetch_chain(session)

    result = verify_chain(chain)
    typer.echo(f"  {len(chain)} audit_log row(s) checked.")
    if result.ok:
        typer.echo("  OK: hash chain intact, no tampering detected.")
    else:
        typer.echo(
            f"  FAILED: {len(result.tampered_ids)} tampered row(s): {result.tampered_ids}"
        )

    typer.echo("Recomputing confidence for every claim (spec §11.6)...")
    mismatches: list[str] = []
    with db_base.service_session() as session:
        claim_ids = session.execute(select(Claim.id)).scalars().all()
        for claim_id in claim_ids:
            claim = session.execute(select(Claim).where(Claim.id == claim_id)).scalar_one()
            recomputed = compute_claim_confidence(session, claim_id)

            stored_confidence = (
                round(float(claim.confidence), 3) if claim.confidence is not None else None
            )
            recomputed_confidence = (
                round(recomputed.confidence, 3) if recomputed.confidence is not None else None
            )
            if (
                claim.status != recomputed.status.value
                or stored_confidence != recomputed_confidence
                or claim.input_status != recomputed.input_status
            ):
                mismatches.append(
                    f"{claim_id}: stored(status={claim.status}, "
                    f"confidence={stored_confidence}, input_status={claim.input_status}) != "
                    f"recomputed(status={recomputed.status.value}, "
                    f"confidence={recomputed_confidence}, "
                    f"input_status={recomputed.input_status})"
                )
        # Read-only pass: compute_claim_confidence never mutates the session, so there is
        # nothing for service_session()'s implicit commit-on-exit to persist here.

    typer.echo(f"  {len(claim_ids)} claim(s) checked.")
    if mismatches:
        typer.echo(f"  FAILED: {len(mismatches)} claim(s) with stale stored confidence:")
        for line in mismatches:
            typer.echo(f"    {line}")
    else:
        typer.echo("  OK: every claim's stored confidence matches the recomputed value.")

    if not result.ok or mismatches:
        raise typer.Exit(code=1)


@app.command()
def eval() -> None:  # noqa: A001 - name matches spec's CLI surface exactly
    """Run gold sets and report the spec §1.5 metrics (spec §23.3)."""
    _stub("eval", "M3", "gold sets and the extraction/verification pipeline don't exist yet")


@app.command()
def run(workspace: str = typer.Argument(..., help="Workspace code.")) -> None:
    """Execute a research run for a workspace (spec §6)."""
    _stub("run", "M4", "the agent runtime, tool registry and frontier don't exist yet")


@app.command()
def brief(workspace: str = typer.Argument(..., help="Workspace code.")) -> None:
    """Generate a Deal Intelligence Brief (spec §15.2)."""
    _stub("brief", "M5", "the writer and output validator don't exist yet")


@app.command("person-export")
def person_export(person: str = typer.Argument(..., help="Person entity id.")) -> None:
    """Export every claim and source about a named person (spec §18.5 data-subject support)."""
    _stub("person-export", "M1", "the claims/entities schema doesn't exist yet")


@app.command()
def redact(
    target: str = typer.Argument(..., help="Claim, evidence, snapshot or note id."),
    reason: str = typer.Option(..., help="Required reason, written to the audit log."),
) -> None:
    """Redact content for a data-subject or legal reason (spec §18.9)."""
    _stub("redact", "M1", "the claims/evidence schema redact() targets doesn't exist yet")


@workspace_app.command("create")
def workspace_create(
    intake_file: str = typer.Argument(..., help="Path to a WorkspaceIntake YAML file."),
) -> None:
    """Create a workspace from a WorkspaceIntake (spec §4.1)."""
    _stub(
        "workspace create",
        "M1",
        "known_facts must become PRINCIPAL_REPORT claims via the ledger service, "
        "which doesn't exist yet",
    )


@monitor_app.command("tick")
def monitor_tick() -> None:
    """Run one scheduler tick across all due watch targets (spec §14.2)."""
    _stub("monitor tick", "M7", "watch_targets and the monitor pipeline don't exist yet")


if __name__ == "__main__":
    app()
