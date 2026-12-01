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

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal, NamedTuple, Protocol, cast, get_args, runtime_checkable

from calendar_contract import CalendarService
from cloud_storage_api import DocumentStorage, FileInfo
from issue_tracker_contract.interface import IssueProvider

from ospsd_team4_product.config import ConfigError, resolve_import_path
from ospsd_team4_product.errors import ProductErrorCode, Step, StepError

Provider = Literal["trello", "google_calendar", "dropbox"]
PROVIDERS: tuple[Provider, ...] = get_args(Provider)

ReconnectReason = Literal["not_connected", "expired", "revoked"]

# The longest `Connector.refresh` may take, network included. A refresh runs
# while its row is locked and a database connection is held (the refresh
# lock), so a refresh that hangs would hold connections every other user
# needs. It is kept below the lock wait (repository.REFRESH_LOCK_WAIT),
# which is below the pool's wait for a connection (store.py,
# CONNECT_TIMEOUT_SECONDS); tests/connections checks the order.
REFRESH_TIMEOUT = timedelta(seconds=3)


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


RECONNECT_MESSAGE = "Connect {provider} again, then retry."


def reconnect_step_error(exc: ReconnectRequired, step: Step) -> StepError:
    """The 409 `reconnect_required` failure of `step`, the same wherever a
    ReconnectRequired is met (before an operation, or during one)."""
    return StepError(
        step,
        ProductErrorCode.RECONNECT_REQUIRED,
        RECONNECT_MESSAGE.format(provider=exc.provider),
        details=exc.details,
        cause=f"reconnect_required_{exc.reason}",
    )


class ProviderTemporarilyUnavailable(Exception):
    """A transient failure talking to `provider` (an outage, a timeout or a
    5xx). The operation fails with a retryable `provider_error`, and the
    stored connection is unchanged. Messages never include tokens."""

    retryable = True

    def __init__(self, provider: Provider, message: str = "unavailable") -> None:
        super().__init__(f"{provider}: {message}")
        self.provider: Provider = provider


class SettingsRequired(Exception):
    """The connection is usable, but the user has not chosen a setting the
    provider needs (Trello: `list_id`). The operation fails with 412
    `precondition_failed` before any provider call (main.py)."""

    def __init__(self, provider: Provider, field: str, message: str) -> None:
        super().__init__(f"{provider}: {message}")
        self.provider: Provider = provider
        self.field = field
        self.message = message


@dataclass(frozen=True)
class ListChoice:
    list_id: str
    list_name: str


@dataclass(frozen=True)
class Board:
    """A Trello board and its open lists, for choosing the list to plan from."""

    board_id: str
    board_name: str
    lists: list[ListChoice]


class AuthorizationFailed(Exception):
    """The provider refused to exchange an authorization code (unknown, used
    or expired code, or a PKCE mismatch). Nothing is stored."""

    def __init__(self, provider: Provider, error: str) -> None:
        super().__init__(f"{provider} refused the authorization code: {error}")
        self.provider: Provider = provider
        self.error = error


@dataclass(frozen=True)
class ConnectionHooks:
    """Lets a provider built for one request report what happened to its
    grant during a call (#113), because only the provider's own library sees
    it: a refresh it did mid-call, or a grant the provider rejected.

    `save_tokens` saves tokens the library replaced
    (`ConnectionService.save_if_changed`). `grant_rejected` marks the
    connection `reconnect_required` (`ConnectionService.mark_reconnect_required`).
    Both are bound to the user and provider the provider was built for, and
    either may be ignored by a provider that never sees such events.
    """

    save_tokens: Callable[[TokenSet], object]
    grant_rejected: Callable[[], object]


logger = logging.getLogger(__name__)


class ReportsRejectedGrant(DocumentStorage):
    """Wraps a `DocumentStorage`: a ReconnectRequired from any call (the
    provider rejected the user's token) first goes to `hooks.grant_rejected`,
    which marks the connection this storage was built from (so a reconnect
    during the request is never marked), then is raised unchanged. A failure
    of the hook is logged and never replaces the ReconnectRequired."""

    def __init__(self, storage: DocumentStorage, hooks: ConnectionHooks | None) -> None:
        self._storage = storage
        self._hooks = hooks

    def _call[T](self, call: Callable[[], T]) -> T:
        try:
            return call()
        except ReconnectRequired:
            if self._hooks is not None:
                try:
                    self._hooks.grant_rejected()
                except Exception as exc:  # noqa: BLE001  (never replaces the 409)
                    logger.error(
                        "could not mark the connection: %s", type(exc).__name__
                    )
            raise

    def create(self, path: str, content: bytes) -> FileInfo:
        return self._call(lambda: self._storage.create(path, content))

    def replace(self, path: str, content: bytes) -> FileInfo:
        return self._call(lambda: self._storage.replace(path, content))

    def download(self, path: str) -> bytes:
        return self._call(lambda: self._storage.download(path))

    def get_metadata(self, path: str) -> FileInfo:
        return self._call(lambda: self._storage.get_metadata(path))

    def list_files(self, path: str) -> list[FileInfo]:
        return self._call(lambda: self._storage.list_files(path))

    def move(self, from_path: str, to_path: str) -> FileInfo:
        return self._call(lambda: self._storage.move(from_path, to_path))

    def delete(self, path: str) -> None:
        self._call(lambda: self._storage.delete(path))

    def check_health(self) -> None:
        self._call(self._storage.check_health)


class Connector[P](Protocol):
    """One provider's OAuth flow and provider construction (#111, step 3).

    `P` is the contract the provider is built as. `exchange`, `refresh` and
    `revoke` may raise `ProviderTemporarilyUnavailable`.
    """

    @property
    def provider(self) -> Provider: ...

    @property
    def required_scopes(self) -> frozenset[str]: ...

    @property
    def revoke_url(self) -> str:
        """Where the user can remove this app's access at the provider by
        hand, shown when `revoke` fails."""
        ...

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
        `invalid_grant`.

        Must give up within REFRESH_TIMEOUT (set the HTTP client's timeout
        to it) and raise ProviderTemporarilyUnavailable: it runs under the
        refresh lock. The service does not cut it short itself, because a
        refresh abandoned after the provider rotated the refresh token would
        lose the new one."""
        ...

    def revoke(self, tokens: TokenSet) -> bool:
        """Revoke the grant at the provider; False if that failed."""
        ...

    def build(
        self,
        tokens: TokenSet,
        settings: Mapping[str, object],
        hooks: ConnectionHooks | None = None,
    ) -> P:
        """The contract provider acting as this account. No network call.
        Raises SettingsRequired if a setting the provider needs is missing.

        `hooks` (#113) is passed by `ConnectionService.providers_for`; a
        connector whose provider can refresh a grant on its own, or learn
        that it was revoked, during a call uses it to report that. Every
        connector accepts it and may ignore it."""
        ...


@runtime_checkable
class RevokeUrlForAccount(Protocol):
    """Optional: a connector whose manual-revoke page depends on the account
    (Trello's contains the username). `Connector.revoke_url` is the generic
    one."""

    def revoke_url_for(self, account_label: str) -> str: ...


@dataclass(frozen=True)
class ConnectorSet:
    """The connector for each provider."""

    trello: Connector[IssueProvider]
    google_calendar: Connector[CalendarService]
    dropbox: Connector[DocumentStorage]

    def get(self, provider: Provider) -> Connector[object]:
        connector: Connector[object] = getattr(self, provider)
        return connector


class ProviderNotRequested(LookupError):
    """An operation read a provider it did not list in `needs`: a bug in that
    operation, not a user or provider problem."""


@dataclass(frozen=True)
class ProviderSet:
    """The providers one operation needs, built for one request from one
    user's tokens.

    Only the providers named in `ConnectionService.providers_for(..., needs)`
    are built. Reading any other raises ProviderNotRequested, so an operation
    can never use a provider it did not check the user's connection for.
    """

    _tracker: IssueProvider | None = None
    _calendar: CalendarService | None = None
    _storage: DocumentStorage | None = None

    @property
    def tracker(self) -> IssueProvider:
        if self._tracker is None:
            raise ProviderNotRequested("trello")
        return self._tracker

    @property
    def calendar(self) -> CalendarService:
        if self._calendar is None:
            raise ProviderNotRequested("google_calendar")
        return self._calendar

    @property
    def storage(self) -> DocumentStorage:
        if self._storage is None:
            raise ProviderNotRequested("dropbox")
        return self._storage


# The variable naming each provider's connector as a `module:attr` import
# path. Startup reads them with `connector_paths_from_env` and builds the
# connectors with `load_connectors`.
CONNECTOR_VARIABLES: Mapping[Provider, str] = {
    "trello": "TRELLO_CONNECTOR",
    "google_calendar": "GOOGLE_CALENDAR_CONNECTOR",
    "dropbox": "DROPBOX_CONNECTOR",
}


def connector_paths_from_env(environ: Mapping[str, str]) -> dict[Provider, str]:
    """Each provider's connector import path, from CONNECTOR_VARIABLES.

    Raises ConfigError naming the first variable that is missing or blank
    (never a value), for `load_connectors`.
    """
    paths: dict[Provider, str] = {}
    for provider in PROVIDERS:
        variable = CONNECTOR_VARIABLES[provider]
        value = environ.get(variable, "").strip()
        if not value:
            raise ConfigError(f"{variable} is not set")
        paths[provider] = value
    return paths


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
    implementation (config.py). Raises ConfigError naming the variable
    (TRELLO_CONNECTOR, ...), never its value.

    The paths come from `connector_paths_from_env` (TRELLO_CONNECTOR,
    GOOGLE_CALENDAR_CONNECTOR, DROPBOX_CONNECTOR).

    A ConfigError from the factory itself (a connector's `from_env` naming a
    missing variable) is passed on unchanged.
    """
    # Keyed by variable name, so every error names the variable (never a value).
    paths = {
        CONNECTOR_VARIABLES[provider]: path for provider, path in import_paths.items()
    }
    connectors: dict[Provider, object] = {}
    for provider in PROVIDERS:
        variable = CONNECTOR_VARIABLES[provider]
        factory = resolve_import_path(variable, paths)
        try:
            connector = factory()
        except ConfigError:
            # The connector's own message names its variable, never a value.
            raise
        except Exception:  # noqa: BLE001  (any failure means unusable configuration)
            raise ConfigError(
                f"{variable} names a connector that could not be built"
            ) from None
        if (
            not all(
                callable(getattr(connector, op, None)) for op in _CONNECTOR_OPERATIONS
            )
            or getattr(connector, "provider", None) != provider
            or not isinstance(getattr(connector, "revoke_url", None), str)
        ):
            raise ConfigError(f"{variable} does not name a {provider} connector")
        connectors[provider] = connector
    return ConnectorSet(
        trello=cast(Connector[IssueProvider], connectors["trello"]),
        google_calendar=cast(Connector[CalendarService], connectors["google_calendar"]),
        dropbox=cast(Connector[DocumentStorage], connectors["dropbox"]),
    )
