"""Identity comes from the session on every operation (#109).

Two users, alice (A) and bob (B), each connected to their own fake Trello,
Google Calendar and Dropbox accounts, run against the in-memory store and
Postgres (the `api` fixture). Nothing in a request names a user, so the
tests check where each run's effects land and what each user can see.
"""

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date
from typing import Any

import pytest
from calendar_contract import CalendarError, CreateEvent, Event
from calendar_contract import ErrorCode as CalendarCode
from issue_tracker_contract.models import Issue

from ospsd_team4_product.fakes import (
    InMemoryCalendarService,
    InMemoryDocumentStorage,
    InMemoryIssueProvider,
)
from tests import app_support
from tests.connections.api import Api
from tests.helpers import provider_calls

DAY = "2026-12-01"
PLANNED_DAY = date(2026, 12, 1)
DOC = f"/standup-{DAY}.md"
NO_SUCH_ISSUE = "no-such-issue"
SECRET_ISSUE = Issue(id="private-j", title="Plan the secret roadmap")


@pytest.fixture
def both(api: Api) -> Api:
    """A and B, signed in, each connected to their own accounts."""
    for name in ("alice", "bob"):
        api.sign_in(name)
        api.connect_all(name)
    return api


class Accounts:
    """One user's fake tracker, calendar and storage."""

    def __init__(self, name: str) -> None:
        tracker = app_support.account("trello", f"{name}-trello")
        calendar = app_support.account("google_calendar", f"{name}-google_calendar")
        storage = app_support.account("dropbox", f"{name}-dropbox")
        assert isinstance(tracker, InMemoryIssueProvider)
        assert isinstance(calendar, InMemoryCalendarService)
        assert isinstance(storage, InMemoryDocumentStorage)
        self.tracker, self.calendar, self.storage = tracker, calendar, storage

    def calls(self) -> int:
        return sum(
            account.failures.total_calls()
            for account in (self.tracker, self.calendar, self.storage)
        )


class Spy:
    """Wraps the app's state store and records the name of every call."""

    def __init__(self, wrapped: Any) -> None:
        self._wrapped = wrapped
        self.calls: list[str] = []

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self._wrapped, name)
        if not callable(attribute):
            return attribute

        def recorded(*args: Any, **kwargs: Any) -> Any:
            self.calls.append(name)
            return attribute(*args, **kwargs)

        return recorded


def confirm_request(api: Api, name: str, **body: Any) -> dict[str, Any]:
    """The confirm request for the plan proposed to `name`."""
    proposal = api.focus_day(name, **body)
    assert proposal.status_code == 200, proposal.text
    return (
        {"day": DAY}
        | body
        | {
            "confirm": True,
            "approved_plan": proposal.json()["plan"],
            "approval_id": proposal.json()["approval_id"],
        }
    )


def confirm(api: Api, name: str, request: dict[str, Any]) -> Any:
    return api.client.post("/v1/focus-day", json=request, headers=api.headers(name))


# Identity comes only from the session


def test_a_body_naming_assignee_is_422_with_a_detail_on_assignee_and_books_nothing(
    both: Api,
) -> None:
    alice = Accounts("alice")
    before = provider_calls()

    for extra in ({}, {"confirm": True}):
        response = both.client.post(
            "/v1/focus-day",
            json={"day": DAY, "assignee": "bob"} | extra,
            headers=both.headers("alice"),
        )

        assert response.status_code == 422
        body = response.json()
        assert body["error"]["code"] == "invalid_input"
        assert body["failed_step"] == "validate"
        assert [d["field"] for d in body["error"]["details"]] == ["assignee"]
    assert provider_calls() == before
    assert alice.calendar.events == {}
    assert alice.storage.files == {}
    assert Accounts("bob").calendar.events == {}
    store = both.app.state.store
    assert store.get_plan(both.user_id("alice"), PLANNED_DAY) is None
    assert store.get_plan(both.user_id("bob"), PLANNED_DAY) is None


def test_progress_also_refuses_assignee(both: Api) -> None:
    response = both.client.post(
        "/v1/progress",
        json={
            "assignee": "bob",
            "day": DAY,
            "reports": [{"issue_id": "demo-1", "remaining_percent": 50}],
        },
        headers=both.headers("alice"),
    )

    assert response.status_code == 422
    assert [d["field"] for d in response.json()["error"]["details"]] == ["assignee"]


def test_a_focus_day_run_as_A_writes_the_plan_events_and_doc_for_A_only(
    both: Api,
) -> None:
    alice, bob = Accounts("alice"), Accounts("bob")

    response = both.book("alice")

    assert response.status_code == 200, response.text
    store = both.app.state.store
    plan = store.get_plan(both.user_id("alice"), PLANNED_DAY)
    assert plan is not None
    assert [block.event_id for block in plan] == list(alice.calendar.events)
    assert set(alice.calendar.events) == set(response.json()["created"].values())
    assert list(alice.storage.files) == [DOC]
    assert response.json()["doc"]["path"] == DOC
    # B has nothing: no plan, no events, no doc, and the tracker was not asked.
    assert store.get_plan(both.user_id("bob"), PLANNED_DAY) is None
    assert bob.calendar.events == {}
    assert bob.storage.files == {}
    assert bob.calls() == 0


def test_the_docs_heading_uses_the_signed_in_users_display_name(api: Api) -> None:
    api.sign_in("Ada Lovelace")
    api.connect_all("Ada Lovelace")

    assert api.book("Ada Lovelace").status_code == 200

    doc = Accounts("Ada Lovelace").storage.files[DOC].decode()
    assert doc.startswith(f"# Standup: Ada Lovelace, {DAY}\n")
    assert str(api.user_id("Ada Lovelace")) not in doc


def test_A_and_B_each_run_a_focus_day_for_the_same_day_and_neither_blocks_the_other(
    both: Api,
) -> None:
    alice, bob = Accounts("alice"), Accounts("bob")

    first = both.book("alice")
    second = both.book("bob")

    assert first.status_code == second.status_code == 200
    assert list(alice.storage.files) == list(bob.storage.files) == [DOC]
    store = both.app.state.store
    assert store.get_plan(both.user_id("alice"), PLANNED_DAY) is not None
    assert store.get_plan(both.user_id("bob"), PLANNED_DAY) is not None
    # F5 is per user: A running the day again meets A's own doc, B's does not.
    again = both.focus_day("alice")
    assert again.status_code == 412
    assert again.json()["failed_step"] == "check_doc"


def test_B_cannot_report_progress_on_a_day_only_A_planned(both: Api) -> None:
    assert both.book("alice").status_code == 200
    before = provider_calls()

    response = both.client.post(
        "/v1/progress",
        json={
            "day": DAY,
            "reports": [{"issue_id": "demo-1", "remaining_percent": 0}],
        },
        headers=both.headers("bob"),
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    assert provider_calls() == before
    store = both.app.state.store
    assert store.get_remaining(both.user_id("bob")) == {}
    assert store.get_log(both.user_id("bob"), PLANNED_DAY) == []


def test_progress_reported_by_A_changes_only_As_state(both: Api) -> None:
    assert both.book("alice").status_code == 200
    assert both.book("bob").status_code == 200
    request = {
        "day": DAY,
        "reports": [{"issue_id": "demo-1", "remaining_percent": 40}],
    }
    proposal = both.client.post(
        "/v1/progress", json=request, headers=both.headers("alice")
    )
    assert proposal.status_code == 200

    done = both.client.post(
        "/v1/progress",
        json=request
        | {
            "confirm": True,
            "actions": proposal.json()["actions"],
            "approval_id": proposal.json()["approval_id"],
        },
        headers=both.headers("alice"),
    )

    assert done.status_code == 200, done.text
    store = both.app.state.store
    assert store.get_remaining(both.user_id("alice")) == {"demo-1": 40}
    assert store.get_remaining(both.user_id("bob")) == {}
    assert store.get_log(both.user_id("bob"), PLANNED_DAY) == []


# Issue-status visibility


def test_issue_status_control_A_asks_about_an_issue_B_planned(both: Api) -> None:
    assert both.book("bob").status_code == 200

    response = both.issue_status("alice", "demo-1")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "answered"
    assert body["owner"] == "bob"
    assert body["issue"]["issue_id"] == "demo-1"


@pytest.fixture
def secret_plan(both: Api) -> Api:
    """B's tracker holds issue J, which A's connection cannot see; B plans a
    day with it."""
    Accounts("bob").tracker.issues.append(SECRET_ISSUE)
    booked = both.book("bob")
    assert booked.status_code == 200
    assert SECRET_ISSUE.id in booked.json()["created"]
    return both


def test_an_issue_A_cannot_see_gets_the_response_of_a_nonexistent_id_and_the_store_is_not_queried(
    secret_plan: Api,
) -> None:
    spy = Spy(secret_plan.app.state.store)
    secret_plan.app.state.store = spy

    hidden = secret_plan.issue_status("alice", SECRET_ISSUE.id)
    missing = secret_plan.issue_status("alice", NO_SUCH_ISSUE)

    assert hidden.status_code == missing.status_code == 404
    assert hidden.json() == missing.json()
    assert SECRET_ISSUE.id not in hidden.text
    assert spy.calls == []


def test_the_same_holds_for_a_nonexistent_title_and_one_only_B_can_see(
    secret_plan: Api,
) -> None:
    spy = Spy(secret_plan.app.state.store)
    secret_plan.app.state.store = spy

    def by_title(title: str) -> Any:
        return secret_plan.client.get(
            "/v1/issue-status",
            params={"title": title},
            headers=secret_plan.headers("alice"),
        )

    hidden, missing = by_title("secret roadmap"), by_title("no such title")

    assert hidden.status_code == missing.status_code == 404
    assert hidden.json() == missing.json()
    assert spy.calls == []


def test_asked_by_title_A_never_gets_an_ambiguous_match_listing_J(
    secret_plan: Api,
) -> None:
    # "the" is in all three of A's issues and in J's title: B would see four.
    response = secret_plan.client.get(
        "/v1/issue-status",
        params={"title": "the"},
        headers=secret_plan.headers("alice"),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ambiguous"
    assert [match["issue_id"] for match in body["matches"]] == [
        "demo-1",
        "demo-2",
        "demo-3",
    ]
    assert SECRET_ISSUE.id not in response.text
    assert SECRET_ISSUE.title not in response.text


def test_a_user_with_no_trello_connection_gets_reconnect_required_for_trello(
    api: Api,
) -> None:
    api.sign_in("carol")
    before = provider_calls()

    response = api.issue_status("carol")

    assert response.status_code == 409
    body = response.json()
    assert body["failed_step"] == "find_issue"
    assert body["error"]["code"] == "reconnect_required"
    assert body["error"]["details"]["provider"] == "trello"
    assert provider_calls() == before


# Reconnect checks before provider calls


def test_with_As_calendar_needing_a_reconnect_confirm_is_409_on_validate_and_nothing_is_called(
    both: Api,
) -> None:
    request = confirm_request(both, "alice")
    alice = Accounts("alice")
    before = provider_calls()
    both.service._repository.mark_reconnect_required(
        both.user_id("alice"), "google_calendar", both.clock()
    )

    response = confirm(both, "alice", request)

    assert response.status_code == 409
    body = response.json()
    assert body["failed_step"] == "validate"
    assert body["error"]["code"] == "reconnect_required"
    assert body["error"]["details"]["provider"] == "google_calendar"
    assert body["created"] == {}
    assert provider_calls() == before
    assert alice.calendar.events == {}
    assert alice.storage.files == {}


# Concurrency: one write operation per user at a time


class BlockedCreate:
    """Makes an account's calendar `create` wait, so a request can be held
    mid-run: `entered` is set when a create starts, and it finishes once
    `release` is set."""

    def __init__(self, calendar: InMemoryCalendarService) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        original = calendar.create

        def create(request: CreateEvent) -> Event:
            self.entered.set()
            assert self.release.wait(timeout=10), "never released"
            return original(request)

        calendar.create = create  # type: ignore[method-assign]


@contextmanager
def running(work: Callable[[], Any]) -> Iterator[list[Any]]:
    """Run `work` in a thread; its result is in the list once the block ends."""
    results: list[Any] = []
    thread = threading.Thread(target=lambda: results.append(work()))
    thread.start()
    try:
        yield results
    finally:
        thread.join(timeout=15)
        assert not thread.is_alive()


def test_two_simultaneous_confirms_by_A_one_succeeds_and_one_is_request_in_progress(
    both: Api,
) -> None:
    alice = Accounts("alice")
    request = confirm_request(both, "alice")
    blocked = BlockedCreate(alice.calendar)

    with running(lambda: confirm(both, "alice", request)) as first:
        assert blocked.entered.wait(timeout=10)
        second = confirm(both, "alice", request)
        blocked.release.set()

    assert second.status_code == 409
    body = second.json()
    assert body["failed_step"] == "validate"
    assert body["error"]["code"] == "request_in_progress"
    assert body["error"]["retryable"] is True
    assert body["error"]["may_have_applied"] is False
    assert body["created"] == {}
    assert first[0].status_code == 200
    # Exactly one set of events, and one doc.
    assert len(alice.calendar.events) == 3
    assert list(alice.storage.files) == [DOC]


def test_simultaneous_confirms_by_A_and_B_both_succeed(both: Api) -> None:
    alice, bob = Accounts("alice"), Accounts("bob")
    alices, bobs = confirm_request(both, "alice"), confirm_request(both, "bob")
    blocked = BlockedCreate(alice.calendar)

    with running(lambda: confirm(both, "alice", alices)) as first:
        assert blocked.entered.wait(timeout=10)
        second = confirm(both, "bob", bobs)  # while A's run is held mid-way
        blocked.release.set()

    assert second.status_code == 200, second.text
    assert first[0].status_code == 200, first[0].text
    assert len(alice.calendar.events) == len(bob.calendar.events) == 3


def test_a_progress_confirm_is_refused_while_the_same_users_focus_day_runs(
    both: Api,
) -> None:
    alice = Accounts("alice")
    request = confirm_request(both, "alice")
    blocked = BlockedCreate(alice.calendar)
    progress = {
        "day": DAY,
        "reports": [{"issue_id": "demo-1", "remaining_percent": 50}],
        "confirm": True,
        "actions": [
            {"type": "record_remaining", "issue_id": "demo-1", "remaining_percent": 50}
        ],
    }

    with running(lambda: confirm(both, "alice", request)) as first:
        assert blocked.entered.wait(timeout=10)
        refused = both.client.post(
            "/v1/progress", json=progress, headers=both.headers("alice")
        )
        # Proposals write nothing, so they take no lock.
        proposal = both.client.post(
            "/v1/progress",
            json=progress | {"confirm": False, "actions": None},
            headers=both.headers("alice"),
        )
        blocked.release.set()

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "request_in_progress"
    assert refused.json()["failed_step"] == "validate"
    assert proposal.status_code != 409
    assert first[0].status_code == 200


def test_a_proposal_takes_no_lock_while_a_confirm_runs(both: Api) -> None:
    alice = Accounts("alice")
    request = confirm_request(both, "alice")
    blocked = BlockedCreate(alice.calendar)

    with running(lambda: confirm(both, "alice", request)) as first:
        assert blocked.entered.wait(timeout=10)
        proposal = both.focus_day("alice")
        blocked.release.set()

    assert proposal.status_code == 200
    assert proposal.json()["status"] == "proposed"
    assert first[0].status_code == 200


def test_the_lock_is_released_when_a_confirm_fails(both: Api) -> None:
    alice = Accounts("alice")
    request = confirm_request(both, "alice")
    alice.calendar.failures.fail(
        "create",
        CalendarError(CalendarCode.PROVIDER_UNAVAILABLE, "down", retryable=True),
    )

    failed = confirm(both, "alice", request)
    # The failed confirm used its approval: the retry proposes again.
    retried = confirm(both, "alice", confirm_request(both, "alice"))

    assert failed.status_code == 502
    assert retried.status_code == 200, retried.text


# The unauthenticated path never reaches the lock or a provider


def test_a_request_with_no_session_changes_nothing(both: Api) -> None:
    before = provider_calls()
    store = both.app.state.store

    response = both.client.post("/v1/focus-day", json={"day": DAY, "confirm": True})

    assert response.status_code == 401
    assert provider_calls() == before
    assert store.get_plan(both.user_id("alice"), PLANNED_DAY) is None
