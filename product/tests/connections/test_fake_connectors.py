"""The fake connectors' in-memory OAuth servers behave like the providers
they stand in for, so tests built on them mean something (#111 part 1)."""

import secrets

import pytest

from ospsd_team4_product.connections.connector import (
    AuthorizationFailed,
    ProviderTemporarilyUnavailable,
    ReconnectRequired,
)
from ospsd_team4_product.fakes.connectors import (
    DROPBOX_SCOPES,
    TRELLO_SCOPES,
    s256,
)
from tests.connections.support import World, complete_oauth

# The fake Trello connector builds a tracker only once a list is chosen (#112).
CHOSEN_LIST = {"list_id": "L"}


def test_authorize_url_carries_state_challenge_and_required_scopes(
    world: World,
) -> None:
    connector = world.fakes.trello
    url = connector.authorize_url("the-state", "the-challenge")

    assert "state=the-state" in url
    assert "code_challenge=the-challenge" in url
    assert "code_challenge_method=S256" in url
    code, state = connector.server.approve(url, "alice")
    assert state == "the-state" and code


def test_a_code_is_usable_once(world: World) -> None:
    connector = world.fakes.trello
    verifier = secrets.token_urlsafe(32)
    code, _ = connector.server.approve(
        connector.authorize_url("s", s256(verifier)), "alice"
    )
    connector.exchange(code, verifier)

    with pytest.raises(AuthorizationFailed, match="invalid_grant"):
        connector.exchange(code, verifier)


def test_a_wrong_pkce_verifier_is_refused(world: World) -> None:
    connector = world.fakes.dropbox
    code, _ = connector.server.approve(
        connector.authorize_url("s", s256("right-verifier")), "alice"
    )

    with pytest.raises(AuthorizationFailed):
        connector.exchange(code, "wrong-verifier")
    # The failed attempt consumed the code.
    with pytest.raises(AuthorizationFailed):
        connector.exchange(code, "right-verifier")


def test_granted_scopes_are_reported(world: World) -> None:
    full = complete_oauth(world.fakes.dropbox, "alice")
    narrow = complete_oauth(
        world.fakes.dropbox, "bob", scopes=frozenset({"files.content.read"})
    )

    assert full.scopes == DROPBOX_SCOPES == world.fakes.dropbox.required_scopes
    assert not narrow.scopes >= world.fakes.dropbox.required_scopes


def test_identity_names_the_account(world: World) -> None:
    tokens = complete_oauth(world.fakes.trello, "alice")

    identity = world.fakes.trello.identity(tokens)
    assert identity == ("alice", "alice@trello.fake.test")


def test_trello_rotates_refresh_tokens_and_rejects_a_used_one(world: World) -> None:
    connector = world.fakes.trello
    first = complete_oauth(connector, "alice")
    assert first.scopes == TRELLO_SCOPES

    second = connector.refresh(first)
    assert second.refresh_token not in (None, first.refresh_token)
    assert second.access_token != first.access_token
    connector.refresh(second)

    with pytest.raises(ReconnectRequired) as raised:
        connector.refresh(first)
    assert raised.value.reason == "revoked"


def test_dropbox_refresh_tokens_do_not_rotate(world: World) -> None:
    connector = world.fakes.dropbox
    tokens = complete_oauth(connector, "alice")

    once = connector.refresh(tokens)
    twice = connector.refresh(tokens)

    assert once.refresh_token == twice.refresh_token == tokens.refresh_token
    assert once.access_token != twice.access_token


def test_google_returns_a_refresh_token_on_first_consent_only(world: World) -> None:
    connector = world.fakes.google_calendar
    first = complete_oauth(connector, "alice")
    again = complete_oauth(connector, "alice")
    other = complete_oauth(connector, "bob")

    assert first.refresh_token is not None
    assert again.refresh_token is None
    assert other.refresh_token is not None
    refreshed = connector.refresh(first)
    assert refreshed.refresh_token == first.refresh_token

    # After revoking every grant, the next consent gets one again.
    assert connector.revoke(first) and connector.revoke(again)
    assert complete_oauth(connector, "alice").refresh_token is not None


def test_revoke_ends_the_grant(world: World) -> None:
    connector = world.fakes.trello
    tokens = complete_oauth(connector, "alice")
    connector.build(tokens, CHOSEN_LIST)

    assert connector.revoke(tokens) is True

    assert connector.server.revoked("alice")
    assert connector.server.calls("revoke") == 1
    with pytest.raises(ReconnectRequired):
        connector.build(tokens, CHOSEN_LIST)
    with pytest.raises(ReconnectRequired):
        connector.refresh(tokens)


def test_a_failed_revoke_reports_false(world: World) -> None:
    connector = world.fakes.dropbox
    tokens = complete_oauth(connector, "alice")
    connector.server.fail_next("revoke", "temporarily_unavailable")

    assert connector.revoke(tokens) is False
    assert not connector.server.revoked("alice")


def test_injected_invalid_grant_on_refresh(world: World) -> None:
    connector = world.fakes.dropbox
    tokens = complete_oauth(connector, "alice")
    connector.server.fail_next("refresh", "invalid_grant")

    with pytest.raises(ReconnectRequired, match="revoked"):
        connector.refresh(tokens)
    # Only the next call was affected.
    connector.refresh(tokens)


def test_an_outage_is_retryable(world: World) -> None:
    connector = world.fakes.trello
    tokens = complete_oauth(connector, "alice")
    verifier = secrets.token_urlsafe(32)
    code, _ = connector.server.approve(
        connector.authorize_url("s", s256(verifier)), "alice"
    )
    connector.server.outage = True

    with pytest.raises(ProviderTemporarilyUnavailable):
        connector.refresh(tokens)
    with pytest.raises(ProviderTemporarilyUnavailable):
        connector.exchange(code, verifier)
    with pytest.raises(ProviderTemporarilyUnavailable):
        connector.build(tokens, CHOSEN_LIST)


def test_each_account_has_its_own_data(world: World) -> None:
    connector = world.fakes.trello
    alice = connector.build(complete_oauth(connector, "alice"), CHOSEN_LIST)
    bob = connector.build(complete_oauth(connector, "bob"), CHOSEN_LIST)
    alice_again = connector.build(complete_oauth(connector, "alice"), CHOSEN_LIST)

    card = bob.create_issue("Bob's card")

    assert card not in alice.list_issues(limit=50)
    assert alice_again is alice


def test_tokens_are_not_in_repr(world: World) -> None:
    tokens = complete_oauth(world.fakes.trello, "alice")

    assert tokens.access_token not in repr(tokens)
    assert tokens.refresh_token is not None
    assert tokens.refresh_token not in repr(tokens)
