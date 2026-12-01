"""Shared fixtures.

Tests that need a real Postgres take the `postgres_url` fixture. It reads
TEST_STATE_DB_URL (for example the database docker-compose.yml starts) and
empties every table in it before each test (`empty_postgres_url` drops
them), so point it only at a database you can throw away. Without it those
tests are skipped, unless REQUIRE_POSTGRES_TESTS=1 (set in CI), which makes
a missing database a failure instead.

`leak_scan` captures every log record (a handler on the root logger, at
DEBUG) and, at the end of the test, fails if any record holds a value the
test registered with `leak_scan.add(...)`: tokens, codes, verifiers, `state`,
client secrets, encryption keys, emails, display names. #119 reuses it.
"""

import logging
import os
from collections.abc import Iterable, Iterator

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


# The test client logs its own requests on these (httpx2 is what
# starlette.testclient uses here).
TEST_CLIENT_LOGGERS = ("httpx", "httpx2")


class LeakScanner(logging.Handler):
    """Keeps every log record; `assert_clean` scans them for secrets."""

    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.records: list[logging.LogRecord] = []
        self.values: set[str] = set()

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)

    def add(self, *values: str | Iterable[str] | None) -> None:
        """Values no record may contain (empty values are ignored)."""
        for value in values:
            if value is None:
                continue
            items = [value] if isinstance(value, str) else list(value)
            self.values.update(item for item in items if item)

    def leaks(self) -> list[tuple[str, str]]:
        """(logger name, leaked value) for each offending record.

        The test client's own request lines (httpx, `http://testserver/...`)
        are skipped: they are the test harness, not the service. The
        service's own requests (to Clerk, to providers) are scanned.
        """
        found = []
        for record in self.records:
            text = record.getMessage()
            if record.exc_info and not record.exc_text:
                text += logging.Formatter().formatException(record.exc_info)
            text += record.exc_text or ""
            if record.name in TEST_CLIENT_LOGGERS and "http://testserver" in text:
                continue
            found += [(record.name, value) for value in self.values if value in text]
        return found

    def assert_clean(self) -> None:
        leaks = self.leaks()
        # The values themselves are not printed: they are secrets.
        assert not leaks, f"secrets logged by: {sorted({name for name, _ in leaks})}"


@pytest.fixture
def leak_scan() -> Iterator[LeakScanner]:
    """Fails the test if any log record holds a value given to `add`."""
    scanner = LeakScanner()
    root = logging.getLogger()
    level = root.level
    root.addHandler(scanner)
    root.setLevel(logging.DEBUG)
    try:
        yield scanner
    finally:
        root.removeHandler(scanner)
        root.setLevel(level)
    scanner.assert_clean()
