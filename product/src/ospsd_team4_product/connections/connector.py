"""The provider boundary for per-user connections (#111, step 3).

A `Connector` knows one provider's OAuth flow and how to build that
provider's contract object (`IssueProvider`, `CalendarService` or
`DocumentStorage`) from one user's tokens. There is one implementation per
provider: the real ones (#112 Trello, #113 Google Calendar, #114 Dropbox) and
the in-memory fakes (`fakes/connectors.py`). Both are selected the same way,
by `module:attr` import paths resolved in `load_connectors`, so no module in
this package imports a connector implementation by name.

This is the only module in `connections/` that knows the partner contract
types (tests/test_import_boundary.py).
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, NamedTuple, Protocol, cast, get_args

from calendar_contract import CalendarService
from cloud_storage_api import DocumentStorage
from issue_tracker_contract.interface import IssueProvider

from ospsd_team4_product.config import ConfigError, resolve_import_path

Provider = Literal["trello", "google_calendar", "dropbox"]
PROVIDERS: tuple[Provider, ...] = get_args(Provider)

ReconnectReason = Literal["not_connected", "expired", "revoked"]


@dataclass(frozen=True)
class TokenSet:
    """One user's tokens for one provider. Never logged (repr hides them)."""

    access_token: str = field(repr=False)
    # None when the provider issued none (Google after the first consent).
    refresh_token: str | None = field(repr=False)
    # Timezone-aware.
    access_expires_at: datetime
    scopes: frozenset[str]


class AccountIdentity(NamedTuple):
    """Who the tokens belong to at the provider."""

    external_account_id: str
    account_label: str


class ReconnectRequired(Exception):
    """The user must connect `provider` again (409 `reconnect_required`).

    `not_connected`: there is no connection. `expired`: the access token
    expired and there is no refresh token. `revoked`: the provider rejected
    the refresh token (`invalid_grant`, or a 401 on refresh).
    """

    def __init__(self, provider: Provider, reason: ReconnectReason) -> None:
        super().__init__(f"{provider} must be connected again ({reason})")
        self.provider: Provider = provider
        self.reason: ReconnectReason = reason

    @property
    def details(self) -> dict[str, str]:
        """The `details` of the 409 error body (#106, error codes)."""
        return {"provider": self.provider, "reason": self.reason}


class ProviderTemporarilyUnavailable(Exception):
    """A transient failure talking to `provider` (an outage, a timeout or a
    5xx). The operation fails with a retryable `provider_error`, and the
    stored connection is unchanged. Messages never include tokens."""

    retryable = True

    def __init__(self, provider: Provider, message: str = "unavailable") -> None:
        super().__init__(f"{provider}: {message}")
        self.provider: Provider = provider


class AuthorizationFailed(Exception):
    """The provider refused to exchange an authorization code (unknown, used
    or expired code, or a PKCE mismatch). Nothing is stored."""

    def __init__(self, provider: Provider, error: str) -> None:
        super().__init__(f"{provider} refused the authorization code: {error}")
        self.provider: Provider = provider
        self.error = error


class Connector[P](Protocol):
    """One provider's OAuth flow and provider construction (#111, step 3).

    `P` is the contract the provider is built as. `exchange`, `refresh` and
    `revoke` may raise `ProviderTemporarilyUnavailable`.
    """

    @property
    def provider(self) -> Provider: ...

    @property
    def required_scopes(self) -> frozenset[str]: ...

    def authorize_url(self, state: str, code_challenge: str) -> str:
        """The provider's consent page, with `state` and an S256 challenge."""
        ...

    def exchange(self, code: str, verifier: str) -> TokenSet:
        """Trade an authorization code for tokens; raises AuthorizationFailed."""
        ...

    def identity(self, tokens: TokenSet) -> AccountIdentity: ...

    def refresh(self, tokens: TokenSet) -> TokenSet:
        """New tokens, carrying over the refresh token if the provider does
        not rotate it. Raises ReconnectRequired(reason="revoked") on
        `invalid_grant`."""
        ...

    def revoke(self, tokens: TokenSet) -> bool:
        """Revoke the grant at the provider; False if that failed."""
        ...

    def build(self, tokens: TokenSet, settings: Mapping[str, object]) -> P:
        """The contract provider acting as this account. No network call."""
        ...


@dataclass(frozen=True)
class ConnectorSet:
    """The connector for each provider."""

    trello: Connector[IssueProvider]
    google_calendar: Connector[CalendarService]
    dropbox: Connector[DocumentStorage]

    def get(self, provider: Provider) -> Connector[object]:
        connector: Connector[object] = getattr(self, provider)
        return connector


@dataclass(frozen=True)
class ProviderSet:
    """One user's three providers, built for one request."""

    tracker: IssueProvider
    calendar: CalendarService
    storage: DocumentStorage


_CONNECTOR_OPERATIONS = (
    "authorize_url",
    "exchange",
    "identity",
    "refresh",
    "revoke",
    "build",
)


def load_connectors(import_paths: Mapping[Provider, str]) -> ConnectorSet:
    """Build each provider's connector from a `module:attr` import path naming
    a no-argument callable, the same way the `*_PROVIDER` variables select an
    implementation (config.py). Raises ConfigError naming the provider.

    TODO(#111 part 2): read the import paths from configuration.
    """
    paths = {str(provider): path for provider, path in import_paths.items()}
    connectors: dict[Provider, object] = {}
    for provider in PROVIDERS:
        factory = resolve_import_path(provider, paths)
        try:
            connector = factory()
        except Exception:  # noqa: BLE001  (any failure means unusable configuration)
            raise ConfigError(f"The {provider} connector could not be built") from None
        if (
            not all(
                callable(getattr(connector, op, None)) for op in _CONNECTOR_OPERATIONS
            )
            or getattr(connector, "provider", None) != provider
        ):
            raise ConfigError(f"The {provider} connector is not a {provider} Connector")
        connectors[provider] = connector
    return ConnectorSet(
        trello=cast(Connector[IssueProvider], connectors["trello"]),
        google_calendar=cast(Connector[CalendarService], connectors["google_calendar"]),
        dropbox=cast(Connector[DocumentStorage], connectors["dropbox"]),
    )
