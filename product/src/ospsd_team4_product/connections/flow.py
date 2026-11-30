"""Connecting and disconnecting a provider (#111, step 4).

Connect is a browser round trip bound to the user who started it:

1. `start` (`POST /v1/connections/{provider}`, signed in): a random
   `state` and a PKCE pair. The pending connect is saved by `sha256(state)`
   with the caller's user and session, for 10 minutes. Returns the
   provider's consent URL.
2. `callback` (`GET /v1/connections/{provider}/callback`, the browser, no
   session): consumes the pending connect once and rejects, storing nothing,
   a missing, used or expired `state`, another provider's `state`, a session
   signed out since, a provider `error`, and granted scopes narrower than
   `required_scopes`. Otherwise it exchanges the code and stores the tokens
   under the user who started the connect, whoever's browser finished it.

Disconnect deletes the connection first, so new work stops at once, with
the user's saved plans if the provider was the calendar or the tracker
(decision 12) in the same transaction, and only then revokes at the
provider, best effort.
"""

import hashlib
import json
import logging
import secrets
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from ospsd_team4_product.auth.service import s256
from ospsd_team4_product.connections.connector import (
    AuthorizationFailed,
    ConnectorSet,
    Provider,
    ProviderTemporarilyUnavailable,
    ReconnectRequired,
    RevokeUrlForAccount,
    TokenSet,
)
from ospsd_team4_product.connections.repository import (
    ConnectionRecord,
    ConnectionRepository,
    ConnectRequest,
)
from ospsd_team4_product.connections.service import (
    ConnectionService,
    revoke_quietly,
)

logger = logging.getLogger("ospsd_team4_product.connections")

CONNECT_REQUEST_LIFETIME = timedelta(minutes=10)

EXPIRED_PAGE = (
    "This connect link has expired or was already used. Start again from the terminal."
)
FAILED_PAGE = "Connecting failed. Start again from the terminal."
SIGNED_OUT_PAGE = "You signed out after starting this connect. Sign in and start again."
DENIED_PAGE = "Access was not granted. Start again from the terminal to connect."
SCOPES_PAGE = (
    "Not every permission Focus Day needs was granted."
    " Start again from the terminal and allow all of them."
)
# What to show when a provider granted fewer scopes than it needs, for the
# providers whose consent screen lets the user untick one (#113).
SCOPES_PAGES: Mapping[Provider, str] = {
    "google_calendar": (
        "Calendar access was not granted. Connect again and allow calendar access."
    ),
}
UNAVAILABLE_PAGE = "The provider is unavailable. Try again from the terminal."


class ConnectFailed(Exception):
    """The callback stored nothing. `page` is shown to the browser;
    `reason` is for logs only."""

    def __init__(self, page: str, reason: str, status: int = 400) -> None:
        super().__init__(reason)
        self.page = page
        self.reason = reason
        self.status = status


@dataclass(frozen=True)
class Started:
    authorize_url: str
    expires_at: datetime


@dataclass(frozen=True)
class Disconnected:
    revoked_at_provider: bool
    # Where to remove access by hand, when revoking failed.
    revoke_url: str | None


def _log(event: str, provider: str, reason: str) -> None:
    """One JSON line: fixed values only, never a code, state or token."""
    logger.warning(json.dumps({"event": event, "provider": provider, "reason": reason}))


def _digest(state: str) -> bytes:
    return hashlib.sha256(state.encode()).digest()


class ConnectFlow:
    def __init__(
        self,
        *,
        service: ConnectionService,
        repository: ConnectionRepository,
        connectors: ConnectorSet,
        session_active: Callable[[uuid.UUID], bool],
        now: Callable[[], datetime],
    ) -> None:
        self.service = service
        self._repository = repository
        self._connectors = connectors
        self._session_active = session_active
        self._now = now

    def start(
        self, user_id: uuid.UUID, session_id: uuid.UUID, provider: Provider
    ) -> Started:
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(48)
        now = self._now()
        expires_at = now + CONNECT_REQUEST_LIFETIME
        self._repository.create_connect_request(
            ConnectRequest(
                state_hash=_digest(state),
                user_id=user_id,
                session_id=session_id,
                provider=provider,
                pkce_verifier=verifier,
                expires_at=expires_at,
            ),
            now,
        )
        url = self._connectors.get(provider).authorize_url(state, s256(verifier))
        return Started(authorize_url=url, expires_at=expires_at)

    def callback(
        self,
        provider: Provider,
        *,
        state: str | None,
        code: str | None,
        error: str | None,
    ) -> str:
        """Store the connection; returns its account label. Raises
        ConnectFailed, having stored nothing."""
        request = (
            self._repository.consume_connect_request(_digest(state)) if state else None
        )
        if request is None or request.expires_at <= self._now():
            _log("connect_rejected", provider, "unknown_or_expired_state")
            raise ConnectFailed(EXPIRED_PAGE, "unknown_or_expired_state")
        if request.provider != provider:
            _log("connect_rejected", provider, "provider_mismatch")
            raise ConnectFailed(FAILED_PAGE, "provider_mismatch")
        if not self._session_active(request.session_id):
            _log("connect_rejected", provider, "session_revoked")
            raise ConnectFailed(SIGNED_OUT_PAGE, "session_revoked")
        if error is not None:
            _log("connect_denied", provider, "provider_error")
            raise ConnectFailed(DENIED_PAGE, "provider_error")
        if not code:
            _log("connect_rejected", provider, "missing_code")
            raise ConnectFailed(FAILED_PAGE, "missing_code")
        connector = self._connectors.get(provider)
        try:
            tokens = connector.exchange(code, request.pkce_verifier)
        except AuthorizationFailed:
            _log("connect_rejected", provider, "code_rejected")
            raise ConnectFailed(FAILED_PAGE, "code_rejected") from None
        except ProviderTemporarilyUnavailable:
            _log("connect_rejected", provider, "provider_unavailable")
            raise ConnectFailed(
                UNAVAILABLE_PAGE, "provider_unavailable", status=503
            ) from None
        if not connector.required_scopes <= tokens.scopes:
            _log("connect_rejected", provider, "insufficient_scopes")
            self._revoke_quietly(provider, tokens)
            raise ConnectFailed(
                SCOPES_PAGES.get(provider, SCOPES_PAGE), "insufficient_scopes"
            )
        try:
            record = self.service.record_connection(request.user_id, provider, tokens)
        except AuthorizationFailed:
            # The provider refused to say whose tokens these are (Trello:
            # `members/me` answered 401 or 403): nothing was stored.
            _log("connect_rejected", provider, "identity_rejected")
            self._revoke_quietly(provider, tokens)
            raise ConnectFailed(FAILED_PAGE, "identity_rejected") from None
        except ReconnectRequired, ProviderTemporarilyUnavailable:
            _log("connect_rejected", provider, "identity_unavailable")
            raise ConnectFailed(
                UNAVAILABLE_PAGE, "identity_unavailable", status=503
            ) from None
        logger.info(
            json.dumps(
                {
                    "event": "connected",
                    "provider": provider,
                    "user_id": str(request.user_id),
                    "connection_id": str(record.id),
                }
            )
        )
        return record.account_label

    def _revoke_quietly(self, provider: Provider, tokens: TokenSet) -> bool:
        return revoke_quietly(self._connectors.get(provider), tokens)

    def disconnect(self, user_id: uuid.UUID, provider: Provider) -> Disconnected | None:
        """None if there was no connection (idempotent). The connection (and,
        for the calendar and tracker, the saved plans) is deleted in one
        transaction before revoking, so a failure there leaves everything
        for a retry, and revoking never stops the delete."""
        record = self.service.disconnect(user_id, provider)
        if record is None:
            return None
        revoked = record.tokens is not None and self._revoke_quietly(
            provider, record.tokens
        )
        logger.info(
            json.dumps(
                {
                    "event": "disconnected",
                    "provider": provider,
                    "user_id": str(user_id),
                    "revoked_at_provider": revoked,
                }
            )
        )
        return Disconnected(
            revoked_at_provider=revoked,
            revoke_url=None if revoked else self._revoke_url(provider, record),
        )

    def _revoke_url(self, provider: Provider, record: ConnectionRecord) -> str:
        connector = self._connectors.get(provider)
        if isinstance(connector, RevokeUrlForAccount):
            return connector.revoke_url_for(record.account_label)
        return connector.revoke_url
