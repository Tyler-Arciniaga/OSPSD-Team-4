"""Fake connectors, one per provider, each with an in-memory OAuth server.

Select them like the real connectors, by import path (`load_connectors` in
connections/connector.py), with FAKE_CONNECTOR_IMPORT_PATHS. Each connector
built with no arguments has its own `FakeOAuthServer`, reachable as
`connector.server`.

The server issues single-use authorization codes bound to an S256 PKCE
challenge, access tokens that expire, and refresh tokens that follow each
provider's documented behaviour:

- Trello rotates the refresh token on every refresh; a used one is rejected
  with `invalid_grant`.
- Google returns a refresh token only on an account's first consent (until
  the grant is revoked), and refreshing never returns a new one.
- Dropbox's refresh token is long-lived and never rotates.

Every external account has its own in-memory tracker, calendar or storage
(the existing fakes), so two users connected to two accounts really see
different data. Tests inject failures through `server.fail_next(operation,
error)` (`invalid_grant`) and `server.outage = True`, and count calls with
`server.calls(operation)`. Nothing here logs.
"""

import base64
import hashlib
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import cast
from urllib.parse import parse_qs, urlencode, urlsplit

from ospsd_team4_product.connections.connector import (
    AccountIdentity,
    AuthorizationFailed,
    Board,
    ConnectionHooks,
    ConnectorSet,
    ListChoice,
    Provider,
    ProviderTemporarilyUnavailable,
    ReconnectRequired,
    ReportsRejectedGrant,
    SettingsRequired,
    TokenSet,
)
from ospsd_team4_product.fakes._failures import FailureSchedule
from ospsd_team4_product.fakes.calendar import (
    InMemoryCalendarService,
    calendar_outage_on_second_create,
)
from ospsd_team4_product.fakes.storage import InMemoryDocumentStorage
from ospsd_team4_product.fakes.tracker import InMemoryIssueProvider

ACCESS_LIFETIME = timedelta(hours=1)

# Each provider's least-privilege scopes (#106, decision 9).
TRELLO_SCOPES = frozenset({"read:board:trello", "write:board:trello", "offline_access"})
GOOGLE_CALENDAR_SCOPES = frozenset({"https://www.googleapis.com/auth/calendar.events"})
DROPBOX_SCOPES = frozenset({"files.content.read", "files.content.write"})

# The import paths that select these fakes (load_connectors).
FAKE_CONNECTOR_IMPORT_PATHS: Mapping[Provider, str] = {
    "trello": "ospsd_team4_product.fakes.connectors:FakeTrelloConnector",
    "google_calendar": "ospsd_team4_product.fakes.connectors:FakeGoogleCalendarConnector",
    "dropbox": "ospsd_team4_product.fakes.connectors:FakeDropboxConnector",
}

OPERATIONS = ("token", "refresh", "revoke", "introspect")


def _utc_now() -> datetime:
    return datetime.now(UTC)


def s256(verifier: str) -> str:
    """The PKCE S256 challenge for `verifier` (RFC 7636)."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class FakeOAuthError(Exception):
    """An OAuth error response (`invalid_grant`, `temporarily_unavailable`,
    `invalid_token`). Carries no token."""

    def __init__(self, error: str) -> None:
        super().__init__(error)
        self.error = error


@dataclass
class FakeAccount[R]:
    """One account at the provider and its own data."""

    account_id: str
    label: str
    resource: R


@dataclass
class _Code:
    account_id: str
    scopes: frozenset[str]
    code_challenge: str


@dataclass
class _Grant:
    account_id: str
    scopes: frozenset[str]
    refresh_token: str | None
    access_tokens: dict[str, datetime] = field(default_factory=dict)


class FakeOAuthServer[R]:
    """One provider's authorization server and API, in memory."""

    def __init__(
        self,
        provider: Provider,
        make_resource: Callable[[], R],
        *,
        rotate_refresh_tokens: bool,
        refresh_token_on_first_consent_only: bool = False,
        access_lifetime: timedelta = ACCESS_LIFETIME,
        now: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.provider: Provider = provider
        self.client_id = f"fake-{provider}-client"
        self.client_secret = secrets.token_urlsafe(24)
        # Every secret this server issued or was sent (client secret, codes,
        # PKCE verifiers, tokens), so tests can check none was logged.
        self.secrets_seen: set[str] = {self.client_secret}
        self.base_url = f"https://{provider.replace('_', '-')}.fake.test"
        self.rotate_refresh_tokens = rotate_refresh_tokens
        self.refresh_token_on_first_consent_only = refresh_token_on_first_consent_only
        self.access_lifetime = access_lifetime
        self.now = now
        self.accounts: dict[str, FakeAccount[R]] = {}
        # Every operation fails with temporarily_unavailable while True.
        self.outage = False
        self._make_resource = make_resource
        self._failures = FailureSchedule()
        self._codes: dict[str, _Code] = {}
        self._grants: list[_Grant] = []
        self._consented: set[str] = set()  # accounts holding a refresh token

    # Test controls.

    def account(self, account_id: str, label: str | None = None) -> FakeAccount[R]:
        """The account, created with fresh data if it does not exist yet."""
        if account_id not in self.accounts:
            self.accounts[account_id] = FakeAccount(
                account_id=account_id,
                label=label or f"{account_id}@{self.provider}.fake.test",
                resource=self._make_resource(),
            )
        return self.accounts[account_id]

    def approve(
        self,
        authorize_url: str,
        account_id: str,
        *,
        scopes: frozenset[str] | None = None,
    ) -> tuple[str, str]:
        """The user signs in as `account_id` on the consent page and allows
        access (narrowed to `scopes` if given). Returns the `(code, state)`
        the provider would redirect back with."""
        query = parse_qs(urlsplit(authorize_url).query)
        if not authorize_url.startswith(self.base_url + "/authorize?"):
            raise ValueError("not this server's authorize URL")
        if query.get("client_id") != [self.client_id]:
            raise ValueError("unknown client_id")
        if query.get("code_challenge_method") != ["S256"]:
            raise ValueError("PKCE S256 is required")
        requested = frozenset(query["scope"][0].split())
        self.account(account_id)
        code = secrets.token_urlsafe(16)
        self.secrets_seen.update({code, query["state"][0]})
        self._codes[code] = _Code(
            account_id=account_id,
            scopes=requested if scopes is None else scopes,
            code_challenge=query["code_challenge"][0],
        )
        return code, query["state"][0]

    def fail_next(self, operation: str, error: str = "invalid_grant") -> None:
        """Make the next call of `operation` (one of OPERATIONS) fail."""
        if operation not in OPERATIONS:
            raise ValueError(f"unknown operation {operation!r}")
        self._failures.fail(operation, FakeOAuthError(error))

    def calls(self, operation: str) -> int:
        """How many times `operation` was called, failed calls included."""
        return self._failures.calls(operation)

    def revoked(self, account_id: str) -> bool:
        """Whether the account has no live grant left."""
        return not any(grant.account_id == account_id for grant in self._grants)

    # The provider's endpoints.

    def _check(self, operation: str) -> None:
        self._failures.check(operation)
        if self.outage:
            raise FakeOAuthError("temporarily_unavailable")

    def _authenticate_client(self, client_secret: str) -> None:
        if client_secret != self.client_secret:
            raise FakeOAuthError("invalid_client")

    def token(self, code: str, verifier: str, client_secret: str) -> TokenSet:
        """`grant_type=authorization_code`: a code is usable once."""
        self._check("token")
        self._authenticate_client(client_secret)
        self.secrets_seen.add(verifier)
        pending = self._codes.pop(code, None)
        if pending is None or s256(verifier) != pending.code_challenge:
            raise FakeOAuthError("invalid_grant")
        issue_refresh = not (
            self.refresh_token_on_first_consent_only
            and pending.account_id in self._consented
        )
        grant = _Grant(
            account_id=pending.account_id,
            scopes=pending.scopes,
            refresh_token=secrets.token_urlsafe(24) if issue_refresh else None,
        )
        if issue_refresh:
            self._consented.add(pending.account_id)
        self._grants.append(grant)
        return self._issue(grant, refresh_token=grant.refresh_token)

    def refresh(self, refresh_token: str, client_secret: str) -> TokenSet:
        """`grant_type=refresh_token`. The refresh token in the result is the
        new one if this provider rotates, otherwise None."""
        self._check("refresh")
        self._authenticate_client(client_secret)
        grant = self._grant(lambda g: g.refresh_token == refresh_token)
        if grant is None:
            raise FakeOAuthError("invalid_grant")
        if self.rotate_refresh_tokens:
            grant.refresh_token = secrets.token_urlsafe(24)
            return self._issue(grant, refresh_token=grant.refresh_token)
        return self._issue(grant, refresh_token=None)

    def revoke(self, token: str) -> None:
        """Revoke the whole grant `token` (access or refresh) belongs to."""
        self._check("revoke")
        grant = self._grant(
            lambda g: g.refresh_token == token or token in g.access_tokens
        )
        if grant is not None:
            self._grants.remove(grant)
            if not any(g.account_id == grant.account_id for g in self._grants):
                self._consented.discard(grant.account_id)

    def introspect(self, access_token: str) -> FakeAccount[R]:
        """The account a live access token acts as."""
        self._check("introspect")
        grant = self._grant(lambda g: access_token in g.access_tokens)
        if grant is None or grant.access_tokens[access_token] <= self.now():
            raise FakeOAuthError("invalid_token")
        return self.accounts[grant.account_id]

    def _grant(self, match: Callable[[_Grant], bool]) -> _Grant | None:
        return next((grant for grant in self._grants if match(grant)), None)

    def _issue(self, grant: _Grant, *, refresh_token: str | None) -> TokenSet:
        access = secrets.token_urlsafe(24)
        expires_at = self.now() + self.access_lifetime
        grant.access_tokens[access] = expires_at
        self.secrets_seen.add(access)
        if refresh_token is not None:
            self.secrets_seen.add(refresh_token)
        return TokenSet(
            access_token=access,
            refresh_token=refresh_token,
            access_expires_at=expires_at,
            scopes=grant.scopes,
        )


class FakeConnector[R]:
    """A Connector over a FakeOAuthServer; `build` returns the account's own
    in-memory provider."""

    def __init__(
        self, server: FakeOAuthServer[R], required_scopes: frozenset[str]
    ) -> None:
        self.server = server
        self._required_scopes = required_scopes

    @property
    def provider(self) -> Provider:
        return self.server.provider

    @property
    def required_scopes(self) -> frozenset[str]:
        return self._required_scopes

    @property
    def revoke_url(self) -> str:
        return f"{self.server.base_url}/connected-apps"

    def _unavailable(self, error: FakeOAuthError) -> ProviderTemporarilyUnavailable:
        return ProviderTemporarilyUnavailable(self.provider, error.error)

    def authorize_url(self, state: str, code_challenge: str) -> str:
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self.server.client_id,
                "scope": " ".join(sorted(self._required_scopes)),
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{self.server.base_url}/authorize?{query}"

    def exchange(self, code: str, verifier: str) -> TokenSet:
        try:
            return self.server.token(code, verifier, self.server.client_secret)
        except FakeOAuthError as exc:
            if exc.error == "temporarily_unavailable":
                raise self._unavailable(exc) from None
            raise AuthorizationFailed(self.provider, exc.error) from None

    def identity(self, tokens: TokenSet) -> AccountIdentity:
        account = self._account(tokens)
        return AccountIdentity(account.account_id, account.label)

    def refresh(self, tokens: TokenSet) -> TokenSet:
        if tokens.refresh_token is None:
            raise ReconnectRequired(self.provider, "expired")
        try:
            refreshed = self.server.refresh(
                tokens.refresh_token, self.server.client_secret
            )
        except FakeOAuthError as exc:
            if exc.error == "invalid_grant":
                raise ReconnectRequired(self.provider, "revoked") from None
            raise self._unavailable(exc) from None
        if refreshed.refresh_token is None:  # not rotated: keep the old one
            return TokenSet(
                access_token=refreshed.access_token,
                refresh_token=tokens.refresh_token,
                access_expires_at=refreshed.access_expires_at,
                scopes=refreshed.scopes,
            )
        return refreshed

    def revoke(self, tokens: TokenSet) -> bool:
        try:
            self.server.revoke(tokens.refresh_token or tokens.access_token)
        except FakeOAuthError:
            return False
        return True

    def build(
        self,
        tokens: TokenSet,
        settings: Mapping[str, object],
        hooks: ConnectionHooks | None = None,
    ) -> R:
        return self._account(tokens).resource

    def _account(self, tokens: TokenSet) -> FakeAccount[R]:
        try:
            return self.server.introspect(tokens.access_token)
        except FakeOAuthError as exc:
            if exc.error == "invalid_token":
                raise ReconnectRequired(self.provider, "revoked") from None
            raise self._unavailable(exc) from None


def fake_list_id(account_id: str) -> str:
    """The one list of a fake Trello account, for choosing it in tests."""
    return f"list-{account_id}"


class FakeTrelloConnector(FakeConnector[InMemoryIssueProvider]):
    """Like the real Trello connector, a provider is built only once the user
    has chosen a list (`settings["list_id"]`). Each account has one board
    with one list (`fake_list_id`) holding the account's in-memory tracker."""

    def __init__(
        self, server: FakeOAuthServer[InMemoryIssueProvider] | None = None
    ) -> None:
        super().__init__(server or trello_server(), TRELLO_SCOPES)

    def build(
        self,
        tokens: TokenSet,
        settings: Mapping[str, object],
        hooks: ConnectionHooks | None = None,
    ) -> InMemoryIssueProvider:
        list_id = settings.get("list_id")
        if not isinstance(list_id, str) or not list_id:
            raise SettingsRequired("trello", "list_id", "Choose a Trello list")
        return super().build(tokens, settings, hooks)

    def boards(self, tokens: TokenSet) -> list[Board]:
        account = self._account(tokens)
        return [
            Board(
                board_id=f"board-{account.account_id}",
                board_name=f"{account.label} board",
                lists=[ListChoice(fake_list_id(account.account_id), "To do")],
            )
        ]


class FakeGoogleCalendarConnector(FakeConnector[InMemoryCalendarService]):
    def __init__(
        self, server: FakeOAuthServer[InMemoryCalendarService] | None = None
    ) -> None:
        super().__init__(server or google_calendar_server(), GOOGLE_CALENDAR_SCOPES)


class FakeDropboxConnector(FakeConnector[InMemoryDocumentStorage]):
    def __init__(
        self, server: FakeOAuthServer[InMemoryDocumentStorage] | None = None
    ) -> None:
        super().__init__(server or dropbox_server(), DROPBOX_SCOPES)

    def build(
        self,
        tokens: TokenSet,
        settings: Mapping[str, object],
        hooks: ConnectionHooks | None = None,
    ) -> InMemoryDocumentStorage:
        # Like the real connector: a rejected token marks the connection.
        return cast(
            "InMemoryDocumentStorage",
            ReportsRejectedGrant(super().build(tokens, settings, hooks), hooks),
        )


class FakeGoogleCalendarOutageConnector(FakeGoogleCalendarConnector):
    """Every account's calendar fails its second create with a retryable
    outage (`calendar_outage_on_second_create`), to show the documented
    `create_events` failure through a running service."""

    def __init__(self) -> None:
        super().__init__(
            FakeOAuthServer(
                "google_calendar",
                calendar_outage_on_second_create,
                rotate_refresh_tokens=False,
                refresh_token_on_first_consent_only=True,
            )
        )


def trello_server(
    now: Callable[[], datetime] = _utc_now,
) -> FakeOAuthServer[InMemoryIssueProvider]:
    return FakeOAuthServer(
        "trello", InMemoryIssueProvider, rotate_refresh_tokens=True, now=now
    )


def google_calendar_server(
    now: Callable[[], datetime] = _utc_now,
) -> FakeOAuthServer[InMemoryCalendarService]:
    return FakeOAuthServer(
        "google_calendar",
        InMemoryCalendarService,
        rotate_refresh_tokens=False,
        refresh_token_on_first_consent_only=True,
        now=now,
    )


def dropbox_server(
    now: Callable[[], datetime] = _utc_now,
) -> FakeOAuthServer[InMemoryDocumentStorage]:
    return FakeOAuthServer(
        "dropbox", InMemoryDocumentStorage, rotate_refresh_tokens=False, now=now
    )


@dataclass(frozen=True)
class FakeConnectors:
    """The three fake connectors, typed as fakes, for tests."""

    trello: FakeTrelloConnector
    google_calendar: FakeGoogleCalendarConnector
    dropbox: FakeDropboxConnector

    def connector_set(self) -> ConnectorSet:
        return ConnectorSet(
            trello=self.trello,
            google_calendar=self.google_calendar,
            dropbox=self.dropbox,
        )


def fake_connectors(now: Callable[[], datetime] = _utc_now) -> FakeConnectors:
    """Three fake connectors whose servers share the clock `now`."""
    return FakeConnectors(
        trello=FakeTrelloConnector(trello_server(now)),
        google_calendar=FakeGoogleCalendarConnector(google_calendar_server(now)),
        dropbox=FakeDropboxConnector(dropbox_server(now)),
    )
