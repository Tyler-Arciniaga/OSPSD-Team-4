"""In-memory ConnectionRepository, for tests and one process only.

TODO(#111 part 2): tokens are held unencrypted here, in process memory only.
The Postgres repository stores them encrypted (connections/repository.py).
"""

import threading
import uuid
from dataclasses import replace
from datetime import datetime

from ospsd_team4_product.connections.connector import Provider, TokenSet
from ospsd_team4_product.connections.repository import ConnectionRecord


class InMemoryConnectionRepository:
    def __init__(self) -> None:
        self._rows: dict[tuple[uuid.UUID, Provider], ConnectionRecord] = {}
        self._lock = threading.Lock()

    def get(self, user_id: uuid.UUID, provider: Provider) -> ConnectionRecord | None:
        with self._lock:
            return self._rows.get((user_id, provider))

    def upsert(self, record: ConnectionRecord) -> None:
        with self._lock:
            self._rows[(record.user_id, record.provider)] = record

    def save_tokens(
        self, user_id: uuid.UUID, provider: Provider, tokens: TokenSet, now: datetime
    ) -> bool:
        with self._lock:
            row = self._rows.get((user_id, provider))
            if row is None:
                return False
            self._rows[(user_id, provider)] = replace(
                row,
                status="active",
                tokens=tokens,
                scopes=tokens.scopes,
                updated_at=now,
            )
            return True

    def mark_reconnect_required(
        self, user_id: uuid.UUID, provider: Provider, now: datetime
    ) -> None:
        with self._lock:
            row = self._rows.get((user_id, provider))
            if row is not None:
                self._rows[(user_id, provider)] = replace(
                    row, status="reconnect_required", tokens=None, updated_at=now
                )
