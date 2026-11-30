"""A fake Google (token, revoke and JWKS endpoints behind
httpx.MockTransport), a stub team5-calendar service, and the real Google
Calendar connector wired to them. Nothing touches the network.

`FakeGoogle.approve` plays the user on Google's consent screen and returns
the `(code, state)` Google would redirect back with. The token endpoint
checks what Google checks (client secret, redirect URI, the PKCE verifier,
single-use codes), and `id_token` / `scope` / `refresh_token` let a test
tamper with what comes back.
"""

import base64
import hashlib
import json
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
from calendar_contract import CalendarError, CreateEvent, Event, ReplaceEvent
from calendar_contract import ErrorCode as CalendarCode
from cryptography.hazmat.primitives.asymmetric import rsa
from google.oauth2.credentials import Credentials

from ospsd_team4_product.connectors import google_calendar as gc
from ospsd_team4_product.fakes import InMemoryCalendarService

CLIENT_ID = "focus-day-test.apps.googleusercontent.com"
CLIENT_SECRET = "GOCSPX-test-client-secret-0000"
REDIRECT_URI = "http://127.0.0.1:8000/v1/connections/google_calendar/callback"
CALENDAR_SCOPE = gc.CALENDAR_EVENTS_SCOPE
ALL_SCOPES = frozenset({"openid", "email", CALENDAR_SCOPE})
ISSUER = "https://accounts.google.com"
START = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


def s256(verifier: str) -> str:
    raw = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


@dataclass
class _Code:
    sub: str
    email: str
    scopes: frozenset[str]
    challenge: str
    redirect_uri: str


@dataclass
class _Grant:
    sub: str
    refresh_token: str
    scopes: frozenset[str]
    access_tokens: set[str] = field(default_factory=set)


@dataclass
class FakeGoogle:
    key: rsa.RSAPrivateKey = field(
        default_factory=lambda: rsa.generate_private_key(
            public_exponent=65537, key_size=2048
        )
    )
    kid: str = "google-test-key-1"
    access_lifetime: int = 3600
    # Whether the token endpoint issues a refresh token.
    issue_refresh_token: bool = True
    # Replaces the ID token's claims or the whole token before it is returned.
    claims_override: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    id_token_override: Callable[[FakeGoogle, dict[str, Any]], str] | None = None
    # Responses (or exceptions) for the next calls of an endpoint.
    next_responses: dict[str, list[httpx.Response | Exception]] = field(
        default_factory=dict
    )
    # Every request made: (endpoint, form).
    requests: list[tuple[str, dict[str, str]]] = field(default_factory=list)
    secrets_seen: set[str] = field(default_factory=lambda: {CLIENT_SECRET})
    _codes: dict[str, _Code] = field(default_factory=dict)
    _grants: list[_Grant] = field(default_factory=list)

    # The user

    def approve(
        self,
        authorize_url: str,
        *,
        sub: str,
        email: str,
        scopes: frozenset[str] | None = None,
    ) -> tuple[str, str]:
        parts = urlsplit(authorize_url)
        assert f"{parts.scheme}://{parts.netloc}{parts.path}" == gc.AUTHORIZE_URL
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        assert query["client_id"] == CLIENT_ID
        assert query["code_challenge_method"] == "S256"
        requested = frozenset(query["scope"].split())
        code = secrets.token_urlsafe(24)
        self._codes[code] = _Code(
            sub=sub,
            email=email,
            scopes=requested if scopes is None else scopes,
            challenge=query["code_challenge"],
            redirect_uri=query["redirect_uri"],
        )
        self.secrets_seen.update({code, query["state"]})
        return code, query["state"]

    # Test controls

    def fail_next(self, endpoint: str, response: httpx.Response | Exception) -> None:
        self.next_responses.setdefault(endpoint, []).append(response)

    def forms(self, endpoint: str) -> list[dict[str, str]]:
        return [form for name, form in self.requests if name == endpoint]

    def revoke_all(self) -> None:
        """The user removed the app at myaccount.google.com/permissions."""
        self._grants.clear()

    def revoked(self, refresh_token: str) -> bool:
        return not any(g.refresh_token == refresh_token for g in self._grants)

    def sign(self, claims: dict[str, Any], *, key: Any = None, kid: str = "") -> str:
        return jwt.encode(
            claims,
            self.key if key is None else key,
            algorithm="RS256",
            headers={"kid": kid or self.kid},
        )

    def jwks(self) -> dict[str, Any]:
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        return {"keys": [jwk | {"kid": self.kid, "use": "sig", "alg": "RS256"}]}

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handle))

    # The endpoints

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "GET" and url == gc.JWKS_URL:
            return self._respond(
                "jwks", {}, lambda form: httpx.Response(200, json=self.jwks())
            )
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        if request.method == "POST" and url == gc.TOKEN_URL:
            return self._respond("token", form, self._token)
        if request.method == "POST" and url == gc.REVOKE_URL:
            return self._respond("revoke", form, self._revoke)
        return httpx.Response(404)

    def _respond(
        self,
        endpoint: str,
        form: dict[str, str],
        handler: Callable[[dict[str, str]], httpx.Response],
    ) -> httpx.Response:
        self.requests.append((endpoint, form))
        self.secrets_seen.update(
            form[name]
            for name in ("code", "code_verifier", "refresh_token", "token")
            if name in form
        )
        planned = self.next_responses.get(endpoint)
        if planned:
            outcome = planned.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        return handler(form)

    def _token(self, form: dict[str, str]) -> httpx.Response:
        if (
            form.get("client_id") != CLIENT_ID
            or form.get("client_secret") != CLIENT_SECRET
        ):
            return httpx.Response(401, json={"error": "invalid_client"})
        if form.get("grant_type") == "refresh_token":
            return self._refresh(form)
        code = self._codes.pop(form.get("code", ""), None)
        if (
            code is None
            or form.get("grant_type") != "authorization_code"
            or form.get("redirect_uri") != code.redirect_uri
            or s256(form.get("code_verifier", "")) != code.challenge
        ):
            return httpx.Response(
                400, json={"error": "invalid_grant", "error_description": "Bad code"}
            )
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": ISSUER,
            "aud": CLIENT_ID,
            "sub": code.sub,
            "email": code.email,
            "iat": now,
            "exp": now + 3600,
        }
        if self.claims_override:
            claims = self.claims_override(claims)
        id_token = (
            self.id_token_override(self, claims)
            if self.id_token_override
            else self.sign(claims)
        )
        grant = _Grant(
            sub=code.sub,
            refresh_token=secrets.token_urlsafe(24),
            scopes=code.scopes,
        )
        access = self._issue(grant)
        self._grants.append(grant)
        body: dict[str, Any] = {
            "access_token": access,
            "expires_in": self.access_lifetime,
            "scope": " ".join(sorted(code.scopes)),
            "token_type": "Bearer",
            "id_token": id_token,
        }
        if self.issue_refresh_token:
            body["refresh_token"] = grant.refresh_token
            self.secrets_seen.add(grant.refresh_token)
        self.secrets_seen.add(id_token)
        return httpx.Response(200, json=body)

    def _refresh(self, form: dict[str, str]) -> httpx.Response:
        grant = next(
            (g for g in self._grants if g.refresh_token == form.get("refresh_token")),
            None,
        )
        if grant is None:
            return httpx.Response(
                400,
                json={
                    "error": "invalid_grant",
                    "error_description": "Token has been expired or revoked.",
                },
            )
        return httpx.Response(
            200,
            json={
                "access_token": self._issue(grant),
                "expires_in": self.access_lifetime,
                "scope": " ".join(sorted(grant.scopes)),
                "token_type": "Bearer",
            },
        )

    def _issue(self, grant: _Grant) -> str:
        access = f"ya29.{secrets.token_urlsafe(24)}"
        grant.access_tokens.add(access)
        self.secrets_seen.add(access)
        return access

    def _revoke(self, form: dict[str, str]) -> httpx.Response:
        token = form.get("token", "")
        grant = next(
            (
                g
                for g in self._grants
                if g.refresh_token == token or token in g.access_tokens
            ),
            None,
        )
        if grant is None:
            return httpx.Response(400, json={"error": "invalid_token"})
        self._grants.remove(grant)
        return httpx.Response(200)


def connector_for(google: FakeGoogle, clock: Clock) -> gc.GoogleCalendarConnector:
    return gc.GoogleCalendarConnector(
        client_id=CLIENT_ID,
        client_secret=CLIENT_SECRET,
        redirect_uri=REDIRECT_URI,
        http=google.client(),
        now=clock,
    )


# The stub team5-calendar service


@dataclass
class StubCalendars:
    """Stands in for `team5_calendar.create_calendar_service`: every service
    it builds works on one in-memory calendar, records the access token its
    `Credentials` held at each call, and may change them first, as
    team5-calendar does when it refreshes."""

    calendar: InMemoryCalendarService = field(default_factory=InMemoryCalendarService)
    # The `Credentials.token` seen at each operation, in order.
    tokens_used: list[str | None] = field(default_factory=list)
    # Runs before each operation with (operation, credentials): it may change
    # the credentials, or raise.
    before: Callable[[str, Credentials], None] | None = None
    built: list[Credentials] = field(default_factory=list)

    def factory(self, *, credentials: Credentials) -> _StubService:
        self.built.append(credentials)
        return _StubService(self, credentials)


class _StubService:
    def __init__(self, stub: StubCalendars, grant: Credentials) -> None:
        self._stub = stub
        self._grant = grant

    def _enter(self, operation: str) -> None:
        if self._stub.before is not None:
            self._stub.before(operation, self._grant)
        self._stub.tokens_used.append(self._grant.token)

    def create(self, request: CreateEvent) -> Event:
        self._enter("create")
        return self._stub.calendar.create(request)

    def get(self, event_id: str) -> Event:
        self._enter("get")
        return self._stub.calendar.get(event_id)

    def replace(self, event_id: str, request: ReplaceEvent) -> Event:
        self._enter("replace")
        return self._stub.calendar.replace(event_id, request)

    def delete(self, event_id: str) -> None:
        self._enter("delete")
        self._stub.calendar.delete(event_id)


def revoked_error(*, retryable: bool = False) -> CalendarError:
    """What team5-calendar raises for a grant Google rejected."""
    return CalendarError(
        CalendarCode.PROVIDER_UNAVAILABLE, "Calendar auth failed", retryable=retryable
    )


# The connector the running app is configured with (tests/connectors/conftest.py)

_current: gc.GoogleCalendarConnector | None = None


def set_current(connector: gc.GoogleCalendarConnector | None) -> None:
    global _current
    _current = connector


def current_connector() -> gc.GoogleCalendarConnector:
    assert _current is not None
    return _current
