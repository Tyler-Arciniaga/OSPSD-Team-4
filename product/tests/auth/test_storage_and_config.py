"""Storage and secrets: only hashes are stored, and startup refuses missing
or unsafe sign-in configuration. (The log scan runs after every test in
this package: conftest.py.)"""

from typing import Any

import pytest
from fastapi.testclient import TestClient

from ospsd_team4_product.auth.config import load_auth_config
from ospsd_team4_product.config import ConfigError
from ospsd_team4_product.main import app
from ospsd_team4_product.store import UNAVAILABLE, StoreError
from tests.auth.conftest import Auth
from tests.helpers import FAKE_AUTH_ENV
from tests.test_focus_day import FAKES

HASH_COLUMNS = {
    "sessions": (
        "access_hash",
        "previous_access_hash",
        "refresh_hash",
        "previous_refresh_hash",
    ),
    "auth_requests": ("state_hash", "nonce_hash"),
    "login_codes": ("code_hash",),
}


def _values(row: dict[str, Any]) -> list[str]:
    return [
        value.decode("latin-1") if isinstance(value, bytes) else str(value)
        for value in row.values()
    ]


def test_no_table_stores_a_raw_token_code_or_state(auth: Auth) -> None:
    # One finished sign-in, one refreshed, one pending at /auth/start.
    body = auth.sign_in()
    refreshed = auth.refresh(body["refresh_token"]).json()
    auth.sign_in(sub="user_bob", email="bob@example.com")
    pending = auth.start(auth.tui())
    _, state_c = auth.clerk.approve(
        pending.headers["location"], sub="user_carol", email="carol@example.com"
    )

    rows = {table: auth.rows(table) for table in HASH_COLUMNS}
    assert len(rows["sessions"]) == 2
    assert len(rows["login_codes"]) == 2
    assert len(rows["auth_requests"]) == 1
    for table, columns in HASH_COLUMNS.items():
        for row in rows[table]:
            for column in columns:
                value = row[column]
                if value is None and column.startswith("previous_"):
                    continue
                assert isinstance(value, bytes) and len(value) == 32, (table, column)

    # Every token, login code, TUI verifier, Clerk code, state_C, nonce and
    # email the tests saw. (verifier_C, stored as-is by design, is never
    # sent to the browser, so it is not among them.)
    secrets = auth.secrets | auth.clerk.secrets_seen
    secrets |= {refreshed["access_token"], refreshed["refresh_token"], state_c}
    for table in ("users", *HASH_COLUMNS):
        for row in auth.rows(table):
            for stored in _values(row):
                for secret in secrets:
                    assert secret not in stored, table
    assert all("email" not in column for column in auth.rows("users")[0])


def test_logs_hold_no_secret_even_on_failures(auth: Auth) -> None:
    """Failures log a reason; the conftest scan checks none holds a value."""
    tui = auth.tui()
    query = auth.browser_sign_in(tui, sub="user_a", email="a@example.com")
    auth.token(query["code"], "x" * 43, tui.redirect_uri)
    auth.token(query["code"], tui.verifier, tui.redirect_uri)
    auth.refresh("fd_rt_" + "d" * 43)
    auth.me("fd_at_" + "e" * 43)
    auth.callback(code="leaky-code-value", state="leaky-state-value")
    auth.secrets.update({"leaky-code-value", "leaky-state-value"})


# A database outage


def fail(auth: Auth, monkeypatch: pytest.MonkeyPatch, method: str) -> None:
    """Make one store method fail as the database being down does."""

    def unavailable(*_: object, **__: object) -> None:
        raise StoreError(UNAVAILABLE, cause="OperationalError")

    monkeypatch.setattr(auth.client.app.state.auth.store, method, unavailable)  # type: ignore[attr-defined]


def assert_outage_logged_not_as_a_bug(
    caplog: pytest.LogCaptureFixture, event: str
) -> None:
    messages = [record.getMessage() for record in caplog.records]
    assert any(f'"event": "{event}"' in m and "OperationalError" in m for m in messages)
    assert not any("unexpected_error" in m for m in messages)
    assert all(record.exc_info is None for record in caplog.records)


STORE_UNAVAILABLE = {
    "error": {
        "code": "internal_error",
        "message": "The service is temporarily unavailable. Try again later.",
    }
}


@pytest.mark.parametrize(
    ("method", "call"),
    [
        ("authenticate", lambda auth, body: auth.me(body["access_token"])),
        (
            "rotate_refresh",
            lambda auth, body: auth.refresh(body["refresh_token"]),
        ),
        (
            "find_session",
            lambda auth, body: auth.post("/auth/logout", body["access_token"]),
        ),
    ],
    ids=["me", "refresh", "logout"],
)
def test_a_database_outage_is_a_500_not_a_logged_bug(
    auth: Auth,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    method: str,
    call: Any,
) -> None:
    body = auth.sign_in()
    fail(auth, monkeypatch, method)

    response = call(auth, body)

    assert response.status_code == 500
    assert response.json() == STORE_UNAVAILABLE
    assert response.headers["cache-control"] == "no-store"
    assert_outage_logged_not_as_a_bug(caplog, "store_unavailable")


@pytest.mark.parametrize("method", ["create_auth_request", "consume_auth_request"])
def test_a_database_outage_in_the_browser_is_a_page(
    auth: Auth,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    method: str,
) -> None:
    tui = auth.tui()
    started = auth.start(tui)
    _, state = auth.clerk.approve(
        started.headers["location"], sub="user_a", email="a@example.com"
    )
    fail(auth, monkeypatch, method)

    if method == "create_auth_request":
        response = auth.start(tui)
    else:
        response = auth.callback(code="x", state=state)

    assert response.status_code == 503
    assert response.headers["content-type"].startswith("text/html")
    assert "temporarily unavailable" in response.text
    assert "location" not in response.headers
    assert_outage_logged_not_as_a_bug(caplog, "sign_in_unavailable")


# Startup configuration


@pytest.fixture
def configured(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in FAKES.items():
        monkeypatch.setenv(name, value)


@pytest.mark.usefixtures("configured")
@pytest.mark.parametrize("variable", sorted(FAKE_AUTH_ENV))
@pytest.mark.parametrize("value", [None, "", "  "])
def test_startup_refuses_a_missing_sign_in_variable(
    monkeypatch: pytest.MonkeyPatch, variable: str, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv(variable)
    else:
        monkeypatch.setenv(variable, value)

    with (
        pytest.raises(ConfigError, match=f"Missing required configuration: {variable}"),
        TestClient(app),
    ):
        pass


@pytest.mark.usefixtures("configured")
@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("PUBLIC_BASE_URL", "http://focus-day.example.com"),
        ("PUBLIC_BASE_URL", "http://10.0.0.1:8000"),
        ("PUBLIC_BASE_URL", "ftp://focus-day.example.com"),
        ("PUBLIC_BASE_URL", "focus-day.example.com"),
        ("PUBLIC_BASE_URL", "https://focus-day.example.com/?x=1"),
        ("CLERK_ISSUER", "http://fake-clerk.clerk.accounts.dev"),
        ("CLERK_ISSUER", "http://localhost:3000"),
    ],
)
def test_startup_refuses_an_unsafe_url(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    variable: str,
    value: str,
) -> None:
    monkeypatch.setenv(variable, value)

    with (
        pytest.raises(ConfigError, match=f"{variable} must be an https:// URL"),
        TestClient(app),
    ):
        pass
    assert value not in caplog.text


@pytest.mark.parametrize(
    "value",
    [
        "https://focus-day.onrender.com",
        "https://focus-day.onrender.com/",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ],
)
def test_accepted_public_base_urls(value: str) -> None:
    config = load_auth_config(FAKE_AUTH_ENV | {"PUBLIC_BASE_URL": value})

    assert config.public_base_url == value.rstrip("/")
    assert config.callback_url == value.rstrip("/") + "/auth/callback"


def test_the_client_secret_is_not_in_repr() -> None:
    config = load_auth_config(FAKE_AUTH_ENV)

    assert FAKE_AUTH_ENV["CLERK_CLIENT_SECRET"] not in repr(config)
    assert FAKE_AUTH_ENV["CLERK_SECRET_KEY"] not in repr(config)
