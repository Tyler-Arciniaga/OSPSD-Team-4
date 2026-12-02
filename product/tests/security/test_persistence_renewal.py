"""Level 4.1 Verification, "Persistence and renewal": sessions and provider
connections survive a restart, expiring provider tokens are renewed and the
replacements kept, and a revoked grant is a reconnect, not a dead end.

A restart is a new app lifespan on the same database and the same fake
providers (Postgres only: the in-memory store dies with the process).
"""

from typing import Any

import pytest

from ospsd_team4_product.connections.connector import PROVIDERS, Provider
from ospsd_team4_product.connections.service import REFRESH_MARGIN
from tests.security.conftest import ALICE, BOB, Rig

# Moves a one-hour provider access token inside the refresh margin.
INTO_MARGIN_SECONDS = 3600 - REFRESH_MARGIN.total_seconds() + 1


def work(rig: Rig, name: str) -> Any:
    """A request that needs all three connections: proposing a focus day."""
    return rig.api.focus_day(name)


def assert_works(rig: Rig, name: str) -> None:
    """The control: `name`'s session and all three connections work."""
    me = rig.client.get("/v1/me", headers=rig.headers(name))
    assert me.status_code == 200, me.text
    response = work(rig, name)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "proposed"


# Restart


def test_a_restart_keeps_the_session_and_the_connections(rig: Rig) -> None:
    if rig.db_url is None:
        pytest.skip("the in-memory store does not survive a restart")
    assert_works(rig, ALICE)
    assert_works(rig, BOB)
    exchanges = {
        provider: rig.api.connector(provider).server.calls("token")
        for provider in PROVIDERS
    }
    alice = rig.tokens[ALICE]

    rig.restart()

    assert_works(rig, ALICE)
    assert_works(rig, BOB)
    # The refresh token of the session from before the restart still works.
    assert rig.auth.refresh(alice["refresh_token"]).status_code == 200
    statuses = {
        c["provider"]: c["status"]
        for c in rig.api.connections(ALICE).json()["connections"]
    }
    assert statuses == dict.fromkeys(PROVIDERS, "connected")
    # Nobody was asked to sign in or connect again.
    for provider in PROVIDERS:
        assert rig.api.connector(provider).server.calls("token") == exchanges[provider]


def test_a_session_signed_out_before_a_restart_stays_signed_out(rig: Rig) -> None:
    if rig.db_url is None:
        pytest.skip("the in-memory store does not survive a restart")
    alice = rig.tokens[ALICE]
    assert rig.auth.post("/auth/logout", alice["access_token"]).status_code == 204

    rig.restart()

    me = rig.client.get("/v1/me", headers=rig.headers(ALICE))
    assert me.status_code == 401
    assert_works(rig, BOB)  # the control: B's session survived


# Renewal


def test_refresh_persists_replacement_tokens_for_all_three_providers(rig: Rig) -> None:
    before = {provider: rig.connection_row(ALICE, provider) for provider in PROVIDERS}
    bob_before = rig.snapshot(BOB).rows
    refreshes = {
        provider: rig.api.connector(provider).server.calls("refresh")
        for provider in PROVIDERS
    }
    rig.clock.advance(seconds=INTO_MARGIN_SECONDS)

    response = work(rig, ALICE)

    assert response.status_code == 200, response.text
    for provider in PROVIDERS:
        server = rig.api.connector(provider).server
        assert server.calls("refresh") == refreshes[provider] + 1, provider
        after = rig.connection_row(ALICE, provider)
        assert after["access_ct"] != before[provider]["access_ct"], provider
        assert after["updated_at"] > before[provider]["updated_at"], provider
    # Trello rotates its refresh token, so that one is replaced too.
    trello = rig.connection_row(ALICE, "trello")
    assert trello["refresh_ct"] != before["trello"]["refresh_ct"]
    # Only A's rows were renewed: B's tokens were not touched.
    assert rig.snapshot(BOB).rows == bob_before
    # The replacements are what the next request uses: no second refresh.
    assert work(rig, ALICE).status_code == 200
    for provider in PROVIDERS:
        server = rig.api.connector(provider).server
        assert server.calls("refresh") == refreshes[provider] + 1, provider
    # Control: B, whose tokens are also in the margin, renews on first use.
    assert work(rig, BOB).status_code == 200
    assert (
        rig.api.connector("trello").server.calls("refresh") == refreshes["trello"] + 2
    )


def test_the_renewed_tokens_survive_a_restart(rig: Rig) -> None:
    if rig.db_url is None:
        pytest.skip("the in-memory store does not survive a restart")
    rig.clock.advance(seconds=INTO_MARGIN_SECONDS)
    assert work(rig, ALICE).status_code == 200
    refreshes = {
        provider: rig.api.connector(provider).server.calls("refresh")
        for provider in PROVIDERS
    }

    rig.restart()

    assert work(rig, ALICE).status_code == 200
    for provider in PROVIDERS:
        server = rig.api.connector(provider).server
        assert server.calls("refresh") == refreshes[provider], provider


# A revoked grant


def revoke_at_provider(rig: Rig, name: str, provider: Provider) -> None:
    """The user removes the app in the provider's account settings."""
    record = rig.api.record(name, provider)
    assert record is not None and record.tokens is not None
    server = rig.api.connector(provider).server
    server.revoke(record.tokens.refresh_token or record.tokens.access_token)
    assert server.revoked(f"{name}-{provider}")


@pytest.mark.parametrize("expired", [False, True], ids=["in-use", "at-refresh"])
@pytest.mark.parametrize("provider", PROVIDERS)
def test_a_revoked_grant_needs_a_reconnect_and_then_works(
    rig: Rig, provider: Provider, expired: bool
) -> None:
    assert_works(rig, ALICE)  # the control, before the revocation
    revoke_at_provider(rig, ALICE, provider)
    if expired:  # the next request finds the access token due and refreshes
        rig.clock.advance(seconds=INTO_MARGIN_SECONDS)

    response = work(rig, ALICE)

    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "reconnect_required"
    assert error["details"] == {"provider": provider, "reason": "revoked"}
    statuses = {
        c["provider"]: c["status"]
        for c in rig.api.connections(ALICE).json()["connections"]
    }
    # A rejected refresh marks the connection. (A token rejected while in
    # use is marked by the connector's hook; the fakes reject it when they
    # build the provider, which has no hook, so only the 409 shows here.)
    if expired:
        assert statuses[provider] == "reconnect_required"
    assert {p for p, status in statuses.items() if status != "connected"} <= {provider}
    # B, on separate accounts, is unaffected.
    assert_works(rig, BOB)

    # Reconnecting is the whole fix.
    reconnected = rig.api.connect(ALICE, provider)
    assert reconnected.status_code == 200, reconnected.text
    assert_works(rig, ALICE)
