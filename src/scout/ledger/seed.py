"""Internal Bannerman entities (spec §8.4: "Bannerman, its principals and its consultant are
is_internal entities."). Internal entities matter starting with the Relationship Path Map
(spec §8.4, built from M4 onward), which walks edges from an `is_internal` entity outward —
but the entity itself needs to exist from the ledger's earliest state, so it is seeded here.

Only the organisation is seeded. Principal and consultant PERSON entities are **not**
fabricated with invented names — spec §25's workspace seeds use generic placeholders
("principal_1", "consultant"), never real names, and CLAUDE.md rule 4 forbids guessing.
Those PERSON entities are created (`is_internal=True`) once real named users exist — e.g.
alongside `scout init`, or when a named user is added as a workspace member — not here.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from scout.db.ledger_models import Entity
from scout.ledger.entities import EntityType, create_entity

BANNERMAN_ENTITY_NAME = "Bannerman Markets"


def seed_internal_entities(session: Session) -> Entity:
    """Idempotently ensure the Bannerman Markets internal organisation entity exists."""
    existing = session.execute(
        select(Entity).where(
            Entity.type == EntityType.ORGANISATION.value,
            Entity.canonical_name == BANNERMAN_ENTITY_NAME,
            Entity.is_internal.is_(True),
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    return create_entity(
        session,
        entity_type=EntityType.ORGANISATION,
        canonical_name=BANNERMAN_ENTITY_NAME,
        is_internal=True,
        data_class="INTERNAL",
    )
