"""Sign-in configuration, checked at startup like config.py.

A failure raises ConfigError naming the variable, never its value.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from ospsd_team4_product.config import ConfigError

PUBLIC_BASE_URL = "PUBLIC_BASE_URL"
CLERK_ISSUER = "CLERK_ISSUER"
CLERK_CLIENT_ID = "CLERK_CLIENT_ID"
CLERK_CLIENT_SECRET = "CLERK_CLIENT_SECRET"
CLERK_SECRET_KEY = "CLERK_SECRET_KEY"

# Hosts where PUBLIC_BASE_URL may be plain http (local development only).
LOCAL_HOSTS = ("localhost", "127.0.0.1")


@dataclass(frozen=True)
class AuthConfig:
    # Without a trailing slash, e.g. https://focus-day.onrender.com.
    public_base_url: str
    # Clerk's Frontend API URL, e.g. https://<slug>.clerk.accounts.dev.
    clerk_issuer: str
    clerk_client_id: str
    clerk_client_secret: str = field(repr=False)
    # The instance's Backend API secret key (`sk_...`), used only to delete
    # the Clerk user when an account is deleted (#110).
    clerk_secret_key: str = field(repr=False)

    @property
    def callback_url(self) -> str:
        return f"{self.public_base_url}/auth/callback"


def _required(variable: str, environ: Mapping[str, str]) -> str:
    value = environ.get(variable, "").strip()
    if not value:
        raise ConfigError(f"Missing required configuration: {variable}")
    return value


def _base_url(
    variable: str, environ: Mapping[str, str], *, allow_local_http: bool
) -> str:
    value = _required(variable, environ).rstrip("/")
    try:
        parts = urlsplit(value)
        host = parts.hostname
    except ValueError:
        parts, host = None, None
    if parts is None or not host or parts.query or parts.fragment:
        raise ConfigError(f"{variable} must be an https:// URL")
    if parts.scheme == "https":
        return value
    if parts.scheme == "http" and allow_local_http and host in LOCAL_HOSTS:
        return value
    raise ConfigError(
        f"{variable} must be an https:// URL"
        + (" (http:// only on localhost or 127.0.0.1)" if allow_local_http else "")
    )


def public_base_url(environ: Mapping[str, str] = os.environ) -> str:
    """PUBLIC_BASE_URL, validated, without a trailing slash."""
    return _base_url(PUBLIC_BASE_URL, environ, allow_local_http=True)


def load_auth_config(environ: Mapping[str, str] = os.environ) -> AuthConfig:
    """Return the validated sign-in configuration, or raise ConfigError."""
    return AuthConfig(
        public_base_url=public_base_url(environ),
        clerk_issuer=_base_url(CLERK_ISSUER, environ, allow_local_http=False),
        clerk_client_id=_required(CLERK_CLIENT_ID, environ),
        clerk_client_secret=_required(CLERK_CLIENT_SECRET, environ),
        clerk_secret_key=_required(CLERK_SECRET_KEY, environ),
    )
