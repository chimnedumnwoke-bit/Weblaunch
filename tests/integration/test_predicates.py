"""Predicate registry sync tests (spec §8.2: "PREDICATE REGISTRY (synced from
config/predicates.yaml at startup)"), written before the implementation (CLAUDE.md rule 3
covers ledger/ broadly, and this is a ledger-adjacent write path).

Config is authoritative (CLAUDE.md "config over code"): every predicate in config/predicates.yaml
becomes an active DB row; a predicate previously synced but since removed from config is
deactivated, never deleted (claims may still reference it) and never silently re-guessed at.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select

from scout.config import load_config
from scout.db import audit_service
from scout.db import base as db_base
from scout.db.ledger_models import Predicate
from scout.ledger.predicates import sync_predicates

pytestmark = pytest.mark.integration

REPO_CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


def test_sync_creates_every_predicate_from_config() -> None:
    cfg = load_config(REPO_CONFIG_DIR)
    with db_base.service_session() as session:
        result = sync_predicates(session, cfg.predicates)

    assert result.created == len(cfg.predicates.predicates)
    assert result.updated == 0
    assert result.deactivated == 0

    with db_base.service_session() as session:
        rows = session.execute(select(Predicate)).scalars().all()
    names = {r.name for r in rows}
    assert names == set(cfg.predicates.predicates)
    assert all(r.active for r in rows)


def test_sync_is_idempotent() -> None:
    cfg = load_config(REPO_CONFIG_DIR)
    with db_base.service_session() as session:
        sync_predicates(session, cfg.predicates)
    with db_base.service_session() as session:
        result = sync_predicates(session, cfg.predicates)

    assert result.created == 0
    assert result.deactivated == 0
    with db_base.service_session() as session:
        rows = session.execute(select(Predicate)).scalars().all()
    assert len(rows) == len(cfg.predicates.predicates)


def test_sync_upserts_a_changed_spec() -> None:
    from scout.config import PredicatesConfig

    v1 = PredicatesConfig.model_validate(
        {"predicates": {"parent_of": {"s": ["ORGANISATION"], "o": ["ORGANISATION"], "mat": 0.5}}}
    )
    v2 = PredicatesConfig.model_validate(
        {"predicates": {"parent_of": {"s": ["ORGANISATION"], "o": ["ORGANISATION"], "mat": 0.9}}}
    )
    with db_base.service_session() as session:
        sync_predicates(session, v1)
    with db_base.service_session() as session:
        result = sync_predicates(session, v2)
    assert result.created == 0
    assert result.updated == 1

    with db_base.service_session() as session:
        row = session.execute(
            select(Predicate).where(Predicate.name == "parent_of")
        ).scalar_one()
    assert row.spec["mat"] == 0.9


def test_sync_deactivates_predicates_removed_from_config() -> None:
    from scout.config import PredicatesConfig

    with_two = PredicatesConfig.model_validate(
        {
            "predicates": {
                "parent_of": {"s": ["ORGANISATION"], "o": ["ORGANISATION"], "mat": 0.5},
                "has_ceo": {"s": ["ORGANISATION"], "o": ["PERSON"], "mat": 0.8},
            }
        }
    )
    with_one = PredicatesConfig.model_validate(
        {"predicates": {"parent_of": {"s": ["ORGANISATION"], "o": ["ORGANISATION"], "mat": 0.5}}}
    )
    with db_base.service_session() as session:
        sync_predicates(session, with_two)
    with db_base.service_session() as session:
        result = sync_predicates(session, with_one)

    assert result.deactivated == 1
    with db_base.service_session() as session:
        row = session.execute(
            select(Predicate).where(Predicate.name == "has_ceo")
        ).scalar_one()
    assert row.active is False


def test_sync_reactivates_a_predicate_readded_to_config() -> None:
    from scout.config import PredicatesConfig

    with_two = PredicatesConfig.model_validate(
        {
            "predicates": {
                "parent_of": {"s": ["ORGANISATION"], "o": ["ORGANISATION"], "mat": 0.5},
                "has_ceo": {"s": ["ORGANISATION"], "o": ["PERSON"], "mat": 0.8},
            }
        }
    )
    with_one = PredicatesConfig.model_validate(
        {"predicates": {"parent_of": {"s": ["ORGANISATION"], "o": ["ORGANISATION"], "mat": 0.5}}}
    )
    with db_base.service_session() as session:
        sync_predicates(session, with_two)
    with db_base.service_session() as session:
        sync_predicates(session, with_one)
    with db_base.service_session() as session:
        sync_predicates(session, with_two)

    with db_base.service_session() as session:
        row = session.execute(
            select(Predicate).where(Predicate.name == "has_ceo")
        ).scalar_one()
    assert row.active is True


def test_sync_is_logged_to_the_audit_chain() -> None:
    from scout.config import PredicatesConfig

    cfg = PredicatesConfig.model_validate(
        {"predicates": {"parent_of": {"s": ["ORGANISATION"], "o": ["ORGANISATION"], "mat": 0.5}}}
    )
    with db_base.service_session() as session:
        sync_predicates(session, cfg)
        chain = audit_service.fetch_chain(session)
    assert any(row.action == "predicate_registry_sync" for row in chain)
