"""The ledger service: the only writer to claims and evidence (spec §3, CLAUDE.md hard rule:
"Models never write to the database directly. They act only through the tool registry; claims
are written only by the ledger service.").

Two entry points, matching spec §10.3 step 8's `ledger.add_evidence`:

* :func:`create_claim` — inserts a new claim, together with any evidence it starts with.
* :func:`add_evidence` — attaches more evidence to an existing claim.

Both funnel through :func:`_compute_for_claim`, which is the only place that calls
:func:`scout.ledger.confidence.compute` — so a claim's stored
confidence/status always matches what the pure function would compute from its current
evidence (this is exactly what `scout verify-ledger` re-checks).

Quote verification (I2) happens before any row is written: a fabricated quote raises
:class:`QuoteVerificationError` and nothing is inserted.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from scout.config import ConfidenceConfig, TiersConfig, load_config
from scout.db import audit_service
from scout.db.ledger_models import (
    Claim,
    ClaimConfidenceLog,
    ClaimDependency,
    ClaimEvidence,
    Conflict,
    ConflictClaim,
    Predicate,
    Source,
    SourceChunk,
    SourceSnapshot,
)
from scout.ledger.audit import canonical_json
from scout.ledger.confidence import (
    ClaimStatus,
    ConfidenceInput,
    ConfidenceResult,
    Entailment,
    EpistemicClass,
    EvidenceInput,
    RelationshipToSubject,
    Stance,
    compute,
)
from scout.ledger.quote_check import verify_quote


class QuoteVerificationError(Exception):
    """I2: an evidence quote does not appear verbatim, at the recorded offsets, in its chunk."""


class EvidenceRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    snapshot_id: uuid.UUID
    chunk_id: uuid.UUID
    quote: str
    quote_start: int
    quote_end: int
    stance: Stance
    entailment: Entailment
    hedged: bool = False
    hedge_text: str | None = None
    extractor_model: str | None = None
    verifier_model: str | None = None
    agreement: bool = True
    created_by_run: uuid.UUID | None = None


class ClaimInput(BaseModel):
    model_config = ConfigDict(frozen=True)

    subject_entity_id: uuid.UUID
    predicate: str
    object_entity_id: uuid.UUID | None = None
    object_value: dict[str, Any] | None = None
    statement: str
    epistemic_class: EpistemicClass
    originator: str
    basis: str | None = None
    as_of: date | None = None
    valid_from: date | None = None
    valid_to: date | None = None
    personal_data: bool = False
    lawful_basis: str | None = None
    data_class: str = "INTERNAL"
    created_by_run: uuid.UUID | None = None
    created_by_user: uuid.UUID | None = None
    # ANALYSIS only (spec §11.5): the claims this one depends on.
    dependency_claim_ids: tuple[uuid.UUID, ...] = ()
    # Supersession (spec §10.6, §6.4): set when the caller already knows this claim
    # supersedes an older one (e.g. via ledger.conflicts.find_supersession_candidate).
    # `supersedes_id` is not one of the columns claims_guard_update permits changing after
    # insert, so it can only ever be set here, at creation — never retrofitted onto an
    # existing row.
    supersedes_id: uuid.UUID | None = None


def _verify_evidence_quotes(session: Session, evidence: tuple[EvidenceRecord, ...]) -> None:
    for e in evidence:
        chunk = session.execute(
            select(SourceChunk).where(SourceChunk.id == e.chunk_id)
        ).scalar_one_or_none()
        if chunk is None:
            raise QuoteVerificationError(f"chunk {e.chunk_id} does not exist")
        if not verify_quote(chunk.text, e.quote, e.quote_start, e.quote_end):
            raise QuoteVerificationError(
                f"quote does not appear verbatim at the recorded offsets in chunk {e.chunk_id}"
            )


def _resolve_source_for_snapshot(session: Session, snapshot_id: uuid.UUID) -> Source:
    snapshot = session.execute(
        select(SourceSnapshot).where(SourceSnapshot.id == snapshot_id)
    ).scalar_one()
    return session.execute(select(Source).where(Source.id == snapshot.source_id)).scalar_one()


def _evidence_inputs_from_records(
    session: Session, records: Sequence[EvidenceRecord]
) -> tuple[EvidenceInput, ...]:
    return _evidence_inputs(
        session, [(r.snapshot_id, r.entailment, r.stance) for r in records]
    )


def _evidence_inputs_from_rows(
    session: Session, rows: Sequence[ClaimEvidence]
) -> tuple[EvidenceInput, ...]:
    return _evidence_inputs(
        session,
        [(r.snapshot_id, Entailment(r.entailment), Stance(r.stance)) for r in rows],
    )


def _evidence_inputs(
    session: Session, records: Sequence[tuple[uuid.UUID, Entailment, Stance]]
) -> tuple[EvidenceInput, ...]:
    inputs = []
    for snapshot_id, entailment, stance in records:
        source = _resolve_source_for_snapshot(session, snapshot_id)
        cluster_id = str(source.cluster_id) if source.cluster_id else str(source.id)
        inputs.append(
            EvidenceInput(
                cluster_id=cluster_id,
                tier=source.tier,
                entailment=entailment,
                stance=stance,
                relationship_to_subject=RelationshipToSubject(source.relationship_to_subject),
            )
        )
    return tuple(inputs)


def _predicate_requires_independent_corroboration(session: Session, predicate: str) -> bool:
    row = session.execute(select(Predicate).where(Predicate.name == predicate)).scalar_one()
    return bool(row.spec.get("indep", False))


def _open_conflict_info(
    session: Session, claim_id: uuid.UUID
) -> tuple[bool, tuple[float, ...]]:
    """Whether `claim_id` is linked to an OPEN conflict, and the other linked claims' current
    confidence values (spec §11.3 case 4: a conflicting claim's own support becomes this
    claim's contra — using the opposing claim's stored *confidence* as an approximation of its
    *support*, since M1 does not persist support separately; refined once the conflict
    detector (task 22 / M1) and later milestones give a decomposed value. Documented in
    docs/milestones/M1.md.).
    """
    conflict_ids = (
        session.execute(
            select(ConflictClaim.conflict_id)
            .join(Conflict, Conflict.id == ConflictClaim.conflict_id)
            .where(ConflictClaim.claim_id == claim_id, Conflict.status == "OPEN")
        )
        .scalars()
        .all()
    )
    if not conflict_ids:
        return False, ()

    other_confidences: list[float] = []
    for conflict_id in conflict_ids:
        other_claim_ids = (
            session.execute(
                select(ConflictClaim.claim_id).where(
                    ConflictClaim.conflict_id == conflict_id, ConflictClaim.claim_id != claim_id
                )
            )
            .scalars()
            .all()
        )
        for other_id in other_claim_ids:
            other = session.execute(select(Claim).where(Claim.id == other_id)).scalar_one()
            if other.confidence is not None:
                other_confidences.append(float(other.confidence))
    return True, tuple(other_confidences)


def _dependency_info(
    session: Session, dependency_claim_ids: tuple[uuid.UUID, ...]
) -> tuple[tuple[ClaimStatus, ...], tuple[float | None, ...], tuple[EpistemicClass, ...]]:
    statuses: list[ClaimStatus] = []
    confidences: list[float | None] = []
    classes: list[EpistemicClass] = []
    for dep_id in dependency_claim_ids:
        dep = session.execute(select(Claim).where(Claim.id == dep_id)).scalar_one()
        statuses.append(ClaimStatus(dep.status))
        confidences.append(float(dep.confidence) if dep.confidence is not None else None)
        classes.append(EpistemicClass(dep.epistemic_class))
    return tuple(statuses), tuple(confidences), tuple(classes)


def _config_hash(tiers: TiersConfig, confidence_cfg: ConfidenceConfig) -> str:
    payload = {
        "tiers": tiers.model_dump(mode="json"),
        "confidence": confidence_cfg.model_dump(mode="json"),
    }
    import hashlib

    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def _make_evidence_row(claim_id: uuid.UUID, e: EvidenceRecord) -> ClaimEvidence:
    return ClaimEvidence(
        claim_id=claim_id,
        snapshot_id=e.snapshot_id,
        chunk_id=e.chunk_id,
        quote=e.quote,
        quote_start=e.quote_start,
        quote_end=e.quote_end,
        stance=e.stance.value,
        entailment=e.entailment.value,
        hedged=e.hedged,
        hedge_text=e.hedge_text,
        extractor_model=e.extractor_model,
        verifier_model=e.verifier_model,
        agreement=e.agreement,
        created_by_run=e.created_by_run,
    )


def create_claim(
    session: Session,
    claim_input: ClaimInput,
    *,
    initial_evidence: tuple[EvidenceRecord, ...] = (),
) -> Claim:
    """Create a new claim, together with any evidence it starts with, and compute its
    confidence/status *before* the first INSERT — a brand-new claim can never have an open
    conflict (nothing else could reference an id that doesn't exist yet), so there is no need
    for a placeholder status followed by an UPDATE. Raises :class:`QuoteVerificationError`
    (I2) before writing anything if any evidence quote does not verify. The I1 invariant
    (evidence/dependency presence) is a deferred DB constraint and is checked at COMMIT, not
    here.
    """
    _verify_evidence_quotes(session, initial_evidence)

    cfg = load_config()
    evidence_inputs = _evidence_inputs_from_records(session, initial_evidence)
    result = _compute_for_claim(
        session,
        claim_id=None,
        predicate=claim_input.predicate,
        epistemic_class=claim_input.epistemic_class,
        evidence_inputs=evidence_inputs,
        dependency_claim_ids=claim_input.dependency_claim_ids,
        tiers=cfg.tiers,
        confidence_cfg=cfg.confidence,
    )

    claim = Claim(
        subject_entity_id=claim_input.subject_entity_id,
        predicate=claim_input.predicate,
        object_entity_id=claim_input.object_entity_id,
        object_value=claim_input.object_value,
        statement=claim_input.statement,
        epistemic_class=claim_input.epistemic_class.value,
        originator=claim_input.originator,
        basis=claim_input.basis,
        status=result.status.value,
        confidence=result.confidence,
        input_status=result.input_status,
        as_of=claim_input.as_of,
        valid_from=claim_input.valid_from,
        valid_to=claim_input.valid_to,
        personal_data=claim_input.personal_data,
        lawful_basis=claim_input.lawful_basis,
        data_class=claim_input.data_class,
        created_by_run=claim_input.created_by_run,
        created_by_user=claim_input.created_by_user,
        supersedes_id=claim_input.supersedes_id,
    )
    session.add(claim)
    session.flush()  # assigns claim.id

    for e in initial_evidence:
        session.add(_make_evidence_row(claim.id, e))
    for dep_id in claim_input.dependency_claim_ids:
        session.add(ClaimDependency(claim_id=claim.id, depends_on=dep_id))
    session.add(
        ClaimConfidenceLog(
            claim_id=claim.id,
            confidence=result.confidence,
            status=result.status.value,
            freshness=None,
            reasons=list(result.reasons),
            config_hash=_config_hash(cfg.tiers, cfg.confidence),
        )
    )
    session.flush()

    audit_service.append(
        session,
        actor_type="run" if claim_input.created_by_run else "user",
        actor_id=str(claim_input.created_by_run or claim_input.created_by_user),
        action="claim_created",
        object_type="claim",
        object_id=str(claim.id),
        data={
            "predicate": claim_input.predicate,
            "epistemic_class": claim_input.epistemic_class.value,
            "status": result.status.value,
        },
    )
    return claim


def add_evidence(
    session: Session, claim_id: uuid.UUID, evidence: tuple[EvidenceRecord, ...]
) -> Claim:
    """Attach more evidence to an existing claim and recompute its confidence/status from the
    claim's *full* evidence set (existing plus new), never just the delta.
    """
    _verify_evidence_quotes(session, evidence)

    claim = session.execute(select(Claim).where(Claim.id == claim_id)).scalar_one()
    for e in evidence:
        session.add(_make_evidence_row(claim.id, e))
    session.flush()

    result = recompute_claim(session, claim_id)

    audit_service.append(
        session,
        actor_type="run",
        actor_id=None,
        action="evidence_added",
        object_type="claim",
        object_id=str(claim.id),
        data={"new_evidence_count": len(evidence), "status": result.status.value},
    )
    return claim


def compute_claim_confidence(session: Session, claim_id: uuid.UUID) -> ConfidenceResult:
    """Pure(-ish) recompute: read a claim's *current* stored evidence, dependencies and
    conflict state and return what its confidence/status/input_status *should* be — without
    writing anything.

    No I/O side effects (no row updates, no audit log, no ``claim_confidence_log`` entry):
    this is what lets ``scout verify-ledger`` (spec §11.6: "recomputes all claims and fails if
    any stored value differs from the recomputed value") compare stored-vs-recomputed for
    every claim without mutating the ledger during what must be a read-only check.
    :func:`recompute_claim` is the persisting wrapper both :func:`add_evidence` and the
    conflict detector (``ledger/conflicts.py``) use, so the two never drift.
    """
    cfg = load_config()
    claim = session.execute(select(Claim).where(Claim.id == claim_id)).scalar_one()

    all_evidence_rows = (
        session.execute(select(ClaimEvidence).where(ClaimEvidence.claim_id == claim.id))
        .scalars()
        .all()
    )
    dependency_ids = tuple(
        session.execute(
            select(ClaimDependency.depends_on).where(ClaimDependency.claim_id == claim.id)
        )
        .scalars()
        .all()
    )
    evidence_inputs = _evidence_inputs_from_rows(session, all_evidence_rows)

    return _compute_for_claim(
        session,
        claim_id=claim.id,
        predicate=claim.predicate,
        epistemic_class=EpistemicClass(claim.epistemic_class),
        evidence_inputs=evidence_inputs,
        dependency_claim_ids=dependency_ids,
        tiers=cfg.tiers,
        confidence_cfg=cfg.confidence,
    )


def recompute_claim(session: Session, claim_id: uuid.UUID) -> ConfidenceResult:
    """Recompute and persist a claim's confidence/status from its *current* stored evidence,
    dependencies and conflict state — the single place both :func:`add_evidence` and the
    conflict detector (``ledger/conflicts.py``) apply a recompute, so the two never drift.
    """
    cfg = load_config()
    result = compute_claim_confidence(session, claim_id)
    claim = session.execute(select(Claim).where(Claim.id == claim_id)).scalar_one()

    claim.status = result.status.value
    claim.confidence = result.confidence
    claim.input_status = result.input_status
    session.add(
        ClaimConfidenceLog(
            claim_id=claim.id,
            confidence=result.confidence,
            status=result.status.value,
            freshness=None,
            reasons=list(result.reasons),
            config_hash=_config_hash(cfg.tiers, cfg.confidence),
        )
    )
    return result


def _compute_for_claim(
    session: Session,
    *,
    claim_id: uuid.UUID | None,
    predicate: str,
    epistemic_class: EpistemicClass,
    evidence_inputs: tuple[EvidenceInput, ...],
    dependency_claim_ids: tuple[uuid.UUID, ...],
    tiers: TiersConfig,
    confidence_cfg: ConfidenceConfig,
) -> ConfidenceResult:
    if epistemic_class is EpistemicClass.ANALYSIS:
        statuses, confidences, classes = _dependency_info(session, dependency_claim_ids)
        assumption_count = sum(1 for c in classes if c is EpistemicClass.ASSUMPTION)
        has_open_conflict, _ = (
            _open_conflict_info(session, claim_id) if claim_id is not None else (False, ())
        )
        confidence_input = ConfidenceInput(
            epistemic_class=epistemic_class,
            has_open_conflict=has_open_conflict,
            dependency_statuses=statuses,
            dependency_confidences=confidences,
            dependency_epistemic_classes=classes,
            assumption_dependency_count=assumption_count,
        )
        return compute(confidence_input, tiers, confidence_cfg)

    if epistemic_class in (EpistemicClass.ASSUMPTION, EpistemicClass.HYPOTHESIS):
        return compute(ConfidenceInput(epistemic_class=epistemic_class), tiers, confidence_cfg)

    has_open_conflict, conflicting_supports = (
        _open_conflict_info(session, claim_id) if claim_id is not None else (False, ())
    )
    requires_indep = _predicate_requires_independent_corroboration(session, predicate)
    principal_report_corroborated = any(
        e.stance is Stance.SUPPORTS
        and e.relationship_to_subject is not RelationshipToSubject.SUBJECT_OWN
        for e in evidence_inputs
    )
    confidence_input = ConfidenceInput(
        epistemic_class=epistemic_class,
        has_open_conflict=has_open_conflict,
        conflicting_claim_supports=conflicting_supports,
        principal_report_corroborated=principal_report_corroborated,
        requires_independent_corroboration=requires_indep,
        evidence=evidence_inputs,
    )
    return compute(confidence_input, tiers, confidence_cfg)
