"""Entity CRUD and the basic resolver (spec §7.4).

:func:`decide_resolution` is the pure decision core — no I/O, unit-tested directly against
every §7.4 rule. :func:`resolve_entity` is the thin DB-backed wrapper: it resolves strong
identifiers and candidate name-matches via SQL (pg_trgm similarity, `entity_identifiers`),
then hands the result to :func:`decide_resolution`. Everything that touches the database in
this module runs under the SERVICE role — entity CRUD is part of the ledger service, spec §3.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from enum import StrEnum

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from scout.db import audit_service
from scout.db.ledger_models import Entity, EntityAlias, EntityIdentifier, EntityMatchCandidate

# Spec §7.4 rule 2: "name similarity >= 0.92 AND same type AND same jurisdiction AND one
# corroborating attribute ... -> auto-link."
ORG_SIMILARITY_THRESHOLD = 0.92

# Recall floor for the SQL candidate query — permissive enough to surface plausible matches
# for human review (spec §7.4 rule 2's "Otherwise create a candidate"), without flooding a
# resolution with unrelated entities that merely share a common word.
CANDIDATE_SIMILARITY_FLOOR = 0.5


class EntityType(StrEnum):
    ORGANISATION = "ORGANISATION"
    PERSON = "PERSON"
    ASSET = "ASSET"
    INSTRUMENT = "INSTRUMENT"
    TRANSACTION = "TRANSACTION"
    JURISDICTION = "JURISDICTION"
    INDUSTRY = "INDUSTRY"


class ResolveOutcome(StrEnum):
    MATCHED = "MATCHED"
    CANDIDATES = "CANDIDATES"
    NEW = "NEW"
    AMBIGUOUS = "AMBIGUOUS"


class ExistingEntitySummary(BaseModel):
    """What the resolver needs to know about one candidate entity already in the ledger."""

    model_config = ConfigDict(frozen=True)

    id: uuid.UUID
    type: EntityType
    canonical_name: str
    jurisdiction: str | None
    attributes: dict[str, str] = {}
    name_similarity: float


class ResolveResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    outcome: ResolveOutcome
    entity_id: uuid.UUID | None = None
    candidate_entity_ids: tuple[uuid.UUID, ...] = ()


def decide_resolution(
    *,
    entity_type: EntityType,
    jurisdiction: str | None,
    strong_identifier_match: uuid.UUID | None,
    candidates: Sequence[ExistingEntitySummary],
    corroborating_attributes: Mapping[str, str] | None = None,
) -> ResolveResult:
    """Pure decision core for spec §7.4. No I/O, no defaults hidden from the caller."""
    # Rule 1: deterministic first — identical strong identifier -> same entity, for every type.
    if strong_identifier_match is not None:
        return ResolveResult(outcome=ResolveOutcome.MATCHED, entity_id=strong_identifier_match)

    if not candidates:
        return ResolveResult(outcome=ResolveOutcome.NEW)

    # Rule 3: persons NEVER auto-merge on name alone — any candidate at all is only ever a
    # candidate for human review.
    if entity_type is EntityType.PERSON:
        return ResolveResult(
            outcome=ResolveOutcome.CANDIDATES,
            candidate_entity_ids=tuple(c.id for c in candidates),
        )

    # Rule 2: organisations may auto-link, but only with similarity + jurisdiction +
    # corroboration all satisfied, and only when exactly one candidate qualifies.
    if entity_type is EntityType.ORGANISATION:
        attrs = corroborating_attributes or {}
        eligible = [
            c
            for c in candidates
            if c.name_similarity >= ORG_SIMILARITY_THRESHOLD
            and c.jurisdiction == jurisdiction
            and any(c.attributes.get(k) == v for k, v in attrs.items())
        ]
        if len(eligible) == 1:
            return ResolveResult(outcome=ResolveOutcome.MATCHED, entity_id=eligible[0].id)
        if len(eligible) > 1:
            return ResolveResult(
                outcome=ResolveOutcome.AMBIGUOUS,
                candidate_entity_ids=tuple(c.id for c in eligible),
            )
        return ResolveResult(
            outcome=ResolveOutcome.CANDIDATES,
            candidate_entity_ids=tuple(c.id for c in candidates),
        )

    # Rule 4 (assets/licences: "identifier match only; name-only matches are candidates"),
    # extended conservatively to INSTRUMENT/TRANSACTION/JURISDICTION/INDUSTRY, which spec
    # §7.4 gives no explicit rule for — "identifier match only" is the safest default and is
    # documented as an interpretation in docs/milestones/M1.md.
    return ResolveResult(
        outcome=ResolveOutcome.CANDIDATES, candidate_entity_ids=tuple(c.id for c in candidates)
    )


def resolve_entity(
    session: Session,
    *,
    entity_type: EntityType,
    canonical_name: str,
    jurisdiction: str | None = None,
    identifiers: Sequence[tuple[str, str, str]] = (),
    corroborating_attributes: Mapping[str, str] | None = None,
    record_candidates: bool = True,
) -> ResolveResult:
    """DB-backed resolution: looks up strong identifiers and name-similar candidates, then
    applies :func:`decide_resolution`. When the outcome is CANDIDATES or AMBIGUOUS, records
    an `entity_match_candidates` row per candidate (spec §7.3's worked example: "create an
    entity_match_candidate marked NEEDS_HUMAN_CONFIRMATION"), unless ``record_candidates`` is
    false (used by callers that only want to preview the outcome).
    """
    strong_match: uuid.UUID | None = None
    for scheme, value, strength in identifiers:
        if strength != "strong":
            continue
        row = session.execute(
            select(EntityIdentifier).where(
                EntityIdentifier.scheme == scheme, EntityIdentifier.value == value
            )
        ).scalar_one_or_none()
        if row is not None:
            strong_match = row.entity_id
            break

    candidates: list[ExistingEntitySummary] = []
    if strong_match is None:
        rows = session.execute(
            text(
                """
                SELECT id, type, canonical_name, jurisdiction, attributes,
                       similarity(canonical_name, :name) AS sim
                FROM entities
                WHERE type = :type AND merged_into IS NULL
                  AND similarity(canonical_name, :name) >= :floor
                ORDER BY sim DESC
                """
            ),
            {
                "name": canonical_name,
                "type": entity_type.value,
                "floor": CANDIDATE_SIMILARITY_FLOOR,
            },
        ).all()
        candidates = [
            ExistingEntitySummary(
                id=r.id,
                type=EntityType(r.type),
                canonical_name=r.canonical_name,
                jurisdiction=r.jurisdiction,
                attributes=r.attributes or {},
                name_similarity=float(r.sim),
            )
            for r in rows
        ]

    result = decide_resolution(
        entity_type=entity_type,
        jurisdiction=jurisdiction,
        strong_identifier_match=strong_match,
        candidates=candidates,
        corroborating_attributes=corroborating_attributes,
    )

    outcome_needs_candidates = result.outcome in (
        ResolveOutcome.CANDIDATES,
        ResolveOutcome.AMBIGUOUS,
    )
    if record_candidates and outcome_needs_candidates:
        for candidate_id in result.candidate_entity_ids:
            session.add(
                EntityMatchCandidate(
                    entity_a=candidate_id,
                    entity_b=None,
                    mention=canonical_name,
                    reason=f"resolver outcome={result.outcome.value}",
                    status="OPEN",
                )
            )

    return result


def create_entity(
    session: Session,
    *,
    entity_type: EntityType,
    canonical_name: str,
    subtype: str | None = None,
    jurisdiction: str | None = None,
    description: str | None = None,
    is_internal: bool = False,
    is_public_role: bool = False,
    data_class: str = "INTERNAL",
    identifiers: Sequence[tuple[str, str, str]] = (),
    aliases: Sequence[tuple[str, str]] = (),
    actor_id: str | None = None,
) -> Entity:
    entity = Entity(
        type=entity_type.value,
        subtype=subtype,
        canonical_name=canonical_name,
        jurisdiction=jurisdiction,
        description=description,
        is_internal=is_internal,
        is_public_role=is_public_role,
        data_class=data_class,
    )
    session.add(entity)
    session.flush()

    for scheme, value, strength in identifiers:
        session.add(
            EntityIdentifier(entity_id=entity.id, scheme=scheme, value=value, strength=strength)
        )
    for alias, alias_type in aliases:
        session.add(EntityAlias(entity_id=entity.id, alias=alias, alias_type=alias_type))

    audit_service.append(
        session,
        actor_type="user" if actor_id else "run",
        actor_id=actor_id,
        action="entity_created",
        object_type="entity",
        object_id=str(entity.id),
        data={"type": entity_type.value, "canonical_name": canonical_name},
    )
    return entity


def merge_entities(
    session: Session,
    *,
    keep_id: uuid.UUID,
    merge_id: uuid.UUID,
    reason: str,
    actor_id: str | None = None,
) -> None:
    """Spec §7.4 rule 5: every merge is reversible (`merged_into` pointer + audit record);
    claims keep their original entity references and are resolved through the pointer at
    read time — merging never rewrites `claims.subject_entity_id`/`object_entity_id`.
    """
    if keep_id == merge_id:
        raise ValueError("cannot merge an entity into itself")
    merged = session.execute(select(Entity).where(Entity.id == merge_id)).scalar_one()
    merged.merged_into = keep_id
    audit_service.append(
        session,
        actor_type="user" if actor_id else "run",
        actor_id=actor_id,
        action="entity_merged",
        object_type="entity",
        object_id=str(merge_id),
        data={"merged_into": str(keep_id), "reason": reason},
    )


def resolve_merged(session: Session, entity_id: uuid.UUID) -> uuid.UUID:
    """Follow `merged_into` pointers to the final entity id (spec §7.4 rule 5)."""
    current = entity_id
    seen = {current}
    while True:
        row = session.execute(
            select(Entity.merged_into).where(Entity.id == current)
        ).scalar_one_or_none()
        if row is None:
            return current
        if row in seen:
            raise ValueError(f"merged_into cycle detected at entity {row}")
        current = row
        seen.add(current)
