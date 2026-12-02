"""A fake Dropbox for the real Dropbox connector (#114): its OAuth server
behind `httpx.MockTransport`, and a stub `dropbox.Dropbox` the connector
builds through its `dropbox_factory`. No network.

The stub keeps each account's files in memory, records the keyword arguments
it was built with and every call it receives (with the access token it was
built with), and rejects a token the OAuth server did not issue, has
revoked, or has let expire, as Dropbox does, with the SDK's own exceptions.
Tests make calls fail with `fail_with`, `fail_auth` and `token_failure`.
"""

import base64
import hashlib
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
from dropbox import auth, files
from dropbox.exceptions import ApiError, AuthError

from ospsd_team4_product.connectors.dropbox import (
    DropboxConnector,
    Team1DropboxConnector,
)
from tests.connections.api import START

ACCESS_LIFETIME = timedelta(hours=4)
REDIRECT_URI = "https://focus-day.example/v1/connections/dropbox/callback"
SCOPES = frozenset({"files.content.read", "files.content.write"})


def s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


@dataclass
class Account:
    account_id: str
    email: str
    files: dict[str, bytes] = field(default_factory=dict)


@dataclass
class Grant:
    account_id: str
    scopes: frozenset[str]
    refresh_token: str | None
    access: dict[str, datetime] = field(default_factory=dict)


@dataclass
class Code:
    account_id: str
    scopes: frozenset[str]
    challenge: str
    refresh: bool


@dataclass(frozen=True)
class Call:
    token: str
    method: str
    path: str | None


@dataclass
class Instance:
    """One `dropbox.Dropbox` the connector built."""

    kwargs: dict[str, Any]

    @property
    def token(self) -> str:
        return str(self.kwargs["oauth2_access_token"])


class FakeDropbox:
    def __init__(self) -> None:
        self.clock: Callable[[], datetime] = lambda: START
        self.app_key = "test-app-key"
        self.app_secret = secrets.token_urlsafe(16)
        self.accounts: dict[str, Account] = {}
        self.grants: list[Grant] = []
        self.codes: dict[str, Code] = {}
        # Every secret issued or received, so a test can check none was logged.
        self.secrets: set[str] = {self.app_secret}
        # What happened, in order: "token:<grant_type>", "api:<method>",
        # "revoke".
        self.timeline: list[str] = []
        self.token_requests: list[dict[str, str]] = []
        self.api_calls: list[Call] = []
        self.instances: list[Instance] = []
        self.revoked: list[Grant] = []
        # Failures. `token_failure`: every token request gets this
        # (status, OAuth error). `token_timeout`: every one times out.
        self.token_failure: tuple[int, str] | None = None
        self.token_timeout = False
        self.fail_with: dict[str, Exception] = {}
        self.auth_tags: dict[str, str] = {}
        self.write_denied = False
        self.revoke_fails = False
        self._ids = iter(range(1, 10_000))
        transport = httpx.MockTransport(self._token_endpoint)
        http = httpx.Client(transport=transport)

        def build(**kwargs: Any) -> StubDropbox:
            self.instances.append(Instance(kwargs))
            self.secrets.add(str(kwargs["oauth2_access_token"]))
            return StubDropbox(self, kwargs)

        common: dict[str, Any] = {
            "app_key": self.app_key,
            "app_secret": self.app_secret,
            "redirect_uri": REDIRECT_URI,
            "http": http,
            "dropbox_factory": build,
            "now": lambda: self.clock(),
        }
        self.connector = DropboxConnector(**common)
        self.team1_connector = Team1DropboxConnector(**common)

    # Accounts and the consent page

    def account(self, account_id: str) -> Account:
        if account_id not in self.accounts:
            self.accounts[account_id] = Account(
                account_id=account_id, email=f"{account_id}@dropbox.example"
            )
        return self.accounts[account_id]

    def approve(
        self,
        authorize_url: str,
        account_id: str,
        *,
        scopes: frozenset[str] | None = None,
        refresh: bool = True,
    ) -> tuple[str, str]:
        """The user allows access as `account_id`: the `(code, state)` Dropbox
        redirects back with. `scopes` narrows what is granted; `refresh=False`
        grants a token with no refresh token."""
        parts = urlsplit(authorize_url)
        assert f"{parts.scheme}://{parts.netloc}{parts.path}" == (
            "https://www.dropbox.com/oauth2/authorize"
        )
        query = {key: values[0] for key, values in parse_qs(parts.query).items()}
        assert query["client_id"] == self.app_key
        assert query["redirect_uri"] == REDIRECT_URI
        self.account(account_id)
        code = secrets.token_urlsafe(16)
        self.secrets.update({code, query["state"]})
        self.codes[code] = Code(
            account_id,
            frozenset(query["scope"].split()) if scopes is None else scopes,
            query["code_challenge"],
            refresh,
        )
        return code, query["state"]

    # The OAuth token endpoint

    def _token_endpoint(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert str(request.url) == "https://api.dropboxapi.com/oauth2/token"
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        self.token_requests.append(form)
        self.timeline.append(f"token:{form['grant_type']}")
        self.secrets.update(
            form[name]
            for name in ("code_verifier", "refresh_token", "code")
            if name in form
        )
        if self.token_timeout:
            raise httpx.ReadTimeout("timed out", request=request)
        if self.token_failure is not None:
            status, error = self.token_failure
            body = {"error": error, "error_description": "secret description"}
            return httpx.Response(status, json=body)
        if (
            form.get("client_id") != self.app_key
            or form.get("client_secret") != self.app_secret
        ):
            return httpx.Response(401, json={"error": "invalid_client"})
        if form["grant_type"] == "authorization_code":
            return self._code_grant(form)
        if form["grant_type"] == "refresh_token":
            return self._refresh_grant(form)
        return httpx.Response(400, json={"error": "unsupported_grant_type"})

    def _code_grant(self, form: dict[str, str]) -> httpx.Response:
        code = self.codes.pop(form["code"], None)
        if (
            code is None
            or form["redirect_uri"] != REDIRECT_URI
            or s256(form["code_verifier"]) != code.challenge
        ):
            return httpx.Response(400, json={"error": "invalid_grant"})
        grant = Grant(
            account_id=code.account_id,
            scopes=code.scopes,
            refresh_token=secrets.token_urlsafe(24) if code.refresh else None,
        )
        self.grants.append(grant)
        body = self._issue(grant)
        if grant.refresh_token is not None:
            body["refresh_token"] = grant.refresh_token
            self.secrets.add(grant.refresh_token)
        return httpx.Response(200, json=body)

    def _refresh_grant(self, form: dict[str, str]) -> httpx.Response:
        grant = next(
            (g for g in self.grants if g.refresh_token == form["refresh_token"]), None
        )
        if grant is None:
            return httpx.Response(400, json={"error": "invalid_grant"})
        # Dropbox's refresh response has no refresh token and no scope.
        body = self._issue(grant)
        del body["scope"]
        return httpx.Response(200, json=body)

    def _issue(self, grant: Grant) -> dict[str, Any]:
        access = secrets.token_urlsafe(24)
        grant.access[access] = self.clock() + ACCESS_LIFETIME
        self.secrets.add(access)
        return {
            "access_token": access,
            "token_type": "bearer",
            "expires_in": int(ACCESS_LIFETIME.total_seconds()),
            "scope": " ".join(sorted(grant.scopes)),
            "account_id": grant.account_id,
        }

    # The API behind a `dropbox.Dropbox`

    def authenticate(self, token: str) -> Account:
        for grant in self.grants:
            if token in grant.access:
                if grant.access[token] <= self.clock():
                    raise AuthError("req", auth.AuthError.expired_access_token)
                return self.accounts[grant.account_id]
        raise AuthError("req", auth.AuthError.invalid_access_token)

    def next_id(self) -> str:
        return f"id:{next(self._ids)}"

    # What tests look at

    def calls_since(self, mark: int) -> list[Call]:
        return self.api_calls[mark:]

    def uploads(self, token: str) -> list[str]:
        return [
            c.path or ""
            for c in self.api_calls
            if c.token == token and c.method == "files_upload"
        ]

    def grant_of(self, account_id: str) -> Grant | None:
        return next((g for g in self.grants if g.account_id == account_id), None)


class StubDropbox:
    """The slice of `dropbox.Dropbox` the two storage packages call."""

    def __init__(self, world: FakeDropbox, kwargs: dict[str, Any]) -> None:
        self._world = world
        self._token = str(kwargs["oauth2_access_token"])

    def _enter(self, method: str, path: str | None = None) -> Account:
        world = self._world
        world.api_calls.append(Call(self._token, method, path))
        world.timeline.append(f"api:{method}")
        if method in world.fail_with:
            raise world.fail_with[method]
        if method in world.auth_tags:
            raise AuthError("req", getattr(auth.AuthError, world.auth_tags[method]))
        return world.authenticate(self._token)

    def files_get_metadata(self, path: str, **_: Any) -> files.FileMetadata:
        account = self._enter("files_get_metadata", path)
        if path not in account.files:
            raise ApiError(
                "req",
                files.GetMetadataError.path(files.LookupError.not_found),
                None,
                None,
            )
        return self._metadata(account, path)

    def files_upload(
        self, content: bytes, path: str, mode: Any = None, **_: Any
    ) -> files.FileMetadata:
        account = self._enter("files_upload", path)
        if self._world.write_denied:
            raise ApiError(
                "req",
                self._upload_error(files.WriteError.no_write_permission),
                None,
                None,
            )
        if (mode is None or mode.is_add()) and path in account.files:
            conflict = files.WriteError.conflict(files.WriteConflictError.file)
            raise ApiError("req", self._upload_error(conflict), None, None)
        account.files[path] = content
        return self._metadata(account, path)

    def users_get_current_account(self) -> SimpleNamespace:
        account = self._enter("users_get_current_account")
        # Like Dropbox: this route needs `account_info.read`, which a token
        # only carries when the authorize URL's `scope` asked for it.
        grant = next(g for g in self._world.grants if self._token in g.access)
        if "account_info.read" not in grant.scopes:
            raise AuthError(
                "req",
                auth.AuthError.missing_scope(
                    auth.TokenScopeError(required_scope="account_info.read")
                ),
            )
        return SimpleNamespace(account_id=account.account_id, email=account.email)

    def auth_token_revoke(self) -> None:
        self._enter("auth_token_revoke")
        world = self._world
        world.timeline.append("revoke")
        if world.revoke_fails:
            raise ApiError("req", None, None, None)
        grant = next(g for g in world.grants if self._token in g.access)
        world.grants.remove(grant)
        world.revoked.append(grant)

    @staticmethod
    def _upload_error(reason: Any) -> Any:
        return files.UploadError.path(
            files.UploadWriteFailed(reason=reason, upload_session_id="session")
        )

    def _metadata(self, account: Account, path: str) -> files.FileMetadata:
        moment = datetime.now(UTC).replace(tzinfo=None)
        return files.FileMetadata(
            name=path.rsplit("/", 1)[1],
            id=self._world.next_id(),
            client_modified=moment,
            server_modified=moment,
            rev="0123456789abc",
            size=len(account.files[path]),
            path_display=path,
        )
