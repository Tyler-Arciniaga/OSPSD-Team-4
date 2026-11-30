"""Shared fixtures.

Tests that need a real Postgres take the `postgres_url` fixture. It reads
TEST_STATE_DB_URL (for example the database docker-compose.yml starts) and
empties every table in it before each test (`empty_postgres_url` drops
them), so point it only at a database you can throw away. Without it those
tests are skipped, unless REQUIRE_POSTGRES_TESTS=1 (set in CI), which makes
a missing database a failure instead.
"""

import os

import psycopg
import pytest
from psycopg import sql

from ospsd_team4_product.config import (
    LEGACY_PROVIDER_VARIABLES,
    SHARED_CREDENTIAL_VARIABLES,
)
from ospsd_team4_product.store import PostgresStateStore
from tests import app_support

TEST_DB_VARIABLE = "TEST_STATE_DB_URL"
REQUIRE_VARIABLE = "REQUIRE_POSTGRES_TESTS"
MIGRATIONS_TABLE = "schema_migrations"


def _test_db_url() -> str:
    url = os.environ.get(TEST_DB_VARIABLE)
    if url:
        return url
    if os.environ.get(REQUIRE_VARIABLE) == "1":
        pytest.fail(f"{REQUIRE_VARIABLE}=1 but {TEST_DB_VARIABLE} is not set")
    pytest.skip(f"set {TEST_DB_VARIABLE} to run the Postgres tests")


def _tables(conn: psycopg.Connection) -> list[str]:
    """Every table in the test database's schema. The migrations create them
    (schema.py), so a new migration needs no change here."""
    rows = conn.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()"
    ).fetchall()
    return [row[0] for row in rows]


def _names(tables: list[str]) -> sql.Composed:
    return sql.SQL(", ").join(sql.Identifier(table) for table in tables)


@pytest.fixture
def postgres_url() -> str:
    """A Postgres URL whose store tables exist and are empty."""
    url = _test_db_url()
    PostgresStateStore.connect(url, min_size=1, max_size=1).close()
    with psycopg.connect(url) as conn:
        data = [table for table in _tables(conn) if table != MIGRATIONS_TABLE]
        conn.execute(sql.SQL("TRUNCATE {} CASCADE").format(_names(data)))
    return url


@pytest.fixture
def empty_postgres_url() -> str:
    """A Postgres URL with no tables at all, like a new database."""
    url = _test_db_url()
    with psycopg.connect(url) as conn:
        tables = _tables(conn)
        if tables:
            conn.execute(sql.SQL("DROP TABLE {} CASCADE").format(_names(tables)))
    return url


@pytest.fixture(autouse=True)
def fresh_fake_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    """New fake connectors (and so new fake provider accounts) for every
    test, and none of the variables startup refuses (config.py) leaking in
    from the developer's environment."""
    app_support.reset()
    for variable in SHARED_CREDENTIAL_VARIABLES + LEGACY_PROVIDER_VARIABLES:
        monkeypatch.delenv(variable, raising=False)
