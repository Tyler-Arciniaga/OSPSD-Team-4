"""#117: the security event log (security_log.py).

Each event is driven by its action and must be emitted exactly once, with
`actor`, `action`, `outcome` and `trace_id` set (`client_ip` for sign-in
events only). Events whose actions belong to later issues (connections
#111, cross-user access #109, the account #110) are listed and skipped
until those actions exist.

Every test here also runs the leak scan (`leak_scan`, tests/conftest.py)
over every log record.
"""

import logging
import secrets
import uuid
from collections.abc import Callable, Generator
from typing import Any

import pytest

from ospsd_team4_product.ratelimit import RateLimiter, RateLimits, Scope
from ospsd_team4_product.security_log import (
    AUTH_EVENTS,
    SECURITY_LOGGER,
    Event,
    trace_id_from,
)
from tests.auth.conftest import Auth, running_auth
from tests.conftest import LeakScanner


@pytest.fixture(params=["memory", "postgres"])
def auth(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    leak_scan: LeakScanner,
) -> Generator[Auth]:
    yield from running_auth(request, monkeypatch, caplog, leak_scan)


def security_records(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    return [
        record.security  # type: ignore[attr-defined]
        for record in caplog.records
        if record.name == SECURITY_LOGGER
    ]


# Each action: set up (not counted), then do the action and return the
# expected actor ("user" for the signed-in user, or "anonymous").
Action = Callable[[Auth], tuple[Callable[[], Any], str]]


def _sign_in(auth: Auth) -> tuple[Callable[[], Any], str]:
    tui = auth.tui()
    query = auth.browser_sign_in(tui, sub="user_alice", email="alice@example.com")
    return lambda: auth.remember(
        auth.token(query["code"], tui.verifier, tui.redirect_uri)
    ), "user"


def _sign_in_failed(auth: Auth) -> tuple[Callable[[], Any], str]:
    return lambda: auth.callback(state=secrets.token_urlsafe(16), code="x"), (
        "anonymous"
    )


def _token_exchange_failed(auth: Auth) -> tuple[Callable[[], Any], str]:
    tui = auth.tui()
    query = auth.browser_sign_in(tui, sub="user_alice", email="alice@example.com")
    wrong = secrets.token_urlsafe(48)
    auth.secrets.add(wrong)
    return lambda: auth.token(query["code"], wrong, tui.redirect_uri), "anonymous"


def _session_refreshed(auth: Auth) -> tuple[Callable[[], Any], str]:
    body = auth.sign_in()
    return lambda: auth.refresh(body["refresh_token"]), "user"


def _refresh_reuse_detected(auth: Auth) -> tuple[Callable[[], Any], str]:
    body = auth.sign_in()
    auth.refresh(body["refresh_token"])
    return lambda: auth.refresh(body["refresh_token"]), "user"


def _sign_out(auth: Auth) -> tuple[Callable[[], Any], str]:
    body = auth.sign_in()
    return lambda: auth.post("/auth/logout", body["access_token"]), "user"


def _sign_out_all(auth: Auth) -> tuple[Callable[[], Any], str]:
    body = auth.sign_in()
    return lambda: auth.post("/auth/logout-all", body["access_token"]), "user"


def _rate_limited(auth: Auth) -> tuple[Callable[[], Any], str]:
    body = auth.sign_in()
    limiter: RateLimiter = auth.client.app.state.rate_limiter  # type: ignore[attr-defined]
    limiter.limits = RateLimits(per_minute={**limiter.limits.per_minute, Scope.API: 1})
    auth.me(body["access_token"])
    return lambda: auth.me(body["access_token"]), "user"


ACTIONS: dict[Event, Action] = {
    Event.SIGN_IN: _sign_in,
    Event.SIGN_IN_FAILED: _sign_in_failed,
    Event.TOKEN_EXCHANGE_FAILED: _token_exchange_failed,
    Event.SESSION_REFRESHED: _session_refreshed,
    Event.REFRESH_REUSE_DETECTED: _refresh_reuse_detected,
    Event.SIGN_OUT: _sign_out,
    Event.SIGN_OUT_ALL: _sign_out_all,
    Event.RATE_LIMITED: _rate_limited,
}

# The issue whose action emits each remaining event.
LATER = {
    Event.CONNECT_STARTED: "#111",
    Event.CONNECT_COMPLETED: "#111",
    Event.CONNECT_FAILED: "#111",
    Event.DISCONNECT: "#111",
    Event.RECONNECT_REQUIRED: "#111",
    Event.ACCESS_DENIED_CROSS_USER: "#109",
    Event.DISPLAY_NAME_CHANGED: "#110",
    Event.ACCOUNT_DELETED: "#110",
    Event.ACCOUNT_DELETE_CLERK_FAILED: "#110",
    Event.AGENT_INPUT_BLOCKED: "#148",
    Event.AGENT_OUTPUT_REDACTED: "#148",
}


def test_every_event_is_either_tested_or_assigned_to_a_later_issue() -> None:
    assert set(ACTIONS) | set(LATER) == set(Event)
    assert not set(ACTIONS) & set(LATER)


@pytest.mark.parametrize(
    "event",
    [
        *ACTIONS,
        *(
            pytest.param(e, marks=pytest.mark.skip(reason=f"its action is {issue}"))
            for e, issue in LATER.items()
        ),
    ],
)
def test_each_event_is_emitted_once_by_its_action(
    auth: Auth, caplog: pytest.LogCaptureFixture, event: Event
) -> None:
    act, actor = ACTIONS[event](auth)
    caplog.clear()

    act()

    records = [r for r in security_records(caplog) if r["event"] == event]
    assert len(records) == 1, [r["event"] for r in security_records(caplog)]
    record = records[0]
    if actor == "user":
        uuid.UUID(record["actor"])
    else:
        assert record["actor"] == "anonymous"
    assert record["action"].split(" ")[0] in ("GET", "POST")
    assert record["outcome"] in ("success", "denied", "failed")
    assert len(record["trace_id"]) == 32
    if event in AUTH_EVENTS or record["reason"] in ("auth_limit", "refresh_limit"):
        assert record["client_ip"] == "testclient"
    else:
        assert "client_ip" not in record


def test_records_are_json_in_the_message_too(
    auth: Auth, caplog: pytest.LogCaptureFixture
) -> None:
    auth.sign_in()
    [record] = [
        r
        for r in caplog.records
        if r.name == SECURITY_LOGGER and "sign_in" in r.getMessage()
    ]
    assert record.levelno == logging.INFO
    assert '"event": "sign_in"' in record.getMessage()


def test_a_traceparent_trace_id_is_kept(
    auth: Auth, caplog: pytest.LogCaptureFixture
) -> None:
    trace = secrets.token_hex(16)
    auth.client.get(
        "/auth/callback",
        params={"state": secrets.token_urlsafe(16)},
        headers={"traceparent": f"00-{trace}-{secrets.token_hex(8)}-01"},
    )
    [record] = security_records(caplog)
    assert record["trace_id"] == trace


@pytest.mark.parametrize(
    "header", [None, "", "garbage", "00-" + "0" * 32 + "-" + "1" * 16 + "-01"]
)
def test_an_invalid_traceparent_gets_a_new_trace_id(header: str | None) -> None:
    trace = trace_id_from(header)
    assert len(trace) == 32
    assert trace != "0" * 32


def test_the_leak_scan_catches_a_logged_secret() -> None:
    """The scanner itself: a planted secret is found, the harness's own
    request lines are not."""
    scanner = LeakScanner()
    planted = secrets.token_urlsafe(32)
    scanner.add(planted, None, "")
    logger = logging.getLogger("ospsd_team4_product.test")
    logger.addHandler(scanner)
    try:
        logger.warning("harmless")
        assert scanner.leaks() == []
        logger.warning("oops %s", planted)
        assert scanner.leaks() == [("ospsd_team4_product.test", planted)]
    finally:
        logger.removeHandler(scanner)
