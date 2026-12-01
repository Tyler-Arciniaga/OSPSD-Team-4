"""Migration 6 (#109): the state tables are keyed by `user_id`.

A database at the previous release has the `assignee`-keyed tables and some
rows. Starting the new release replaces the tables and discards those rows
(they have no owner to migrate to); starting again, or starting several
instances together, changes nothing more.
"""

import uuid
from datetime import date

import psycopg
import pytest

from ospsd_team4_product.auth.store import PostgresAuthStore
from ospsd_team4_product.schema import MIGRATIONS
from ospsd_team4_product.store import CalendarBlock, PostgresStateStore, migrate
from tests.test_store import run_concurrently

USER_KEYED_MIGRATION = 6
DAY = date(2026, 11, 30)
STATE_TABLES = ("approved_plans", "plan_blocks", "remaining_work", "progress_log")
BLOCK = CalendarBlock(
    issue_id="card-1",
    title="Write the tests",
    start="2026-11-30T09:00:00-05:00",
    end="2026-11-30T10:30:00-05:00",
    event_id="event-1",
)


def versions(url: str) -> list[int]:
    with psycopg.connect(url) as conn:
        rows = conn.execute("SELECT version FROM schema_migrations ORDER BY 1")
        return [row[0] for row in rows.fetchall()]


def columns(url: str, table: str) -> set[str]:
    with psycopg.connect(url) as conn:
        rows = conn.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = current_schema() AND table_name = %s",
            (table,),
        ).fetchall()
    return {row[0] for row in rows}


def counts(url: str) -> dict[str, int]:
    with psycopg.connect(url) as conn:
        return {
            table: conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]  # type: ignore[index]
            for table in STATE_TABLES
        }


@pytest.fixture
def version_one_database(empty_postgres_url: str) -> str:
    """A database as the previous release left it: migrations 1 to 5 applied,
    and `assignee`-keyed rows in every state table."""
    with psycopg.connect(empty_postgres_url) as conn:
        migrate(conn, MIGRATIONS[: USER_KEYED_MIGRATION - 1])
        conn.execute(
            "INSERT INTO approved_plans (assignee, day) VALUES ('tyler', %s)", (DAY,)
        )
        conn.execute(
            "INSERT INTO plan_blocks VALUES"
            " ('tyler', %s, 0, 'card-1', 't', 's', 'e', 'ev')",
            (DAY,),
        )
        conn.execute("INSERT INTO remaining_work VALUES ('tyler', 'card-1', 50)")
        conn.execute(
            "INSERT INTO progress_log (assignee, day, issue_id, remaining_percent,"
            " recorded_at) VALUES ('tyler', %s, 'card-1', 50, now())",
            (DAY,),
        )
    assert versions(empty_postgres_url) == list(range(1, USER_KEYED_MIGRATION))
    assert counts(empty_postgres_url) == dict.fromkeys(STATE_TABLES, 1)
    return empty_postgres_url


def test_startup_migrates_assignee_tables_to_user_id_and_drops_the_old_rows(
    version_one_database: str,
) -> None:
    url = version_one_database

    PostgresStateStore.connect(url, min_size=1, max_size=1).close()

    assert versions(url) == list(range(1, len(MIGRATIONS) + 1))
    for table in STATE_TABLES:
        found = columns(url, table)
        assert "user_id" in found, table
        assert "assignee" not in found, table
    assert counts(url) == dict.fromkeys(STATE_TABLES, 0)


def test_a_second_startup_changes_nothing(version_one_database: str) -> None:
    url = version_one_database
    first = PostgresStateStore.connect(url, min_size=1, max_size=1)
    tyler: uuid.UUID = PostgresAuthStore(first.pool).upsert_user("user_t", "Tyler").id
    first.save_plan(tyler, DAY, [BLOCK])
    first.close()
    with psycopg.connect(url) as conn:
        applied = conn.execute("SELECT * FROM schema_migrations ORDER BY 1").fetchall()

    second = PostgresStateStore.connect(url, min_size=1, max_size=1)
    try:
        assert second.get_plan(tyler, DAY) == (BLOCK,)
    finally:
        second.close()

    with psycopg.connect(url) as conn:
        assert (
            conn.execute("SELECT * FROM schema_migrations ORDER BY 1").fetchall()
            == applied
        )
    assert counts(url)["approved_plans"] == 1


def test_instances_starting_together_migrate_exactly_once(
    version_one_database: str,
) -> None:
    url = version_one_database
    opened: list[PostgresStateStore] = []

    def start(_: int) -> None:
        opened.append(PostgresStateStore.connect(url, min_size=1, max_size=1))

    try:
        assert run_concurrently(5, start) == []

        assert versions(url) == list(range(1, len(MIGRATIONS) + 1))
        with psycopg.connect(url) as conn:
            [(times,)] = conn.execute(
                "SELECT count(*) FROM schema_migrations WHERE version = %s",
                (USER_KEYED_MIGRATION,),
            ).fetchall()
        assert times == 1
        assert counts(url) == dict.fromkeys(STATE_TABLES, 0)
        # Every instance works on the one new schema, and none dropped
        # another's rows after starting.
        tyler = PostgresAuthStore(opened[0].pool).upsert_user("user_t", "Tyler").id
        opened[0].save_plan(tyler, DAY, [BLOCK])
        assert all(store.get_plan(tyler, DAY) == (BLOCK,) for store in opened)
    finally:
        for store in opened:
            store.close()
