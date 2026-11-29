"""Storage and secrets: only hashes are stored, and startup refuses missing
or unsafe sign-in configuration. (The log scan runs after every test in
this package: conftest.py.)"""

from typing import Any

import pytest
from fastapi.testclient import TestClient

from ospsd_team4_product.auth.config import load_auth_config
from ospsd_team4_product.config import ConfigError
from ospsd_team4_product.main import app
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
