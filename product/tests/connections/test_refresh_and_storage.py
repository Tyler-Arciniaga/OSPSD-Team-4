"""Refresh through the running app, the cross-instance refresh lock, tokens
at rest in Postgres, key rotation, restart, and the startup guard against
shared developer credentials (#111 acceptance criteria)."""

import logging
import threading
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any, ClassVar

import psycopg
import pytest
from fastapi.testclient import TestClient
from scripts import rotate_token_key

from ospsd_team4_product.auth.store import PostgresAuthStore
from ospsd_team4_product.config import SHARED_CREDENTIAL_VARIABLES, ConfigError
from ospsd_team4_product.connections.connector import (
    REFRESH_TIMEOUT,
    ConnectorSet,
    ProviderTemporarilyUnavailable,
    TokenSet,
)
from ospsd_team4_product.connections.crypto import (
    DecryptionFailed,
    new_key_entry,
    parse_keys,
)
from ospsd_team4_product.connections.repository import REFRESH_LOCK_WAIT
from ospsd_team4_product.connections.service import (
    REFRESH_MARGIN,
    RepositoryConnectionService,
)
from ospsd_team4_product.connections.store import PostgresConnectionRepository
from ospsd_team4_product.fakes.connection_repository import (
    InMemoryConnectionRepository,
)
from ospsd_team4_product.fakes.connectors import fake_connectors
from ospsd_team4_product.main import app
from ospsd_team4_product.store import (
    CONNECT_TIMEOUT_SECONDS,
    UNAVAILABLE,
    PostgresStateStore,
    StoreError,
)
from tests import app_support
from tests.connections.api import Api
from tests.connections.support import Clock, complete_oauth

# Puts a 1-hour access token inside the refresh margin.
INTO_MARGIN = timedelta(hours=1) - REFRESH_MARGIN + timedelta(seconds=1)


@pytest.fixture
def alice(api: Api) -> Api:
    api.sign_in("alice")
    api.connect("alice", "trello")
    return api


def tokens(api: Api) -> TokenSet:
    record = api.record("alice", "trello")
    assert record is not None and record.tokens is not None
    return record.tokens


def all_bytes(row: tuple[Any, ...]) -> bytes:
    """Every column of a raw row, as bytes, for searching."""
    return b"\x00".join(
        bytes(value) if isinstance(value, (bytes, memoryview)) else str(value).encode()
        for value in row
    )


# Refresh through the app


def test_an_expiring_token_is_refreshed_once_and_saved(alice: Api) -> None:
    before = tokens(alice)
    alice.clock.advance(seconds=INTO_MARGIN.total_seconds())
    server = alice.connector("trello").server

    assert alice.issue_status("alice").status_code == 200

    after = tokens(alice)
    assert server.calls("refresh") == 1
    assert after.access_token != before.access_token
    assert after.refresh_token not in (None, before.refresh_token)  # rotated
    if alice.db_url is not None:
        raw = all_bytes(alice.raw_rows()[0])
        for value in (after.access_token, after.refresh_token):
            assert value is not None and value.encode() not in raw

    assert alice.issue_status("alice").status_code == 200
    assert server.calls("refresh") == 1  # the new token was used as it is


def test_invalid_grant_requires_reconnecting(
    alice: Api, caplog: pytest.LogCaptureFixture
) -> None:
    alice.clock.advance(seconds=INTO_MARGIN.total_seconds())
    alice.connector("trello").server.fail_next("refresh", "invalid_grant")

    response = alice.issue_status("alice")

    assert response.status_code == 409
    body = response.json()
    assert body["failed_step"] == "find_issue"
    assert body["error"]["code"] == "reconnect_required"
    assert body["error"]["details"] == {"provider": "trello", "reason": "revoked"}
    record = alice.record("alice", "trello")
    assert record is not None
    assert record.status == "reconnect_required" and record.tokens is None
    if alice.db_url is not None:
        row = alice.raw_row("alice", "trello")
        assert row is not None
        assert row["access_ct"] is None and row["refresh_ct"] is None
    assert "security event: trello refresh token rejected" in caplog.text
    listed = {
        c["provider"]: c["status"]
        for c in alice.connections("alice").json()["connections"]
    }
    assert listed["trello"] == "reconnect_required"


def test_a_transient_refresh_failure_is_retryable_and_changes_nothing(
    alice: Api,
) -> None:
    alice.clock.advance(seconds=INTO_MARGIN.total_seconds())
    before = alice.raw_row("alice", "trello") if alice.db_url else None
    record_before = alice.record("alice", "trello")
    alice.connector("trello").server.outage = True

    response = alice.issue_status("alice")

    assert response.status_code == 502
    error = response.json()["error"]
    assert error["code"] == "provider_error"
    assert error["retryable"] is True
    assert alice.record("alice", "trello") == record_before
    if alice.db_url is not None:
        assert alice.raw_row("alice", "trello") == before


def test_a_state_store_failure_reading_connections_is_retryable(
    alice: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unavailable(*args: object) -> None:
        raise StoreError(UNAVAILABLE, cause="OperationalError")

    monkeypatch.setattr(alice.service._repository, "get", unavailable)

    response = alice.issue_status("alice")

    assert response.status_code == 500
    error = response.json()["error"]
    assert error["code"] == "internal_error"
    assert error["step"] == "find_issue"
    assert error["retryable"] is True
    assert error["message"] == "Your connections could not be read. Try again later."


def test_after_a_restart_the_stored_connection_is_used(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    if api.db_url is None:
        pytest.skip("the in-memory store does not survive a restart")
    api.sign_in("alice")
    api.connect("alice", "trello")
    headers = api.headers("alice")
    calls = api.connector("trello").server.calls("token")
    api.client.__exit__(None, None, None)  # shutdown: a new lifespan follows

    with TestClient(app) as client:
        restarted = Api(client=client, clock=api.clock, db_url=api.db_url)
        restarted.started()
        response = client.get(
            "/v1/issue-status", params={"issue_id": "demo-1"}, headers=headers
        )

    assert response.status_code == 200
    assert response.json()["status"] == "no_approved_plan"
    assert api.connector("trello").server.calls("token") == calls  # no reconnect


# Tokens at rest


def test_no_plaintext_token_is_stored(api: Api) -> None:
    if api.db_url is None:
        pytest.skip("Postgres only: the in-memory repository is unencrypted")
    api.sign_in("alice")
    api.connect_all("alice")
    known = {
        secret
        for provider in ("trello", "google_calendar", "dropbox")
        for secret in api.connector(provider).server.secrets_seen
    }

    rows = api.raw_rows()

    assert len(rows) == 3
    for row in rows:
        raw = all_bytes(row)
        for secret in known:
            assert secret.encode() not in raw


@pytest.fixture
def pool(postgres_url: str) -> Iterator[PostgresStateStore]:
    store = PostgresStateStore.connect(postgres_url, min_size=1, max_size=4)
    yield store
    store.close()


def make_user(store: PostgresStateStore, name: str) -> uuid.UUID:
    return PostgresAuthStore(store.pool).upsert_user(f"user_{name}", name).id


def test_a_ciphertext_moved_to_another_row_does_not_decrypt(
    pool: PostgresStateStore, postgres_url: str
) -> None:
    clock = Clock()
    fakes = fake_connectors(now=clock)
    repository = PostgresConnectionRepository(
        pool.pool, parse_keys(app_support.TEST_KEYS)
    )
    service = RepositoryConnectionService(repository, fakes.connector_set(), now=clock)
    alice, bob = make_user(pool, "alice"), make_user(pool, "bob")
    for user, name in ((alice, "alice"), (bob, "bob")):
        service.record_connection(user, "trello", complete_oauth(fakes.trello, name))
    with psycopg.connect(postgres_url) as conn:
        conn.execute(
            "UPDATE provider_connections SET access_ct ="
            " (SELECT access_ct FROM provider_connections WHERE user_id = %s)"
            " WHERE user_id = %s",
            (alice, bob),
        )

    # Read as needing a reconnect, never used as Alice's token in Bob's row.
    moved = repository.get(bob, "trello")
    assert moved is not None
    assert moved.status == "reconnect_required" and moved.tokens is None
    assert repository.get(alice, "trello") is not None
    # Key rotation reads strictly: it refuses rather than skipping the row.
    with pytest.raises(DecryptionFailed):
        repository._codec.record(_raw(postgres_url, bob), strict=True)


def _raw(postgres_url: str, user_id: uuid.UUID) -> Any:
    with psycopg.connect(postgres_url) as conn:
        return conn.execute(
            "SELECT id, user_id, provider, status, external_account_id,"
            " account_label, scopes, settings, access_ct, refresh_ct, key_version,"
            " access_expires_at, created_at, updated_at FROM provider_connections"
            " WHERE user_id = %s",
            (user_id,),
        ).fetchone()


def test_a_lost_key_asks_every_user_to_reconnect(
    api: Api, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """DESIGN.md "Token encryption": a lost key means every user reconnects.
    Nothing is deleted, so restoring the key would restore the connections."""
    if api.db_url is None:
        pytest.skip("Postgres only: the in-memory repository is unencrypted")
    api.sign_in("alice")
    api.connect("alice", "trello")
    headers = api.headers("alice")
    api.client.__exit__(None, None, None)
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEYS", new_key_entry(2))  # key 1 is gone

    with TestClient(app) as client:
        restarted = Api(client=client, clock=api.clock, db_url=api.db_url)
        restarted.started()
        restarted.users["alice"] = api.users["alice"]
        listed = {
            c["provider"]: c["status"]
            for c in client.get("/v1/connections", headers=headers).json()[
                "connections"
            ]
        }
        status = client.get(
            "/v1/issue-status", params={"issue_id": "demo-1"}, headers=headers
        )
        assert restarted.raw_row("alice", "trello") is not None  # nothing destroyed
        disconnected = client.delete("/v1/connections/trello", headers=headers)
        reconnected = restarted.connect("alice", "trello")

    assert listed["trello"] == "reconnect_required"
    assert status.status_code == 409
    assert status.json()["error"]["details"] == {
        "provider": "trello",
        "reason": "revoked",
    }
    assert disconnected.status_code == 200
    assert disconnected.json()["revoked_at_provider"] is False
    assert reconnected.status_code == 200
    assert any(
        "connection_undecryptable" in record.getMessage() for record in caplog.records
    )


def test_rotation_refuses_a_row_it_cannot_decrypt(
    pool: PostgresStateStore, postgres_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    clock = Clock()
    fakes = fake_connectors(now=clock)
    lost_key = new_key_entry(1)
    old = PostgresConnectionRepository(pool.pool, parse_keys(lost_key))
    service = RepositoryConnectionService(old, fakes.connector_set(), now=clock)
    service.record_connection(
        make_user(pool, "alice"), "trello", complete_oauth(fakes.trello, "a")
    )

    status = rotate_token_key.main(
        {"STATE_DB_URL": postgres_url, "TOKEN_ENCRYPTION_KEYS": new_key_entry(2)}
    )

    assert status == 1
    assert "did not decrypt" in capsys.readouterr().err


def test_rotation_re_encrypts_every_row_under_the_new_key(
    pool: PostgresStateStore, postgres_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    clock = Clock()
    fakes = fake_connectors(now=clock)
    old_key = new_key_entry(1)
    new_key = new_key_entry(2)
    old = PostgresConnectionRepository(pool.pool, parse_keys(old_key))
    service = RepositoryConnectionService(old, fakes.connector_set(), now=clock)
    users = [make_user(pool, name) for name in ("alice", "bob")]
    for user in users:
        service.record_connection(
            user, "trello", complete_oauth(fakes.trello, str(user))
        )
        service.record_connection(
            user, "dropbox", complete_oauth(fakes.dropbox, str(user))
        )
    before = {user: old.get(user, "trello") for user in users}

    status = rotate_token_key.main(
        {"STATE_DB_URL": postgres_url, "TOKEN_ENCRYPTION_KEYS": f"{new_key},{old_key}"}
    )

    assert status == 0
    assert "Re-encrypted 4 connection(s) under key 2" in capsys.readouterr().out
    with psycopg.connect(postgres_url) as conn:
        versions = conn.execute(
            "SELECT key_version FROM provider_connections"
        ).fetchall()
    assert versions == [(2,)] * 4
    only_new = PostgresConnectionRepository(pool.pool, parse_keys(new_key))
    for user in users:
        assert only_new.get(user, "trello") == before[user]
        assert only_new.get(user, "dropbox") is not None
    assert (
        rotate_token_key.main(
            {"STATE_DB_URL": postgres_url, "TOKEN_ENCRYPTION_KEYS": new_key}
        )
        == 0
    )
    for secret in (old_key, new_key):
        assert secret.split(":")[1] not in capsys.readouterr().out


# Cross-instance refresh coordination


class UnlockedRepository(PostgresConnectionRepository):
    """Test-only: the refresh lock removed, to show the race it prevents."""

    _LOCK_CLAUSE: ClassVar[str] = ""


class MeetingConnector:
    """Delegates to a fake connector; `refresh` first waits (up to 2 s) for
    the other instance to reach `refresh` too, so without the lock both
    refresh, and with it the second never gets there while the first holds
    the lock."""

    def __init__(self, inner: Any, barrier: threading.Barrier) -> None:
        self._inner = inner
        self._barrier = barrier

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def refresh(self, tokens: TokenSet) -> TokenSet:
        try:
            self._barrier.wait(timeout=2)
        except threading.BrokenBarrierError:
            pass
        return self._inner.refresh(tokens)  # type: ignore[no-any-return]


def refresh_on_two_instances(
    postgres_url: str, repository_class: type[PostgresConnectionRepository]
) -> tuple[int, list[object]]:
    clock = Clock()
    fakes = fake_connectors(now=clock)
    cipher = parse_keys(app_support.TEST_KEYS)
    barrier = threading.Barrier(2)
    connectors = ConnectorSet(
        trello=MeetingConnector(fakes.trello, barrier),
        google_calendar=fakes.google_calendar,
        dropbox=fakes.dropbox,
    )
    stores = [PostgresStateStore.connect(postgres_url) for _ in range(2)]
    try:
        services = [
            RepositoryConnectionService(
                repository_class(store.pool, cipher), connectors, now=clock
            )
            for store in stores
        ]
        alice = make_user(stores[0], "alice")
        services[0].record_connection(
            alice, "trello", complete_oauth(fakes.trello, "a")
        )
        clock.advance(INTO_MARGIN)

        def call(service: RepositoryConnectionService) -> object:
            try:
                return service.tokens(alice, "trello").access_token
            except Exception as exc:  # noqa: BLE001  (reported to the test)
                return exc

        with ThreadPoolExecutor(max_workers=2) as threads:
            results = list(threads.map(call, services))
        return fakes.trello.server.calls("refresh"), results
    finally:
        for store in stores:
            store.close()


def test_two_instances_refresh_exactly_once(postgres_url: str) -> None:
    refreshes, results = refresh_on_two_instances(
        postgres_url, PostgresConnectionRepository
    )

    assert refreshes == 1
    assert all(isinstance(result, str) for result in results), results
    assert results[0] == results[1]


def test_without_the_lock_both_instances_refresh(postgres_url: str) -> None:
    """The control: the test above detects the race."""
    refreshes, _ = refresh_on_two_instances(postgres_url, UnlockedRepository)

    assert refreshes == 2


# No shared developer credential


@pytest.mark.parametrize("variable", SHARED_CREDENTIAL_VARIABLES)
def test_startup_refuses_a_shared_credential(
    variable: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    for name, value in app_support.FAKES.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(variable, "developer-secret-value-123")

    with pytest.raises(ConfigError, match=f"^{variable} is set"), TestClient(app):
        pass

    assert "developer-secret-value-123" not in caplog.text


# Bounding the refresh lock


def test_a_refresh_gives_up_before_the_lock_wait_and_the_pool_wait() -> None:
    """A refresh holds its row lock and a pooled connection, and waiters hold
    one each: a refresh must end before waiters give up, and waiters must
    give up before another user's request would wait for the pool."""
    assert REFRESH_TIMEOUT < REFRESH_LOCK_WAIT
    assert REFRESH_LOCK_WAIT < timedelta(seconds=CONNECT_TIMEOUT_SECONDS)


def held_refresh_times_out(service: RepositoryConnectionService, hold: Any) -> None:
    """While `hold` keeps Alice's row locked, her refresh gives up with a
    retryable error instead of waiting; nothing is refreshed or changed."""
    alice = ALICE_ID
    with hold:
        started = time.monotonic()
        with pytest.raises(ProviderTemporarilyUnavailable):
            service.tokens(alice, "trello")
        assert time.monotonic() - started < 2
    assert service.tokens(alice, "trello").access_token  # then it refreshes


ALICE_ID = uuid.uuid4()
SHORT_WAIT = timedelta(milliseconds=200)


def test_a_waiter_gives_up_on_a_held_refresh_lock_in_memory() -> None:
    clock = Clock()
    fakes = fake_connectors(now=clock)
    repository = InMemoryConnectionRepository(lock_wait=SHORT_WAIT)
    service = RepositoryConnectionService(repository, fakes.connector_set(), now=clock)
    service.record_connection(ALICE_ID, "trello", complete_oauth(fakes.trello, "a"))
    clock.advance(INTO_MARGIN)
    before = repository.get(ALICE_ID, "trello")

    held_refresh_times_out(service, repository.lock_for_refresh(ALICE_ID, "trello"))

    assert fakes.trello.server.calls("refresh") == 1  # only the one after
    assert before is not None


def test_a_waiter_gives_up_on_a_held_refresh_lock_in_postgres(
    pool: PostgresStateStore, postgres_url: str
) -> None:
    clock = Clock()
    fakes = fake_connectors(now=clock)
    repository = PostgresConnectionRepository(
        pool.pool, parse_keys(app_support.TEST_KEYS), lock_wait=SHORT_WAIT
    )
    service = RepositoryConnectionService(repository, fakes.connector_set(), now=clock)
    alice = make_user(pool, "alice")
    service.record_connection(alice, "trello", complete_oauth(fakes.trello, "a"))
    clock.advance(INTO_MARGIN)
    before = _raw(postgres_url, alice)

    # Another instance mid-refresh: its own connection holds the row lock.
    with psycopg.connect(postgres_url) as other, other.transaction():
        other.execute(
            "SELECT 1 FROM provider_connections WHERE user_id = %s FOR UPDATE",
            (alice,),
        )
        started = time.monotonic()
        with pytest.raises(ProviderTemporarilyUnavailable):
            service.tokens(alice, "trello")
        assert time.monotonic() - started < 2
        assert _raw(postgres_url, alice) == before
    assert fakes.trello.server.calls("refresh") == 0
    assert service.tokens(alice, "trello").access_token
    assert fakes.trello.server.calls("refresh") == 1
