"""The real Dropbox connector (#114), against a fake Dropbox OAuth server
(`httpx.MockTransport`) and a stub `dropbox.Dropbox` (dropbox_support.py).
No network.

Connect, per-user documents, refresh, errors during an operation and
disconnect run through the real app and the real
`/v1/connections/dropbox/callback` flow, on both stores. Tests marked with
`flavor` also run with Team 1's package wrapping the same client.
"""

import logging
import os
from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from ospsd_team4_product.config import ConfigError
from ospsd_team4_product.connections.connector import (
    AuthorizationFailed,
    ProviderTemporarilyUnavailable,
    ReconnectRequired,
    TokenSet,
)
from ospsd_team4_product.connectors.dropbox import (
    DropboxConnector,
    Team1DropboxConnector,
)
from ospsd_team4_product.main import app
from tests import app_support
from tests.connections.api import START, Api
from tests.connections.dropbox_support import (
    REDIRECT_URI,
    FakeDropbox,
    Instance,
    s256,
)

DAY = date(2026, 12, 1)
DOC = "/standup-2026-12-01.md"
FILES_SCOPES = frozenset({"files.content.read", "files.content.write"})
# What the authorize URL asks for: the files scopes, and the account scope
# for the connection's label.
GRANTED_SCOPES = FILES_SCOPES | {"account_info.read"}
NOT_CONNECTED = "not_connected"


@pytest.fixture
def flavor(request: pytest.FixtureRequest) -> str:
    """Whose package wraps the SDK client: `team3` (default) or `team1`."""
    return str(getattr(request, "param", "team3"))


@pytest.fixture
def world(flavor: str, caplog: pytest.LogCaptureFixture) -> Iterator[FakeDropbox]:
    """A fake Dropbox, chosen as DROPBOX_CONNECTOR for the app the `api`
    fixture starts (so request `world` before `api`). At the end, no log
    record holds any secret it issued or was sent."""
    caplog.set_level(logging.DEBUG)
    fake = FakeDropbox()
    app_support.use_dropbox(
        fake.team1_connector if flavor == "team1" else fake.connector
    )
    yield fake
    for record in caplog.records:
        text = record.getMessage() + (record.exc_text or "")
        if record.name == "httpx" and "http://testserver" in text:
            continue
        for secret in fake.secrets:
            assert secret not in text, f"{record.name} logged a secret"


class Dbx:
    """The running app with the real Dropbox connector, and the users."""

    def __init__(self, api: Api, world: FakeDropbox) -> None:
        self.api = api
        self.world = world
        world.clock = api.clock

    def user(self, name: str) -> None:
        """Sign `name` in and connect the tracker and calendar (the in-memory
        fakes) and Dropbox (the real connector, as account `<name>-dropbox`)."""
        self.api.sign_in(name)
        for provider in ("trello", "google_calendar"):
            assert self.api.connect(name, provider).status_code == 200
        response = self.connect(name)
        assert response.status_code == 200, response.text

    def connect(self, name: str, **approval: Any) -> Any:
        """The Dropbox connect flow over HTTP; the callback's response."""
        started = self.api.start(name, "dropbox")
        assert started.status_code == 200, started.text
        code, state = self.world.approve(
            started.json()["authorize_url"], f"{name}-dropbox", **approval
        )
        return self.api.callback("dropbox", code=code, state=state)

    def advance(self, name: str, **delta: float) -> None:
        """Move time on, then sign `name` in again: sessions last an hour."""
        self.api.clock.advance(**delta)
        self.api.sign_in(name)

    def tokens(self, name: str) -> TokenSet:
        record = self.api.record(name, "dropbox")
        assert record is not None and record.tokens is not None
        return record.tokens

    def status(self, name: str) -> str:
        response = self.api.connections(name)
        assert response.status_code == 200, response.text
        rows = {row["provider"]: row for row in response.json()["connections"]}
        return str(rows["dropbox"]["status"])

    def files(self, name: str) -> dict[str, bytes]:
        return self.world.account(f"{name}-dropbox").files


@pytest.fixture
def dbx(world: FakeDropbox, api: Api) -> Dbx:
    return Dbx(api, world)


def clean(world: FakeDropbox, *texts: object) -> None:
    for text in texts:
        for secret in world.secrets:
            assert secret not in str(text)


# Connect


def test_the_authorize_url_asks_for_offline_access_pkce_and_exactly_three_scopes(
    world: FakeDropbox,
) -> None:
    url = world.connector.authorize_url("the-state", "the-challenge")

    parts = urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == (
        "https://www.dropbox.com/oauth2/authorize"
    )
    query = {key: values for key, values in parse_qs(parts.query).items()}
    assert query == {
        "client_id": [world.app_key],
        "response_type": ["code"],
        "token_access_type": ["offline"],
        "redirect_uri": [REDIRECT_URI],
        "state": ["the-state"],
        "code_challenge": ["the-challenge"],
        "code_challenge_method": ["S256"],
        "scope": ["account_info.read files.content.read files.content.write"],
    }
    assert world.app_secret not in url


def test_a_valid_callback_stores_an_active_connection_labelled_with_the_email(
    world: FakeDropbox, api: Api, dbx: Dbx
) -> None:
    api.sign_in("alice")

    response = dbx.connect("alice")

    assert response.status_code == 200
    record = api.record("alice", "dropbox")
    assert record is not None and record.status == "active"
    assert record.account_label == "alice-dropbox@dropbox.example"
    assert record.external_account_id == "alice-dropbox"
    assert record.scopes == GRANTED_SCOPES
    tokens = dbx.tokens("alice")
    assert tokens.refresh_token is not None
    assert tokens.access_expires_at == START + timedelta(hours=4)
    rows = {r["provider"]: r for r in api.connections("alice").json()["connections"]}
    assert rows["dropbox"]["status"] == "connected"
    assert rows["dropbox"]["account_label"] == "alice-dropbox@dropbox.example"
    assert set(rows["dropbox"]["scopes"]) == GRANTED_SCOPES
    assert "access_token" not in rows["dropbox"]


@pytest.mark.parametrize(
    "approval",
    [
        {"refresh": False},
        {"scopes": frozenset({"files.content.read"})},
        {"scopes": frozenset({"files.content.write"})},
        {"scopes": frozenset()},
    ],
    ids=["no_refresh_token", "read_only", "write_only", "no_files_scope"],
)
def test_a_grant_without_a_refresh_token_or_a_files_scope_stores_nothing(
    world: FakeDropbox, api: Api, dbx: Dbx, approval: dict[str, Any]
) -> None:
    api.sign_in("alice")

    response = dbx.connect("alice", **approval)

    assert response.status_code == 400
    assert api.record("alice", "dropbox") is None
    assert dbx.status("alice") == NOT_CONNECTED
    # The unusable grant is not left in the user's Dropbox.
    assert [g.account_id for g in world.revoked] == ["alice-dropbox"]
    assert world.grants == []
    clean(world, response.text)


def test_a_grant_without_the_account_scope_stores_nothing(
    world: FakeDropbox, api: Api, dbx: Dbx
) -> None:
    # Dropbox limits the token to the scopes requested, and reading the
    # account's email needs `account_info.read`: without it, connecting fails.
    api.sign_in("alice")

    response = dbx.connect("alice", scopes=FILES_SCOPES)

    assert response.status_code == 503
    assert api.record("alice", "dropbox") is None
    assert dbx.status("alice") == NOT_CONNECTED
    clean(world, response.text)


def test_a_refused_code_stores_nothing_and_the_exchange_sent_the_pkce_proof(
    world: FakeDropbox, api: Api, dbx: Dbx
) -> None:
    api.sign_in("alice")
    started = api.start("alice", "dropbox")
    code, state = world.approve(started.json()["authorize_url"], "alice-dropbox")
    challenge = parse_qs(urlsplit(started.json()["authorize_url"]).query)[
        "code_challenge"
    ][0]
    world.token_failure = (400, "invalid_grant")

    response = api.callback("dropbox", code=code, state=state)

    assert response.status_code == 400
    assert api.record("alice", "dropbox") is None
    sent = world.token_requests[-1]
    assert sent["grant_type"] == "authorization_code"
    assert sent["code"] == code
    assert s256(sent["code_verifier"]) == challenge
    assert sent["redirect_uri"] == REDIRECT_URI
    assert sent["client_id"] == world.app_key
    clean(world, response.text)
    # The state was consumed: the same callback cannot be tried again.
    world.token_failure = None
    assert api.callback("dropbox", code=code, state=state).status_code == 400
    assert api.record("alice", "dropbox") is None


def test_an_unavailable_token_endpoint_at_connect_is_a_503_and_stores_nothing(
    world: FakeDropbox, api: Api, dbx: Dbx
) -> None:
    api.sign_in("alice")
    world.token_failure = (503, "temporarily_unavailable")

    response = dbx.connect("alice")

    assert response.status_code == 503
    assert api.record("alice", "dropbox") is None


def exchange_error(world: FakeDropbox, exc_type: type[Exception]) -> Exception:
    with pytest.raises(exc_type) as raised:
        world.connector.exchange("a-code", "a-verifier")
    return raised.value


def test_exchange_failures_name_only_an_error_code(world: FakeDropbox) -> None:
    world.token_failure = (400, "invalid_grant")
    refused = exchange_error(world, AuthorizationFailed)
    assert isinstance(refused, AuthorizationFailed) and refused.error == "invalid_grant"
    assert str(refused) == "dropbox refused the authorization code: invalid_grant"

    # Anything an endpoint puts in `error` that is not a plain code is dropped.
    world.token_failure = (400, "secret token=abc")
    odd = exchange_error(world, AuthorizationFailed)
    assert isinstance(odd, AuthorizationFailed) and odd.error == "invalid_request"

    clean(world, refused, odd, repr(refused), repr(odd))


@pytest.mark.parametrize("failure", [(500, "x"), (503, "x"), (429, "rate_limited")])
def test_exchange_server_errors_are_temporary(
    world: FakeDropbox, failure: tuple[int, str]
) -> None:
    world.token_failure = failure

    error = exchange_error(world, ProviderTemporarilyUnavailable)

    assert error.retryable is True  # type: ignore[attr-defined]


def test_an_exchange_timeout_is_temporary(world: FakeDropbox) -> None:
    world.token_timeout = True

    exchange_error(world, ProviderTemporarilyUnavailable)


# Configuration


@pytest.mark.parametrize(
    "missing", ["DROPBOX_APP_KEY", "DROPBOX_APP_SECRET", "PUBLIC_BASE_URL"]
)
def test_a_missing_variable_stops_startup_naming_it_and_no_value(
    missing: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in app_support.FAKES.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(
        "DROPBOX_CONNECTOR", "ospsd_team4_product.connectors.dropbox:DropboxConnector"
    )
    monkeypatch.setenv("DROPBOX_APP_KEY", "the-app-key-value")
    monkeypatch.setenv("DROPBOX_APP_SECRET", "the-app-secret-value")
    monkeypatch.delenv(missing)

    with pytest.raises(ConfigError) as raised, TestClient(app):
        pass

    assert missing in str(raised.value)
    assert "the-app-key-value" not in str(raised.value)
    assert "the-app-secret-value" not in str(raised.value)


def test_a_blank_variable_counts_as_missing() -> None:
    with pytest.raises(ConfigError, match="DROPBOX_APP_KEY"):
        DropboxConnector(
            environ={
                "DROPBOX_APP_KEY": "  ",
                "DROPBOX_APP_SECRET": "s",
                "PUBLIC_BASE_URL": "https://x.example",
            }
        )


@pytest.mark.parametrize(
    "base", ["https://focus-day.example", "https://focus-day.example/"]
)
def test_the_redirect_uri_is_the_public_base_url_and_the_callback_path(
    base: str,
) -> None:
    connector = DropboxConnector(
        environ={
            "DROPBOX_APP_KEY": "key",
            "DROPBOX_APP_SECRET": "secret",
            "PUBLIC_BASE_URL": base,
        }
    )

    url = connector.authorize_url("s", "c")

    assert parse_qs(urlsplit(url).query)["redirect_uri"] == [REDIRECT_URI]
    assert "secret" not in repr(connector)


# Per-user documents


@pytest.mark.parametrize("flavor", ["team3", "team1"], indirect=True)
def test_a_focus_day_writes_through_the_callers_own_dropbox_client(
    world: FakeDropbox, api: Api, dbx: Dbx
) -> None:
    dbx.user("alice")
    dbx.user("bob")
    alice_token = dbx.tokens("alice").access_token
    bob_token = dbx.tokens("bob").access_token
    mark = len(world.api_calls)

    response = api.book("alice")

    assert response.status_code == 200, response.text
    assert response.json()["doc"]["path"] == DOC
    assert dbx.files("alice").keys() == {DOC}
    assert b"Standup: alice" in dbx.files("alice")[DOC]
    assert dbx.files("bob") == {}
    after = world.calls_since(mark)
    assert {call.token for call in after} == {alice_token}
    assert [c.path for c in after if c.method == "files_upload"] == [DOC]
    assert world.uploads(bob_token) == []
    # Bob books his own day into his own account.
    assert api.book("bob").status_code == 200
    assert dbx.files("bob").keys() == {DOC}
    assert world.uploads(bob_token) == [DOC]
    assert b"Standup: alice" in dbx.files("alice")[DOC]


def sdk_clients(world: FakeDropbox) -> list[Instance]:
    return world.instances


@pytest.mark.parametrize("flavor", ["team3", "team1"], indirect=True)
def test_the_sdk_client_has_no_way_to_refresh_and_a_bounded_timeout(
    world: FakeDropbox, api: Api, dbx: Dbx
) -> None:
    dbx.user("alice")
    assert api.book("alice").status_code == 200
    assert api.delete("alice", "dropbox").status_code == 200

    # The identity read, the proposal, the confirm and the revoke each built one.
    assert len(sdk_clients(world)) == 4
    for instance in sdk_clients(world):
        kwargs = instance.kwargs
        assert not {"oauth2_refresh_token", "app_secret", "app_key"} & kwargs.keys()
        assert 0 < kwargs["timeout"] <= 30
        expires = kwargs["oauth2_access_token_expiration"]
        assert expires.tzinfo is None  # naive UTC, as the SDK compares it
        assert expires == (START + timedelta(hours=4)).replace(tzinfo=None)
        assert set(kwargs) == {
            "oauth2_access_token",
            "oauth2_access_token_expiration",
            "timeout",
            "max_retries_on_rate_limit",
        }


@pytest.mark.parametrize("flavor", ["team3", "team1"], indirect=True)
def test_no_doc_folder_is_needed_and_none_is_created(
    world: FakeDropbox, api: Api, dbx: Dbx
) -> None:
    dbx.user("alice")
    assert dbx.files("alice") == {}

    response = api.book("alice")

    assert response.status_code == 200
    assert dbx.files("alice").keys() == {DOC}
    assert {c.method for c in world.api_calls} <= {
        "files_get_metadata",
        "files_upload",
        "users_get_current_account",
    }


def test_each_connector_builds_its_own_storage_package(world: FakeDropbox) -> None:
    tokens = stored(world)

    team3 = type(world.connector.build(tokens, {})._storage._storage).__module__  # type: ignore[attr-defined]
    team1 = type(world.team1_connector.build(tokens, {})._storage._storage).__module__  # type: ignore[attr-defined]

    assert team3 == "dropbox_client_impl.document_storage"
    assert team1 == "team1_dropbox.adapter"
    assert isinstance(world.team1_connector, Team1DropboxConnector)
    assert isinstance(world.team1_connector, DropboxConnector)


# Refresh


@pytest.mark.parametrize(
    ("left", "refreshed"),
    [(119, True), (120, True), (300, False)],
    ids=["inside_margin", "at_margin", "outside_margin"],
)
def test_a_token_expiring_within_120_seconds_is_refreshed_and_saved_first(
    world: FakeDropbox, api: Api, dbx: Dbx, left: int, refreshed: bool
) -> None:
    dbx.user("alice")
    old = dbx.tokens("alice")
    dbx.advance("alice", seconds=4 * 3600 - left)
    mark = len(world.timeline)

    response = api.book("alice")

    assert response.status_code == 200, response.text
    new = dbx.tokens("alice")
    events = world.timeline[mark:]
    grants = [e for e in events if e.startswith("token:")]
    if not refreshed:
        assert grants == [] and new == old
        return
    assert grants == ["token:refresh_token"]
    assert events.index("token:refresh_token") < events.index("api:files_get_metadata")
    assert new.access_token != old.access_token
    assert new.refresh_token == old.refresh_token  # Dropbox does not rotate it
    assert new.scopes == GRANTED_SCOPES  # the response reports none: kept
    assert new.access_expires_at == api.clock.now + timedelta(hours=4)
    # Everything after the refresh used the new token.
    assert {c.token for c in world.api_calls if c.token == new.access_token} == {
        new.access_token
    }
    assert world.uploads(new.access_token) == [DOC]
    assert world.uploads(old.access_token) == []


def refresh_request(world: FakeDropbox, tokens: TokenSet) -> TokenSet:
    return world.connector.refresh(tokens)


def stored(world: FakeDropbox, **overrides: Any) -> TokenSet:
    """Tokens for a connected account, as the connector issued them."""
    world.account("carol")
    verifier = "a-pkce-verifier-0123456789-0123456789-0123456789"
    url = world.connector.authorize_url("a-state-value", s256(verifier))
    code, _ = world.approve(url, "carol")
    tokens = world.connector.exchange(code, verifier)
    return TokenSet(**{**tokens.__dict__, **overrides})


def test_refresh_keeps_the_refresh_token_and_the_scopes(world: FakeDropbox) -> None:
    tokens = stored(world)

    refreshed = refresh_request(world, tokens)

    assert refreshed.refresh_token == tokens.refresh_token
    assert refreshed.scopes == tokens.scopes
    assert refreshed.access_token != tokens.access_token
    sent = world.token_requests[-1]
    assert sent["grant_type"] == "refresh_token"
    assert sent["refresh_token"] == tokens.refresh_token


def test_invalid_grant_on_refresh_means_reconnect_revoked(world: FakeDropbox) -> None:
    tokens = stored(world)
    world.token_failure = (400, "invalid_grant")

    with pytest.raises(ReconnectRequired) as raised:
        refresh_request(world, tokens)

    assert (raised.value.provider, raised.value.reason) == ("dropbox", "revoked")
    clean(world, raised.value, repr(raised.value))


def test_a_grant_the_user_revoked_at_dropbox_means_reconnect_revoked(
    world: FakeDropbox,
) -> None:
    tokens = stored(world)
    world.grants.clear()  # the user removed the app in Dropbox

    with pytest.raises(ReconnectRequired) as raised:
        refresh_request(world, tokens)

    assert raised.value.reason == "revoked"


def test_no_refresh_token_means_reconnect_expired(world: FakeDropbox) -> None:
    tokens = stored(world, refresh_token=None)

    with pytest.raises(ReconnectRequired) as raised:
        refresh_request(world, tokens)

    assert raised.value.reason == "expired"
    assert world.token_requests == [world.token_requests[0]]  # no refresh sent


@pytest.mark.parametrize("status", [429, 500, 502, 503])
def test_a_server_error_on_refresh_is_temporary(
    world: FakeDropbox, status: int
) -> None:
    tokens = stored(world)
    world.token_failure = (status, "temporarily_unavailable")

    with pytest.raises(ProviderTemporarilyUnavailable) as raised:
        refresh_request(world, tokens)

    assert raised.value.retryable is True
    clean(world, raised.value)


def test_a_timeout_on_refresh_is_temporary(world: FakeDropbox) -> None:
    tokens = stored(world)
    world.token_timeout = True

    with pytest.raises(ProviderTemporarilyUnavailable):
        refresh_request(world, tokens)


def test_a_refused_client_is_a_temporary_failure_not_a_reconnect(
    world: FakeDropbox,
) -> None:
    """`invalid_client` is this service's own configuration: the user's grant
    is fine, so they are not asked to connect again."""
    tokens = stored(world)
    world.token_failure = (401, "invalid_client")

    with pytest.raises(ProviderTemporarilyUnavailable):
        refresh_request(world, tokens)


def test_a_transient_refresh_failure_is_a_retryable_error_and_changes_nothing(
    world: FakeDropbox, api: Api, dbx: Dbx
) -> None:
    dbx.user("alice")
    before = api.record("alice", "dropbox")
    dbx.advance("alice", hours=4)
    world.token_failure = (503, "temporarily_unavailable")

    response = api.focus_day("alice")

    assert response.status_code == 502
    body = response.json()
    assert body["failed_step"] == "validate"
    assert body["error"]["code"] == "provider_error"
    assert body["error"]["retryable"] is True
    assert api.record("alice", "dropbox") == before
    assert before is not None and before.status == "active"
    assert dbx.status("alice") == "connected"
    clean(world, response.text)


def test_a_rejected_refresh_token_marks_the_connection_for_reconnect(
    world: FakeDropbox, api: Api, dbx: Dbx
) -> None:
    dbx.user("alice")
    dbx.advance("alice", hours=4)
    world.token_failure = (400, "invalid_grant")

    response = api.focus_day("alice")

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "reconnect_required"
    assert error["details"] == {"provider": "dropbox", "reason": "revoked"}
    record = api.record("alice", "dropbox")
    assert record is not None and record.status == "reconnect_required"
    clean(world, response.text)


# The account behind the tokens


def test_identity_is_the_account_id_and_email(world: FakeDropbox) -> None:
    tokens = stored(world)

    identity = world.connector.identity(tokens)

    assert identity == ("carol", "carol@dropbox.example")


def test_a_rejected_token_at_identity_means_reconnect(world: FakeDropbox) -> None:
    tokens = stored(world)
    world.auth_tags["users_get_current_account"] = "invalid_access_token"

    with pytest.raises(ReconnectRequired):
        world.connector.identity(tokens)


def test_any_other_failure_at_identity_is_temporary(world: FakeDropbox) -> None:
    tokens = stored(world)
    world.fail_with["users_get_current_account"] = httpx.ConnectError("secret detail")

    with pytest.raises(ProviderTemporarilyUnavailable) as raised:
        world.connector.identity(tokens)

    assert "secret detail" not in str(raised.value)


# A Dropbox auth error during an operation


def seed_failure(api: Api, world: FakeDropbox, method: str, tag: str) -> dict[str, Any]:
    """Propose as alice, then make Dropbox reject her token on `method`."""
    proposal = api.focus_day("alice")
    assert proposal.status_code == 200, proposal.text
    world.auth_tags[method] = tag
    return {
        "confirm": True,
        "approved_plan": proposal.json()["plan"],
        "approval_id": proposal.json()["approval_id"],
    }


@pytest.mark.parametrize("flavor", ["team3", "team1"], indirect=True)
@pytest.mark.parametrize(
    ("tag", "reason"),
    [("invalid_access_token", "revoked"), ("expired_access_token", "expired")],
)
def test_an_auth_error_while_writing_the_doc_is_a_partial_409_reconnect(
    world: FakeDropbox, api: Api, dbx: Dbx, tag: str, reason: str
) -> None:
    dbx.user("alice")
    dbx.user("bob")
    confirm = seed_failure(api, world, "files_upload", tag)

    response = api.focus_day("alice", **confirm)

    assert response.status_code == 409
    body = response.json()
    assert body["status"] == "partial"
    assert body["failed_step"] == "write_standup_doc"
    assert body["error"]["code"] == "reconnect_required"
    assert body["error"]["details"] == {"provider": "dropbox", "reason": reason}
    assert body["error"]["retryable"] is False
    assert body["error"]["may_have_applied"] is False
    assert len(body["created"]) == 3
    calendar = app_support.account("google_calendar", "alice-google_calendar")
    assert set(calendar.events) == set(body["created"].values())
    assert dbx.files("alice") == {}
    # The connection is marked, for this user only.
    assert dbx.status("alice") == "reconnect_required"
    record = api.record("alice", "dropbox")
    assert record is not None and record.tokens is None
    assert dbx.status("bob") == "connected"
    clean(world, response.text)


@pytest.mark.parametrize("flavor", ["team3", "team1"], indirect=True)
def test_an_auth_error_while_checking_the_doc_fails_before_any_event(
    world: FakeDropbox, api: Api, dbx: Dbx
) -> None:
    dbx.user("alice")
    confirm = seed_failure(api, world, "files_get_metadata", "invalid_access_token")

    response = api.focus_day("alice", **confirm)

    assert response.status_code == 409
    body = response.json()
    assert body["status"] == "failed"
    assert body["failed_step"] == "check_doc"
    assert body["error"]["code"] == "reconnect_required"
    assert body["error"]["details"] == {"provider": "dropbox", "reason": "revoked"}
    assert body["created"] == {}
    assert app_support.account("google_calendar", "alice-google_calendar").events == {}
    assert dbx.status("alice") == "reconnect_required"


def test_a_marked_connection_then_fails_fast_and_reconnecting_repairs_it(
    world: FakeDropbox, api: Api, dbx: Dbx
) -> None:
    dbx.user("alice")
    confirm = seed_failure(api, world, "files_upload", "invalid_access_token")
    partial = api.focus_day("alice", **confirm).json()
    mark = len(world.api_calls)

    again = api.focus_day("alice")

    assert again.status_code == 409
    assert again.json()["error"]["details"] == {
        "provider": "dropbox",
        "reason": "revoked",
    }
    assert world.api_calls[mark:] == []
    world.auth_tags.clear()

    assert dbx.connect("alice").status_code == 200
    assert dbx.status("alice") == "connected"
    replay: dict[str, Any] = {
        "plan": partial["plan"],
        "created": partial["created"],
        "connection_ids": partial["connection_ids"],
    }
    # Reconnecting is a new connection row, so the old run's replay is
    # refused (#116); the day is proposed and confirmed again instead.
    refused = api.focus_day("alice", confirm=True, replay=replay)
    assert refused.status_code == 412, refused.text
    assert refused.json()["failed_step"] == "validate"
    assert dbx.files("alice") == {}
    # A replay that carries the new connection is accepted.
    current = {
        provider: str(record.id)
        for provider in replay["connection_ids"]
        if (record := api.record("alice", provider)) is not None
    }
    resumed = api.focus_day(
        "alice", confirm=True, replay=replay | {"connection_ids": current}
    )
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["created"] == partial["created"]
    assert dbx.files("alice").keys() == {DOC}


def test_a_denied_path_is_still_access_denied_and_does_not_mark_the_connection(
    world: FakeDropbox, api: Api, dbx: Dbx
) -> None:
    """A Dropbox permission error that is not an auth error keeps today's
    mapping."""
    dbx.user("alice")
    proposal = api.focus_day("alice")
    world.write_denied = True

    response = api.focus_day(
        "alice",
        confirm=True,
        approved_plan=proposal.json()["plan"],
        approval_id=proposal.json()["approval_id"],
    )

    assert response.status_code == 403
    body = response.json()
    assert body["error"]["code"] == "access_denied"
    assert body["status"] == "partial"
    assert dbx.status("alice") == "connected"
    record = api.record("alice", "dropbox")
    assert record is not None and record.tokens is not None


# Disconnect


def test_disconnecting_revokes_deletes_the_row_and_keeps_plans_and_other_users(
    world: FakeDropbox, api: Api, dbx: Dbx
) -> None:
    dbx.user("alice")
    dbx.user("bob")
    assert api.book("alice").status_code == 200
    assert api.book("bob").status_code == 200
    store = api.app.state.store
    assert store.get_plan(api.user_id("alice"), DAY) is not None
    alice_token = dbx.tokens("alice").access_token
    bob_grant = world.grant_of("bob-dropbox")

    response = api.delete("alice", "dropbox")

    assert response.status_code == 200
    assert response.json() == {"revoked_at_provider": True}
    assert api.record("alice", "dropbox") is None
    assert [g.account_id for g in world.revoked] == ["alice-dropbox"]
    assert alice_token in world.revoked[0].access
    assert world.grant_of("alice-dropbox") is None
    # Her saved plan is kept: disconnecting storage only stops work in flight.
    assert store.get_plan(api.user_id("alice"), DAY) is not None
    # Bob is unaffected: connected, his grant alive, and he can still book.
    assert bob_grant is not None and world.grant_of("bob-dropbox") is bob_grant
    assert dbx.status("bob") == "connected"
    assert api.record("bob", "dropbox") is not None
    assert store.get_plan(api.user_id("bob"), DAY) is not None
    assert dbx.files("bob").keys() == {DOC}
    # And Alice is told to connect again.
    later = api.focus_day("alice")
    assert later.status_code == 409
    assert later.json()["error"]["details"] == {
        "provider": "dropbox",
        "reason": "not_connected",
    }


def test_disconnecting_with_an_expired_access_token_refreshes_then_revokes(
    world: FakeDropbox, api: Api, dbx: Dbx
) -> None:
    dbx.user("alice")
    old = dbx.tokens("alice")
    dbx.advance("alice", hours=5)  # past the access token's four hours
    mark = len(world.timeline)

    response = api.delete("alice", "dropbox")

    assert response.status_code == 200
    assert response.json() == {"revoked_at_provider": True}
    assert world.timeline[mark:] == [
        "token:refresh_token",
        "api:auth_token_revoke",
        "revoke",
    ]
    assert api.record("alice", "dropbox") is None
    assert world.grant_of("alice-dropbox") is None
    revoked_with = world.api_calls[-1].token
    assert revoked_with != old.access_token
    # The refreshed token was used once and never saved: the row is gone.
    assert api.record("alice", "dropbox") is None


def test_a_failed_revoke_still_deletes_the_row_and_shows_where_to_remove_access(
    world: FakeDropbox, api: Api, dbx: Dbx
) -> None:
    dbx.user("alice")
    world.revoke_fails = True

    response = api.delete("alice", "dropbox")

    assert response.status_code == 200
    assert response.json() == {
        "revoked_at_provider": False,
        "revoke_url": "https://www.dropbox.com/account/connected_apps",
    }
    assert api.record("alice", "dropbox") is None
    clean(world, response.text)


def test_a_failed_refresh_before_revoking_is_a_failed_revoke_not_an_error(
    world: FakeDropbox, api: Api, dbx: Dbx
) -> None:
    dbx.user("alice")
    dbx.advance("alice", hours=5)
    world.token_failure = (503, "temporarily_unavailable")

    response = api.delete("alice", "dropbox")

    assert response.status_code == 200
    assert response.json()["revoked_at_provider"] is False
    assert api.record("alice", "dropbox") is None
    assert "revoke" not in world.timeline


def test_revoke_returns_false_when_dropbox_refuses(world: FakeDropbox) -> None:
    tokens = stored(world)
    world.fail_with["auth_token_revoke"] = httpx.ConnectError("secret")

    assert world.connector.revoke(tokens) is False


# No token in a log line or an exception message: the `world` fixture scans
# every log record of every test above at its end; this drives the failures
# that log.


def test_no_secret_reaches_the_logs_when_everything_goes_wrong(
    world: FakeDropbox,
    api: Api,
    dbx: Dbx,
    caplog: pytest.LogCaptureFixture,
) -> None:
    dbx.user("alice")
    confirm = seed_failure(api, world, "files_upload", "invalid_access_token")
    responses = [api.focus_day("alice", **confirm)]
    world.token_failure = (400, "invalid_grant")
    responses.append(dbx.connect("alice"))
    world.token_failure = None
    world.revoke_fails = True
    responses.append(api.delete("alice", "dropbox"))

    assert world.secrets  # tokens, codes, verifiers and the client secret
    assert caplog.records
    clean(world, *[r.text for r in responses])


# The removed variable cannot come back through a connector's import (D6)


def dotenv_loading_connector() -> DropboxConnector:
    """A connector whose import changes the environment, as Team 3's package
    does by loading a `.env` file."""
    os.environ["DROPBOX_REFRESH_TOKEN"] = "from-a-dotenv-file"
    return DropboxConnector(app_key="k", app_secret="s", redirect_uri=REDIRECT_URI)


def test_a_removed_variable_that_appears_while_connectors_load_stops_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in app_support.FAKES.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(
        "DROPBOX_CONNECTOR",
        "tests.connections.test_dropbox_connector:dotenv_loading_connector",
    )
    # Unset when the app starts, so the first check passes; the connector
    # sets it. monkeypatch removes it again at the end of the test.
    monkeypatch.setenv("DROPBOX_REFRESH_TOKEN", "")

    with pytest.raises(ConfigError) as raised, TestClient(app):
        pass

    assert "DROPBOX_REFRESH_TOKEN" in str(raised.value)
    assert "from-a-dotenv-file" not in str(raised.value)
