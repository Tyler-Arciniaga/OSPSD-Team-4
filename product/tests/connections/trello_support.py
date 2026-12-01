"""A fake Atlassian OAuth server and a fake Trello for the real Trello
connector (#112), both behind one handler: `httpx.MockTransport` for the
connector, and a replacement for the `urlopen` our Trello package uses, so the
real `TrelloIssueProvider` reaches the same fake. No network.

The OAuth server issues single-use authorization codes bound to an S256
challenge, one-hour access tokens and rotating, single-use refresh tokens: a
used refresh token is refused with 403 `unauthorized_client`, as the live
check found (docs/evidence/trello-oauth.md, (h)). Trello checks the bearer
token, keeps boards, lists and cards, and shows an account only the boards it
is a member of. Tests make calls fail with `fail_api` (a status for one kind
of call) and `token_failure`, and read what happened from `calls`,
`token_requests` and `refresh_tokens_seen`.

Every refusal carries `MARKER` in its body, so tests can check that no Trello
response text reaches a response body or a log.
"""

import base64
import hashlib
import io
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from email.message import Message
from json import loads
from typing import Any
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request

import httpx

from ospsd_team4_product.connectors.trello import TrelloConnector
from tests.connections.api import START

ACCESS_LIFETIME = timedelta(hours=1)
REDIRECT_URI = "https://focus-day.example/v1/connections/trello/callback"
SCOPES = frozenset({"read:board:trello", "write:board:trello", "offline_access"})
# In the body of every refusal the fake sends.
MARKER = "TRELLO-RESPONSE-TEXT-do-not-leak"


def s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


@dataclass
class Card:
    id: str
    name: str


@dataclass
class TrelloList:
    id: str
    name: str
    cards: list[Card] = field(default_factory=list)


@dataclass
class TrelloBoard:
    id: str
    name: str
    members: set[str]
    lists: list[TrelloList]


@dataclass
class Account:
    account_id: str
    username: str


@dataclass
class Grant:
    account_id: str
    scopes: frozenset[str]
    refresh_token: str
    access: dict[str, datetime] = field(default_factory=dict)


@dataclass
class Code:
    account_id: str
    scopes: frozenset[str]
    challenge: str


@dataclass(frozen=True)
class Call:
    method: str
    kind: str
    path: str
    token: str | None


class FakeTrello:
    def __init__(self) -> None:
        self.clock: Callable[[], datetime] = lambda: START
        self.client_id = "test-client-id"
        self.client_secret = secrets.token_urlsafe(16)
        self.accounts: dict[str, Account] = {}
        self.boards: dict[str, TrelloBoard] = {}
        self.grants: list[Grant] = []
        self.codes: dict[str, Code] = {}
        # Every secret issued or received, so a test can check none was logged.
        self.secrets: set[str] = {self.client_secret}
        self.token_requests: list[dict[str, str]] = []
        self.calls: list[Call] = []
        self.refresh_tokens_seen: list[str] = []
        self.used_refresh_tokens: set[str] = set()
        self.revoked: list[Grant] = []
        # `token_failure`: every token request gets (status, OAuth error).
        # `token_timeout`: every one times out. `fail_api`: the status every
        # API call of a kind gets (`me`, `boards`, `lists`, `cards`, `tokens`,
        # or `any`), whatever the token. `authorize_scope`: replaces the
        # scope granted by `approve` (the consent page narrows it).
        self.token_failure: tuple[int, str] | None = None
        self.token_timeout = False
        self.fail_api: dict[str, int] = {}
        self._ids = iter(range(1, 100_000))
        transport = httpx.MockTransport(self.handle)
        self.connector = TrelloConnector(
            client_id=self.client_id,
            client_secret=self.client_secret,
            redirect_uri=REDIRECT_URI,
            http=httpx.Client(transport=transport),
            now=lambda: self.clock(),
        )

    # Accounts, boards and cards

    def account(self, account_id: str) -> Account:
        if account_id not in self.accounts:
            self.accounts[account_id] = Account(account_id, f"user-{account_id}")
        return self.accounts[account_id]

    def board(
        self, board_id: str, name: str, members: set[str], lists: dict[str, str]
    ) -> TrelloBoard:
        """A board whose members (account IDs) see it, with lists
        `{list_id: name}`."""
        for member in members:
            self.account(member)
        board = TrelloBoard(
            board_id, name, set(members), [TrelloList(i, n) for i, n in lists.items()]
        )
        self.boards[board_id] = board
        return board

    def card(self, list_id: str, name: str) -> Card:
        card = Card(f"{next(self._ids):024x}", name)
        self.trello_list(list_id).cards.append(card)
        return card

    def trello_list(self, list_id: str) -> TrelloList:
        for board in self.boards.values():
            for item in board.lists:
                if item.id == list_id:
                    return item
        raise KeyError(list_id)

    def cards_of(self, list_id: str) -> list[str]:
        return [card.name for card in self.trello_list(list_id).cards]

    # The consent page

    def approve(
        self,
        authorize_url: str,
        account_id: str,
        *,
        scopes: frozenset[str] | None = None,
    ) -> tuple[str, str]:
        """The user allows access as `account_id`: the `(code, state)` Trello
        redirects back with. `scopes` narrows what is granted."""
        parts = urlsplit(authorize_url)
        assert f"{parts.scheme}://{parts.netloc}{parts.path}" == (
            "https://auth.atlassian.com/authorize"
        )
        query = {key: values[0] for key, values in parse_qs(parts.query).items()}
        assert query["client_id"] == self.client_id
        assert query["redirect_uri"] == REDIRECT_URI
        self.account(account_id)
        code = secrets.token_urlsafe(16)
        self.secrets.update({code, query["state"]})
        self.codes[code] = Code(
            account_id,
            frozenset(query["scope"].split()) if scopes is None else scopes,
            query["code_challenge"],
        )
        return code, query["state"]

    # What tests look at

    def grant_of(self, account_id: str) -> Grant | None:
        return next((g for g in self.grants if g.account_id == account_id), None)

    def calls_of(self, kind: str) -> list[Call]:
        return [call for call in self.calls if call.kind == kind]

    # The bridge for our Trello package, which uses urllib

    def urlopen(self, request: Request, timeout: float = 0) -> io.BytesIO:
        response = self.handle(
            httpx.Request(
                request.get_method(),
                request.full_url,
                headers=dict(request.header_items()),
            )
        )
        if response.status_code >= 400:
            raise HTTPError(
                request.full_url,
                response.status_code,
                "refused",
                Message(),
                io.BytesIO(response.content),
            )
        return io.BytesIO(response.content)

    # The two servers

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        if url.host == "auth.atlassian.com" and url.path == "/oauth/token":
            assert request.method == "POST"
            return self._token_endpoint(request)
        assert url.host == "trello.com" and url.path.startswith("/1/"), str(url)
        return self._api(request)

    def _token_endpoint(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["content-type"] == "application/json"
        form: dict[str, str] = loads(request.content)
        self.token_requests.append(form)
        self.secrets.update(
            form[name]
            for name in ("code_verifier", "refresh_token", "code")
            if name in form
        )
        if self.token_timeout:
            raise httpx.ReadTimeout("timed out", request=request)
        if self.token_failure is not None:
            status, error = self.token_failure
            return httpx.Response(
                status, json={"error": error, "error_description": MARKER}
            )
        if (
            form.get("client_id") != self.client_id
            or form.get("client_secret") != self.client_secret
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
            return httpx.Response(
                400, json={"error": "invalid_grant", "error_description": MARKER}
            )
        grant = Grant(code.account_id, code.scopes, secrets.token_urlsafe(24))
        self.grants.append(grant)
        return httpx.Response(200, json=self._issue(grant))

    def _refresh_grant(self, form: dict[str, str]) -> httpx.Response:
        token = form["refresh_token"]
        self.refresh_tokens_seen.append(token)
        grant = next((g for g in self.grants if g.refresh_token == token), None)
        if grant is None:
            # A used (rotated) token, or one never issued: the live service
            # answers 403 `unauthorized_client` (once its reuse window passed).
            return httpx.Response(
                403,
                json={"error": "unauthorized_client", "error_description": MARKER},
            )
        self.used_refresh_tokens.add(token)
        grant.refresh_token = secrets.token_urlsafe(24)
        return httpx.Response(200, json=self._issue(grant))

    def _issue(self, grant: Grant) -> dict[str, Any]:
        access = secrets.token_urlsafe(24)
        grant.access[access] = self.clock() + ACCESS_LIFETIME
        self.secrets.update({access, grant.refresh_token})
        return {
            "access_token": access,
            "refresh_token": grant.refresh_token,
            "token_type": "Bearer",
            "expires_in": int(ACCESS_LIFETIME.total_seconds()),
            "scope": " ".join(sorted(grant.scopes)),
        }

    def _api(self, request: httpx.Request) -> httpx.Response:
        parts = request.url.path.removeprefix("/1/").split("/")
        kind = self._kind(request.method, parts)
        header = request.headers.get("authorization", "")
        token = header.removeprefix("Bearer ") if header.startswith("Bearer ") else None
        self.calls.append(Call(request.method, kind, request.url.path, token))
        assert "key" not in request.url.params and "token" not in request.url.params
        if token is not None:
            self.secrets.add(token)
        injected = self.fail_api.get(kind) or self.fail_api.get("any")
        if injected:
            return self._refused(injected)
        grant = self._grant(token)
        if grant is None:
            return self._refused(401)
        account = grant.account_id
        match (request.method, kind, parts):
            case ("GET", "me", _):
                return httpx.Response(
                    200,
                    json={"id": account, "username": self.account(account).username},
                )
            case ("GET", "boards", _):
                return httpx.Response(
                    200,
                    json=[
                        {"id": b.id, "name": b.name}
                        for b in self.boards.values()
                        if account in b.members
                    ],
                )
            case ("GET", "lists", ["boards", board_id, _]):
                board = self.boards.get(board_id)
                if board is None or account not in board.members:
                    return self._refused(404)
                return httpx.Response(
                    200, json=[{"id": i.id, "name": i.name} for i in board.lists]
                )
            case ("GET", "cards", ["lists", list_id, _]):
                if not self._sees(account, list_id):
                    return self._refused(404)
                return httpx.Response(
                    200,
                    json=[
                        {"id": c.id, "name": c.name, "desc": ""}
                        for c in self.trello_list(list_id).cards
                    ],
                )
            case ("GET", "list", ["lists", list_id]):
                if not self._sees(account, list_id):
                    return self._refused(404)
                return httpx.Response(200, json={"id": list_id})
            case ("DELETE", "card", ["cards", card_id]):
                if "write:board:trello" not in grant.scopes:
                    # Live: a card delete with only read:board:trello is a 403.
                    return self._refused(403)
                for board in self.boards.values():
                    if account not in board.members:
                        continue
                    for item in board.lists:
                        for card in item.cards:
                            if card.id == card_id:
                                item.cards.remove(card)
                                return httpx.Response(200, json={})
                return self._refused(404)
            case ("DELETE", "tokens", ["tokens", revoked]):
                self.grants.remove(grant)
                self.revoked.append(grant)
                assert revoked in grant.access
                return httpx.Response(200, json={})
        return self._refused(404)

    @staticmethod
    def _kind(method: str, parts: list[str]) -> str:
        if parts[:2] == ["members", "me"]:
            return "boards" if parts[2:] == ["boards"] else "me"
        if parts[0] == "boards":
            return "lists"
        if parts[0] == "lists":
            return "cards" if parts[2:] == ["cards"] else "list"
        if parts[0] == "cards":
            return "card"
        return parts[0]

    def _sees(self, account: str, list_id: str) -> bool:
        return any(
            account in board.members and any(item.id == list_id for item in board.lists)
            for board in self.boards.values()
        )

    def _grant(self, token: str | None) -> Grant | None:
        for grant in self.grants:
            if token in grant.access and grant.access[token] > self.clock():
                return grant
        return None

    @staticmethod
    def _refused(status: int) -> httpx.Response:
        return httpx.Response(status, json={"message": MARKER, "error": MARKER})
