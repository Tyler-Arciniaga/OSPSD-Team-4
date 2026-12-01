"""Where provider connections and pending connects are kept.

`ConnectionRepository` is what `ConnectionService` and the connect flow read
and write. There are two implementations:

- `connections/store.py` `PostgresConnectionRepository`, over
  `provider_connections` and `connect_requests` (schema.py). It
  stores tokens only as AES-256-GCM ciphertext (connections/crypto.py).
- `fakes/connection_repository.py` `InMemoryConnectionRepository`, for tests
  and one process only, holding tokens in process memory.

Both follow the same rules (tests/connections runs the repository tests on
both).
"""

import uuid
from collections.abc import Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal, Protocol

from ospsd_team4_product.connections.connector import Provider, TokenSet

# How long `lock_for_refresh` waits for another caller's refresh of the
# same connection before giving up with ProviderTemporarilyUnavailable
# (a retryable `provider_error`). Longer than a refresh may take
# (connector.REFRESH_TIMEOUT), so a waiter normally gets the other caller's
# new tokens; it bounds how long a waiter holds a database connection.
REFRESH_LOCK_WAIT = timedelta(seconds=4)

# The `status` column. `reconnect_required` rows hold no tokens.
RowStatus = Literal["active", "reconnect_required"]


@dataclass(frozen=True)
class ConnectionRecord:
    """One user's connection to one provider, tokens decrypted."""

    id: uuid.UUID  # new on every connect
    user_id: uuid.UUID
    provider: Provider
    status: RowStatus
    external_account_id: str
    account_label: str
    scopes: frozenset[str]
    settings: Mapping[str, object]
    # None once status is reconnect_required.
    tokens: TokenSet | None = field(repr=False)
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class ConnectRequest:
    """A connect in progress, found by `sha256(state)` and consumed once."""

    state_hash: bytes
    user_id: uuid.UUID
    session_id: uuid.UUID
    provider: Provider
    pkce_verifier: str = field(repr=False)
    expires_at: datetime


class LockedConnection(Protocol):
    """A connection row held under the refresh lock (`SELECT … FOR UPDATE`
    in Postgres) until the `lock_for_refresh` block ends, when every change
    made through it is committed together."""

    @property
    def record(self) -> ConnectionRecord | None:
        """The row as read under the lock: another instance may have
        refreshed it since it was last read."""
        ...

    def save_tokens(self, tokens: TokenSet, now: datetime) -> None: ...

    def mark_reconnect_required(self, now: datetime) -> None: ...


class ConnectionRepository(Protocol):
    def get(self, user_id: uuid.UUID, provider: Provider) -> ConnectionRecord | None:
        """The user's connection to `provider`, or None."""
        ...

    def upsert(self, record: ConnectionRecord, *, delete_plans: bool = False) -> None:
        """Insert or replace the user's connection to `record.provider`. With
        `delete_plans` (another account replaces the old one), the user's
        saved plans are deleted with it, atomically."""
        ...

    def save_tokens(
        self,
        user_id: uuid.UUID,
        provider: Provider,
        tokens: TokenSet,
        now: datetime,
        *,
        connection_id: uuid.UUID | None = None,
    ) -> bool:
        """Replace the tokens of an existing connection (status `active`).
        Returns False, changing nothing, if there is no connection, or, with
        `connection_id`, if the current connection's `id` is another one
        (it was replaced since). The check is part of the same write."""
        ...

    def mark_reconnect_required(
        self,
        user_id: uuid.UUID,
        provider: Provider,
        now: datetime,
        *,
        connection_id: uuid.UUID | None = None,
    ) -> bool:
        """Set status `reconnect_required` and drop the tokens. Returns
        whether a connection was changed: with `connection_id`, only the
        connection with that `id` is."""
        ...

    def update_settings(
        self,
        user_id: uuid.UUID,
        provider: Provider,
        connection_id: uuid.UUID,
        settings: Mapping[str, object],
        now: datetime,
    ) -> ConnectionRecord | None:
        """Replace the settings of the connection `connection_id` (the one
        the caller read, so a reconnect since changes nothing) and return it,
        or None if there is no such connection."""
        ...

    def lock_for_refresh(
        self, user_id: uuid.UUID, provider: Provider
    ) -> AbstractContextManager[LockedConnection]:
        """Lock the row so that, across every instance, only one caller at a
        time can refresh it. An exception inside the block discards every
        change made through the lock. Raises ProviderTemporarilyUnavailable
        if another caller holds the lock for longer than REFRESH_LOCK_WAIT."""
        ...

    def delete(
        self, user_id: uuid.UUID, provider: Provider, *, delete_plans: bool = False
    ) -> ConnectionRecord | None:
        """Delete the user's connection, returning it (with its tokens, for
        revoking at the provider), or None if there was none. With
        `delete_plans`, the user's saved plans are deleted with it, atomically:
        on a failure neither is deleted. Deleting any connection also deletes
        the user's pending approvals (#116), in the same transaction."""
        ...

    def create_connect_request(self, request: ConnectRequest, now: datetime) -> None:
        """Save a pending connect, deleting any that have expired."""
        ...

    def consume_connect_request(self, state_hash: bytes) -> ConnectRequest | None:
        """Delete and return the pending connect (expired or not), if any."""
        ...
