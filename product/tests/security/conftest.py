"""The two-user security suite's rig (#119, Level 4.1 Verification).

`rig` drives the real app (`ospsd_team4_product.main.app`) with a fake Clerk
and the fake connectors, on the in-memory store and on Postgres
(TEST_STATE_DB_URL, as in tests/conftest.py). Two users, A ("alice") and B
("bob"), sign in through the full Clerk round trip and connect all three
providers over HTTP, each to their own fake accounts.

Two checks run for every test in this package, whether it uses the rig or
not:

- `leak_scan` (tests/conftest.py, #117): no log record holds a session token,
  login code, PKCE verifier, `state`, Clerk secret, provider secret (tokens,
  codes, client secrets) or the token encryption key. The rig registers them.
- Every HTTP response body the suite's client receives is scanned as it
  arrives (`BodyScanner`) for a provider token or secret, a Clerk secret or
  the encryption key, and the test fails at its end if one was found.

`Rig.snapshot` records what must not change when A acts on B's objects: B's
database rows, and B's fake-provider call counters and data.
"""

import logging
import uuid
from collections.abc import Callable, Generator, Iterable
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from starlette.types import ASGIApp

from ospsd_team4_product.connections.connector import PROVIDERS, Provider
from ospsd_team4_product.fakes import InMemoryAuthStore
from ospsd_team4_product.main import app
from tests import app_support
from tests.app_support import TEST_KEY, TEST_KEYS, SignedIn
from tests.auth.conftest import Auth
from tests.auth.conftest import Clock as AuthClock
from tests.auth.fake_clerk import FakeClerk
from tests.conftest import LeakScanner
from tests.connections.api import Api
from tests.connections.api import Clock as ApiClock

ALICE = "alice"
BOB = "bob"
DAY = "2026-12-01"
PLANNED_DAY = date(2026, 12, 1)
# Shorter values are not secrets: skipped, so one cannot match by chance.
MIN_SECRET_LENGTH = 8


class SharedClock(AuthClock, ApiClock):
    """One frozen clock for the sign-in harness, the connection harness, the
    app and the fake providers."""


class BodyScanner:
    """Keeps every response body; `leaks` names each response that held a
    value of `forbidden` (never the value itself: it is a secret).

    `forbidden` is read as each response arrives, so a value issued while
    serving it is covered. One issued later is not: the `state` in a connect
    URL reaches the fake provider only after the response that carried it.
    """

    def __init__(self, forbidden: Callable[[], Iterable[str]]) -> None:
        self.forbidden = forbidden
        self.bodies: list[str] = []
        self.leaks: list[str] = []

    def record(self, label: str, body: str) -> None:
        self.bodies.append(body)
        if any(
            len(value) >= MIN_SECRET_LENGTH and value in body
            for value in self.forbidden()
        ):
            self.leaks.append(label)

    def assert_clean(self) -> None:
        assert not self.leaks, f"a response body held a secret: {self.leaks}"


class RecordingClient(TestClient):
    """A test client that hands every response body to a BodyScanner."""

    def __init__(self, application: ASGIApp, scanner: BodyScanner) -> None:
        super().__init__(application)
        self.scanner = scanner

    def request(self, *args: Any, **kwargs: Any) -> Any:
        response = super().request(*args, **kwargs)
        label = f"{response.request.method} {response.request.url.path}"
        self.scanner.record(label, response.text)
        return response


@dataclass
class Snapshot:
    """What one user owns, to compare before and after another user acts."""

    rows: dict[str, list[Any]]
    calls: dict[str, Any]


@dataclass
class Rig:
    client: RecordingClient
    api: Api
    auth: Auth
    clock: SharedClock
    scanner: BodyScanner
    db_url: str | None
    tokens: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def app(self) -> Any:
        return self.client.app

    # Users

    def sign_in(self, name: str, *, connect: bool = True) -> dict[str, Any]:
        """`name` signs in through Clerk (the browser round trip, then the
        TUI's code exchange) and, if `connect`, connects every provider to
        the accounts `<name>-<provider>`. Returns the `/auth/token` body."""
        tui = self.auth.tui()
        query = self.auth.browser_sign_in(
            tui, sub=f"user_{name}", email=f"{name}@example.com", name=name
        )
        response = self.auth.remember(
            self.auth.token(query["code"], tui.verifier, tui.redirect_uri)
        )
        assert response.status_code == 200, response.text
        body: dict[str, Any] = response.json()
        self.tokens[name] = body
        self.api.users[name] = SignedIn(
            user_id=uuid.UUID(body["user"]["id"]), access_token=body["access_token"]
        )
        if connect:
            self.api.connect_all(name)
        return body

    def headers(self, name: str) -> dict[str, str]:
        return self.api.headers(name)

    def user_id(self, name: str) -> uuid.UUID:
        return self.api.user_id(name)

    # The app

    def restart(self) -> None:
        """Shut the app down and start a new lifespan on the same database
        and the same fake providers. Postgres only: memory does not survive."""
        assert self.db_url is not None
        self.client.__exit__(None, None, None)
        self.client = _start(self.scanner, self.auth.clerk, self.clock)
        self.api.client = self.client
        self.auth.client = self.client
        self.api.started()

    # What must not change

    def snapshot(self, name: str) -> Snapshot:
        """`name`'s database rows, and the call counters and data of their
        fake provider accounts. The token endpoints' counters are included;
        `introspect` is not, as it counts every user's requests."""
        calls: dict[str, Any] = {}
        for provider in PROVIDERS:
            resource = app_support.account(provider, f"{name}-{provider}")
            server = app_support.connector(provider).server
            calls[provider] = {
                "resource": resource.failures.total_calls(),
                "data": _data_of(provider, resource),
                "token": server.calls("token"),
                "refresh": server.calls("refresh"),
                "revoke": server.calls("revoke"),
            }
        return Snapshot(rows=self._rows_of(self.user_id(name)), calls=calls)

    def _rows_of(self, user_id: uuid.UUID) -> dict[str, list[Any]]:
        if self.db_url is None:
            return self._memory_rows_of(user_id)
        found: dict[str, list[Any]] = {}
        with psycopg.connect(self.db_url) as conn:
            tables = conn.execute(
                "SELECT table_name FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND column_name = 'user_id'"
            ).fetchall()
            for (table,) in [*tables, ("users",)]:
                column = "id" if table == "users" else "user_id"
                cursor = conn.execute(
                    f"SELECT * FROM {table} WHERE {column} = %s",
                    (user_id,),
                )
                found[table] = sorted(
                    (
                        tuple(bytes(v) if isinstance(v, memoryview) else v for v in row)
                        for row in cursor.fetchall()
                    ),
                    key=repr,
                )
        return found

    def _memory_rows_of(self, user_id: uuid.UUID) -> dict[str, list[Any]]:
        state = self.app.state
        store = state.auth.store
        assert isinstance(store, InMemoryAuthStore)
        found: dict[str, list[Any]] = {
            table: sorted(
                (row for row in rows if user_id in (row.get("user_id"), row.get("id"))),
                key=repr,
            )
            for table, rows in store.rows().items()
            if table != "auth_requests"
        }
        found["connections"] = [
            state.connections.record(user_id, provider) for provider in PROVIDERS
        ]
        found["plan"] = [state.store.get_plan(user_id, PLANNED_DAY)]
        found["remaining"] = [state.store.get_remaining(user_id)]
        found["log"] = [state.store.get_log(user_id, PLANNED_DAY)]
        found["approvals"] = [
            a for a in state.store.approvals() if a.user_id == user_id
        ]
        return found

    def connection_row(self, name: str, provider: Provider) -> dict[str, Any]:
        """The stored connection: the raw row on Postgres (ciphertext), the
        tokens and `updated_at` in memory."""
        if self.db_url is not None:
            row = self.api.raw_row(name, provider)
            assert row is not None
            return row
        record = self.api.record(name, provider)
        assert record is not None and record.tokens is not None
        return {
            "access_ct": record.tokens.access_token,
            "refresh_ct": record.tokens.refresh_token,
            "updated_at": record.updated_at,
        }

    def sessions_and_connections(self) -> tuple[int, int]:
        """How many session rows and connection rows exist, for everyone."""
        sessions = len(self.auth.rows("sessions"))
        if self.db_url is None:
            connections = sum(
                1
                for user in self.api.users.values()
                for provider in PROVIDERS
                if self.api.service.record(user.user_id, provider) is not None
            )
        else:
            connections = len(self.api.raw_rows())
        return sessions, connections


def provider_secrets() -> set[str]:
    """Everything the fake provider servers issued or were sent."""
    found: set[str] = set()
    for provider in PROVIDERS:
        found |= app_support.connector(provider).server.secrets_seen
    return found


def _data_of(provider: Provider, resource: Any) -> Any:
    if provider == "trello":
        return [issue.id for issue in resource.issues]
    if provider == "google_calendar":
        return {id_: event.title for id_, event in resource.events.items()}
    return dict(resource.files)


def _forbidden_in_bodies(clerk: FakeClerk, emails: set[str]) -> Callable[[], set[str]]:
    """Provider tokens and secrets, Clerk's secrets and the encryption key.
    Session tokens are not here (sign-in and refresh return them by design),
    nor are emails (not secrets)."""

    def forbidden() -> set[str]:
        return (
            {TEST_KEY, TEST_KEYS} | (clerk.secrets_seen - emails) | provider_secrets()
        )

    return forbidden


def _start(
    scanner: BodyScanner, clerk: FakeClerk, clock: SharedClock
) -> RecordingClient:
    client = RecordingClient(app, scanner)
    client.__enter__()
    state = client.app.state  # type: ignore[attr-defined]
    state.clock = clock
    state.auth.clerk.http.close()
    state.auth.clerk.http = clerk.client()
    return client


@pytest.fixture(autouse=True)
def _scan_logs(leak_scan: LeakScanner) -> None:
    """`leak_scan` for every test in the package (the rig registers the
    secrets, which only it knows)."""


@pytest.fixture(autouse=True)
def _scan_bodies(request: pytest.FixtureRequest) -> Generator[None]:
    """No response body held a secret, checked as the test ends."""
    yield
    used = request.node.funcargs.get("rig")
    if used is not None:
        used.scanner.assert_clean()


@pytest.fixture(params=["memory", "postgres"])
def rig(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    leak_scan: LeakScanner,
) -> Generator[Rig]:
    """A and B signed in and connected, on the store `request.param` names."""
    db_url = (
        request.getfixturevalue("postgres_url") if request.param == "postgres" else None
    )
    for name, value in app_support.FAKES.items():
        monkeypatch.setenv(name, value)
    if db_url is not None:
        monkeypatch.setenv("STATE_DB_URL", db_url)
    caplog.set_level(logging.DEBUG)
    clerk = FakeClerk()
    clock = SharedClock()
    emails = {f"{name}@example.com" for name in (ALICE, BOB)}
    scanner = BodyScanner(_forbidden_in_bodies(clerk, emails))
    with ExitStack() as stack:
        client = _start(scanner, clerk, clock)
        api = Api(client=client, clock=clock, db_url=db_url)
        api.started()
        auth = Auth(client=client, clerk=clerk, clock=clock, db_url=db_url)
        harness = Rig(client, api, auth, clock, scanner, db_url)
        # The client at shutdown: a restart replaces it.
        stack.callback(lambda: harness.client.__exit__(None, None, None))
        harness.sign_in(ALICE)
        harness.sign_in(BOB)
        yield harness
    # Checked by leak_scan when the test ends.
    leak_scan.add(
        auth.secrets,
        auth.private,
        clerk.secrets_seen,
        provider_secrets(),
        TEST_KEY,
        TEST_KEYS,
    )
