"""Tests for the pure entity-resolution decision logic (spec §7.4), written before the
implementation (CLAUDE.md rule 3). DB-backed lookup (pg_trgm similarity, identifier queries)
is covered separately in tests/integration/test_entities.py.
"""

from __future__ import annotations

import uuid

import pytest

from scout.ledger.entities import (
    EntityType,
    ExistingEntitySummary,
    ResolveOutcome,
    decide_resolution,
)


def _summary(
    name_similarity: float = 1.0, jurisdiction: str | None = "NG", **overrides: object
) -> ExistingEntitySummary:
    defaults: dict[str, object] = dict(
        id=uuid.uuid4(),
        type=EntityType.ORGANISATION,
        canonical_name="Acme Co",
        jurisdiction=jurisdiction,
        attributes={},
        name_similarity=name_similarity,
    )
    defaults.update(overrides)
    return ExistingEntitySummary(**defaults)  # type: ignore[arg-type]


def test_strong_identifier_match_wins_regardless_of_type() -> None:
    match_id = uuid.uuid4()
    result = decide_resolution(
        entity_type=EntityType.ORGANISATION,
        jurisdiction="NG",
        strong_identifier_match=match_id,
        candidates=(),
    )
    assert result.outcome is ResolveOutcome.MATCHED
    assert result.entity_id == match_id


def test_no_candidates_and_no_identifier_is_new() -> None:
    result = decide_resolution(
        entity_type=EntityType.ORGANISATION,
        jurisdiction="NG",
        strong_identifier_match=None,
        candidates=(),
    )
    assert result.outcome is ResolveOutcome.NEW


def test_person_never_auto_merges_even_with_one_perfect_name_match() -> None:
    c = _summary(name_similarity=1.0, type=EntityType.PERSON)
    result = decide_resolution(
        entity_type=EntityType.PERSON,
        jurisdiction="NG",
        strong_identifier_match=None,
        candidates=(c,),
    )
    assert result.outcome is ResolveOutcome.CANDIDATES
    assert result.candidate_entity_ids == (c.id,)


def test_organisation_auto_links_on_similarity_jurisdiction_and_corroboration() -> None:
    c = _summary(name_similarity=0.95, jurisdiction="NG", attributes={"domain": "acme.com"})
    result = decide_resolution(
        entity_type=EntityType.ORGANISATION,
        jurisdiction="NG",
        strong_identifier_match=None,
        candidates=(c,),
        corroborating_attributes={"domain": "acme.com"},
    )
    assert result.outcome is ResolveOutcome.MATCHED
    assert result.entity_id == c.id


def test_organisation_below_similarity_threshold_never_auto_links() -> None:
    c = _summary(name_similarity=0.80, jurisdiction="NG", attributes={"domain": "acme.com"})
    result = decide_resolution(
        entity_type=EntityType.ORGANISATION,
        jurisdiction="NG",
        strong_identifier_match=None,
        candidates=(c,),
        corroborating_attributes={"domain": "acme.com"},
    )
    assert result.outcome is ResolveOutcome.CANDIDATES


def test_organisation_similarity_and_jurisdiction_without_corroboration_is_candidate() -> None:
    c = _summary(name_similarity=0.95, jurisdiction="NG", attributes={})
    result = decide_resolution(
        entity_type=EntityType.ORGANISATION,
        jurisdiction="NG",
        strong_identifier_match=None,
        candidates=(c,),
        corroborating_attributes={"domain": "acme.com"},
    )
    assert result.outcome is ResolveOutcome.CANDIDATES
    assert result.candidate_entity_ids == (c.id,)


def test_organisation_similarity_but_different_jurisdiction_never_auto_links() -> None:
    c = _summary(name_similarity=0.99, jurisdiction="GB", attributes={"domain": "acme.com"})
    result = decide_resolution(
        entity_type=EntityType.ORGANISATION,
        jurisdiction="NG",
        strong_identifier_match=None,
        candidates=(c,),
        corroborating_attributes={"domain": "acme.com"},
    )
    assert result.outcome is ResolveOutcome.CANDIDATES


def test_organisation_multiple_corroborated_matches_is_ambiguous_never_auto_picks_one() -> None:
    c1 = _summary(name_similarity=0.95, jurisdiction="NG", attributes={"domain": "acme.com"})
    c2 = _summary(name_similarity=0.93, jurisdiction="NG", attributes={"domain": "acme.com"})
    result = decide_resolution(
        entity_type=EntityType.ORGANISATION,
        jurisdiction="NG",
        strong_identifier_match=None,
        candidates=(c1, c2),
        corroborating_attributes={"domain": "acme.com"},
    )
    assert result.outcome is ResolveOutcome.AMBIGUOUS
    assert set(result.candidate_entity_ids) == {c1.id, c2.id}


@pytest.mark.parametrize(
    "entity_type", [EntityType.ASSET, EntityType.INSTRUMENT, EntityType.TRANSACTION]
)
def test_non_org_non_person_types_never_auto_link_on_name_only(entity_type: EntityType) -> None:
    c = _summary(name_similarity=1.0, type=entity_type)
    result = decide_resolution(
        entity_type=entity_type,
        jurisdiction="NG",
        strong_identifier_match=None,
        candidates=(c,),
    )
    assert result.outcome is ResolveOutcome.CANDIDATES


def test_ambiguous_and_candidates_never_return_a_single_matched_entity_id() -> None:
    c1 = _summary()
    c2 = _summary()
    result = decide_resolution(
        entity_type=EntityType.PERSON,
        jurisdiction="NG",
        strong_identifier_match=None,
        candidates=(c1, c2),
    )
    assert result.entity_id is None
