"""Hash-chained, tamper-evident audit log (spec §18.7).

Every row's hash is ``SHA256(prev_hash || canonical_json(row))``. This module is the pure,
side-effect-free core: it has no database dependency, so it is exhaustively unit-testable and
is the single place both the write path (``db.audit_service.append``, added when the database
layer lands) and ``scout verify-ledger`` call to agree on what "valid" means.

Logged here (per spec §18.7): logins, permission changes, every ledger write, status
recomputation, approvals, exports, config loads, connector use, kill-switch events, redactions.
M0 wires up logins only; the rest are logged by their own write paths starting M1.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

# A chain's first row chains from this sentinel — 64 zero hex digits, never a real SHA-256
# output (which is drawn from a 2^256 space; the all-zero value is not a preimage of anything
# produced by compute_hash for a non-empty prev_hash).
GENESIS_HASH = "0" * 64


def _json_default(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"canonical_json: unsupported type {type(value)!r}")


def canonical_json(obj: dict[str, Any]) -> str:
    """Deterministic JSON: sorted keys, no incidental whitespace, so hashing is reproducible."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=_json_default)


def compute_hash(prev_hash: str, row: dict[str, Any]) -> str:
    payload = prev_hash + canonical_json(row)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class AuditEntry(BaseModel):
    """What a caller wants logged, before it is chained (no id, prev_hash or hash yet)."""

    model_config = ConfigDict(extra="forbid")

    ts: datetime
    actor_type: str
    actor_id: str | None
    action: str
    object_type: str | None = None
    object_id: str | None = None
    data: dict[str, Any] = {}


class AuditLogRow(BaseModel):
    """A chained, hashed audit_log row — what is actually persisted."""

    model_config = ConfigDict(extra="forbid")

    id: int
    ts: datetime
    actor_type: str
    actor_id: str | None
    action: str
    object_type: str | None = None
    object_id: str | None = None
    data: dict[str, Any] = {}
    prev_hash: str
    hash: str

    def to_hashed_row(self) -> dict[str, Any]:
        """The exact content ``hash`` was computed over (everything except prev_hash/hash).

        Deliberately excludes ``id``: it is a storage-layer artifact (a Postgres sequence
        value assigned at INSERT time), not part of what happened. Excluding it lets the hash
        be computed *before* the row is inserted — no INSERT-then-UPDATE-the-hash round trip,
        which would need UPDATE privilege on an otherwise strictly append-only table.
        """
        return {
            "ts": self.ts.isoformat(),
            "actor_type": self.actor_type,
            "actor_id": self.actor_id,
            "action": self.action,
            "object_type": self.object_type,
            "object_id": self.object_id,
            "data": self.data,
        }


def hash_entry(prev_hash: str, entry: AuditEntry) -> str:
    """Compute the hash for ``entry`` chained from ``prev_hash`` — usable before an id exists."""
    row = {
        "ts": entry.ts.isoformat(),
        "actor_type": entry.actor_type,
        "actor_id": entry.actor_id,
        "action": entry.action,
        "object_type": entry.object_type,
        "object_id": entry.object_id,
        "data": entry.data,
    }
    return compute_hash(prev_hash, row)


def append_entry(*, id: int, prev_hash: str, entry: AuditEntry) -> AuditLogRow:
    """Build the next chained row. Does not persist anything — see db.audit_service for that."""
    return AuditLogRow(
        id=id,
        ts=entry.ts,
        actor_type=entry.actor_type,
        actor_id=entry.actor_id,
        action=entry.action,
        object_type=entry.object_type,
        object_id=entry.object_id,
        data=entry.data,
        prev_hash=prev_hash,
        hash=hash_entry(prev_hash, entry),
    )


class VerifyResult(BaseModel):
    ok: bool
    tampered_ids: list[int] = []


def verify_chain(rows: list[AuditLogRow]) -> VerifyResult:
    """Recompute every row's hash and linkage; name every row that fails either check.

    Rows are verified in ``id`` order starting from :data:`GENESIS_HASH`. A row is "tampered"
    if either its own hash no longer matches its recomputed content, or its ``prev_hash``
    no longer matches the previous row's stored hash — either is evidence the row (or its
    neighbour) was altered outside the append path (spec §23.2 ADV-15).
    """
    tampered: list[int] = []
    prev_hash = GENESIS_HASH
    for row in sorted(rows, key=lambda r: r.id):
        expected_hash = compute_hash(row.prev_hash, row.to_hashed_row())
        linkage_ok = row.prev_hash == prev_hash
        hash_ok = row.hash == expected_hash
        if not (linkage_ok and hash_ok):
            tampered.append(row.id)
        prev_hash = row.hash
    return VerifyResult(ok=not tampered, tampered_ids=tampered)
