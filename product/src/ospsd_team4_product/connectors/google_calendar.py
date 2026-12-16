"""Google Calendar per user, through team5-calendar v0.2.0 (#113).

`GoogleCalendarConnector` is Google's OAuth web-server flow (authorization
code with PKCE and offline access) for the narrowest calendar scope,
`calendar.events`, plus `openid email` to show which Google account is
connected. It is selected with

    GOOGLE_CALENDAR_CONNECTOR=ospsd_team4_product.connectors.google_calendar:from_env

and configured with GOOGLE_CALENDAR_CLIENT_ID, GOOGLE_CALENDAR_CLIENT_SECRET
(a Web application OAuth client, separate from Clerk's) and PUBLIC_BASE_URL.

team5-calendar has no OAuth flow and no revoke, and it refreshes the
`Credentials` it is given in memory without telling anyone. So:

- `exchange`, `refresh` and `revoke` call Google's endpoints through one
  injected httpx client (tests use httpx.MockTransport).
- `build` gives each request its own `Credentials` and team5-calendar
  service, wrapped so that tokens the package refreshed during a call are
  saved, and a grant Google rejected marks the connection
  `reconnect_required` (ConnectionHooks).

Nothing here logs a token, and no message includes a token, the client
secret, a code or a verifier.
"""

import logging
import os
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt
from calendar_contract import (
    CalendarError,
    CalendarService,
    CreateEvent,
    Event,
    ReplaceEvent,
)
from calendar_contract import ErrorCode as CalendarCode
from google.auth import transport
from google.auth.exceptions import RefreshError, TransportError
from google.oauth2.credentials import Credentials
from team5_calendar import create_calendar_service

from ospsd_team4_product.auth.config import public_base_url
from ospsd_team4_product.config import ConfigError
from ospsd_team4_product.connections.connector import (
    REFRESH_TIMEOUT,
    AccountIdentity,
    AuthorizationFailed,
    ConnectionHooks,
    Provider,
    ProviderTemporarilyUnavailable,
    ReconnectRequired,
    TokenSet,
)

logger = logging.getLogger(__name__)

CLIENT_ID_VARIABLE = "GOOGLE_CALENDAR_CLIENT_ID"
CLIENT_SECRET_VARIABLE = "GOOGLE_CALENDAR_CLIENT_SECRET"

PROVIDER: Provider = "google_calendar"
CALENDAR_EVENTS_SCOPE = "https://www.googleapis.com/auth/calendar.events"
# `openid email` identify the account and grant no calendar access.
AUTHORIZE_SCOPES = f"openid email {CALENDAR_EVENTS_SCOPE}"

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
# Where the user can remove this app's access by hand.
PERMISSIONS_URL = "https://myaccount.google.com/permissions"

# Google issues ID tokens with either form of its issuer.
ISSUERS = ["https://accounts.google.com", "accounts.google.com"]
ALGORITHM = "RS256"
LEEWAY_SECONDS = 60

_TIMEOUT_SECONDS = REFRESH_TIMEOUT.total_seconds()
# OAuth errors that mean "try again" (as google-auth classifies them).
_TRANSIENT_ERRORS = frozenset(
    {"internal_failure", "server_error", "temporarily_unavailable"}
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def new_http_client() -> httpx.Client:
    """The client every Google call uses, bounded by REFRESH_TIMEOUT because
    a refresh runs under the refresh lock."""
    return httpx.Client(timeout=_TIMEOUT_SECONDS)


@dataclass(frozen=True)
class GoogleTokenSet(TokenSet):
    """Tokens from `exchange`, with the account the verified ID token named,
    so `identity` needs no state shared between calls or instances. Only the
    `TokenSet` fields are stored."""

    account: AccountIdentity = field(compare=False, repr=False)


class _Response(transport.Response):
    def __init__(self, status: int, headers: Mapping[str, str], data: bytes) -> None:
        self._status = status
        self._headers = headers
        self._data = data

    @property
    def status(self) -> int:
        return self._status

    @property
    def headers(self) -> Mapping[str, str]:
        return self._headers

    @property
    def data(self) -> bytes:
        return self._data


class _HttpxRequest(transport.Request):
    """google-auth's `Request` over the injected httpx client.

    A failure Google marks as temporary (a 5xx, 408 or 429, or an error such
    as `temporarily_unavailable`) raises TransportError at once. Otherwise
    google-auth would retry it itself, sleeping for seconds, under the
    refresh lock.
    """

    def __init__(self, http: httpx.Client, timeout: float) -> None:
        self._http = http
        self._timeout = timeout

    def __call__(  # type: ignore[no-untyped-def]
        self,
        url,
        method="GET",
        body=None,
        headers=None,
        timeout=None,
        **kwargs,
    ):
        try:
            response = self._http.request(
                method, url, content=body, headers=headers, timeout=self._timeout
            )
        except httpx.HTTPError as exc:
            raise TransportError(type(exc).__name__, retryable=True) from None
        if response.status_code in transport.DEFAULT_RETRYABLE_STATUS_CODES:
            raise TransportError(f"status {response.status_code}", retryable=True)
        if _error_code(response) in _TRANSIENT_ERRORS:
            raise TransportError("temporarily unavailable", retryable=True)
        return _Response(response.status_code, response.headers, response.content)


def _error_code(response: httpx.Response) -> str | None:
    try:
        error = response.json().get("error")
    except ValueError, AttributeError:
        return None
    return error if isinstance(error, str) else None


def _naive_utc(moment: datetime) -> datetime:
    """google-auth keeps expiry as a naive UTC datetime."""
    return moment.astimezone(UTC).replace(tzinfo=None)


def _aware_utc(moment: datetime) -> datetime:
    return moment.replace(tzinfo=UTC)


class _InvalidIdToken(Exception):
    """The ID token is not a valid one for this client."""


def _is_oauth_error(value: str) -> bool:
    """An RFC 6749 error code (`invalid_grant`), safe to keep."""
    return 0 < len(value) <= 64 and all(c.islower() or c == "_" for c in value)


def _tokens_of(credentials: Credentials, previous: TokenSet) -> TokenSet:
    """The tokens `credentials` holds now. The refresh token and scopes are
    kept unless Google returned a different refresh token."""
    expiry = credentials.expiry
    return TokenSet(
        access_token=str(credentials.token),
        refresh_token=credentials.refresh_token or previous.refresh_token,
        access_expires_at=_aware_utc(expiry) if expiry else previous.access_expires_at,
        scopes=previous.scopes,
    )


class GoogleCalendarConnector:
    """A `Connector[CalendarService]` for Google Calendar."""

    provider: Provider = PROVIDER
    required_scopes = frozenset({CALENDAR_EVENTS_SCOPE})
    revoke_url = PERMISSIONS_URL

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        redirect_uri: str,
        http: httpx.Client,
        now: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._redirect_uri = redirect_uri
        self._http = http
        self._now = now
        self._keys: dict[str, Any] = {}
        self._keys_lock = threading.Lock()

    def __repr__(self) -> str:
        return "GoogleCalendarConnector()"

    # The OAuth flow

    def authorize_url(self, state: str, code_challenge: str) -> str:
        query = urlencode(
            {
                "client_id": self._client_id,
                "redirect_uri": self._redirect_uri,
                "response_type": "code",
                "scope": AUTHORIZE_SCOPES,
                "access_type": "offline",
                "prompt": "consent",
                "include_granted_scopes": "false",
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{AUTHORIZE_URL}?{query}"

    def exchange(self, code: str, verifier: str) -> TokenSet:
        """Trade the code for tokens. Raises AuthorizationFailed (the code
        was refused, no refresh token came back, or the ID token is not
        ours) or ProviderTemporarilyUnavailable. Whenever it raises after
        Google issued a grant, that grant is revoked first, best effort."""
        data = self._token_request(
            {
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "redirect_uri": self._redirect_uri,
            }
        )
        access = data.get("access_token")
        expires_in = data.get("expires_in")
        if (
            not isinstance(access, str)
            or not access
            or not isinstance(expires_in, int | float)
            or isinstance(expires_in, bool)
        ):
            raise ProviderTemporarilyUnavailable(PROVIDER, "unusable token response")
        refresh = data.get("refresh_token")
        refresh = refresh if isinstance(refresh, str) and refresh else None
        scope = data.get("scope")
        granted = frozenset(scope.split()) if isinstance(scope, str) else frozenset()
        issued = TokenSet(
            access_token=access,
            refresh_token=refresh,
            access_expires_at=self._now() + timedelta(seconds=expires_in),
            scopes=granted,
        )
        if refresh is None:
            # Google issues one on the account's first consent. Without it
            # the connection could not outlive the access token.
            self.revoke(issued)
            raise AuthorizationFailed(PROVIDER, "no_refresh_token")
        try:
            account = self._verify_id_token(data.get("id_token"))
        except _InvalidIdToken:
            self.revoke(issued)
            raise AuthorizationFailed(PROVIDER, "invalid_id_token") from None
        except ProviderTemporarilyUnavailable:
            self.revoke(issued)
            raise
        return GoogleTokenSet(
            access_token=access,
            refresh_token=refresh,
            access_expires_at=issued.access_expires_at,
            scopes=granted,
            account=account,
        )

    def _token_request(self, form: Mapping[str, str]) -> dict[str, Any]:
        try:
            response = self._http.post(TOKEN_URL, data=form, timeout=_TIMEOUT_SECONDS)
        except httpx.HTTPError:
            raise ProviderTemporarilyUnavailable(PROVIDER, "token endpoint") from None
        if response.status_code >= 500:
            raise ProviderTemporarilyUnavailable(PROVIDER, "token endpoint")
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            if response.status_code >= 400:
                raise AuthorizationFailed(PROVIDER, "invalid_response")
            raise ProviderTemporarilyUnavailable(PROVIDER, "unusable token response")
        if response.status_code != 200:
            error = body.get("error")
            if error in _TRANSIENT_ERRORS:
                raise ProviderTemporarilyUnavailable(PROVIDER, "token endpoint")
            raise AuthorizationFailed(
                PROVIDER,
                error
                if isinstance(error, str) and _is_oauth_error(error)
                else "invalid_response",
            )
        return body

    def identity(self, tokens: TokenSet) -> AccountIdentity:
        if isinstance(tokens, GoogleTokenSet):
            return tokens.account
        # Only `exchange` verifies who the tokens belong to.
        raise ProviderTemporarilyUnavailable(PROVIDER, "identity unavailable")

    # ID token verification

    def _verify_id_token(self, id_token: object) -> AccountIdentity:
        """The verified `sub` and `email`. Raises _InvalidIdToken, or
        ProviderTemporarilyUnavailable if Google's keys cannot be fetched."""
        if not isinstance(id_token, str) or not id_token:
            raise _InvalidIdToken
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError:
            raise _InvalidIdToken from None
        kid = header.get("kid")
        if header.get("alg") != ALGORITHM or not isinstance(kid, str):
            raise _InvalidIdToken
        key = self._key(kid)
        try:
            claims = jwt.decode(
                id_token,
                key,
                algorithms=[ALGORITHM],
                audience=self._client_id,
                issuer=ISSUERS,
                leeway=LEEWAY_SECONDS,
                options={"require": ["exp", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError:
            raise _InvalidIdToken from None
        sub, email = claims.get("sub"), claims.get("email")
        if not (isinstance(sub, str) and sub):
            raise _InvalidIdToken
        return AccountIdentity(sub, email if isinstance(email, str) and email else sub)

    def _fetch_keys(self) -> None:
        try:
            response = self._http.get(JWKS_URL, timeout=_TIMEOUT_SECONDS)
            response.raise_for_status()
            keys = jwt.PyJWKSet.from_dict(response.json())
        except httpx.HTTPError, ValueError, jwt.PyJWTError:
            raise ProviderTemporarilyUnavailable(PROVIDER, "signing keys") from None
        with self._keys_lock:
            self._keys = {key.key_id: key.key for key in keys.keys if key.key_id}

    def _key(self, kid: str) -> Any:
        key = self._keys.get(kid)
        if key is None:
            self._fetch_keys()  # once: the signing key may have rotated
            key = self._keys.get(kid)
        if key is None:
            raise _InvalidIdToken
        return key

    # Refresh and revoke

    def refresh(self, tokens: TokenSet) -> TokenSet:
        """A new access token. Raises ReconnectRequired("revoked") if Google
        rejected the refresh token, ProviderTemporarilyUnavailable on any
        transient failure."""
        credentials = self._credentials(tokens)
        try:
            credentials.refresh(_HttpxRequest(self._http, _TIMEOUT_SECONDS))
        except RefreshError as exc:
            if exc.retryable:
                raise ProviderTemporarilyUnavailable(PROVIDER, "refresh") from None
            raise ReconnectRequired(PROVIDER, "revoked") from None
        except TransportError, httpx.HTTPError:
            raise ProviderTemporarilyUnavailable(PROVIDER, "refresh") from None
        if not credentials.token or credentials.expiry is None:
            raise ProviderTemporarilyUnavailable(PROVIDER, "unusable token response")
        return _tokens_of(credentials, tokens)

    def revoke(self, tokens: TokenSet) -> bool:
        """Revoke the whole grant at Google. Never raises."""
        token = tokens.refresh_token or tokens.access_token
        try:
            response = self._http.post(
                REVOKE_URL, data={"token": token}, timeout=_TIMEOUT_SECONDS
            )
        except Exception:  # noqa: BLE001  (revoking is best effort)
            return False
        return response.status_code == 200

    # Building the provider

    def _credentials(self, tokens: TokenSet) -> Credentials:
        return Credentials(
            token=tokens.access_token,
            refresh_token=tokens.refresh_token,
            client_id=self._client_id,
            client_secret=self._client_secret,
            token_uri=TOKEN_URL,
            # team5-calendar checks the scope on the object it is given.
            scopes=[CALENDAR_EVENTS_SCOPE],
            expiry=_naive_utc(tokens.access_expires_at),
        )

    def build(
        self,
        tokens: TokenSet,
        settings: Mapping[str, object],
        hooks: ConnectionHooks | None = None,
    ) -> CalendarService:
        """One team5-calendar service for this request, acting as this
        account. No network call: team5-calendar authorizes on its first
        operation."""
        grant = self._credentials(tokens)
        return _PersistingCalendarService(
            create_calendar_service(credentials=grant), grant, tokens, hooks
        )


def from_env(environ: Mapping[str, str] = os.environ) -> GoogleCalendarConnector:
    """The connector as configured by GOOGLE_CALENDAR_CLIENT_ID,
    GOOGLE_CALENDAR_CLIENT_SECRET and PUBLIC_BASE_URL. Raises ConfigError
    naming the variable (never its value) if one is missing or unusable."""
    client_id = environ.get(CLIENT_ID_VARIABLE, "").strip()
    if not client_id:
        raise ConfigError(f"Missing required configuration: {CLIENT_ID_VARIABLE}")
    client_secret = environ.get(CLIENT_SECRET_VARIABLE, "").strip()
    if not client_secret:
        raise ConfigError(f"Missing required configuration: {CLIENT_SECRET_VARIABLE}")
    base = public_base_url(environ)
    return GoogleCalendarConnector(
        client_id=client_id,
        client_secret=client_secret,
        redirect_uri=f"{base}/v1/connections/{PROVIDER}/callback",
        http=new_http_client(),
    )


class _PersistingCalendarService:
    """A CalendarService that reports what happened to its grant (#113).

    team5-calendar refreshes the `Credentials` in place, with no callback, so
    after every operation (even a failed one: a refresh may precede the
    failure) this compares them with what was loaded and passes any change
    to `hooks.save_tokens`. A failure to save never replaces the operation's
    result or error: an event that was created must still be reported.

    A `CalendarError(PROVIDER_UNAVAILABLE, retryable=False)` is
    team5-calendar's "the grant was revoked or is invalid", so
    `hooks.grant_rejected` marks the connection `reconnect_required`, and the
    original error is raised.
    """

    def __init__(
        self,
        service: CalendarService,
        grant: Credentials,
        loaded: TokenSet,
        hooks: ConnectionHooks | None,
    ) -> None:
        self._service = service
        self._grant = grant
        self._loaded = loaded
        self._hooks = hooks

    def create(self, request: CreateEvent) -> Event:
        with self._reporting():
            return self._service.create(request)

    def get(self, event_id: str) -> Event:
        with self._reporting():
            return self._service.get(event_id)

    def replace(self, event_id: str, request: ReplaceEvent) -> Event:
        with self._reporting():
            return self._service.replace(event_id, request)

    def delete(self, event_id: str) -> None:
        with self._reporting():
            self._service.delete(event_id)

    @contextmanager
    def _reporting(self) -> Iterator[None]:
        error: CalendarError | None = None
        try:
            yield
        except CalendarError as exc:
            error = exc
            raise
        finally:
            self._report(error)

    def _changed(self) -> TokenSet | None:
        if self._grant.token is None:
            return None
        current = _tokens_of(self._grant, self._loaded)
        loaded = self._loaded
        if (
            current.access_token == loaded.access_token
            and current.access_expires_at == loaded.access_expires_at
            and current.refresh_token == loaded.refresh_token
        ):
            return None
        return current

    def _report(self, error: CalendarError | None) -> None:
        hooks = self._hooks
        if hooks is None:
            return
        changed = self._changed()
        if changed is not None:
            try:
                hooks.save_tokens(changed)
                self._loaded = changed
            except Exception as exc:  # noqa: BLE001  (never replaces the result)
                # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure -- logs only the exception class name, never token values
                logger.error(
                    "could not save refreshed calendar tokens: %s", type(exc).__name__
                )
        if (
            error is not None
            and error.code == CalendarCode.PROVIDER_UNAVAILABLE
            and not error.retryable
        ):
            try:
                hooks.grant_rejected()
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "could not mark the calendar connection: %s", type(exc).__name__
                )
