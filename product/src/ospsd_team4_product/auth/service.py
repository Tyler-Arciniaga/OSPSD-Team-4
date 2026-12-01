"""Sign-in and sessions (#106 "Sign-in flow", #107).

1. `start`: validate the TUI's loopback redirect, state and PKCE challenge,
   save a pending sign-in with this service's own `state_C`, nonce and PKCE
   verifier, and return Clerk's authorize URL.
2. `callback`: consume the pending sign-in once, exchange Clerk's code,
   verify the ID token, upsert the user by Clerk `sub` (never by email) and
   mint a 60-second one-time login code for the TUI.
3. `exchange`: the TUI proves it started the sign-in (PKCE) and gets a
   session: an opaque access token (1 hour) and refresh token.
4. `refresh` rotates both tokens; a replayed refresh token revokes the
   session. Sessions last 30 days without a refresh, 90 days at most.

Tokens are `secrets.token_urlsafe(32)`, stored only as SHA-256 digests.
"""

import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urlencode

from ospsd_team4_product import security_log
from ospsd_team4_product.auth.clerk import ClerkClient, ClerkError
from ospsd_team4_product.auth.models import (
    AuthRequest,
    CurrentUser,
    LoginCode,
    NewSession,
    ReuseDetected,
    Rotation,
    User,
)
from ospsd_team4_product.auth.store import AuthStore
from ospsd_team4_product.security_log import Event

logger = logging.getLogger("ospsd_team4_product.auth")

AUTH_REQUEST_LIFETIME = timedelta(minutes=10)
LOGIN_CODE_LIFETIME = timedelta(seconds=60)
ACCESS_LIFETIME = timedelta(hours=1)
REFRESH_SLIDING_LIFETIME = timedelta(days=30)
SESSION_ABSOLUTE_LIFETIME = timedelta(days=90)
LAST_USED_GRANULARITY = timedelta(minutes=1)
# How long an ended session (revoked or expired) is kept before a sign-in
# deletes it. Until then, signing out of it again still succeeds.
DEAD_ROW_RETENTION = timedelta(days=7)

ACCESS_PREFIX = "fd_at_"
REFRESH_PREFIX = "fd_rt_"
# secrets.token_urlsafe(32) is 43 URL-safe characters.
_TOKEN_BODY = r"[A-Za-z0-9_-]{43}"
ACCESS_TOKEN = re.compile(ACCESS_PREFIX + _TOKEN_BODY)
REFRESH_TOKEN = re.compile(REFRESH_PREFIX + _TOKEN_BODY)
LOGIN_CODE = re.compile(_TOKEN_BODY)

_LOOPBACK = re.compile(r"http://127\.0\.0\.1:(?P<port>[1-9][0-9]{3,4})/callback")
_STATE = re.compile(r"[A-Za-z0-9_-]{16,128}")
_CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")
_VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}")  # RFC 7636 §4.1

DISPLAY_NAME_MAX = 40
FALLBACK_DISPLAY_NAME = "user"


class SignInError(Exception):
    """The browser sign-in cannot continue. `page` is the message to show;
    `reason` is for logs only."""

    def __init__(self, page: str, reason: str) -> None:
        super().__init__(reason)
        self.page = page
        self.reason = reason


class Unauthenticated(Exception):
    """Missing, malformed, unknown, expired or revoked credential.

    `reason` is for logs only; callers always get the same response.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


INVALID_REQUEST_PAGE = (
    "This sign-in request is not valid. Start again from the terminal."
)
EXPIRED_PAGE = "This sign-in link has expired. Start again from the terminal."
FAILED_PAGE = "Sign-in failed. Start again from the terminal."


@dataclass(frozen=True)
class Tokens:
    access_token: str
    access_expires_in: int
    refresh_token: str
    refresh_expires_in: int
    user: User


def digest(secret: str) -> bytes:
    return hashlib.sha256(secret.encode()).digest()


def s256(verifier: str) -> str:
    """The PKCE S256 challenge of `verifier` (RFC 7636 §4.2)."""
    raw = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def valid_loopback(redirect_uri: str) -> bool:
    match = _LOOPBACK.fullmatch(redirect_uri)
    return match is not None and 1024 <= int(match["port"]) <= 65535


def default_display_name(name: str | None, email: str) -> str:
    """Clerk's `name`, else the part of the email before `@`: trimmed, no
    control characters, at most 40 characters."""
    for candidate in (name or "", email.partition("@")[0]):
        cleaned = "".join(
            ch for ch in candidate if not unicodedata.category(ch).startswith("C")
        ).strip()
        if cleaned:
            return cleaned[:DISPLAY_NAME_MAX].strip()
    return FALLBACK_DISPLAY_NAME


def _log(event: str, reason: str) -> None:
    """One JSON line: an event and a fixed reason, never a value."""
    logger.warning(json.dumps({"event": event, "reason": reason}))


# The `action` of each security event (security_log.py).
START_ACTION = "GET /auth/start"
CALLBACK_ACTION = "GET /auth/callback"
TOKEN_ACTION = "POST /auth/token"
REFRESH_ACTION = "POST /auth/refresh"
LOGOUT_ACTION = "POST /auth/logout"
LOGOUT_ALL_ACTION = "POST /auth/logout-all"


def _sign_in_failed(action: str, reason: str, *, denied: bool = True) -> None:
    security_log.emit(
        Event.SIGN_IN_FAILED,
        actor=None,
        action=action,
        outcome="denied" if denied else "failed",
        reason=reason,
    )


def _seconds(delta: timedelta) -> int:
    return max(0, int(delta.total_seconds()))


class AuthService:
    def __init__(self, store: AuthStore, clerk: ClerkClient) -> None:
        self.store = store
        self.clerk = clerk

    # Browser steps

    def start(
        self,
        *,
        redirect_uri: str | None,
        state: str | None,
        code_challenge: str | None,
        code_challenge_method: str | None,
        now: datetime,
    ) -> str:
        """Save a pending sign-in and return Clerk's authorize URL."""
        if not (
            redirect_uri
            and valid_loopback(redirect_uri)
            and state
            and _STATE.fullmatch(state)
            and code_challenge
            and _CHALLENGE.fullmatch(code_challenge)
            and code_challenge_method == "S256"
        ):
            _log("sign_in_rejected", "invalid_start_request")
            _sign_in_failed(START_ACTION, "invalid_start_request")
            raise SignInError(INVALID_REQUEST_PAGE, "invalid_start_request")
        state_c = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        verifier_c = secrets.token_urlsafe(48)
        self.store.create_auth_request(
            AuthRequest(
                state_hash=digest(state_c),
                nonce_hash=digest(nonce),
                verifier_c=verifier_c,
                challenge_t=code_challenge,
                state_t=state,
                redirect_uri=redirect_uri,
                created_at=now,
                expires_at=now + AUTH_REQUEST_LIFETIME,
            ),
            now,
        )
        return self.clerk.authorize_url(
            state=state_c, nonce=nonce, code_challenge=s256(verifier_c)
        )

    def callback(
        self,
        *,
        state: str | None,
        code: str | None,
        error: str | None,
        now: datetime,
    ) -> str:
        """Finish Clerk's half of the sign-in; return the TUI redirect URL."""
        request = self.store.consume_auth_request(digest(state)) if state else None
        if request is None or request.expires_at <= now:
            _log("sign_in_rejected", "unknown_or_expired_state")
            _sign_in_failed(CALLBACK_ACTION, "unknown_or_expired_state")
            raise SignInError(EXPIRED_PAGE, "unknown_or_expired_state")
        if error is not None:
            _log("sign_in_denied", "provider_error")
            _sign_in_failed(CALLBACK_ACTION, "provider_access_denied")
            return self._tui_url(
                request.redirect_uri, error="access_denied", state=request.state_t
            )
        if not code:
            _log("sign_in_rejected", "missing_code")
            _sign_in_failed(CALLBACK_ACTION, "missing_code")
            raise SignInError(FAILED_PAGE, "missing_code")
        try:
            identity = self.clerk.verify(self.clerk.exchange(code, request.verifier_c))
        except ClerkError as exc:
            _log("sign_in_rejected", str(exc))
            # ClerkError's message is a fixed reason word (clerk.py).
            _sign_in_failed(CALLBACK_ACTION, str(exc), denied=False)
            raise SignInError(FAILED_PAGE, str(exc)) from None
        if not hmac.compare_digest(digest(identity.nonce), request.nonce_hash):
            _log("sign_in_rejected", "nonce_mismatch")
            _sign_in_failed(CALLBACK_ACTION, "nonce_mismatch")
            raise SignInError(FAILED_PAGE, "nonce_mismatch")
        if not identity.email_verified:
            _log("sign_in_rejected", "email_not_verified")
            _sign_in_failed(CALLBACK_ACTION, "email_not_verified")
            raise SignInError(FAILED_PAGE, "email_not_verified")
        user = self.store.upsert_user(
            identity.sub, default_display_name(identity.name, identity.email)
        )
        # Opportunistic cleanup, once per sign-in (like expired pending
        # sign-ins in create_auth_request), so ended sessions and spent
        # login codes do not pile up.
        self.store.delete_dead_rows(now, before=now - DEAD_ROW_RETENTION)
        login_code = secrets.token_urlsafe(32)
        self.store.create_login_code(
            LoginCode(
                code_hash=digest(login_code),
                user_id=user.id,
                challenge_t=request.challenge_t,
                redirect_uri=request.redirect_uri,
                created_at=now,
                expires_at=now + LOGIN_CODE_LIFETIME,
            )
        )
        return self._tui_url(
            request.redirect_uri, code=login_code, state=request.state_t
        )

    @staticmethod
    def _tui_url(redirect_uri: str, **query: str) -> str:
        return f"{redirect_uri}?{urlencode(query)}"

    # Token endpoints

    def _new_tokens(self) -> tuple[str, str]:
        return (
            ACCESS_PREFIX + secrets.token_urlsafe(32),
            REFRESH_PREFIX + secrets.token_urlsafe(32),
        )

    def exchange(
        self, *, code: str, code_verifier: str, redirect_uri: str, now: datetime
    ) -> Tokens:
        """Redeem a one-time login code for a new session."""
        if not (LOGIN_CODE.fullmatch(code) and _VERIFIER.fullmatch(code_verifier)):
            self._token_exchange_failed("malformed_login_code")
            raise Unauthenticated("malformed_login_code")

        def accept(row: LoginCode) -> bool:
            return hmac.compare_digest(
                s256(code_verifier), row.challenge_t
            ) and hmac.compare_digest(redirect_uri, row.redirect_uri)

        access, refresh = self._new_tokens()
        session = NewSession(
            id=uuid.uuid4(),
            access_hash=digest(access),
            access_expires_at=now + ACCESS_LIFETIME,
            refresh_hash=digest(refresh),
            refresh_expires_at=now + REFRESH_SLIDING_LIFETIME,
            created_at=now,
        )
        user = self.store.exchange_login_code(digest(code), now, accept, session)
        if user is None:
            self._token_exchange_failed("login_code_rejected")
            raise Unauthenticated("login_code_rejected")
        security_log.emit(
            Event.SIGN_IN, actor=str(user.id), action=TOKEN_ACTION, outcome="success"
        )
        return Tokens(
            access_token=access,
            access_expires_in=_seconds(ACCESS_LIFETIME),
            refresh_token=refresh,
            refresh_expires_in=_seconds(REFRESH_SLIDING_LIFETIME),
            user=user,
        )

    def refresh(self, *, refresh_token: str, now: datetime) -> Tokens:
        """Rotate a session's tokens."""
        if not REFRESH_TOKEN.fullmatch(refresh_token):
            raise Unauthenticated("malformed_refresh_token")
        access, refresh = self._new_tokens()
        info = self.store.rotate_refresh(
            digest(refresh_token),
            now,
            Rotation(
                access_hash=digest(access),
                access_expires_at=now + ACCESS_LIFETIME,
                refresh_hash=digest(refresh),
            ),
            sliding=REFRESH_SLIDING_LIFETIME,
            absolute=SESSION_ABSOLUTE_LIFETIME,
        )
        if isinstance(info, ReuseDetected):
            security_log.emit(
                Event.REFRESH_REUSE_DETECTED,
                actor=str(info.user_id),
                action=REFRESH_ACTION,
                outcome="denied",
                reason="session_revoked",
            )
            raise Unauthenticated("refresh_reuse_detected")
        if info is None:
            raise Unauthenticated("refresh_rejected")
        security_log.emit(
            Event.SESSION_REFRESHED,
            actor=str(info.user.id),
            action=REFRESH_ACTION,
            outcome="success",
        )
        return Tokens(
            access_token=access,
            access_expires_in=_seconds(ACCESS_LIFETIME),
            refresh_token=refresh,
            refresh_expires_in=_seconds(info.refresh_expires_at - now),
            user=info.user,
        )

    @staticmethod
    def _token_exchange_failed(reason: str) -> None:
        security_log.emit(
            Event.TOKEN_EXCHANGE_FAILED,
            actor=None,
            action=TOKEN_ACTION,
            outcome="denied",
            reason=reason,
        )

    def refresh_session(self, refresh_token: str) -> uuid.UUID | None:
        """The session a refresh token belongs to (current or replaced), for
        its rate limit. A read only; None for an unknown or malformed token."""
        if not REFRESH_TOKEN.fullmatch(refresh_token):
            return None
        return self.store.find_refresh_session(digest(refresh_token))

    # Bearer credentials

    def authenticate(self, access_token: str, now: datetime) -> CurrentUser:
        if not ACCESS_TOKEN.fullmatch(access_token):
            raise Unauthenticated("malformed_access_token")
        user = self.store.authenticate(
            digest(access_token), now, touch_before=now - LAST_USED_GRANULARITY
        )
        if user is None:
            raise Unauthenticated("unknown_expired_or_revoked")
        return user

    def logout(self, access_token: str, now: datetime, *, everywhere: bool) -> None:
        """Revoke the token's session, or every session of its user.

        Signing out this session is idempotent: an expired or already revoked
        access token still names its session, so repeating it succeeds, for
        DEAD_ROW_RETENTION after the session ended (then a sign-in may delete
        the session and the token becomes unknown).

        Signing out everywhere needs a valid session (current, unexpired and
        not revoked), exactly like any protected request. Otherwise a stolen
        token that was already revoked could still sign its owner out on
        every device.

        An unknown or malformed token is rejected in both cases.
        """
        if not ACCESS_TOKEN.fullmatch(access_token):
            raise Unauthenticated("malformed_access_token")
        if everywhere:
            user = self.authenticate(access_token, now)
            self.store.revoke_user_sessions(user.id, now)
            security_log.emit(
                Event.SIGN_OUT_ALL,
                actor=str(user.id),
                action=LOGOUT_ALL_ACTION,
                outcome="success",
            )
            return
        found = self.store.find_session(digest(access_token))
        if found is None:
            raise Unauthenticated("unknown_access_token")
        session_id, user_id = found
        self.store.revoke_session(session_id, now)
        security_log.emit(
            Event.SIGN_OUT, actor=str(user_id), action=LOGOUT_ACTION, outcome="success"
        )
