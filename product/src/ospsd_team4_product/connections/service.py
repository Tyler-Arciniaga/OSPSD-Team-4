"""Per-user provider access (#111, steps 5 and 6).

Every operation gets its providers from `ConnectionService.providers_for`,
built per request from the calling user's own tokens. Nothing is built at
startup, and a user with no connection gets `ReconnectRequired`, never
another account's provider.

Part 1 (this module): the interface, and `RepositoryConnectionService` over a
`ConnectionRepository`, refreshing an access token that expires within
REFRESH_MARGIN in-process.

TODO(#111 part 2):
- `_refresh_locked`: cross-instance coordination. Re-read the row under
  `SELECT … FOR UPDATE` and refresh only if it still needs it, saving every
  returned token in the same transaction.
- Encryption, through the Postgres repository (connections/repository.py).
- The HTTP endpoints (`POST/DELETE /v1/connections/{provider}`, the callback,
  `GET /v1/connections`) and disconnect, including revoke and decision 12.
"""

import logging
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol

from ospsd_team4_product.connections.connector import (
    PROVIDERS,
    ConnectorSet,
    Provider,
    ProviderSet,
    ReconnectRequired,
    TokenSet,
)
from ospsd_team4_product.connections.repository import (
    ConnectionRecord,
    ConnectionRepository,
)

logger = logging.getLogger(__name__)

# An access token expiring sooner than this is refreshed before it is used.
REFRESH_MARGIN = timedelta(seconds=120)

# As GET /v1/connections reports it.
ConnectionStatus = Literal["connected", "reconnect_required", "not_connected"]


class ConnectionService(Protocol):
    def providers_for(self, user_id: uuid.UUID) -> ProviderSet:
        """The user's three providers, built now from the user's own tokens.

        Raises ReconnectRequired for the first provider (in PROVIDERS order)
        that is not usable, or ProviderTemporarilyUnavailable if a needed
        refresh failed transiently.
        """
        ...

    def status(self, user_id: uuid.UUID) -> dict[Provider, ConnectionStatus]:
        """Each provider's status, with no provider call, so an operation can
        fail fast with 409 before doing any work."""
        ...

    def tokens(self, user_id: uuid.UUID, provider: Provider) -> TokenSet:
        """Usable tokens, refreshed first if the access token expires within
        REFRESH_MARGIN. Raises ReconnectRequired or
        ProviderTemporarilyUnavailable."""
        ...

    def save_if_changed(
        self, user_id: uuid.UUID, provider: Provider, tokens: TokenSet
    ) -> bool:
        """Save tokens a provider library replaced during a call (#113).
        Returns whether anything was saved; a connection removed meanwhile is
        not recreated."""
        ...


def _utc_now() -> datetime:
    return datetime.now(UTC)


class RepositoryConnectionService:
    """ConnectionService over a ConnectionRepository and the connectors."""

    def __init__(
        self,
        repository: ConnectionRepository,
        connectors: ConnectorSet,
        *,
        now: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._repository = repository
        self._connectors = connectors
        self._now = now

    def providers_for(self, user_id: uuid.UUID) -> ProviderSet:
        built = {provider: self._build(user_id, provider) for provider in PROVIDERS}
        return ProviderSet(
            tracker=self._connectors.trello.build(*built["trello"]),
            calendar=self._connectors.google_calendar.build(*built["google_calendar"]),
            storage=self._connectors.dropbox.build(*built["dropbox"]),
        )

    def _build(
        self, user_id: uuid.UUID, provider: Provider
    ) -> tuple[TokenSet, Mapping[str, object]]:
        tokens = self.tokens(user_id, provider)
        record = self._repository.get(user_id, provider)
        if record is None:  # disconnected since tokens() read it
            raise ReconnectRequired(provider, "not_connected")
        return tokens, record.settings

    def status(self, user_id: uuid.UUID) -> dict[Provider, ConnectionStatus]:
        return {
            provider: self._status(self._repository.get(user_id, provider))
            for provider in PROVIDERS
        }

    def _status(self, record: ConnectionRecord | None) -> ConnectionStatus:
        if record is None:
            return "not_connected"
        if record.status != "active" or record.tokens is None:
            return "reconnect_required"
        if self._expired_beyond_refresh(record.tokens):
            return "reconnect_required"
        return "connected"

    def _expired_beyond_refresh(self, tokens: TokenSet) -> bool:
        return tokens.refresh_token is None and tokens.access_expires_at <= self._now()

    def tokens(self, user_id: uuid.UUID, provider: Provider) -> TokenSet:
        record = self._repository.get(user_id, provider)
        tokens = _usable_tokens(record, provider)
        if tokens.access_expires_at - self._now() > REFRESH_MARGIN:
            return tokens
        if tokens.refresh_token is None:
            if self._expired_beyond_refresh(tokens):
                raise ReconnectRequired(provider, "expired")
            return tokens  # still valid for now, and cannot be refreshed
        return self._refresh_locked(user_id, provider, tokens)

    def _refresh_locked(
        self, user_id: uuid.UUID, provider: Provider, tokens: TokenSet
    ) -> TokenSet:
        """Refresh and save every returned token.

        TODO(#111 part 2): refresh under the row lock (`SELECT … FOR UPDATE`),
        re-reading the row first since another instance may have refreshed
        it. Part 1 refreshes without a lock, so two concurrent callers may
        both refresh.
        """
        connector = self._connectors.get(provider)
        try:
            refreshed = connector.refresh(tokens)
        except ReconnectRequired:
            self._repository.mark_reconnect_required(user_id, provider, self._now())
            # Security event: never log tokens, only who and which provider.
            logger.warning(
                "security event: %s refresh token rejected; user %s must reconnect",
                provider,
                user_id,
            )
            raise
        # ProviderTemporarilyUnavailable propagates and the row is unchanged.
        if not self._repository.save_tokens(user_id, provider, refreshed, self._now()):
            raise ReconnectRequired(provider, "not_connected")
        return refreshed

    def save_if_changed(
        self, user_id: uuid.UUID, provider: Provider, tokens: TokenSet
    ) -> bool:
        record = self._repository.get(user_id, provider)
        if record is None or record.status != "active" or record.tokens == tokens:
            return False
        return self._repository.save_tokens(user_id, provider, tokens, self._now())

    def record_connection(
        self,
        user_id: uuid.UUID,
        provider: Provider,
        tokens: TokenSet,
        settings: Mapping[str, object] | None = None,
    ) -> ConnectionRecord:
        """Store a new active connection for tokens from `Connector.exchange`,
        replacing any previous one (with a new `id`).

        TODO(#111 part 2): the callback calls this after its state, session
        and scope checks.
        """
        identity = self._connectors.get(provider).identity(tokens)
        now = self._now()
        record = ConnectionRecord(
            id=uuid.uuid4(),
            user_id=user_id,
            provider=provider,
            status="active",
            external_account_id=identity.external_account_id,
            account_label=identity.account_label,
            scopes=tokens.scopes,
            settings=dict(settings or {}),
            tokens=tokens,
            created_at=now,
            updated_at=now,
        )
        self._repository.upsert(record)
        return record


def _usable_tokens(record: ConnectionRecord | None, provider: Provider) -> TokenSet:
    if record is None:
        raise ReconnectRequired(provider, "not_connected")
    if record.status != "active" or record.tokens is None:
        raise ReconnectRequired(provider, "revoked")
    return record.tokens
