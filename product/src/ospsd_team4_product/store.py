"""The product's state: approved plans, remaining work and the completion log.

The state lives in a database shared by every service instance (product
docs, DESIGN.md "State store"), so any instance can answer from a plan
another instance saved. Each record is keyed by `assignee`:

- Approved plan: one per (assignee, day); saving again replaces it whole.
- Remaining share: the percent of an unfinished issue left, from 1 to 100.
- Completion log entry: one per (assignee, day, issue_id); recording it
  again updates it.

`StateStore` is what the rest of the service uses. `PostgresStateStore` is
the shared implementation; `ospsd_team4_product.fakes.InMemoryStateStore`
keeps everything in one process, for tests and the disposable environment.

Every write is an upsert inside a transaction, and the uniqueness and range
rules are database constraints, so concurrent requests on different
instances converge instead of failing or duplicating rows.

Failures raise StoreError. Its message is safe to show and never includes
the connection URL or a database message.
"""

import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, LiteralString, Protocol

import psycopg
from psycopg_pool import ConnectionPool

from ospsd_team4_product.schema import MIGRATIONS

# How long to wait for a connection, at startup and per operation, before
# failing. Short, so an outage fails the request instead of hanging it.
CONNECT_TIMEOUT_SECONDS = 5
# Connections each instance keeps. Render's free Postgres allows about 100
# in total, so this leaves room for many instances.
POOL_MIN_SIZE = 1
POOL_MAX_SIZE = 5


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
    """A block of someone's approved plan, found by its issue."""

    assignee: str
    day: date
    block: CalendarBlock


@dataclass(frozen=True)
class ProgressEntry:
    """What someone reported for an issue on a day.

    `remaining_percent` 0 means finished. `applied` records whether the
    reported change has been made in the providers. `recorded_at` must be
    time-zone aware and is converted to UTC.
    """

    assignee: str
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


class PlanOwnedByAnotherUser(Exception):
    """`save_plan` refused to replace a plan another signed-in user booked
    (the plan is unchanged). Plans are still keyed by the client's
    `assignee`, so without this any user could overwrite, and then delete
    by disconnecting, someone else's plan. TODO(#109): plans are keyed by
    user_id and this goes."""


class StateStore(Protocol):
    def save_plan(
        self,
        assignee: str,
        day: date,
        blocks: Sequence[CalendarBlock],
        *,
        user_id: uuid.UUID | None = None,
    ) -> None:
        """Save the plan, recording `user_id` (the signed-in user who booked
        it) so disconnecting can delete it (`delete_plans`, #111).
        TODO(#109): plans are re-keyed by user_id and `assignee` goes.

        Raises PlanOwnedByAnotherUser, saving nothing, if the saved plan for
        (assignee, day) was booked by another user. A plan saved before #111
        (no user) can be replaced by anyone."""
        ...

    def plan_owner(self, assignee: str, day: date) -> uuid.UUID | None:
        """The user who booked the saved plan for (assignee, day); None if
        there is none, or it was saved before #111 with no user."""
        ...

    def delete_plans(self, user_id: uuid.UUID) -> None:
        """Delete every plan this user booked (decision 12: disconnecting the
        calendar or the tracker)."""
        ...

    def get_plan(self, assignee: str, day: date) -> tuple[CalendarBlock, ...] | None:
        """The approved plan's blocks in order, or None if none is saved."""
        ...

    def find_plans_with_issue(self, issue_id: str) -> list[PlanBlock]:
        """Every approved plan's block for this issue, newest day first, then newest save first within a day."""
        ...

    def set_remaining(self, assignee: str, issue_id: str, percent: int) -> None:
        """Record the share left; raises ValueError outside 1 to 100."""
        ...

    def clear_remaining(self, assignee: str, issue_id: str) -> None: ...

    def get_remaining(self, assignee: str) -> dict[str, int]:
        """Issue ID to remaining percent, for this assignee only."""
        ...

    def log_progress(self, entry: ProgressEntry) -> None:
        """Insert the entry, or update it if (assignee, day, issue_id) exists."""
        ...

    def mark_applied(self, assignee: str, day: date, issue_id: str) -> bool:
        """Mark a log entry applied; False if there is no such entry."""
        ...

    def get_log(self, assignee: str, day: date) -> list[ProgressEntry]:
        """The day's entries for this assignee, ordered by issue ID."""
        ...

    def close(self) -> None: ...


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


class PostgresStateStore:
    """The shared store. Build it with `connect`."""

    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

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
        return cls(pool)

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

    def save_plan(
        self,
        assignee: str,
        day: date,
        blocks: Sequence[CalendarBlock],
        *,
        user_id: uuid.UUID | None = None,
    ) -> None:
        with self._transaction(SAVE_FAILED) as conn:
            # Locks the (assignee, day) row, so concurrent saves of the same
            # plan run one after the other; the last one wins.
            # Another user's plan is left alone: the conditional update
            # touches no row, and raising rolls the transaction back.
            saved = conn.execute(
                "INSERT INTO approved_plans (assignee, day, user_id)"
                " VALUES (%s, %s, %s) ON CONFLICT (assignee, day)"
                " DO UPDATE SET saved_at = now(), user_id = EXCLUDED.user_id"
                " WHERE approved_plans.user_id IS NULL"
                " OR approved_plans.user_id = EXCLUDED.user_id",
                (assignee, day, user_id),
            )
            if saved.rowcount == 0:
                raise PlanOwnedByAnotherUser
            conn.execute(
                "DELETE FROM plan_blocks WHERE assignee = %s AND day = %s",
                (assignee, day),
            )
            with conn.cursor() as cursor:
                cursor.executemany(
                    "INSERT INTO plan_blocks (assignee, day, position, issue_id,"
                    " title, start_at, end_at, event_id)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    [
                        (
                            assignee,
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

    def plan_owner(self, assignee: str, day: date) -> uuid.UUID | None:
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT user_id FROM approved_plans WHERE assignee = %s AND day = %s",
                (assignee, day),
            ).fetchone()
        owner: uuid.UUID | None = None if row is None else row[0]
        return owner

    def get_plan(self, assignee: str, day: date) -> tuple[CalendarBlock, ...] | None:
        with self._transaction() as conn:
            exists = conn.execute(
                "SELECT 1 FROM approved_plans WHERE assignee = %s AND day = %s",
                (assignee, day),
            ).fetchone()
            if exists is None:
                return None
            rows = conn.execute(
                "SELECT issue_id, title, start_at, end_at, event_id FROM plan_blocks"
                " WHERE assignee = %s AND day = %s ORDER BY position",
                (assignee, day),
            ).fetchall()
        return tuple(CalendarBlock(*row) for row in rows)

    def find_plans_with_issue(self, issue_id: str) -> list[PlanBlock]:
        with self._transaction() as conn:
            rows = conn.execute(
                "SELECT b.assignee, b.day, b.issue_id, b.title, b.start_at, b.end_at,"
                " b.event_id FROM plan_blocks b JOIN approved_plans p"
                " ON p.assignee = b.assignee AND p.day = b.day"
                " WHERE b.issue_id = %s"
                " ORDER BY b.day DESC, p.saved_at DESC, b.assignee",
                (issue_id,),
            ).fetchall()
        return [
            PlanBlock(assignee=row[0], day=row[1], block=CalendarBlock(*row[2:]))
            for row in rows
        ]

    def set_remaining(self, assignee: str, issue_id: str, percent: int) -> None:
        check_remaining(percent)
        with self._transaction() as conn:
            conn.execute(
                "INSERT INTO remaining_work (assignee, issue_id, remaining_percent)"
                " VALUES (%s, %s, %s) ON CONFLICT (assignee, issue_id)"
                " DO UPDATE SET remaining_percent = EXCLUDED.remaining_percent",
                (assignee, issue_id, percent),
            )

    def clear_remaining(self, assignee: str, issue_id: str) -> None:
        with self._transaction() as conn:
            conn.execute(
                "DELETE FROM remaining_work WHERE assignee = %s AND issue_id = %s",
                (assignee, issue_id),
            )

    def get_remaining(self, assignee: str) -> dict[str, int]:
        with self._transaction() as conn:
            rows = conn.execute(
                "SELECT issue_id, remaining_percent FROM remaining_work"
                " WHERE assignee = %s ORDER BY issue_id",
                (assignee,),
            ).fetchall()
        return {issue_id: percent for issue_id, percent in rows}

    def log_progress(self, entry: ProgressEntry) -> None:
        with self._transaction() as conn:
            conn.execute(
                "INSERT INTO progress_log (assignee, day, issue_id,"
                " remaining_percent, recorded_at, applied)"
                " VALUES (%s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (assignee, day, issue_id) DO UPDATE SET"
                " remaining_percent = EXCLUDED.remaining_percent,"
                " recorded_at = EXCLUDED.recorded_at,"
                " applied = EXCLUDED.applied",
                (
                    entry.assignee,
                    entry.day,
                    entry.issue_id,
                    entry.remaining_percent,
                    entry.recorded_at,
                    entry.applied,
                ),
            )

    def mark_applied(self, assignee: str, day: date, issue_id: str) -> bool:
        with self._transaction() as conn:
            cursor = conn.execute(
                "UPDATE progress_log SET applied = true"
                " WHERE assignee = %s AND day = %s AND issue_id = %s",
                (assignee, day, issue_id),
            )
            return cursor.rowcount == 1

    def get_log(self, assignee: str, day: date) -> list[ProgressEntry]:
        with self._transaction() as conn:
            rows = conn.execute(
                "SELECT assignee, day, issue_id, remaining_percent, recorded_at,"
                " applied FROM progress_log WHERE assignee = %s AND day = %s"
                " ORDER BY issue_id",
                (assignee, day),
            ).fetchall()
        return [ProgressEntry(*row) for row in rows]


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
