"""Level 4.1 Verification, "Secret handling and abuse": secrets stay out of
logs, responses and storage, and abuse is limited without side effects.

- The log-leak scan (`leak_scan`, #117) runs for every test of this package
  (the autouse fixture in conftest.py; a meta test checks that it does).
- Every response body any test's client received is scanned for a provider
  token or secret, a Clerk secret and the encryption key
  (`test_no_response_body_holds_a_secret`, and the autouse check). Self-tests
  show both scans can fail, on a planted secret.
- Tokens at rest are hashes (sessions) or ciphertext (provider tokens).
- Rate limits answer 429 with `Retry-After`, a denied request changes
  nothing, and the same request succeeds in the next window.
"""

import logging
import secrets
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from ospsd_team4_product.connections.connector import PROVIDERS
from ospsd_team4_product.ratelimit import RateLimiter, RateLimits, Scope
from tests.app_support import TEST_KEY, TEST_KEYS
from tests.conftest import LeakScanner
from tests.security.conftest import (
    ALICE,
    BOB,
    BodyScanner,
    RecordingClient,
    Rig,
    provider_secrets,
)

SUITE_DIR = Path(__file__).resolve().parent


def journey(rig: Rig) -> None:
    """Most of what a user does: propose and book a day, read the state,
    refresh the provider tokens, hit errors and sign out."""
    for name in (ALICE, BOB):
        booked = rig.api.book(name)
        assert booked.status_code == 200, booked.text
        assert rig.api.issue_status(name).status_code == 200
        assert rig.api.connections(name).status_code == 200
        assert rig.client.get("/v1/me", headers=rig.headers(name)).status_code == 200
    # Provider tokens renewed.
    rig.clock.advance(minutes=56)
    assert rig.api.issue_status(ALICE).status_code == 200
    # Errors: a bad token, an unknown approval, a bad state, a disconnect.
    assert rig.client.get("/v1/me").status_code == 401
    assert (
        rig.api.focus_day(
            ALICE,
            confirm=True,
            approved_plan={"blocks": [], "unscheduled": []},
            approval_id="00000000-0000-4000-8000-000000000000",
        ).status_code
        == 404
    )
    assert rig.api.callback("trello", code="x", state="y").status_code == 400
    assert rig.api.delete(BOB, "dropbox").status_code == 200
    assert rig.api.focus_day(BOB).status_code == 409
    assert (
        rig.auth.post("/auth/logout", rig.tokens[ALICE]["access_token"]).status_code
        == 204
    )


# Log-leak scan


def test_the_log_leak_scan_applies_to_every_test_in_the_suite(
    request: pytest.FixtureRequest,
) -> None:
    suite = [item for item in request.session.items if SUITE_DIR in item.path.parents]
    assert suite  # at least this test, however the run was selected
    assert {"leak_scan"} <= set(request.fixturenames)
    assert all("leak_scan" in item.fixturenames for item in suite)  # type: ignore[attr-defined]


def test_a_whole_journey_logs_no_secret(rig: Rig, leak_scan: LeakScanner) -> None:
    """The scan runs again here, explicitly, over the busiest test, and it
    sees the secrets the journey made (it would fail on any record holding one)."""
    journey(rig)

    secrets_known = (
        rig.auth.secrets
        | rig.auth.private
        | rig.auth.clerk.secrets_seen
        | provider_secrets()
    )
    leak_scan.add(secrets_known, TEST_KEY, TEST_KEYS)
    assert len(leak_scan.records) > 50
    assert len(secrets_known) > 50
    leak_scan.assert_clean()


def test_the_log_leak_scan_catches_a_provider_token_in_a_log_record(
    rig: Rig,
) -> None:
    """The scan itself, with this suite's real values: a record holding a
    live provider token or a session token is found, a harmless one is not."""
    record = rig.api.record(ALICE, "trello")
    assert record is not None and record.tokens is not None
    scanner = LeakScanner()
    scanner.add(provider_secrets(), rig.auth.secrets)
    logger = logging.getLogger("ospsd_team4_product.test")
    logger.addHandler(scanner)
    # Not to the root logger: the suite's own scan must not see the plant.
    logger.propagate = False
    try:
        logger.warning("harmless %s", "text")
        assert scanner.leaks() == []
        logger.warning("oops %s", record.tokens.access_token)
        logger.warning("oops %s", rig.tokens[ALICE]["access_token"])
        assert len(scanner.leaks()) == 2
    finally:
        logger.propagate = True
        logger.removeHandler(scanner)


# Response bodies


def test_no_response_body_holds_a_secret(rig: Rig) -> None:
    journey(rig)

    # Many responses, of every kind, were recorded and scanned...
    assert len(rig.scanner.bodies) > 30
    # ... against the values that matter here: A's live provider tokens, the
    # fake Clerk's client secret and secret key, and the encryption key.
    forbidden = set(rig.scanner.forbidden())
    for provider in PROVIDERS:
        record = rig.api.record(ALICE, provider)
        assert record is not None and record.tokens is not None
        assert record.tokens.access_token in forbidden
    assert {TEST_KEY, TEST_KEYS} <= forbidden
    assert "fake-clerk-client-secret-0000" in forbidden
    assert "sk_test_fake-clerk-secret-key-0000" in forbidden
    rig.scanner.assert_clean()
    # Session tokens are returned by sign-in, on purpose: not a leak.
    assert any(rig.tokens[ALICE]["access_token"] in body for body in rig.scanner.bodies)


def test_the_body_scan_catches_a_planted_secret(rig: Rig) -> None:
    """The scan itself: an app that returns a live provider token, the Clerk
    secret key or the encryption key is found; one that returns nothing
    secret (or a session token) is not."""
    record = rig.api.record(ALICE, "dropbox")
    assert record is not None and record.tokens is not None
    planted = {
        "provider-token": record.tokens.access_token,
        "provider-refresh": record.tokens.refresh_token or "",
        "clerk-secret-key": "sk_test_fake-clerk-secret-key-0000",
        "clerk-client-secret": "fake-clerk-client-secret-0000",
        "encryption-key": TEST_KEY,
    }
    leaky = FastAPI()

    @leaky.get("/leak/{what}")
    def leak(what: str) -> dict[str, str]:
        return {"detail": f"error talking to the provider: {planted[what]}"}

    @leaky.get("/safe")
    def safe() -> dict[str, str]:
        return {
            "access_token": rig.tokens[ALICE]["access_token"],  # ours: allowed
            "note": secrets.token_urlsafe(16),
        }

    scanner = BodyScanner(rig.scanner.forbidden)
    client = RecordingClient(leaky, scanner)

    assert client.get("/safe").status_code == 200
    scanner.assert_clean()
    for what in planted:
        assert client.get(f"/leak/{what}").status_code == 200
    assert scanner.leaks == [f"GET /leak/{what}" for what in planted]
    with pytest.raises(AssertionError, match="held a secret"):
        scanner.assert_clean()
    # The suite's own scanner saw none of this.
    rig.scanner.assert_clean()


# Secrets at rest


def raw(value: Any) -> bytes:
    if isinstance(value, (bytes, memoryview)):
        return bytes(value)
    return str(value).encode()


def test_session_tokens_are_stored_only_as_hashes(rig: Rig) -> None:
    tokens = [
        rig.tokens[name][key]
        for name in (ALICE, BOB)
        for key in ("access_token", "refresh_token")
    ]

    rows = rig.auth.rows("sessions")

    assert len(rows) == 2
    for row in rows:
        stored = b"\x00".join(raw(value) for value in row.values())
        for token in tokens:
            assert token.encode() not in stored
    # Control: the same tokens are accepted, so they are what the hashes hash.
    assert rig.client.get("/v1/me", headers=rig.headers(ALICE)).status_code == 200


def test_provider_tokens_are_stored_encrypted(rig: Rig) -> None:
    if rig.db_url is None:
        pytest.skip("the in-memory repository does not encrypt")
    known = provider_secrets()

    rows = rig.api.raw_rows()

    assert len(rows) == 6
    for row in rows:
        stored = b"\x00".join(raw(value) for value in row)
        for secret in known:
            assert secret.encode() not in stored
    # Control: the tokens are there, and work (decrypted by the service).
    record = rig.api.record(ALICE, "trello")
    assert record is not None and record.tokens is not None
    assert record.tokens.access_token in known
    assert rig.api.focus_day(ALICE).status_code == 200


# Rate limits


def limiter(rig: Rig) -> RateLimiter:
    found: RateLimiter = rig.app.state.rate_limiter
    return found


def set_limit(rig: Rig, scope: Scope, value: int) -> None:
    current = limiter(rig).limits.per_minute
    limiter(rig).limits = RateLimits(per_minute={**current, scope: value})
    # A new window: nothing sent while the rig set up counts.
    rig.clock.advance(minutes=1)


def assert_rate_limited(response: Any) -> None:
    assert response.status_code == 429, response.text
    assert 1 <= int(response.headers["retry-after"]) <= 60


def test_the_per_user_limit_returns_429_with_retry_after(rig: Rig) -> None:
    set_limit(rig, Scope.API, 3)
    headers = rig.headers(ALICE)
    before = rig.snapshot(ALICE)

    for _ in range(3):
        assert rig.client.get("/v1/me", headers=headers).status_code == 200
    over = rig.client.get("/v1/me", headers=headers)

    assert_rate_limited(over)
    assert over.json()["error"]["code"] == "rate_limited"
    assert rig.snapshot(ALICE) == before
    # The limit is per user: B, in the same minute, is served.
    assert rig.client.get("/v1/me", headers=rig.headers(BOB)).status_code == 200
    # And A is served again in the next window.
    rig.clock.advance(minutes=1)
    assert rig.client.get("/v1/me", headers=headers).status_code == 200


def test_a_write_denied_by_the_limit_changes_nothing(rig: Rig) -> None:
    # Proposals count as writes: two proposals use up the limit of 2, so
    # confirming the first is over it.
    set_limit(rig, Scope.WRITE, 2)
    first = rig.api.focus_day(ALICE)
    assert first.status_code == 200, first.text
    second = rig.api.focus_day(ALICE, day="2026-12-02")
    assert second.status_code == 200, second.text
    before = rig.snapshot(ALICE)
    bob_before = rig.snapshot(BOB)

    over = rig.api.focus_day(
        ALICE,
        confirm=True,
        approved_plan=first.json()["plan"],
        approval_id=first.json()["approval_id"],
    )

    assert_rate_limited(over)
    assert rig.snapshot(ALICE) == before  # nothing booked, no plan saved
    assert rig.snapshot(BOB) == bob_before
    assert not any(
        provider == "google_calendar" and data["data"]
        for provider, data in before.calls.items()
    )
    # The control: in the next window the same confirm books the day.
    rig.clock.advance(minutes=1)
    ok = rig.api.focus_day(
        ALICE,
        confirm=True,
        approved_plan=first.json()["plan"],
        approval_id=first.json()["approval_id"],
    )
    assert ok.status_code == 200, ok.text
    assert rig.snapshot(ALICE) != before
    assert rig.snapshot(BOB) == bob_before


def test_sign_in_attempts_are_limited_per_ip_and_store_nothing(rig: Rig) -> None:
    set_limit(rig, Scope.AUTH, 2)
    for _ in range(2):
        assert rig.auth.start(rig.auth.tui()).status_code == 302
    pending = len(rig.auth.rows("auth_requests"))
    sessions = rig.sessions_and_connections()

    over = rig.auth.start(rig.auth.tui())

    assert_rate_limited(over)
    assert "location" not in over.headers
    assert len(rig.auth.rows("auth_requests")) == pending
    assert rig.sessions_and_connections() == sessions
    # The control: the next window starts a sign-in again.
    rig.clock.advance(minutes=1)
    assert rig.auth.start(rig.auth.tui()).status_code == 302


def test_refresh_attempts_are_limited_per_session_and_do_not_rotate(rig: Rig) -> None:
    set_limit(rig, Scope.REFRESH, 1)
    body = rig.tokens[ALICE]
    refreshed = rig.auth.refresh(body["refresh_token"])
    assert refreshed.status_code == 200

    over = rig.auth.refresh(refreshed.json()["refresh_token"])

    assert_rate_limited(over)
    # Denied, so not used: the same refresh token works in the next window.
    rig.clock.advance(minutes=1)
    assert rig.auth.refresh(refreshed.json()["refresh_token"]).status_code == 200
