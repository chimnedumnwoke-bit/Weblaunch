"""Predicate registry sync (spec §8.2): ``predicates`` table synced from
``config/predicates.yaml`` — never edited by a model, never edited by hand in the DB.

Config is authoritative (CLAUDE.md "config over code"): every predicate in config becomes an
active row; a predicate previously synced but since removed from config is deactivated, never
deleted — ``claims.predicate`` is a foreign key into this table, so old claims must keep
resolving even after a predicate falls out of use. Re-adding it to config reactivates it.
"""

from __future__ import annotations

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from scout.config import PredicatesConfig
from scout.db import audit_service
from scout.db.ledger_models import Predicate


class PredicateSyncResult(BaseModel):
    created: int
    updated: int
    deactivated: int
    reactivated: int


def sync_predicates(session: Session, config: PredicatesConfig) -> PredicateSyncResult:
    existing = {p.name: p for p in session.execute(select(Predicate)).scalars().all()}
    config_names = set(config.predicates)

    created = updated = deactivated = reactivated = 0

    for name, spec in config.predicates.items():
        spec_dict = spec.model_dump(by_alias=True, exclude_none=True)
        row = existing.get(name)
        if row is None:
            session.add(Predicate(name=name, spec=spec_dict, active=True))
            created += 1
        else:
            if row.spec != spec_dict:
                row.spec = spec_dict
                updated += 1
            if not row.active:
                row.active = True
                reactivated += 1

    for name, row in existing.items():
        if name not in config_names and row.active:
            row.active = False
            deactivated += 1

    result = PredicateSyncResult(
        created=created, updated=updated, deactivated=deactivated, reactivated=reactivated
    )
    audit_service.append(
        session,
        actor_type="run",
        actor_id=None,
        action="predicate_registry_sync",
        data=result.model_dump(),
    )
    return result
