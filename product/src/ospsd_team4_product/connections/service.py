"""Per-user provider access (#111, steps 5 and 6).

Every operation gets the providers it needs from
`ConnectionService.providers_for(user_id, needs)`, built per request from
the calling user's own tokens. Nothing is built at startup, and a user with
no connection gets `ReconnectRequired`, never another account's provider.

`RepositoryConnectionService` works over a `ConnectionRepository`. In
Postgres (connections/store.py) tokens are encrypted, and an access token
that expires within REFRESH_MARGIN is refreshed under a row lock shared by
every instance, so exactly one of them calls the provider.

The HTTP endpoints are in connections/routes.py, and the connect and
disconnect flows in connections/flow.py.
"""

import logging
import uuid
from collections.abc import Callable, Collection, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol

from ospsd_team4_product.connections.connector import (
    PROVIDERS,
    ConnectionHooks,
    Connector,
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

# Disconnecting these deletes the user's saved plans (#106 decision 12): a
# plan's events and issues belong to the calendar and tracker accounts.
PLAN_PROVIDERS: frozenset[Provider] = frozenset({"trello", "google_calendar"})

# As GET /v1/connections reports it.
ConnectionStatus = Literal["connected", "reconnect_required", "not_connected"]


class ConnectionService(Protocol):
    def providers_for(
        self, user_id: uuid.UUID, needs: Collection[Provider]
    ) -> ProviderSet:
        """The providers an operation needs, built now from the user's own
        tokens. Only those in `needs` are built: issue-status needs only
        `trello`, so it works without a calendar or storage connection.

        Every needed connection is checked before any provider is built.
        Raises ReconnectRequired for the first needed provider (in PROVIDERS
        order) that is not usable, or ProviderTemporarilyUnavailable if a
        needed refresh failed transiently. An empty `needs` is a ValueError.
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
        self,
        user_id: uuid.UUID,
        provider: Provider,
        tokens: TokenSet,
        *,
        connection_id: uuid.UUID | None = None,
    ) -> bool:
        """Save tokens a provider library replaced during a call (#113).
        Returns whether anything was saved; a connection removed meanwhile is
        not recreated. With `connection_id`, only that connection is
        written: if the user disconnected and connected again since, the new
        connection (another `id`) is left alone."""
        ...

    def mark_reconnect_required(
        self,
        user_id: uuid.UUID,
        provider: Provider,
        *,
        connection_id: uuid.UUID | None = None,
    ) -> bool:
        """The provider rejected the grant during a call (#113): set the
        connection `reconnect_required` and drop its tokens. Returns False,
        changing nothing, if there is no active connection (it was removed
        or already marked), or, with `connection_id`, if the current one has
        another `id`."""
        ...

    def record(self, user_id: uuid.UUID, provider: Provider) -> ConnectionRecord | None:
        """The stored connection, for `GET /v1/connections` (never its tokens
        in a response), or None."""
        ...

    def update_settings(
        self,
        user_id: uuid.UUID,
        provider: Provider,
        connection_id: uuid.UUID,
        settings: Mapping[str, object],
    ) -> ConnectionRecord | None:
        """Replace the settings of the connection `connection_id` (the one
        the caller read: a reconnect since is not changed) and return it, or
        None if it is gone."""
        ...

    def record_connection(
        self,
        user_id: uuid.UUID,
        provider: Provider,
        tokens: TokenSet,
        settings: Mapping[str, object] | None = None,
    ) -> ConnectionRecord:
        """Store a new active connection for tokens from `Connector.exchange`,
        replacing any previous one (with a new `id`). See
        RepositoryConnectionService.record_connection for reconnecting the
        same or another account."""
        ...

    def disconnect(
        self, user_id: uuid.UUID, provider: Provider
    ) -> ConnectionRecord | None:
        """Delete the connection (and, for PLAN_PROVIDERS, the user's saved
        plans, in one transaction) and return it, with its tokens for
        revoking, or None if there was none."""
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

    def providers_for(
        self, user_id: uuid.UUID, needs: Collection[Provider]
    ) -> ProviderSet:
        needed = [provider for provider in PROVIDERS if provider in needs]
        if not needed or len(set(needs)) != len(needed):
            raise ValueError(f"needs must name providers from {PROVIDERS}")
        # Every needed connection's tokens first, so nothing is built when one
        # of them is unusable.
        ready = {provider: self._build(user_id, provider) for provider in needed}
        connectors = self._connectors
        return ProviderSet(
            _tracker=connectors.trello.build(*ready["trello"])
            if "trello" in ready
            else None,
            _calendar=connectors.google_calendar.build(*ready["google_calendar"])
            if "google_calendar" in ready
            else None,
            _storage=connectors.dropbox.build(*ready["dropbox"])
            if "dropbox" in ready
            else None,
        )

    def _hooks(
        self, user_id: uuid.UUID, provider: Provider, connection_id: uuid.UUID
    ) -> ConnectionHooks:
        """Hooks that act only on the connection the provider was built from:
        a disconnect and reconnect (maybe another account) while a request
        runs must not let its old grant write to, or mark, the new one."""
        return ConnectionHooks(
            save_tokens=lambda tokens: self.save_if_changed(
                user_id, provider, tokens, connection_id=connection_id
            ),
            grant_rejected=lambda: self.mark_reconnect_required(
                user_id, provider, connection_id=connection_id
            ),
        )

    def _build(
        self, user_id: uuid.UUID, provider: Provider
    ) -> tuple[TokenSet, Mapping[str, object], ConnectionHooks]:
        # The id first: if the connection is replaced while the tokens are
        # read, the hooks then act on nothing rather than on the new one.
        first = self._repository.get(user_id, provider)
        tokens = self.tokens(user_id, provider)
        record = self._repository.get(user_id, provider)
        if first is None or record is None:  # disconnected since tokens() read it
            raise ReconnectRequired(provider, "not_connected")
        return tokens, record.settings, self._hooks(user_id, provider, first.id)

    def record(self, user_id: uuid.UUID, provider: Provider) -> ConnectionRecord | None:
        return self._repository.get(user_id, provider)

    def update_settings(
        self,
        user_id: uuid.UUID,
        provider: Provider,
        connection_id: uuid.UUID,
        settings: Mapping[str, object],
    ) -> ConnectionRecord | None:
        return self._repository.update_settings(
            user_id, provider, connection_id, settings, self._now()
        )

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
        if not self._needs_refresh(tokens):
            return tokens
        if tokens.refresh_token is None:
            if self._expired_beyond_refresh(tokens):
                raise ReconnectRequired(provider, "expired")
            return tokens  # still valid for now, and cannot be refreshed
        return self._refresh_locked(user_id, provider)

    def _refresh_locked(self, user_id: uuid.UUID, provider: Provider) -> TokenSet:
        """Refresh under the row lock and save every returned token.

        The row is re-read under the lock (`SELECT … FOR UPDATE` in
        Postgres): another instance may have refreshed it while this one
        waited, and then its tokens are used as they are, so only one
        refresh reaches the provider. The new tokens, including a rotated
        refresh token, are saved in the same transaction.
        """
        connector = self._connectors.get(provider)
        rejected: ReconnectRequired | None = None
        with self._repository.lock_for_refresh(user_id, provider) as locked:
            current = _usable_tokens(locked.record, provider)
            if not self._needs_refresh(current) or current.refresh_token is None:
                return current
            try:
                refreshed = connector.refresh(current)
            except ReconnectRequired as exc:
                # Committed when the block ends, before the error is raised.
                locked.mark_reconnect_required(self._now())
                rejected = exc
            else:
                locked.save_tokens(refreshed, self._now())
                return refreshed
            # ProviderTemporarilyUnavailable propagates; nothing was written,
            # so the row is unchanged.
        # Security event: never log tokens, only who and which provider.
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure -- logs only provider name and user_id, never token values
        logger.warning(
            "security event: %s refresh token rejected; user %s must reconnect",
            provider,
            user_id,
        )
        raise rejected

    def _needs_refresh(self, tokens: TokenSet) -> bool:
        return tokens.access_expires_at - self._now() <= REFRESH_MARGIN

    def disconnect(
        self, user_id: uuid.UUID, provider: Provider
    ) -> ConnectionRecord | None:
        """Delete the connection, so new work stops at once, and return it
        (with its tokens, for `revoke`), or None if there was none. For
        PLAN_PROVIDERS the user's saved plans are deleted in the same
        transaction, so a failure deletes neither and a retry finishes."""
        return self._repository.delete(
            user_id, provider, delete_plans=provider in PLAN_PROVIDERS
        )

    def save_if_changed(
        self,
        user_id: uuid.UUID,
        provider: Provider,
        tokens: TokenSet,
        *,
        connection_id: uuid.UUID | None = None,
    ) -> bool:
        record = self._repository.get(user_id, provider)
        if (
            record is None
            or record.status != "active"
            or record.tokens == tokens
            or (connection_id is not None and record.id != connection_id)
        ):
            return False
        # The repository checks the id again in the write itself.
        return self._repository.save_tokens(
            user_id, provider, tokens, self._now(), connection_id=connection_id
        )

    def mark_reconnect_required(
        self,
        user_id: uuid.UUID,
        provider: Provider,
        *,
        connection_id: uuid.UUID | None = None,
    ) -> bool:
        record = self._repository.get(user_id, provider)
        if record is None or record.status != "active":
            return False
        if not self._repository.mark_reconnect_required(
            user_id, provider, self._now(), connection_id=connection_id
        ):
            return False
        # Security event: never log tokens, only who and which provider.
        logger.warning(
            "security event: %s grant rejected during a call; user %s must reconnect",
            provider,
            user_id,
        )
        return True

    def record_connection(
        self,
        user_id: uuid.UUID,
        provider: Provider,
        tokens: TokenSet,
        settings: Mapping[str, object] | None = None,
    ) -> ConnectionRecord:
        """Store a new active connection for tokens from `Connector.exchange`,
        replacing any previous one (with a new `id`). The connect callback
        calls this after its state, session and scope checks
        (connections/flow.py).

        Reconnecting the **same** account keeps what the new exchange did
        not return: the stored refresh token (Google issues one only on an
        account's first consent, so the new tokens may have none) and the
        stored settings, unless new ones are given. Its grant is not
        revoked: at Google that would revoke the new tokens too.

        Connecting a **different** account replaces the old one as a
        disconnect would: for PLAN_PROVIDERS the user's saved plans are
        deleted in the same transaction as the upsert (their events and
        issues are in the old account), and the old grant is then revoked,
        best effort.
        """
        connector = self._connectors.get(provider)
        identity = connector.identity(tokens)
        previous = self._repository.get(user_id, provider)
        same_account = (
            previous is not None
            and previous.external_account_id == identity.external_account_id
        )
        if same_account and previous is not None:
            kept = previous.tokens
            if (
                tokens.refresh_token is None
                and kept is not None
                and kept.refresh_token is not None
            ):
                tokens = replace(tokens, refresh_token=kept.refresh_token)
            if settings is None:
                settings = previous.settings
        replaced = None if same_account else previous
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
        self._repository.upsert(
            record,
            delete_plans=replaced is not None and provider in PLAN_PROVIDERS,
        )
        if replaced is not None and replaced.tokens is not None:
            revoke_quietly(connector, replaced.tokens)
        return record


def revoke_quietly(connector: Connector[object], tokens: TokenSet) -> bool:
    """Revoke at the provider, best effort: False on any failure."""
    try:
        return connector.revoke(tokens)
    except Exception:  # noqa: BLE001  (revoking is best effort)
        return False


def _usable_tokens(record: ConnectionRecord | None, provider: Provider) -> TokenSet:
    if record is None:
        raise ReconnectRequired(provider, "not_connected")
    if record.status != "active" or record.tokens is None:
        raise ReconnectRequired(provider, "revoked")
    return record.tokens
