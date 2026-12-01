"""Build the state store, the sign-in store and the connection repository
from configuration, once, at startup.

No provider is built here, or anywhere at startup (#111): every operation
gets the calling user's own providers per request, from
`ConnectionService.providers_for` (connections/service.py), and each
provider's connector is chosen by its *_CONNECTOR import path
(connections/connector.py `load_connectors`).

A state database that cannot be reached stops startup with a ConfigError
naming the variable, never repeating the database's message.
"""

import importlib
from typing import cast

from ospsd_team4_product.auth.store import AuthStore, PostgresAuthStore
from ospsd_team4_product.config import (
    MEMORY_STORE_URL,
    STATE_DB_URL,
    ConfigError,
    ProductConfig,
)
from ospsd_team4_product.connections.crypto import TokenCipher
from ospsd_team4_product.connections.repository import ConnectionRepository
from ospsd_team4_product.connections.store import PostgresConnectionRepository
from ospsd_team4_product.ratelimit import RateCounter
from ospsd_team4_product.store import (
    PostgresRateCounter,
    PostgresStateStore,
    StateStore,
    StoreError,
)


def build_store(config: ProductConfig) -> StateStore:
    """Connect to the state database (creating its tables), or the in-memory
    store for MEMORY_STORE_URL. Raises ConfigError if it cannot be reached."""
    if config.state_db_url == MEMORY_STORE_URL:
        # Imported by name, like a connector, so only configuration selects a fake.
        fakes = importlib.import_module("ospsd_team4_product.fakes")
        return cast(StateStore, fakes.InMemoryStateStore())
    try:
        return PostgresStateStore.connect(config.state_db_url)
    except StoreError:
        raise ConfigError(
            f"Cannot connect to state database; check {STATE_DB_URL}"
        ) from None


def _postgres(store: StateStore) -> PostgresStateStore:
    if not isinstance(store, PostgresStateStore):
        raise TypeError("a Postgres STATE_DB_URL builds a PostgresStateStore")
    return store


def build_auth_store(config: ProductConfig, store: StateStore) -> AuthStore:
    """The sign-in store: in the state database, sharing `store`'s connection
    pool, or in memory for MEMORY_STORE_URL, where `store` then asks it for
    each plan owner's display name (Postgres joins `users` instead)."""
    if config.state_db_url == MEMORY_STORE_URL:
        fakes = importlib.import_module("ospsd_team4_product.fakes")
        auth_store = fakes.InMemoryAuthStore()
        store.display_names = auth_store.display_name  # type: ignore[attr-defined]
        # Postgres joins `sessions` to drop a signed-out session's approvals
        # and deletes them when it revokes it.
        store.session_active = auth_store.session_active  # type: ignore[attr-defined]
        auth_store.delete_approvals = lambda user_id, session_id: (
            store.delete_approvals(user_id, session_id=session_id)
        )
        return cast(AuthStore, auth_store)
    return PostgresAuthStore(_postgres(store).pool)


def build_connection_repository(
    config: ProductConfig, store: StateStore, cipher: TokenCipher
) -> ConnectionRepository:
    """Provider connections: encrypted in the state database, sharing
    `store`'s pool, or in memory (unencrypted, one process) for
    MEMORY_STORE_URL."""
    if config.state_db_url == MEMORY_STORE_URL:
        fakes = importlib.import_module("ospsd_team4_product.fakes")
        return cast(
            ConnectionRepository,
            fakes.InMemoryConnectionRepository(
                delete_plans=store.delete_plans,
                delete_approvals=store.delete_approvals,
            ),
        )
    return PostgresConnectionRepository(_postgres(store).pool, cipher)


def build_rate_counter(config: ProductConfig, store: StateStore) -> RateCounter:
    """The rate-limit counter: `rate_limits` in the state database, on
    `store`'s pool, or in memory for MEMORY_STORE_URL (one process only)."""
    if config.state_db_url == MEMORY_STORE_URL:
        fakes = importlib.import_module("ospsd_team4_product.fakes")
        return cast(RateCounter, fakes.InMemoryRateCounter())
    return PostgresRateCounter(_postgres(store).pool)
