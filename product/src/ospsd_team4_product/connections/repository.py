"""Where provider connections are kept: one row per (user, provider).

`ConnectionRepository` is what `ConnectionService` reads and writes. Part 1
has only the in-memory implementation (`fakes/connection_repository.py`),
which holds tokens unencrypted in process memory.

TODO(#111 part 2): a Postgres repository over `provider_connections`
(migration 3 in schema.py) that stores tokens only as AES-256-GCM ciphertext
(`access_ct`, `refresh_ct`, `key_version`; associated data
`{user_id}:{provider}:{field}`), and a `lock_for_refresh` that does
`SELECT … FOR UPDATE` and re-reads the row. Only store.py talks to the
database (tests/test_import_boundary.py), so it belongs there.
"""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol

from ospsd_team4_product.connections.connector import Provider, TokenSet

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


class ConnectionRepository(Protocol):
    def get(self, user_id: uuid.UUID, provider: Provider) -> ConnectionRecord | None:
        """The user's connection to `provider`, or None."""
        ...

    def upsert(self, record: ConnectionRecord) -> None:
        """Insert or replace the user's connection to `record.provider`."""
        ...

    def save_tokens(
        self, user_id: uuid.UUID, provider: Provider, tokens: TokenSet, now: datetime
    ) -> bool:
        """Replace the tokens of an existing connection (status `active`).
        Returns False, changing nothing, if there is no connection."""
        ...

    def mark_reconnect_required(
        self, user_id: uuid.UUID, provider: Provider, now: datetime
    ) -> None:
        """Set status `reconnect_required` and drop the tokens."""
        ...
