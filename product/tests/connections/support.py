"""Two users, the three fake connectors on a shared controllable clock, and
a ConnectionService over the in-memory repository (the `world` fixture in
conftest.py)."""

import secrets
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from ospsd_team4_product.connections.connector import Provider, TokenSet
from ospsd_team4_product.connections.repository import ConnectionRecord
from ospsd_team4_product.connections.service import RepositoryConnectionService
from ospsd_team4_product.fakes.connection_repository import (
    InMemoryConnectionRepository,
)
from ospsd_team4_product.fakes.connectors import (
    FakeConnector,
    FakeConnectors,
    fake_connectors,
    fake_list_id,
    s256,
)

START = datetime(2026, 11, 29, 15, 0, tzinfo=UTC)
ALICE = uuid.UUID("00000000-0000-4000-8000-00000000000a")
BOB = uuid.UUID("00000000-0000-4000-8000-00000000000b")


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, delta: timedelta) -> None:
        self.now += delta


def complete_oauth[R](
    connector: FakeConnector[R],
    account_id: str,
    *,
    scopes: frozenset[str] | None = None,
) -> TokenSet:
    """The browser round trip: consent as `account_id`, then exchange."""
    verifier = secrets.token_urlsafe(32)
    state = secrets.token_urlsafe(32)
    url = connector.authorize_url(state, s256(verifier))
    code, returned_state = connector.server.approve(url, account_id, scopes=scopes)
    assert returned_state == state
    return connector.exchange(code, verifier)


@dataclass
class World:
    clock: Clock
    fakes: FakeConnectors
    repository: InMemoryConnectionRepository
    service: RepositoryConnectionService

    def connect(
        self,
        user_id: uuid.UUID,
        provider: Provider,
        account_id: str,
        settings: Mapping[str, object] | None = None,
    ) -> ConnectionRecord:
        connector: FakeConnector[object] = getattr(self.fakes, provider)
        tokens = complete_oauth(connector, account_id)
        return self.service.record_connection(user_id, provider, tokens, settings)

    def connect_all(self, user_id: uuid.UUID, name: str) -> None:
        """Every provider; Trello with its list chosen, as an operation
        needs (#112)."""
        for provider in ("trello", "google_calendar", "dropbox"):
            account_id = f"{name}-{provider}"
            chosen = {"list_id": fake_list_id(account_id)}
            self.connect(
                user_id, provider, account_id, chosen if provider == "trello" else None
            )


def make_world() -> World:
    clock = Clock()
    fakes = fake_connectors(now=clock)
    repository = InMemoryConnectionRepository()
    service = RepositoryConnectionService(repository, fakes.connector_set(), now=clock)
    return World(clock, fakes, repository, service)
