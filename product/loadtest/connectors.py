"""Fake connectors that accept the tokens the seed script stores.

The stock fakes (ospsd_team4_product.fakes.connectors) only know the grants
issued in their own process, so a connection written to Postgres by the seed
script would be unknown to them, and to the other API instance. These
subclasses accept the token `loadtest-<account>` on every instance and give
each account its own in-memory data, so users stay separate and any instance
can serve any user. Load tests only: select them with the *_CONNECTOR
variables (docker-compose.yml).
"""

from issue_tracker_contract.models import Issue

from ospsd_team4_product.connections.connector import TokenSet
from ospsd_team4_product.fakes.calendar import InMemoryCalendarService
from ospsd_team4_product.fakes.connectors import (
    FakeAccount,
    FakeConnector,
    FakeDropboxConnector,
    FakeGoogleCalendarConnector,
    FakeTrelloConnector,
)
from ospsd_team4_product.fakes.storage import InMemoryDocumentStorage
from ospsd_team4_product.fakes.tracker import InMemoryIssueProvider

TOKEN_PREFIX = "loadtest-"


def token_for(account_id: str) -> str:
    return TOKEN_PREFIX + account_id


def issue_ids(account_id: str) -> list[str]:
    """The three issues of an account's tracker, distinct per account."""
    return [f"{account_id}-{n}" for n in (1, 2, 3)]


def account_of[R](connector: FakeConnector[R], tokens: TokenSet) -> FakeAccount[R]:
    if not tokens.access_token.startswith(TOKEN_PREFIX):
        raise ValueError("not a load-test token")
    return connector.server.account(tokens.access_token.removeprefix(TOKEN_PREFIX))


class LoadTestTrelloConnector(FakeTrelloConnector):
    def _account(self, tokens: TokenSet) -> FakeAccount[InMemoryIssueProvider]:
        account_id = tokens.access_token.removeprefix(TOKEN_PREFIX)
        fresh = account_id not in self.server.accounts
        account = account_of(self, tokens)
        if fresh:
            account.resource.issues = [
                Issue(id=issue, title=f"Task {issue}")
                for issue in issue_ids(account_id)
            ]
        return account


class LoadTestGoogleCalendarConnector(FakeGoogleCalendarConnector):
    def _account(self, tokens: TokenSet) -> FakeAccount[InMemoryCalendarService]:
        return account_of(self, tokens)


class LoadTestDropboxConnector(FakeDropboxConnector):
    def _account(self, tokens: TokenSet) -> FakeAccount[InMemoryDocumentStorage]:
        return account_of(self, tokens)
