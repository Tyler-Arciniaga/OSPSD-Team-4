"""Level 4.1 Verification, "Credential lifecycle": what a bearer token is
good for, and when it stops being good.

A missing, malformed, invalid, expired or revoked access token is a 401
`unauthenticated` with `WWW-Authenticate: Bearer`, on every kind of route,
and the refused request does nothing. A token replayed after sign-out, sign-out
everywhere or refresh-reuse detection is a 401. The control throughout is a
fresh token, which gets a 200 on the same request.
"""

from typing import Any

import pytest

from tests.helpers import provider_calls
from tests.security.conftest import ALICE, BOB, DAY, Rig

UNAUTHENTICATED = {"error": {"code": "unauthenticated", "message": "Sign in again."}}

# A read, a read through the connections service, and a write that would
# book events.
REQUESTS = {
    "me": ("GET", "/v1/me", None),
    "connections": ("GET", "/v1/connections", None),
    "focus-day": ("POST", "/v1/focus-day", {"day": DAY}),
}

BAD_HEADERS = {
    "missing": None,
    "wrong-scheme": "Basic dXNlcjpwYXNz",
    "empty": "Bearer",
    "malformed": "Bearer not-a-token",
    "too-short": "Bearer fd_at_short",
    "a-refresh-token": "Bearer fd_rt_" + "a" * 43,
    "invalid": "Bearer fd_at_" + "a" * 43,  # well-formed, never issued
}


def call(rig: Rig, request: str, authorization: str | None) -> Any:
    method, path, body = REQUESTS[request]
    headers = {} if authorization is None else {"Authorization": authorization}
    return rig.client.request(method, path, json=body, headers=headers)


def bearer(token: str) -> str:
    return f"Bearer {token}"


def assert_unauthenticated(response: Any) -> None:
    assert response.status_code == 401, response.text
    assert response.json() == UNAUTHENTICATED
    assert response.headers["www-authenticate"] == "Bearer"


def assert_accepted(rig: Rig, name: str) -> None:
    """The control: the user's current token is good for every request."""
    for request in REQUESTS:
        response = call(rig, request, bearer(rig.tokens[name]["access_token"]))
        assert response.status_code == 200, (request, response.text)


# Missing, malformed and invalid


@pytest.mark.parametrize("request_name", REQUESTS)
@pytest.mark.parametrize("header", BAD_HEADERS)
def test_a_missing_malformed_or_invalid_token_is_401_and_does_nothing(
    rig: Rig, request_name: str, header: str
) -> None:
    before_calls = provider_calls()
    before = rig.snapshot(ALICE)

    response = call(rig, request_name, BAD_HEADERS[header])

    assert_unauthenticated(response)
    assert provider_calls() == before_calls
    assert rig.snapshot(ALICE) == before


def test_control_a_fresh_token_gets_200(rig: Rig) -> None:
    assert_accepted(rig, ALICE)
    assert_accepted(rig, BOB)


# Expired


def test_an_expired_access_token_is_401_and_a_refreshed_one_is_200(rig: Rig) -> None:
    alice = rig.tokens[ALICE]
    rig.clock.advance(minutes=59, seconds=59)
    # Control: the last second before expiry.
    for request in REQUESTS:
        assert call(rig, request, bearer(alice["access_token"])).status_code == 200

    rig.clock.advance(seconds=1)

    for request in REQUESTS:
        assert_unauthenticated(call(rig, request, bearer(alice["access_token"])))
    refreshed = rig.auth.refresh(alice["refresh_token"])
    assert refreshed.status_code == 200, refreshed.text
    for request in REQUESTS:
        fresh = call(rig, request, bearer(refreshed.json()["access_token"]))
        assert fresh.status_code == 200, (request, fresh.text)


# Revoked, and replayed after sign-out


def second_device(rig: Rig) -> dict[str, Any]:
    """Another session of A (the same Clerk user signing in again)."""
    return rig.auth.sign_in(sub=f"user_{ALICE}", email=f"{ALICE}@example.com")


def test_a_revoked_session_is_401_on_every_request(rig: Rig) -> None:
    alice = rig.tokens[ALICE]
    assert rig.auth.post("/auth/logout", alice["access_token"]).status_code == 204

    for request in REQUESTS:
        assert_unauthenticated(call(rig, request, bearer(alice["access_token"])))


def test_a_token_replayed_after_sign_out_is_401(rig: Rig) -> None:
    this = rig.tokens[ALICE]
    other = second_device(rig)
    assert call(rig, "me", bearer(this["access_token"])).status_code == 200

    assert rig.auth.post("/auth/logout", this["access_token"]).status_code == 204

    assert_unauthenticated(call(rig, "me", bearer(this["access_token"])))
    assert_unauthenticated(call(rig, "focus-day", bearer(this["access_token"])))
    assert rig.auth.refresh(this["refresh_token"]).status_code == 401
    # Control: this device's sign-out left the user's other device, and B, alone.
    assert call(rig, "me", bearer(other["access_token"])).status_code == 200
    assert_accepted(rig, BOB)


def test_a_token_replayed_after_sign_out_everywhere_is_401(rig: Rig) -> None:
    this = rig.tokens[ALICE]
    other = second_device(rig)
    for session in (this, other):
        assert call(rig, "me", bearer(session["access_token"])).status_code == 200

    assert rig.auth.post("/auth/logout-all", this["access_token"]).status_code == 204

    for session in (this, other):
        assert_unauthenticated(call(rig, "me", bearer(session["access_token"])))
        assert_unauthenticated(
            call(rig, "connections", bearer(session["access_token"]))
        )
        assert rig.auth.refresh(session["refresh_token"]).status_code == 401
    # Control: B is not signed out, and A signs in again.
    assert_accepted(rig, BOB)
    again = second_device(rig)
    assert call(rig, "me", bearer(again["access_token"])).status_code == 200


def test_a_token_replayed_after_refresh_reuse_detection_is_401(rig: Rig) -> None:
    first = rig.tokens[ALICE]
    second = rig.auth.refresh(first["refresh_token"]).json()
    # Control: the rotated pair works.
    assert call(rig, "me", bearer(second["access_token"])).status_code == 200

    # The first refresh token is replayed (a thief, or a stale device): the
    # session is revoked, the new tokens included.
    assert rig.auth.refresh(first["refresh_token"]).status_code == 401

    for token in (first["access_token"], second["access_token"]):
        assert_unauthenticated(call(rig, "me", bearer(token)))
        assert_unauthenticated(call(rig, "focus-day", bearer(token)))
    assert rig.auth.refresh(second["refresh_token"]).status_code == 401
    assert_accepted(rig, BOB)
