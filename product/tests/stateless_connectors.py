"""Connectors for tests that run several service processes on one database
(tests/test_multi_instance.py).

The fake connectors' OAuth servers live in one process's memory, so a token
one instance issued means nothing to another. Here a token simply names its
account (`account:<id>`), so every process accepts a connection stored by
any of them, and each process builds that account its own in-memory data,
as the in-memory providers always were per instance. They never connect a
user: the test stores the connection rows itself.
"""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta

from ospsd_team4_product.connections.connector import (
    AccountIdentity,
    AuthorizationFailed,
    ConnectionHooks,
    Provider,
    TokenSet,
)
from ospsd_team4_product.fakes import (
    InMemoryCalendarService,
    InMemoryDocumentStorage,
    InMemoryIssueProvider,
)

PREFIX = "account:"


def tokens_for(account_id: str) -> TokenSet:
    return TokenSet(
        access_token=PREFIX + account_id,
        refresh_token=PREFIX + account_id,
        access_expires_at=datetime.now(UTC) + timedelta(days=1),
        scopes=frozenset({"all"}),
    )


class StatelessConnector[R]:
    def __init__(self, provider: Provider, make: Callable[[], R]) -> None:
        self.provider: Provider = provider
        self.required_scopes = frozenset({"all"})
        self.revoke_url = "https://stateless.test/connected-apps"
        self._make = make
        self._accounts: dict[str, R] = {}

    def authorize_url(self, state: str, code_challenge: str) -> str:
        return "https://stateless.test/authorize"

    def exchange(self, code: str, verifier: str) -> TokenSet:
        raise AuthorizationFailed(self.provider, "not supported")

    def identity(self, tokens: TokenSet) -> AccountIdentity:
        account = tokens.access_token.removeprefix(PREFIX)
        return AccountIdentity(account, account)

    def refresh(self, tokens: TokenSet) -> TokenSet:
        return tokens_for(tokens.access_token.removeprefix(PREFIX))

    def revoke(self, tokens: TokenSet) -> bool:
        return True

    def build(
        self,
        tokens: TokenSet,
        settings: Mapping[str, object],
        hooks: ConnectionHooks | None = None,
    ) -> R:
        account = tokens.access_token.removeprefix(PREFIX)
        if account not in self._accounts:
            self._accounts[account] = self._make()
        return self._accounts[account]


def trello() -> StatelessConnector[InMemoryIssueProvider]:
    return StatelessConnector("trello", InMemoryIssueProvider)


def google_calendar() -> StatelessConnector[InMemoryCalendarService]:
    return StatelessConnector("google_calendar", InMemoryCalendarService)


def dropbox() -> StatelessConnector[InMemoryDocumentStorage]:
    return StatelessConnector("dropbox", InMemoryDocumentStorage)


ENVIRONMENT = {
    "TRELLO_CONNECTOR": "tests.stateless_connectors:trello",
    "GOOGLE_CALENDAR_CONNECTOR": "tests.stateless_connectors:google_calendar",
    "DROPBOX_CONNECTOR": "tests.stateless_connectors:dropbox",
}
ENVIRONMENT_PATHS: Mapping[Provider, str] = {
    "trello": ENVIRONMENT["TRELLO_CONNECTOR"],
    "google_calendar": ENVIRONMENT["GOOGLE_CALENDAR_CONNECTOR"],
    "dropbox": ENVIRONMENT["DROPBOX_CONNECTOR"],
}
