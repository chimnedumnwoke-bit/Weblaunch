"""Cross-cutting invariant tests for M1's acceptance criteria: I1, I3, I4, I5, I9, I10, and
ADV-14 (spec §23.2: "SQL update and delete attempts on the ledger are rejected"). I2 (service
level) is covered by tests/integration/test_ledger_service.py's QuoteVerificationError tests;
I1's *service-level* carve-out is covered there too — this file adds the raw-SQL-level proof
that the database itself enforces I1 and I3, independent of any Python code path.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from scout.db import audit_service
from scout.db import base as db_base
from scout.ledger.audit import verify_chain
from scout.ledger.confidence import ClaimStatus, ConfidenceInput, EpistemicClass, EvidenceInput
from scout.ledger.conflicts import detect_and_record_conflict
from scout.ledger.entities import EntityType, create_entity
from scout.ledger.predicates import sync_predicates
from scout.ledger.service import ClaimInput, EvidenceRecord, create_claim

pytestmark = pytest.mark.integration


def _predicate(session: Session, name: str = "reported_revenue", **spec: object) -> None:
    from scout.config import PredicatesConfig

    defaults: dict[str, object] = {"s": ["ORGANISATION"], "mat": 0.8}
    defaults.update(spec)
    cfg = PredicatesConfig.model_validate({"predicates": {name: defaults}})
    sync_predicates(session, cfg)


# --- I1: raw SQL cannot create a PUBLIC_FACT claim with no evidence and a non- --------------
# --- INSUFFICIENT_EVIDENCE status, even bypassing the ledger service entirely ---------------


def test_i1_raw_sql_public_fact_without_evidence_is_rejected(superuser_session: Session) -> None:
    with db_base.service_session() as session:
        _predicate(session)
        entity = create_entity(session, entity_type=EntityType.ORGANISATION, canonical_name="X")
        entity_id = entity.id

    with pytest.raises(DBAPIError, match="I1 violated"):
        superuser_session.execute(
            text(
                """
                INSERT INTO claims
                  (subject_entity_id, predicate, object_value, statement,
                   epistemic_class, originator, status, created_by_run)
                VALUES
                  (:subject, 'reported_revenue', '{"amount": 1}', 'no evidence',
                   'PUBLIC_FACT', 'SYSTEM', 'VERIFIED', :run)
                """
            ),
            {"subject": entity_id, "run": uuid.uuid4()},
        )
        superuser_session.commit()
    superuser_session.rollback()


def test_i1_raw_sql_analysis_without_dependency_is_rejected(superuser_session: Session) -> None:
    with db_base.service_session() as session:
        _predicate(session, name="risk_flag", s=["ANY"])
        entity = create_entity(session, entity_type=EntityType.ORGANISATION, canonical_name="X")
        entity_id = entity.id

    with pytest.raises(DBAPIError, match="I1 violated"):
        superuser_session.execute(
            text(
                """
                INSERT INTO claims
                  (subject_entity_id, predicate, object_value, statement,
                   epistemic_class, originator, status, created_by_run)
                VALUES
                  (:subject, 'risk_flag', '{"category": "x", "severity": "low"}', 'orphan analysis',
                   'ANALYSIS', 'SYSTEM', 'UNVERIFIED', :run)
                """
            ),
            {"subject": entity_id, "run": uuid.uuid4()},
        )
        superuser_session.commit()
    superuser_session.rollback()


# --- I3 / ADV-14: append-only, enforced even against raw SQL from the table owner -----------


def test_adv14_claims_update_of_disallowed_column_rejected(superuser_session: Session) -> None:
    with db_base.service_session() as session:
        _predicate(session)
        entity = create_entity(session, entity_type=EntityType.ORGANISATION, canonical_name="X")
        claim = create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="reported_revenue",
                object_value={"amount": 1},
                statement="original",
                epistemic_class=EpistemicClass.PRINCIPAL_REPORT,
                originator="PRINCIPAL",
                basis="stated by principal",
                created_by_user=uuid.uuid4(),
            ),
        )
        claim_id = claim.id

    with pytest.raises(DBAPIError, match="append-only"):
        superuser_session.execute(
            text("UPDATE claims SET statement = 'tampered' WHERE id = :id"), {"id": claim_id}
        )
        superuser_session.commit()
    superuser_session.rollback()


def test_adv14_claims_delete_rejected(superuser_session: Session) -> None:
    with db_base.service_session() as session:
        _predicate(session)
        entity = create_entity(session, entity_type=EntityType.ORGANISATION, canonical_name="X")
        claim = create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="reported_revenue",
                object_value={"amount": 1},
                statement="x",
                epistemic_class=EpistemicClass.PRINCIPAL_REPORT,
                originator="PRINCIPAL",
                basis="stated by principal",
                created_by_user=uuid.uuid4(),
            ),
        )
        claim_id = claim.id

    with pytest.raises(DBAPIError, match="append-only"):
        superuser_session.execute(text("DELETE FROM claims WHERE id = :id"), {"id": claim_id})
        superuser_session.commit()
    superuser_session.rollback()


@pytest.mark.parametrize(
    "table",
    ["claim_evidence", "source_snapshots", "claim_confidence_log", "claim_status_history"],
)
def test_adv14_pure_append_only_tables_reject_update_and_delete(
    superuser_session: Session, table: str
) -> None:
    # Every table in this list must have at least one row so UPDATE/DELETE has something to
    # act on — an empty table trivially "succeeds" at affecting zero rows without ever
    # reaching the trigger, which would prove nothing.
    with db_base.service_session() as session:
        _predicate(session)
        entity = create_entity(session, entity_type=EntityType.ORGANISATION, canonical_name="X")
        from scout.db.ledger_models import Source, SourceChunk, SourceSnapshot

        source = Source(tier="T3", access_method="WEB")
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
        text_ = "Revenue was NGN 14bn."
        chunk = SourceChunk(
            snapshot_id=snapshot.id, idx=0, char_start=0, char_end=len(text_), text=text_
        )
        session.add(chunk)
        session.flush()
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
                    quote="Revenue was NGN 14bn",
                    quote_start=0,
                    quote_end=len("Revenue was NGN 14bn"),
                    stance="SUPPORTS",
                    entailment="ENTAILED",
                    agreement=True,
                ),
            ),
        )
        # force a status_history / confidence_log row to exist for those two tables too
        claim.status = "UNVERIFIED"
        claim_id = claim.id

    id_column = "claim_id" if table != "source_snapshots" else "id"
    lookup_value = claim_id if table != "source_snapshots" else snapshot.id  # type: ignore[possibly-undefined]

    # table/id_column come only from the fixed @pytest.mark.parametrize list above, never
    # from external input — this is exercising the DB trigger, not building a real query.
    with pytest.raises(DBAPIError, match="append-only"):
        superuser_session.execute(
            text(f"UPDATE {table} SET id = id WHERE {id_column} = :v"),  # noqa: S608
            {"v": lookup_value},
        )
        superuser_session.commit()
    superuser_session.rollback()

    with pytest.raises(DBAPIError, match="append-only"):
        superuser_session.execute(
            text(f"DELETE FROM {table} WHERE {id_column} = :v"),  # noqa: S608
            {"v": lookup_value},
        )
        superuser_session.commit()
    superuser_session.rollback()


def test_adv14_scout_app_lacks_update_delete_privilege_on_claims(
    superuser_session: Session,
) -> None:
    # Defence in depth: even before the trigger fires, scout_app should never have been
    # granted UPDATE-of-arbitrary-columns or DELETE at the privilege layer for claims beyond
    # what the ledger service's own UPDATE (status/confidence/...) needs. DELETE specifically
    # is never granted at all.
    with db_base.service_session() as session:
        _predicate(session)
        entity = create_entity(session, entity_type=EntityType.ORGANISATION, canonical_name="X")
        claim = create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="reported_revenue",
                object_value={"amount": 1},
                statement="x",
                epistemic_class=EpistemicClass.PRINCIPAL_REPORT,
                originator="PRINCIPAL",
                basis="x",
                created_by_user=uuid.uuid4(),
            ),
        )
        claim_id = claim.id

    with pytest.raises(DBAPIError, match="permission denied"), db_base.service_session() as s:
        s.execute(text("DELETE FROM claims WHERE id = :id"), {"id": claim_id})


# --- I4: conflicts are never auto-resolved ---------------------------------------------------


def test_i4_conflict_detection_never_sets_a_winner() -> None:
    with db_base.service_session() as session:
        _predicate(session, tol=0.0)
        entity = create_entity(session, entity_type=EntityType.ORGANISATION, canonical_name="X")
        from scout.db.ledger_models import Source, SourceChunk, SourceSnapshot

        def _evidenced(text_: str) -> tuple[EvidenceRecord, ...]:
            source = Source(tier="T3", access_method="WEB")
            session.add(source)
            session.flush()
            snap = SourceSnapshot(
                source_id=source.id,
                content_hash=uuid.uuid4().hex,
                raw_path="r",
                text_path="t",
                text_hash=uuid.uuid4().hex,
            )
            session.add(snap)
            session.flush()
            chunk = SourceChunk(
                snapshot_id=snap.id, idx=0, char_start=0, char_end=len(text_), text=text_
            )
            session.add(chunk)
            session.flush()
            return (
                EvidenceRecord(
                    snapshot_id=snap.id,
                    chunk_id=chunk.id,
                    quote=text_,
                    quote_start=0,
                    quote_end=len(text_),
                    stance="SUPPORTS",
                    entailment="ENTAILED",
                    agreement=True,
                ),
            )

        claim_a = create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="reported_revenue",
                object_value={"amount": 14},
                statement="a",
                epistemic_class=EpistemicClass.PUBLIC_FACT,
                originator="SYSTEM",
                created_by_run=uuid.uuid4(),
            ),
            initial_evidence=_evidenced("Filing A revenue 14."),
        )
        claim_b = create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="reported_revenue",
                object_value={"amount": 9},
                statement="b",
                epistemic_class=EpistemicClass.PUBLIC_FACT,
                originator="SYSTEM",
                created_by_run=uuid.uuid4(),
            ),
            initial_evidence=_evidenced("Filing B revenue 9."),
        )
        conflict = detect_and_record_conflict(session, claim_a.id)
        assert conflict is not None
        assert conflict.resolution is None
        assert conflict.resolved_by is None
        assert conflict.status == "OPEN"
        # Neither claim was picked as the winner: both are CONFLICTED, neither VERIFIED.
        assert claim_a.status == "CONFLICTED"
        assert claim_b.status == "CONFLICTED"


# --- I5: a signal is never rendered as a fact (structural) -----------------------------------


def test_i5_epistemic_class_has_no_signal_value() -> None:
    # The claims.epistemic_class enum has exactly five values, none of them "SIGNAL" — a
    # signal structurally cannot be inserted into claims at all; it can only ever live in the
    # separate `signals` table (spec §14.4).
    assert set(EpistemicClass) == {
        EpistemicClass.PUBLIC_FACT,
        EpistemicClass.ANALYSIS,
        EpistemicClass.ASSUMPTION,
        EpistemicClass.HYPOTHESIS,
        EpistemicClass.PRINCIPAL_REPORT,
    }


def test_i5_signals_table_is_structurally_separate_from_claims(superuser_session: Session) -> None:
    columns = superuser_session.execute(
        text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'signals' AND column_name IN "
            "('epistemic_class', 'confidence', 'status')"
        )
    ).scalars().all()
    # signals has its own `status` (OPEN/CORROBORATED/EXPIRED/DISMISSED), never a claim_status
    # or a confidence number — promotion to a real claim is a separate, explicit act (spec
    # §14.4 rule 3), not built until the API/approvals flow lands.
    assert "epistemic_class" not in columns
    assert "confidence" not in columns


# --- I9: every ledger write is attributed and audit-logged -----------------------------------


def test_i9_full_flow_is_fully_audited_and_chain_verifies() -> None:
    with db_base.service_session() as session:
        _predicate(session, tol=0.0)
        entity = create_entity(session, entity_type=EntityType.ORGANISATION, canonical_name="X")
        create_claim(
            session,
            ClaimInput(
                subject_entity_id=entity.id,
                predicate="reported_revenue",
                object_value={"amount": 1},
                statement="x",
                epistemic_class=EpistemicClass.PRINCIPAL_REPORT,
                originator="PRINCIPAL",
                basis="x",
                created_by_user=uuid.uuid4(),
            ),
        )

    with db_base.service_session() as session:
        chain = audit_service.fetch_chain(session)

    result = verify_chain(chain)
    assert result.ok
    actions = [row.action for row in chain]
    assert "entity_created" in actions
    assert "predicate_registry_sync" in actions
    assert "claim_created" in actions


# --- I10: confidence is never taken from a model's self-report (service-layer check) --------


def test_i10_evidence_record_and_claim_input_have_no_self_reported_confidence_field() -> None:
    from scout.ledger.service import ClaimInput as _ClaimInput
    from scout.ledger.service import EvidenceRecord as _EvidenceRecord

    disallowed = {
        "self_reported_confidence",
        "model_confidence",
        "reported_confidence",
        "confidence",
    }
    fields = set(_ClaimInput.model_fields) | set(_EvidenceRecord.model_fields)
    assert not (fields & disallowed)


def test_i10_confidence_input_used_by_service_matches_pure_function_module() -> None:
    # The service module imports ConfidenceInput/EvidenceInput from ledger.confidence and
    # never redefines its own — there is exactly one place a confidence number can be
    # computed, and it has already been proven (tests/unit/test_confidence.py) to depend
    # only on evidence and config, never a passed-through "reported" value.
    import scout.ledger.service as service_module

    assert service_module.ConfidenceInput is ConfidenceInput
    assert service_module.EvidenceInput is EvidenceInput
    assert ClaimStatus is not None  # imported and used for comparisons throughout
