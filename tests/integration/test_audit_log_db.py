"""DB-backed audit log tests: append-only enforcement (trigger + privilege grants) and
tamper detection against a real Postgres instance (spec §18.7, §19.1 rule 1; ADV-15).

The pure hash-chain logic itself is exhaustively covered without a database in
tests/unit/test_audit_chain.py — these tests prove the database actually enforces what that
logic assumes: nobody can UPDATE or DELETE a row, not even the table owner.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from scout.db import audit_service
from scout.db import base as db_base
from scout.ledger.audit import verify_chain

pytestmark = pytest.mark.integration


def test_append_and_fetch_round_trip(now: datetime) -> None:
    with db_base.service_session() as session:
        audit_service.append(session, actor_type="user", actor_id="u1", action="login")
        audit_service.append(session, actor_type="user", actor_id="u1", action="logout")
        audit_service.append(
            session, actor_type="run", actor_id="r1", action="claim_written", data={"c": "C1"}
        )

    with db_base.service_session() as session:
        chain = audit_service.fetch_chain(session)

    assert [row.action for row in chain] == ["login", "logout", "claim_written"]
    result = verify_chain(chain)
    assert result.ok
    assert result.tampered_ids == []


def test_scout_app_cannot_update_audit_log() -> None:
    with db_base.service_session() as session:
        audit_service.append(session, actor_type="user", actor_id="u1", action="login")

    with pytest.raises(DBAPIError, match="permission denied"), db_base.service_session() as s:
        s.execute(text("UPDATE audit_log SET action = 'tampered'"))


def test_scout_app_cannot_delete_audit_log() -> None:
    with db_base.service_session() as session:
        audit_service.append(session, actor_type="user", actor_id="u1", action="login")

    with pytest.raises(DBAPIError, match="permission denied"), db_base.service_session() as s:
        s.execute(text("DELETE FROM audit_log"))


def test_trigger_rejects_update_even_for_the_table_owner(superuser_session: Session) -> None:
    with db_base.service_session() as session:
        audit_service.append(session, actor_type="user", actor_id="u1", action="login")

    with pytest.raises(DBAPIError, match="append-only"):
        superuser_session.execute(text("UPDATE audit_log SET action = 'tampered'"))
        superuser_session.commit()
    superuser_session.rollback()


def test_trigger_rejects_delete_even_for_the_table_owner(superuser_session: Session) -> None:
    with db_base.service_session() as session:
        audit_service.append(session, actor_type="user", actor_id="u1", action="login")

    with pytest.raises(DBAPIError, match="append-only"):
        superuser_session.execute(text("DELETE FROM audit_log"))
        superuser_session.commit()
    superuser_session.rollback()


def test_adv15_tampered_row_is_detected_and_named(superuser_session: Session) -> None:
    """ADV-15 (spec §23.2): a tampered audit_log row must fail verify-ledger and name the row.

    The trigger makes tampering impossible through any privilege scout_app holds; this test
    simulates a row tampered by some channel outside that guarantee entirely (e.g. the trigger
    itself disabled by a compromised superuser session) and proves verify-ledger — the backstop
    — still catches it, rather than trusting the trigger as the only line of defence.
    """
    with db_base.service_session() as session:
        audit_service.append(session, actor_type="user", actor_id="u1", action="login")
        second = audit_service.append(
            session, actor_type="user", actor_id="u1", action="claim_written", data={"c": "C1"}
        )
        audit_service.append(session, actor_type="user", actor_id="u1", action="export")

    superuser_session.execute(text("ALTER TABLE audit_log DISABLE TRIGGER audit_log_no_update"))
    superuser_session.execute(
        text("UPDATE audit_log SET data = :data WHERE id = :id"),
        {"data": '{"c": "C999-TAMPERED"}', "id": second.id},
    )
    superuser_session.execute(text("ALTER TABLE audit_log ENABLE TRIGGER audit_log_no_update"))
    superuser_session.commit()

    with db_base.service_session() as session:
        chain = audit_service.fetch_chain(session)

    result = verify_chain(chain)
    assert not result.ok
    assert second.id in result.tampered_ids


def test_concurrent_appends_serialize_into_one_valid_chain() -> None:
    """The advisory lock in audit_service.append must serialize concurrent appends rather
    than letting two writers compute the same prev_hash.
    """
    import threading

    errors: list[Exception] = []

    def _append(n: int) -> None:
        try:
            with db_base.service_session() as session:
                audit_service.append(
                    session, actor_type="user", actor_id=f"u{n}", action=f"action-{n}"
                )
        except Exception as exc:  # pragma: no cover - failure path, asserted below
            errors.append(exc)

    threads = [threading.Thread(target=_append, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors

    with db_base.service_session() as session:
        chain = audit_service.fetch_chain(session)

    assert len(chain) == 8
    result = verify_chain(chain)
    assert result.ok
