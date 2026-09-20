"""Ledger service tests (spec §3: "LEDGER SERVICE (only writer to claims/evidence)"),
against a real Postgres instance. Covers I1 (service level: the deferred DB constraint fires
when create_claim's own transaction commits), I2 (verbatim quote verification enforced at
insert), and the confidence-engine wiring (create_claim/add_evidence actually compute and
persist status/confidence via ledger/confidence.py, never a model's self-report).
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from scout.db import base as db_base
from scout.db.ledger_models import Claim, ClaimConfidenceLog, Source, SourceChunk, SourceSnapshot
from scout.ledger.confidence import ClaimStatus, Entailment, EpistemicClass, Stance
from scout.ledger.entities import EntityType, create_entity
from scout.ledger.predicates import sync_predicates
from scout.ledger.service import (
    ClaimInput,
    EvidenceRecord,
    QuoteVerificationError,
    add_evidence,
    create_claim,
)

pytestmark = pytest.mark.integration


def _predicate(session, name: str = "reported_revenue", **spec: object) -> None:
    from scout.config import PredicatesConfig

    defaults: dict[str, object] = {"s": ["ORGANISATION"], "mat": 0.8}
    defaults.update(spec)
    cfg = PredicatesConfig.model_validate({"predicates": {name: defaults}})
    sync_predicates(session, cfg)


def _source_chunk(
    session,
    *,
    tier: str = "T3",
    relationship: str = "INDEPENDENT",
    text: str = "Revenue was NGN 14bn in FY2025.",
):
    source = Source(tier=tier, access_method="WEB", relationship_to_subject=relationship)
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
    return source, snapshot, chunk


def test_create_claim_with_verified_evidence_computes_confidence() -> None:
    with db_base.service_session() as session:
        _predicate(session)
        entity = create_entity(
            session, entity_type=EntityType.ORGANISATION, canonical_name="Test Co"
        )
        _source, snapshot, chunk = _source_chunk(session, tier="T3")

        quote = "Revenue was NGN 14bn"
        claim = create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="reported_revenue",
                object_value={"amount": 14000000000, "currency": "NGN"},
                statement="Test Co reported revenue of NGN 14bn",
                epistemic_class=EpistemicClass.PUBLIC_FACT,
                originator="SYSTEM",
                created_by_run=uuid.uuid4(),
            ),
            initial_evidence=(
                EvidenceRecord(
                    snapshot_id=snapshot.id,
                    chunk_id=chunk.id,
                    quote=quote,
                    quote_start=0,
                    quote_end=len(quote),
                    stance=Stance.SUPPORTS,
                    entailment=Entailment.ENTAILED,
                    agreement=True,
                ),
            ),
        )
        claim_id = claim.id

    with db_base.service_session() as session:
        row = session.execute(select(Claim).where(Claim.id == claim_id)).scalar_one()
    assert row.status == ClaimStatus.VERIFIED.value
    assert row.confidence is not None
    assert float(row.confidence) == pytest.approx(0.90, abs=1e-3)


def test_create_claim_logs_confidence_computation() -> None:
    with db_base.service_session() as session:
        _predicate(session)
        entity = create_entity(
            session, entity_type=EntityType.ORGANISATION, canonical_name="Test Co"
        )
        _source, snapshot, chunk = _source_chunk(session)
        quote = "Revenue was NGN 14bn"
        claim = create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="reported_revenue",
                object_value={"amount": 1},
                statement="x",
                epistemic_class=EpistemicClass.PUBLIC_FACT,
                originator="SYSTEM",
                created_by_run=uuid.uuid4(),
            ),
            initial_evidence=(
                EvidenceRecord(
                    snapshot_id=snapshot.id,
                    chunk_id=chunk.id,
                    quote=quote,
                    quote_start=0,
                    quote_end=len(quote),
                    stance=Stance.SUPPORTS,
                    entailment=Entailment.ENTAILED,
                    agreement=True,
                ),
            ),
        )
        claim_id = claim.id

    with db_base.service_session() as session:
        logs = session.execute(
            select(ClaimConfidenceLog).where(ClaimConfidenceLog.claim_id == claim_id)
        ).scalars().all()
    assert len(logs) == 1
    assert logs[0].status == ClaimStatus.VERIFIED.value


def test_quote_verification_rejects_a_fabricated_quote() -> None:
    with db_base.service_session() as session:
        _predicate(session)
        entity = create_entity(
            session, entity_type=EntityType.ORGANISATION, canonical_name="Test Co"
        )
        _source, snapshot, chunk = _source_chunk(session, text="Revenue was NGN 14bn in FY2025.")

        with pytest.raises(QuoteVerificationError):
            create_claim(
                session,
                ClaimInput(
                    subject_entity_id=entity.id,
                    predicate="reported_revenue",
                    object_value={"amount": 1},
                    statement="x",
                    epistemic_class=EpistemicClass.PUBLIC_FACT,
                    originator="SYSTEM",
                    created_by_run=uuid.uuid4(),
                ),
                initial_evidence=(
                    EvidenceRecord(
                        snapshot_id=snapshot.id,
                        chunk_id=chunk.id,
                        quote="Revenue was NGN 900bn",  # not in the chunk text
                        quote_start=0,
                        quote_end=22,
                        stance=Stance.SUPPORTS,
                        entailment=Entailment.ENTAILED,
                        agreement=True,
                    ),
                ),
            )


def test_public_fact_with_no_evidence_is_insufficient_evidence() -> None:
    with db_base.service_session() as session:
        _predicate(session)
        entity = create_entity(
            session, entity_type=EntityType.ORGANISATION, canonical_name="Test Co"
        )
        claim = create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="reported_revenue",
                object_value={"amount": 1},
                statement="x",
                epistemic_class=EpistemicClass.PUBLIC_FACT,
                originator="SYSTEM",
                created_by_run=uuid.uuid4(),
            ),
            initial_evidence=(),
        )
        claim_id = claim.id

    with db_base.service_session() as session:
        row = session.execute(select(Claim).where(Claim.id == claim_id)).scalar_one()
    assert row.status == ClaimStatus.INSUFFICIENT_EVIDENCE.value
    assert row.confidence is None


def test_principal_report_with_no_document_is_capped_unverified() -> None:
    with db_base.service_session() as session:
        _predicate(session)
        entity = create_entity(session, entity_type=EntityType.ORGANISATION, canonical_name="HSG")
        claim = create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="reported_revenue",
                object_value={"amount": 14_000_000_000, "currency": "NGN"},
                statement="Principal states revenue is NGN 14bn",
                epistemic_class=EpistemicClass.PRINCIPAL_REPORT,
                originator="PRINCIPAL",
                basis="Stated by principal; source document not attached",
                created_by_user=uuid.uuid4(),
            ),
            initial_evidence=(),
        )
        claim_id = claim.id

    with db_base.service_session() as session:
        row = session.execute(select(Claim).where(Claim.id == claim_id)).scalar_one()
    assert row.status == ClaimStatus.UNVERIFIED.value
    assert row.confidence is not None
    assert float(row.confidence) <= 0.50


def test_analysis_claim_requires_at_least_one_dependency() -> None:
    # I1 is a DEFERRED constraint trigger (spec §19.1 rule 2): it fires at COMMIT, not at
    # the INSERT itself, so the whole transaction — not just the create_claim() call — must
    # be inside pytest.raises.
    with pytest.raises(Exception, match="I1"), db_base.service_session() as session:
        entity = create_entity(session, entity_type=EntityType.ORGANISATION, canonical_name="X")
        _predicate(session, name="risk_flag", s=["ANY"])
        create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="risk_flag",
                object_value={"category": "concentration", "severity": "high"},
                statement="Risk noted",
                epistemic_class=EpistemicClass.ANALYSIS,
                originator="SYSTEM",
                created_by_run=uuid.uuid4(),
            ),
            initial_evidence=(),
        )


def test_analysis_claim_with_dependency_inherits_min_confidence() -> None:
    with db_base.service_session() as session:
        _predicate(session)
        _predicate(session, name="risk_flag", s=["ANY"])
        entity = create_entity(session, entity_type=EntityType.ORGANISATION, canonical_name="X")
        _source, snapshot, chunk = _source_chunk(session, text="Revenue was NGN 14bn in FY2025.")
        quote = "Revenue was NGN 14bn"
        base_claim = create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="reported_revenue",
                object_value={"amount": 1},
                statement="x",
                epistemic_class=EpistemicClass.PUBLIC_FACT,
                originator="SYSTEM",
                created_by_run=uuid.uuid4(),
            ),
            initial_evidence=(
                EvidenceRecord(
                    snapshot_id=snapshot.id,
                    chunk_id=chunk.id,
                    quote=quote,
                    quote_start=0,
                    quote_end=len(quote),
                    stance=Stance.SUPPORTS,
                    entailment=Entailment.ENTAILED,
                    agreement=True,
                ),
            ),
        )
        analysis_claim = create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="risk_flag",
                object_value={"category": "concentration", "severity": "high"},
                statement="Revenue concentration risk",
                epistemic_class=EpistemicClass.ANALYSIS,
                originator="SYSTEM",
                created_by_run=uuid.uuid4(),
                dependency_claim_ids=(base_claim.id,),
            ),
            initial_evidence=(),
        )
        analysis_id = analysis_claim.id

    with db_base.service_session() as session:
        row = session.execute(select(Claim).where(Claim.id == analysis_id)).scalar_one()
    assert row.status != ClaimStatus.VERIFIED.value
    assert row.confidence is not None
    assert float(row.confidence) == pytest.approx(0.90, abs=1e-3)


def test_add_evidence_to_existing_claim_recomputes_confidence() -> None:
    with db_base.service_session() as session:
        _predicate(session)
        entity = create_entity(session, entity_type=EntityType.ORGANISATION, canonical_name="X")
        _source, snapshot, chunk = _source_chunk(session, tier="T14", text="Revenue was NGN 14bn.")
        quote = "Revenue was NGN 14bn"
        claim = create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="reported_revenue",
                object_value={"amount": 1},
                statement="x",
                epistemic_class=EpistemicClass.PUBLIC_FACT,
                originator="SYSTEM",
                created_by_run=uuid.uuid4(),
            ),
            initial_evidence=(
                EvidenceRecord(
                    snapshot_id=snapshot.id,
                    chunk_id=chunk.id,
                    quote=quote,
                    quote_start=0,
                    quote_end=len(quote),
                    stance=Stance.SUPPORTS,
                    entailment=Entailment.ENTAILED,
                    agreement=True,
                ),
            ),
        )
        claim_id = claim.id

    with db_base.service_session() as session:
        row = session.execute(select(Claim).where(Claim.id == claim_id)).scalar_one()
    assert row.status == ClaimStatus.UNVERIFIED.value  # T14 alone caps at bands D-E

    with db_base.service_session() as session:
        _source2, snapshot2, chunk2 = _source_chunk(
            session, tier="T3", text="Filed accounts confirm revenue of NGN 14bn."
        )
        quote2 = "revenue of NGN 14bn"
        start = chunk2.text.index(quote2)
        add_evidence(
            session,
            claim_id,
            (
                EvidenceRecord(
                    snapshot_id=snapshot2.id,
                    chunk_id=chunk2.id,
                    quote=quote2,
                    quote_start=start,
                    quote_end=start + len(quote2),
                    stance=Stance.SUPPORTS,
                    entailment=Entailment.ENTAILED,
                    agreement=True,
                ),
            ),
        )

    with db_base.service_session() as session:
        row = session.execute(select(Claim).where(Claim.id == claim_id)).scalar_one()
    assert row.status == ClaimStatus.VERIFIED.value
