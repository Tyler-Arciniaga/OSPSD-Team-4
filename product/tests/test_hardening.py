"""#117: rate limits, request limits, debug off, security headers, escaping.

The rate-limit tests run on the in-memory store and on Postgres (the
`auth` fixture, as in tests/auth), and once across two real instances
sharing one database.
"""

import hashlib
import json
import os
import secrets
import subprocess
import sys
import time
import uuid
from collections.abc import Generator, Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from ospsd_team4_product import main
from ospsd_team4_product.config import ConfigError
from ospsd_team4_product.fakes import InMemoryRateCounter
from ospsd_team4_product.hardening import MAX_BODY_BYTES, SecurityHeaders
from ospsd_team4_product.main import app
from ospsd_team4_product.orchestrator import FocusDay
from ospsd_team4_product.pages import html_page
from ospsd_team4_product.ratelimit import RateLimiter, RateLimits, Scope
from ospsd_team4_product.store import StoreError
from tests import app_support
from tests.app_support import FAKES
from tests.auth.conftest import Auth, running_auth
from tests.conftest import LeakScanner
from tests.test_focus_day import REQUEST, Service, confirmed
from tests.test_multi_instance import PRODUCT, start

HSTS = "max-age=31536000"
CSP = "default-src 'none'; style-src 'unsafe-inline'"


@pytest.fixture(params=["memory", "postgres"])
def auth(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    leak_scan: LeakScanner,
) -> Generator[Auth]:
    yield from running_auth(request, monkeypatch, caplog, leak_scan)


def limiter(auth: Auth) -> RateLimiter:
    rate_limiter: RateLimiter = auth.client.app.state.rate_limiter  # type: ignore[attr-defined]
    return rate_limiter


def set_limit(auth: Auth, scope: Scope, value: int) -> None:
    current = limiter(auth).limits.per_minute
    limiter(auth).limits = RateLimits(per_minute={**current, scope: value})


def rate_rows(auth: Auth) -> list[tuple[str, datetime]]:
    if auth.db_url is None:
        counter = limiter(auth).counter
        assert isinstance(counter, InMemoryRateCounter)
        return list(counter.rows())
    with psycopg.connect(auth.db_url) as conn:
        rows = conn.execute("SELECT key, window_start FROM rate_limits").fetchall()
    return [(row[0], row[1]) for row in rows]


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def connected(auth: Auth) -> app_support.SignedIn:
    """Tyler, signed in, with every provider connected to `tyler-<provider>`."""
    app = auth.client.app
    app_support.bind_clock(app)
    tyler = app_support.sign_in(app)
    app_support.connect_all(app, tyler.user_id, "tyler")
    return tyler


def assert_rate_limited(response: Any) -> None:
    assert response.status_code == 429, response.text
    assert 1 <= int(response.headers["retry-after"]) <= 60


class BrokenCounter:
    """A rate-limit counter whose database query always fails."""

    def hit(self, key: str, window_start: datetime) -> int:
        raise StoreError("The state store is unavailable", cause="OperationalError")

    def delete_before(self, cutoff: datetime) -> None:
        raise StoreError("The state store is unavailable", cause="OperationalError")


# Rate limits


def test_per_user_api_limit(auth: Auth) -> None:
    alice = auth.sign_in()
    bob = auth.sign_in(sub="user_bob", email="bob@example.com")

    for _ in range(120):
        assert auth.me(alice["access_token"]).status_code == 200
    over = auth.me(alice["access_token"])

    assert_rate_limited(over)
    assert over.json()["error"]["code"] == "rate_limited"
    # Per user: Bob's requests in the same minute still succeed.
    assert auth.me(bob["access_token"]).status_code == 200


def test_auth_start_is_limited_per_ip(auth: Auth) -> None:
    for _ in range(20):
        assert auth.start(auth.tui()).status_code == 302
    pending = len(auth.rows("auth_requests"))

    over = auth.start(auth.tui())

    assert_rate_limited(over)
    assert "location" not in over.headers
    assert over.headers["content-type"].startswith("text/html")
    assert len(auth.rows("auth_requests")) == pending  # nothing was stored
    other_ip = TestClient(app, client=("203.0.113.9", 50000))
    tui = auth.tui()
    response = other_ip.get(
        "/auth/start", params=tui.start_query(), follow_redirects=False
    )
    assert response.status_code == 302


def test_refresh_is_limited_per_session(auth: Auth) -> None:
    set_limit(auth, Scope.REFRESH, 2)
    body = auth.sign_in()
    for _ in range(2):
        body = auth.refresh(body["refresh_token"]).json()

    over = auth.refresh(body["refresh_token"])

    assert_rate_limited(over)
    # The refresh token was not rotated: it works in the next window.
    auth.clock.advance(minutes=1)
    assert auth.refresh(body["refresh_token"]).status_code == 200


def test_an_unknown_refresh_token_counts_against_the_ip(auth: Auth) -> None:
    set_limit(auth, Scope.AUTH, 2)
    unknown = "fd_rt_" + secrets.token_urlsafe(32)
    for _ in range(2):
        assert auth.refresh(unknown).status_code == 401

    assert_rate_limited(auth.refresh(unknown))
    assert any(key.startswith("ip:") for key, _ in rate_rows(auth))


def _snapshot(auth: Auth, user_id: uuid.UUID) -> tuple[Any, ...]:
    state = auth.client.app.state  # type: ignore[attr-defined]
    calendar = app_support.account("google_calendar", "tyler-google_calendar")
    storage = app_support.account("dropbox", "tyler-dropbox")
    return (
        dict(calendar.events),
        dict(storage.files),
        state.store.get_plan(user_id, date(2026, 11, 18)),
    )


def test_over_the_write_limit_a_focus_day_changes_nothing(auth: Auth) -> None:
    # Proposals count too: booking the 17th (2) and proposing the 18th (3)
    # use up the limit, so confirming the 18th is over it.
    set_limit(auth, Scope.WRITE, 3)
    tyler = connected(auth)
    headers = tyler.headers
    other_day = REQUEST | {"day": "2026-11-17", "busy": []}
    proposal = auth.client.post("/v1/focus-day", json=other_day, headers=headers)
    first = auth.client.post(
        "/v1/focus-day",
        json=confirmed(
            other_day, proposal.json()["plan"], proposal.json()["approval_id"]
        ),
        headers=headers,
    )
    assert first.status_code == 200, first.text
    proposed = auth.client.post("/v1/focus-day", json=REQUEST, headers=headers)
    assert proposed.status_code == 200, proposed.text
    confirm = confirmed(
        REQUEST, proposed.json()["plan"], proposed.json()["approval_id"]
    )
    before = _snapshot(auth, tyler.user_id)

    over = auth.client.post("/v1/focus-day", json=confirm, headers=headers)

    assert_rate_limited(over)
    assert _snapshot(auth, tyler.user_id) == before
    assert before[2] is None  # the denied run's plan was never saved
    # Control: the same confirm succeeds in the next window.
    auth.clock.advance(minutes=1)
    ok = auth.client.post("/v1/focus-day", json=confirm, headers=headers)
    assert ok.status_code == 200, ok.text
    assert _snapshot(auth, tyler.user_id) != before


def test_connection_create_and_delete_count_against_the_write_limit(
    auth: Auth,
) -> None:
    set_limit(auth, Scope.WRITE, 1)
    headers = connected(auth).headers

    assert auth.client.delete(
        "/v1/connections/dropbox", headers=headers
    ).status_code in (
        200,
        204,
    )
    over = auth.client.post("/v1/connections/dropbox", headers=headers)

    assert_rate_limited(over)


def test_limits_reset_after_the_window_and_old_rows_are_deleted(auth: Auth) -> None:
    set_limit(auth, Scope.API, 1)
    body = auth.sign_in()
    token = body["access_token"]
    assert auth.me(token).status_code == 200
    assert_rate_limited(auth.me(token))

    auth.clock.advance(seconds=60)
    assert auth.me(token).status_code == 200
    assert len(rate_rows(auth)) >= 2

    # An hour later, the next check that cleans up deletes the old windows
    # (the access token has expired by then, so refresh first).
    auth.clock.advance(hours=1, minutes=1)
    token = auth.refresh(body["refresh_token"]).json()["access_token"]
    limiter(auth).chance = lambda: 0.0
    assert auth.me(token).status_code == 200
    now = auth.clock.now.replace(second=0, microsecond=0)
    assert {start for _, start in rate_rows(auth)} == {now}


def test_retry_after_is_the_rest_of_the_window(auth: Auth) -> None:
    set_limit(auth, Scope.API, 1)
    token = auth.sign_in()["access_token"]
    auth.clock.now = auth.clock.now.replace(second=45, microsecond=500_000)
    auth.me(token)
    assert auth.me(token).headers["retry-after"] == "15"


def test_a_failing_limit_query_closes_auth_and_opens_reads(auth: Auth) -> None:
    tyler = connected(auth)
    tui = auth.tui()
    query = auth.browser_sign_in(tui, sub="user_bob", email="bob@example.com")
    sessions = len(auth.rows("sessions"))
    limiter(auth).counter = BrokenCounter()

    token = auth.token(query["code"], tui.verifier, tui.redirect_uri)
    read = auth.client.get(
        "/v1/issue-status",
        params={"issue_id": "demo-1", "day": "2026-11-18"},
        headers=tyler.headers,
    )

    assert token.status_code == 503
    assert len(auth.rows("sessions")) == sessions  # no session created
    assert read.status_code == 200, read.text
    assert auth.me(tyler.access_token).status_code == 200
    focus = auth.client.post("/v1/focus-day", json=REQUEST, headers=tyler.headers)
    assert focus.status_code == 503  # writes fail closed


# Two instances, one database


def _insert_session(url: str) -> str:
    """A signed-in user, written straight to the database (the instances
    have no fake Clerk). Returns its access token."""
    access = "fd_at_" + secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    user_id = uuid.uuid4()
    with psycopg.connect(url) as conn:
        conn.execute(
            "INSERT INTO users (id, clerk_user_id, display_name) VALUES (%s, %s, %s)",
            (user_id, "user_alice", "Alice"),
        )
        conn.execute(
            "INSERT INTO sessions (id, user_id, access_hash, access_expires_at,"
            " refresh_hash, refresh_expires_at, authenticated_at, created_at,"
            " last_used_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                uuid.uuid4(),
                user_id,
                hashlib.sha256(access.encode()).digest(),
                now + timedelta(hours=1),
                hashlib.sha256(secrets.token_bytes(32)).digest(),
                now + timedelta(days=30),
                now,
                now,
                now,
            ),
        )
    return access


@pytest.fixture
def two_instances(postgres_url: str) -> Iterator[tuple[Any, Any]]:
    started = []
    try:
        started.append(start(postgres_url))
        started.append(start(postgres_url))
        yield started[0], started[1]
    finally:
        for instance in started:
            instance.client.close()
            instance.process.terminate()
            instance.process.wait(timeout=10)


def test_two_instances_share_one_counter(
    postgres_url: str, two_instances: tuple[Any, Any]
) -> None:
    one, two = two_instances
    token = _insert_session(postgres_url)
    # All 121 requests must fall in one real minute.
    if datetime.now(UTC).second > 40:
        time.sleep(61 - datetime.now(UTC).second)

    codes = [one.client.get("/v1/me", headers=bearer(token)).status_code]
    codes += [
        one.client.get("/v1/me", headers=bearer(token)).status_code for _ in range(59)
    ]
    codes += [
        two.client.get("/v1/me", headers=bearer(token)).status_code for _ in range(61)
    ]

    assert codes.count(429) == 1
    assert codes.count(200) == 120
    assert codes[-1] == 429


# Request limits


class Spy:
    """Counts the focus-day operations run (main builds one per request)."""

    def __init__(self) -> None:
        self.calls = 0

    def operation(self, **kwargs: Any) -> Any:
        operation = FocusDay(**kwargs)
        spy = self

        class Counted:
            def run(self, body: Any) -> Any:
                spy.calls += 1
                return operation.run(body)

        return Counted()


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, Spy]]:
    """The app, signed in as tyler with every provider connected."""
    for name, value in FAKES.items():
        monkeypatch.setenv(name, value)
    spy = Spy()
    with TestClient(app) as client:
        Service(client)
        monkeypatch.setattr(main, "FocusDay", spy.operation)
        yield client, spy


def _body(size: int) -> bytes:
    """A valid focus-day request, padded with spaces to `size` bytes."""
    raw = json.dumps(REQUEST).encode()
    return raw + b" " * (size - len(raw))


def _chunks(data: bytes) -> Iterator[bytes]:
    for i in range(0, len(data), 8192):
        yield data[i : i + 8192]


@pytest.mark.parametrize("chunked", [False, True], ids=["content-length", "chunked"])
def test_a_body_over_64_kib_is_rejected_before_the_handler(
    service: tuple[TestClient, Spy], chunked: bool
) -> None:
    client, spy = service
    body = _body(MAX_BODY_BYTES + 1)
    headers = {"content-type": "application/json"}

    response = client.post(
        "/v1/focus-day", content=_chunks(body) if chunked else body, headers=headers
    )

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "invalid_input"
    assert spy.calls == 0


@pytest.mark.parametrize("chunked", [False, True], ids=["content-length", "chunked"])
def test_a_64_kib_body_is_accepted(
    service: tuple[TestClient, Spy], chunked: bool
) -> None:
    client, spy = service
    body = _body(MAX_BODY_BYTES)
    headers = {"content-type": "application/json"}

    response = client.post(
        "/v1/focus-day", content=_chunks(body) if chunked else body, headers=headers
    )

    assert response.status_code == 200, response.text
    assert spy.calls == 1


def test_a_query_string_over_2_kib_is_rejected(
    service: tuple[TestClient, Spy],
) -> None:
    client, _ = service
    response = client.get("/v1/issue-status", params={"title": "x" * 2100})
    assert response.status_code == 414
    assert response.json()["error"]["code"] == "invalid_input"


# Debug off


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_production_serves_no_api_docs(
    service: tuple[TestClient, Spy], path: str
) -> None:
    client, _ = service
    assert client.get(path).status_code == 404


DEV_SCRIPT = """
from fastapi.testclient import TestClient
from ospsd_team4_product.main import app
from ospsd_team4_product.orchestrator import FocusDay
with TestClient(app) as client:
    print([client.get(p).status_code for p in ("/docs", "/redoc", "/openapi.json")])
"""


def test_development_serves_the_api_docs() -> None:
    # The docs are chosen when the app is created, so in a fresh process.
    result = subprocess.run(
        [sys.executable, "-c", DEV_SCRIPT],
        cwd=PRODUCT,
        env=os.environ | FAKES | {"ENVIRONMENT": "development"},
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    assert result.stdout.strip() == "[200, 200, 200]"


def test_startup_refuses_an_unknown_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in FAKES.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("ENVIRONMENT", "staging")
    with pytest.raises(ConfigError, match="ENVIRONMENT"), TestClient(app):
        pass


# Headers


def assert_api_headers(response: Any) -> None:
    assert response.headers["strict-transport-security"] == HSTS
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_api_responses_carry_security_headers(auth: Auth) -> None:
    tui = auth.tui()
    query = auth.browser_sign_in(tui, sub="user_alice", email="alice@example.com")
    token = auth.remember(auth.token(query["code"], tui.verifier, tui.redirect_uri))
    me = auth.me(token.json()["access_token"])

    for response in (token, me, auth.me("not-a-token")):
        assert_api_headers(response)
    assert "content-security-policy" not in me.headers


def test_sign_in_pages_carry_csp_and_no_referrer(auth: Auth) -> None:
    expired = auth.callback(state=secrets.token_urlsafe(16), code="x")
    invalid = auth.start(auth.tui(), code_challenge_method="plain")
    redirect = auth.start(auth.tui())

    for page in (expired, invalid):
        assert page.status_code == 400
        assert page.headers["content-security-policy"] == CSP
        assert page.headers["referrer-policy"] == "no-referrer"
        assert_api_headers(page)
    assert redirect.status_code == 302
    assert redirect.headers["referrer-policy"] == "no-referrer"


def test_the_401_body_is_the_same_for_every_cause(auth: Auth) -> None:
    unknown = "fd_at_" + secrets.token_urlsafe(32)
    responses = [
        auth.client.get("/v1/me"),
        auth.client.get("/v1/me", headers={"Authorization": "Basic abc"}),
        auth.me(unknown),
        auth.refresh("fd_rt_" + secrets.token_urlsafe(32)),
        auth.token(secrets.token_urlsafe(32), secrets.token_urlsafe(48), "http://x"),
        auth.post("/auth/logout-all", unknown),
    ]
    assert {r.status_code for r in responses} == {401}
    assert len({r.text for r in responses}) == 1


# Safe rendering


def test_a_connection_label_is_escaped_on_its_success_page() -> None:
    """The page pattern of the connection callback (#111): the label is
    interpolated escaped, and the page gets the CSP."""

    def callback(request: Request) -> Response:
        label = request.query_params["label"]
        return html_page(f"Connected as {label}.", status_code=200)

    page_app = SecurityHeaders(
        Starlette(routes=[Route("/v1/connections/trello/callback", callback)])
    )
    response = TestClient(page_app).get(
        "/v1/connections/trello/callback",
        params={"label": "<script>alert(1)</script>"},
    )

    assert "<script>" not in response.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in response.text
    assert response.headers["content-security-policy"] == CSP
    assert response.headers["referrer-policy"] == "no-referrer"
