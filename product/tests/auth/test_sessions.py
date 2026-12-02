"""Credential lifecycle: bearer checks, refresh rotation and reuse
detection, session lifetimes, and sign-out."""

from datetime import timedelta

import pytest

from tests.auth.conftest import Auth

UNAUTHENTICATED = {"error": {"code": "unauthenticated", "message": "Sign in again."}}


def assert_unauthenticated(response: object) -> None:
    assert response.status_code == 401  # type: ignore[attr-defined]
    assert response.json() == UNAUTHENTICATED  # type: ignore[attr-defined]
    assert response.headers["www-authenticate"] == "Bearer"  # type: ignore[attr-defined]


# GET /v1/me and the current_user dependency


@pytest.mark.parametrize(
    "authorization",
    [
        None,
        "Basic dXNlcjpwYXNz",
        "Bearer",
        "Bearer not-a-token",
        "Bearer fd_at_short",
        "Bearer fd_rt_" + "a" * 43,
        "Bearer fd_at_" + "a" * 43,  # well-formed, unknown
    ],
    ids=["none", "basic", "empty", "malformed", "short", "refresh", "unknown"],
)
def test_me_rejects_missing_or_bad_credentials(
    auth: Auth, authorization: str | None
) -> None:
    auth.sign_in()  # a valid session exists; these headers do not name it
    headers = {} if authorization is None else {"Authorization": authorization}

    assert_unauthenticated(auth.client.get("/v1/me", headers=headers))


def test_me_rejects_an_expired_access_token(auth: Auth) -> None:
    body = auth.sign_in()
    auth.clock.advance(minutes=59, seconds=59)
    assert auth.me(body["access_token"]).status_code == 200

    auth.clock.advance(seconds=1)

    assert_unauthenticated(auth.me(body["access_token"]))


def test_me_rejects_a_revoked_session(auth: Auth) -> None:
    body = auth.sign_in()
    assert auth.post("/auth/logout", body["access_token"]).status_code == 204

    assert_unauthenticated(auth.me(body["access_token"]))


@pytest.mark.parametrize("end", ["expiry", "revocation"])
def test_agent_controls_reject_ended_sessions(auth: Auth, end: str) -> None:
    token = auth.sign_in()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    path = "/v1/agent-controls"
    assert auth.client.get(path, headers=headers).status_code == 200
    if end == "expiry":
        auth.clock.advance(hours=1)
    else:
        assert auth.post("/auth/logout", token).status_code == 204
    assert_unauthenticated(auth.client.get(path, headers=headers))


def test_last_used_at_is_updated_at_most_once_a_minute(auth: Auth) -> None:
    body = auth.sign_in()
    created = auth.rows("sessions")[0]["last_used_at"]

    auth.clock.advance(seconds=30)
    auth.me(body["access_token"])
    assert auth.rows("sessions")[0]["last_used_at"] == created

    auth.clock.advance(seconds=31)
    auth.me(body["access_token"])
    assert auth.rows("sessions")[0]["last_used_at"] == auth.clock.now


# POST /auth/refresh


def test_refresh_rotates_tokens(auth: Auth) -> None:
    first = auth.sign_in()
    auth.clock.advance(minutes=10)

    response = auth.refresh(first["refresh_token"])

    assert response.status_code == 200
    second = response.json()
    assert second["user"] == first["user"]
    assert second["access_token"] != first["access_token"]
    assert second["refresh_token"] != first["refresh_token"]
    assert auth.me(second["access_token"]).status_code == 200
    # The old access token keeps working until it expires...
    assert auth.me(first["access_token"]).status_code == 200
    auth.clock.advance(minutes=50)
    assert_unauthenticated(auth.me(first["access_token"]))
    assert auth.me(second["access_token"]).status_code == 200


def test_replaying_a_rotated_refresh_token_revokes_the_session(auth: Auth) -> None:
    first = auth.sign_in()
    second = auth.refresh(first["refresh_token"]).json()

    assert_unauthenticated(auth.refresh(first["refresh_token"]))

    assert_unauthenticated(auth.me(second["access_token"]))
    assert_unauthenticated(auth.refresh(second["refresh_token"]))
    assert_unauthenticated(auth.me(first["access_token"]))


def test_refresh_fails_after_30_days_without_use(auth: Auth) -> None:
    body = auth.sign_in()
    auth.clock.advance(days=30)

    assert_unauthenticated(auth.refresh(body["refresh_token"]))


def test_refresh_within_30_days_slides_the_window(auth: Auth) -> None:
    body = auth.sign_in()
    for _ in range(3):
        auth.clock.advance(days=29)
        response = auth.refresh(body["refresh_token"])
        assert response.status_code == 200
        body = response.json()


def test_refresh_fails_after_90_days_in_total(auth: Auth) -> None:
    body = auth.sign_in()
    for _ in range(4):
        auth.clock.advance(days=20)
        body = auth.refresh(body["refresh_token"]).json()
    # 80 days in: the refresh window is capped at the 90-day limit.
    assert body["refresh_expires_in"] == int(timedelta(days=10).total_seconds())

    auth.clock.advance(days=10)

    assert_unauthenticated(auth.refresh(body["refresh_token"]))


def test_refresh_rejects_a_malformed_or_unknown_token(auth: Auth) -> None:
    assert_unauthenticated(auth.refresh("fd_rt_short"))
    assert_unauthenticated(auth.refresh("fd_rt_" + "b" * 43))


# Sign-out


def test_logout_revokes_this_session_only(auth: Auth) -> None:
    this = auth.sign_in()
    other = auth.sign_in()  # same user, another device

    assert auth.post("/auth/logout", this["access_token"]).status_code == 204

    assert_unauthenticated(auth.me(this["access_token"]))
    assert_unauthenticated(auth.refresh(this["refresh_token"]))
    assert auth.me(other["access_token"]).status_code == 200
    # Idempotent.
    assert auth.post("/auth/logout", this["access_token"]).status_code == 204


def test_logout_all_revokes_every_session_of_this_user_only(auth: Auth) -> None:
    alice_one = auth.sign_in(sub="user_alice")
    alice_two = auth.sign_in(sub="user_alice")
    bob = auth.sign_in(sub="user_bob", email="bob@example.com")

    assert auth.post("/auth/logout-all", alice_one["access_token"]).status_code == 204

    for session in (alice_one, alice_two):
        assert_unauthenticated(auth.me(session["access_token"]))
        assert_unauthenticated(auth.refresh(session["refresh_token"]))
    assert auth.me(bob["access_token"]).status_code == 200
    # Not idempotent: the token that signed out everywhere is now revoked.
    assert_unauthenticated(auth.post("/auth/logout-all", alice_one["access_token"]))


def test_logout_all_needs_a_valid_session(auth: Auth) -> None:
    """A revoked or expired token cannot sign its owner out everywhere."""
    revoked = auth.sign_in(sub="user_alice")
    expiring = auth.sign_in(sub="user_alice")
    other = auth.sign_in(sub="user_alice")  # the owner's device in use
    assert auth.post("/auth/logout", revoked["access_token"]).status_code == 204

    assert_unauthenticated(auth.post("/auth/logout-all", revoked["access_token"]))

    auth.clock.advance(hours=1)  # every access token above is now expired
    assert_unauthenticated(auth.post("/auth/logout-all", expiring["access_token"]))

    # Neither attempt signed anyone out: the owner's device still refreshes.
    assert auth.refresh(other["refresh_token"]).status_code == 200
    assert auth.refresh(expiring["refresh_token"]).status_code == 200


@pytest.mark.parametrize("path", ["/auth/logout", "/auth/logout-all"])
def test_logout_needs_a_known_bearer_token(auth: Auth, path: str) -> None:
    body = auth.sign_in()

    assert_unauthenticated(auth.client.post(path))
    assert_unauthenticated(auth.post(path, "fd_at_" + "c" * 43))
    assert auth.me(body["access_token"]).status_code == 200


# Cleanup of ended sessions and spent login codes (on each sign-in)


def session_ids(auth: Auth) -> set[object]:
    return {row["id"] for row in auth.rows("sessions")}


def assert_codes_only_guard_kept_sessions(auth: Auth) -> None:
    """Every login code left is the one that created a session still kept."""
    codes = auth.rows("login_codes")
    assert {row["session_id"] for row in codes} == session_ids(auth)
    assert len(codes) == len(session_ids(auth))


def test_a_sign_in_deletes_sessions_revoked_over_a_week_ago(auth: Auth) -> None:
    signed_out = auth.sign_in()
    live = auth.sign_in()
    assert auth.post("/auth/logout", signed_out["access_token"]).status_code == 204
    before = session_ids(auth)

    auth.clock.advance(days=6)
    auth.sign_in()
    # Still kept, so signing out of it again still succeeds.
    assert before <= session_ids(auth)
    assert auth.post("/auth/logout", signed_out["access_token"]).status_code == 204

    auth.clock.advance(days=1, seconds=1)
    newest = auth.sign_in()

    assert len(session_ids(auth)) == 3  # live, the one 6 days ago and newest
    assert auth.refresh(live["refresh_token"]).status_code == 200
    assert auth.me(newest["access_token"]).status_code == 200
    assert_codes_only_guard_kept_sessions(auth)
    # Gone, so its token is now unknown.
    assert_unauthenticated(auth.post("/auth/logout", signed_out["access_token"]))


def test_a_sign_in_deletes_sessions_expired_over_a_week_ago(auth: Auth) -> None:
    auth.sign_in()  # never refreshed: its refresh token expires after 30 days
    auth.clock.advance(days=30 + 7, seconds=-1)
    auth.sign_in()
    assert len(session_ids(auth)) == 2  # expired less than a week ago: kept

    auth.clock.advance(seconds=1)
    auth.sign_in()

    assert len(session_ids(auth)) == 2  # the two recent ones
    assert_codes_only_guard_kept_sessions(auth)


def test_a_spent_login_code_of_a_kept_session_still_revokes_it(auth: Auth) -> None:
    """Cleanup keeps a live session's code, so reusing it is still caught."""
    tui = auth.tui()
    query = auth.browser_sign_in(tui, sub="user_alice", email="alice@example.com")
    first = auth.remember(auth.token(query["code"], tui.verifier, tui.redirect_uri))
    auth.clock.advance(minutes=5)  # the code has expired
    auth.sign_in()  # runs the cleanup

    assert_unauthenticated(auth.token(query["code"], tui.verifier, tui.redirect_uri))

    assert_unauthenticated(auth.me(first.json()["access_token"]))
