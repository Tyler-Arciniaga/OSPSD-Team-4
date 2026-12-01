"""The migrations (schema.py) and how the store applies them (store.migrate).

The pinned digests keep released migrations from being edited: a database
that already applied one would never see the edit. To change the schema,
append a migration and add its digest here.
"""

import hashlib
from datetime import date

import psycopg
import pytest

from ospsd_team4_product.schema import MIGRATIONS
from ospsd_team4_product.store import CalendarBlock, PostgresStateStore, migrate

RELEASED = (
    # 1. state tables
    "a5edecc4e0ddd9fc118e48db5340ed81670ef2ffb388e9e8cedddd0a67c9663c",
    # 2. sign-in tables (#107)
    "7fff6399a1b376be477186903d2f1f983da81e2ca6842dedb0bddb52497e7a68",
    # 3. connection tables (#111)
    "fa6ddebd85911ddd96c124e099e09898aadd1a6ca3acfcb88ec69bf6f7188f50",
    # 4. approved_plans.user_id (#111)
    "ed9e375ecaff589d206d33391d93c7d664c49e9141e94dbce94c157c9093b305",
    # 5. rate limits (#117)
    "979e25e024874029002ee756a3e7dc63a84e4bbd7e41df25058df20546e0fee1",
)

DAY = date(2026, 11, 30)
BLOCK = CalendarBlock(
    issue_id="card-1",
    title="Write the tests",
    start="2026-11-30T09:00:00-05:00",
    end="2026-11-30T10:30:00-05:00",
    event_id="event-1",
)


def test_released_migrations_are_never_edited() -> None:
    digests = tuple(hashlib.sha256(sql.encode()).hexdigest() for sql in MIGRATIONS)
    assert digests[: len(RELEASED)] == RELEASED
    assert len(digests) == len(RELEASED), "add the new migration's digest here"


def versions(url: str) -> list[int]:
    with psycopg.connect(url) as conn:
        rows = conn.execute("SELECT version FROM schema_migrations ORDER BY 1")
        return [row[0] for row in rows.fetchall()]


def connect(url: str) -> PostgresStateStore:
    return PostgresStateStore.connect(url, min_size=1, max_size=1)


def test_a_new_database_gets_every_migration(empty_postgres_url: str) -> None:
    connect(empty_postgres_url).close()

    assert versions(empty_postgres_url) == list(range(1, len(MIGRATIONS) + 1))


def test_starting_again_applies_nothing_twice(empty_postgres_url: str) -> None:
    connect(empty_postgres_url).close()
    connect(empty_postgres_url).close()

    assert versions(empty_postgres_url) == list(range(1, len(MIGRATIONS) + 1))


def test_a_database_from_before_migrations_keeps_its_data(
    empty_postgres_url: str,
) -> None:
    """Production today: the state tables exist, `schema_migrations` does not."""
    with psycopg.connect(empty_postgres_url) as conn:
        conn.execute(MIGRATIONS[0])
    first = connect(empty_postgres_url)
    first.save_plan("tyler", DAY, [BLOCK])
    first.close()
    with psycopg.connect(empty_postgres_url) as conn:
        conn.execute("DROP TABLE schema_migrations")
        conn.execute("ALTER TABLE approved_plans DROP COLUMN user_id")
        for table in (
            "rate_limits",
            "connect_requests",
            "provider_connections",
            "login_codes",
            "auth_requests",
            "sessions",
            "users",
        ):
            conn.execute(f"DROP TABLE {table}")

    store = connect(empty_postgres_url)
    try:
        assert store.get_plan("tyler", DAY) == (BLOCK,)
    finally:
        store.close()
    assert versions(empty_postgres_url) == list(range(1, len(MIGRATIONS) + 1))


def test_an_older_database_gets_only_the_newer_migrations(
    empty_postgres_url: str,
) -> None:
    with psycopg.connect(empty_postgres_url) as conn:
        migrate(conn, MIGRATIONS[:-1])
    assert versions(empty_postgres_url) == list(range(1, len(MIGRATIONS)))

    connect(empty_postgres_url).close()

    assert versions(empty_postgres_url) == list(range(1, len(MIGRATIONS) + 1))


def test_a_rolled_back_release_runs_on_a_newer_database(
    empty_postgres_url: str,
) -> None:
    """A version this release does not know (a newer one ran) is left alone."""
    connect(empty_postgres_url).close()
    newer = len(MIGRATIONS) + 1
    with psycopg.connect(empty_postgres_url) as conn:
        conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (newer,))

    connect(empty_postgres_url).close()

    assert versions(empty_postgres_url)[-1] == newer


def test_a_failing_migration_applies_nothing(empty_postgres_url: str) -> None:
    with psycopg.connect(empty_postgres_url) as conn:
        migrate(conn, MIGRATIONS[:1])
    broken = (*MIGRATIONS[:1], "CREATE TABLE half_done (id int);", "NOT SQL")

    with pytest.raises(psycopg.Error), psycopg.connect(empty_postgres_url) as conn:
        migrate(conn, broken)

    assert versions(empty_postgres_url) == [1]
    with psycopg.connect(empty_postgres_url) as conn:
        found = conn.execute("SELECT to_regclass('half_done')").fetchone()
    assert found == (None,)
