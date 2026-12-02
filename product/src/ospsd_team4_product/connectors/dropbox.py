"""The Dropbox connector (#114): one user's Dropbox App Folder as the
`DocumentStorage` an operation writes the standup doc to.

The OAuth app is a Scoped App with **App Folder** access and only the
permissions `files.content.read` and `files.content.write`
(`account_info.read` is the default every app has; it is used only to show
which account is connected). `DROPBOX_APP_KEY` and `DROPBOX_APP_SECRET` are
the app's identity, not one user's credentials, and the redirect URI is
`<PUBLIC_BASE_URL>/v1/connections/dropbox/callback`.

Select it with `DROPBOX_CONNECTOR=ospsd_team4_product.connectors.dropbox:DropboxConnector`
(Team 3's `dropbox-client-impl`) or
`...:Team1DropboxConnector` (Team 1's `team1_dropbox`). They differ only in
which package wraps the SDK client.

The SDK client is built from the user's access token alone, with no refresh
token and no app secret, so the SDK cannot refresh behind the service's
refresh lock (connections/service.py): `ConnectionService` refreshes a token
that is near expiry before `build`, and saves the result. The expiry is
passed as a naive UTC datetime, which is what the SDK compares it with.

A Dropbox auth error during an operation (an expired or revoked token)
reaches the caller as `ReconnectRequired`, whichever package wrapped the SDK
(`_ReconnectOnAuthError`).

Importing Team 3's package loads a `.env` file (its `auth.py` calls
`load_dotenv()`), so startup checks for the removed variables again after
connectors are loaded (main.py).

No token appears in a log line, exception message or repr.
"""

import os
import re
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import dropbox
import httpx
from cloud_storage_api import DocumentStorage, FileInfo
from dropbox.exceptions import AuthError
from dropbox_client_impl.document_storage import DropboxDocumentStorage
from dropbox_client_impl.dropbox_impl import DropboxClient
from team1_dropbox import Team1DropboxStorage

from ospsd_team4_product.auth.config import PUBLIC_BASE_URL
from ospsd_team4_product.config import ConfigError
from ospsd_team4_product.connections.connector import (
    REFRESH_TIMEOUT,
    AccountIdentity,
    AuthorizationFailed,
    ConnectionHooks,
    Provider,
    ProviderTemporarilyUnavailable,
    ReconnectReason,
    ReconnectRequired,
    ReportsRejectedGrant,
    TokenSet,
)
from ospsd_team4_product.connections.service import REFRESH_MARGIN

APP_KEY = "DROPBOX_APP_KEY"
APP_SECRET = "DROPBOX_APP_SECRET"

AUTHORIZE_URL = "https://www.dropbox.com/oauth2/authorize"
TOKEN_URL = "https://api.dropboxapi.com/oauth2/token"
REVOKE_URL = "https://www.dropbox.com/account/connected_apps"
CALLBACK_PATH = "/v1/connections/dropbox/callback"

# The two files permissions a grant must carry to be usable.
SCOPES = ("files.content.read", "files.content.write")
# Read once, at connect, to label the connection with the account's email
# (`users/get_current_account`). A `scope` parameter limits the token to the
# scopes it lists, so this one must be requested too.
ACCOUNT_INFO_SCOPE = "account_info.read"
REQUESTED_SCOPES = (ACCOUNT_INFO_SCOPE, *SCOPES)

# Each Dropbox API call made for a request gives up after this long, and
# retries a rate limit at most MAX_RATE_LIMIT_RETRIES times (the SDK's default
# retries without end).
API_TIMEOUT_SECONDS = 10.0
MAX_RATE_LIMIT_RETRIES = 2

_OAUTH_ERROR = re.compile(r"[a-z_]{1,64}")


class _Rejected(Exception):
    """The token endpoint answered with an OAuth error (a 4xx). `error` is
    its short error code only: never a description, code or token."""

    def __init__(self, error: str) -> None:
        super().__init__(error)
        self.error = error


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _find_auth_error(exc: BaseException) -> AuthError | None:
    """The SDK's AuthError in `exc`'s cause and context chain, if any: both
    storage packages keep it there when they translate it."""
    seen: set[int] = set()
    pending: BaseException | None = exc
    while pending is not None and id(pending) not in seen:
        if isinstance(pending, AuthError):
            return pending
        seen.add(id(pending))
        pending = pending.__cause__ or pending.__context__
    return None


def _reconnect_reason(auth_error: AuthError) -> ReconnectReason:
    is_expired = getattr(auth_error.error, "is_expired_access_token", None)
    return "expired" if callable(is_expired) and is_expired() else "revoked"


@contextmanager
def _auth_errors_need_reconnect() -> Iterator[None]:
    try:
        yield
    except Exception as exc:
        auth_error = _find_auth_error(exc)
        if auth_error is None:
            raise
        raise ReconnectRequired("dropbox", _reconnect_reason(auth_error)) from None


class _ReconnectOnAuthError(DocumentStorage):
    """Delegates every contract method; a Dropbox auth error in whatever a
    call raises becomes ReconnectRequired, and anything else passes through."""

    def __init__(self, storage: DocumentStorage) -> None:
        self._storage = storage

    def create(self, path: str, content: bytes) -> FileInfo:
        with _auth_errors_need_reconnect():
            return self._storage.create(path, content)

    def replace(self, path: str, content: bytes) -> FileInfo:
        with _auth_errors_need_reconnect():
            return self._storage.replace(path, content)

    def download(self, path: str) -> bytes:
        with _auth_errors_need_reconnect():
            return self._storage.download(path)

    def get_metadata(self, path: str) -> FileInfo:
        with _auth_errors_need_reconnect():
            return self._storage.get_metadata(path)

    def list_files(self, path: str) -> list[FileInfo]:
        with _auth_errors_need_reconnect():
            return self._storage.list_files(path)

    def move(self, from_path: str, to_path: str) -> FileInfo:
        with _auth_errors_need_reconnect():
            return self._storage.move(from_path, to_path)

    def delete(self, path: str) -> None:
        with _auth_errors_need_reconnect():
            self._storage.delete(path)

    def check_health(self) -> None:
        with _auth_errors_need_reconnect():
            self._storage.check_health()


class DropboxConnector:
    """A `Connector[DocumentStorage]` for Dropbox, over Team 3's package.

    Built with no arguments for `DROPBOX_CONNECTOR`: the app's key and
    secret and the public base URL come from the environment, and a missing
    one raises ConfigError naming the variable (never a value). Tests inject
    every dependency: `http` (an `httpx.Client`, to fake Dropbox's OAuth
    server), `dropbox_factory` (to stand in for `dropbox.Dropbox`) and `now`.
    """

    provider: Provider = "dropbox"
    required_scopes: frozenset[str] = frozenset(SCOPES)
    revoke_url = REVOKE_URL

    def __init__(
        self,
        *,
        app_key: str | None = None,
        app_secret: str | None = None,
        redirect_uri: str | None = None,
        http: httpx.Client | None = None,
        dropbox_factory: Callable[..., dropbox.Dropbox] = dropbox.Dropbox,
        now: Callable[[], datetime] = _utc_now,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        env = os.environ if environ is None else environ
        self._app_key = app_key or _required(APP_KEY, env)
        self._app_secret = app_secret or _required(APP_SECRET, env)
        self._redirect_uri = redirect_uri or (
            _required(PUBLIC_BASE_URL, env).rstrip("/") + CALLBACK_PATH
        )
        # Bounded like every refresh: it runs while a row is locked.
        self._http = http or httpx.Client(timeout=REFRESH_TIMEOUT.total_seconds())
        self._dropbox_factory = dropbox_factory
        self._now = now

    def __repr__(self) -> str:
        return f"{type(self).__name__}()"

    # OAuth

    def authorize_url(self, state: str, code_challenge: str) -> str:
        query = urlencode(
            {
                "client_id": self._app_key,
                "response_type": "code",
                # Without it Dropbox issues no refresh token.
                "token_access_type": "offline",
                "redirect_uri": self._redirect_uri,
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
                "scope": " ".join(REQUESTED_SCOPES),
            }
        )
        return f"{AUTHORIZE_URL}?{query}"

    def exchange(self, code: str, verifier: str) -> TokenSet:
        try:
            body = self._token_request(
                {
                    "grant_type": "authorization_code",
                    "code": code,
                    "code_verifier": verifier,
                    "redirect_uri": self._redirect_uri,
                }
            )
        except _Rejected as exc:
            raise AuthorizationFailed("dropbox", exc.error) from None
        tokens = self._tokens(body, refresh_token=body.get("refresh_token"))
        # Both are checked here, not left to the connect flow: a grant that
        # cannot be refreshed or lacks a files permission is unusable, and is
        # revoked so it does not linger in the user's Dropbox.
        if not tokens.refresh_token:
            self._revoke_access_token(tokens.access_token, tokens.access_expires_at)
            raise AuthorizationFailed("dropbox", "missing_refresh_token")
        if not self.required_scopes <= tokens.scopes:
            self._revoke_access_token(tokens.access_token, tokens.access_expires_at)
            raise AuthorizationFailed("dropbox", "insufficient_scope")
        return tokens

    def identity(self, tokens: TokenSet) -> AccountIdentity:
        dbx = self._dbx(tokens.access_token, tokens.access_expires_at)
        try:
            account = dbx.users_get_current_account()
        except AuthError:
            raise ReconnectRequired("dropbox", "revoked") from None
        except Exception:  # noqa: BLE001  (the SDK and requests raise many types)
            raise ProviderTemporarilyUnavailable(
                "dropbox", "the account could not be read"
            ) from None
        return AccountIdentity(str(account.account_id), str(account.email))

    def refresh(self, tokens: TokenSet) -> TokenSet:
        if tokens.refresh_token is None:
            raise ReconnectRequired("dropbox", "expired")
        try:
            body = self._token_request(
                {"grant_type": "refresh_token", "refresh_token": tokens.refresh_token}
            )
        except _Rejected as exc:
            if exc.error == "invalid_grant":
                raise ReconnectRequired("dropbox", "revoked") from None
            # Anything else (invalid_client, ...) is this service's own
            # configuration, not the user's grant: do not make them reconnect.
            raise ProviderTemporarilyUnavailable(
                "dropbox", f"the token endpoint refused the request ({exc.error})"
            ) from None
        # Dropbox refresh tokens do not rotate, and the response has no new
        # one: keep the old token, and its scopes if none are reported.
        return self._tokens(
            body, refresh_token=tokens.refresh_token, scopes=tokens.scopes
        )

    def revoke(self, tokens: TokenSet) -> bool:
        """Revoke the whole grant, refresh token included. An access token
        that expired (they last about four hours) is first replaced, once,
        by a refresh; that new token is not saved, because the connection is
        already deleted and refresh tokens do not rotate."""
        access, expires_at = tokens.access_token, tokens.access_expires_at
        if (
            tokens.refresh_token is not None
            and expires_at - self._now() <= REFRESH_MARGIN
        ):
            try:
                fresh = self.refresh(tokens)
            except ReconnectRequired, ProviderTemporarilyUnavailable:
                return False
            access, expires_at = fresh.access_token, fresh.access_expires_at
        return self._revoke_access_token(access, expires_at)

    def build(
        self,
        tokens: TokenSet,
        settings: Mapping[str, object],
        hooks: ConnectionHooks | None = None,
    ) -> DocumentStorage:
        # The SDK client cannot refresh on its own, so `hooks.save_tokens` is
        # never needed. A rejected token becomes ReconnectRequired, which
        # marks the connection this client was built from (`grant_rejected`).
        dbx = self._dbx(tokens.access_token, tokens.access_expires_at)
        return ReportsRejectedGrant(_ReconnectOnAuthError(self._wrap(dbx)), hooks)

    def _wrap(self, dbx: dropbox.Dropbox) -> DocumentStorage:
        """The package that turns the SDK client into the storage contract."""
        return DropboxDocumentStorage(client=DropboxClient(dbx=dbx))

    # Helpers

    def _dbx(self, access_token: str, expires_at: datetime) -> dropbox.Dropbox:
        """An SDK client for this one access token. Deliberately no refresh
        token, app key or app secret: the SDK then never refreshes, so every
        refresh goes through the service's lock. The expiry is naive UTC,
        which the SDK compares with `datetime.utcnow()`."""
        return self._dropbox_factory(
            oauth2_access_token=access_token,
            oauth2_access_token_expiration=expires_at.astimezone(UTC).replace(
                tzinfo=None
            ),
            timeout=API_TIMEOUT_SECONDS,
            max_retries_on_rate_limit=MAX_RATE_LIMIT_RETRIES,
        )

    def _revoke_access_token(self, access_token: str, expires_at: datetime) -> bool:
        try:
            self._dbx(access_token, expires_at).auth_token_revoke()
        except Exception:  # noqa: BLE001  (revoking is best effort)
            return False
        return True

    def _token_request(self, form: dict[str, str]) -> dict[str, Any]:
        """POST to the token endpoint; the parsed 200 body. Raises _Rejected
        for an OAuth error (4xx) and ProviderTemporarilyUnavailable for a
        timeout, a transport error, a 5xx or a body that cannot be used."""
        data = form | {"client_id": self._app_key, "client_secret": self._app_secret}
        try:
            response = self._http.post(TOKEN_URL, data=data)
        except httpx.HTTPError:
            raise ProviderTemporarilyUnavailable(
                "dropbox", "the token endpoint could not be reached"
            ) from None
        body = _json_object(response)
        if response.status_code == httpx.codes.OK:
            if isinstance(body.get("access_token"), str) and isinstance(
                body.get("expires_in"), int | float
            ):
                return body
        elif (
            httpx.codes.BAD_REQUEST
            <= response.status_code
            < httpx.codes.INTERNAL_SERVER_ERROR
            and response.status_code != httpx.codes.TOO_MANY_REQUESTS
        ):
            error = body.get("error")
            raise _Rejected(
                error
                if isinstance(error, str) and _OAUTH_ERROR.fullmatch(error)
                else "invalid_request"
            )
        raise ProviderTemporarilyUnavailable(
            "dropbox", "the token endpoint gave an unusable answer"
        )

    def _tokens(
        self,
        body: dict[str, Any],
        *,
        refresh_token: object,
        scopes: frozenset[str] = frozenset(),
    ) -> TokenSet:
        granted = body.get("scope")
        return TokenSet(
            access_token=body["access_token"],
            refresh_token=refresh_token if isinstance(refresh_token, str) else None,
            access_expires_at=self._now() + timedelta(seconds=body["expires_in"]),
            scopes=frozenset(granted.split()) if isinstance(granted, str) else scopes,
        )


class Team1DropboxConnector(DropboxConnector):
    """The same OAuth and per-user client, wrapped by Team 1's
    `Team1DropboxStorage` (`team1_dropbox`) instead of Team 3's package."""

    def _wrap(self, dbx: dropbox.Dropbox) -> DocumentStorage:
        return Team1DropboxStorage(client=dbx)


def _required(variable: str, environ: Mapping[str, str]) -> str:
    value = environ.get(variable, "").strip()
    if not value:
        raise ConfigError(f"Missing required configuration: {variable}")
    return value


def _json_object(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}
