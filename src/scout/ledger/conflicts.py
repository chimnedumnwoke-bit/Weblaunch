"""Conflict detection and supersession (spec §6.4, §10.6).

Scope for M1 (documented in docs/milestones/M1.md): conflict detection and supersession only.
"Corroboration across independent source clusters" (spec §6.4) is handled by the confidence
engine's own cluster-grouping (spec §11.1), not a separate function here. "Duplicate merging"
(same predicate/subject/object, overlapping validity, meant to become one claim with more
evidence) is deferred to the M3 extraction pipeline, which is expected to call
``ledger.service.add_evidence`` on an existing claim instead of creating a new one — the
conflict detector here only ever *links* existing claim rows via `conflicts`/`conflict_claims`,
it never merges, deletes or edits their content (I3).

I4 (spec §1.4: "Conflicts are never auto-resolved") holds throughout: nothing here sets a
status of VERIFIED, or otherwise picks a winner, as a side effect of detecting a conflict.
"""

from __future__ import annotations

import datetime
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from scout.db import audit_service
from scout.db.ledger_models import Claim, ClaimEvidence, Conflict, ConflictClaim, Predicate
from scout.ledger.service import recompute_claim

# Spec §8.2: predicates without an explicit `tol` default to exact-match (0.0) — no numeric
# slack is invented for a predicate that never declared one.
_DEFAULT_NUMERIC_TOLERANCE = 0.0

# Every status except the two "dead" ones is eligible for conflict/supersession consideration
# — even an INSUFFICIENT_EVIDENCE claim still asserts a specific value, and two differing
# asserted values are worth flagging regardless of how well-evidenced either one currently is.
_OPEN_CLAIM_STATUSES = frozenset(
    {"VERIFIED", "UNVERIFIED", "CONFLICTED", "NEEDS_HUMAN_CONFIRMATION", "INSUFFICIENT_EVIDENCE"}
)


def _validity_overlaps(
    a_from: datetime.date | None,
    a_to: datetime.date | None,
    b_from: datetime.date | None,
    b_to: datetime.date | None,
) -> bool:
    """NULL is open-ended on both sides (spec §19: `valid_from`/`valid_to` are nullable)."""
    if a_to is not None and b_from is not None and a_to < b_from:
        return False
    return not (b_to is not None and a_from is not None and b_to < a_from)


def _has_supporting_evidence(session: Session, claim_id: uuid.UUID) -> bool:
    return (
        session.execute(
            select(ClaimEvidence.id).where(
                ClaimEvidence.claim_id == claim_id, ClaimEvidence.stance == "SUPPORTS"
            )
        ).first()
        is not None
    )


def _values_conflict(a: dict[str, object] | None, b: dict[str, object] | None, tol: float) -> bool:
    if a is None or b is None:
        return a != b
    if set(a) != set(b):
        return True
    for key, a_val in a.items():
        b_val = b[key]
        if isinstance(a_val, int | float) and isinstance(b_val, int | float):
            if abs(float(a_val) - float(b_val)) > tol:
                return True
        elif a_val != b_val:
            return True
    return False


def detect_and_record_conflict(session: Session, claim_id: uuid.UUID) -> Conflict | None:
    """Look for another live claim with the same subject+predicate, an incompatible object,
    and overlapping validity. If found and not already linked to an open conflict together,
    open one (spec §10.6: `VALUE_MISMATCH` or `ENTITY_MISMATCH`), link both claims, and
    recompute both claims' confidence — which is what actually moves them to `CONFLICTED`
    (spec §11.2 rule 2), not this function directly setting a status.
    """
    claim = session.execute(select(Claim).where(Claim.id == claim_id)).scalar_one()
    if claim.status not in _OPEN_CLAIM_STATUSES:
        return None
    # I1: a PUBLIC_FACT claim with no supporting evidence MUST stay INSUFFICIENT_EVIDENCE.
    # Linking it into a conflict would push a recompute to CONFLICTED (confidence.py rule 2
    # is checked before rule 8) and violate that invariant, so such a claim is never a
    # conflict participant, on either side, until it has at least one SUPPORTS evidence row.
    if claim.epistemic_class == "PUBLIC_FACT" and not _has_supporting_evidence(session, claim.id):
        return None

    predicate = session.execute(
        select(Predicate).where(Predicate.name == claim.predicate)
    ).scalar_one()
    tol = float(predicate.spec.get("tol", _DEFAULT_NUMERIC_TOLERANCE))

    others = (
        session.execute(
            select(Claim).where(
                Claim.subject_entity_id == claim.subject_entity_id,
                Claim.predicate == claim.predicate,
                Claim.id != claim.id,
            )
        )
        .scalars()
        .all()
    )

    for other in others:
        if other.status not in _OPEN_CLAIM_STATUSES:
            continue
        no_evidence = other.epistemic_class == "PUBLIC_FACT" and not _has_supporting_evidence(
            session, other.id
        )
        if no_evidence:
            continue
        overlaps = _validity_overlaps(
            claim.valid_from, claim.valid_to, other.valid_from, other.valid_to
        )
        if not overlaps:
            continue

        conflict_type: str | None = None
        if claim.object_entity_id is not None or other.object_entity_id is not None:
            if claim.object_entity_id != other.object_entity_id:
                conflict_type = "ENTITY_MISMATCH"
        elif _values_conflict(claim.object_value, other.object_value, tol):
            conflict_type = "VALUE_MISMATCH"

        if conflict_type is None:
            continue

        already_linked = session.execute(
            select(ConflictClaim.conflict_id)
            .join(Conflict, Conflict.id == ConflictClaim.conflict_id)
            .where(ConflictClaim.claim_id == claim.id, Conflict.status == "OPEN")
        ).first()
        if already_linked is not None:
            continue

        conflict = Conflict(type=conflict_type, status="OPEN")
        session.add(conflict)
        session.flush()
        session.add(ConflictClaim(conflict_id=conflict.id, claim_id=claim.id))
        session.add(ConflictClaim(conflict_id=conflict.id, claim_id=other.id))
        session.flush()

        audit_service.append(
            session,
            actor_type="run",
            actor_id=None,
            action="conflict_detected",
            object_type="conflict",
            object_id=str(conflict.id),
            data={"type": conflict_type, "claim_ids": [str(claim.id), str(other.id)]},
        )

        # Recompute both sides: this is what actually applies CONFLICTED (spec §11.2 rule 2)
        # — detection and status change are separate, auditable steps, never implicit.
        recompute_claim(session, claim.id)
        recompute_claim(session, other.id)
        return conflict

    return None


def find_supersession_candidate(
    session: Session,
    *,
    subject_entity_id: uuid.UUID,
    predicate: str,
    object_entity_id: uuid.UUID | None,
    as_of: datetime.date,
) -> uuid.UUID | None:
    """The most recent live claim for the same subject+predicate+object with an older
    `as_of`, for a time-varying predicate (spec §6.4: "a newer as-of value for a time-varying
    predicate ... The older claim is kept, marked SUPERSEDED, and linked"). Returns `None` for
    non-time-varying predicates — nothing supersedes a fact that doesn't vary over time.
    """
    pred_row = session.execute(select(Predicate).where(Predicate.name == predicate)).scalar_one()
    if not pred_row.spec.get("tv", False):
        return None

    candidates = (
        session.execute(
            select(Claim)
            .where(
                Claim.subject_entity_id == subject_entity_id,
                Claim.predicate == predicate,
                Claim.object_entity_id == object_entity_id,
                Claim.status.in_(_OPEN_CLAIM_STATUSES),
                Claim.as_of.is_not(None),
                Claim.as_of < as_of,
            )
            .order_by(Claim.as_of.desc())
            .limit(1)
        )
        .scalars()
        .all()
    )
    return candidates[0].id if candidates else None


def apply_supersession(session: Session, superseded_claim_id: uuid.UUID) -> None:
    """Mark a claim SUPERSEDED — an allowed status-only change (spec §19.1 rule 1); the
    claim's content is never edited or deleted (I3).
    """
    claim = session.execute(select(Claim).where(Claim.id == superseded_claim_id)).scalar_one()
    claim.status = "SUPERSEDED"
    audit_service.append(
        session,
        actor_type="run",
        actor_id=None,
        action="claim_superseded",
        object_type="claim",
        object_id=str(claim.id),
        data={},
    )
