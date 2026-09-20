"""Hash-chained audit log tests, written before the implementation (CLAUDE.md rule 3).

Pure-function core only — no database. DB-backed append-only enforcement and the RLS/trigger
layer are covered by tests/integration/test_audit_log_db.py once the migration exists.

Covers spec §18.7 (hash = SHA256(prev_hash || canonical_json(row))) and ADV-15 (spec §23.2:
"Tampered audit_log row -> verify-ledger fails and names the row").

In production, ``id`` is assigned by the database (``audit_log.id bigserial``) at insert time
via the ledger-service append; here it is supplied explicitly to build chains deterministically.
"""

from __future__ import annotations

from datetime import UTC, datetime

from scout.ledger.audit import (
    GENESIS_HASH,
    AuditEntry,
    append_entry,
    canonical_json,
    compute_hash,
    verify_chain,
)


def _entry(**overrides: object) -> AuditEntry:
    defaults: dict[str, object] = dict(
        ts=datetime(2026, 1, 1, tzinfo=UTC),
        actor_type="user",
        actor_id="u1",
        action="login",
        object_type=None,
        object_id=None,
        data={"ok": True},
    )
    defaults.update(overrides)
    return AuditEntry(**defaults)  # type: ignore[arg-type]


def test_canonical_json_is_deterministic_regardless_of_key_order() -> None:
    a = canonical_json({"b": 1, "a": 2})
    b = canonical_json({"a": 2, "b": 1})
    assert a == b


def test_canonical_json_distinguishes_different_content() -> None:
    assert canonical_json({"a": 1}) != canonical_json({"a": 2})


def test_compute_hash_is_deterministic() -> None:
    row = {"ts": "2026-01-01T00:00:00+00:00", "action": "login"}
    h1 = compute_hash(GENESIS_HASH, row)
    h2 = compute_hash(GENESIS_HASH, row)
    assert h1 == h2
    assert len(h1) == 64  # hex-encoded sha256


def test_compute_hash_changes_if_prev_hash_changes() -> None:
    row = {"ts": "2026-01-01T00:00:00+00:00", "action": "login"}
    h1 = compute_hash(GENESIS_HASH, row)
    h2 = compute_hash("f" * 64, row)
    assert h1 != h2


def test_append_entry_chains_from_genesis() -> None:
    first = append_entry(id=1, prev_hash=GENESIS_HASH, entry=_entry())
    assert first.prev_hash == GENESIS_HASH
    assert first.hash == compute_hash(GENESIS_HASH, first.to_hashed_row())


def test_append_entry_chains_sequentially() -> None:
    first = append_entry(id=1, prev_hash=GENESIS_HASH, entry=_entry(action="login"))
    second = append_entry(id=2, prev_hash=first.hash, entry=_entry(action="claim_written"))
    assert second.prev_hash == first.hash
    assert second.hash != first.hash


def test_verify_chain_accepts_a_valid_chain() -> None:
    first = append_entry(id=1, prev_hash=GENESIS_HASH, entry=_entry(action="login"))
    second = append_entry(id=2, prev_hash=first.hash, entry=_entry(action="logout"))
    third = append_entry(id=3, prev_hash=second.hash, entry=_entry(action="export"))

    result = verify_chain([first, second, third])
    assert result.ok
    assert result.tampered_ids == []


def test_verify_chain_rejects_a_chain_not_starting_at_genesis() -> None:
    first = append_entry(id=1, prev_hash="deadbeef" * 8, entry=_entry())
    result = verify_chain([first])
    assert not result.ok


def test_verify_chain_detects_a_tampered_row_hash_and_names_it() -> None:
    # ADV-15: a tampered audit_log row must fail verification and be named.
    first = append_entry(id=1, prev_hash=GENESIS_HASH, entry=_entry(action="login"))
    second = append_entry(
        id=2, prev_hash=first.hash, entry=_entry(action="claim_written", data={"claim_id": "C1"})
    )
    third = append_entry(id=3, prev_hash=second.hash, entry=_entry(action="export"))

    tampered_second = second.model_copy(update={"data": {"claim_id": "C999"}})

    result = verify_chain([first, tampered_second, third])
    assert not result.ok
    assert tampered_second.id in result.tampered_ids


def test_verify_chain_detects_a_broken_link_even_if_each_hash_is_self_consistent() -> None:
    first = append_entry(id=1, prev_hash=GENESIS_HASH, entry=_entry(action="a"))
    second = append_entry(id=2, prev_hash=first.hash, entry=_entry(action="b"))
    # A row whose own hash is internally correct but doesn't chain from `first.hash`.
    forged = append_entry(id=2, prev_hash=GENESIS_HASH, entry=_entry(action="b"))
    assert forged.hash != second.hash

    result = verify_chain([first, forged])
    assert not result.ok
    assert forged.id in result.tampered_ids


def test_verify_chain_empty_is_trivially_ok() -> None:
    result = verify_chain([])
    assert result.ok
    assert result.tampered_ids == []


def test_verify_chain_reports_every_tampered_row_not_just_the_first() -> None:
    first = append_entry(id=1, prev_hash=GENESIS_HASH, entry=_entry(action="a"))
    second = append_entry(id=2, prev_hash=first.hash, entry=_entry(action="b"))
    third = append_entry(id=3, prev_hash=second.hash, entry=_entry(action="c"))

    tampered_first = first.model_copy(update={"data": {"x": 1}})
    tampered_third = third.model_copy(update={"data": {"y": 1}})

    result = verify_chain([tampered_first, second, tampered_third])
    assert not result.ok
    assert set(result.tampered_ids) >= {tampered_first.id, tampered_third.id}
