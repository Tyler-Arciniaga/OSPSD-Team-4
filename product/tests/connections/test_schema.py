"""The connection tables, created by migration 3 (schema.py) on a
real Postgres (needs TEST_STATE_DB_URL, see tests/conftest.py)."""

import uuid
from collections.abc import Iterator

import psycopg
import pytest

from ospsd_team4_product.store import PostgresStateStore

INSERT_CONNECTION = """
INSERT INTO provider_connections
    (id, user_id, provider, status, external_account_id, account_label,
     access_ct, key_version)
VALUES (%s, %s, %s, %s, 'account', 'label', %s, %s)
"""


@pytest.fixture
def conn(postgres_url: str) -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    """A connection whose changes are rolled back."""
    with psycopg.connect(postgres_url) as connection:
        yield connection
        connection.rollback()


def add_user(conn: psycopg.Connection[tuple[object, ...]]) -> uuid.UUID:
    user_id = uuid.uuid4()
    conn.execute(
        "INSERT INTO users (id, clerk_user_id, display_name) VALUES (%s, %s, %s)",
        (user_id, f"user_{user_id.hex}", "Test User"),
    )
    return user_id


def add_session(
    conn: psycopg.Connection[tuple[object, ...]], user_id: uuid.UUID
) -> uuid.UUID:
    session_id = uuid.uuid4()
    conn.execute(
        "INSERT INTO sessions (id, user_id, access_hash, access_expires_at,"
        " refresh_hash, refresh_expires_at, authenticated_at, created_at,"
        " last_used_at) VALUES (%s, %s, %s, now() + interval '1 hour', %s,"
        " now() + interval '30 days', now(), now(), now())",
        (session_id, user_id, uuid.uuid4().bytes * 2, uuid.uuid4().bytes * 2),
    )
    return session_id


def add_connection(
    conn: psycopg.Connection[tuple[object, ...]],
    user_id: uuid.UUID,
    provider: str = "trello",
    *,
    status: str = "active",
    access_ct: bytes | None = b"ciphertext",
    key_version: int | None = 1,
) -> None:
    conn.execute(
        INSERT_CONNECTION,
        (uuid.uuid4(), user_id, provider, status, access_ct, key_version),
    )


def test_startup_creates_the_tables_and_is_repeatable(postgres_url: str) -> None:
    PostgresStateStore.connect(postgres_url, min_size=1, max_size=1).close()
    PostgresStateStore.connect(postgres_url, min_size=1, max_size=1).close()
    with psycopg.connect(postgres_url) as conn:
        rows = conn.execute(
            "SELECT table_name FROM information_schema.tables"
            " WHERE table_name IN ('users', 'provider_connections', 'connect_requests')"
        ).fetchall()
    assert {row[0] for row in rows} == {
        "users",
        "provider_connections",
        "connect_requests",
    }


def test_a_connection_needs_an_existing_user(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        add_connection(conn, uuid.uuid4())


def test_deleting_a_user_deletes_their_connections(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    alice, bob = add_user(conn), add_user(conn)
    add_connection(conn, alice)
    add_connection(conn, bob)

    conn.execute("DELETE FROM users WHERE id = %s", (alice,))

    rows = conn.execute(
        "SELECT user_id FROM provider_connections WHERE user_id IN (%s, %s)",
        (alice, bob),
    ).fetchall()
    assert rows == [(bob,)]


def test_one_connection_per_user_and_provider(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    alice, bob = add_user(conn), add_user(conn)
    add_connection(conn, alice, "trello")
    add_connection(conn, alice, "dropbox")
    add_connection(conn, bob, "trello")

    with pytest.raises(psycopg.errors.UniqueViolation):
        add_connection(conn, alice, "trello")


@pytest.mark.parametrize("provider", ["github", "linear", "Trello", ""])
def test_only_the_three_providers_are_accepted(
    conn: psycopg.Connection[tuple[object, ...]], provider: str
) -> None:
    alice = add_user(conn)
    with pytest.raises(psycopg.errors.CheckViolation):
        add_connection(conn, alice, provider)


def test_an_active_row_needs_ciphertext_and_a_reconnect_row_does_not(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    alice = add_user(conn)
    add_connection(conn, alice, "dropbox", status="reconnect_required", access_ct=None)
    with pytest.raises(psycopg.errors.CheckViolation):
        add_connection(conn, alice, "trello", access_ct=None, key_version=None)


def test_connect_requests_belong_to_a_user_and_a_known_provider(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    alice = add_user(conn)
    session = add_session(conn, alice)
    insert = (
        "INSERT INTO connect_requests"
        " (state_hash, user_id, session_id, provider, pkce_verifier, expires_at)"
        " VALUES (%s, %s, %s, %s, 'verifier', now() + interval '10 minutes')"
    )
    conn.execute(insert, (b"hash-1", alice, session, "google_calendar"))

    with pytest.raises(psycopg.errors.UniqueViolation), conn.transaction():
        conn.execute(insert, (b"hash-1", alice, session, "dropbox"))
    with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
        conn.execute(insert, (b"hash-2", alice, session, "github"))
    with pytest.raises(psycopg.errors.ForeignKeyViolation), conn.transaction():
        conn.execute(insert, (b"hash-3", uuid.uuid4(), session, "trello"))

    conn.execute("DELETE FROM users WHERE id = %s", (alice,))
    remaining = conn.execute(
        "SELECT count(*) FROM connect_requests WHERE user_id = %s", (alice,)
    ).fetchone()
    assert remaining == (0,)


def test_a_connect_request_needs_an_existing_session(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    alice = add_user(conn)
    insert = (
        "INSERT INTO connect_requests"
        " (state_hash, user_id, session_id, provider, pkce_verifier, expires_at)"
        " VALUES (%s, %s, %s, 'trello', 'verifier', now() + interval '10 minutes')"
    )

    with pytest.raises(psycopg.errors.ForeignKeyViolation), conn.transaction():
        conn.execute(insert, (b"hash-1", alice, uuid.uuid4()))

    # Control: with a real session it is stored.
    conn.execute(insert, (b"hash-2", alice, add_session(conn, alice)))


def test_deleting_a_session_deletes_only_its_connect_requests(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    alice = add_user(conn)
    laptop, phone = add_session(conn, alice), add_session(conn, alice)
    insert = (
        "INSERT INTO connect_requests"
        " (state_hash, user_id, session_id, provider, pkce_verifier, expires_at)"
        " VALUES (%s, %s, %s, 'trello', 'verifier', now() + interval '10 minutes')"
    )
    conn.execute(insert, (b"from-laptop", alice, laptop))
    conn.execute(insert, (b"from-phone", alice, phone))

    conn.execute("DELETE FROM sessions WHERE id = %s", (laptop,))

    rows = conn.execute(
        "SELECT state_hash FROM connect_requests WHERE user_id = %s", (alice,)
    ).fetchall()
    assert rows == [(b"from-phone",)]
