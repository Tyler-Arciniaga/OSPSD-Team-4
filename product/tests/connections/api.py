"""The `api` fixture's harness: the running app, its frozen clock, signed-in
users and the connect flow driven over HTTP against the fake providers."""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import psycopg
from fastapi.testclient import TestClient

from ospsd_team4_product.connections.connector import Provider
from ospsd_team4_product.connections.repository import ConnectionRecord
from ospsd_team4_product.connections.service import RepositoryConnectionService
from ospsd_team4_product.fakes.connectors import FakeConnector, fake_list_id
from tests import app_support
from tests.app_support import SignedIn

START = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)


@dataclass
class Clock:
    now: datetime = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


@dataclass
class Api:
    client: TestClient
    clock: Clock
    db_url: str | None
    users: dict[str, SignedIn] = field(default_factory=dict)

    def started(self) -> None:
        """After each startup: freeze the clock, for the fakes too."""
        self.app.state.clock = self.clock
        app_support.bind_clock(self.app)

    @property
    def app(self) -> Any:
        return self.client.app

    @property
    def service(self) -> RepositoryConnectionService:
        service: RepositoryConnectionService = self.app.state.connections
        return service

    def connector(self, provider: Provider) -> FakeConnector[Any]:
        return app_support.connector(provider)

    # Users

    def sign_in(self, name: str) -> SignedIn:
        user = app_support.sign_in(self.app, sub=f"user_{name}", name=name)
        self.users[name] = user
        return user

    def headers(self, name: str | None) -> dict[str, str]:
        return self.users[name].headers if name else {}

    def user_id(self, name: str) -> uuid.UUID:
        return self.users[name].user_id

    def record(self, name: str, provider: Provider) -> ConnectionRecord | None:
        return self.service.record(self.user_id(name), provider)

    # The connection endpoints

    def start(self, name: str | None, provider: str) -> Any:
        return self.client.post(
            f"/v1/connections/{provider}", headers=self.headers(name)
        )

    def callback(self, provider: str, as_user: str | None = None, **query: str) -> Any:
        """The browser opening the callback URL (with `as_user`'s session
        header, which the callback must ignore)."""
        return self.client.get(
            f"/v1/connections/{provider}/callback?{urlencode(query)}",
            headers=self.headers(as_user),
        )

    def approve(
        self,
        provider: Provider,
        authorize_url: str,
        account_id: str,
        scopes: frozenset[str] | None = None,
    ) -> tuple[str, str]:
        """The user consents at the fake provider: (code, state)."""
        return self.connector(provider).server.approve(
            authorize_url, account_id, scopes=scopes
        )

    def connect(
        self,
        name: str,
        provider: Provider,
        account_id: str | None = None,
        *,
        choose_list: bool = True,
    ) -> Any:
        """The whole flow; returns the callback response. A Trello connection
        has no list yet, which every operation needs (#112), so the user's
        only list is chosen too, unless `choose_list` is False."""
        started = self.start(name, provider)
        assert started.status_code == 200, started.text
        account_id = account_id or f"{name}-{provider}"
        code, state = self.approve(
            provider, started.json()["authorize_url"], account_id
        )
        response = self.callback(provider, code=code, state=state)
        if provider == "trello" and choose_list and response.status_code == 200:
            chosen = self.choose_list(name, fake_list_id(account_id))
            assert chosen.status_code == 200, chosen.text
        return response

    def choose_list(self, name: str | None, list_id: str) -> Any:
        return self.client.put(
            "/v1/connections/trello/settings",
            json={"list_id": list_id},
            headers=self.headers(name),
        )

    def connect_all(self, name: str) -> None:
        for provider in ("trello", "google_calendar", "dropbox"):
            response = self.connect(name, provider)
            assert response.status_code == 200, response.text

    def connections(self, name: str | None) -> Any:
        return self.client.get("/v1/connections", headers=self.headers(name))

    def delete(self, name: str | None, provider: str) -> Any:
        return self.client.delete(
            f"/v1/connections/{provider}", headers=self.headers(name)
        )

    # Operations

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

    def issue_status(self, name: str, issue_id: str = "demo-1") -> Any:
        return self.client.get(
            "/v1/issue-status",
            params={"issue_id": issue_id, "day": "2026-12-01"},
            headers=self.headers(name),
        )

    # Raw rows (Postgres only)

    def raw_rows(self) -> list[tuple[Any, ...]]:
        assert self.db_url is not None
        with psycopg.connect(self.db_url) as conn:
            return conn.execute("SELECT * FROM provider_connections").fetchall()

    def raw_row(self, name: str, provider: Provider) -> dict[str, Any] | None:
        assert self.db_url is not None
        with psycopg.connect(self.db_url) as conn, conn.cursor() as cursor:
            cursor.execute(
                "SELECT * FROM provider_connections WHERE user_id = %s AND provider = %s",
                (self.user_id(name), provider),
            )
            row = cursor.fetchone()
            names = [column.name for column in cursor.description or []]
        return None if row is None else dict(zip(names, row, strict=True))
