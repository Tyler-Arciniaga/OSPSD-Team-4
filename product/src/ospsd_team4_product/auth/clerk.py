"""Clerk as an OpenID Connect provider: the authorize URL, the code exchange
and ID-token verification.

This service is Clerk's confidential OAuth client. Endpoints are on the
Frontend API host, CLERK_ISSUER (docs/evidence/clerk-setup.md):
`/oauth/authorize`, `/oauth/token` and `/.well-known/jwks.json`.

ID tokens are verified with PyJWT only: RS256, a key from the JWKS chosen by
`kid` (refetched once for an unknown `kid`), `iss`, `aud`, `exp` and `iat`
with 60 seconds of leeway. The caller checks `nonce` and `email_verified`.

`delete_user` is the one Backend API call (`https://api.clerk.com`, with
CLERK_SECRET_KEY): deleting an account deletes its Clerk user too (#110).

Every failure raises ClerkError with a short reason for logs. Neither the
reason nor anything logged includes a code, token or secret.
"""

import threading
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode

import httpx
import jwt

from ospsd_team4_product.auth.config import AuthConfig

TIMEOUT_SECONDS = 10.0
LEEWAY_SECONDS = 60
SCOPE = "openid email profile"
ALGORITHM = "RS256"
# Clerk's Backend API host, the same for every instance (the key selects it).
BACKEND_API_URL = "https://api.clerk.com"


class ClerkError(Exception):
    """Clerk's response could not be used. The message is a log-safe reason."""


@dataclass(frozen=True)
class Identity:
    """The verified claims this service uses."""

    sub: str
    email: str
    email_verified: bool
    name: str | None
    nonce: str


def new_http_client() -> httpx.Client:
    return httpx.Client(timeout=TIMEOUT_SECONDS)


class ClerkClient:
    """`http` may be replaced after startup (tests use httpx.MockTransport)."""

    def __init__(self, config: AuthConfig, http: httpx.Client) -> None:
        self._config = config
        self.http = http
        self._keys: dict[str, Any] = {}
        self._keys_lock = threading.Lock()

    def authorize_url(self, *, state: str, nonce: str, code_challenge: str) -> str:
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self._config.clerk_client_id,
                "redirect_uri": self._config.callback_url,
                "scope": SCOPE,
                "state": state,
                "nonce": nonce,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{self._config.clerk_issuer}/oauth/authorize?{query}"

    def exchange(self, code: str, code_verifier: str) -> str:
        """Exchange an authorization code; return the raw ID token."""
        try:
            response = self.http.post(
                f"{self._config.clerk_issuer}/oauth/token",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": self._config.callback_url,
                    "code_verifier": code_verifier,
                },
                # client_secret_basic
                auth=(self._config.clerk_client_id, self._config.clerk_client_secret),
                headers={"Accept": "application/json"},
                timeout=TIMEOUT_SECONDS,
            )
        except httpx.HTTPError as exc:
            raise ClerkError(f"token_request_failed:{type(exc).__name__}") from None
        if response.status_code != 200:
            raise ClerkError(f"token_status_{response.status_code}")
        try:
            id_token = response.json().get("id_token")
        except ValueError, AttributeError:
            raise ClerkError("token_response_not_json") from None
        if not isinstance(id_token, str) or not id_token:
            raise ClerkError("token_response_without_id_token")
        return id_token

    def _fetch_keys(self) -> None:
        try:
            response = self.http.get(
                f"{self._config.clerk_issuer}/.well-known/jwks.json",
                timeout=TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            keys = jwt.PyJWKSet.from_dict(response.json())
        except (httpx.HTTPError, ValueError, jwt.PyJWTError) as exc:
            raise ClerkError(f"jwks_unavailable:{type(exc).__name__}") from None
        with self._keys_lock:
            self._keys = {key.key_id: key.key for key in keys.keys if key.key_id}

    def _key(self, kid: str) -> Any:
        key = self._keys.get(kid)
        if key is None:
            self._fetch_keys()  # once: the signing key may have rotated
            key = self._keys.get(kid)
        if key is None:
            raise ClerkError("id_token_unknown_kid")
        return key

    def verify(self, id_token: str) -> Identity:
        """Verify the ID token's signature and standard claims."""
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError:
            raise ClerkError("id_token_malformed") from None
        if header.get("alg") != ALGORITHM:
            raise ClerkError("id_token_wrong_alg")
        kid = header.get("kid")
        if not isinstance(kid, str):
            raise ClerkError("id_token_without_kid")
        try:
            claims = jwt.decode(
                id_token,
                self._key(kid),
                algorithms=[ALGORITHM],
                audience=self._config.clerk_client_id,
                issuer=self._config.clerk_issuer,
                leeway=LEEWAY_SECONDS,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError as exc:
            raise ClerkError(f"id_token_invalid:{type(exc).__name__}") from None
        sub, email, nonce = claims.get("sub"), claims.get("email"), claims.get("nonce")
        if not (isinstance(sub, str) and sub):
            raise ClerkError("id_token_without_sub")
        if not (isinstance(email, str) and email):
            raise ClerkError("id_token_without_email")
        if not isinstance(nonce, str):
            raise ClerkError("id_token_without_nonce")
        name = claims.get("name")
        return Identity(
            sub=sub,
            email=email,
            email_verified=claims.get("email_verified") is True,
            name=name if isinstance(name, str) else None,
            nonce=nonce,
        )

    def delete_user(self, clerk_user_id: str) -> None:
        """Delete the Clerk user (Backend API `DELETE /v1/users/{user_id}`).

        A user Clerk no longer has (404) counts as deleted. Any other failure
        raises ClerkError with a log-safe reason.
        """
        try:
            response = self.http.delete(
                f"{BACKEND_API_URL}/v1/users/{quote(clerk_user_id, safe='')}",
                headers={
                    "Authorization": f"Bearer {self._config.clerk_secret_key}",
                    "Accept": "application/json",
                },
                timeout=TIMEOUT_SECONDS,
            )
        except httpx.HTTPError as exc:
            raise ClerkError(f"delete_user_failed:{type(exc).__name__}") from None
        if response.status_code not in (200, 404):
            raise ClerkError(f"delete_user_status_{response.status_code}")
