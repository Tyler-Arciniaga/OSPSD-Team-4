"""The connection endpoints over HTTP, with two users (alice and bob), the
fake providers and a frozen clock, on both stores (#111 acceptance
criteria: connect flow, isolation, disconnect)."""

from datetime import date
from typing import Any

import psycopg
import pytest

from ospsd_team4_product.connections.connector import Provider
from ospsd_team4_product.fakes.connectors import FakeOAuthError
from ospsd_team4_product.main import app
from ospsd_team4_product.store import UNAVAILABLE, StoreError, delete_user_plans
from tests import app_support
from tests.connections.api import Api

DAY = date(2026, 12, 1)
STATUS_FIELDS = {
    "provider",
    "status",
    "account_label",
    "scopes",
    "connected_at",
    "settings",
}


@pytest.fixture
def alice(api: Api) -> Api:
    api.sign_in("alice")
    return api


@pytest.fixture
def both(api: Api) -> Api:
    api.sign_in("alice")
    api.sign_in("bob")
    return api


def page(response: Any) -> str:
    assert response.headers["content-type"].startswith("text/html")
    return str(response.text)


# Connect flow


def test_connect_stores_an_active_connection_and_reports_it(alice: Api) -> None:
    started = alice.start("alice", "trello")
    assert started.status_code == 200
    assert started.headers["cache-control"] == "no-store"
    body = started.json()
    assert set(body) == {"authorize_url", "expires_at"}

    code, state = alice.approve("trello", body["authorize_url"], "alice-trello")
    back = alice.callback("trello", code=code, state=state)

    assert back.status_code == 200
    assert "Connected as alice-trello@trello.fake.test" in page(back)
    record = alice.record("alice", "trello")
    assert record is not None and record.status == "active"
    assert record.tokens is not None

    listed = alice.connections("alice")
    assert listed.status_code == 200
    connections = {c["provider"]: c for c in listed.json()["connections"]}
    assert list(connections) == ["trello", "google_calendar", "dropbox"]
    trello = connections["trello"]
    assert set(trello) == STATUS_FIELDS
    assert trello["status"] == "connected"
    assert trello["account_label"] == "alice-trello@trello.fake.test"
    assert trello["scopes"] == ["offline_access", "read:board:trello"]
    assert trello["connected_at"] is not None
    assert connections["dropbox"] == {
        "provider": "dropbox",
        "status": "not_connected",
        "account_label": None,
        "scopes": [],
        "connected_at": None,
        "settings": {},
    }
    for token in (record.tokens.access_token, record.tokens.refresh_token):
        assert token is not None and token not in listed.text


def test_an_unknown_state_is_rejected(alice: Api) -> None:
    started = alice.start("alice", "trello")
    code, _ = alice.approve("trello", started.json()["authorize_url"], "alice-trello")

    response = alice.callback("trello", code=code, state="not-a-state-we-issued")

    assert response.status_code == 400
    assert "expired" in page(response)
    assert alice.record("alice", "trello") is None


def test_an_expired_state_is_rejected(alice: Api) -> None:
    started = alice.start("alice", "trello")
    code, state = alice.approve(
        "trello", started.json()["authorize_url"], "alice-trello"
    )
    alice.clock.advance(minutes=10, seconds=1)

    response = alice.callback("trello", code=code, state=state)

    assert response.status_code == 400
    assert alice.record("alice", "trello") is None


def test_a_state_is_usable_once(alice: Api) -> None:
    started = alice.start("alice", "trello")
    code, state = alice.approve(
        "trello", started.json()["authorize_url"], "alice-trello"
    )
    assert alice.callback("trello", code=code, state=state).status_code == 200
    first = alice.record("alice", "trello")

    again = alice.callback("trello", code=code, state=state)

    assert again.status_code == 400
    after = alice.record("alice", "trello")
    assert after is not None and first is not None and after.id == first.id


def test_another_providers_state_is_rejected(alice: Api) -> None:
    started = alice.start("alice", "google_calendar")
    code, state = alice.approve(
        "google_calendar", started.json()["authorize_url"], "alice-google_calendar"
    )

    response = alice.callback("trello", code=code, state=state)

    assert response.status_code == 400
    assert alice.record("alice", "trello") is None
    assert alice.record("alice", "google_calendar") is None


def test_a_provider_error_is_rejected(alice: Api) -> None:
    started = alice.start("alice", "trello")
    _, state = alice.approve("trello", started.json()["authorize_url"], "alice-trello")

    response = alice.callback("trello", state=state, error="access_denied")

    assert response.status_code == 400
    assert "not granted" in page(response)
    assert alice.record("alice", "trello") is None


def test_narrower_scopes_are_rejected_and_the_grant_revoked(alice: Api) -> None:
    started = alice.start("alice", "trello")
    code, state = alice.approve(
        "trello",
        started.json()["authorize_url"],
        "alice-trello",
        scopes=frozenset({"read:board:trello"}),
    )

    response = alice.callback("trello", code=code, state=state)

    assert response.status_code == 400
    assert "permission" in page(response)
    assert alice.record("alice", "trello") is None
    assert alice.connector("trello").server.revoked("alice-trello")


def test_a_callback_after_signing_out_is_rejected(alice: Api) -> None:
    started = alice.start("alice", "trello")
    signed_out = alice.client.post("/auth/logout", headers=alice.headers("alice"))
    assert signed_out.status_code == 204
    code, state = alice.approve(
        "trello", started.json()["authorize_url"], "alice-trello"
    )

    response = alice.callback("trello", code=code, state=state)

    assert response.status_code == 400
    assert "signed out" in page(response)
    assert alice.record("alice", "trello") is None


def test_the_state_decides_whose_connection_it_is(both: Api) -> None:
    """Login CSRF: bob's completed callback opened in alice's browser."""
    started = both.start("bob", "trello")
    code, state = both.approve("trello", started.json()["authorize_url"], "bob-trello")

    response = both.callback("trello", as_user="alice", code=code, state=state)

    assert response.status_code == 200
    bob = both.record("bob", "trello")
    assert bob is not None and bob.external_account_id == "bob-trello"
    assert both.record("alice", "trello") is None
    statuses = {
        c["provider"]: c["status"]
        for c in both.connections("alice").json()["connections"]
    }
    assert statuses["trello"] == "not_connected"


def test_an_unknown_provider_is_not_found(alice: Api) -> None:
    for response in (
        alice.start("alice", "unknown"),
        alice.delete("alice", "unknown"),
        alice.callback("unknown", state="x", code="y"),
    ):
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found"


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/v1/connections/trello"),
        ("GET", "/v1/connections"),
        ("DELETE", "/v1/connections/trello"),
        ("POST", "/v1/connections/unknown"),
    ],
)
def test_connection_endpoints_need_a_session(api: Api, method: str, path: str) -> None:
    response = api.client.request(method, path)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"


# Isolation


def test_no_route_names_a_connection_or_user() -> None:
    """Every connection route's parameters, from the OpenAPI document: only
    the provider name and the callback's query, never an ID."""
    paths = {
        path: operations
        for path, operations in app.openapi()["paths"].items()
        if path.startswith("/v1/connections")
    }
    assert set(paths) == {
        "/v1/connections",
        "/v1/connections/{provider}",
        "/v1/connections/{provider}/callback",
    }
    methods = 0
    for operations in paths.values():
        for operation in operations.values():
            methods += 1
            names = {param["name"] for param in operation.get("parameters", [])}
            assert names <= {"provider", "state", "code", "error"}
            assert "requestBody" not in operation
    assert methods == 4


def test_disconnecting_leaves_the_other_users_connection(both: Api) -> None:
    both.connect("alice", "trello")
    both.connect("bob", "trello")
    bob_before = both.record("bob", "trello")

    assert both.delete("alice", "trello").status_code == 200

    assert both.record("alice", "trello") is None
    assert both.record("bob", "trello") == bob_before


def test_each_user_sees_only_their_own_tracker(both: Api) -> None:
    both.connect("alice", "trello")
    both.connect("bob", "trello")
    card = app_support.account("trello", "bob-trello").create_issue("Bob's card")

    assert both.issue_status("bob", card.id).json()["status"] == "no_approved_plan"
    mine = both.issue_status("alice", card.id)
    assert mine.status_code == 404
    assert mine.json()["error"]["code"] == "not_found"


# Disconnect


def test_disconnect_deletes_the_row_before_revoking(
    alice: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice.connect("alice", "trello")
    connector = alice.connector("trello")
    original = connector.revoke
    seen: list[object] = []

    def revoke(tokens: Any) -> bool:
        seen.append(alice.record("alice", "trello"))
        return original(tokens)

    monkeypatch.setattr(connector, "revoke", revoke)

    response = alice.delete("alice", "trello")

    assert response.status_code == 200
    assert response.json() == {"revoked_at_provider": True}
    assert seen == [None]
    assert connector.server.calls("revoke") == 1
    assert connector.server.revoked("alice-trello")


def test_a_failed_revoke_still_disconnects(alice: Api) -> None:
    alice.connect("alice", "dropbox")
    alice.connector("dropbox").server.fail_next("revoke", "temporarily_unavailable")

    response = alice.delete("alice", "dropbox")

    assert response.status_code == 200
    assert response.json() == {
        "revoked_at_provider": False,
        "revoke_url": "https://dropbox.fake.test/connected-apps",
    }
    assert alice.record("alice", "dropbox") is None
    if alice.db_url is not None:
        assert alice.raw_row("alice", "dropbox") is None


def test_disconnect_is_idempotent(alice: Api) -> None:
    assert alice.delete("alice", "trello").status_code == 204
    alice.connect("alice", "trello")
    assert alice.delete("alice", "trello").status_code == 200
    again = alice.delete("alice", "trello")
    assert again.status_code == 204
    assert again.content == b""


def plans(api: Api) -> dict[str, bool]:
    store = api.app.state.store
    return {name: store.get_plan(name, DAY) is not None for name in ("alice", "bob")}


@pytest.mark.parametrize(
    ("provider", "deletes_plans"),
    [("google_calendar", True), ("trello", True), ("dropbox", False)],
)
def test_disconnect_deletes_saved_plans_for_the_calendar_and_tracker(
    both: Api, provider: str, deletes_plans: bool
) -> None:
    both.connect_all("alice")
    both.connect_all("bob")
    assert both.book("alice").status_code == 200
    assert both.book("bob").status_code == 200
    assert plans(both) == {"alice": True, "bob": True}

    assert both.delete("alice", provider).status_code == 200

    assert plans(both) == {"alice": not deletes_plans, "bob": True}


def fail_deleting_plans(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    """The next plan delete fails as the state database would."""
    if api.db_url is None:
        api.app.state.store.failures.fail(
            "delete_plans", StoreError(UNAVAILABLE, cause="OperationalError")
        )
        return

    real = delete_user_plans
    failed: list[bool] = []

    def fails_once(conn: Any, user_id: Any) -> None:
        if not failed:
            failed.append(True)
            raise psycopg.OperationalError("connection lost")
        real(conn, user_id)

    # Where the connection repository looks it up.
    monkeypatch.setattr(
        "ospsd_team4_product.connections.store.delete_user_plans", fails_once
    )


def test_a_failed_disconnect_deletes_nothing_and_a_retry_finishes(
    alice: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The connection and the plans are deleted in one transaction: if the
    plans cannot be deleted, the connection stays, nothing is revoked, and
    the retry deletes both and revokes."""
    alice.connect_all("alice")
    assert alice.book("alice").status_code == 200
    server = alice.connector("trello").server
    fail_deleting_plans(alice, monkeypatch)

    failed = alice.delete("alice", "trello")

    assert failed.status_code == 500
    assert failed.json()["error"]["code"] == "internal_error"

    assert alice.record("alice", "trello") is not None
    assert plans(alice)["alice"] is True
    assert server.calls("revoke") == 0

    retry = alice.delete("alice", "trello")

    assert retry.status_code == 200
    assert retry.json() == {"revoked_at_provider": True}
    assert alice.record("alice", "trello") is None
    assert plans(alice)["alice"] is False
    assert server.calls("revoke") == 1


# Reconnecting


def test_reconnecting_the_same_google_account_keeps_its_refresh_token(
    alice: Api,
) -> None:
    """Google returns a refresh token only on an account's first consent, so
    a second connect of the same account must keep the stored one, or the
    connection dies within the hour and no reconnect can mend it."""
    assert alice.connect("alice", "google_calendar").status_code == 200
    first = alice.record("alice", "google_calendar")
    assert first is not None and first.tokens is not None
    assert first.tokens.refresh_token is not None

    assert alice.connect("alice", "google_calendar").status_code == 200

    second = alice.record("alice", "google_calendar")
    assert second is not None and second.tokens is not None
    assert second.id != first.id
    assert second.tokens.refresh_token == first.tokens.refresh_token
    server = alice.connector("google_calendar").server
    assert server.calls("revoke") == 0  # at Google, that would revoke the new grant
    alice.clock.advance(hours=1)  # the new access token is about to expire
    refreshed = alice.service.tokens(alice.user_id("alice"), "google_calendar")
    assert refreshed.access_expires_at > alice.clock.now
    assert server.calls("refresh") == 1


@pytest.mark.parametrize(
    ("provider", "deletes_plans"),
    [("google_calendar", True), ("trello", True), ("dropbox", False)],
)
def test_connecting_another_account_replaces_the_old_one(
    both: Api, provider: Provider, deletes_plans: bool
) -> None:
    """Like a disconnect then a connect: the old grant is revoked, and the
    plans whose events or issues are in the old account are deleted."""
    both.connect_all("alice")
    both.connect_all("bob")
    assert both.book("alice").status_code == 200
    assert both.book("bob").status_code == 200
    old = both.record("alice", provider)
    assert old is not None and old.tokens is not None
    server = both.connector(provider).server

    response = both.connect("alice", provider, account_id=f"alice-other-{provider}")

    assert response.status_code == 200
    new = both.record("alice", provider)
    assert new is not None and new.external_account_id == f"alice-other-{provider}"
    assert server.calls("revoke") == 1
    with pytest.raises(FakeOAuthError):  # the old grant is gone
        server.introspect(old.tokens.access_token)
    assert plans(both) == {"alice": not deletes_plans, "bob": True}


def provider_calls() -> int:
    """Every call any fake account's tracker, calendar or storage received."""
    fakes = app_support.current()
    return sum(
        account.resource.failures.total_calls()
        for connector in (fakes.trello, fakes.google_calendar, fakes.dropbox)
        for account in connector.server.accounts.values()
    )


def test_after_disconnecting_focus_day_needs_a_reconnect_and_uses_no_one_else(
    both: Api,
) -> None:
    both.connect_all("alice")
    both.connect_all("bob")
    assert both.delete("alice", "google_calendar").status_code == 200
    accounts = set(both.connector("google_calendar").server.accounts)
    before = provider_calls()

    response = both.focus_day("alice")

    assert response.status_code == 409
    body = response.json()
    assert body["failed_step"] == "validate"
    assert body["error"]["code"] == "reconnect_required"
    assert body["error"]["details"] == {
        "provider": "google_calendar",
        "reason": "not_connected",
    }
    assert provider_calls() == before
    assert set(both.connector("google_calendar").server.accounts) == accounts
    assert app_support.account("google_calendar", "bob-google_calendar").events == {}


def test_issue_status_needs_only_a_trello_connection(alice: Api) -> None:
    assert alice.issue_status("alice").json()["error"]["details"] == {
        "provider": "trello",
        "reason": "not_connected",
    }
    alice.connect("alice", "trello")

    response = alice.issue_status("alice")

    assert response.status_code == 200
    assert response.json()["status"] == "no_approved_plan"


# Another user's plan (until #109 removes `assignee`)


def test_booking_another_users_saved_day_is_refused_before_any_provider_call(
    both: Api,
) -> None:
    """`assignee` is still the client's: Bob naming Alice's assignee for a day
    she booked must not replace her plan (and make it his, for disconnect)."""
    both.connect_all("alice")
    both.connect_all("bob")
    assert both.book("alice").status_code == 200
    calls = provider_calls()
    store = both.app.state.store
    alices = store.get_plan("alice", DAY)

    response = both.client.post(
        "/v1/focus-day",
        json={"assignee": "alice", "day": DAY.isoformat()},
        headers=both.headers("bob"),
    )

    assert response.status_code == 403
    body = response.json()
    assert body["failed_step"] == "validate"
    assert body["error"]["code"] == "access_denied"
    assert body["error"]["may_have_applied"] is False
    assert provider_calls() == calls
    assert store.get_plan("alice", DAY) == alices
    assert store.plan_owner("alice", DAY) == both.user_id("alice")
    # So Bob's disconnect leaves it, and Alice's still deletes it.
    assert both.delete("bob", "google_calendar").status_code == 200
    assert store.get_plan("alice", DAY) == alices
    assert both.delete("alice", "google_calendar").status_code == 200
    assert store.get_plan("alice", DAY) is None


def test_another_user_saving_the_day_during_a_run_is_not_overwritten(
    both: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If Alice saves the day after Bob's run passed `validate`, Bob's save
    still leaves her plan; his events and doc already exist, so 403 says
    `may_have_applied`."""
    both.connect_all("alice")
    both.connect_all("bob")
    assert both.book("alice").status_code == 200
    store = both.app.state.store
    alices = store.get_plan("alice", DAY)
    monkeypatch.setattr(store, "plan_owner", lambda assignee, day: None)
    request = {"assignee": "alice", "day": DAY.isoformat()}
    proposal = both.client.post(
        "/v1/focus-day", json=request, headers=both.headers("bob")
    )
    assert proposal.json()["status"] == "proposed"

    response = both.client.post(
        "/v1/focus-day",
        json=request | {"confirm": True, "approved_plan": proposal.json()["plan"]},
        headers=both.headers("bob"),
    )

    assert response.status_code == 403
    body = response.json()
    assert body["failed_step"] == "save_plan"
    assert body["error"]["code"] == "access_denied"
    assert body["error"]["may_have_applied"] is True
    assert store.get_plan("alice", DAY) == alices


@pytest.mark.parametrize("confirm", [False, True])
def test_reporting_progress_on_another_users_plan_is_refused_before_any_provider_call(
    both: Api, confirm: bool
) -> None:
    """Bob naming Alice's assignee must not mark her blocks done, delete
    issues (in his own tracker, by her issue IDs) or record her remaining
    work, whether he asks for a proposal or confirms actions he made up."""
    both.connect_all("alice")
    both.connect_all("bob")
    booked = both.book("alice")
    assert booked.status_code == 200
    event_id = booked.json()["created"]["demo-1"]
    store = both.app.state.store
    alices = store.get_plan("alice", DAY)
    calls = provider_calls()
    request: dict[str, Any] = {
        "assignee": "alice",
        "day": DAY.isoformat(),
        "reports": [{"issue_id": "demo-1", "remaining_percent": 0}],
    }
    if confirm:
        request |= {
            "confirm": True,
            "actions": [
                {"type": "mark_block_done", "issue_id": "demo-1", "event_id": event_id},
                {"type": "delete_issue", "issue_id": "demo-1"},
            ],
        }

    response = both.client.post(
        "/v1/progress", json=request, headers=both.headers("bob")
    )

    assert response.status_code == 403
    body = response.json()
    assert body["failed_step"] == "validate"
    assert body["error"]["code"] == "access_denied"
    assert body["error"]["may_have_applied"] is False
    assert provider_calls() == calls
    assert store.get_plan("alice", DAY) == alices
    assert store.get_remaining("alice") == {}


def test_alice_can_report_progress_on_her_own_plan(both: Api) -> None:
    both.connect_all("alice")
    both.connect_all("bob")
    assert both.book("alice").status_code == 200

    response = both.client.post(
        "/v1/progress",
        json={
            "assignee": "alice",
            "day": DAY.isoformat(),
            "reports": [{"issue_id": "demo-1", "remaining_percent": 50}],
        },
        headers=both.headers("alice"),
    )

    assert response.status_code == 200
    assert response.json()["status"] == "proposed"
