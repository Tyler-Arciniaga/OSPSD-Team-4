"""Level 4.1 Verification, "Sign-in integrity": the sign-in and connect round
trips cannot be forged, replayed or confused.

A mismatched sign-in `state`, a mismatched connect `state`, a reused login
code, a reused provider code (the fake provider rejects it, and nothing is
stored) and a bad ID token each fail, and after each the tests assert that no
session row and no connection row was created. Each failure has a control:
the same round trip done properly succeeds and creates its row.

C ("carol") is a third user, so the counts below move only for her.
"""

import secrets
from typing import Any

import pytest

from tests.auth.test_sign_in import ID_TOKEN_PROBLEMS
from tests.security.conftest import Rig

CAROL = "carol"


def counts(rig: Rig) -> tuple[int, int, int]:
    """Users, sessions and connections stored, for everyone."""
    sessions, connections = rig.sessions_and_connections()
    return len(rig.auth.rows("users")), sessions, connections


def started_sign_in(rig: Rig) -> tuple[Any, str, str]:
    """The TUI starts a sign-in and carol approves at Clerk: (the TUI's
    values, Clerk's code, the `state` Clerk returns)."""
    tui = rig.auth.tui()
    started = rig.auth.start(tui)
    assert started.status_code == 302, started.text
    rig.auth.secrets.add("carol@example.com")
    code, state = rig.auth.clerk.approve(
        started.headers["location"], sub="user_carol", email="carol@example.com"
    )
    return tui, code, state


# Sign-in `state`


def test_control_a_matching_state_signs_in_and_creates_the_session(rig: Rig) -> None:
    before = counts(rig)
    tui, code, state = started_sign_in(rig)

    back = rig.auth.callback(code=code, state=state)
    assert back.status_code == 302, back.text
    query = back.headers["location"].split("?", 1)[1]
    login_code = dict(pair.split("=") for pair in query.split("&"))["code"]
    rig.auth.secrets.add(login_code)
    response = rig.auth.remember(
        rig.auth.token(login_code, tui.verifier, tui.redirect_uri)
    )

    assert response.status_code == 200, response.text
    users, sessions, connections = counts(rig)
    assert (users, sessions, connections) == (
        before[0] + 1,
        before[1] + 1,
        before[2],
    )
    assert rig.auth.me(response.json()["access_token"]).status_code == 200


def test_a_mismatched_sign_in_state_creates_no_session_and_no_connection(
    rig: Rig,
) -> None:
    _, code, _ = started_sign_in(rig)
    before = counts(rig)
    tokens_requested = rig.auth.clerk.token_requests

    for state in (secrets.token_urlsafe(32), ""):
        response = rig.auth.callback(code=code, state=state)

        assert response.status_code == 400
        assert "location" not in response.headers
    # Not even Clerk was asked to exchange the code.
    assert rig.auth.clerk.token_requests == tokens_requested
    assert counts(rig) == before


def test_another_sign_ins_state_creates_no_session_either(rig: Rig) -> None:
    """Clerk's code with the `state` of a different pending sign-in."""
    _, code, _ = started_sign_in(rig)
    _, _, other_state = started_sign_in(rig)
    before = counts(rig)

    response = rig.auth.callback(code=code, state=other_state)

    assert response.status_code == 400
    assert counts(rig) == before


# Login code


def test_a_reused_login_code_creates_no_second_session(rig: Rig) -> None:
    tui = rig.auth.tui()
    query = rig.auth.browser_sign_in(
        tui, sub="user_carol", email="carol@example.com", name=CAROL
    )
    first = rig.auth.remember(
        rig.auth.token(query["code"], tui.verifier, tui.redirect_uri)
    )
    # Control: the first use works.
    assert first.status_code == 200
    assert rig.auth.me(first.json()["access_token"]).status_code == 200
    after_first = counts(rig)

    second = rig.auth.remember(
        rig.auth.token(query["code"], tui.verifier, tui.redirect_uri)
    )

    assert second.status_code == 401
    assert second.json()["error"]["code"] == "unauthenticated"
    assert counts(rig) == after_first  # no new session, no connection
    # The reuse revokes the session the code made (a code seen twice is
    # a stolen one).
    assert rig.auth.me(first.json()["access_token"]).status_code == 401


# Connect `state`


def start_connect(
    rig: Rig, name: str, provider: str, account_id: str
) -> tuple[str, str]:
    """`name` starts connecting `provider` and consents as `account_id`:
    the `(code, state)` the provider redirects back with."""
    started = rig.api.start(name, provider)
    assert started.status_code == 200, started.text
    return rig.api.approve(provider, started.json()["authorize_url"], account_id)  # type: ignore[arg-type]


@pytest.fixture
def carol(rig: Rig) -> Rig:
    rig.sign_in(CAROL, connect=False)
    return rig


def test_control_a_matching_connect_state_creates_the_connection(carol: Rig) -> None:
    before = counts(carol)
    code, state = start_connect(carol, CAROL, "trello", "carol-trello")

    response = carol.api.callback("trello", code=code, state=state)

    assert response.status_code == 200, response.text
    assert counts(carol) == (before[0], before[1], before[2] + 1)
    record = carol.api.record(CAROL, "trello")
    assert record is not None and record.external_account_id == "carol-trello"


def test_a_mismatched_connect_state_creates_no_connection(carol: Rig) -> None:
    code, _ = start_connect(carol, CAROL, "trello", "carol-trello")
    before = counts(carol)
    exchanged = carol.api.connector("trello").server.calls("token")

    for state in (secrets.token_urlsafe(32), ""):
        response = carol.api.callback("trello", code=code, state=state)

        assert response.status_code == 400
    assert counts(carol) == before
    assert carol.api.record(CAROL, "trello") is None
    # The provider was never asked to exchange the code.
    assert carol.api.connector("trello").server.calls("token") == exchanged


def test_another_providers_connect_state_creates_no_connection(carol: Rig) -> None:
    code, _ = start_connect(carol, CAROL, "trello", "carol-trello")
    _, dropbox_state = start_connect(carol, CAROL, "dropbox", "carol-dropbox")
    before = counts(carol)

    response = carol.api.callback("trello", code=code, state=dropbox_state)

    assert response.status_code == 400
    assert counts(carol) == before


def test_a_connect_state_is_usable_once(carol: Rig) -> None:
    code, state = start_connect(carol, CAROL, "trello", "carol-trello")
    assert carol.api.callback("trello", code=code, state=state).status_code == 200
    after_first = counts(carol)

    again = carol.api.callback("trello", code=code, state=state)

    assert again.status_code == 400
    assert counts(carol) == after_first


# Provider code


def test_a_reused_provider_code_is_rejected_by_the_provider_and_stores_nothing(
    carol: Rig,
) -> None:
    code, state = start_connect(carol, CAROL, "dropbox", "carol-dropbox")
    assert carol.api.callback("dropbox", code=code, state=state).status_code == 200
    # Carol disconnects, then starts again: a new `state`, and the old code.
    assert carol.api.delete(CAROL, "dropbox").status_code == 200
    started = carol.api.start(CAROL, "dropbox")
    assert started.status_code == 200
    server = carol.api.connector("dropbox").server
    before = counts(carol)
    exchanges = server.calls("token")
    new_state = started.json()["authorize_url"].split("state=")[1].split("&")[0]

    response = carol.api.callback("dropbox", code=code, state=new_state)

    assert response.status_code == 400
    assert server.calls("token") == exchanges + 1  # asked, and refused
    assert counts(carol) == before
    assert carol.api.record(CAROL, "dropbox") is None
    # Control: a fresh code for the same state is accepted. (The state of the
    # failed callback was consumed, so start again.)
    new_code, newer_state = start_connect(carol, CAROL, "dropbox", "carol-dropbox")
    assert (
        carol.api.callback("dropbox", code=new_code, state=newer_state).status_code
        == 200
    )
    assert counts(carol) == (before[0], before[1], before[2] + 1)


# ID token

BAD_ID_TOKENS = [
    "bad_signature",
    "alg_none",
    "wrong_iss",
    "wrong_aud",
    "expired",
    "nonce_mismatch",
    "email_not_verified",
    "unknown_kid",
]


@pytest.mark.parametrize("problem", BAD_ID_TOKENS)
def test_a_bad_id_token_creates_no_user_session_or_connection(
    rig: Rig, problem: str
) -> None:
    before = counts(rig)
    codes = len(rig.auth.rows("login_codes"))
    rig.auth.clerk.id_token = ID_TOKEN_PROBLEMS[problem]
    _, code, state = started_sign_in(rig)

    response = rig.auth.callback(code=code, state=state)

    assert response.status_code == 400
    assert "location" not in response.headers
    assert counts(rig) == before
    assert len(rig.auth.rows("login_codes")) == codes  # no code for the TUI
    # Control: the same sign-in with a valid ID token works.
    rig.auth.clerk.id_token = None
    rig.sign_in(CAROL, connect=False)
    assert counts(rig) == (before[0] + 1, before[1] + 1, before[2])
