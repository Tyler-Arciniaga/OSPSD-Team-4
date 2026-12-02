"""The product's state: approved plans, remaining work and the completion log.

The state lives in a database shared by every service instance (product
docs, DESIGN.md "State store"), so any instance can answer from a plan
another instance saved. User records are keyed by `user_id`, the signed-in
user the service identified (never a name a client sent):

- Approved plan: one per (user_id, day); saving again replaces it whole.
- Remaining share: the percent of an unfinished issue left, from 1 to 100.
- Completion log entry: one per (user_id, day, issue_id); recording it
  again updates it.
- Pending approval: one per proposal (#116), single use, bound to the user
  and the session that proposed it.

Agent controls apply across users and instances. Each row overrides the
enabled default for the agent or one of its tools.

`user_write_lock` serializes one user's write operations (a focus-day
confirm, a progress confirm) across every instance.

`StateStore` is what the rest of the service uses. `PostgresStateStore` is
the shared implementation; `ospsd_team4_product.fakes.InMemoryStateStore`
keeps everything in one process, for tests and the disposable environment.

Every write is an upsert inside a transaction, and the uniqueness and range
rules are database constraints, so concurrent requests on different
instances converge instead of failing or duplicating rows.

Failures raise StoreError. Its message is safe to show and never includes
the connection URL or a database message.
"""

import json
import uuid
from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Literal, LiteralString, Protocol

import psycopg
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from ospsd_team4_product.schema import MIGRATIONS

# How long to wait for a connection, at startup and per operation, before
# failing. Short, so an outage fails the request instead of hanging it.
CONNECT_TIMEOUT_SECONDS = 5
# Connections each instance keeps. Render's free Postgres allows about 100
# in total, so this leaves room for many instances.
POOL_MIN_SIZE = 1
POOL_MAX_SIZE = 5

AGENT_CONTROL_NAMES = (
    "agent",
    "get_issue_status",
    "propose_focus_day",
    "propose_progress",
)


@dataclass(frozen=True)
class AgentControl:
    """Effective state and metadata. Defaults have no update timestamp."""

    enabled: bool = True
    reason: str | None = None
    updated_at: datetime | None = None


def check_agent_control_name(name: str) -> None:
    if name not in AGENT_CONTROL_NAMES:
        raise ValueError("Unknown agent control name")


class StoreError(Exception):
    """The store could not complete an operation; nothing was changed.

    `cause` is a short internal reason for logs only.
    """

    def __init__(self, message: str, *, cause: str | None = None) -> None:
        super().__init__(message)
        self.cause = cause


@dataclass(frozen=True)
class CalendarBlock:
    """A booked focus block of an approved plan."""

    issue_id: str
    title: str
    start: str
    end: str
    event_id: str


@dataclass(frozen=True)
class PlanBlock:
    """A block of someone's approved plan, found by its issue.

    `display_name` is the owner's, from `users`."""

    user_id: uuid.UUID
    display_name: str
    day: date
    block: CalendarBlock


@dataclass(frozen=True)
class ProgressEntry:
    """What a user reported for an issue on a day.

    `remaining_percent` 0 means finished. `applied` records whether the
    reported change has been made in the providers. `recorded_at` must be
    time-zone aware and is converted to UTC.
    """

    user_id: uuid.UUID
    day: date
    issue_id: str
    remaining_percent: int
    recorded_at: datetime
    applied: bool = False

    def __post_init__(self) -> None:
        if not _is_int(self.remaining_percent) or not (
            0 <= self.remaining_percent <= 100
        ):
            raise ValueError("remaining_percent must be a whole number from 0 to 100")
        if self.recorded_at.utcoffset() is None:
            raise ValueError("recorded_at must include a time zone")
        # Kept in UTC, so every store returns the same value.
        object.__setattr__(self, "recorded_at", self.recorded_at.astimezone(UTC))


ApprovalKind = Literal["focus_day", "progress"]

# What `take_approval` found.
ApprovalCheck = Literal[
    "ok", "not_found", "expired", "request_changed", "connections_changed"
]


@dataclass(frozen=True)
class PendingApproval:
    """A proposal waiting for its owner's confirmation (#116).

    `request_hash` is the SHA-256 of the canonical request and proposed plan
    (approvals.py); `connection_ids` maps each provider the operation needs
    to the id of the connection row it was proposed with.
    """

    id: uuid.UUID
    user_id: uuid.UUID
    session_id: uuid.UUID
    kind: ApprovalKind
    request_hash: bytes
    connection_ids: dict[str, str]
    created_at: datetime
    expires_at: datetime


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def check_remaining(percent: int) -> None:
    """Raise ValueError unless `percent` is a whole number from 1 to 100."""
    if not _is_int(percent) or not 1 <= percent <= 100:
        raise ValueError("remaining percent must be a whole number from 1 to 100")


def check_blocks(blocks: Sequence[CalendarBlock]) -> None:
    """Raise StoreError if an issue appears in more than one block.

    The in-memory store calls this; Postgres enforces the same rule with a
    constraint, so a bad plan fails inside the transaction there.
    """
    issue_ids = [block.issue_id for block in blocks]
    if len(issue_ids) != len(set(issue_ids)):
        raise StoreError(SAVE_FAILED, cause="duplicate_issue_in_plan")


SAVE_FAILED = "The plan could not be saved"
UNAVAILABLE = "The state store is unavailable"


class UserBusy(Exception):
    """Another write operation by the same user is running (`user_write_lock`),
    on this or another instance. Nothing was started."""


class StateStore(Protocol):
    def get_agent_controls(self) -> dict[str, AgentControl]:
        """Read the global and per-tool controls, enabled unless overridden."""
        ...

    def set_agent_control(
        self, name: str, enabled: bool, *, reason: str | None = None
    ) -> None:
        """Set an override and its reason, raising ValueError for unknown names."""
        ...

    def agent_context(self, session: uuid.UUID) -> tuple[int, dict[str, Any]]: ...

    def update_agent_context(
        self, session: uuid.UUID, revision: int, document: dict[str, Any]
    ) -> bool: ...

    def save_plan(
        self, user_id: uuid.UUID, day: date, blocks: Sequence[CalendarBlock]
    ) -> None:
        """Save the user's plan for the day, replacing any earlier one."""
        ...

    def delete_plans(self, user_id: uuid.UUID) -> None:
        """Delete every plan this user booked (decision 12: disconnecting the
        calendar or the tracker)."""
        ...

    def get_plan(
        self, user_id: uuid.UUID, day: date
    ) -> tuple[CalendarBlock, ...] | None:
        """The approved plan's blocks in order, or None if none is saved."""
        ...

    def find_plans_with_issue(self, issue_id: str) -> list[PlanBlock]:
        """Every user's approved-plan block for this issue, newest day first,
        then newest save first within a day, then by user ID. Callers decide
        what the asking user may see (issue_status.py)."""
        ...

    def find_issues_planned_by_others(
        self, user_id: uuid.UUID, issue_ids: Sequence[str], since: date
    ) -> dict[str, PlanBlock]:
        """For each of `issue_ids` that a user other than `user_id` has a plan
        block for on or after `since`, the newest such block (ordered as in
        `find_plans_with_issue`). Issues nobody else planned are absent."""
        ...

    def set_remaining(self, user_id: uuid.UUID, issue_id: str, percent: int) -> None:
        """Record the share left; raises ValueError outside 1 to 100."""
        ...

    def clear_remaining(self, user_id: uuid.UUID, issue_id: str) -> None: ...

    def get_remaining(self, user_id: uuid.UUID) -> dict[str, int]:
        """Issue ID to remaining percent, for this user only."""
        ...

    def log_progress(self, entry: ProgressEntry) -> None:
        """Insert the entry, or update it if (user_id, day, issue_id) exists."""
        ...

    def mark_applied(self, user_id: uuid.UUID, day: date, issue_id: str) -> bool:
        """Mark a log entry applied; False if there is no such entry."""
        ...

    def get_log(self, user_id: uuid.UUID, day: date) -> list[ProgressEntry]:
        """The day's entries for this user, ordered by issue ID."""
        ...

    def create_approval(self, approval: PendingApproval) -> None:
        """Save a proposal's approval, deleting any that have expired."""
        ...

    def take_approval(
        self,
        approval_id: uuid.UUID,
        user_id: uuid.UUID,
        *,
        kind: ApprovalKind,
        request_hash: bytes,
        connection_ids: dict[str, str],
        now: datetime,
    ) -> ApprovalCheck:
        """Check and use an approval in one transaction. Checked in this
        order: "not_found" (no approval with this id, user and kind, or its
        session was signed out; another user's id is indistinguishable from a
        random one), "expired" (`expires_at <= now`; deleted),
        "request_changed" and "connections_changed" (left in place), else
        "ok": the approval is deleted, so it is used once."""
        ...

    def delete_approvals(
        self, user_id: uuid.UUID, *, session_id: uuid.UUID | None = None
    ) -> None:
        """Delete the user's approvals: those of one session, or all of them."""
        ...

    def user_write_lock(self, user_id: uuid.UUID) -> AbstractContextManager[None]:
        """Hold this user's write lock for the `with` block, so one user runs
        one write operation at a time, across every instance. Raises
        UserBusy at once (it never waits) if it is already held, and
        StoreError if the lock cannot be taken."""
        ...

    def close(self) -> None: ...


# The first key of every `user_write_lock` advisory lock (the second is the
# user), so it cannot collide with another use of advisory locks.
_WRITE_LOCK_NAMESPACE = 0x0D1CE109

# Held while migrating, so instances starting together apply each migration
# once. Released when the migrating transaction ends.
_SCHEMA_LOCK = "SELECT pg_advisory_xact_lock(hashtext('ospsd_team4_product.schema'))"

_MIGRATIONS_TABLE = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version integer PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT now()
)
"""


def migrate(
    conn: psycopg.Connection[Any],
    migrations: Sequence[LiteralString] = MIGRATIONS,
) -> None:
    """Apply, in order, each migration (schema.py) the database has not had.

    Runs in the caller's transaction under an advisory lock, so a failure
    applies none of them and concurrent callers apply each one once. A
    version the database has but `migrations` lacks (a newer release ran
    there, then this one was rolled back to) is left alone.
    """
    conn.execute(_SCHEMA_LOCK)
    conn.execute(_MIGRATIONS_TABLE)
    applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
    for version, sql in enumerate(migrations, start=1):
        if version not in applied:
            conn.execute(sql)
            conn.execute(
                "INSERT INTO schema_migrations (version) VALUES (%s)", (version,)
            )


# Every connection reads and writes timestamps in UTC.
_CONNECTION_OPTIONS = "-c TimeZone=UTC"


def delete_user_plans(conn: psycopg.Connection, user_id: uuid.UUID) -> None:
    """Delete every plan `user_id` booked, in the caller's transaction, so
    disconnecting can delete the connection and the plans together
    (connections/store.py). plan_blocks go with their plan (ON DELETE
    CASCADE)."""
    conn.execute("DELETE FROM approved_plans WHERE user_id = %s", (user_id,))


def delete_user_approvals(conn: psycopg.Connection, user_id: uuid.UUID) -> None:
    """Delete every approval of `user_id`, in the caller's transaction, so
    disconnecting a provider can delete the connection and the approvals
    together (connections/store.py)."""
    conn.execute("DELETE FROM pending_approvals WHERE user_id = %s", (user_id,))


class PostgresStateStore:
    """The shared store. Build it with `connect`."""

    def __init__(
        self,
        pool: ConnectionPool,
        url: str,
        connection_kwargs: dict[str, object],
    ) -> None:
        self._pool = pool
        # For `user_write_lock`'s own connection.
        self._url = url
        self._connection_kwargs = connection_kwargs

    @classmethod
    def connect(
        cls,
        url: str,
        *,
        min_size: int = POOL_MIN_SIZE,
        max_size: int = POOL_MAX_SIZE,
    ) -> PostgresStateStore:
        """Connect, apply any missing migrations (schema.py), and open the pool.

        Raises StoreError if the database cannot be reached.
        """
        connection_kwargs: dict[str, object] = {
            "connect_timeout": CONNECT_TIMEOUT_SECONDS,
            "options": _CONNECTION_OPTIONS,
        }
        try:
            with psycopg.connect(url, **connection_kwargs) as conn:  # type: ignore[arg-type]
                migrate(conn)
        except psycopg.Error as exc:
            raise StoreError(UNAVAILABLE, cause=type(exc).__name__) from None
        pool = ConnectionPool(
            url,
            min_size=min_size,
            max_size=max_size,
            kwargs=connection_kwargs,
            timeout=CONNECT_TIMEOUT_SECONDS,
            # A connection the database dropped (for example after a
            # restart) is replaced instead of failing a request.
            check=ConnectionPool.check_connection,
            open=False,
        )
        try:
            pool.open(wait=True, timeout=CONNECT_TIMEOUT_SECONDS)
        except psycopg.Error as exc:
            pool.close()
            raise StoreError(UNAVAILABLE, cause=type(exc).__name__) from None
        return cls(pool, url, connection_kwargs)

    @property
    def pool(self) -> ConnectionPool:
        """The connection pool, shared with the sign-in store (auth/store.py)."""
        return self._pool

    def close(self) -> None:
        self._pool.close()

    @contextmanager
    def _transaction(self, message: str = UNAVAILABLE) -> Iterator[psycopg.Connection]:
        """One transaction: committed on success, rolled back on any error."""
        try:
            with self._pool.connection() as conn:
                yield conn
        except psycopg.Error as exc:
            raise StoreError(message, cause=type(exc).__name__) from None

    def get_agent_controls(self) -> dict[str, AgentControl]:
        with self._transaction() as conn:
            rows = conn.execute(
                "SELECT name, enabled, reason, updated_at FROM agent_controls"
            ).fetchall()
        overrides = {
            name: AgentControl(enabled, reason, at)
            for name, enabled, reason, at in rows
        }
        return {
            name: overrides.get(name, AgentControl()) for name in AGENT_CONTROL_NAMES
        }

    def set_agent_control(
        self, name: str, enabled: bool, *, reason: str | None = None
    ) -> None:
        check_agent_control_name(name)
        with self._transaction() as conn:
            conn.execute(
                "INSERT INTO agent_controls (name, enabled, reason, updated_at)"
                " VALUES (%s, %s, %s, now())"
                " ON CONFLICT (name) DO UPDATE SET enabled = EXCLUDED.enabled,"
                " reason = EXCLUDED.reason, updated_at = EXCLUDED.updated_at",
                (name, enabled, reason),
            )

    def agent_context(self, session: uuid.UUID) -> tuple[int, dict[str, Any]]:
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT revision, document FROM agent_conversations WHERE session_id = %s",
                (session,),
            ).fetchone()
        return (0, {}) if row is None else (row[0], row[1])

    def update_agent_context(
        self, session: uuid.UUID, revision: int, document: dict[str, Any]
    ) -> bool:
        with self._transaction() as conn:
            if revision == 0:
                return (
                    conn.execute(
                        "INSERT INTO agent_conversations (session_id, revision, document) VALUES (%s, 1, %s::jsonb) ON CONFLICT DO NOTHING",
                        (session, json.dumps(document)),
                    ).rowcount
                    == 1
                )
            return (
                conn.execute(
                    "UPDATE agent_conversations SET revision = revision + 1, document = %s::jsonb WHERE session_id = %s AND revision = %s",
                    (json.dumps(document), session, revision),
                ).rowcount
                == 1
            )

    def save_plan(
        self, user_id: uuid.UUID, day: date, blocks: Sequence[CalendarBlock]
    ) -> None:
        with self._transaction(SAVE_FAILED) as conn:
            # Locks the (user_id, day) row, so concurrent saves of the same
            # plan run one after the other; the last one wins.
            conn.execute(
                "INSERT INTO approved_plans (user_id, day) VALUES (%s, %s)"
                " ON CONFLICT (user_id, day) DO UPDATE SET saved_at = now()",
                (user_id, day),
            )
            conn.execute(
                "DELETE FROM plan_blocks WHERE user_id = %s AND day = %s",
                (user_id, day),
            )
            with conn.cursor() as cursor:
                cursor.executemany(
                    "INSERT INTO plan_blocks (user_id, day, position, issue_id,"
                    " title, start_at, end_at, event_id)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    [
                        (
                            user_id,
                            day,
                            position,
                            block.issue_id,
                            block.title,
                            block.start,
                            block.end,
                            block.event_id,
                        )
                        for position, block in enumerate(blocks)
                    ],
                )

    def delete_plans(self, user_id: uuid.UUID) -> None:
        with self._transaction() as conn:
            delete_user_plans(conn, user_id)

    def get_plan(
        self, user_id: uuid.UUID, day: date
    ) -> tuple[CalendarBlock, ...] | None:
        with self._transaction() as conn:
            exists = conn.execute(
                "SELECT 1 FROM approved_plans WHERE user_id = %s AND day = %s",
                (user_id, day),
            ).fetchone()
            if exists is None:
                return None
            rows = conn.execute(
                "SELECT issue_id, title, start_at, end_at, event_id FROM plan_blocks"
                " WHERE user_id = %s AND day = %s ORDER BY position",
                (user_id, day),
            ).fetchall()
        return tuple(CalendarBlock(*row) for row in rows)

    def find_plans_with_issue(self, issue_id: str) -> list[PlanBlock]:
        with self._transaction() as conn:
            rows = conn.execute(
                "SELECT b.user_id, u.display_name, b.day, b.issue_id, b.title,"
                " b.start_at, b.end_at, b.event_id"
                " FROM plan_blocks b"
                " JOIN approved_plans p ON p.user_id = b.user_id AND p.day = b.day"
                " JOIN users u ON u.id = b.user_id"
                " WHERE b.issue_id = %s"
                " ORDER BY b.day DESC, p.saved_at DESC, b.user_id",
                (issue_id,),
            ).fetchall()
        return [
            PlanBlock(
                user_id=row[0],
                display_name=row[1],
                day=row[2],
                block=CalendarBlock(*row[3:]),
            )
            for row in rows
        ]

    def find_issues_planned_by_others(
        self, user_id: uuid.UUID, issue_ids: Sequence[str], since: date
    ) -> dict[str, PlanBlock]:
        if not issue_ids:
            return {}
        with self._transaction() as conn:
            rows = conn.execute(
                "SELECT b.user_id, u.display_name, b.day, b.issue_id, b.title,"
                " b.start_at, b.end_at, b.event_id"
                " FROM plan_blocks b"
                " JOIN approved_plans p ON p.user_id = b.user_id AND p.day = b.day"
                " JOIN users u ON u.id = b.user_id"
                " WHERE b.issue_id = ANY(%s) AND b.user_id <> %s AND b.day >= %s"
                " ORDER BY b.day DESC, p.saved_at DESC, b.user_id",
                (list(issue_ids), user_id, since),
            ).fetchall()
        found: dict[str, PlanBlock] = {}
        for row in rows:
            found.setdefault(
                row[3],
                PlanBlock(
                    user_id=row[0],
                    display_name=row[1],
                    day=row[2],
                    block=CalendarBlock(*row[3:]),
                ),
            )
        return found

    def set_remaining(self, user_id: uuid.UUID, issue_id: str, percent: int) -> None:
        check_remaining(percent)
        with self._transaction() as conn:
            conn.execute(
                "INSERT INTO remaining_work (user_id, issue_id, remaining_percent)"
                " VALUES (%s, %s, %s) ON CONFLICT (user_id, issue_id)"
                " DO UPDATE SET remaining_percent = EXCLUDED.remaining_percent",
                (user_id, issue_id, percent),
            )

    def clear_remaining(self, user_id: uuid.UUID, issue_id: str) -> None:
        with self._transaction() as conn:
            conn.execute(
                "DELETE FROM remaining_work WHERE user_id = %s AND issue_id = %s",
                (user_id, issue_id),
            )

    def get_remaining(self, user_id: uuid.UUID) -> dict[str, int]:
        with self._transaction() as conn:
            rows = conn.execute(
                "SELECT issue_id, remaining_percent FROM remaining_work"
                " WHERE user_id = %s ORDER BY issue_id",
                (user_id,),
            ).fetchall()
        return {issue_id: percent for issue_id, percent in rows}

    def log_progress(self, entry: ProgressEntry) -> None:
        with self._transaction() as conn:
            conn.execute(
                "INSERT INTO progress_log (user_id, day, issue_id,"
                " remaining_percent, recorded_at, applied)"
                " VALUES (%s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (user_id, day, issue_id) DO UPDATE SET"
                " remaining_percent = EXCLUDED.remaining_percent,"
                " recorded_at = EXCLUDED.recorded_at,"
                " applied = EXCLUDED.applied",
                (
                    entry.user_id,
                    entry.day,
                    entry.issue_id,
                    entry.remaining_percent,
                    entry.recorded_at,
                    entry.applied,
                ),
            )

    def mark_applied(self, user_id: uuid.UUID, day: date, issue_id: str) -> bool:
        with self._transaction() as conn:
            cursor = conn.execute(
                "UPDATE progress_log SET applied = true"
                " WHERE user_id = %s AND day = %s AND issue_id = %s",
                (user_id, day, issue_id),
            )
            return cursor.rowcount == 1

    def get_log(self, user_id: uuid.UUID, day: date) -> list[ProgressEntry]:
        with self._transaction() as conn:
            rows = conn.execute(
                "SELECT user_id, day, issue_id, remaining_percent, recorded_at,"
                " applied FROM progress_log WHERE user_id = %s AND day = %s"
                " ORDER BY issue_id",
                (user_id, day),
            ).fetchall()
        return [ProgressEntry(*row) for row in rows]

    def create_approval(self, approval: PendingApproval) -> None:
        with self._transaction() as conn:
            # Housekeeping: nothing else deletes an approval nobody confirms.
            conn.execute(
                "DELETE FROM pending_approvals WHERE expires_at <= %s",
                (approval.created_at,),
            )
            conn.execute(
                "INSERT INTO pending_approvals (id, user_id, session_id, kind,"
                " request_hash, connection_ids, created_at, expires_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    approval.id,
                    approval.user_id,
                    approval.session_id,
                    approval.kind,
                    approval.request_hash,
                    Jsonb(approval.connection_ids),
                    approval.created_at,
                    approval.expires_at,
                ),
            )

    def take_approval(
        self,
        approval_id: uuid.UUID,
        user_id: uuid.UUID,
        *,
        kind: ApprovalKind,
        request_hash: bytes,
        connection_ids: dict[str, str],
        now: datetime,
    ) -> ApprovalCheck:
        with self._transaction() as conn:
            # The join drops an approval whose session was signed out, even
            # if its row was not deleted (a backstop for `revoke_session`).
            row = conn.execute(
                "SELECT a.request_hash, a.connection_ids, a.expires_at"
                " FROM pending_approvals a JOIN sessions s ON s.id = a.session_id"
                " WHERE a.id = %s AND a.user_id = %s AND a.kind = %s"
                " AND s.revoked_at IS NULL FOR UPDATE OF a",
                (approval_id, user_id, kind),
            ).fetchone()
            if row is None:
                return "not_found"
            stored_hash, stored_ids, expires_at = row
            if expires_at <= now:
                conn.execute(
                    "DELETE FROM pending_approvals WHERE id = %s", (approval_id,)
                )
                return "expired"
            if bytes(stored_hash) != request_hash:
                return "request_changed"
            if stored_ids != connection_ids:
                return "connections_changed"
            conn.execute("DELETE FROM pending_approvals WHERE id = %s", (approval_id,))
        return "ok"

    def delete_approvals(
        self, user_id: uuid.UUID, *, session_id: uuid.UUID | None = None
    ) -> None:
        with self._transaction() as conn:
            if session_id is None:
                delete_user_approvals(conn, user_id)
            else:
                conn.execute(
                    "DELETE FROM pending_approvals"
                    " WHERE user_id = %s AND session_id = %s",
                    (user_id, session_id),
                )

    @contextmanager
    def user_write_lock(self, user_id: uuid.UUID) -> Iterator[None]:
        """A session-level Postgres advisory lock keyed by `user_id`.

        It is taken on its own connection, outside the pool, so holding it
        for a whole operation can never starve the pool the operation's own
        reads and writes use (an operation holds one extra connection while
        it runs). The lock is released when the block ends, or by Postgres
        if this process dies, since the connection goes with it.
        """
        try:
            conn = psycopg.connect(
                self._url,
                autocommit=True,
                **self._connection_kwargs,  # type: ignore[arg-type]
            )
        except psycopg.Error as exc:
            raise StoreError(UNAVAILABLE, cause=type(exc).__name__) from None
        try:
            try:
                row = conn.execute(
                    "SELECT pg_try_advisory_lock(%s::int, hashtext(%s))",
                    (_WRITE_LOCK_NAMESPACE, str(user_id)),
                ).fetchone()
            except psycopg.Error as exc:
                raise StoreError(UNAVAILABLE, cause=type(exc).__name__) from None
            if row is None or not row[0]:
                raise UserBusy
            yield
        finally:
            # Closing the connection releases the lock, even if it is broken.
            conn.close()


class PostgresRateCounter:
    """The rate-limit counter (ratelimit.py `RateCounter`): `rate_limits` in
    the state database, on the state store's pool."""

    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    def hit(self, key: str, window_start: datetime) -> int:
        try:
            with self._pool.connection() as conn:
                row = conn.execute(
                    "INSERT INTO rate_limits (key, window_start, count)"
                    " VALUES (%s, %s, 1) ON CONFLICT (key, window_start)"
                    " DO UPDATE SET count = rate_limits.count + 1 RETURNING count",
                    (key, window_start),
                ).fetchone()
        except Exception as exc:  # noqa: BLE001  (pool timeouts are not psycopg.Error)
            raise StoreError(UNAVAILABLE, cause=type(exc).__name__) from None
        assert row is not None
        count: int = row[0]
        return count

    def delete_before(self, cutoff: datetime) -> None:
        try:
            with self._pool.connection() as conn:
                conn.execute(
                    "DELETE FROM rate_limits WHERE window_start < %s", (cutoff,)
                )
        except Exception as exc:  # noqa: BLE001
            raise StoreError(UNAVAILABLE, cause=type(exc).__name__) from None
