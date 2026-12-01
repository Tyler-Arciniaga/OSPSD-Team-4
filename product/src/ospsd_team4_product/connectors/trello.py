"""The Trello connector (#112): one user's Trello account as the
`IssueProvider` an operation reads their chosen list through.

Trello's OAuth 2.0 (3LO) is Atlassian's: authorization code with PKCE, a
one-hour access token and a 90-day refresh token that **rotates**: each
refresh returns a new one and the old one is single use (`ConnectionService`
saves it under the refresh lock, so no two requests refresh with the same
token). `TRELLO_CLIENT_ID` and `TRELLO_CLIENT_SECRET` are the OAuth 2.0
client's identity (Power-Up admin, "OAuth 2.0" tab), not one user's
credentials, and the redirect URI is
`<PUBLIC_BASE_URL>/v1/connections/trello/callback`.

`read:board:trello`, `write:board:trello` (deleting a completed card needs
it) and `offline_access` are requested. Several details are undocumented;
each is one named constant below, and docs/evidence/trello-oauth.md records
what the live check found.

Select it with
`TRELLO_CONNECTOR=ospsd_team4_product.connectors.trello:TrelloConnector`.

A 401 from Trello during an operation reaches the caller as
`ReconnectRequired`; any other failure keeps the tracker's own mapping
(`_ReconnectOnAuthError`). No token or Trello response text appears in a log
line, exception message or repr.
"""

import logging
import os
import re
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote, urlencode

import httpx
from issue_tracker_contract.errors import ErrorCode, ServiceError
from issue_tracker_contract.interface import IssueProvider
from issue_tracker_contract.models import Issue, IssueUpdate
from team_4_issue_tracker_trello import TrelloIssueProvider
from team_4_issue_tracker_trello.provider import BEARER_API_BASE

from ospsd_team4_product.auth.config import PUBLIC_BASE_URL
from ospsd_team4_product.config import ConfigError
from ospsd_team4_product.connections.connector import (
    REFRESH_TIMEOUT,
    AccountIdentity,
    AuthorizationFailed,
    Board,
    ConnectionHooks,
    ListChoice,
    Provider,
    ProviderTemporarilyUnavailable,
    ReconnectRequired,
    SettingsRequired,
    TokenSet,
)

logger = logging.getLogger(__name__)

CLIENT_ID = "TRELLO_CLIENT_ID"
CLIENT_SECRET = "TRELLO_CLIENT_SECRET"

# Spike (a): the docs show both this and `/authorize/oauth/token`.
AUTHORIZE_URL = "https://auth.atlassian.com/authorize"
TOKEN_URL = "https://auth.atlassian.com/oauth/token"
# Spike (b): the host that accepts `Authorization: Bearer`. The same constant
# the package uses, so the two cannot disagree.
API_BASE = BEARER_API_BASE
# Spike (g): where a user removes access by hand when revoking failed, with
# their username (`REVOKE_URL_FOR_USER`) or without it.
REVOKE_URL = "https://trello.com/my/account"
REVOKE_URL_FOR_USER = "https://trello.com/u/{username}/account"
CALLBACK_PATH = "/v1/connections/trello/callback"

# Spike (f): `members/me` works without `read:member:trello`, so it is not
# requested. Live, deleting a card with only `read:board:trello` was a 403:
# the progress step's deletes need `write:board:trello`.
SCOPES = ("read:board:trello", "write:board:trello", "offline_access")

_OAUTH_ERROR = re.compile(r"[a-z_]{1,64}")
_OK = httpx.codes.OK

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(UTC)


class _ReconnectOnAuthError:
    """Delegates every contract method; a Trello 401 (the tracker's
    `access_denied` with cause `provider_status=401`) becomes
    ReconnectRequired, after `hooks.grant_rejected` marks the connection this
    tracker was built from, and anything else, a 403 included, passes
    through. A failure of the hook is logged and never replaces the
    ReconnectRequired."""

    def __init__(self, tracker: IssueProvider, hooks: ConnectionHooks | None) -> None:
        self._tracker = tracker
        self._hooks = hooks

    def _check(self, exc: ServiceError) -> ReconnectRequired | None:
        if exc.code != ErrorCode.ACCESS_DENIED or exc.cause != "provider_status=401":
            return None
        if self._hooks is not None:
            try:
                self._hooks.grant_rejected()
            except Exception as hook_error:  # noqa: BLE001  (never replaces the 409)
                logger.error(
                    "could not mark the connection: %s", type(hook_error).__name__
                )
        return ReconnectRequired("trello", "revoked")

    def get_issue(self, issue_id: str, *, fresh: bool = False) -> Issue:
        try:
            return self._tracker.get_issue(issue_id, fresh=fresh)
        except ServiceError as exc:
            raise self._check(exc) or exc from None

    def update_issue(self, issue_id: str, changes: IssueUpdate) -> Issue:
        try:
            return self._tracker.update_issue(issue_id, changes)
        except ServiceError as exc:
            raise self._check(exc) or exc from None

    def delete_issue(self, issue_id: str) -> None:
        try:
            self._tracker.delete_issue(issue_id)
        except ServiceError as exc:
            raise self._check(exc) or exc from None

    def create_issue(self, title: str) -> Issue:
        try:
            return self._tracker.create_issue(title)
        except ServiceError as exc:
            raise self._check(exc) or exc from None

    def list_issues(self, *, limit: int) -> list[Issue]:
        try:
            return self._tracker.list_issues(limit=limit)
        except ServiceError as exc:
            raise self._check(exc) or exc from None


class TrelloConnector:
    """A `Connector[IssueProvider]` for Trello, over our Trello package.

    Built with no arguments for `TRELLO_CONNECTOR`: the client's id and
    secret and the public base URL come from the environment, and a missing
    one raises ConfigError naming the variable (never a value). Tests inject
    `http` (an `httpx.Client`, to fake Atlassian's OAuth server and Trello)
    and `now`.
    """

    provider: Provider = "trello"
    required_scopes: frozenset[str] = frozenset(SCOPES)
    revoke_url = REVOKE_URL

    def __init__(
        self,
        *,
        client_id: str | None = None,
        client_secret: str | None = None,
        redirect_uri: str | None = None,
        http: httpx.Client | None = None,
        now: Callable[[], datetime] = _utc_now,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        env = os.environ if environ is None else environ
        self._client_id = client_id or _required(CLIENT_ID, env)
        self._client_secret = client_secret or _required(CLIENT_SECRET, env)
        self._redirect_uri = redirect_uri or (
            _required(PUBLIC_BASE_URL, env).rstrip("/") + CALLBACK_PATH
        )
        # Bounded like every refresh: it runs while a row is locked.
        self._http = http or httpx.Client(timeout=REFRESH_TIMEOUT.total_seconds())
        self._now = now

    def __repr__(self) -> str:
        return f"{type(self).__name__}()"

    # OAuth

    def authorize_url(self, state: str, code_challenge: str) -> str:
        query = urlencode(
            {
                "client_id": self._client_id,
                "scope": " ".join(SCOPES),
                "redirect_uri": self._redirect_uri,
                "state": state,
                "response_type": "code",
                "prompt": "consent",
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{AUTHORIZE_URL}?{query}"

    def exchange(self, code: str, verifier: str) -> TokenSet:
        body = self._token_request(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self._redirect_uri,
                "code_verifier": verifier,
            },
            rejected=lambda error: AuthorizationFailed("trello", error),
        )
        return self._tokens(body, refresh_token=body.get("refresh_token"))

    def identity(self, tokens: TokenSet) -> AccountIdentity:
        try:
            body = self._api(
                "GET", "/members/me?fields=id,username", tokens.access_token
            )
        except ReconnectRequired, ServiceError:
            # A 401 or 403 on the token just issued (spike (f): perhaps it
            # needs `read:member:trello`): the connect fails, storing nothing.
            raise AuthorizationFailed("trello", "identity_rejected") from None
        account_id = body.get("id") if isinstance(body, dict) else None
        username = body.get("username") if isinstance(body, dict) else None
        if not isinstance(account_id, str) or not isinstance(username, str):
            raise ProviderTemporarilyUnavailable(
                "trello", "the account gave an unusable answer"
            )
        return AccountIdentity(account_id, f"@{username}")

    def refresh(self, tokens: TokenSet) -> TokenSet:
        if tokens.refresh_token is None:
            raise ReconnectRequired("trello", "expired")
        body = self._token_request(
            {"grant_type": "refresh_token", "refresh_token": tokens.refresh_token},
            # Live (spike (h)): a used refresh token is refused with 403
            # `unauthorized_client`. Any 400, 401 or 403 means the grant is gone.
            rejected=lambda error: ReconnectRequired("trello", "revoked"),
        )
        # The refresh token is single use: always keep the new one. (Only if
        # the response has none is the old one kept, so the user is not
        # signed out by a surprising answer.)
        return self._tokens(
            body,
            refresh_token=body.get("refresh_token", tokens.refresh_token),
            scopes=tokens.scopes,
        )

    def revoke(self, tokens: TokenSet) -> bool:
        """`DELETE /1/tokens/{token}` with the token itself (spike (g): not
        confirmed for 3LO tokens). False on any failure."""
        try:
            response = self._http.delete(
                f"{API_BASE}/tokens/{quote(tokens.access_token, safe='')}",
                headers=_bearer(tokens.access_token),
            )
        except httpx.HTTPError:
            return False
        return response.is_success

    def revoke_url_for(self, account_label: str) -> str:
        """Where to remove access by hand for the connected account."""
        username = account_label.removeprefix("@")
        return REVOKE_URL_FOR_USER.format(username=quote(username, safe=""))

    def build(
        self,
        tokens: TokenSet,
        settings: Mapping[str, object],
        hooks: ConnectionHooks | None = None,
    ) -> IssueProvider:
        """The tracker for this account and its chosen list. A 401 during a
        call marks the connection through `hooks.grant_rejected`."""
        list_id = settings.get("list_id")
        if not isinstance(list_id, str) or not list_id:
            raise SettingsRequired("trello", "list_id", "Choose a Trello list")
        tracker = TrelloIssueProvider(access_token=tokens.access_token, list_id=list_id)
        return _ReconnectOnAuthError(tracker, hooks)

    # List selection

    def boards(self, tokens: TokenSet) -> list[Board]:
        """The user's open boards, each with its open lists.

        Raises ReconnectRequired for a 401, a ServiceError (`access_denied`)
        for a 403 and ProviderTemporarilyUnavailable for anything else.
        """
        boards = self._api(
            "GET", "/members/me/boards?fields=id,name&filter=open", tokens.access_token
        )
        result: list[Board] = []
        for board in _items(boards):
            board_id, board_name = board.get("id"), board.get("name")
            if not isinstance(board_id, str) or not isinstance(board_name, str):
                raise _unusable()
            lists = self._api(
                "GET",
                f"/boards/{quote(board_id, safe='')}/lists?fields=id,name&filter=open",
                tokens.access_token,
            )
            result.append(
                Board(
                    board_id=board_id,
                    board_name=board_name,
                    lists=[_list_choice(item) for item in _items(lists)],
                )
            )
        return result

    # Helpers

    def _api(self, method: str, path: str, access_token: str) -> Any:
        """One Trello API call; the parsed 200 body, unchecked."""
        try:
            response = self._http.request(
                method, API_BASE + path, headers=_bearer(access_token)
            )
        except httpx.HTTPError:
            raise ProviderTemporarilyUnavailable(
                "trello", "the account could not be reached"
            ) from None
        status = response.status_code
        if status == httpx.codes.UNAUTHORIZED:
            raise ReconnectRequired("trello", "revoked")
        if status == httpx.codes.FORBIDDEN:
            raise ServiceError(
                ErrorCode.ACCESS_DENIED,
                "Trello denied access to this account",
                provider_involved=True,
                cause="provider_status=403",
            )
        if status != _OK:
            raise ProviderTemporarilyUnavailable(
                "trello", f"the account gave status {status}"
            )
        try:
            body = response.json()
        except ValueError:
            raise _unusable() from None
        return body

    def _token_request(
        self, fields: dict[str, str], *, rejected: Any
    ) -> dict[str, Any]:
        """POST JSON to the token endpoint; the parsed 200 body. A 400, 401 or
        403 raises `rejected(error)` (the OAuth error code only, never a
        description); a timeout, a transport error, any other status or a
        body that cannot be used raises ProviderTemporarilyUnavailable."""
        data = fields | {
            "client_id": self._client_id,
            "client_secret": self._client_secret,
        }
        try:
            response = self._http.post(TOKEN_URL, json=data)
        except httpx.HTTPError:
            raise ProviderTemporarilyUnavailable(
                "trello", "the token endpoint could not be reached"
            ) from None
        body = _json_object(response)
        if response.status_code == _OK:
            if isinstance(body.get("access_token"), str) and isinstance(
                body.get("expires_in"), int | float
            ):
                return body
        elif response.status_code in (
            httpx.codes.BAD_REQUEST,
            httpx.codes.UNAUTHORIZED,
            # Spike (h): a used refresh token is refused with 403
            # `unauthorized_client` once its reuse window has passed.
            httpx.codes.FORBIDDEN,
        ):
            error = body.get("error")
            exc: Exception = rejected(
                error
                if isinstance(error, str) and _OAUTH_ERROR.fullmatch(error)
                else "invalid_request"
            )
            raise exc
        raise ProviderTemporarilyUnavailable(
            "trello", "the token endpoint gave an unusable answer"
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


def _bearer(access_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}


def _unusable() -> ProviderTemporarilyUnavailable:
    return ProviderTemporarilyUnavailable(
        "trello", "the account gave an unusable answer"
    )


def _items(body: object) -> list[Mapping[str, Any]]:
    """`body` as a list of JSON objects, or an unusable answer."""
    if not isinstance(body, list) or not all(isinstance(i, dict) for i in body):
        raise _unusable()
    return body


def _list_choice(item: Mapping[str, Any]) -> ListChoice:
    list_id, list_name = item.get("id"), item.get("name")
    if not isinstance(list_id, str) or not isinstance(list_name, str):
        raise _unusable()
    return ListChoice(list_id=list_id, list_name=list_name)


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
