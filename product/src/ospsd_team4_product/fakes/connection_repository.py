"""In-memory ConnectionRepository, for tests and one process only.

Selected with `STATE_DB_URL=memory://`. Tokens are held unencrypted, in
process memory only, and are lost on restart; the Postgres repository
(connections/store.py) stores them encrypted. The refresh lock is a lock
per (user, provider) within this process.
"""

import threading
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from ospsd_team4_product.connections.connector import (
    Provider,
    ProviderTemporarilyUnavailable,
    TokenSet,
)
from ospsd_team4_product.connections.repository import (
    REFRESH_LOCK_WAIT,
    ConnectionRecord,
    ConnectRequest,
)


@dataclass
class _Locked:
    repository: InMemoryConnectionRepository
    user_id: uuid.UUID
    provider: Provider

    @property
    def record(self) -> ConnectionRecord | None:
        return self.repository.get(self.user_id, self.provider)

    def save_tokens(self, tokens: TokenSet, now: datetime) -> None:
        self.repository.save_tokens(self.user_id, self.provider, tokens, now)

    def mark_reconnect_required(self, now: datetime) -> None:
        self.repository.mark_reconnect_required(self.user_id, self.provider, now)


class InMemoryConnectionRepository:
    def __init__(
        self,
        delete_plans: Callable[[uuid.UUID], None] | None = None,
        *,
        lock_wait: timedelta = REFRESH_LOCK_WAIT,
        delete_approvals: Callable[[uuid.UUID], None] | None = None,
    ) -> None:
        """`delete_plans` and `delete_approvals`: the in-memory state store's,
        for `delete`."""
        self._delete_plans = delete_plans
        self._delete_approvals = delete_approvals
        self._lock_wait = lock_wait.total_seconds()
        self._rows: dict[tuple[uuid.UUID, Provider], ConnectionRecord] = {}
        self._requests: dict[bytes, ConnectRequest] = {}
        self._lock = threading.Lock()
        self._row_locks: dict[tuple[uuid.UUID, Provider], threading.Lock] = {}

    def get(self, user_id: uuid.UUID, provider: Provider) -> ConnectionRecord | None:
        with self._lock:
            return self._rows.get((user_id, provider))

    def upsert(self, record: ConnectionRecord, *, delete_plans: bool = False) -> None:
        with self._lock:
            if delete_plans and self._delete_plans is not None:
                self._delete_plans(record.user_id)  # first, as in delete
            self._rows[(record.user_id, record.provider)] = record

    def save_tokens(
        self,
        user_id: uuid.UUID,
        provider: Provider,
        tokens: TokenSet,
        now: datetime,
        *,
        connection_id: uuid.UUID | None = None,
    ) -> bool:
        with self._lock:
            row = self._rows.get((user_id, provider))
            if row is None or (
                connection_id is not None
                and (row.id != connection_id or row.status != "active")
            ):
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
        self,
        user_id: uuid.UUID,
        provider: Provider,
        now: datetime,
        *,
        connection_id: uuid.UUID | None = None,
    ) -> bool:
        with self._lock:
            row = self._rows.get((user_id, provider))
            if row is None or (connection_id is not None and row.id != connection_id):
                return False
            self._rows[(user_id, provider)] = replace(
                row, status="reconnect_required", tokens=None, updated_at=now
            )
            return True

    def update_settings(
        self,
        user_id: uuid.UUID,
        provider: Provider,
        connection_id: uuid.UUID,
        settings: Mapping[str, object],
        now: datetime,
    ) -> ConnectionRecord | None:
        with self._lock:
            row = self._rows.get((user_id, provider))
            if row is None or row.id != connection_id:
                return None
            updated = replace(row, settings=dict(settings), updated_at=now)
            self._rows[(user_id, provider)] = updated
            return updated

    @contextmanager
    def lock_for_refresh(
        self, user_id: uuid.UUID, provider: Provider
    ) -> Iterator[_Locked]:
        with self._lock:
            row_lock = self._row_locks.setdefault((user_id, provider), threading.Lock())
        if not row_lock.acquire(timeout=self._lock_wait):
            raise ProviderTemporarilyUnavailable(
                provider, "another request is refreshing this connection"
            )
        try:
            # Changes go straight to the rows; on an exception there are none
            # to discard, because the service only writes after it succeeds.
            yield _Locked(self, user_id, provider)
        finally:
            row_lock.release()

    def delete(
        self, user_id: uuid.UUID, provider: Provider, *, delete_plans: bool = False
    ) -> ConnectionRecord | None:
        with self._lock:
            if (user_id, provider) not in self._rows:
                return None
            # First: if one fails, the connection stays for a retry, as
            # the Postgres transaction rolls back.
            if self._delete_approvals is not None:
                self._delete_approvals(user_id)
            if delete_plans and self._delete_plans is not None:
                self._delete_plans(user_id)
            return self._rows.pop((user_id, provider))

    def create_connect_request(self, request: ConnectRequest, now: datetime) -> None:
        with self._lock:
            for state_hash in [
                h for h, r in self._requests.items() if r.expires_at <= now
            ]:
                del self._requests[state_hash]
            self._requests[request.state_hash] = request

    def consume_connect_request(self, state_hash: bytes) -> ConnectRequest | None:
        with self._lock:
            return self._requests.pop(state_hash, None)

    def requests(self) -> list[ConnectRequest]:
        """Test helper: every pending connect."""
        with self._lock:
            return list(self._requests.values())
