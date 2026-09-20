"""Internal Bannerman entities seed tests (spec §8.4: "Bannerman, its principals and its
consultant are is_internal entities.").
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from scout.db import base as db_base
from scout.db.ledger_models import Entity
from scout.ledger.seed import BANNERMAN_ENTITY_NAME, seed_internal_entities

pytestmark = pytest.mark.integration


def test_seed_creates_bannerman_organisation() -> None:
    with db_base.service_session() as session:
        entity = seed_internal_entities(session)
        assert entity.type == "ORGANISATION"
        assert entity.canonical_name == BANNERMAN_ENTITY_NAME
        assert entity.is_internal is True


def test_seed_is_idempotent() -> None:
    with db_base.service_session() as session:
        first = seed_internal_entities(session)
        first_id = first.id
    with db_base.service_session() as session:
        second = seed_internal_entities(session)
        second_id = second.id
    assert first_id == second_id

    with db_base.service_session() as session:
        rows = (
            session.execute(
                select(Entity).where(
                    Entity.type == "ORGANISATION", Entity.canonical_name == BANNERMAN_ENTITY_NAME
                )
            )
            .scalars()
            .all()
        )
    assert len(rows) == 1
