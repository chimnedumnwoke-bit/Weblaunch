"""Conflict detector tests (spec §6.4, §10.6), against a real Postgres instance.

Scope for M1 (documented in docs/milestones/M1.md): conflict detection (same subject+predicate,
incompatible value, overlapping validity) and supersession (a newer as-of value for a
time-varying predicate). "Corroboration across independent source clusters" is handled by the
confidence engine's own cluster-grouping (already covered by tests/unit/test_confidence.py) and
is not a separate function here. "Duplicate merging" is deferred to the M3 extraction pipeline,
which is expected to call add_evidence on an existing claim instead of creating a new one.

I4 (spec §1.4: "Conflicts are never auto-resolved") is the headline invariant: nothing in this
module ever sets a status of VERIFIED, or otherwise picks a winner, as a side effect of
detecting a conflict — only a human resolves one (not built until the API/UI lands).
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import select

from scout.db import base as db_base
from scout.db.ledger_models import (
    Claim,
    Conflict,
    ConflictClaim,
    Source,
    SourceChunk,
    SourceSnapshot,
)
from scout.ledger.confidence import Entailment, Stance
from scout.ledger.conflicts import (
    apply_supersession,
    detect_and_record_conflict,
    find_supersession_candidate,
)
from scout.ledger.entities import EntityType, create_entity
from scout.ledger.predicates import sync_predicates
from scout.ledger.service import ClaimInput, EvidenceRecord, create_claim

pytestmark = pytest.mark.integration


def _predicate(session, name: str, **spec: object) -> None:
    from scout.config import PredicatesConfig

    defaults: dict[str, object] = {"s": ["ORGANISATION"], "mat": 0.8}
    defaults.update(spec)
    cfg = PredicatesConfig.model_validate({"predicates": {name: defaults}})
    sync_predicates(session, cfg)


def _evidenced(session, text: str, tier: str = "T3") -> tuple[EvidenceRecord, ...]:
    source = Source(tier=tier, access_method="WEB")
    session.add(source)
    session.flush()
    snapshot = SourceSnapshot(
        source_id=source.id,
        content_hash=uuid.uuid4().hex,
        raw_path="r",
        text_path="t",
        text_hash=uuid.uuid4().hex,
    )
    session.add(snapshot)
    session.flush()
    chunk = SourceChunk(snapshot_id=snapshot.id, idx=0, char_start=0, char_end=len(text), text=text)
    session.add(chunk)
    session.flush()
    return (
        EvidenceRecord(
            snapshot_id=snapshot.id,
            chunk_id=chunk.id,
            quote=text,
            quote_start=0,
            quote_end=len(text),
            stance=Stance.SUPPORTS,
            entailment=Entailment.ENTAILED,
            agreement=True,
        ),
    )


def test_conflicting_values_open_a_conflict_and_never_pick_a_winner() -> None:
    with db_base.service_session() as session:
        _predicate(session, "reported_revenue", tol=0.0, tv=True)
        entity = create_entity(session, entity_type=EntityType.ORGANISATION, canonical_name="X")

        claim_a = create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="reported_revenue",
                object_value={"amount": 14_000_000_000},
                statement="Filing says NGN 14bn",
                epistemic_class="PUBLIC_FACT",
                originator="SYSTEM",
                created_by_run=uuid.uuid4(),
            ),
            initial_evidence=_evidenced(session, "Filing states revenue of NGN 14bn."),
        )
        claim_b = create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="reported_revenue",
                object_value={"amount": 9_000_000_000},
                statement="Press says NGN 9bn",
                epistemic_class="PUBLIC_FACT",
                originator="SYSTEM",
                created_by_run=uuid.uuid4(),
            ),
            initial_evidence=_evidenced(session, "Press reports revenue of NGN 9bn.", tier="T11"),
        )
        conflict = detect_and_record_conflict(session, claim_a.id)
        claim_a_id, claim_b_id = claim_a.id, claim_b.id
        conflict_id = conflict.id if conflict else None

    assert conflict_id is not None

    with db_base.service_session() as session:
        conflict_row = session.execute(
            select(Conflict).where(Conflict.id == conflict_id)
        ).scalar_one()
        linked = (
            session.execute(
                select(ConflictClaim.claim_id).where(ConflictClaim.conflict_id == conflict_id)
            )
            .scalars()
            .all()
        )
        claim_a_row = session.execute(select(Claim).where(Claim.id == claim_a_id)).scalar_one()
        claim_b_row = session.execute(select(Claim).where(Claim.id == claim_b_id)).scalar_one()

    assert conflict_row.status == "OPEN"
    assert conflict_row.resolution is None
    assert set(linked) == {claim_a_id, claim_b_id}
    # I4: neither claim is auto-verified or auto-retracted as a side effect of detection.
    assert claim_a_row.status == "CONFLICTED"
    assert claim_b_row.status == "CONFLICTED"


def test_claims_with_no_evidence_are_never_linked_into_a_conflict() -> None:
    # I1: a PUBLIC_FACT claim with no supporting evidence must stay INSUFFICIENT_EVIDENCE;
    # linking it into a conflict would force a recompute to CONFLICTED and violate that.
    with db_base.service_session() as session:
        _predicate(session, "reported_revenue", tol=0.0, tv=True)
        entity = create_entity(session, entity_type=EntityType.ORGANISATION, canonical_name="X")
        claim_a = create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="reported_revenue",
                object_value={"amount": 14_000_000_000},
                statement="a",
                epistemic_class="PUBLIC_FACT",
                originator="SYSTEM",
                created_by_run=uuid.uuid4(),
            ),
        )
        create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="reported_revenue",
                object_value={"amount": 9_000_000_000},
                statement="b, disagrees",
                epistemic_class="PUBLIC_FACT",
                originator="SYSTEM",
                created_by_run=uuid.uuid4(),
            ),
        )
        assert claim_a.status == "INSUFFICIENT_EVIDENCE"
        conflict = detect_and_record_conflict(session, claim_a.id)

    assert conflict is None


def test_no_conflict_when_values_agree_within_tolerance() -> None:
    with db_base.service_session() as session:
        _predicate(session, "reported_revenue", tol=0.0)
        entity = create_entity(session, entity_type=EntityType.ORGANISATION, canonical_name="X")
        claim_a = create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="reported_revenue",
                object_value={"amount": 14_000_000_000},
                statement="a",
                epistemic_class="PUBLIC_FACT",
                originator="SYSTEM",
                created_by_run=uuid.uuid4(),
            ),
            initial_evidence=_evidenced(session, "Filing A."),
        )
        create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="reported_revenue",
                object_value={"amount": 14_000_000_000},
                statement="b, agrees",
                epistemic_class="PUBLIC_FACT",
                originator="SYSTEM",
                created_by_run=uuid.uuid4(),
            ),
            initial_evidence=_evidenced(session, "Filing B."),
        )
        conflict = detect_and_record_conflict(session, claim_a.id)

    assert conflict is None


def test_non_overlapping_validity_never_conflicts() -> None:
    with db_base.service_session() as session:
        _predicate(session, "reported_revenue", tol=0.0, tv=True)
        entity = create_entity(session, entity_type=EntityType.ORGANISATION, canonical_name="X")
        claim_a = create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="reported_revenue",
                object_value={"amount": 14_000_000_000},
                statement="2023 figure",
                epistemic_class="PUBLIC_FACT",
                originator="SYSTEM",
                created_by_run=uuid.uuid4(),
                valid_from=datetime.date(2023, 1, 1),
                valid_to=datetime.date(2023, 12, 31),
            ),
            initial_evidence=_evidenced(session, "2023 filing."),
        )
        create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="reported_revenue",
                object_value={"amount": 20_000_000_000},
                statement="2024 figure",
                epistemic_class="PUBLIC_FACT",
                originator="SYSTEM",
                created_by_run=uuid.uuid4(),
                valid_from=datetime.date(2024, 1, 1),
                valid_to=datetime.date(2024, 12, 31),
            ),
            initial_evidence=_evidenced(session, "2024 filing."),
        )
        conflict = detect_and_record_conflict(session, claim_a.id)

    assert conflict is None


def test_supersession_marks_the_older_claim_superseded() -> None:
    with db_base.service_session() as session:
        _predicate(session, "reported_revenue", tol=0.0, tv=True)
        entity = create_entity(session, entity_type=EntityType.ORGANISATION, canonical_name="X")
        older = create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="reported_revenue",
                object_value={"amount": 14_000_000_000},
                statement="FY2023 revenue",
                epistemic_class="PUBLIC_FACT",
                originator="SYSTEM",
                created_by_run=uuid.uuid4(),
                as_of=datetime.date(2023, 12, 31),
            ),
            initial_evidence=_evidenced(session, "FY2023 filing revenue."),
        )
        older_id = older.id

        candidate = find_supersession_candidate(
            session,
            subject_entity_id=entity.id,
            predicate="reported_revenue",
            object_entity_id=None,
            as_of=datetime.date(2024, 12, 31),
        )
        assert candidate == older_id

        newer = create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="reported_revenue",
                object_value={"amount": 20_000_000_000},
                statement="FY2024 revenue",
                epistemic_class="PUBLIC_FACT",
                originator="SYSTEM",
                created_by_run=uuid.uuid4(),
                as_of=datetime.date(2024, 12, 31),
                supersedes_id=candidate,
            ),
            initial_evidence=_evidenced(session, "FY2024 filing revenue."),
        )
        newer_id = newer.id
        apply_supersession(session, older_id)

    with db_base.service_session() as session:
        older_row = session.execute(select(Claim).where(Claim.id == older_id)).scalar_one()
        newer_row = session.execute(select(Claim).where(Claim.id == newer_id)).scalar_one()

    assert older_row.status == "SUPERSEDED"
    assert newer_row.supersedes_id == older_id
    # I3: superseding never deletes or edits the older claim's content, only its status.
    assert older_row.statement == "FY2023 revenue"


def test_supersession_candidate_ignores_non_time_varying_predicates() -> None:
    with db_base.service_session() as session:
        _predicate(session, "has_ceo", tv=False)
        entity = create_entity(session, entity_type=EntityType.ORGANISATION, canonical_name="X")
        person = create_entity(session, entity_type=EntityType.PERSON, canonical_name="Jane Doe")
        create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="has_ceo",
                object_entity_id=person.id,
                statement="Jane Doe is CEO",
                epistemic_class="PUBLIC_FACT",
                originator="SYSTEM",
                created_by_run=uuid.uuid4(),
                as_of=datetime.date(2023, 1, 1),
            ),
            initial_evidence=_evidenced(session, "Board notice: Jane Doe is CEO."),
        )
        candidate = find_supersession_candidate(
            session,
            subject_entity_id=entity.id,
            predicate="has_ceo",
            object_entity_id=person.id,
            as_of=datetime.date(2024, 1, 1),
        )
    assert candidate is None
