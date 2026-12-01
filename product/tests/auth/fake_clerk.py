"""A fake Clerk: a test RSA key, its JWKS and a token endpoint, served
through httpx.MockTransport. Nothing touches the network.

`approve` plays the user picking Google on Clerk's hosted page: it reads the
authorize URL the service redirected to and returns the code Clerk would
send to /auth/callback. The token endpoint checks what real Clerk checks
(client_secret_basic, the redirect URI and the PKCE verifier) and returns
an ID token, which `id_token` lets a test tamper with.

It also serves the one Backend API call the service makes, deleting a user
(`DELETE https://api.clerk.com/v1/users/{id}` with the secret key), and
records each deletion.
"""

import base64
import hashlib
import json
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from tests.helpers import FAKE_AUTH_ENV

ISSUER = FAKE_AUTH_ENV["CLERK_ISSUER"]
CLIENT_ID = FAKE_AUTH_ENV["CLERK_CLIENT_ID"]
CLIENT_SECRET = FAKE_AUTH_ENV["CLERK_CLIENT_SECRET"]
CALLBACK_URL = FAKE_AUTH_ENV["PUBLIC_BASE_URL"] + "/auth/callback"
SECRET_KEY = FAKE_AUTH_ENV["CLERK_SECRET_KEY"]
BACKEND_API = "https://api.clerk.com"


def new_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def s256(verifier: str) -> str:
    raw = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


@dataclass
class Grant:
    """An authorization Clerk issued: who signed in and the request's values."""

    claims: dict[str, Any]
    challenge: str
    redirect_uri: str


@dataclass
class FakeClerk:
    key: rsa.RSAPrivateKey = field(default_factory=new_key)
    kid: str = "test-key-1"
    grants: dict[str, Grant] = field(default_factory=dict)
    # Every secret the fake made or saw, for the log scan.
    secrets_seen: set[str] = field(default_factory=lambda: {CLIENT_SECRET, SECRET_KEY})
    jwks_requests: int = 0
    token_requests: int = 0
    # Backend API: the Clerk user IDs deleted, and a status to fail with
    # (or an exception to raise) instead of deleting.
    deleted_users: list[str] = field(default_factory=list)
    delete_user_failure: int | Exception | None = None
    # Replaces the ID token before it is returned (claims, header, key).
    id_token: Callable[[dict[str, Any], FakeClerk], str] | None = None

    def rotate_key(self) -> None:
        self.key = new_key()
        self.kid = f"test-key-{secrets.token_hex(4)}"

    def sign(
        self,
        claims: dict[str, Any],
        *,
        key: Any = None,
        algorithm: str = "RS256",
        kid: str | None = None,
    ) -> str:
        return jwt.encode(
            claims,
            self.key if key is None else key,
            algorithm=algorithm,
            headers={"kid": kid or self.kid},
        )

    def jwks(self) -> dict[str, Any]:
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        return {"keys": [jwk | {"kid": self.kid, "use": "sig", "alg": "RS256"}]}

    def approve(
        self,
        authorize_url: str,
        *,
        sub: str,
        email: str,
        name: str | None = "Test User",
        email_verified: bool = True,
    ) -> tuple[str, str]:
        """The user signs in; return (code, state) for /auth/callback."""
        parts = urlsplit(authorize_url)
        assert f"{parts.scheme}://{parts.netloc}" == ISSUER
        assert parts.path == "/oauth/authorize"
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        assert query["response_type"] == "code"
        assert query["client_id"] == CLIENT_ID
        assert query["redirect_uri"] == CALLBACK_URL
        assert query["scope"] == "openid email profile"
        assert query["code_challenge_method"] == "S256"
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": ISSUER,
            # Clerk sends aud as a list (docs/evidence/clerk-setup.md, question 4).
            "aud": [CLIENT_ID],
            "sub": sub,
            "email": email,
            "email_verified": email_verified,
            "nonce": query["nonce"],
            "iat": now,
            "exp": now + 3600,
        }
        if name is not None:
            claims["name"] = name
        code = secrets.token_urlsafe(24)
        self.grants[code] = Grant(
            claims, query["code_challenge"], query["redirect_uri"]
        )
        self.secrets_seen.update({code, query["nonce"], query["state"], email})
        return code, query["state"]

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "GET" and url == f"{ISSUER}/.well-known/jwks.json":
            self.jwks_requests += 1
            return httpx.Response(200, json=self.jwks())
        if request.method == "POST" and url == f"{ISSUER}/oauth/token":
            self.token_requests += 1
            return self._token(request)
        prefix = f"{BACKEND_API}/v1/users/"
        if request.method == "DELETE" and url.startswith(prefix):
            return self._delete_user(request, url.removeprefix(prefix))
        return httpx.Response(404)

    def _delete_user(self, request: httpx.Request, user_id: str) -> httpx.Response:
        if request.headers.get("authorization") != f"Bearer {SECRET_KEY}":
            return httpx.Response(401, json={"errors": [{"code": "unauthorized"}]})
        failure = self.delete_user_failure
        if isinstance(failure, Exception):
            raise failure
        if failure is not None:
            return httpx.Response(failure, json={"errors": [{"code": "failed"}]})
        self.deleted_users.append(user_id)
        return httpx.Response(200, json={"id": user_id, "deleted": True})

    def _token(self, request: httpx.Request) -> httpx.Response:
        expected = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
        if request.headers.get("authorization") != f"Basic {expected}":
            return httpx.Response(401, json={"error": "invalid_client"})
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        grant = self.grants.pop(form.get("code", ""), None)
        if (
            grant is None
            or form.get("grant_type") != "authorization_code"
            or form.get("redirect_uri") != grant.redirect_uri
            or s256(form.get("code_verifier", "")) != grant.challenge
        ):
            return httpx.Response(400, json={"error": "invalid_grant"})
        self.secrets_seen.add(form["code_verifier"])
        claims = dict(grant.claims)
        id_token = self.id_token(claims, self) if self.id_token else self.sign(claims)
        access = secrets.token_urlsafe(24)
        self.secrets_seen.update({id_token, access})
        return httpx.Response(
            200,
            json={
                "access_token": access,
                "token_type": "Bearer",
                "expires_in": 3600,
                "id_token": id_token,
                "scope": "openid email profile",
            },
        )

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handle))
