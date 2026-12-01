"""The account lifecycle (#110): reading it, renaming it and deleting it.

Changing the display name and deleting the account are sensitive actions:
they need **recent authentication**, a session whose Clerk sign-in
(`authenticated_at`) is at most 15 minutes old. Refreshing a session keeps
`authenticated_at`, so only signing in again satisfies it.

Deleting an account releases every claim the user held (#106, decision 12),
in this order:

1. Each provider connection: the row is deleted first, so new work stops,
   then the token is revoked at the provider, best effort
   (`AccountConnections.disconnect`, #111).
2. One transaction deletes the user's rows in every table of
   `schema.USER_DATA_TABLES`, then the `users` row. The user's sessions are
   among them, so every token of the account stops working.
3. The Clerk user is deleted. If that fails, the local deletion stands, and
   `account_delete_clerk_failed` is logged so it can be retried by hand.

Clerk is deleted last on purpose: if the local deletion failed after it,
the user could no longer sign in to retry.

Security events are one JSON line each, with the user's ID and a fixed
outcome, never a token or a display name.
"""

import json
import logging
import unicodedata
import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Protocol

from ospsd_team4_product.auth.clerk import ClerkClient, ClerkError
from ospsd_team4_product.auth.models import Account, CurrentUser
from ospsd_team4_product.auth.service import Unauthenticated
from ospsd_team4_product.auth.store import AuthStore
from ospsd_team4_product.connections.connector import PROVIDERS
from ospsd_team4_product.connections.flow import ConnectFlow

logger = logging.getLogger("ospsd_team4_product.auth")

RECENT_AUTHENTICATION = timedelta(minutes=15)
DISPLAY_NAME_MAX = 40


class ReauthenticationRequired(Exception):
    """A sensitive action on a session signed in too long ago.

    `action` is for logs only.
    """

    def __init__(self, action: str) -> None:
        super().__init__(action)
        self.action = action


class AccountConnections(Protocol):
    """The user's provider connections, as account deletion needs them.

    `FlowConnections` implements this over #111's `ConnectFlow` (its
    `disconnect` deletes the row, then revokes at the provider).
    `NoConnections` is the default for a service built without one.
    """

    def providers(self, user_id: uuid.UUID) -> Sequence[str]:
        """The providers the user has a connection to, in any status."""
        ...

    def disconnect(self, user_id: uuid.UUID, provider: str) -> bool:
        """Delete the connection, then revoke its token at the provider.

        Returns whether the provider confirmed the revoke. May raise if the
        revoke failed; the row is deleted first either way.
        """
        ...


class NoConnections:
    """Nobody has a connection."""

    def providers(self, user_id: uuid.UUID) -> Sequence[str]:
        return ()

    def disconnect(self, user_id: uuid.UUID, provider: str) -> bool:
        return False


class FlowConnections:
    """`AccountConnections` over #111's `ConnectFlow`."""

    def __init__(self, flow: ConnectFlow) -> None:
        self._flow = flow

    def providers(self, user_id: uuid.UUID) -> Sequence[str]:
        return [
            provider
            for provider in PROVIDERS
            if self._flow.service.record(user_id, provider) is not None
        ]

    def disconnect(self, user_id: uuid.UUID, provider: str) -> bool:
        result = self._flow.disconnect(
            user_id, next(p for p in PROVIDERS if p == provider)
        )
        return result is not None and result.revoked_at_provider


def display_name_problem(value: str) -> str | None:
    """Why `value` is not a valid display name, or None if it is.

    Valid: no control characters (Unicode category C*: Cc, Cf, Cs, Co, Cn)
    anywhere, and 1 to 40 characters after trimming whitespace.
    """
    if any(unicodedata.category(ch).startswith("C") for ch in value):
        return "must not contain control characters"
    if not 1 <= len(value.strip()) <= DISPLAY_NAME_MAX:
        return f"must be 1 to {DISPLAY_NAME_MAX} characters after trimming"
    return None


def _event(level: int, event: str, user_id: uuid.UUID, **fields: object) -> None:
    logger.log(level, json.dumps({"event": event, "user_id": str(user_id)} | fields))


class AccountService:
    """`connections` may be replaced after startup, like `clerk.http`."""

    def __init__(
        self,
        store: AuthStore,
        clerk: ClerkClient,
        connections: AccountConnections | None = None,
    ) -> None:
        self.store = store
        self.clerk = clerk
        self.connections: AccountConnections = connections or NoConnections()

    def require_recent(self, user: CurrentUser, now: datetime, action: str) -> None:
        if now - user.authenticated_at > RECENT_AUTHENTICATION:
            _event(
                logging.INFO,
                "reauthentication_required",
                user.id,
                action=action,
            )
            raise ReauthenticationRequired(action)

    def get(self, user: CurrentUser) -> Account:
        account = self.store.get_account(user.id)
        if account is None:  # deleted since the session was checked
            raise Unauthenticated("user_deleted")
        return account

    def rename(self, user: CurrentUser, display_name: str, now: datetime) -> Account:
        """`display_name` must already be valid (`display_name_problem`)."""
        self.require_recent(user, now, "rename")
        account = self.store.set_display_name(user.id, display_name.strip())
        if account is None:
            raise Unauthenticated("user_deleted")
        _event(logging.INFO, "display_name_changed", user.id)
        return account

    def delete(self, user: CurrentUser, now: datetime) -> None:
        """Delete the account and everything stored for it. See the module
        docstring for the order."""
        self.require_recent(user, now, "delete_account")
        revoke_failures = 0
        for provider in self.connections.providers(user.id):
            try:
                revoked = self.connections.disconnect(user.id, provider)
                reason = "provider_did_not_confirm"
            except Exception as exc:  # noqa: BLE001  (revoking is best effort)
                revoked, reason = False, type(exc).__name__
            if not revoked:
                revoke_failures += 1
                _event(
                    logging.WARNING,
                    "account_delete_revoke_failed",
                    user.id,
                    provider=provider,
                    outcome=reason,
                )
        clerk_user_id = self.store.delete_user(user.id)
        if clerk_user_id is None:  # deleted by a concurrent request
            raise Unauthenticated("user_deleted")
        clerk_outcome = "deleted"
        try:
            self.clerk.delete_user(clerk_user_id)
        except ClerkError as exc:
            clerk_outcome = "failed"
            # The Clerk user ID is not a secret; it is what a retry needs.
            _event(
                logging.ERROR,
                "account_delete_clerk_failed",
                user.id,
                clerk_user_id=clerk_user_id,
                outcome=str(exc),
            )
        _event(
            logging.WARNING,
            "account_deleted",
            user.id,
            revoke_failures=revoke_failures,
            clerk=clerk_outcome,
        )
