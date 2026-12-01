"""Fixtures for the Google Calendar connector tests (#113).

`world`: the real connector over a fake Google, a ConnectionService on the
in-memory repository, and the connect flow, with the fake Trello and Dropbox
connectors for the other providers.
`http`: the running app configured with that connector, users signed in
through real sessions.

Every test that uses the fake Google also checks, at the end, that no
captured log record holds a secret it issued or was sent: the client secret,
codes, PKCE verifiers, access, refresh and ID tokens.
"""

import logging
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from ospsd_team4_product.connections.connector import ConnectorSet
from ospsd_team4_product.connections.flow import ConnectFlow
from ospsd_team4_product.connections.service import RepositoryConnectionService
from ospsd_team4_product.connectors import google_calendar as gc
from ospsd_team4_product.fakes.connection_repository import (
    InMemoryConnectionRepository,
)
from ospsd_team4_product.fakes.connectors import fake_connectors
from ospsd_team4_product.main import app
from tests import app_support
from tests.connectors.support import (
    Clock,
    FakeGoogle,
    StubCalendars,
    connector_for,
    set_current,
)

ALICE = uuid.UUID("00000000-0000-4000-8000-00000000000a")
BOB = uuid.UUID("00000000-0000-4000-8000-00000000000b")
SESSION = uuid.UUID("00000000-0000-4000-8000-0000000000ff")


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """One clock for the service, the connector and google-auth."""
    clock = Clock()
    monkeypatch.setattr(
        "google.auth._helpers.utcnow", lambda: clock().replace(tzinfo=None)
    )
    return clock


@pytest.fixture
def google(caplog: pytest.LogCaptureFixture) -> Iterator[FakeGoogle]:
    caplog.set_level(logging.DEBUG)
    fake = FakeGoogle()
    yield fake
    for record in caplog.records:
        text = record.getMessage() + (record.exc_text or "")
        if record.name == "httpx" and "http://testserver" in text:
            continue
        for secret in fake.secrets_seen:
            assert secret not in text, f"{record.name} logged a secret"


@pytest.fixture
def stub(monkeypatch: pytest.MonkeyPatch) -> StubCalendars:
    """Replace team5-calendar's `create_calendar_service` with a stub."""
    stubs = StubCalendars()
    monkeypatch.setattr(gc, "create_calendar_service", stubs.factory)
    return stubs


@pytest.fixture
def connector(google: FakeGoogle, clock: Clock) -> gc.GoogleCalendarConnector:
    return connector_for(google, clock)


@dataclass
class World:
    clock: Clock
    google: FakeGoogle
    connector: gc.GoogleCalendarConnector
    repository: InMemoryConnectionRepository
    service: RepositoryConnectionService
    flow: ConnectFlow

    def connect(
        self,
        user_id: uuid.UUID = ALICE,
        *,
        sub: str = "google-sub-1",
        email: str = "alice@example.test",
        scopes: frozenset[str] | None = None,
    ) -> str:
        """The whole connect flow; returns the account label. Raises
        ConnectFailed, having stored nothing."""
        started = self.flow.start(user_id, SESSION, "google_calendar")
        code, state = self.google.approve(
            started.authorize_url, sub=sub, email=email, scopes=scopes
        )
        return self.flow.callback("google_calendar", state=state, code=code, error=None)


@pytest.fixture
def world(
    google: FakeGoogle, clock: Clock, connector: gc.GoogleCalendarConnector
) -> World:
    fakes = fake_connectors(now=clock)
    connectors = ConnectorSet(
        trello=fakes.trello, google_calendar=connector, dropbox=fakes.dropbox
    )
    repository = InMemoryConnectionRepository()
    service = RepositoryConnectionService(repository, connectors, now=clock)
    flow = ConnectFlow(
        service=service,
        repository=repository,
        connectors=connectors,
        session_active=lambda _session: True,
        now=clock,
    )
    return World(clock, google, connector, repository, service, flow)


@dataclass
class Http:
    """The running app with the real Google connector and two users."""

    client: TestClient
    google: FakeGoogle
    clock: Clock
    users: dict[str, app_support.SignedIn] = field(default_factory=dict)

    @property
    def service(self) -> RepositoryConnectionService:
        service: RepositoryConnectionService = self.client.app.state.connections  # type: ignore[attr-defined]
        return service

    def sign_in(self, name: str) -> app_support.SignedIn:
        user = app_support.sign_in(self.client.app, sub=f"user_{name}", name=name)
        self.users[name] = user
        return user

    def headers(self, name: str) -> dict[str, str]:
        return self.users[name].headers

    def user_id(self, name: str) -> uuid.UUID:
        return self.users[name].user_id

    def connect_google(
        self,
        name: str,
        *,
        scopes: frozenset[str] | None = None,
        sub: str | None = None,
    ) -> Any:
        """The connect flow over HTTP; returns the callback response."""
        started = self.client.post(
            "/v1/connections/google_calendar", headers=self.headers(name)
        )
        assert started.status_code == 200, started.text
        code, state = self.google.approve(
            started.json()["authorize_url"],
            sub=sub or f"google-{name}",
            email=f"{sub or name}@example.test",
            scopes=scopes,
        )
        query = urlencode({"code": code, "state": state})
        return self.client.get(f"/v1/connections/google_calendar/callback?{query}")

    def connect_all(self, name: str) -> None:
        """Trello and Dropbox (fakes) and Google (the real connector)."""
        user_id = self.user_id(name)
        app_support.connect(self.client.app, user_id, "trello", f"{name}-trello")
        app_support.connect(self.client.app, user_id, "dropbox", f"{name}-dropbox")
        response = self.connect_google(name)
        assert response.status_code == 200, response.text

    def focus_day(self, name: str, **body: Any) -> Any:
        request = {"day": "2026-12-01"} | body
        return self.client.post(
            "/v1/focus-day", json=request, headers=self.headers(name)
        )

    def book(self, name: str, **body: Any) -> Any:
        """Propose, then confirm the proposed plan unchanged."""
        proposal = self.focus_day(name, **body)
        if proposal.status_code != 200:
            return proposal
        return self.focus_day(
            name,
            **body,
            confirm=True,
            approved_plan=proposal.json()["plan"],
            approval_id=proposal.json()["approval_id"],
        )

    def delete(self, name: str, provider: str = "google_calendar") -> Any:
        return self.client.delete(
            f"/v1/connections/{provider}", headers=self.headers(name)
        )


@pytest.fixture(params=["memory", "postgres"])
def http(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    google: FakeGoogle,
    clock: Clock,
    connector: gc.GoogleCalendarConnector,
    stub: StubCalendars,
) -> Iterator[Http]:
    db_url = (
        request.getfixturevalue("postgres_url") if request.param == "postgres" else None
    )
    for name, value in app_support.FAKES.items():
        monkeypatch.setenv(name, value)
    if db_url is not None:
        monkeypatch.setenv("STATE_DB_URL", db_url)
    monkeypatch.setenv(
        "GOOGLE_CALENDAR_CONNECTOR", "tests.connectors.support:current_connector"
    )
    set_current(connector)
    try:
        with TestClient(app) as client:
            client.app.state.clock = clock  # type: ignore[attr-defined]
            app_support.bind_clock(client.app)
            yield Http(client=client, google=google, clock=clock)
    finally:
        set_current(None)
