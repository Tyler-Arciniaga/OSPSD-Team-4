"""Sign-in through the fake Clerk: the happy path and sign-in integrity.

The happy path is the valid control for every negative test: each negative
test changes one thing from it.
"""

import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest

from tests.auth.conftest import Auth
from tests.auth.fake_clerk import new_key


@pytest.mark.parametrize(
    ("result", "message"),
    [
        ("signed_in", "Signed in, you can close this tab"),
        ("cancelled", "Sign-in cancelled."),
        ("failed", "Sign-in failed."),
        ("unrecognized-input", "Go back to focus-day to check your sign-in."),
        ("", "Go back to focus-day to check your sign-in."),
    ],
)
def test_done_page_can_be_reloaded(auth: Auth, result: str, message: str) -> None:
    params = {"result": result} if result else {}
    for _ in range(2):
        response = auth.client.get("/auth/done", params=params)
        assert response.status_code == 200
        assert message in response.text
        assert "unrecognized-input" not in response.text
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["referrer-policy"] == "no-referrer"


# Happy path


def test_full_flow_returns_tokens_and_me_returns_the_same_user(auth: Auth) -> None:
    body = auth.sign_in()

    assert body["access_token"].startswith("fd_at_")
    assert len(body["access_token"]) == len("fd_at_") + 43
    assert body["refresh_token"].startswith("fd_rt_")
    assert len(body["refresh_token"]) == len("fd_rt_") + 43
    assert body["access_expires_in"] == 3600
    assert body["refresh_expires_in"] == 30 * 24 * 3600
    assert body["user"]["display_name"] == "Test User"

    me = auth.me(body["access_token"])
    assert me.status_code == 200
    # #110 adds `created_at` and `connections` (tests/auth/test_account.py).
    assert me.json() | body["user"] == me.json()


def test_signing_in_twice_with_the_same_sub_is_one_user_two_sessions(
    auth: Auth,
) -> None:
    first = auth.sign_in(sub="user_alice")
    second = auth.sign_in(sub="user_alice")

    assert first["user"]["id"] == second["user"]["id"]
    assert len(auth.rows("users")) == 1
    assert len(auth.rows("sessions")) == 2
    assert auth.me(first["access_token"]).status_code == 200
    assert auth.me(second["access_token"]).status_code == 200


def test_same_email_different_sub_are_different_users(auth: Auth) -> None:
    first = auth.sign_in(sub="user_one", email="shared@example.com")
    second = auth.sign_in(sub="user_two", email="shared@example.com")

    assert first["user"]["id"] != second["user"]["id"]
    assert len(auth.rows("users")) == 2


def test_display_name_falls_back_to_the_email_local_part(auth: Auth) -> None:
    tui = auth.tui()
    query = auth.browser_sign_in(tui, sub="user_x", email="bo.b@example.com", name=None)
    body = auth.remember(auth.token(query["code"], tui.verifier, tui.redirect_uri))

    assert body.json()["user"]["display_name"] == "bo.b"


def test_an_unknown_kid_refetches_the_jwks_once(auth: Auth) -> None:
    auth.sign_in()
    assert auth.clerk.jwks_requests == 1
    auth.sign_in()
    assert auth.clerk.jwks_requests == 1  # cached

    auth.clerk.rotate_key()
    auth.sign_in()
    assert auth.clerk.jwks_requests == 2


# /auth/start validation


@pytest.mark.parametrize(
    "overrides",
    [
        {"redirect_uri": "https://127.0.0.1:5000/callback"},
        {"redirect_uri": "http://localhost:5000/callback"},
        {"redirect_uri": "http://evil.example:5000/callback"},
        {"redirect_uri": "http://127.0.0.1:5000/other"},
        {"redirect_uri": "http://127.0.0.1:5000/callback/extra"},
        {"redirect_uri": "http://127.0.0.1:80/callback"},
        {"redirect_uri": "http://127.0.0.1:65536/callback"},
        {"redirect_uri": "http://127.0.0.1/callback"},
        {"redirect_uri": None},
        {"code_challenge_method": None},
        {"code_challenge_method": "plain"},
        {"code_challenge": "too-short"},
        {"code_challenge": "!" * 43},
        {"code_challenge": None},
        {"state": None},
        {"state": "short"},
        {"state": "x" * 129},
    ],
    ids=lambda overrides: ",".join(f"{k}={v}" for k, v in overrides.items()),
)
def test_start_rejects_bad_requests_without_redirecting(
    auth: Auth, overrides: dict[str, str | None]
) -> None:
    response = auth.start(auth.tui(), **overrides)

    assert response.status_code == 400
    assert "location" not in response.headers
    assert response.headers["content-type"].startswith("text/html")
    assert auth.rows("auth_requests") == []


def test_start_redirects_to_clerk_with_its_own_state_and_pkce(auth: Auth) -> None:
    tui = auth.tui()
    response = auth.start(tui)

    assert response.status_code == 302
    query = {
        k: v[0]
        for k, v in parse_qs(urlsplit(response.headers["location"]).query).items()
    }
    # This service's own values, not the TUI's.
    assert query["state"] != tui.state
    assert query["code_challenge"] != tui.start_query()["code_challenge"]
    assert len(query["nonce"]) >= 32
    auth.secrets.update({query["state"], query["nonce"]})


# /auth/callback


def nothing_created(auth: Auth) -> None:
    counts = auth.counts()
    assert counts["users"] == counts["login_codes"] == counts["sessions"] == 0


def test_callback_with_an_unknown_state_is_rejected(auth: Auth) -> None:
    response = auth.callback(code="whatever", state="unknown-state-value")

    assert response.status_code == 400
    assert "This sign-in link has expired" in response.text
    nothing_created(auth)


def test_callback_with_an_expired_state_is_rejected(auth: Auth) -> None:
    started = auth.start(auth.tui())
    code, state = auth.clerk.approve(
        started.headers["location"], sub="user_a", email="a@example.com"
    )
    auth.clock.advance(minutes=10, seconds=1)

    response = auth.callback(code=code, state=state)

    assert response.status_code == 400
    assert "This sign-in link has expired" in response.text
    assert auth.clerk.token_requests == 0
    nothing_created(auth)


def test_callback_with_a_reused_state_is_rejected(auth: Auth) -> None:
    tui = auth.tui()
    started = auth.start(tui)
    code, state = auth.clerk.approve(
        started.headers["location"], sub="user_a", email="a@example.com"
    )
    assert auth.callback(error="access_denied", state=state).status_code == 302

    response = auth.callback(code=code, state=state)

    assert response.status_code == 400
    nothing_created(auth)


def test_callback_with_clerk_error_redirects_to_the_tui(auth: Auth) -> None:
    tui = auth.tui()
    started = auth.start(tui)
    _, state = auth.clerk.approve(
        started.headers["location"], sub="user_a", email="a@example.com"
    )

    response = auth.callback(error="access_denied", state=state)

    assert response.status_code == 302
    location = urlsplit(response.headers["location"])
    assert location.netloc == f"127.0.0.1:{tui.port}"
    assert parse_qs(location.query) == {
        "error": ["access_denied"],
        "state": [tui.state],
    }
    nothing_created(auth)


def _claims(claims: dict[str, Any], **changes: Any) -> dict[str, Any]:
    return claims | changes


ID_TOKEN_PROBLEMS = {
    "bad_signature": lambda c, clerk: clerk.sign(c, key=new_key()),
    "alg_none": lambda c, clerk: jwt.encode(
        c, "", algorithm="none", headers={"kid": clerk.kid}
    ),
    "hs256": lambda c, clerk: jwt.encode(
        c,
        "a-shared-secret-of-at-least-32-bytes!",
        algorithm="HS256",
        headers={"kid": clerk.kid},
    ),
    "wrong_iss": lambda c, clerk: clerk.sign(_claims(c, iss="https://evil.example")),
    "wrong_aud": lambda c, clerk: clerk.sign(_claims(c, aud=["another-client"])),
    "expired": lambda c, clerk: clerk.sign(
        _claims(c, iat=int(time.time()) - 7200, exp=int(time.time()) - 61)
    ),
    "issued_in_the_future": lambda c, clerk: clerk.sign(
        _claims(c, iat=int(time.time()) + 600, exp=int(time.time()) + 4200)
    ),
    "nonce_mismatch": lambda c, clerk: clerk.sign(_claims(c, nonce="other-nonce")),
    "email_not_verified": lambda c, clerk: clerk.sign(_claims(c, email_verified=False)),
    "no_email_verified_claim": lambda c, clerk: clerk.sign(
        {k: v for k, v in c.items() if k != "email_verified"}
    ),
    "unknown_kid": lambda c, clerk: clerk.sign(c, kid="not-in-jwks"),
}
# The logged reason, so each case fails on its own check.
EXPECTED_REASON = {
    "bad_signature": "InvalidSignatureError",
    "alg_none": "id_token_wrong_alg",
    "hs256": "id_token_wrong_alg",
    "wrong_iss": "InvalidIssuerError",
    "wrong_aud": "InvalidAudienceError",
    "expired": "ExpiredSignatureError",
    "issued_in_the_future": "ImmatureSignatureError",
    "nonce_mismatch": "nonce_mismatch",
    "email_not_verified": "email_not_verified",
    "no_email_verified_claim": "email_not_verified",
    "unknown_kid": "id_token_unknown_kid",
}


@pytest.mark.parametrize("problem", sorted(ID_TOKEN_PROBLEMS))
def test_id_token_problems_are_rejected(
    auth: Auth, caplog: pytest.LogCaptureFixture, problem: str
) -> None:
    auth.clerk.id_token = ID_TOKEN_PROBLEMS[problem]
    tui = auth.tui()
    started = auth.start(tui)
    code, state = auth.clerk.approve(
        started.headers["location"], sub="user_a", email="a@example.com"
    )

    response = auth.callback(code=code, state=state)

    assert response.status_code == 400
    assert "location" not in response.headers
    assert EXPECTED_REASON[problem] in caplog.text
    nothing_created(auth)


def test_leeway_accepts_a_token_just_expired(auth: Auth) -> None:
    """The valid control for `expired`: within 60 seconds is accepted."""
    auth.clerk.id_token = lambda c, clerk: clerk.sign(
        _claims(c, iat=int(time.time()) - 3600, exp=int(time.time()) - 30)
    )
    auth.sign_in()


# /auth/token


@pytest.mark.parametrize("problem", ["verifier", "redirect_uri", "expired"])
def test_token_rejects_a_wrong_verifier_redirect_or_expired_code(
    auth: Auth, problem: str
) -> None:
    tui = auth.tui()
    query = auth.browser_sign_in(tui, sub="user_a", email="a@example.com")
    verifier, redirect_uri = tui.verifier, tui.redirect_uri
    if problem == "verifier":
        verifier = auth.tui().verifier
    elif problem == "redirect_uri":
        redirect_uri = f"http://127.0.0.1:{tui.port % 60000 + 1025}/callback"
    else:
        auth.clock.advance(seconds=61)

    response = auth.remember(auth.token(query["code"], verifier, redirect_uri))

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"
    assert auth.rows("sessions") == []


def test_a_login_code_used_twice_fails_and_revokes_the_first_session(
    auth: Auth,
) -> None:
    tui = auth.tui()
    query = auth.browser_sign_in(tui, sub="user_a", email="a@example.com")
    first = auth.remember(auth.token(query["code"], tui.verifier, tui.redirect_uri))
    assert first.status_code == 200
    assert auth.me(first.json()["access_token"]).status_code == 200

    second = auth.remember(auth.token(query["code"], tui.verifier, tui.redirect_uri))

    assert second.status_code == 401
    assert auth.me(first.json()["access_token"]).status_code == 401
    assert auth.refresh(first.json()["refresh_token"]).status_code == 401
    assert len(auth.rows("sessions")) == 1


def test_token_rejects_a_malformed_body(auth: Auth) -> None:
    response = auth.client.post("/auth/token", json={"code": "x"})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_input"
