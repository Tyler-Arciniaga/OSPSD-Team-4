"""The running app's configuration for tests, and signed-in, connected users.

FAKES selects each provider's connector through the same *_CONNECTOR
variables as production, naming the functions below. They return this
test's fake connectors (`current()`, fresh for every test through an autouse
fixture in conftest.py), so a test can reach the fake OAuth servers and
every account's in-memory tracker, calendar and storage, and a second app
lifespan in the same test (a restart) talks to the same fake providers, as a
real restart talks to the same Trello.

`sign_in` creates a real session through the auth service (a login code
exchanged with PKCE, as after the Clerk round trip, which tests/auth covers),
so every protected route is exercised with a genuine bearer token.
"""

import base64
import secrets
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from ospsd_team4_product.auth.models import LoginCode
from ospsd_team4_product.auth.service import AuthService, digest, s256
from ospsd_team4_product.connections.connector import PROVIDERS, Provider
from ospsd_team4_product.connections.repository import ConnectionRecord
from ospsd_team4_product.connections.service import RepositoryConnectionService
from ospsd_team4_product.fakes.connectors import (
    FakeConnector,
    FakeConnectors,
    FakeGoogleCalendarConnector,
    fake_connectors,
    fake_list_id,
)
from tests.connections.support import complete_oauth
from tests.helpers import FAKE_AUTH_ENV

# A fixed test key (never used outside tests).
TEST_KEY = base64.b64encode(bytes(range(32))).decode()
TEST_KEYS = f"1:{TEST_KEY}"

FAKES = {
    "TRELLO_CONNECTOR": "tests.app_support:trello_connector",
    "GOOGLE_CALENDAR_CONNECTOR": "tests.app_support:google_calendar_connector",
    "DROPBOX_CONNECTOR": "tests.app_support:dropbox_connector",
    "TOKEN_ENCRYPTION_KEYS": TEST_KEYS,
    "DEFAULT_TIMEZONE": "America/New_York",
    "DEFAULT_WORKING_WINDOW": "09:00-17:00",
    "DEFAULT_MINUTES": "90",
    "STATE_DB_URL": "memory://",
} | FAKE_AUTH_ENV

_current: FakeConnectors | None = None
# A test's own Dropbox connector (the real one over a fake Dropbox, #114),
# used instead of the fake one while set.
_dropbox: Any = None
# The same for Trello (the real connector over a fake Trello, #112).
_trello: Any = None


def reset() -> FakeConnectors:
    """Fresh fake connectors for the next test (conftest.py)."""
    global _current, _dropbox, _trello
    _current = fake_connectors()
    _dropbox = None
    _trello = None
    return _current


def use_dropbox(replacement: Any) -> None:
    """Make DROPBOX_CONNECTOR (`dropbox_connector`) name `replacement` for the
    rest of this test. Set it before the app starts."""
    global _dropbox
    _dropbox = replacement


def use_trello(replacement: Any) -> None:
    """Make TRELLO_CONNECTOR (`trello_connector`) name `replacement` for the
    rest of this test. Set it before the app starts."""
    global _trello
    _trello = replacement


def current() -> FakeConnectors:
    return _current if _current is not None else reset()


def trello_connector() -> Any:
    return _trello if _trello is not None else current().trello


def google_calendar_connector() -> FakeGoogleCalendarConnector:
    return current().google_calendar


def dropbox_connector() -> Any:
    return _dropbox if _dropbox is not None else current().dropbox


def connector(provider: Provider) -> FakeConnector[Any]:
    found: FakeConnector[Any] = getattr(current(), provider)
    return found


def bind_clock(app: Any) -> None:
    """Make the fake providers keep the app's (replaceable) time, so token
    expiry means the same thing to both."""
    for provider in PROVIDERS:
        connector(provider).server.now = lambda: app.state.clock()


@dataclass(frozen=True)
class SignedIn:
    user_id: uuid.UUID
    access_token: str

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access_token}"}


def sign_in(app: Any, sub: str = "user_tyler", name: str = "tyler") -> SignedIn:
    """A new session for the user with Clerk ID `sub` (created if new)."""
    auth: AuthService = app.state.auth
    now = app.state.clock()
    user = auth.store.upsert_user(sub, name)
    code = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    redirect_uri = "http://127.0.0.1:5000/callback"
    auth.store.create_login_code(
        LoginCode(
            code_hash=digest(code),
            user_id=user.id,
            challenge_t=s256(verifier),
            redirect_uri=redirect_uri,
            created_at=now,
            expires_at=now + timedelta(seconds=60),
        )
    )
    tokens = auth.exchange(
        code=code, code_verifier=verifier, redirect_uri=redirect_uri, now=now
    )
    return SignedIn(user_id=user.id, access_token=tokens.access_token)


def connect(
    app: Any, user_id: uuid.UUID, provider: Provider, account_id: str
) -> ConnectionRecord:
    """Store a connection for `account_id` as the callback would (the HTTP
    flow itself is covered in tests/connections/test_endpoints.py)."""
    service: RepositoryConnectionService = app.state.connections
    tokens = complete_oauth(connector(provider), account_id)
    # A Trello connection needs a chosen list before any operation (#112).
    settings = {"list_id": fake_list_id(account_id)} if provider == "trello" else None
    return service.record_connection(user_id, provider, tokens, settings)


def connect_all(app: Any, user_id: uuid.UUID, name: str) -> None:
    """Connect every provider to the accounts `<name>-<provider>`."""
    for provider in PROVIDERS:
        connect(app, user_id, provider, f"{name}-{provider}")


def account(provider: Provider, account_id: str) -> Any:
    """The in-memory tracker, calendar or storage of a fake account."""
    return connector(provider).server.account(account_id).resource
