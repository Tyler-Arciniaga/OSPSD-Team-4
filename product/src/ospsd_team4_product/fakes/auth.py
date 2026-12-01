"""In-memory AuthStore, used with `STATE_DB_URL=memory://`.

Follows the same rules as PostgresAuthStore (tests/auth runs every test on
both). One lock serializes every operation, standing in for row locks.
"""

import threading
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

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


@dataclass(frozen=True)
class _UserRow:
    id: uuid.UUID
    clerk_user_id: str
    display_name: str
    # Like the column's default, now(): the database's clock, not the service's.
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(frozen=True)
class _SessionRow:
    id: uuid.UUID
    user_id: uuid.UUID
    access_hash: bytes
    access_expires_at: datetime
    previous_access_hash: bytes | None
    previous_access_expires_at: datetime | None
    refresh_hash: bytes
    refresh_expires_at: datetime
    previous_refresh_hash: bytes | None
    authenticated_at: datetime
    created_at: datetime
    last_used_at: datetime
    revoked_at: datetime | None


@dataclass(frozen=True)
class _LoginCodeRow:
    code: LoginCode
    used_at: datetime | None = None
    session_id: uuid.UUID | None = None


class InMemoryAuthStore:
    def __init__(self) -> None:
        # Deletes a session's approvals (#116), or all of a user's with no
        # session: the in-memory state store's `delete_approvals`, wired in
        # factories.py. Postgres deletes them in the revoking transaction.
        self.delete_approvals: Callable[[uuid.UUID, uuid.UUID | None], None] | None = (
            None
        )
        self._lock = threading.Lock()
        self._users: dict[str, _UserRow] = {}  # by Clerk user ID
        self._sessions: dict[uuid.UUID, _SessionRow] = {}
        self._requests: dict[bytes, AuthRequest] = {}
        self._codes: dict[bytes, _LoginCodeRow] = {}

    def rows(self) -> dict[str, list[dict[str, Any]]]:
        """Every stored row by table, as the Postgres columns would hold them."""
        with self._lock:
            return {
                "users": [asdict(row) for row in self._users.values()],
                "sessions": [asdict(row) for row in self._sessions.values()],
                "auth_requests": [asdict(row) for row in self._requests.values()],
                "login_codes": [
                    asdict(row.code)
                    | {"used_at": row.used_at, "session_id": row.session_id}
                    for row in self._codes.values()
                ],
            }

    def _user(self, user_id: uuid.UUID) -> User | None:
        for row in self._users.values():
            if row.id == user_id:
                return User(id=row.id, display_name=row.display_name)
        return None

    def display_name(self, user_id: uuid.UUID) -> str:
        """The user's display name, for the in-memory state store."""
        with self._lock:
            user = self._user(user_id)
        return "" if user is None else user.display_name

    def create_auth_request(self, request: AuthRequest, now: datetime) -> None:
        with self._lock:
            for key in [k for k, r in self._requests.items() if r.expires_at <= now]:
                del self._requests[key]
            self._requests[request.state_hash] = request

    def consume_auth_request(self, state_hash: bytes) -> AuthRequest | None:
        with self._lock:
            return self._requests.pop(state_hash, None)

    def upsert_user(self, clerk_user_id: str, display_name: str) -> User:
        with self._lock:
            row = self._users.get(clerk_user_id)
            if row is None:
                row = _UserRow(uuid.uuid4(), clerk_user_id, display_name)
                self._users[clerk_user_id] = row
            return User(id=row.id, display_name=row.display_name)

    def create_login_code(self, code: LoginCode) -> None:
        with self._lock:
            self._codes[code.code_hash] = _LoginCodeRow(code)

    def exchange_login_code(
        self,
        code_hash: bytes,
        now: datetime,
        accept: Callable[[LoginCode], bool],
        session: NewSession,
    ) -> User | None:
        with self._lock:
            row = self._codes.get(code_hash)
            if row is None:
                return None
            if row.used_at is not None:
                if row.session_id is not None:
                    self._revoke(row.session_id, now)
                return None
            self._codes[code_hash] = replace(row, used_at=now)
            code = row.code
            if code.expires_at <= now or not accept(code):
                return None
            user = self._user(code.user_id)
            if user is None:
                return None
            self._sessions[session.id] = _SessionRow(
                id=session.id,
                user_id=code.user_id,
                access_hash=session.access_hash,
                access_expires_at=session.access_expires_at,
                previous_access_hash=None,
                previous_access_expires_at=None,
                refresh_hash=session.refresh_hash,
                refresh_expires_at=session.refresh_expires_at,
                previous_refresh_hash=None,
                authenticated_at=code.created_at,
                created_at=session.created_at,
                last_used_at=session.created_at,
                revoked_at=None,
            )
            self._codes[code_hash] = replace(
                self._codes[code_hash], session_id=session.id
            )
            return user

    def rotate_refresh(
        self,
        refresh_hash: bytes,
        now: datetime,
        rotation: Rotation,
        *,
        sliding: timedelta,
        absolute: timedelta,
    ) -> SessionInfo | ReuseDetected | None:
        with self._lock:
            row = next(
                (
                    s
                    for s in self._sessions.values()
                    if refresh_hash in (s.refresh_hash, s.previous_refresh_hash)
                ),
                None,
            )
            if row is None or row.revoked_at is not None:
                return None
            if row.refresh_hash != refresh_hash:
                self._revoke(row.id, now)
                return ReuseDetected(session_id=row.id, user_id=row.user_id)
            if row.refresh_expires_at <= now or row.created_at + absolute <= now:
                return None
            refresh_expires = min(now + sliding, row.created_at + absolute)
            self._sessions[row.id] = replace(
                row,
                previous_access_hash=row.access_hash,
                previous_access_expires_at=row.access_expires_at,
                access_hash=rotation.access_hash,
                access_expires_at=rotation.access_expires_at,
                previous_refresh_hash=row.refresh_hash,
                refresh_hash=rotation.refresh_hash,
                refresh_expires_at=refresh_expires,
                last_used_at=now,
            )
            user = self._user(row.user_id)
            assert user is not None
            return SessionInfo(
                id=row.id,
                user=user,
                created_at=row.created_at,
                refresh_expires_at=refresh_expires,
            )

    def authenticate(
        self, access_hash: bytes, now: datetime, *, touch_before: datetime
    ) -> CurrentUser | None:
        with self._lock:
            for row in self._sessions.values():
                current = row.access_hash == access_hash and row.access_expires_at > now
                previous = (
                    row.previous_access_hash == access_hash
                    and row.previous_access_expires_at is not None
                    and row.previous_access_expires_at > now
                )
                if row.revoked_at is None and (current or previous):
                    break
            else:
                return None
            user = self._user(row.user_id)
            if user is None:
                return None
            if row.last_used_at < touch_before:
                self._sessions[row.id] = replace(row, last_used_at=now)
            return CurrentUser(
                id=user.id,
                display_name=user.display_name,
                session_id=row.id,
                authenticated_at=row.authenticated_at,
            )

    def find_refresh_session(self, refresh_hash: bytes) -> uuid.UUID | None:
        with self._lock:
            for row in self._sessions.values():
                if refresh_hash in (row.refresh_hash, row.previous_refresh_hash):
                    return row.id
            return None

    def find_session(self, access_hash: bytes) -> tuple[uuid.UUID, uuid.UUID] | None:
        with self._lock:
            for row in self._sessions.values():
                if access_hash in (row.access_hash, row.previous_access_hash):
                    return row.id, row.user_id
            return None

    def session_active(self, session_id: uuid.UUID) -> bool:
        with self._lock:
            row = self._sessions.get(session_id)
            return row is not None and row.revoked_at is None

    def _revoke(self, session_id: uuid.UUID, now: datetime) -> None:
        row = self._sessions.get(session_id)
        if row is None:
            return
        if row.revoked_at is None:
            self._sessions[session_id] = replace(row, revoked_at=now)
        if self.delete_approvals is not None:
            self.delete_approvals(row.user_id, session_id)

    def revoke_session(self, session_id: uuid.UUID, now: datetime) -> None:
        with self._lock:
            self._revoke(session_id, now)

    def revoke_user_sessions(self, user_id: uuid.UUID, now: datetime) -> None:
        with self._lock:
            for row in list(self._sessions.values()):
                if row.user_id == user_id:
                    self._revoke(row.id, now)

    def delete_dead_rows(self, now: datetime, *, before: datetime) -> None:
        with self._lock:
            for row in list(self._sessions.values()):
                revoked = row.revoked_at is not None and row.revoked_at <= before
                expired = (
                    row.refresh_expires_at <= before and row.access_expires_at <= before
                )
                if revoked or expired:
                    del self._sessions[row.id]
            for key, code in list(self._codes.items()):
                guards = (
                    code.session_id is not None and code.session_id in self._sessions
                )
                if code.code.expires_at <= now and not guards:
                    del self._codes[key]

    # Account management (#110)

    def _row_by_id(self, user_id: uuid.UUID) -> _UserRow | None:
        return next((row for row in self._users.values() if row.id == user_id), None)

    @staticmethod
    def _account(row: _UserRow) -> Account:
        return Account(
            id=row.id, display_name=row.display_name, created_at=row.created_at
        )

    def get_account(self, user_id: uuid.UUID) -> Account | None:
        with self._lock:
            row = self._row_by_id(user_id)
            return None if row is None else self._account(row)

    def set_display_name(self, user_id: uuid.UUID, display_name: str) -> Account | None:
        with self._lock:
            row = self._row_by_id(user_id)
            if row is None:
                return None
            row = replace(row, display_name=display_name)
            self._users[row.clerk_user_id] = row
            return self._account(row)

    def delete_user(self, user_id: uuid.UUID) -> str | None:
        with self._lock:
            for key, code in list(self._codes.items()):
                if code.code.user_id == user_id:
                    del self._codes[key]
            for session_id, session in list(self._sessions.items()):
                if session.user_id == user_id:
                    del self._sessions[session_id]
            if self.delete_approvals is not None:
                self.delete_approvals(user_id, None)
            row = self._row_by_id(user_id)
            if row is None:
                return None
            del self._users[row.clerk_user_id]
            return row.clerk_user_id
