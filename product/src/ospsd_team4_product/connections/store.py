"""The Postgres ConnectionRepository, over `provider_connections` and
`connect_requests` (migration 3 in schema.py).

Tokens are written only as AES-256-GCM ciphertext (connections/crypto.py),
each bound to `{user_id}:{provider}:{field}`, and decrypted on read. It
shares the state store's connection pool, like the sign-in store
(auth/store.py); these are the only modules besides store.py that talk to
the database (tests/test_import_boundary.py).

The refresh lock is `SELECT … FOR UPDATE` on the row, held for one
transaction, so across every instance only one caller refreshes a given
connection at a time and the others re-read what it saved.

Every query is parameterized. Failures raise StoreError, whose message never
includes a database message; a row that does not decrypt raises
DecryptionFailed, which never includes key, ciphertext or plaintext.
"""

import json
import logging
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, ClassVar, cast

import psycopg
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from ospsd_team4_product.connections.connector import (
    Provider,
    ProviderTemporarilyUnavailable,
    TokenSet,
)
from ospsd_team4_product.connections.crypto import (
    DecryptionFailed,
    TokenCipher,
    TokenField,
    associated_data,
)
from ospsd_team4_product.connections.repository import (
    REFRESH_LOCK_WAIT,
    ConnectionRecord,
    ConnectRequest,
    RowStatus,
)
from ospsd_team4_product.store import (
    UNAVAILABLE,
    StoreError,
    delete_user_approvals,
    delete_user_plans,
)

logger = logging.getLogger("ospsd_team4_product.connections")

_COLUMNS = (
    "id, user_id, provider, status, external_account_id, account_label, scopes,"
    " settings, access_ct, refresh_ct, key_version, access_expires_at,"
    " created_at, updated_at"
)


class _Codec:
    """Encrypts and decrypts one row's token columns."""

    def __init__(self, cipher: TokenCipher) -> None:
        self.cipher = cipher

    def _aad(self, user_id: uuid.UUID, provider: str, field: TokenField) -> bytes:
        return associated_data(user_id, provider, field)

    def seal(
        self, user_id: uuid.UUID, provider: str, tokens: TokenSet
    ) -> tuple[bytes, bytes | None, int]:
        """(access_ct, refresh_ct, key_version) under the current key."""
        version, access_ct = self.cipher.encrypt(
            tokens.access_token, self._aad(user_id, provider, "access")
        )
        refresh_ct = None
        if tokens.refresh_token is not None:
            _, refresh_ct = self.cipher.encrypt(
                tokens.refresh_token, self._aad(user_id, provider, "refresh")
            )
        return access_ct, refresh_ct, version

    def record(self, row: Sequence[Any], *, strict: bool = False) -> ConnectionRecord:
        """The row, decrypted.

        A row that does not decrypt (its key was lost or removed from
        TOKEN_ENCRYPTION_KEYS, or it was tampered with) is read as
        `reconnect_required` with no tokens, and a security event is logged:
        the user is asked to reconnect (409) instead of every request
        failing. Nothing is written, so restoring the key restores the row.
        `strict` (key rotation) raises DecryptionFailed instead.
        """
        (
            id_,
            user_id,
            provider,
            status,
            external_account_id,
            account_label,
            scopes,
            settings,
            access_ct,
            refresh_ct,
            key_version,
            access_expires_at,
            created_at,
            updated_at,
        ) = row
        tokens = None
        if status == "active" and access_ct is not None:
            try:
                tokens = self._tokens(
                    user_id,
                    provider,
                    key_version,
                    access_ct,
                    refresh_ct,
                    access_expires_at,
                    scopes,
                )
            except DecryptionFailed:
                if strict:
                    raise
                logger.warning(
                    json.dumps(
                        {
                            "event": "connection_undecryptable",
                            "provider": provider,
                            "user_id": str(user_id),
                            "key_version": key_version,
                        }
                    )
                )
                status = "reconnect_required"
        return ConnectionRecord(
            id=id_,
            user_id=user_id,
            provider=cast(Provider, provider),
            status=cast(RowStatus, status),
            external_account_id=external_account_id,
            account_label=account_label,
            scopes=frozenset(scopes),
            settings=dict(settings),
            tokens=tokens,
            created_at=created_at,
            updated_at=updated_at,
        )

    def _tokens(
        self,
        user_id: uuid.UUID,
        provider: str,
        key_version: int,
        access_ct: bytes,
        refresh_ct: bytes | None,
        access_expires_at: datetime,
        scopes: Sequence[str],
    ) -> TokenSet:
        return TokenSet(
            access_token=self.cipher.decrypt(
                key_version, access_ct, self._aad(user_id, provider, "access")
            ),
            refresh_token=(
                self.cipher.decrypt(
                    key_version,
                    refresh_ct,
                    self._aad(user_id, provider, "refresh"),
                )
                if refresh_ct is not None
                else None
            ),
            access_expires_at=access_expires_at,
            scopes=frozenset(scopes),
        )


def _save_tokens(
    conn: psycopg.Connection[Any],
    codec: _Codec,
    user_id: uuid.UUID,
    provider: Provider,
    tokens: TokenSet,
    now: datetime,
    connection_id: uuid.UUID | None = None,
) -> bool:
    access_ct, refresh_ct, version = codec.seal(user_id, provider, tokens)
    cursor = conn.execute(
        "UPDATE provider_connections SET status = 'active', access_ct = %s,"
        " refresh_ct = %s, key_version = %s, access_expires_at = %s,"
        " scopes = %s, updated_at = %s WHERE user_id = %s AND provider = %s"
        " AND (%s::uuid IS NULL OR (id = %s::uuid AND status = 'active'))",
        (
            access_ct,
            refresh_ct,
            version,
            tokens.access_expires_at,
            sorted(tokens.scopes),
            now,
            user_id,
            provider,
            connection_id,
            connection_id,
        ),
    )
    return cursor.rowcount == 1


def _mark_reconnect_required(
    conn: psycopg.Connection[Any],
    user_id: uuid.UUID,
    provider: Provider,
    now: datetime,
    connection_id: uuid.UUID | None = None,
) -> bool:
    cursor = conn.execute(
        "UPDATE provider_connections SET status = 'reconnect_required',"
        " access_ct = NULL, refresh_ct = NULL, key_version = NULL,"
        " access_expires_at = NULL, updated_at = %s"
        " WHERE user_id = %s AND provider = %s"
        " AND (%s::uuid IS NULL OR id = %s::uuid)",
        (now, user_id, provider, connection_id, connection_id),
    )
    return cursor.rowcount == 1


@dataclass
class _Locked:
    conn: psycopg.Connection[Any]
    codec: _Codec
    user_id: uuid.UUID
    provider: Provider
    record: ConnectionRecord | None

    def save_tokens(self, tokens: TokenSet, now: datetime) -> None:
        _save_tokens(self.conn, self.codec, self.user_id, self.provider, tokens, now)
        self.record = None  # stale now; nothing reads it after a save

    def mark_reconnect_required(self, now: datetime) -> None:
        _mark_reconnect_required(self.conn, self.user_id, self.provider, now)
        self.record = None


class PostgresConnectionRepository:
    # The refresh lock. Only the test-only unlocked variant
    # (tests/connections) overrides it, to show the race it prevents.
    _LOCK_CLAUSE: ClassVar[str] = " FOR UPDATE"

    def __init__(
        self,
        pool: ConnectionPool,
        cipher: TokenCipher,
        *,
        lock_wait: timedelta = REFRESH_LOCK_WAIT,
    ) -> None:
        self._pool = pool
        self._codec = _Codec(cipher)
        self._lock_wait_ms = int(lock_wait.total_seconds() * 1000)

    @contextmanager
    def _transaction(self) -> Iterator[psycopg.Connection[Any]]:
        try:
            with self._pool.connection() as conn:
                yield conn
        except psycopg.Error as exc:
            raise StoreError(UNAVAILABLE, cause=type(exc).__name__) from None

    def get(self, user_id: uuid.UUID, provider: Provider) -> ConnectionRecord | None:
        with self._transaction() as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM provider_connections"
                " WHERE user_id = %s AND provider = %s",
                (user_id, provider),
            ).fetchone()
        return None if row is None else self._codec.record(row)

    def upsert(self, record: ConnectionRecord, *, delete_plans: bool = False) -> None:
        if record.tokens is None:
            raise ValueError("a new connection needs tokens")
        access_ct, refresh_ct, version = self._codec.seal(
            record.user_id, record.provider, record.tokens
        )
        with self._transaction() as conn:
            conn.execute(
                f"INSERT INTO provider_connections ({_COLUMNS})"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (user_id, provider) DO UPDATE SET"
                " id = EXCLUDED.id, status = EXCLUDED.status,"
                " external_account_id = EXCLUDED.external_account_id,"
                " account_label = EXCLUDED.account_label,"
                " scopes = EXCLUDED.scopes, settings = EXCLUDED.settings,"
                " access_ct = EXCLUDED.access_ct, refresh_ct = EXCLUDED.refresh_ct,"
                " key_version = EXCLUDED.key_version,"
                " access_expires_at = EXCLUDED.access_expires_at,"
                " created_at = EXCLUDED.created_at, updated_at = EXCLUDED.updated_at",
                (
                    record.id,
                    record.user_id,
                    record.provider,
                    record.status,
                    record.external_account_id,
                    record.account_label,
                    sorted(record.scopes),
                    Jsonb(dict(record.settings)),
                    access_ct,
                    refresh_ct,
                    version,
                    record.tokens.access_expires_at,
                    record.created_at,
                    record.updated_at,
                ),
            )
            if delete_plans:
                delete_user_plans(conn, record.user_id)

    def save_tokens(
        self,
        user_id: uuid.UUID,
        provider: Provider,
        tokens: TokenSet,
        now: datetime,
        *,
        connection_id: uuid.UUID | None = None,
    ) -> bool:
        with self._transaction() as conn:
            return _save_tokens(
                conn, self._codec, user_id, provider, tokens, now, connection_id
            )

    def mark_reconnect_required(
        self,
        user_id: uuid.UUID,
        provider: Provider,
        now: datetime,
        *,
        connection_id: uuid.UUID | None = None,
    ) -> bool:
        with self._transaction() as conn:
            return _mark_reconnect_required(conn, user_id, provider, now, connection_id)

    def update_settings(
        self,
        user_id: uuid.UUID,
        provider: Provider,
        connection_id: uuid.UUID,
        settings: Mapping[str, object],
        now: datetime,
    ) -> ConnectionRecord | None:
        with self._transaction() as conn:
            row = conn.execute(
                "UPDATE provider_connections SET settings = %s, updated_at = %s"
                " WHERE user_id = %s AND provider = %s AND id = %s"
                f" RETURNING {_COLUMNS}",
                (Jsonb(dict(settings)), now, user_id, provider, connection_id),
            ).fetchone()
        return None if row is None else self._codec.record(row)

    @contextmanager
    def lock_for_refresh(
        self, user_id: uuid.UUID, provider: Provider
    ) -> Iterator[_Locked]:
        with self._transaction() as conn:
            # Waiting holds this pooled connection, so the wait is bounded:
            # past it the caller gets a retryable error, not a long stall.
            conn.execute(
                "SELECT set_config('lock_timeout', %s, true)",
                (f"{self._lock_wait_ms}ms",),
            )
            try:
                row = conn.execute(
                    f"SELECT {_COLUMNS} FROM provider_connections"
                    f" WHERE user_id = %s AND provider = %s{self._LOCK_CLAUSE}",
                    (user_id, provider),
                ).fetchone()
            except psycopg.errors.LockNotAvailable:
                raise ProviderTemporarilyUnavailable(
                    provider, "another request is refreshing this connection"
                ) from None
            record = None if row is None else self._codec.record(row)
            yield _Locked(conn, self._codec, user_id, provider, record)

    def delete(
        self, user_id: uuid.UUID, provider: Provider, *, delete_plans: bool = False
    ) -> ConnectionRecord | None:
        # One transaction: the connection and the plans go together or not at
        # all, so a failure leaves the connection for a retry to finish.
        with self._transaction() as conn:
            row = conn.execute(
                "DELETE FROM provider_connections"
                f" WHERE user_id = %s AND provider = %s RETURNING {_COLUMNS}",
                (user_id, provider),
            ).fetchone()
            if row is not None:
                # Any disconnect cancels the user's pending approvals (#116),
                # whether or not it deletes the plans.
                delete_user_approvals(conn, user_id)
                if delete_plans:
                    delete_user_plans(conn, user_id)
        return None if row is None else self._codec.record(row)

    def create_connect_request(self, request: ConnectRequest, now: datetime) -> None:
        with self._transaction() as conn:
            conn.execute("DELETE FROM connect_requests WHERE expires_at <= %s", (now,))
            conn.execute(
                "INSERT INTO connect_requests (state_hash, user_id, session_id,"
                " provider, pkce_verifier, expires_at)"
                " VALUES (%s, %s, %s, %s, %s, %s)",
                (
                    request.state_hash,
                    request.user_id,
                    request.session_id,
                    request.provider,
                    request.pkce_verifier,
                    request.expires_at,
                ),
            )

    def consume_connect_request(self, state_hash: bytes) -> ConnectRequest | None:
        with self._transaction() as conn:
            row = conn.execute(
                "DELETE FROM connect_requests WHERE state_hash = %s"
                " RETURNING state_hash, user_id, session_id, provider,"
                " pkce_verifier, expires_at",
                (state_hash,),
            ).fetchone()
        if row is None:
            return None
        return ConnectRequest(
            state_hash=bytes(row[0]),
            user_id=row[1],
            session_id=row[2],
            provider=cast(Provider, row[3]),
            pkce_verifier=row[4],
            expires_at=row[5],
        )

    def rotate_keys(self) -> int:
        """Re-encrypt every row not under the current key; returns how many.

        Each row is re-read under its lock, so a refresh running meanwhile
        is never overwritten with older tokens.
        """
        current = self._codec.cipher.current_version
        rotated = 0
        with self._transaction() as conn:
            keys = conn.execute(
                "SELECT user_id, provider FROM provider_connections"
                " WHERE key_version IS NOT NULL AND key_version <> %s",
                (current,),
            ).fetchall()
        for user_id, provider in keys:
            with self._transaction() as conn:
                row = conn.execute(
                    f"SELECT {_COLUMNS} FROM provider_connections"
                    " WHERE user_id = %s AND provider = %s FOR UPDATE",
                    (user_id, provider),
                ).fetchone()
                if row is None:
                    continue
                record = self._codec.record(row, strict=True)
                if record.tokens is None or row[10] == current:
                    continue
                _save_tokens(
                    conn,
                    self._codec,
                    user_id,
                    record.provider,
                    record.tokens,
                    record.updated_at,
                )
                rotated += 1
        return rotated
