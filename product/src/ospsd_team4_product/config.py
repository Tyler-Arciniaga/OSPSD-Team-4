"""Startup configuration.

Providers are no longer configured here: each user connects their own
(#111), and each provider's connector is chosen by an import path of the
form `module:attr` (TRELLO_CONNECTOR, GOOGLE_CALENDAR_CONNECTOR,
DROPBOX_CONNECTOR, read in connections/connector.py). Resolving import paths
happens here, through importlib, so no module in this package imports a
provider package by name.

Startup refuses any of the old shared developer credentials
(SHARED_CREDENTIAL_VARIABLES) and the old provider variables
(LEGACY_PROVIDER_VARIABLES), so no request can fall back to one account.

A failure raises ConfigError naming the variable concerned. Messages never
include a variable's value, so they are safe to print in deployment logs,
following the HW2 service's rule (app/config.py).
"""

import importlib
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# One developer's provider credentials (before #111). Any of them set
# stops startup: every provider call uses the calling user's own connection.
SHARED_CREDENTIAL_VARIABLES = (
    "TRELLO_TOKEN",
    "TRELLO_LIST_ID",
    "CALENDAR_TOKEN_FILE",
    "DROPBOX_REFRESH_TOKEN",
)
# Replaced by the *_CONNECTOR variables (#111).
LEGACY_PROVIDER_VARIABLES = (
    "TRACKER_PROVIDER",
    "CALENDAR_PROVIDER",
    "STORAGE_PROVIDER",
)
DEFAULT_WORKING_WINDOW = "DEFAULT_WORKING_WINDOW"
DEFAULT_MINUTES = "DEFAULT_MINUTES"
CLAIM_WINDOW_DAYS = "CLAIM_WINDOW_DAYS"
DEFAULT_TIMEZONE = "DEFAULT_TIMEZONE"
STATE_DB_URL = "STATE_DB_URL"
ENVIRONMENT = "ENVIRONMENT"
GOOGLE_SITE_VERIFICATION = "GOOGLE_SITE_VERIFICATION"

# ENVIRONMENT values. Production (the default) serves no interactive API
# docs (`/docs`, `/redoc`, `/openapi.json`).
PRODUCTION = "production"
DEVELOPMENT = "development"
ENVIRONMENTS = (PRODUCTION, DEVELOPMENT)

# STATE_DB_URL value that selects the in-memory store (fakes/state.py): one
# process only, for tests and the disposable environment.
MEMORY_STORE_URL = "memory://"
POSTGRES_SCHEMES = ("postgresql", "postgres")

# Used when the matching variable is unset or empty.
FALLBACK_WORKING_WINDOW = "09:00-17:00"
FALLBACK_MINUTES = 90
FALLBACK_TIMEZONE = "America/New_York"

# Longest focus block a caller or the configuration may ask for: one day.
MAX_MINUTES = 24 * 60
# How long another user's approved plan keeps an issue out of focus-day
# proposals (DESIGN.md decision "A recent plan is a claim"). An estimate.
FALLBACK_CLAIM_WINDOW_DAYS = 7
MAX_CLAIM_WINDOW_DAYS = 365

_IDENTIFIER = r"[A-Za-z_][A-Za-z0-9_]*"
_IMPORT_PATH = re.compile(
    rf"{_IDENTIFIER}(\.{_IDENTIFIER})*:{_IDENTIFIER}(\.{_IDENTIFIER})*"
)
_SITE_VERIFICATION = re.compile(r"[A-Za-z0-9_-]{1,128}")
_WINDOW = re.compile(r"(?P<start>[0-9]{2}:[0-9]{2})-(?P<end>[0-9]{2}:[0-9]{2})")


class ConfigError(ValueError):
    """Required configuration is missing or unusable.

    The message names variables only, never their values.
    """


@dataclass(frozen=True)
class WorkingWindow:
    """Local wall-clock hours in which focus blocks may be placed."""

    start: time
    end: time


@dataclass(frozen=True)
class ProductConfig:
    default_working_window: WorkingWindow
    default_minutes: int
    default_timezone: str
    claim_window_days: int

    # A postgresql:// URL, or MEMORY_STORE_URL. It holds the database
    # password, so it is left out of repr() and never logged.
    state_db_url: str = field(repr=False)


def resolve_import_path(
    variable: str, environ: Mapping[str, str]
) -> Callable[..., object]:
    """Import the callable named by `variable` as `module:attr`."""
    value = environ.get(variable)
    if not value:
        raise ConfigError(f"Missing required configuration: {variable}")
    if not _IMPORT_PATH.fullmatch(value):
        raise ConfigError(f"{variable} must have the form module:attr")
    module_name, _, attr_path = value.partition(":")
    try:
        target: object = importlib.import_module(module_name)
    except Exception:  # noqa: BLE001  (any import failure is a configuration problem)
        raise ConfigError(
            f"{variable} names a module that cannot be imported"
        ) from None
    for attr in attr_path.split("."):
        try:
            target = getattr(target, attr)
        except AttributeError:
            raise ConfigError(
                f"{variable} names an attribute that does not exist"
            ) from None
    if not callable(target):
        raise ConfigError(f"{variable} must name a callable")
    return target


def parse_working_window(value: str) -> WorkingWindow:
    """Parse `HH:MM-HH:MM`; raise ValueError if malformed or not increasing."""
    match = _WINDOW.fullmatch(value)
    if match is None:
        raise ValueError("working window must have the form HH:MM-HH:MM")
    start = time.fromisoformat(match["start"])
    end = time.fromisoformat(match["end"])
    if start >= end:
        raise ValueError("working window start must be before its end")
    return WorkingWindow(start=start, end=end)


def is_valid_timezone(name: str) -> bool:
    try:
        ZoneInfo(name)
    except ZoneInfoNotFoundError, ValueError:
        return False
    return True


def _working_window(environ: Mapping[str, str]) -> WorkingWindow:
    value = environ.get(DEFAULT_WORKING_WINDOW) or FALLBACK_WORKING_WINDOW
    try:
        return parse_working_window(value)
    except ValueError:
        raise ConfigError(
            f"{DEFAULT_WORKING_WINDOW} must have the form HH:MM-HH:MM with start before end"
        ) from None


def _minutes(environ: Mapping[str, str]) -> int:
    value = environ.get(DEFAULT_MINUTES)
    if not value:
        return FALLBACK_MINUTES
    if not value.isdigit() or not 1 <= int(value) <= MAX_MINUTES:
        raise ConfigError(
            f"{DEFAULT_MINUTES} must be a whole number from 1 to {MAX_MINUTES}"
        )
    return int(value)


def _claim_window_days(environ: Mapping[str, str]) -> int:
    value = environ.get(CLAIM_WINDOW_DAYS)
    if not value:
        return FALLBACK_CLAIM_WINDOW_DAYS
    if not value.isdigit() or not 1 <= int(value) <= MAX_CLAIM_WINDOW_DAYS:
        raise ConfigError(
            f"{CLAIM_WINDOW_DAYS} must be a whole number from 1 to"
            f" {MAX_CLAIM_WINDOW_DAYS}"
        )
    return int(value)


def _timezone(environ: Mapping[str, str]) -> str:
    value = environ.get(DEFAULT_TIMEZONE) or FALLBACK_TIMEZONE
    if not is_valid_timezone(value):
        raise ConfigError(f"{DEFAULT_TIMEZONE} must be an IANA time zone name")
    return value


def _state_db_url(environ: Mapping[str, str]) -> str:
    value = environ.get(STATE_DB_URL)
    if not value:
        raise ConfigError(f"Missing required configuration: {STATE_DB_URL}")
    if value == MEMORY_STORE_URL:
        return value
    try:
        parts = urlsplit(value)
    except ValueError:
        parts = None
    if parts is None or parts.scheme not in POSTGRES_SCHEMES or not parts.netloc:
        raise ConfigError(
            f"{STATE_DB_URL} must be a postgresql:// URL"
            f" (or {MEMORY_STORE_URL} for the in-memory store)"
        )
    return value


def check_no_shared_credentials(environ: Mapping[str, str]) -> None:
    """Raise ConfigError naming the first old shared credential or provider
    variable that is set (never its value)."""
    for variable in SHARED_CREDENTIAL_VARIABLES:
        if environ.get(variable):
            raise ConfigError(
                f"{variable} is set, but providers are connected per user"
                " (POST /v1/connections/{provider}); remove it"
            )
    for variable in LEGACY_PROVIDER_VARIABLES:
        if environ.get(variable):
            raise ConfigError(
                f"{variable} is no longer used; set the *_CONNECTOR variables"
                " instead and remove it"
            )


def docs_enabled(environ: Mapping[str, str] = os.environ) -> bool:
    """Whether to serve the interactive API docs: only when ENVIRONMENT is
    exactly `development`. Read when the app is created; anything else
    (including an invalid value, which startup then rejects) means none."""
    return environ.get(ENVIRONMENT, "").strip() == DEVELOPMENT


def load_environment(environ: Mapping[str, str] = os.environ) -> str:
    """ENVIRONMENT, `production` when unset; raises ConfigError otherwise."""
    value = environ.get(ENVIRONMENT, "").strip() or PRODUCTION
    if value not in ENVIRONMENTS:
        raise ConfigError(f"{ENVIRONMENT} must be {PRODUCTION} or {DEVELOPMENT}")
    return value


def load_site_verification(environ: Mapping[str, str] = os.environ) -> str | None:
    """GOOGLE_SITE_VERIFICATION (the token of Google Search Console's HTML
    meta tag method), or None when unset or empty. Not a secret: the home
    page publishes it. Raises ConfigError if it is not 1 to 128 letters,
    digits, `-` or `_`."""
    value = environ.get(GOOGLE_SITE_VERIFICATION, "").strip()
    if not value:
        return None
    if not _SITE_VERIFICATION.fullmatch(value):
        raise ConfigError(
            f"{GOOGLE_SITE_VERIFICATION} must be 1 to 128 letters, digits,"
            " hyphens or underscores"
        )
    return value


def load_config(environ: Mapping[str, str] = os.environ) -> ProductConfig:
    """Return the validated configuration, or raise ConfigError."""
    check_no_shared_credentials(environ)
    return ProductConfig(
        default_working_window=_working_window(environ),
        default_minutes=_minutes(environ),
        default_timezone=_timezone(environ),
        claim_window_days=_claim_window_days(environ),
        state_db_url=_state_db_url(environ),
    )
