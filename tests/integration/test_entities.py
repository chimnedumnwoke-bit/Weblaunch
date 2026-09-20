"""DB-backed entity CRUD and resolver tests (spec §7.4) — pg_trgm similarity, strong
identifier lookup, and entity_match_candidates recording, against a real Postgres instance.
"""

from __future__ import annotations

import pytest

from scout.db import base as db_base
from scout.ledger.entities import (
    EntityType,
    ResolveOutcome,
    create_entity,
    merge_entities,
    resolve_entity,
    resolve_merged,
)

pytestmark = pytest.mark.integration


def test_new_entity_with_no_similar_name_is_new() -> None:
    with db_base.service_session() as session:
        result = resolve_entity(
            session, entity_type=EntityType.ORGANISATION, canonical_name="Totally Unique Name Ltd"
        )
    assert result.outcome is ResolveOutcome.NEW


def test_strong_identifier_match_finds_existing_entity() -> None:
    with db_base.service_session() as session:
        entity = create_entity(
            session,
            entity_type=EntityType.ORGANISATION,
            canonical_name="Henry Spencer Nigeria",
            identifiers=[("CAC_RC", "RC123456", "strong")],
        )
        entity_id = entity.id

    with db_base.service_session() as session:
        result = resolve_entity(
            session,
            entity_type=EntityType.ORGANISATION,
            canonical_name="Henry Spencer Nig.",  # deliberately different spelling
            identifiers=[("CAC_RC", "RC123456", "strong")],
        )
    assert result.outcome is ResolveOutcome.MATCHED
    assert result.entity_id == entity_id


def test_organisation_auto_links_with_corroboration() -> None:
    with db_base.service_session() as session:
        entity = create_entity(
            session,
            entity_type=EntityType.ORGANISATION,
            canonical_name="Bannerman Markets Limited",
            jurisdiction="NG",
        )
        entity.attributes = {"domain": "bannerman.example"}
        entity_id = entity.id

    with db_base.service_session() as session:
        result = resolve_entity(
            session,
            entity_type=EntityType.ORGANISATION,
            canonical_name="bannerman markets limited",  # same name, different case
            jurisdiction="NG",
            corroborating_attributes={"domain": "bannerman.example"},
        )
    assert result.outcome is ResolveOutcome.MATCHED
    assert result.entity_id == entity_id


def test_person_with_similar_name_is_candidate_not_matched() -> None:
    with db_base.service_session() as session:
        create_entity(session, entity_type=EntityType.PERSON, canonical_name="John A. Smith")

    with db_base.service_session() as session:
        result = resolve_entity(
            session, entity_type=EntityType.PERSON, canonical_name="John A. Smith"
        )
    assert result.outcome is ResolveOutcome.CANDIDATES
    assert len(result.candidate_entity_ids) == 1


def test_candidates_and_ambiguous_outcomes_write_entity_match_candidates() -> None:
    from sqlalchemy import select

    from scout.db.ledger_models import EntityMatchCandidate

    with db_base.service_session() as session:
        create_entity(session, entity_type=EntityType.PERSON, canonical_name="Jane Q. Public")

    with db_base.service_session() as session:
        resolve_entity(session, entity_type=EntityType.PERSON, canonical_name="Jane Q. Public")

    with db_base.service_session() as session:
        rows = session.execute(select(EntityMatchCandidate)).scalars().all()
    assert len(rows) == 1
    assert rows[0].status == "OPEN"
    assert rows[0].mention == "Jane Q. Public"


def test_asset_never_auto_links_on_name_only() -> None:
    with db_base.service_session() as session:
        create_entity(session, entity_type=EntityType.ASSET, canonical_name="PPL 2A29")

    with db_base.service_session() as session:
        result = resolve_entity(session, entity_type=EntityType.ASSET, canonical_name="PPL 2A29")
    assert result.outcome is ResolveOutcome.CANDIDATES


def test_merge_sets_pointer_and_is_reversible_via_read_time_resolution() -> None:
    with db_base.service_session() as session:
        keep = create_entity(session, entity_type=EntityType.ORGANISATION, canonical_name="Keep Co")
        merge = create_entity(
            session, entity_type=EntityType.ORGANISATION, canonical_name="Merge Co"
        )
        keep_id, merge_id = keep.id, merge.id

    with db_base.service_session() as session:
        merge_entities(session, keep_id=keep_id, merge_id=merge_id, reason="duplicate")

    with db_base.service_session() as session:
        resolved = resolve_merged(session, merge_id)
        still_resolves = resolve_merged(session, keep_id)
    assert resolved == keep_id
    assert still_resolves == keep_id


def test_merge_logs_to_audit_chain() -> None:
    from scout.db import audit_service

    with db_base.service_session() as session:
        keep = create_entity(session, entity_type=EntityType.ORGANISATION, canonical_name="A")
        merge = create_entity(session, entity_type=EntityType.ORGANISATION, canonical_name="B")
        keep_id, merge_id = keep.id, merge.id

    with db_base.service_session() as session:
        merge_entities(session, keep_id=keep_id, merge_id=merge_id, reason="dup")
        chain = audit_service.fetch_chain(session)

    assert any(
        row.action == "entity_merged" and row.object_id == str(merge_id) for row in chain
    )
