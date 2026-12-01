"""Persistence for sign-in: users, sessions, pending sign-ins and login codes.

`AuthStore` is what the auth service uses. `PostgresAuthStore` shares the
state store's connection pool and tables live in the same database
(schema.py). `ospsd_team4_product.fakes.InMemoryAuthStore` follows the same
rules in one process (tests/auth runs every test on both).

Every query is parameterized. Every method that consumes something (a
pending sign-in, a login code, a refresh token) does so in one transaction
with the row locked, so two instances can never both consume it.

`now` is always passed in: expiry is decided by the service's clock alone.
Failures raise StoreError, whose message never includes a database message.
"""

import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, Protocol

import psycopg
from psycopg import sql
from psycopg_pool import ConnectionPool

from ospsd_team4_product.auth.models import (
    Account,
    AuthRequest,
    CurrentUser,
    LoginCode,
    NewSession,
    ReuseDetected,
    Rotation,
    SessionInfo,
    User,
)
from ospsd_team4_product.schema import USER_DATA_TABLES
from ospsd_team4_product.store import UNAVAILABLE, StoreError, delete_user_approvals


class AuthStore(Protocol):
    def create_auth_request(self, request: AuthRequest, now: datetime) -> None:
        """Save a pending sign-in, deleting any that have expired."""
        ...

    def consume_auth_request(self, state_hash: bytes) -> AuthRequest | None:
        """Delete and return the pending sign-in (expired or not), if any."""
        ...

    def upsert_user(self, clerk_user_id: str, display_name: str) -> User:
        """The user with this Clerk ID, created with `display_name` if new.

        An existing user's display name is kept.
        """
        ...

    def create_login_code(self, code: LoginCode) -> None: ...

    def exchange_login_code(
        self,
        code_hash: bytes,
        now: datetime,
        accept: Callable[[LoginCode], bool],
        session: NewSession,
    ) -> User | None:
        """Mark the code used and, if it was unused, unexpired and `accept`s
        it, create `session` for its user and return the user.

        A code that was already used returns None and revokes the session its
        first use created.
        """
        ...

    def rotate_refresh(
        self,
        refresh_hash: bytes,
        now: datetime,
        rotation: Rotation,
        *,
        sliding: timedelta,
        absolute: timedelta,
    ) -> SessionInfo | ReuseDetected | None:
        """Replace the session's tokens if `refresh_hash` is its current
        refresh token and the session is live; None otherwise.

        If `refresh_hash` is the token the last rotation replaced, the
        session is revoked (reuse detection) and ReuseDetected returned.
        """
        ...

    def find_refresh_session(self, refresh_hash: bytes) -> uuid.UUID | None:
        """The session whose current or replaced refresh token this is, if
        any (revoked or not). A read only: the rate limit's key (#117)."""
        ...

    def authenticate(
        self, access_hash: bytes, now: datetime, *, touch_before: datetime
    ) -> CurrentUser | None:
        """The session's user, if the access token is current (or replaced
        by a refresh but not yet expired) and the session is not revoked.
        Sets `last_used_at` to `now` if it is older than `touch_before`."""
        ...

    def find_session(self, access_hash: bytes) -> tuple[uuid.UUID, uuid.UUID] | None:
        """(session ID, user ID) for an access token, expired or revoked."""
        ...

    def session_active(self, session_id: uuid.UUID) -> bool:
        """Whether the session exists and has not been revoked (signed out).
        The connect callback checks it for the session that started the
        connect (#111)."""
        ...

    def revoke_session(self, session_id: uuid.UUID, now: datetime) -> None: ...

    def revoke_user_sessions(self, user_id: uuid.UUID, now: datetime) -> None: ...

    def delete_dead_rows(self, now: datetime, *, before: datetime) -> None:
        """Delete sessions that ended (revoked, or both tokens expired) at or
        before `before`, and login codes that expired at or before `now`
        without a session to guard (unused, rejected, or whose session was
        deleted). A login code of a live session is kept, so using it again
        still revokes that session."""
        ...

    # Account management (#110)

    def get_account(self, user_id: uuid.UUID) -> Account | None: ...

    def set_display_name(self, user_id: uuid.UUID, display_name: str) -> Account | None:
        """Store the new name; None if the user no longer exists."""
        ...

    def delete_user(self, user_id: uuid.UUID) -> str | None:
        """Delete every row of the user in every table of USER_DATA_TABLES,
        then the `users` row, in one transaction. Returns the user's Clerk
        user ID, or None if there was no such user."""
        ...


def _delete_session_approvals(
    conn: psycopg.Connection[Any], session_id: uuid.UUID
) -> None:
    """Sessions are revoked, not deleted, so their approvals (#116) are
    deleted here, in the revoking transaction."""
    conn.execute("DELETE FROM pending_approvals WHERE session_id = %s", (session_id,))


class PostgresAuthStore:
    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    @contextmanager
    def _transaction(self) -> Iterator[psycopg.Connection[Any]]:
        try:
            with self._pool.connection() as conn:
                yield conn
        except psycopg.Error as exc:
            raise StoreError(UNAVAILABLE, cause=type(exc).__name__) from None

    def create_auth_request(self, request: AuthRequest, now: datetime) -> None:
        with self._transaction() as conn:
            conn.execute("DELETE FROM auth_requests WHERE expires_at <= %s", (now,))
            conn.execute(
                "INSERT INTO auth_requests (state_hash, nonce_hash, verifier_c,"
                " challenge_t, state_t, redirect_uri, created_at, expires_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    request.state_hash,
                    request.nonce_hash,
                    request.verifier_c,
                    request.challenge_t,
                    request.state_t,
                    request.redirect_uri,
                    request.created_at,
                    request.expires_at,
                ),
            )

    def consume_auth_request(self, state_hash: bytes) -> AuthRequest | None:
        with self._transaction() as conn:
            row = conn.execute(
                "DELETE FROM auth_requests WHERE state_hash = %s"
                " RETURNING state_hash, nonce_hash, verifier_c, challenge_t,"
                " state_t, redirect_uri, created_at, expires_at",
                (state_hash,),
            ).fetchone()
        return None if row is None else AuthRequest(*row)

    def upsert_user(self, clerk_user_id: str, display_name: str) -> User:
        with self._transaction() as conn:
            # The no-op update makes RETURNING report an existing row too.
            row = conn.execute(
                "INSERT INTO users (id, clerk_user_id, display_name)"
                " VALUES (%s, %s, %s) ON CONFLICT (clerk_user_id)"
                " DO UPDATE SET clerk_user_id = EXCLUDED.clerk_user_id"
                " RETURNING id, display_name",
                (uuid.uuid4(), clerk_user_id, display_name),
            ).fetchone()
        assert row is not None
        return User(id=row[0], display_name=row[1])

    def create_login_code(self, code: LoginCode) -> None:
        with self._transaction() as conn:
            conn.execute(
                "INSERT INTO login_codes (code_hash, user_id, challenge_t,"
                " redirect_uri, created_at, expires_at)"
                " VALUES (%s, %s, %s, %s, %s, %s)",
                (
                    code.code_hash,
                    code.user_id,
                    code.challenge_t,
                    code.redirect_uri,
                    code.created_at,
                    code.expires_at,
                ),
            )

    def exchange_login_code(
        self,
        code_hash: bytes,
        now: datetime,
        accept: Callable[[LoginCode], bool],
        session: NewSession,
    ) -> User | None:
        with self._transaction() as conn:
            row = conn.execute(
                "UPDATE login_codes SET used_at = %s"
                " WHERE code_hash = %s AND used_at IS NULL"
                " RETURNING code_hash, user_id, challenge_t, redirect_uri,"
                " created_at, expires_at",
                (now, code_hash),
            ).fetchone()
            if row is None:
                # Used before (or unknown). The row lock waits for a first use
                # still in progress, so its session is found and revoked.
                reused = conn.execute(
                    "SELECT session_id FROM login_codes WHERE code_hash = %s"
                    " FOR UPDATE",
                    (code_hash,),
                ).fetchone()
                if reused is not None and reused[0] is not None:
                    conn.execute(
                        "UPDATE sessions SET revoked_at = %s"
                        " WHERE id = %s AND revoked_at IS NULL",
                        (now, reused[0]),
                    )
                    _delete_session_approvals(conn, reused[0])
                return None
            code = LoginCode(*row)
            if code.expires_at <= now or not accept(code):
                return None
            user_row = conn.execute(
                "SELECT id, display_name FROM users WHERE id = %s", (code.user_id,)
            ).fetchone()
            if user_row is None:
                return None
            conn.execute(
                "INSERT INTO sessions (id, user_id, access_hash, access_expires_at,"
                " refresh_hash, refresh_expires_at, authenticated_at, created_at,"
                " last_used_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    session.id,
                    code.user_id,
                    session.access_hash,
                    session.access_expires_at,
                    session.refresh_hash,
                    session.refresh_expires_at,
                    code.created_at,
                    session.created_at,
                    session.created_at,
                ),
            )
            conn.execute(
                "UPDATE login_codes SET session_id = %s WHERE code_hash = %s",
                (session.id, code_hash),
            )
        return User(id=user_row[0], display_name=user_row[1])

    def rotate_refresh(
        self,
        refresh_hash: bytes,
        now: datetime,
        rotation: Rotation,
        *,
        sliding: timedelta,
        absolute: timedelta,
    ) -> SessionInfo | ReuseDetected | None:
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT id, user_id, refresh_hash, refresh_expires_at, created_at,"
                " revoked_at FROM sessions"
                " WHERE refresh_hash = %s OR previous_refresh_hash = %s FOR UPDATE",
                (refresh_hash, refresh_hash),
            ).fetchone()
            if row is None:
                return None
            session_id, user_id, current, refresh_expires, created, revoked = row
            if revoked is not None:
                return None
            if bytes(current) != refresh_hash:
                conn.execute(
                    "UPDATE sessions SET revoked_at = %s WHERE id = %s",
                    (now, session_id),
                )
                _delete_session_approvals(conn, session_id)
                return ReuseDetected(session_id=session_id, user_id=user_id)
            if refresh_expires <= now or created + absolute <= now:
                return None
            new_refresh_expires = min(now + sliding, created + absolute)
            conn.execute(
                "UPDATE sessions SET"
                " previous_access_hash = access_hash,"
                " previous_access_expires_at = access_expires_at,"
                " access_hash = %s, access_expires_at = %s,"
                " previous_refresh_hash = refresh_hash,"
                " refresh_hash = %s, refresh_expires_at = %s, last_used_at = %s"
                " WHERE id = %s",
                (
                    rotation.access_hash,
                    rotation.access_expires_at,
                    rotation.refresh_hash,
                    new_refresh_expires,
                    now,
                    session_id,
                ),
            )
            user_row = conn.execute(
                "SELECT id, display_name FROM users WHERE id = %s", (user_id,)
            ).fetchone()
        assert user_row is not None  # sessions are deleted with their user
        return SessionInfo(
            id=session_id,
            user=User(id=user_row[0], display_name=user_row[1]),
            created_at=created,
            refresh_expires_at=new_refresh_expires,
        )

    def authenticate(
        self, access_hash: bytes, now: datetime, *, touch_before: datetime
    ) -> CurrentUser | None:
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT s.id, s.authenticated_at, s.last_used_at, u.id,"
                " u.display_name FROM sessions s JOIN users u ON u.id = s.user_id"
                " WHERE s.revoked_at IS NULL AND ("
                " (s.access_hash = %s AND s.access_expires_at > %s) OR"
                " (s.previous_access_hash = %s AND s.previous_access_expires_at > %s))",
                (access_hash, now, access_hash, now),
            ).fetchone()
            if row is None:
                return None
            session_id, authenticated_at, last_used_at, user_id, display_name = row
            if last_used_at < touch_before:
                conn.execute(
                    "UPDATE sessions SET last_used_at = %s"
                    " WHERE id = %s AND last_used_at < %s",
                    (now, session_id, touch_before),
                )
        return CurrentUser(
            id=user_id,
            display_name=display_name,
            session_id=session_id,
            authenticated_at=authenticated_at,
        )

    def find_refresh_session(self, refresh_hash: bytes) -> uuid.UUID | None:
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT id FROM sessions"
                " WHERE refresh_hash = %s OR previous_refresh_hash = %s",
                (refresh_hash, refresh_hash),
            ).fetchone()
        return None if row is None else row[0]

    def find_session(self, access_hash: bytes) -> tuple[uuid.UUID, uuid.UUID] | None:
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT id, user_id FROM sessions"
                " WHERE access_hash = %s OR previous_access_hash = %s",
                (access_hash, access_hash),
            ).fetchone()
        return None if row is None else (row[0], row[1])

    def session_active(self, session_id: uuid.UUID) -> bool:
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT 1 FROM sessions WHERE id = %s AND revoked_at IS NULL",
                (session_id,),
            ).fetchone()
        return row is not None

    def revoke_session(self, session_id: uuid.UUID, now: datetime) -> None:
        with self._transaction() as conn:
            conn.execute(
                "UPDATE sessions SET revoked_at = %s"
                " WHERE id = %s AND revoked_at IS NULL",
                (now, session_id),
            )
            _delete_session_approvals(conn, session_id)

    def revoke_user_sessions(self, user_id: uuid.UUID, now: datetime) -> None:
        with self._transaction() as conn:
            conn.execute(
                "UPDATE sessions SET revoked_at = %s"
                " WHERE user_id = %s AND revoked_at IS NULL",
                (now, user_id),
            )
            delete_user_approvals(conn, user_id)

    def delete_dead_rows(self, now: datetime, *, before: datetime) -> None:
        with self._transaction() as conn:
            # Deleting a session sets its login codes' session_id to NULL
            # (schema.py), so the next statement deletes those codes too.
            conn.execute(
                "DELETE FROM sessions WHERE revoked_at <= %s"
                " OR (refresh_expires_at <= %s AND access_expires_at <= %s)",
                (before, before, before),
            )
            conn.execute(
                "DELETE FROM login_codes WHERE expires_at <= %s AND session_id IS NULL",
                (now,),
            )

    def get_account(self, user_id: uuid.UUID) -> Account | None:
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT id, display_name, created_at FROM users WHERE id = %s",
                (user_id,),
            ).fetchone()
        return None if row is None else Account(*row)

    def set_display_name(self, user_id: uuid.UUID, display_name: str) -> Account | None:
        with self._transaction() as conn:
            row = conn.execute(
                "UPDATE users SET display_name = %s WHERE id = %s"
                " RETURNING id, display_name, created_at",
                (display_name, user_id),
            ).fetchone()
        return None if row is None else Account(*row)

    def delete_user(self, user_id: uuid.UUID) -> str | None:
        with self._transaction() as conn:
            # Explicit deletes, table by table, rather than relying only on
            # ON DELETE CASCADE: the list is checked against every table that
            # references `users` (tests/auth/test_account.py).
            for table in USER_DATA_TABLES:
                conn.execute(
                    sql.SQL("DELETE FROM {} WHERE user_id = %s").format(
                        sql.Identifier(table)
                    ),
                    (user_id,),
                )
            row = conn.execute(
                "DELETE FROM users WHERE id = %s RETURNING clerk_user_id", (user_id,)
            ).fetchone()
        return None if row is None else str(row[0])
