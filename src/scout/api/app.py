"""FastAPI application factory.

Config is validated here, at app construction time, not lazily on first request — so an
invalid config (or a missing crypto key) fails loudly before the server ever binds a port
(spec §0.4: "Startup MUST fail loudly on invalid config").
"""

from __future__ import annotations

from fastapi import FastAPI

from scout.api.routes.auth import router as auth_router
from scout.config import load_config
from scout.db import base as db_base
from scout.ledger.predicates import sync_predicates
from scout.ledger.seed import seed_internal_entities
from scout.security.crypto import load_key_from_env


def create_app() -> FastAPI:
    config = load_config()  # raises ConfigError and aborts if anything is invalid
    crypto_key = load_key_from_env()  # raises CryptoConfigError if unset/malformed

    # Spec §8.2/§19: the predicate registry is "synced from config/predicates.yaml at
    # startup" — config is authoritative, every predicate becomes an active DB row.
    with db_base.service_session() as session:
        sync_predicates(session, config.predicates)
        # Spec §8.4: "Bannerman, its principals and its consultant are is_internal entities."
        seed_internal_entities(session)

    app = FastAPI(title="Bannerman SCOUT")
    app.state.config = config
    app.state.crypto_key = crypto_key

    app.include_router(auth_router)

    return app
