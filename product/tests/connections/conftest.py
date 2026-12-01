"""Fixtures for the connection tests.

`world`: a ConnectionService over the in-memory repository (support.py).
`api`: the running app with a frozen clock, on both stores (in memory, and
Postgres via TEST_STATE_DB_URL, skipped without it), with users signed in
through real sessions and connected through the HTTP flow (api.py).

Every test in this package also checks, at the end, that no captured log
record holds any secret the fake OAuth servers issued or were sent: client
secrets, `state`, authorization codes, PKCE verifiers, access and refresh
tokens.
"""

import logging
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from ospsd_team4_product.fakes.connectors import FakeConnectors
from ospsd_team4_product.main import app
from tests import app_support
from tests.connections.api import Api, Clock
from tests.connections.support import World, make_world


@pytest.fixture
def world(no_secret_is_logged: list[FakeConnectors]) -> World:
    made = make_world()
    no_secret_is_logged.append(made.fakes)
    return made


@pytest.fixture(params=["memory", "postgres"])
def api(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Api]:
    db_url = (
        request.getfixturevalue("postgres_url") if request.param == "postgres" else None
    )
    for name, value in app_support.FAKES.items():
        monkeypatch.setenv(name, value)
    if db_url is not None:
        monkeypatch.setenv("STATE_DB_URL", db_url)
    clock = Clock()
    with TestClient(app) as client:
        harness = Api(client=client, clock=clock, db_url=db_url)
        harness.started()
        yield harness


@pytest.fixture(autouse=True)
def no_secret_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> Iterator[list[FakeConnectors]]:
    """Yields the list of other fake connectors to scan (`world` adds its own)."""
    caplog.set_level(logging.DEBUG)
    others: list[FakeConnectors] = []
    yield others
    fakes = [app_support.current(), *others]
    secrets = {
        secret
        for connectors in fakes
        for connector in (
            connectors.trello,
            connectors.google_calendar,
            connectors.dropbox,
        )
        for secret in connector.server.secrets_seen
    }
    for record in caplog.records:
        text = record.getMessage() + (record.exc_text or "")
        # The test client's own request lines are the harness, not the service.
        if record.name == "httpx" and "http://testserver" in text:
            continue
        for secret in secrets:
            assert secret not in text, f"{record.name} logged a secret"
