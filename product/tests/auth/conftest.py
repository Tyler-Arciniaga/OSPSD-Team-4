"""The running app with a fake Clerk and a frozen clock, on both stores.

Every test taking `auth` runs twice: on the in-memory store and on Postgres
(TEST_STATE_DB_URL, skipped without it, as in tests/test_store.py).

Every test also scans every log record at the end (`leak_scan`,
tests/conftest.py) for any secret the test generated or saw (tokens, codes,
verifiers, `state`, the client secret, emails, display names), so the whole
module proves nothing secret is logged.

`running_auth` is the fixture's body, for test modules outside tests/auth
(test_hardening.py, test_security_log.py) to build the same fixture.
"""

import logging
import secrets
from collections.abc import Generator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import psycopg
import pytest
from fastapi.testclient import TestClient

from ospsd_team4_product.fakes import InMemoryAuthStore
from ospsd_team4_product.main import app
from tests.auth.fake_clerk import FakeClerk, s256
from tests.conftest import LeakScanner
from tests.test_focus_day import FAKES

START = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)
TABLES = ("users", "sessions", "auth_requests", "login_codes")


@dataclass
class Clock:
    now: datetime = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


@dataclass
class Tui:
    """What the TUI keeps for one sign-in."""

    port: int
    state: str
    verifier: str

    @property
    def redirect_uri(self) -> str:
        return f"http://127.0.0.1:{self.port}/callback"

    def start_query(self, **overrides: str | None) -> dict[str, str]:
        defaults: dict[str, str | None] = {
            "redirect_uri": self.redirect_uri,
            "state": self.state,
            "code_challenge": s256(self.verifier),
            "code_challenge_method": "S256",
        }
        query = defaults | overrides
        return {k: v for k, v in query.items() if v is not None}


@dataclass
class Auth:
    client: TestClient
    clerk: FakeClerk
    clock: Clock
    db_url: str | None
    secrets: set[str] = field(default_factory=set)
    # Not secrets, but private: no log may hold them, while the database
    # does by design (display names, the TUI's own `state`).
    private: set[str] = field(default_factory=set)

    # Database rows, the same way for both stores

    def rows(self, table: str) -> list[dict[str, Any]]:
        if self.db_url is None:
            store = self.client.app.state.auth.store  # type: ignore[attr-defined]
            assert isinstance(store, InMemoryAuthStore)
            return store.rows()[table]
        with psycopg.connect(self.db_url) as conn, conn.cursor() as cursor:
            cursor.execute(f"SELECT * FROM {table}")  # table names are constants
            names = [column.name for column in cursor.description or []]
            return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]

    def counts(self) -> dict[str, int]:
        return {table: len(self.rows(table)) for table in TABLES}

    # The browser and the TUI

    def tui(self) -> Tui:
        tui = Tui(
            port=secrets.choice(range(1024, 65536)),
            state=secrets.token_urlsafe(16),
            verifier=secrets.token_urlsafe(48),
        )
        self.secrets.add(tui.verifier)
        self.private.add(tui.state)
        return tui

    def start(self, tui: Tui, **overrides: str | None) -> Any:
        return self.client.get(
            "/auth/start", params=tui.start_query(**overrides), follow_redirects=False
        )

    def callback(self, **query: str) -> Any:
        return self.client.get(
            "/auth/callback?" + urlencode(query), follow_redirects=False
        )

    def browser_sign_in(
        self, tui: Tui, *, sub: str, email: str, **claims: Any
    ) -> dict[str, str]:
        """/auth/start, Clerk, /auth/callback: the query the TUI receives."""
        self.secrets.add(email)
        started = self.start(tui)
        assert started.status_code == 302, started.text
        code, state = self.clerk.approve(
            started.headers["location"], sub=sub, email=email, **claims
        )
        back = self.callback(code=code, state=state)
        assert back.status_code == 302, back.text
        location = urlsplit(back.headers["location"])
        assert f"{location.scheme}://{location.netloc}{location.path}" == (
            tui.redirect_uri
        )
        query = {k: v[0] for k, v in parse_qs(location.query).items()}
        if "code" in query:
            self.secrets.add(query["code"])
        return query

    def token(self, code: str, verifier: str, redirect_uri: str) -> Any:
        return self.client.post(
            "/auth/token",
            json={
                "code": code,
                "code_verifier": verifier,
                "redirect_uri": redirect_uri,
            },
        )

    def remember(self, response: Any) -> Any:
        if response.status_code == 200:
            body = response.json()
            self.secrets.update({body["access_token"], body["refresh_token"]})
            self.private.add(body["user"]["display_name"])
        return response

    def sign_in(
        self, sub: str = "user_alice", email: str = "alice@example.com"
    ) -> dict[str, Any]:
        """The full flow; returns the /auth/token body."""
        tui = self.tui()
        query = self.browser_sign_in(tui, sub=sub, email=email)
        assert query["state"] == tui.state
        response = self.remember(
            self.token(query["code"], tui.verifier, tui.redirect_uri)
        )
        assert response.status_code == 200, response.text
        body: dict[str, Any] = response.json()
        return body

    def refresh(self, refresh_token: str) -> Any:
        return self.remember(
            self.client.post("/auth/refresh", json={"refresh_token": refresh_token})
        )

    def me(self, access_token: str) -> Any:
        return self.client.get(
            "/v1/me", headers={"Authorization": f"Bearer {access_token}"}
        )

    def post(self, path: str, access_token: str) -> Any:
        return self.client.post(
            path, headers={"Authorization": f"Bearer {access_token}"}
        )


def running_auth(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    leak_scan: LeakScanner,
) -> Generator[Auth]:
    """The app with a fake Clerk and a frozen clock, on `request.param`'s
    store ("memory" or "postgres"); the leak scan covers its secrets."""
    db_url = (
        request.getfixturevalue("postgres_url") if request.param == "postgres" else None
    )
    for name, value in FAKES.items():
        monkeypatch.setenv(name, value)
    if db_url is not None:
        monkeypatch.setenv("STATE_DB_URL", db_url)
    caplog.set_level(logging.DEBUG)
    clerk = FakeClerk()
    clock = Clock()
    with TestClient(app) as client:
        state = client.app.state  # type: ignore[attr-defined]
        state.clock = clock
        state.auth.clerk.http.close()
        state.auth.clerk.http = clerk.client()
        harness = Auth(client=client, clerk=clerk, clock=clock, db_url=db_url)
        yield harness
    # Checked by leak_scan when the test ends.
    leak_scan.add(harness.secrets, harness.private, clerk.secrets_seen)


@pytest.fixture(params=["memory", "postgres"])
def auth(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    leak_scan: LeakScanner,
) -> Generator[Auth]:
    yield from running_auth(request, monkeypatch, caplog, leak_scan)
