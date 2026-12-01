"""The Google Calendar connector (#113), against a fake Google (token,
revoke and JWKS endpoints behind httpx.MockTransport) and a stub
team5-calendar service. No network, no real credentials.

Each test names the acceptance criterion of #113 it covers (AC1 to AC10 are
the issue's, AC11 to AC18 were added in review).
"""

import logging
import re
from dataclasses import replace
from datetime import date, timedelta
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from calendar_contract import CalendarError, CreateEvent
from calendar_contract import ErrorCode as CalendarCode
from cryptography.hazmat.primitives.asymmetric import rsa
from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials

from ospsd_team4_product.adapters.calendar import CalendarAdapter
from ospsd_team4_product.config import ConfigError
from ospsd_team4_product.connections.connector import (
    AccountIdentity,
    AuthorizationFailed,
    ConnectionHooks,
    Provider,
    ProviderTemporarilyUnavailable,
    TokenSet,
    load_connectors,
)
from ospsd_team4_product.connections.crypto import associated_data, parse_keys
from ospsd_team4_product.connections.flow import ConnectFailed
from ospsd_team4_product.connectors import google_calendar as gc
from ospsd_team4_product.connectors.google_calendar import GoogleTokenSet
from ospsd_team4_product.errors import ProductErrorCode, StepError
from ospsd_team4_product.fakes.connectors import FAKE_CONNECTOR_IMPORT_PATHS
from ospsd_team4_product.planner import Block
from tests import app_support
from tests.connectors.conftest import ALICE, BOB, SESSION, Http, World
from tests.connectors.support import (
    ALL_SCOPES,
    CALENDAR_SCOPE,
    CLIENT_ID,
    CLIENT_SECRET,
    REDIRECT_URI,
    Clock,
    FakeGoogle,
    StubCalendars,
    revoked_error,
    s256,
)

CALENDAR: Provider = "google_calendar"
NEEDS: set[Provider] = {CALENDAR}
DAY = date(2026, 12, 1)
RECONNECT = {"provider": "google_calendar", "reason": "revoked"}
SCOPES_PAGE = (
    "Calendar access was not granted. Connect again and allow calendar access."
)
BLOCK = Block(
    issue_id="abc",
    title="Fix login",
    start="2026-12-01T09:00:00-05:00",
    end="2026-12-01T10:30:00-05:00",
)
EVENT = CreateEvent(
    title="Focus: x",
    start="2026-12-01T09:00:00-05:00",
    end="2026-12-01T10:00:00-05:00",
)


def stored(world: World, user_id: Any = ALICE) -> TokenSet:
    record = world.repository.get(user_id, CALENDAR)
    assert record is not None and record.tokens is not None
    return record.tokens


def calendar_of(world: World, user_id: Any = ALICE) -> Any:
    return world.service.providers_for(user_id, NEEDS).calendar


def expire_access_token(world: World) -> None:
    world.clock.advance(hours=2)


def mid_call_refresh(clock: Clock, token: str = "mid-call-access") -> Any:
    """What team5-calendar does when it refreshes during a call: it changes
    the Credentials it was given."""

    def before(operation: str, grant: Credentials) -> None:
        grant.token = token
        grant.expiry = (clock.now + timedelta(hours=1)).replace(tzinfo=None)

    return before


# AC1


def test_ac1_build_gives_a_calendar_service_with_every_contract_operation(
    connector: gc.GoogleCalendarConnector, google: FakeGoogle, clock: Clock
) -> None:
    tokens = TokenSet(
        access_token="access",
        refresh_token="refresh",
        access_expires_at=clock.now + timedelta(hours=1),
        scopes=frozenset({CALENDAR_SCOPE}),
    )

    service = connector.build(tokens, {})

    for operation in ("create", "get", "replace", "delete"):
        assert callable(getattr(service, operation, None)), operation
    assert type(cast(Any, service)._service).__module__.startswith("team5_calendar")
    assert google.requests == []  # building makes no network call


# AC2


def test_ac2_authorize_url_asks_for_exactly_the_narrow_scopes(
    connector: gc.GoogleCalendarConnector,
) -> None:
    url = connector.authorize_url("the-state", "the-challenge")

    parts = urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == gc.AUTHORIZE_URL
    query = {k: v[0] for k, v in parse_qs(parts.query, strict_parsing=True).items()}
    assert query == {
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "scope": "openid email https://www.googleapis.com/auth/calendar.events",
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "false",
        "state": "the-state",
        "code_challenge": "the-challenge",
        "code_challenge_method": "S256",
    }
    scopes = query["scope"].split()
    assert sorted(scopes) == sorted(["openid", "email", CALENDAR_SCOPE])
    assert re.findall(r"googleapis\.com/auth/[\w.]+", query["scope"]) == [
        "googleapis.com/auth/calendar.events"
    ]
    assert "https://www.googleapis.com/auth/calendar" not in scopes
    assert CLIENT_SECRET not in url


# AC3


def test_ac3_callback_without_calendar_scope_stores_nothing(world: World) -> None:
    with pytest.raises(ConnectFailed) as raised:
        world.connect(scopes=frozenset({"openid", "email"}))

    assert raised.value.page == SCOPES_PAGE
    assert world.repository.get(ALICE, CALENDAR) is None
    # The grant Google issued is revoked, not left behind.
    assert len(world.google.forms("revoke")) == 1


def test_ac3_the_scope_page_is_what_the_browser_sees(http: Http) -> None:
    http.sign_in("alice")

    response = http.connect_google("alice", scopes=frozenset({"openid", "email"}))

    assert response.status_code == 400
    assert SCOPES_PAGE in response.text
    assert http.service.record(http.user_id("alice"), CALENDAR) is None


def test_ac3_callback_without_a_refresh_token_stores_nothing(world: World) -> None:
    world.google.issue_refresh_token = False

    with pytest.raises(ConnectFailed) as raised:
        world.connect()

    assert raised.value.reason == "code_rejected"
    assert world.repository.get(ALICE, CALENDAR) is None
    assert len(world.google.forms("revoke")) == 1


OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _without_exp(claims: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in claims.items() if k != "exp"}


@pytest.mark.parametrize(
    "tamper",
    [
        pytest.param(
            lambda g: setattr(
                g, "claims_override", lambda c: c | {"aud": "someone-else"}
            ),
            id="wrong-audience",
        ),
        pytest.param(
            lambda g: setattr(
                g, "claims_override", lambda c: c | {"iss": "https://evil.example"}
            ),
            id="wrong-issuer",
        ),
        pytest.param(
            lambda g: setattr(
                g, "id_token_override", lambda g, c: g.sign(c, key=OTHER_KEY)
            ),
            id="bad-signature",
        ),
        pytest.param(
            lambda g: setattr(g, "claims_override", _without_exp), id="no-expiry"
        ),
        pytest.param(
            lambda g: setattr(g, "claims_override", lambda c: c | {"exp": 1}),
            id="expired",
        ),
        pytest.param(
            lambda g: setattr(g, "id_token_override", lambda g, c: "not-a-jwt"),
            id="malformed",
        ),
        pytest.param(
            lambda g: setattr(
                g, "id_token_override", lambda g, c: g.sign(c, kid="unknown-key")
            ),
            id="unknown-key-id",
        ),
    ],
)
def test_ac3_an_invalid_id_token_stores_nothing(world: World, tamper: Any) -> None:
    tamper(world.google)

    with pytest.raises(ConnectFailed) as raised:
        world.connect()

    assert raised.value.reason == "code_rejected"
    assert world.repository.get(ALICE, CALENDAR) is None
    assert len(world.google.forms("revoke")) == 1  # the grant is revoked


def test_ac3_control_a_valid_callback_stores_an_active_connection(
    world: World,
) -> None:
    label = world.connect(sub="google-sub-9", email="alice@example.test")

    assert label == "alice@example.test"
    record = world.repository.get(ALICE, CALENDAR)
    assert record is not None
    assert record.status == "active"
    assert record.external_account_id == "google-sub-9"
    assert record.account_label == "alice@example.test"
    assert record.scopes == ALL_SCOPES
    assert record.tokens is not None and record.tokens.refresh_token is not None


def test_google_issues_the_issuer_without_a_scheme_too(world: World) -> None:
    world.google.claims_override = lambda c: c | {"iss": "accounts.google.com"}

    assert world.connect() == "alice@example.test"


def test_an_id_token_without_an_email_is_labelled_by_its_subject(
    world: World,
) -> None:
    world.google.claims_override = lambda c: {
        k: v for k, v in c.items() if k != "email"
    }

    assert world.connect(sub="google-sub-3") == "google-sub-3"


def test_a_google_jwks_outage_stores_nothing_and_is_a_503(world: World) -> None:
    world.google.fail_next("jwks", httpx.ConnectError("down"))

    with pytest.raises(ConnectFailed) as raised:
        world.connect()

    assert raised.value.status == 503
    assert world.repository.get(ALICE, CALENDAR) is None


def test_a_rotated_signing_key_is_fetched_once_and_used(world: World) -> None:
    world.connect()
    world.google.key = OTHER_KEY
    world.google.kid = "google-test-key-2"

    assert world.connect(BOB, sub="google-sub-2", email="bob@example.test")

    assert len(world.google.forms("jwks")) == 2


def test_identity_is_known_only_for_tokens_from_exchange(
    connector: gc.GoogleCalendarConnector, clock: Clock
) -> None:
    plain = TokenSet("a", "r", clock.now, frozenset())

    with pytest.raises(ProviderTemporarilyUnavailable):
        connector.identity(plain)


# AC4


def test_ac4_an_expired_access_token_is_refreshed_before_the_call_and_saved(
    world: World, stub: StubCalendars, google: FakeGoogle
) -> None:
    world.connect()
    before = stored(world)
    expire_access_token(world)

    calendar_of(world).create(EVENT)

    after = stored(world)
    assert after.access_token != before.access_token
    assert after.refresh_token == before.refresh_token
    assert after.access_expires_at == world.clock.now + timedelta(hours=1)
    # Google was asked once, with the stored refresh token...
    refreshes = [f for f in google.forms("token") if f["grant_type"] == "refresh_token"]
    assert len(refreshes) == 1
    assert refreshes[0]["refresh_token"] == before.refresh_token
    # ...and the calendar call used the new token.
    assert stub.tokens_used == [after.access_token]
    # Stored only as AES-GCM ciphertext (connections/crypto.py).
    cipher = parse_keys(app_support.TEST_KEYS)
    aad = associated_data(ALICE, CALENDAR, "access")
    _, sealed = cipher.encrypt(after.access_token, aad)
    assert after.access_token.encode() not in sealed
    assert cipher.decrypt(1, sealed, aad) == after.access_token


# AC5


def test_ac5_a_refresh_during_a_call_is_saved_and_loaded_next_time(
    world: World, stub: StubCalendars
) -> None:
    world.connect()
    stub.before = mid_call_refresh(world.clock)

    event = calendar_of(world).create(EVENT)

    saved = stored(world)
    assert saved.access_token == "mid-call-access"
    assert saved.access_expires_at == world.clock.now + timedelta(hours=1)
    stub.before = None
    calendar_of(world).get(event.id)
    assert stub.built[-1].token == "mid-call-access"
    assert stub.tokens_used[-1] == "mid-call-access"


# AC6


def test_ac6_a_revoked_refresh_token_needs_a_reconnect_and_calls_no_calendar(
    http: Http, stub: StubCalendars, caplog: pytest.LogCaptureFixture
) -> None:
    http.sign_in("alice")
    http.connect_all("alice")
    http.google.revoke_all()  # removed at myaccount.google.com/permissions
    http.clock.advance(hours=2)
    http.sign_in("alice")  # the session expired too

    response = http.focus_day("alice")

    assert response.status_code == 409
    body = response.json()
    assert body["error"]["code"] == "reconnect_required"
    assert body["error"]["details"] == RECONNECT
    assert stub.built == [] and stub.tokens_used == []
    assert stub.calendar.failures.total_calls() == 0
    record = http.service.record(http.user_id("alice"), CALENDAR)
    assert record is not None
    assert record.status == "reconnect_required" and record.tokens is None
    assert "security event: google_calendar refresh token rejected" in caplog.text


# AC7, AC8 and AC9


def test_ac7_ac9_a_revoked_grant_during_create_events_is_409_reconnect_required(
    http: Http, stub: StubCalendars
) -> None:
    http.sign_in("alice")
    http.connect_all("alice")
    stub.calendar.failures.fail("create", revoked_error(), on_call=2)

    response = http.book("alice")

    assert response.status_code == 409
    body = response.json()
    assert body["status"] == "partial"
    assert body["failed_step"] == "create_events"
    assert body["error"]["code"] == "reconnect_required"
    assert body["error"]["details"] == RECONNECT
    assert body["error"]["step"] == "create_events"
    assert body["error"]["retryable"] is False
    # Only the event that exists is reported (DESIGN.md rule 4).
    assert len(body["created"]) == 1
    assert len(stub.calendar.events) == 1
    record = http.service.record(http.user_id("alice"), CALENDAR)
    assert record is not None
    assert record.status == "reconnect_required" and record.tokens is None
    # The user connects again and books.
    assert http.connect_google("alice").status_code == 200
    assert http.book("alice").status_code == 200


def test_ac8_a_retryable_calendar_outage_keeps_the_connection(
    http: Http, stub: StubCalendars
) -> None:
    http.sign_in("alice")
    http.connect_all("alice")
    stub.calendar.failures.fail("create", revoked_error(retryable=True), on_call=2)

    response = http.book("alice")

    assert response.status_code == 502
    body = response.json()
    assert body["error"]["code"] == "provider_error"
    assert body["error"]["retryable"] is True
    assert len(body["created"]) == 1
    record = http.service.record(http.user_id("alice"), CALENDAR)
    assert record is not None and record.status == "active"
    assert record.tokens is not None


# AC10 and AC16


def test_ac10_disconnect_revokes_the_refresh_token_and_deletes_only_this_users_data(
    http: Http,
) -> None:
    for name in ("alice", "bob"):
        http.sign_in(name)
        http.connect_all(name)
        assert http.book(name).status_code == 200
    alices = http.service.record(http.user_id("alice"), CALENDAR)
    bobs = http.service.record(http.user_id("bob"), CALENDAR)
    assert alices and alices.tokens and bobs and bobs.tokens
    store = http.client.app.state.store  # type: ignore[attr-defined]
    assert store.get_plan(http.user_id("alice"), DAY) is not None

    response = http.delete("alice")

    assert response.status_code == 200
    assert response.json()["revoked_at_provider"] is True
    revoke = http.google.forms("revoke")
    assert [form["token"] for form in revoke] == [alices.tokens.refresh_token]
    assert http.google.revoked(str(alices.tokens.refresh_token))
    assert http.service.record(http.user_id("alice"), CALENDAR) is None
    assert store.get_plan(http.user_id("alice"), DAY) is None
    # Bob is untouched.
    assert not http.google.revoked(str(bobs.tokens.refresh_token))
    assert http.service.record(http.user_id("bob"), CALENDAR) == bobs
    assert store.get_plan(http.user_id("bob"), DAY) is not None


def test_ac16_a_failed_revoke_still_disconnects_and_shows_where_to_remove_access(
    http: Http,
) -> None:
    http.sign_in("alice")
    http.connect_all("alice")
    http.google.fail_next("revoke", httpx.Response(500))

    response = http.delete("alice")

    assert response.status_code == 200
    assert response.json() == {
        "revoked_at_provider": False,
        "revoke_url": "https://myaccount.google.com/permissions",
    }
    assert http.service.record(http.user_id("alice"), CALENDAR) is None


@pytest.mark.parametrize(
    "outcome",
    [
        httpx.Response(500),
        httpx.Response(400, json={"error": "invalid_token"}),
        httpx.ReadTimeout("slow"),
    ],
    ids=["server-error", "unknown-token", "timeout"],
)
def test_ac16_revoke_returns_false_and_never_raises(
    world: World, outcome: httpx.Response | Exception
) -> None:
    world.connect()
    world.google.fail_next("revoke", outcome)

    assert world.connector.revoke(stored(world)) is False


# AC11


@pytest.mark.parametrize(
    "outcome",
    [
        httpx.Response(503),
        httpx.Response(500, json={"error": "server_error"}),
        httpx.Response(400, json={"error": "temporarily_unavailable"}),
        httpx.ConnectTimeout("slow"),
        httpx.ReadTimeout("slow"),
    ],
    ids=["503", "500", "temporarily-unavailable", "connect-timeout", "read-timeout"],
)
def test_ac11_a_transient_refresh_failure_changes_nothing(
    world: World, outcome: httpx.Response | Exception
) -> None:
    world.connect()
    before = world.repository.get(ALICE, CALENDAR)
    expire_access_token(world)
    world.google.fail_next("token", outcome)

    with pytest.raises(ProviderTemporarilyUnavailable):
        world.service.providers_for(ALICE, NEEDS)

    after = world.repository.get(ALICE, CALENDAR)
    assert after == before
    assert after is not None and after.status == "active"


def test_ac11_a_retryable_refresh_error_is_a_temporary_failure(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.connect()

    def refresh(self: Credentials, request: Any) -> None:
        raise RefreshError("internal_failure", retryable=True)  # type: ignore[no-untyped-call]

    monkeypatch.setattr(Credentials, "refresh", refresh)

    with pytest.raises(ProviderTemporarilyUnavailable):
        world.connector.refresh(stored(world))


def test_ac11_the_request_is_a_retryable_provider_error(http: Http) -> None:
    http.sign_in("alice")
    http.connect_all("alice")
    http.clock.advance(hours=2)
    http.sign_in("alice")  # the session expired too
    http.google.fail_next("token", httpx.Response(503))

    response = http.focus_day("alice")

    assert response.status_code == 502
    error = response.json()["error"]
    assert error["code"] == "provider_error" and error["retryable"] is True
    record = http.service.record(http.user_id("alice"), CALENDAR)
    assert record is not None and record.status == "active"


# AC12 and AC13


def hooks_recording() -> tuple[ConnectionHooks, list[TokenSet], list[str]]:
    saved: list[TokenSet] = []
    rejected: list[str] = []
    return (
        ConnectionHooks(
            save_tokens=saved.append, grant_rejected=lambda: rejected.append("x")
        ),
        saved,
        rejected,
    )


def test_ac12_a_failure_to_save_does_not_turn_a_created_event_into_an_error(
    connector: gc.GoogleCalendarConnector,
    stub: StubCalendars,
    clock: Clock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def save(tokens: TokenSet) -> None:
        raise RuntimeError("database is down")

    hooks = ConnectionHooks(save_tokens=save, grant_rejected=lambda: None)
    stub.before = mid_call_refresh(clock)
    tokens = TokenSet("old", "refresh", clock.now, frozenset({CALENDAR_SCOPE}))

    event = connector.build(tokens, {}, hooks).create(EVENT)

    assert event.id in stub.calendar.events
    assert "could not save refreshed calendar tokens: RuntimeError" in caplog.text
    assert "mid-call-access" not in caplog.text


def test_ac12_a_failure_to_mark_the_connection_keeps_the_original_error(
    connector: gc.GoogleCalendarConnector, stub: StubCalendars, clock: Clock
) -> None:
    def reject() -> None:
        raise RuntimeError("database is down")

    hooks = ConnectionHooks(save_tokens=lambda t: None, grant_rejected=reject)
    stub.calendar.failures.fail("create", revoked_error())
    tokens = TokenSet("old", "refresh", clock.now, frozenset({CALENDAR_SCOPE}))

    with pytest.raises(CalendarError) as raised:
        connector.build(tokens, {}, hooks).create(EVENT)

    assert raised.value.code == CalendarCode.PROVIDER_UNAVAILABLE


def test_ac13_a_refresh_followed_by_an_error_still_saves_the_new_token(
    world: World, stub: StubCalendars
) -> None:
    world.connect()
    stub.before = mid_call_refresh(world.clock)
    stub.calendar.failures.fail(
        "create",
        CalendarError(CalendarCode.PROVIDER_ERROR, "x", retryable=True),
    )

    with pytest.raises(CalendarError):
        calendar_of(world).create(EVENT)

    assert stored(world).access_token == "mid-call-access"
    record = world.repository.get(ALICE, CALENDAR)
    assert record is not None and record.status == "active"


def test_a_call_that_changes_nothing_saves_nothing(
    connector: gc.GoogleCalendarConnector, stub: StubCalendars, clock: Clock
) -> None:
    hooks, saved, rejected = hooks_recording()
    tokens = TokenSet("old", "refresh", clock.now, frozenset({CALENDAR_SCOPE}))

    connector.build(tokens, {}, hooks).create(EVENT)

    assert saved == [] and rejected == []


# AC14


@pytest.mark.parametrize("operation", ["replay", "progress"])
def test_ac14_a_revoked_grant_on_replay_or_progress_needs_a_reconnect(
    world: World, stub: StubCalendars, operation: str
) -> None:
    world.connect()
    adapter = CalendarAdapter(calendar_of(world))
    event_id = adapter.create_block(BLOCK)
    stub.calendar.failures.fail("get", revoked_error())

    with pytest.raises(StepError) as raised:
        if operation == "replay":
            adapter.event_exists(event_id)
        else:
            adapter.mark_block_done(event_id, "Fix login")

    error = raised.value
    assert error.code == ProductErrorCode.RECONNECT_REQUIRED and error.status == 409
    assert error.details == RECONNECT
    assert error.step == (
        "create_events" if operation == "replay" else "mark_blocks_done"
    )
    record = world.repository.get(ALICE, CALENDAR)
    assert record is not None and record.status == "reconnect_required"


def test_ac14_a_revoked_grant_on_the_progress_replace_needs_a_reconnect(
    world: World, stub: StubCalendars
) -> None:
    world.connect()
    adapter = CalendarAdapter(calendar_of(world))
    event_id = adapter.create_block(BLOCK)
    stub.calendar.failures.fail("replace", revoked_error())

    with pytest.raises(StepError) as raised:
        adapter.mark_block_done(event_id, "Fix login")

    assert raised.value.code == ProductErrorCode.RECONNECT_REQUIRED
    assert raised.value.step == "mark_blocks_done"
    record = world.repository.get(ALICE, CALENDAR)
    assert record is not None and record.status == "reconnect_required"


# AC15


def test_ac15_the_exchange_sends_the_verifier_and_the_redirect_uri(
    world: World,
) -> None:
    started = world.flow.start(ALICE, SESSION, CALENDAR)
    challenge = parse_qs(urlsplit(started.authorize_url).query)["code_challenge"][0]
    code, state = world.google.approve(
        started.authorize_url, sub="s", email="alice@example.test"
    )

    world.flow.callback(CALENDAR, state=state, code=code, error=None)

    (form,) = world.google.forms("token")
    assert form["grant_type"] == "authorization_code"
    assert form["code"] == code
    assert form["redirect_uri"] == REDIRECT_URI
    assert form["client_id"] == CLIENT_ID and form["client_secret"] == CLIENT_SECRET
    assert s256(form["code_verifier"]) == challenge


def test_ac15_invalid_grant_from_the_token_endpoint_stores_nothing(
    world: World,
) -> None:
    world.google.fail_next(
        "token", httpx.Response(400, json={"error": "invalid_grant"})
    )

    with pytest.raises(ConnectFailed) as raised:
        world.connect()

    assert raised.value.reason == "code_rejected"
    assert world.repository.get(ALICE, CALENDAR) is None


def test_ac15_exchange_raises_authorization_failed_with_the_oauth_error(
    connector: gc.GoogleCalendarConnector,
) -> None:
    with pytest.raises(AuthorizationFailed) as raised:
        connector.exchange("unknown-code", "some-verifier")

    assert raised.value.error == "invalid_grant"
    assert "unknown-code" not in str(raised.value)


@pytest.mark.parametrize(
    "outcome",
    [
        httpx.Response(503),
        httpx.ReadTimeout("slow"),
        httpx.Response(200, text="<html>"),
    ],
    ids=["503", "timeout", "not-json"],
)
def test_a_token_endpoint_outage_is_temporary(
    connector: gc.GoogleCalendarConnector,
    google: FakeGoogle,
    outcome: httpx.Response | Exception,
) -> None:
    google.fail_next("token", outcome)

    with pytest.raises(ProviderTemporarilyUnavailable):
        connector.exchange("code", "verifier")


# AC17


def test_ac17_from_env_names_the_missing_variable_never_a_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://focus.example.test")
    monkeypatch.delenv("GOOGLE_CALENDAR_CLIENT_ID", raising=False)
    monkeypatch.setenv("GOOGLE_CALENDAR_CLIENT_SECRET", "s3cr3t-value-123")

    with pytest.raises(ConfigError) as raised:
        gc.from_env()

    assert "GOOGLE_CALENDAR_CLIENT_ID" in str(raised.value)
    assert "s3cr3t-value-123" not in str(raised.value)


@pytest.mark.parametrize(
    ("variable", "blank"),
    [
        ("GOOGLE_CALENDAR_CLIENT_ID", ""),
        ("GOOGLE_CALENDAR_CLIENT_SECRET", "   "),
        ("PUBLIC_BASE_URL", ""),
    ],
)
def test_ac17_a_blank_variable_is_named(
    monkeypatch: pytest.MonkeyPatch, variable: str, blank: str
) -> None:
    env = {
        "GOOGLE_CALENDAR_CLIENT_ID": "id.apps.googleusercontent.com",
        "GOOGLE_CALENDAR_CLIENT_SECRET": "s3cr3t-value-123",
        "PUBLIC_BASE_URL": "https://focus.example.test",
    } | {variable: blank}

    with pytest.raises(ConfigError) as raised:
        gc.from_env(env)

    assert variable in str(raised.value)
    assert "s3cr3t-value-123" not in str(raised.value)


def test_ac17_load_connectors_passes_the_variable_name_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GOOGLE_CALENDAR_CLIENT_ID", raising=False)
    paths = dict(FAKE_CONNECTOR_IMPORT_PATHS) | {
        CALENDAR: "ospsd_team4_product.connectors.google_calendar:from_env"
    }

    with pytest.raises(ConfigError, match="GOOGLE_CALENDAR_CLIENT_ID"):
        load_connectors(paths)


def test_from_env_builds_the_connector_the_app_loads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GOOGLE_CALENDAR_CLIENT_ID", "id.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CALENDAR_CLIENT_SECRET", "s3cr3t-value-123")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://focus.example.test/")
    paths = dict(FAKE_CONNECTOR_IMPORT_PATHS) | {
        CALENDAR: "ospsd_team4_product.connectors.google_calendar:from_env"
    }

    connectors = load_connectors(paths)

    url = connectors.google_calendar.authorize_url("s", "c")
    query = parse_qs(urlsplit(url).query)
    assert query["redirect_uri"] == [
        "https://focus.example.test/v1/connections/google_calendar/callback"
    ]
    assert query["client_id"] == ["id.apps.googleusercontent.com"]
    assert "s3cr3t-value-123" not in url


def test_ac17_reprs_hold_no_token_or_secret(
    world: World, connector: gc.GoogleCalendarConnector
) -> None:
    world.connect()
    tokens = stored(world)
    google_tokens = GoogleTokenSet(
        access_token="access-xyz",
        refresh_token="refresh-xyz",
        access_expires_at=world.clock.now,
        scopes=frozenset({CALENDAR_SCOPE}),
        account=AccountIdentity("sub-1", "alice@example.test"),
    )

    for shown in (repr(tokens), repr(google_tokens), repr(connector), str(tokens)):
        for secret in (
            tokens.access_token,
            str(tokens.refresh_token),
            "access-xyz",
            "refresh-xyz",
            CLIENT_SECRET,
        ):
            assert secret not in shown
    assert "alice@example.test" not in repr(google_tokens)


def test_ac17_connect_refresh_and_disconnect_log_no_secret(
    world: World, stub: StubCalendars, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    world.connect()
    first = stored(world)
    expire_access_token(world)
    calendar_of(world).create(EVENT)
    refreshed = stored(world)

    world.service.disconnect(ALICE, CALENDAR)
    world.connector.revoke(refreshed)

    assert refreshed.access_token != first.access_token
    for secret in (
        first.access_token,
        refreshed.access_token,
        str(first.refresh_token),
        CLIENT_SECRET,
        *world.google.secrets_seen,
    ):
        assert secret not in caplog.text
    assert world.google.forms("revoke")


# A refresh keeps what Google does not resend


def test_a_refresh_keeps_the_refresh_token_and_scopes(
    world: World, google: FakeGoogle
) -> None:
    world.connect()
    before = stored(world)
    expire_access_token(world)

    refreshed = world.connector.refresh(before)

    assert refreshed.refresh_token == before.refresh_token
    assert refreshed.scopes == before.scopes
    assert refreshed.access_expires_at == world.clock.now + timedelta(hours=1)
    assert refreshed.access_expires_at.tzinfo is not None


def test_a_rotated_refresh_token_is_kept(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.connect()
    before = stored(world)
    original: Any = Credentials.refresh

    def refresh(self: Credentials, request: Any) -> None:
        original(self, request)
        self._refresh_token = "rotated-refresh-token"

    monkeypatch.setattr(Credentials, "refresh", refresh)

    assert world.connector.refresh(before).refresh_token == "rotated-refresh-token"


# ConnectionService.mark_reconnect_required


def test_marking_a_connection_drops_its_tokens_once(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    world.connect()
    tokens = stored(world)

    assert world.service.mark_reconnect_required(ALICE, CALENDAR) is True
    assert world.service.mark_reconnect_required(ALICE, CALENDAR) is False
    assert world.service.mark_reconnect_required(BOB, CALENDAR) is False

    record = world.repository.get(ALICE, CALENDAR)
    assert record is not None
    assert record.status == "reconnect_required" and record.tokens is None
    assert "security event: google_calendar grant rejected" in caplog.text
    assert tokens.access_token not in caplog.text
    assert world.service.status(ALICE)[CALENDAR] == "reconnect_required"


# A request built from an old connection must not touch its replacement


def replace_connection(http: Http, name: str) -> Any:
    """The user disconnects and connects again as another Google account."""
    assert http.delete(name).status_code == 200
    assert http.connect_google(name, sub="google-other-account").status_code == 200
    record = http.service.record(http.user_id(name), CALENDAR)
    assert record is not None and record.tokens is not None
    return record


def test_a_refresh_by_a_replaced_connections_grant_leaves_the_new_one_alone(
    http: Http, stub: StubCalendars
) -> None:
    http.sign_in("alice")
    http.connect_all("alice")
    calendar = http.service.providers_for(http.user_id("alice"), NEEDS).calendar
    replaced: list[Any] = []

    def before(operation: str, grant: Credentials) -> None:
        replaced.append(replace_connection(http, "alice"))
        mid_call_refresh(http.clock)(operation, grant)  # the old grant refreshes

    stub.before = before

    assert calendar.create(EVENT).id in stub.calendar.events

    after = http.service.record(http.user_id("alice"), CALENDAR)
    assert after is not None and after == replaced[0]
    assert after.status == "active"
    assert after.tokens is not None and after.tokens.access_token != "mid-call-access"
    assert after.external_account_id == "google-other-account"


def test_a_rejected_grant_of_a_replaced_connection_leaves_the_new_one_active(
    http: Http, stub: StubCalendars
) -> None:
    http.sign_in("alice")
    http.connect_all("alice")
    calendar = http.service.providers_for(http.user_id("alice"), NEEDS).calendar
    replaced: list[Any] = []

    def before(operation: str, grant: Credentials) -> None:
        replaced.append(replace_connection(http, "alice"))
        raise revoked_error()  # the old grant was revoked by that very change

    stub.before = before

    with pytest.raises(CalendarError):
        calendar.create(EVENT)

    after = http.service.record(http.user_id("alice"), CALENDAR)
    assert after is not None and after == replaced[0]
    assert after.status == "active" and after.tokens is not None


def test_the_service_checks_the_connection_id_before_writing(world: World) -> None:
    world.connect()
    old = world.repository.get(ALICE, CALENDAR)
    assert old is not None and old.tokens is not None
    world.connect(sub="google-sub-2", email="other@example.test")
    new = world.repository.get(ALICE, CALENDAR)
    assert new is not None and new.id != old.id

    changed = replace(old.tokens, access_token="stale-grant-token")
    assert (
        world.service.save_if_changed(ALICE, CALENDAR, changed, connection_id=old.id)
        is False
    )
    assert (
        world.service.mark_reconnect_required(ALICE, CALENDAR, connection_id=old.id)
        is False
    )
    assert world.repository.get(ALICE, CALENDAR) == new
    assert (
        world.service.mark_reconnect_required(ALICE, CALENDAR, connection_id=new.id)
        is True
    )
