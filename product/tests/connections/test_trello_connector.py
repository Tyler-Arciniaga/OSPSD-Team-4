"""The real Trello connector (#112), against a fake Atlassian OAuth server and
a fake Trello (trello_support.py), both behind `httpx.MockTransport`; our
Trello package's `urlopen` is routed to the same fake. No network.

Connect, refresh, list selection, per-user isolation and errors during an
operation run through the real app and the real
`/v1/connections/trello/...` routes, on both stores. Each test names the
acceptance criterion of issue #112 it covers (A1-A5 are the package's own
tests, in team-4-trello-impl/tests/test_trello_package_bearer.py).
"""

import logging
import uuid
from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from team_4_issue_tracker_trello import provider as package_provider

from ospsd_team4_product.config import ConfigError
from ospsd_team4_product.connections.connector import (
    REFRESH_TIMEOUT,
    AuthorizationFailed,
    ConnectionHooks,
    ProviderTemporarilyUnavailable,
    ReconnectRequired,
    SettingsRequired,
    TokenSet,
)
from ospsd_team4_product.connectors import trello as trello_module
from ospsd_team4_product.connectors.trello import TrelloConnector
from ospsd_team4_product.main import app
from ospsd_team4_product.ratelimit import MAX_LIMIT, RateLimits, Scope
from tests import app_support
from tests.connections.api import Api
from tests.connections.trello_support import (
    MARKER,
    REDIRECT_URI,
    FakeTrello,
    s256,
)

DAY = "2026-12-01"
CHOOSE = "Choose a Trello list"


@pytest.fixture
def world(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> Iterator[FakeTrello]:
    """A fake Trello, chosen as TRELLO_CONNECTOR for the app the `api` fixture
    starts (so request `world` before `api`), with our package's `urlopen`
    routed to it. At the end, no log record holds any secret it issued or
    was sent, or any text it answered with."""
    caplog.set_level(logging.DEBUG)
    fake = FakeTrello()
    fake.account("alice")
    app_support.use_trello(fake.connector)
    monkeypatch.setattr(package_provider, "urlopen", fake.urlopen)
    fake.board(
        "board-a", "Alice's board", {"alice"}, {"list-a1": "To do", "list-a2": "Doing"}
    )
    fake.board("board-b", "Bob's board", {"bob"}, {"list-b1": "To do"})
    fake.board("board-s", "Shared board", {"alice", "bob"}, {"list-s": "Shared"})
    for list_id, names in {
        "list-a1": ["Alice one", "Alice two"],
        "list-a2": ["Alice doing"],
        "list-b1": ["Bob one", "Bob two", "Bob three"],
        "list-s": ["Shared one"],
    }.items():
        for name in names:
            fake.card(list_id, name)
    yield fake
    for record in caplog.records:
        text = record.getMessage() + (record.exc_text or "")
        if record.name == "httpx" and "http://testserver" in text:
            continue
        for secret in {*fake.secrets, MARKER}:
            assert secret not in text, f"{record.name} logged a secret"


class Tr:
    """The running app with the real Trello connector, and the users."""

    def __init__(self, api: Api, world: FakeTrello) -> None:
        self.api = api
        self.world = world
        world.clock = api.clock

    def user(self, name: str, *, choose: str | None = None) -> None:
        """Sign `name` in and connect the calendar and Dropbox (the in-memory
        fakes) and Trello (the real connector, as account `name`); with
        `choose`, pick that list too."""
        self.api.sign_in(name)
        for provider in ("google_calendar", "dropbox"):
            assert self.api.connect(name, provider).status_code == 200
        response = self.connect(name)
        assert response.status_code == 200, response.text
        if choose is not None:
            chosen = self.choose(name, choose)
            assert chosen.status_code == 200, chosen.text

    def connect(self, name: str, account_id: str | None = None, **approval: Any) -> Any:
        """The Trello connect flow over HTTP; the callback's response."""
        started = self.api.start(name, "trello")
        assert started.status_code == 200, started.text
        code, state = self.world.approve(
            started.json()["authorize_url"], account_id or name, **approval
        )
        return self.api.callback("trello", code=code, state=state)

    def lists(self, name: str | None) -> Any:
        return self.api.client.get(
            "/v1/connections/trello/lists", headers=self.api.headers(name)
        )

    def choose(self, name: str | None, list_id: object) -> Any:
        return self.api.choose_list(name, list_id)  # type: ignore[arg-type]

    def advance(self, name: str, **delta: float) -> None:
        """Move time on, then sign `name` in again: sessions last an hour."""
        self.api.clock.advance(**delta)
        self.api.sign_in(name)

    def tokens(self, name: str) -> TokenSet:
        record = self.api.record(name, "trello")
        assert record is not None and record.tokens is not None
        return record.tokens

    def status(self, name: str) -> str:
        response = self.api.connections(name)
        assert response.status_code == 200, response.text
        rows = {row["provider"]: row for row in response.json()["connections"]}
        return str(rows["trello"]["status"])

    def settings(self, name: str) -> dict[str, object]:
        record = self.api.record(name, "trello")
        assert record is not None
        return dict(record.settings)

    def planned(self, response: Any) -> set[str]:
        """The issue IDs a focus-day proposal planned or left unscheduled."""
        assert response.status_code == 200, response.text
        plan = response.json()["plan"]
        return {b["issue_id"] for b in plan["blocks"]} | {
            u["issue_id"] for u in plan["unscheduled"]
        }

    def card_ids(self, list_id: str) -> set[str]:
        return {card.id for card in self.world.trello_list(list_id).cards}


@pytest.fixture
def tr(world: FakeTrello, api: Api) -> Tr:
    return Tr(api, world)


def exchange(world: FakeTrello, account_id: str = "alice") -> TokenSet:
    """Tokens for a connected account, as the connector issued them."""
    verifier = "a-pkce-verifier-0123456789-0123456789-0123456789"
    url = world.connector.authorize_url("a-state-value", s256(verifier))
    code, _ = world.approve(url, account_id)
    return world.connector.exchange(code, verifier)


def clean(world: FakeTrello, *texts: object) -> None:
    for text in texts:
        for secret in {*world.secrets, MARKER}:
            assert secret not in str(text)


# C1-C3: connect


def test_c1_the_authorize_url_has_exactly_two_scopes_pkce_and_consent(
    world: FakeTrello,
) -> None:
    """C1"""
    url = world.connector.authorize_url("the-state", "the-challenge")

    parts = urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == trello_module.AUTHORIZE_URL
    query = parse_qs(parts.query, keep_blank_values=True)
    assert {key: value[0] for key, value in query.items()} == {
        "client_id": world.client_id,
        "scope": "read:board:trello write:board:trello offline_access",
        "redirect_uri": REDIRECT_URI,
        "state": "the-state",
        "response_type": "code",
        "prompt": "consent",
        "code_challenge": "the-challenge",
        "code_challenge_method": "S256",
    }
    assert "audience" not in query
    assert "read:member:trello" not in url


def test_c1_the_started_connect_url_carries_the_flows_state_and_a_challenge(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """C1: through the app, the flow supplies a real state and S256 challenge."""
    api.sign_in("alice")

    url = api.start("alice", "trello").json()["authorize_url"]

    query = parse_qs(urlsplit(url).query)
    assert len(query["state"][0]) >= 32
    assert len(query["code_challenge"][0]) == 43
    assert query["code_challenge_method"] == ["S256"]


def test_c2_the_exchange_sends_the_code_verifier(world: FakeTrello) -> None:
    """C2: the verifier goes in the JSON body; a wrong one is refused."""
    verifier = "a-pkce-verifier-0123456789-0123456789-0123456789"
    url = world.connector.authorize_url("a-state-value", s256(verifier))
    code, _ = world.approve(url, "alice")

    tokens = world.connector.exchange(code, verifier)

    sent = world.token_requests[-1]
    assert sent["code_verifier"] == verifier
    assert sent["grant_type"] == "authorization_code"
    assert sent["redirect_uri"] == REDIRECT_URI
    assert tokens.scopes == {
        "read:board:trello",
        "write:board:trello",
        "offline_access",
    }
    other, _ = world.approve(url, "alice")
    with pytest.raises(AuthorizationFailed) as raised:
        world.connector.exchange(other, "not-the-verifier")
    assert raised.value.error == "invalid_grant"
    clean(world, raised.value)


def test_c2_a_callback_without_the_board_scope_stores_nothing(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """C2"""
    api.sign_in("alice")

    response = tr.connect("alice", scopes=frozenset({"offline_access"}))

    assert response.status_code == 400
    assert api.record("alice", "trello") is None
    assert tr.status("alice") == "not_connected"
    # The unusable grant is revoked, best effort.
    assert len(world.revoked) == 1
    clean(world, response.text)


def test_c3_the_account_id_and_label_come_from_members_me(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """C3"""
    tr.user("alice")

    record = api.record("alice", "trello")

    assert record is not None and record.status == "active"
    assert record.external_account_id == "alice"
    assert record.account_label == "@user-alice"
    assert record.scopes == {
        "read:board:trello",
        "write:board:trello",
        "offline_access",
    }
    assert record.settings == {}
    me = world.calls_of("me")
    assert me and me[0].path == "/1/members/me"
    assert me[0].token == record.tokens.access_token if record.tokens else False
    assert api.connections("alice").json()["connections"][0]["account_label"] == (
        "@user-alice"
    )


def test_c3_a_rejected_identity_stores_nothing_and_says_connecting_failed(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """Spike (f): if `members/me` is refused (401 or 403) at connect time,
    nothing is stored and the page says the connect failed."""
    api.sign_in("alice")
    world.fail_api["me"] = 403

    response = tr.connect("alice")

    assert response.status_code == 400
    assert "Connecting failed" in response.text
    assert api.record("alice", "trello") is None
    assert len(world.revoked) == 1
    clean(world, response.text)


def test_c3_an_unavailable_identity_is_a_503_page(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    api.sign_in("alice")
    world.fail_api["me"] = 503

    response = tr.connect("alice")

    assert response.status_code == 503
    assert api.record("alice", "trello") is None
    clean(world, response.text)


@pytest.mark.parametrize(
    ("status", "error"),
    [(400, "invalid_grant"), (401, "invalid_client"), (403, "unauthorized_client")],
)
def test_a_refused_code_stores_nothing_and_names_no_provider_text(
    world: FakeTrello, api: Api, tr: Tr, status: int, error: str
) -> None:
    api.sign_in("alice")
    started = api.start("alice", "trello")
    code, state = world.approve(started.json()["authorize_url"], "alice")
    world.token_failure = (status, error)

    response = api.callback("trello", code=code, state=state)

    assert response.status_code == 400
    assert api.record("alice", "trello") is None
    clean(world, response.text)


def test_x7_an_unavailable_token_endpoint_at_connect_is_a_503(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    api.sign_in("alice")
    started = api.start("alice", "trello")
    code, state = world.approve(started.json()["authorize_url"], "alice")
    world.token_failure = (503, "temporarily_unavailable")

    response = api.callback("trello", code=code, state=state)

    assert response.status_code == 503
    assert api.record("alice", "trello") is None


# X6, X10: configuration and constants


@pytest.mark.parametrize(
    "missing", ["TRELLO_CLIENT_ID", "TRELLO_CLIENT_SECRET", "PUBLIC_BASE_URL"]
)
def test_x6_a_missing_variable_stops_startup_naming_it_and_no_value(
    missing: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in app_support.FAKES.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(
        "TRELLO_CONNECTOR", "ospsd_team4_product.connectors.trello:TrelloConnector"
    )
    monkeypatch.setenv("TRELLO_CLIENT_ID", "the-client-id-value")
    monkeypatch.setenv("TRELLO_CLIENT_SECRET", "the-client-secret-value")
    monkeypatch.delenv(missing)

    with pytest.raises(ConfigError) as raised, TestClient(app):
        pass

    assert missing in str(raised.value)
    assert "the-client-id-value" not in str(raised.value)
    assert "the-client-secret-value" not in str(raised.value)


def test_x6_a_blank_variable_counts_as_missing() -> None:
    with pytest.raises(ConfigError, match="TRELLO_CLIENT_ID"):
        TrelloConnector(
            environ={
                "TRELLO_CLIENT_ID": "  ",
                "TRELLO_CLIENT_SECRET": "s",
                "PUBLIC_BASE_URL": "https://x.example",
            }
        )


@pytest.mark.parametrize(
    "base", ["https://focus-day.example", "https://focus-day.example/"]
)
def test_x6_the_redirect_uri_is_the_public_base_url_and_the_callback_path_and_repr_hides_secrets(
    base: str,
) -> None:
    connector = TrelloConnector(
        environ={
            "TRELLO_CLIENT_ID": "the-client-id",
            "TRELLO_CLIENT_SECRET": "the-client-secret",
            "PUBLIC_BASE_URL": base,
        }
    )

    url = connector.authorize_url("s", "c")

    assert parse_qs(urlsplit(url).query)["redirect_uri"] == [REDIRECT_URI]
    assert "the-client-secret" not in repr(connector)
    assert "the-client-id" not in repr(connector)


def test_x7_the_default_http_client_uses_the_refresh_timeout() -> None:
    connector = TrelloConnector(
        client_id="i", client_secret="s", redirect_uri="https://x/"
    )

    timeout = connector._http.timeout
    expected = REFRESH_TIMEOUT.total_seconds()
    assert (timeout.connect, timeout.read, timeout.write, timeout.pool) == (
        expected,
    ) * 4


def test_x10_every_url_is_one_named_constant() -> None:
    """The live spike changes a URL by editing one line: every `https://`
    in the connector is the value of an upper-case constant."""
    source = trello_module.__file__
    with open(source, encoding="utf-8") as handle:
        lines = [line for line in handle if "https://" in line]
    literal = [
        line.strip()
        for line in lines
        if "https://" in line.split("#")[0]
        and not line.lstrip().startswith(('"""', "#"))
    ]
    assert literal
    for line in literal:
        name = line.split("=")[0].strip()
        assert name.isupper(), line
    constants = {
        trello_module.AUTHORIZE_URL,
        trello_module.TOKEN_URL,
        trello_module.REVOKE_URL,
        trello_module.REVOKE_URL_FOR_USER,
        trello_module.API_BASE,
    }
    assert all(url.startswith("https://") for url in constants)
    assert trello_module.SCOPES == (
        "read:board:trello",
        "write:board:trello",
        "offline_access",
    )


# C4, C5, X7: refresh


@pytest.mark.parametrize("clock_left", [119, 120])
def test_c4_two_refreshes_use_two_different_refresh_tokens_and_the_old_one_is_refused(
    world: FakeTrello, api: Api, tr: Tr, clock_left: int
) -> None:
    """C4"""
    tr.user("alice", choose="list-a1")
    first = tr.tokens("alice")

    tr.advance("alice", seconds=3600 - clock_left)
    assert api.focus_day("alice").status_code == 200
    second = tr.tokens("alice")
    tr.advance("alice", seconds=3600 - clock_left)
    assert api.focus_day("alice").status_code == 200
    third = tr.tokens("alice")

    assert world.refresh_tokens_seen == [first.refresh_token, second.refresh_token]
    assert len({first.refresh_token, second.refresh_token, third.refresh_token}) == 3
    assert third.refresh_token == world.grant_of("alice").refresh_token  # type: ignore[union-attr]
    assert {first.access_token, second.access_token, third.access_token} == {
        first.access_token,
        second.access_token,
        third.access_token,
    }
    assert third.access_expires_at == api.clock.now + timedelta(hours=1)
    # The fake refuses the old tokens, as the real service does.
    assert first.refresh_token in world.used_refresh_tokens
    assert second.refresh_token in world.used_refresh_tokens
    with pytest.raises(ReconnectRequired):
        world.connector.refresh(first)


def test_c4_a_token_outside_the_margin_is_not_refreshed(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    tr.user("alice", choose="list-a1")
    before = tr.tokens("alice")
    tr.advance("alice", seconds=3600 - 300)

    assert api.focus_day("alice").status_code == 200

    assert world.refresh_tokens_seen == []
    assert tr.tokens("alice") == before


def test_c4_the_refresh_keeps_the_rotated_token_even_when_the_scope_is_unreported(
    world: FakeTrello,
) -> None:
    tokens = exchange(world)

    refreshed = world.connector.refresh(tokens)

    assert refreshed.refresh_token != tokens.refresh_token
    assert refreshed.access_token != tokens.access_token
    assert refreshed.scopes == tokens.scopes
    assert world.token_requests[-1]["grant_type"] == "refresh_token"
    assert world.token_requests[-1]["refresh_token"] == tokens.refresh_token


@pytest.mark.parametrize(
    ("status", "oauth_error"), [(400, "invalid_grant"), (403, "unauthorized_client")]
)
def test_c5_a_refused_refresh_marks_the_connection_for_reconnect(
    world: FakeTrello, api: Api, tr: Tr, status: int, oauth_error: str
) -> None:
    """C5. 403 `unauthorized_client` is what the live service answers for a
    used refresh token (spike (h))."""
    tr.user("alice", choose="list-a1")
    tr.advance("alice", hours=1)
    world.token_failure = (status, oauth_error)

    response = api.focus_day("alice")

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "reconnect_required"
    assert error["details"] == {"provider": "trello", "reason": "revoked"}
    record = api.record("alice", "trello")
    assert record is not None and record.status == "reconnect_required"
    assert record.tokens is None
    assert tr.status("alice") == "reconnect_required"
    clean(world, response.text)


def test_c5_a_reused_refresh_token_means_reconnect(world: FakeTrello) -> None:
    """C5: the old token of a rotation is refused (live: 403
    `unauthorized_client`), which is ReconnectRequired("revoked")."""
    tokens = exchange(world)
    world.connector.refresh(tokens)

    with pytest.raises(ReconnectRequired) as raised:
        world.connector.refresh(tokens)

    assert raised.value.details == {"provider": "trello", "reason": "revoked"}


def test_c5_no_refresh_token_means_reconnect_expired(world: FakeTrello) -> None:
    tokens = exchange(world)
    bare = TokenSet(tokens.access_token, None, tokens.access_expires_at, tokens.scopes)

    with pytest.raises(ReconnectRequired, match="expired"):
        world.connector.refresh(bare)


def test_x7_a_timeout_on_refresh_is_temporary_and_changes_nothing(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """X7"""
    tr.user("alice", choose="list-a1")
    before = api.record("alice", "trello")
    tr.advance("alice", hours=1)
    world.token_timeout = True

    response = api.focus_day("alice")

    assert response.status_code == 502
    error = response.json()["error"]
    assert error["code"] == "provider_error" and error["retryable"] is True
    assert api.record("alice", "trello") == before
    assert tr.status("alice") == "connected"
    clean(world, response.text)


@pytest.mark.parametrize("status", [500, 503])
def test_x7_a_server_error_on_refresh_is_temporary_and_changes_nothing(
    world: FakeTrello, api: Api, tr: Tr, status: int
) -> None:
    """X7"""
    tr.user("alice", choose="list-a1")
    before = api.record("alice", "trello")
    tr.advance("alice", hours=1)
    world.token_failure = (status, "temporarily_unavailable")

    response = api.focus_day("alice")

    assert response.status_code == 502
    assert response.json()["error"]["retryable"] is True
    assert api.record("alice", "trello") == before
    # And the next try, with Trello back, refreshes with the same old token.
    world.token_failure = None
    assert api.focus_day("alice").status_code == 200
    assert world.refresh_tokens_seen[-1] == before.tokens.refresh_token  # type: ignore[union-attr]


def test_x7_the_connector_raises_temporary_for_a_timeout_and_a_5xx(
    world: FakeTrello,
) -> None:
    tokens = exchange(world)
    world.token_timeout = True
    with pytest.raises(ProviderTemporarilyUnavailable):
        world.connector.refresh(tokens)
    with pytest.raises(ProviderTemporarilyUnavailable):
        world.connector.exchange("code", "verifier")
    world.token_timeout = False
    world.token_failure = (502, "bad_gateway")
    with pytest.raises(ProviderTemporarilyUnavailable):
        world.connector.refresh(tokens)
    # The old token was not consumed by any of it.
    world.token_failure = None
    assert world.connector.refresh(tokens).refresh_token != tokens.refresh_token


# C6: revoke


def test_c6_revoke_deletes_the_token(world: FakeTrello) -> None:
    """C6"""
    tokens = exchange(world)

    assert world.connector.revoke(tokens) is True

    call = world.calls_of("tokens")[-1]
    assert call.method == "DELETE"
    assert call.path == f"/1/tokens/{tokens.access_token}"
    assert call.token == tokens.access_token
    assert world.grant_of("alice") is None


def test_c6_a_failed_revoke_returns_false(world: FakeTrello) -> None:
    """C6"""
    tokens = exchange(world)
    world.fail_api["tokens"] = 400

    assert world.connector.revoke(tokens) is False
    assert world.grant_of("alice") is not None


def test_c6_disconnecting_deletes_the_row_then_revokes(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """C6"""
    tr.user("alice", choose="list-a1")
    token = tr.tokens("alice").access_token

    response = api.delete("alice", "trello")

    assert response.status_code == 200
    assert response.json() == {"revoked_at_provider": True}
    assert api.record("alice", "trello") is None
    assert world.calls_of("tokens")[-1].path == f"/1/tokens/{token}"
    assert world.grant_of("alice") is None


def test_c6_a_failed_revoke_still_deletes_and_shows_a_url_with_the_username(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """C6"""
    tr.user("alice", choose="list-a1")
    world.fail_api["tokens"] = 404

    response = api.delete("alice", "trello")

    assert response.status_code == 200
    body = response.json()
    assert body["revoked_at_provider"] is False
    assert body["revoke_url"] == "https://trello.com/u/user-alice/account"
    assert api.record("alice", "trello") is None
    clean(world, response.text)


def test_c6_a_username_in_the_revoke_url_is_escaped(world: FakeTrello) -> None:
    assert world.connector.revoke_url_for("@a/b?c") == (
        "https://trello.com/u/a%2Fb%3Fc/account"
    )
    assert world.connector.revoke_url == "https://trello.com/my/account"


# L: list selection and isolation


def test_l1_alice_lists_her_boards_picks_a_list_and_focus_day_plans_its_cards(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """L1 (control)"""
    tr.user("alice")

    listed = tr.lists("alice")

    assert listed.status_code == 200, listed.text
    assert listed.json() == [
        {
            "board_id": "board-a",
            "board_name": "Alice's board",
            "lists": [
                {"list_id": "list-a1", "list_name": "To do"},
                {"list_id": "list-a2", "list_name": "Doing"},
            ],
        },
        {
            "board_id": "board-s",
            "board_name": "Shared board",
            "lists": [{"list_id": "list-s", "list_name": "Shared"}],
        },
    ]
    chosen = tr.choose("alice", "list-a1")
    assert chosen.status_code == 200, chosen.text
    assert chosen.json()["settings"] == {"list_id": "list-a1"}
    assert tr.settings("alice") == {"list_id": "list-a1"}
    # The lists were read with Alice's own token, and only the read scope.
    token = tr.tokens("alice").access_token
    assert {c.token for c in world.calls_of("boards") + world.calls_of("lists")} == {
        token
    }

    proposal = api.focus_day("alice")

    assert tr.planned(proposal) == tr.card_ids("list-a1")
    assert len(tr.planned(proposal)) == 2
    booked = api.book("alice")
    assert booked.status_code == 200, booked.text
    assert set(booked.json()["created"]) == tr.card_ids("list-a1")
    assert {c.token for c in world.calls_of("cards")} == {token}
    clean(world, listed.text, chosen.text, booked.text)


def test_l2_a_list_visible_only_to_bob_is_404_and_changes_nothing(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """L2"""
    tr.user("alice", choose="list-a1")
    tr.user("bob")
    assert "list-b1" in {
        item["list_id"] for board in tr.lists("bob").json() for item in board["lists"]
    }
    before = api.record("alice", "trello")

    response = tr.choose("alice", "list-b1")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    assert api.record("alice", "trello") == before
    assert tr.settings("alice") == {"list_id": "list-a1"}
    # Nor does a list that does not exist at all say anything different.
    nothing = tr.choose("alice", "list-nowhere")
    assert nothing.status_code == 404
    assert nothing.json() == response.json()
    assert api.record("alice", "trello") == before
    # Bob's own is accepted for Bob, and Alice's stays hers.
    assert tr.choose("bob", "list-b1").status_code == 200
    assert tr.settings("alice") == {"list_id": "list-a1"}
    clean(world, response.text)


def test_l3_focus_day_with_no_list_is_412_on_list_id_and_calls_nothing(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """L3"""
    tr.user("alice")
    calendar = api.connector("google_calendar")
    storage = api.connector("dropbox")
    introspected = (
        calendar.server.calls("introspect"),
        storage.server.calls("introspect"),
    )
    trello_calls = len(world.calls)

    response = api.focus_day("alice")

    assert response.status_code == 412
    body = response.json()
    assert body["status"] == "failed"
    assert body["failed_step"] == "validate"
    assert body["error"]["code"] == "precondition_failed"
    assert body["error"]["message"] == CHOOSE
    assert body["error"]["details"] == [{"field": "list_id", "message": CHOOSE}]
    assert body["error"]["retryable"] is False
    assert body["error"]["may_have_applied"] is False
    assert body["created"] == {}
    # No calendar or storage provider was built or called, nor Trello.
    assert (
        calendar.server.calls("introspect"),
        storage.server.calls("introspect"),
    ) == introspected
    assert app_support.account("google_calendar", "alice-google_calendar").events == {}
    assert app_support.account("dropbox", "alice-dropbox").files == {}
    assert len(world.calls) == trello_calls


def test_x4_issue_status_and_progress_with_no_list_are_412_on_list_id(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """X4"""
    tr.user("alice")
    trello_calls = len(world.calls)

    status = api.issue_status("alice")
    progress = api.client.post(
        "/v1/progress",
        json={
            "day": DAY,
            "reports": [{"issue_id": "x", "remaining_percent": 0}],
        },
        headers=api.headers("alice"),
    )

    assert status.status_code == 412
    assert status.json()["failed_step"] == "find_issue"
    assert progress.status_code == 412
    assert progress.json()["failed_step"] == "validate"
    for response in (status, progress):
        error = response.json()["error"]
        assert error["code"] == "precondition_failed"
        assert error["details"] == [{"field": "list_id", "message": CHOOSE}]
    assert len(world.calls) == trello_calls


def test_l4_two_users_on_the_same_list_see_the_same_cards(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """L4"""
    tr.user("alice", choose="list-s")
    tr.user("bob", choose="list-s")

    alice, bob = api.focus_day("alice"), api.focus_day("bob")

    assert tr.planned(alice) == tr.planned(bob) == tr.card_ids("list-s")


def test_l4_two_users_on_different_lists_see_only_their_own_cards(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """L4"""
    tr.user("alice", choose="list-a1")
    tr.user("bob", choose="list-b1")

    alice, bob = api.focus_day("alice"), api.focus_day("bob")

    assert tr.planned(alice) == tr.card_ids("list-a1")
    assert tr.planned(bob) == tr.card_ids("list-b1")
    assert not tr.planned(alice) & tr.planned(bob)
    # Each read used its own user's token.
    by_list = {c.path: c.token for c in world.calls_of("cards")}
    assert by_list["/1/lists/list-a1/cards"] == tr.tokens("alice").access_token
    assert by_list["/1/lists/list-b1/cards"] == tr.tokens("bob").access_token


def test_l4_a_list_the_user_can_no_longer_see_fails_without_leaking(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """Alice was removed from the board after choosing: Trello answers 404 for
    the list, which is a provider failure, not a card of Bob's."""
    tr.user("alice", choose="list-a1")
    world.boards["board-a"].members.discard("alice")

    response = api.focus_day("alice")

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "provider_error"
    clean(world, response.text)


# X2, X3: the routes


@pytest.mark.parametrize("method", ["get", "put"])
def test_x2_without_a_session_the_list_routes_are_401(
    api: Api, tr: Tr, method: str
) -> None:
    """X2"""
    if method == "get":
        response = tr.lists(None)
    else:
        response = tr.choose(None, "list-a1")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"


@pytest.mark.parametrize("method", ["get", "put"])
def test_x2_without_a_trello_connection_the_list_routes_are_409_not_connected(
    world: FakeTrello, api: Api, tr: Tr, method: str
) -> None:
    """X2"""
    api.sign_in("alice")

    response = tr.lists("alice") if method == "get" else tr.choose("alice", "list-a1")

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "reconnect_required"
    assert error["details"] == {"provider": "trello", "reason": "not_connected"}
    assert world.calls == []


def test_x2_a_trello_401_on_lists_marks_the_connection_and_is_409(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """X2"""
    tr.user("alice")
    world.fail_api["boards"] = 401

    response = tr.lists("alice")

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "reconnect_required"
    assert error["details"] == {"provider": "trello", "reason": "revoked"}
    assert tr.status("alice") == "reconnect_required"
    # The next call fails fast, without calling Trello.
    calls = len(world.calls)
    again = tr.lists("alice")
    assert again.status_code == 409 and len(world.calls) == calls
    clean(world, response.text, again.text)


def test_x2_a_401_on_lists_does_not_mark_a_connection_made_meanwhile(
    world: FakeTrello,
    api: Api,
    tr: Tr,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The old grant's 401 acts on the connection it was read from only."""
    tr.user("alice")
    original = TrelloConnector.boards

    def reconnect_then_reject(self: TrelloConnector, tokens: Any) -> Any:
        assert tr.connect("alice").status_code == 200  # a new connection
        return original(self, tokens)  # the old token: rejected

    monkeypatch.setattr(TrelloConnector, "boards", reconnect_then_reject)
    world.fail_api["boards"] = 401

    response = tr.lists("alice")

    assert response.status_code == 409
    assert tr.status("alice") == "connected"


def test_x2_a_trello_401_on_settings_marks_the_connection_and_is_409(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    tr.user("alice")
    world.fail_api["lists"] = 401

    response = tr.choose("alice", "list-a1")

    assert response.status_code == 409
    assert tr.status("alice") == "reconnect_required"
    assert tr.settings("alice") == {}


@pytest.mark.parametrize("status", [429, 500, 503])
def test_x2_a_busy_or_failing_trello_is_a_retryable_502_and_changes_nothing(
    world: FakeTrello, api: Api, tr: Tr, status: int
) -> None:
    tr.user("alice", choose="list-a1")
    world.fail_api["boards"] = status

    for response in (tr.lists("alice"), tr.choose("alice", "list-a2")):
        assert response.status_code == 502
        error = response.json()["error"]
        assert error["code"] == "provider_error" and error["retryable"] is True
        clean(world, response.text)

    assert tr.status("alice") == "connected"
    assert tr.settings("alice") == {"list_id": "list-a1"}


def test_x1_a_403_on_lists_is_access_denied_and_does_not_mark_the_connection(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """X1"""
    tr.user("alice")
    world.fail_api["boards"] = 403

    response = tr.lists("alice")

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "access_denied"
    assert tr.status("alice") == "connected"
    clean(world, response.text)


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"list_id": ""},
        {"list_id": 5},
        {"list_id": None},
        {"list_id": "list-a1", "board_id": "board-a"},
        {"list_id": ["list-a1"]},
        {"list_id": "x" * 65},
    ],
)
def test_x3_a_malformed_or_extra_field_body_is_422(
    world: FakeTrello, api: Api, tr: Tr, body: dict[str, Any]
) -> None:
    """X3"""
    tr.user("alice", choose="list-a2")

    response = api.client.put(
        "/v1/connections/trello/settings", json=body, headers=api.headers("alice")
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_input"
    assert tr.settings("alice") == {"list_id": "list-a2"}


def test_x3_a_body_that_is_not_json_is_422(world: FakeTrello, api: Api, tr: Tr) -> None:
    tr.user("alice")

    response = api.client.put(
        "/v1/connections/trello/settings",
        content=b"not json",
        headers={**api.headers("alice"), "content-type": "application/json"},
    )

    assert response.status_code == 422
    assert tr.settings("alice") == {}


def test_x3_a_list_of_the_callers_own_boards_is_accepted_and_listed_in_connections(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """X3"""
    tr.user("alice")

    response = tr.choose("alice", "list-s")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["provider"] == "trello" and body["status"] == "connected"
    assert body["account_label"] == "@user-alice"
    assert body["settings"] == {"list_id": "list-s"}
    assert "tokens" not in body and "access_token" not in response.text
    row = api.connections("alice").json()["connections"][0]
    assert row["provider"] == "trello"
    assert row["settings"] == {"list_id": "list-s"}
    # Changing the list again replaces it.
    assert tr.choose("alice", "list-a2").json()["settings"] == {"list_id": "list-a2"}
    assert tr.settings("alice") == {"list_id": "list-a2"}


def test_changing_the_list_keeps_the_saved_plans(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    tr.user("alice", choose="list-a1")
    assert api.book("alice").status_code == 200
    store = api.app.state.store
    owner = api.user_id("alice")
    assert store.get_plan(owner, date.fromisoformat(DAY)) is not None

    assert tr.choose("alice", "list-a2").status_code == 200

    assert store.get_plan(owner, date.fromisoformat(DAY)) is not None


# X5: reconnecting


def test_x5_reconnecting_the_same_account_keeps_the_list(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """X5"""
    tr.user("alice", choose="list-a2")
    first = api.record("alice", "trello")

    response = tr.connect("alice")

    assert response.status_code == 200
    again = api.record("alice", "trello")
    assert first is not None and again is not None and again.id != first.id
    assert again.settings == {"list_id": "list-a2"}
    assert api.focus_day("alice").status_code == 200


def test_x5_connecting_a_different_account_clears_the_list(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """X5"""
    world.account("alice-other")
    world.board("board-o", "Other", {"alice-other"}, {"list-o": "Other list"})
    tr.user("alice", choose="list-a2")
    old_token = tr.tokens("alice").access_token

    response = tr.connect("alice", "alice-other")

    assert response.status_code == 200
    record = api.record("alice", "trello")
    assert record is not None and record.external_account_id == "alice-other"
    assert record.settings == {}
    # The old account's grant is revoked, best effort, and plans need a list.
    assert world.calls_of("tokens")[-1].path == f"/1/tokens/{old_token}"
    assert api.focus_day("alice").status_code == 412
    assert tr.choose("alice", "list-o").status_code == 200
    assert api.focus_day("alice").status_code == 200


# E1, X1: errors during an operation


def test_e1_a_401_during_list_issues_is_409_reconnect_and_marks_the_connection(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """E1"""
    tr.user("alice", choose="list-a1")
    world.fail_api["cards"] = 401

    response = api.focus_day("alice")

    assert response.status_code == 409
    body = response.json()
    assert body["status"] == "failed"
    assert body["failed_step"] == "list_issues"
    assert body["error"]["code"] == "reconnect_required"
    assert body["error"]["details"] == {"provider": "trello", "reason": "revoked"}
    assert body["error"]["retryable"] is False
    assert body["error"]["may_have_applied"] is False
    record = api.record("alice", "trello")
    assert record is not None and record.status == "reconnect_required"
    assert record.tokens is None
    assert tr.status("alice") == "reconnect_required"
    clean(world, response.text)
    # The next request fails fast at its first step, with no Trello call.
    calls = len(world.calls)
    after = api.focus_day("alice")
    assert after.status_code == 409 and after.json()["failed_step"] == "validate"
    assert len(world.calls) == calls


def test_e1_a_reconnect_repairs_it_and_keeps_the_list(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    tr.user("alice", choose="list-a1")
    world.fail_api["cards"] = 401
    assert api.focus_day("alice").status_code == 409
    world.fail_api.clear()

    assert tr.connect("alice").status_code == 200

    assert tr.settings("alice") == {"list_id": "list-a1"}
    assert api.focus_day("alice").status_code == 200


def test_e1_a_401_during_issue_status_is_409_at_find_issue(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    tr.user("alice", choose="list-a1")
    world.fail_api["cards"] = 401

    response = api.issue_status("alice")

    assert response.status_code == 409
    assert response.json()["failed_step"] == "find_issue"
    assert tr.status("alice") == "reconnect_required"


def test_e1_a_429_is_a_retryable_provider_error_and_does_not_mark_the_connection(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """E1"""
    tr.user("alice", choose="list-a1")
    world.fail_api["cards"] = 429

    response = api.focus_day("alice")

    assert response.status_code == 502
    body = response.json()
    assert body["failed_step"] == "list_issues"
    assert body["error"]["code"] == "provider_error"
    assert body["error"]["retryable"] is True
    assert tr.status("alice") == "connected"
    clean(world, response.text)


def test_x1_a_403_during_list_issues_is_access_denied_and_does_not_mark_the_connection(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """X1"""
    tr.user("alice", choose="list-a1")
    world.fail_api["cards"] = 403

    response = api.focus_day("alice")

    assert response.status_code == 403
    body = response.json()
    assert body["failed_step"] == "list_issues"
    assert body["error"]["code"] == "access_denied"
    assert tr.status("alice") == "connected"
    record = api.record("alice", "trello")
    assert record is not None and record.tokens is not None
    clean(world, response.text)


def test_x1_the_connector_does_not_turn_a_403_into_a_reconnect(
    world: FakeTrello,
) -> None:
    tokens = exchange(world)
    tracker = world.connector.build(tokens, {"list_id": "list-a1"})
    world.fail_api["cards"] = 403
    with pytest.raises(Exception) as raised:
        tracker.list_issues(limit=5)
    assert not isinstance(raised.value, ReconnectRequired)
    assert getattr(raised.value, "cause", None) == "provider_status=403"
    world.fail_api["cards"] = 401
    with pytest.raises(ReconnectRequired):
        tracker.list_issues(limit=5)


def test_deleting_a_card_needs_the_write_scope(world: FakeTrello) -> None:
    """Live: a card delete with only `read:board:trello` was a 403, so the
    connector asks for `write:board:trello` too."""
    verifier = "a-pkce-verifier-0123456789-0123456789-0123456789"
    url = world.connector.authorize_url("a-state-value", s256(verifier))
    code, _ = world.approve(
        url, "alice", scopes=frozenset({"read:board:trello", "offline_access"})
    )
    read_only = world.connector.build(
        world.connector.exchange(code, verifier), {"list_id": "list-a1"}
    )
    card = read_only.list_issues(limit=5)[0]

    with pytest.raises(Exception) as raised:
        read_only.delete_issue(card.id)
    assert not isinstance(raised.value, ReconnectRequired)
    assert getattr(raised.value, "cause", None) == "provider_status=403"

    full = world.connector.build(exchange(world), {"list_id": "list-a1"})
    full.delete_issue(card.id)
    assert card.id not in {issue.id for issue in full.list_issues(limit=5)}


def test_a_missing_list_is_settings_required_before_any_call(
    world: FakeTrello,
) -> None:
    tokens = exchange(world)
    calls = len(world.calls)

    for settings in ({}, {"list_id": ""}, {"list_id": 7}, {"other": "x"}):
        with pytest.raises(SettingsRequired) as raised:
            world.connector.build(tokens, settings)
        assert raised.value.field == "list_id"
        assert raised.value.message == CHOOSE

    assert len(world.calls) == calls


def test_a_401_during_a_call_reports_the_rejected_grant_once(
    world: FakeTrello,
) -> None:
    tokens = exchange(world)
    rejected: list[str] = []
    hooks = ConnectionHooks(
        save_tokens=lambda _: None, grant_rejected=lambda: rejected.append("x")
    )
    tracker = world.connector.build(tokens, {"list_id": "list-a1"}, hooks)
    assert len(tracker.list_issues(limit=5)) == 2
    assert rejected == []

    world.fail_api["cards"] = 401
    with pytest.raises(ReconnectRequired):
        tracker.list_issues(limit=5)

    assert rejected == ["x"]


def test_a_failing_grant_rejected_hook_never_replaces_the_reconnect(
    world: FakeTrello,
) -> None:
    def fail() -> None:
        raise RuntimeError

    tokens = exchange(world)
    hooks = ConnectionHooks(save_tokens=lambda _: None, grant_rejected=fail)
    tracker = world.connector.build(tokens, {"list_id": "list-a1"}, hooks)
    world.fail_api["cards"] = 401

    with pytest.raises(ReconnectRequired):
        tracker.list_issues(limit=5)


# E2: nothing from Trello reaches a response or a log


def test_e2_no_trello_text_or_token_reaches_any_response_or_log(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """E2: every failing flow, every response body scanned (the `world`
    fixture scans the logs at the end of the test)."""
    # Dozens of writes from one user in a minute: lift #117's write limit,
    # which is not what this test checks.
    limiter = api.app.state.rate_limiter
    limiter.limits = RateLimits({**limiter.limits.per_minute, Scope.WRITE: MAX_LIMIT})
    tr.user("alice", choose="list-a1")
    bodies: list[str] = []

    def record(response: httpx.Response) -> None:
        bodies.append(response.text)

    for kind, statuses in {
        "cards": (401, 403, 404, 429, 500, 503),
        "boards": (401, 403, 429, 500),
        "lists": (401, 403, 404, 429),
    }.items():
        for status in statuses:
            if tr.status("alice") != "connected":
                assert tr.connect("alice").status_code == 200
            world.fail_api = {kind: status}
            record(api.focus_day("alice"))
            record(api.issue_status("alice"))
            record(tr.lists("alice"))
            record(tr.choose("alice", "list-a2"))
            record(api.connections("alice"))
    world.fail_api = {"me": 403}
    record(tr.connect("alice"))
    world.fail_api = {"tokens": 500}
    record(api.delete("alice", "trello"))
    world.fail_api = {}
    record(api.connections("alice"))

    assert len(bodies) > 60
    for text in bodies:
        clean(world, text)
    clean(world, tr.tokens("alice") if tr.status("alice") == "connected" else "")


def test_e2_a_valid_run_returns_no_token_either(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    tr.user("alice", choose="list-a1")
    token = tr.tokens("alice")

    responses = [
        api.focus_day("alice"),
        api.book("alice"),
        tr.lists("alice"),
        api.connections("alice"),
    ]

    for response in responses:
        assert token.access_token not in response.text
        assert token.refresh_token and token.refresh_token not in response.text
        assert world.client_secret not in response.text


def test_settings_are_saved_only_for_the_connection_that_was_read(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """A reconnect between reading the lists and saving the choice (a new
    connection ID) must not receive the old connection's choice."""
    tr.user("alice", choose="list-a1")
    user_id = api.user_id("alice")

    stale = api.service.update_settings(
        user_id, "trello", uuid.uuid4(), {"list_id": "list-a2"}
    )

    assert stale is None
    assert tr.settings("alice") == {"list_id": "list-a1"}
    current = api.record("alice", "trello")
    assert current is not None
    updated = api.service.update_settings(
        user_id, "trello", current.id, {"list_id": "list-a2"}
    )
    assert updated is not None and dict(updated.settings) == {"list_id": "list-a2"}


def test_the_tracker_cannot_use_a_key_or_token_for_anything(
    world: FakeTrello, api: Api, tr: Tr
) -> None:
    """A1/A5 through the app: every Trello request carries a bearer token and
    no `key`/`token` query parameter (the fake asserts it), and none uses the
    key and token API host."""
    tr.user("alice", choose="list-a1")

    assert api.book("alice").status_code == 200

    assert world.calls
    assert all(call.token is not None for call in world.calls)
    assert all(call.path.startswith("/1/") for call in world.calls)
