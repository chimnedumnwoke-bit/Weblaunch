"""DB-backed append/fetch for the hash-chained audit log, built on the pure core in
``scout.ledger.audit``. This is the only code path allowed to write ``audit_log`` rows
(spec §18.7); everything else reads through :func:`fetch_chain`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from scout.db.models import AuditLog
from scout.ledger.audit import GENESIS_HASH, AuditEntry, AuditLogRow, hash_entry

# Arbitrary constant lock key, scoped to appends only — see the docstring below.
_APPEND_LOCK_KEY = "scout_audit_log_append"


def append(
    session: Session,
    *,
    actor_type: str,
    actor_id: str | None,
    action: str,
    object_type: str | None = None,
    object_id: str | None = None,
    data: dict[str, Any] | None = None,
) -> AuditLogRow:
    """Append one entry, atomically within ``session``'s current transaction.

    Concurrent appends are serialized with a transaction-scoped advisory lock, not
    ``SELECT ... FOR UPDATE`` on the tail row — a row lock would require the ``UPDATE``
    privilege on ``audit_log``, which ``scout_app`` deliberately never holds (append-only is
    enforced at the privilege layer, not just by the trigger; see the M0 baseline migration).
    The lock is released automatically at transaction end.
    """
    session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": _APPEND_LOCK_KEY})
    last = session.execute(
        select(AuditLog).order_by(AuditLog.id.desc()).limit(1)
    ).scalar_one_or_none()
    prev_hash = last.hash if last is not None else GENESIS_HASH

    entry = AuditEntry(
        ts=datetime.now(UTC),
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        object_type=object_type,
        object_id=object_id,
        data=data or {},
    )

    # The hash is computed from entry content only (never `id` — see AuditLogRow.to_hashed_row),
    # so it can be known before insert: one INSERT, never an UPDATE, on an append-only table
    # scout_app holds no UPDATE privilege on.
    computed_hash = hash_entry(prev_hash, entry)
    row = AuditLog(
        ts=entry.ts,
        actor_type=entry.actor_type,
        actor_id=entry.actor_id,
        action=entry.action,
        object_type=entry.object_type,
        object_id=entry.object_id,
        data=entry.data,
        prev_hash=prev_hash,
        hash=computed_hash,
    )
    session.add(row)
    session.flush()  # assigns row.id from the sequence

    return AuditLogRow(
        id=row.id,
        ts=entry.ts,
        actor_type=entry.actor_type,
        actor_id=entry.actor_id,
        action=entry.action,
        object_type=entry.object_type,
        object_id=entry.object_id,
        data=entry.data,
        prev_hash=prev_hash,
        hash=computed_hash,
    )


def fetch_chain(session: Session) -> list[AuditLogRow]:
    """The full chain, oldest first. Used by ``scout verify-ledger`` (spec §18.7)."""
    rows = session.execute(select(AuditLog).order_by(AuditLog.id.asc())).scalars().all()
    return [
        AuditLogRow(
            id=r.id,
            ts=r.ts,
            actor_type=r.actor_type,
            actor_id=r.actor_id,
            action=r.action,
            object_type=r.object_type,
            object_id=r.object_id,
            data=r.data or {},
            prev_hash=r.prev_hash,
            hash=r.hash,
        )
        for r in rows
    ]
