"""POST /v1/focus-day end to end, with the in-memory providers.

The caller is signed in and has connected each provider to a fake account
(tests/app_support.py); the fake connectors are chosen through the same
*_CONNECTOR variables as the real ones. Failures are injected per step
through each fake account's FailureSchedule. A booking is two calls, propose
then confirm (`Service.book`); a failure meant for the confirm call is
injected between the two (`Service.propose`, then `Service.confirm`).
"""

import copy
import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import date
from typing import Any

import pytest
from calendar_contract import CalendarError
from calendar_contract import ErrorCode as CalendarCode
from cloud_storage_api import (
    PermissionDeniedError,
    ProviderError,
    ProviderUnavailableError,
)
from fastapi.testclient import TestClient
from issue_tracker_contract.errors import ErrorCode, ServiceError
from issue_tracker_contract.models import MAX_LIST_LIMIT, Issue

from ospsd_team4_product.connections.connector import PROVIDERS
from ospsd_team4_product.fakes import (
    InMemoryCalendarService,
    InMemoryDocumentStorage,
    InMemoryIssueProvider,
    InMemoryStateStore,
)
from ospsd_team4_product.main import app
from ospsd_team4_product.store import CalendarBlock, StoreError
from tests import app_support
from tests.app_support import FAKES

__all__ = ["FAKES"]

REQUEST: dict[str, Any] = {
    "day": "2026-11-18",
    "timezone": "America/New_York",
    "working_window": {"start": "09:00", "end": "17:00"},
    "busy": [
        {"start": "2026-11-18T10:00:00-05:00", "end": "2026-11-18T11:00:00-05:00"}
    ],
    "default_minutes": 90,
    "replay": None,
}
DOC_PATH = "/standup-2026-11-18.md"
SECRET = "token=sk-live-SECRET"


class Service:
    """A running app, signed in as tyler, whose three connections are to the
    fake accounts `tyler-<provider>`; `tracker`, `calendar` and `storage`
    are those accounts' in-memory data."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.approval_id = ""
        app = client.app
        app_support.bind_clock(app)
        self.sign_in()
        self.user_id = self.session.user_id
        app_support.connect_all(app, self.user_id, "tyler")
        tracker = app_support.account("trello", "tyler-trello")
        calendar = app_support.account("google_calendar", "tyler-google_calendar")
        storage = app_support.account("dropbox", "tyler-dropbox")
        assert isinstance(tracker, InMemoryIssueProvider)
        assert isinstance(calendar, InMemoryCalendarService)
        assert isinstance(storage, InMemoryDocumentStorage)
        store = app.state.store  # type: ignore[attr-defined]
        assert isinstance(store, InMemoryStateStore)
        self.tracker = tracker
        self.calendar = calendar
        self.storage = storage
        self.store = store

    def connection_ids(self) -> dict[str, str]:
        """The ids of the caller's current connections (what a replay carries)."""
        service = self.client.app.state.connections  # type: ignore[attr-defined]
        records = {p: service.record(self.user_id, p) for p in PROVIDERS}
        return {provider: str(record.id) for provider, record in records.items()}

    def sign_in(self) -> None:
        """A new session at the app's current time (sessions expire)."""
        self.session = app_support.sign_in(self.client.app)
        self.client.headers.update(self.session.headers)

    def post(self, body: dict[str, Any]) -> Any:
        return self.client.post("/v1/focus-day", json=body)

    def propose(self, body: dict[str, Any]) -> Any:
        """Send `body` without `confirm`; it must come back as a proposal."""
        response = self.post(body)
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "proposed"
        self.approval_id = response.json()["approval_id"]
        return response

    def confirm(
        self, body: dict[str, Any], plan: dict[str, Any], approval_id: str | None = None
    ) -> Any:
        """Send `body` again, confirming `plan` with the latest proposal's
        approval (or `approval_id`)."""
        return self.post(confirmed(body, plan, approval_id or self.approval_id))

    def book(self, body: dict[str, Any]) -> Any:
        """Propose, then confirm the proposed plan unchanged."""
        return self.confirm(body, self.propose(body).json()["plan"])


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> Iterator[Service]:
    for name, value in FAKES.items():
        monkeypatch.setenv(name, value)
    with TestClient(app) as client:
        yield Service(client)


def confirmed(
    body: dict[str, Any], plan: dict[str, Any], approval_id: str
) -> dict[str, Any]:
    """The confirm request for a proposal of `body` whose plan was `plan` and
    whose approval was `approval_id`."""
    return body | {"confirm": True, "approved_plan": plan, "approval_id": approval_id}


def replay_of(body: dict[str, Any]) -> dict[str, Any]:
    """The request a caller sends to retry: the same input plus `replay`."""
    return REQUEST | {
        "confirm": True,
        "replay": {
            "plan": body["plan"],
            "created": body["created"],
            "connection_ids": body["connection_ids"],
        },
    }


def statuses(body: dict[str, Any]) -> dict[str, str]:
    return {step["name"]: step["status"] for step in body["steps"]}


# Success


def test_success_books_every_block_and_writes_the_doc(service: Service) -> None:
    response = service.book(REQUEST)

    assert response.status_code == 200
    body = response.json()
    assert body == {
        "status": "ok",
        "steps": [
            {"name": "validate", "status": "ok", "error": None},
            {"name": "check_doc", "status": "ok", "error": None},
            {"name": "list_issues", "status": "ok", "error": None},
            {"name": "plan", "status": "ok", "error": None},
            {"name": "create_events", "status": "ok", "error": None},
            {"name": "write_standup_doc", "status": "ok", "error": None},
            {"name": "save_plan", "status": "ok", "error": None},
        ],
        "plan": {
            "blocks": [
                {
                    "issue_id": "demo-1",
                    "title": "Draft the design doc",
                    "start": "2026-11-18T11:00:00-05:00",
                    "end": "2026-11-18T12:30:00-05:00",
                },
                {
                    "issue_id": "demo-2",
                    "title": "Review the partner integration",
                    "start": "2026-11-18T12:30:00-05:00",
                    "end": "2026-11-18T14:00:00-05:00",
                },
                {
                    "issue_id": "demo-3",
                    "title": "Write the standup summary",
                    "start": "2026-11-18T14:00:00-05:00",
                    "end": "2026-11-18T15:30:00-05:00",
                },
            ],
            "unscheduled": [],
        },
        "created": {
            "demo-1": "fake-event-1",
            "demo-2": "fake-event-2",
            "demo-3": "fake-event-3",
        },
        "doc": {"path": DOC_PATH, "id": "fake-file-1"},
        "issues_truncated": False,
        "skipped_issues": [],
        "connection_ids": service.connection_ids(),
        "failed_step": None,
    }
    assert (
        service.calendar.events["fake-event-1"].title == "Focus: Draft the design doc"
    )
    doc = service.storage.files[DOC_PATH].decode()
    assert doc.startswith("# Standup: tyler, 2026-11-18\n")
    assert "- 11:00-12:30 `demo-1` Draft the design doc" in doc


def test_partial_fit_is_a_success(service: Service) -> None:
    response = service.book(REQUEST | {"busy": [], "default_minutes": 240})

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert [block["issue_id"] for block in body["plan"]["blocks"]] == [
        "demo-1",
        "demo-2",
    ]
    assert body["plan"]["unscheduled"] == [
        {"issue_id": "demo-3", "reason": "no_free_slot"}
    ]
    assert list(body["created"]) == ["demo-1", "demo-2"]
    assert "- `demo-3`: no free slot" in service.storage.files[DOC_PATH].decode()


def test_defaults_come_from_configuration(service: Service) -> None:
    response = service.post({"day": "2026-11-18"})

    assert response.status_code == 200
    blocks = response.json()["plan"]["blocks"]
    assert blocks[0]["start"] == "2026-11-18T09:00:00-05:00"
    assert blocks[0]["end"] == "2026-11-18T10:30:00-05:00"


def test_more_than_100_issues_plans_the_newest_100_and_says_so(
    service: Service,
) -> None:
    service.tracker.issues = [
        Issue(id=f"issue-{n:03}", title=f"Issue {n}") for n in range(130)
    ]

    response = service.book(REQUEST | {"busy": [], "default_minutes": 1})

    assert response.status_code == 200
    body = response.json()
    assert body["issues_truncated"] is True
    planned = {block["issue_id"] for block in body["plan"]["blocks"]} | {
        item["issue_id"] for item in body["plan"]["unscheduled"]
    }
    assert planned == {f"issue-{n:03}" for n in range(MAX_LIST_LIMIT)}


def test_truncation_is_reported_on_a_failure_after_list_issues(
    service: Service,
) -> None:
    service.tracker.issues = [
        Issue(id=f"issue-{n:03}", title=f"Issue {n}") for n in range(MAX_LIST_LIMIT)
    ]
    service.calendar.failures.fail(
        "create",
        CalendarError(CalendarCode.PROVIDER_UNAVAILABLE, "down", retryable=True),
    )

    body = service.book(REQUEST).json()

    assert body["failed_step"] == "create_events"
    assert body["issues_truncated"] is True


# Propose: reads only, books nothing


READ_STEPS_OK = {
    "validate": "ok",
    "check_doc": "ok",
    "list_issues": "ok",
    "plan": "ok",
    "create_events": "skipped",
    "write_standup_doc": "skipped",
    "save_plan": "skipped",
}


def assert_nothing_written(service: Service) -> None:
    assert service.calendar.events == {}
    assert service.calendar.failures.calls("create") == 0
    assert service.storage.files == {}
    assert service.store.get_plan(service.user_id, DAY) is None
    assert service.store.failures.calls("save_plan") == 0


def test_a_request_without_confirm_is_a_proposal(service: Service) -> None:
    response = service.post(REQUEST)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "proposed"
    assert statuses(body) == READ_STEPS_OK
    assert all(step["error"] is None for step in body["steps"])
    assert [block["issue_id"] for block in body["plan"]["blocks"]] == [
        "demo-1",
        "demo-2",
        "demo-3",
    ]
    assert body["plan"]["blocks"][0]["start"] == "2026-11-18T11:00:00-05:00"
    assert body["issues_truncated"] is False
    assert set(body) == {
        "status",
        "steps",
        "plan",
        "doc_preview",
        "calendar_titles",
        "approval_id",
        "issues_truncated",
        "skipped_issues",
    }
    assert body["doc_preview"].startswith("# Standup:")
    assert "demo-1" in body["doc_preview"]
    uuid.UUID(body["approval_id"])


def test_confirm_false_is_a_proposal(service: Service) -> None:
    body = service.post(REQUEST | {"confirm": False}).json()

    assert body["status"] == "proposed"


def test_a_proposal_books_writes_and_saves_nothing(service: Service) -> None:
    service.propose(REQUEST)

    assert_nothing_written(service)


def test_two_identical_proposals_differ_only_in_their_approval(
    service: Service,
) -> None:
    first = service.propose(REQUEST).json()
    second = service.propose(REQUEST).json()

    assert first.pop("approval_id") != second.pop("approval_id")
    assert second == first
    assert_nothing_written(service)


def test_a_proposal_reports_truncation(service: Service) -> None:
    service.tracker.issues = [
        Issue(id=f"issue-{n:03}", title=f"Issue {n}") for n in range(130)
    ]

    body = service.propose(REQUEST | {"busy": [], "default_minutes": 1}).json()

    assert body["issues_truncated"] is True


def test_a_failed_proposal_writes_nothing(service: Service) -> None:
    service.tracker.failures.fail(
        "list_issues",
        ServiceError(ErrorCode.PROVIDER_ERROR, "The issue tracker is unavailable"),
    )

    response = service.post(REQUEST)

    assert response.status_code == 502
    assert response.json()["failed_step"] == "list_issues"
    assert_nothing_written(service)


# Confirm: books exactly the approved plan


def test_confirming_the_proposed_plan_books_it(service: Service) -> None:
    approved = service.propose(REQUEST).json()["plan"]

    response = service.confirm(REQUEST, approved)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert set(statuses(body).values()) == {"ok"}
    assert body["plan"] == approved
    # The events, the doc and the saved plan are the approved blocks.
    events = [
        service.calendar.events[body["created"][b["issue_id"]]]
        for b in approved["blocks"]
    ]
    assert [(e.title, e.start, e.end) for e in events] == [
        (f"Focus: {b['title']}", b["start"], b["end"]) for b in approved["blocks"]
    ]
    assert len(service.calendar.events) == len(approved["blocks"])
    doc = service.storage.files[DOC_PATH].decode()
    for block in approved["blocks"]:
        assert f"`{block['issue_id']}` {block['title']}" in doc
    saved = service.store.get_plan(service.user_id, DAY)
    assert saved is not None
    assert [(b.issue_id, b.title, b.start, b.end) for b in saved] == [
        (b["issue_id"], b["title"], b["start"], b["end"]) for b in approved["blocks"]
    ]
    assert saved == saved_blocks(body)


def test_confirming_a_plan_with_unscheduled_issues(service: Service) -> None:
    request = REQUEST | {"busy": [], "default_minutes": 240}
    approved = service.propose(request).json()["plan"]
    assert approved["unscheduled"] == [{"issue_id": "demo-3", "reason": "no_free_slot"}]

    body = service.confirm(request, approved).json()

    assert body["status"] == "ok"
    assert body["plan"] == approved


def test_confirm_without_approved_plan_is_rejected(service: Service) -> None:
    assert_rejected(service, REQUEST | {"confirm": True}, "approved_plan")
    assert_nothing_written(service)


def _edit_first_block_time(plan: dict[str, Any]) -> None:
    plan["blocks"][0]["start"] = "2026-11-18T11:30:00-05:00"


def _remove_last_block(plan: dict[str, Any]) -> None:
    plan["blocks"].pop()


def _edit_first_block_title(plan: dict[str, Any]) -> None:
    plan["blocks"][0]["title"] = "Something else"


def _reorder_blocks(plan: dict[str, Any]) -> None:
    plan["blocks"].reverse()


@pytest.mark.parametrize(
    "edit",
    [
        _edit_first_block_time,
        _remove_last_block,
        _edit_first_block_title,
        _reorder_blocks,
    ],
)
def test_an_edited_approved_plan_is_rejected(service: Service, edit: Any) -> None:
    proposed = service.propose(REQUEST).json()["plan"]
    approved = copy.deepcopy(proposed)
    edit(approved)
    reads = service.tracker.failures.calls("list_issues")

    response = service.confirm(REQUEST, approved)

    # The edit is a different request from the one proposed (approvals.py).
    assert_request_changed(service, response, reads)
    # Its approval is still good for the plan that was proposed.
    assert service.confirm(REQUEST, proposed).status_code == 200


def test_an_issue_added_after_the_proposal_is_rejected(service: Service) -> None:
    approved = service.propose(REQUEST).json()["plan"]
    service.tracker.issues.append(Issue(id="demo-4", title="A new issue"))

    response = service.confirm(REQUEST, approved)

    current = service.propose(REQUEST).json()["plan"]
    assert "demo-4" in [block["issue_id"] for block in current["blocks"]]
    assert_plan_changed(service, response, current)


def test_an_issue_closed_after_the_proposal_is_rejected(service: Service) -> None:
    approved = service.propose(REQUEST).json()["plan"]
    service.tracker.issues = service.tracker.issues[:2]

    response = service.confirm(REQUEST, approved)

    assert_plan_changed(service, response, service.propose(REQUEST).json()["plan"])


def test_an_unscheduled_issue_added_after_the_proposal_is_rejected(
    service: Service,
) -> None:
    """A new issue that does not fit still changes what the owner approved."""
    request = REQUEST | {"busy": [], "default_minutes": 240}
    approved = service.propose(request).json()["plan"]
    service.tracker.issues.append(Issue(id="demo-4", title="A new issue"))

    response = service.confirm(request, approved)

    assert response.status_code == 412
    assert response.json()["plan"]["blocks"] == approved["blocks"]
    assert_nothing_written(service)


def test_the_plan_in_a_412_can_be_reviewed_and_confirmed(service: Service) -> None:
    approved = service.propose(REQUEST).json()["plan"]
    service.tracker.issues.append(Issue(id="demo-4", title="A new issue"))
    rejected = service.confirm(REQUEST, approved).json()

    # The approval was used up, so the new plan is proposed again to be
    # approved: the 412 shows the same plan.
    reproposed = service.propose(REQUEST).json()
    assert reproposed["plan"] == rejected["plan"]
    body = service.confirm(REQUEST, rejected["plan"]).json()

    assert body["status"] == "ok"
    assert "demo-4" in body["created"]


def test_the_plan_in_a_412_cannot_be_replayed(service: Service) -> None:
    """Replay skips the approval check, so it must not book the new plan."""
    approved = service.propose(REQUEST).json()["plan"]
    service.tracker.issues.append(Issue(id="demo-4", title="A new issue"))
    rejected = service.confirm(REQUEST, approved).json()

    assert_replay_refused(service, replay_of(rejected))
    assert_nothing_written(service)


def test_a_run_that_booked_nothing_is_confirmed_again_not_replayed(
    service: Service,
) -> None:
    service.calendar.failures.fail(
        "create",
        CalendarError(CalendarCode.PROVIDER_UNAVAILABLE, "down", retryable=True),
    )
    first = service.book(REQUEST).json()
    assert first["failed_step"] == "create_events"
    assert first["created"] == {}

    assert_replay_refused(service, replay_of(first))
    body = service.book(REQUEST).json()

    assert body["status"] == "ok"
    assert len(body["created"]) == len(body["plan"]["blocks"]) == 3


def test_a_plan_with_no_blocks_can_be_replayed_with_no_events(
    service: Service,
) -> None:
    """A booked day has no event to name, so its save can still be retried."""
    request = REQUEST | {
        "busy": [
            {"start": "2026-11-18T00:00:00-05:00", "end": "2026-11-19T00:00:00-05:00"}
        ]
    }
    service.store.failures.fail("save_plan", StoreError("down"))
    first = service.book(request).json()
    assert first["failed_step"] == "save_plan"
    assert first["plan"]["blocks"] == []

    body = service.post(replay_of(first) | {"busy": request["busy"]}).json()

    assert body["status"] == "ok"
    assert service.store.get_plan(service.user_id, DAY) == ()


def assert_replay_refused(service: Service, body: dict[str, Any]) -> None:
    """A 422 on `replay.created`, with no provider called for it."""
    reads = service.tracker.failures.calls("list_issues")
    creates = service.calendar.failures.calls("create")
    response = service.post(body)

    assert response.status_code == 422
    result = response.json()
    assert result["failed_step"] == "validate"
    assert [d["field"] for d in result["error"]["details"]] == ["replay.created"]
    assert service.tracker.failures.calls("list_issues") == reads
    assert service.calendar.failures.calls("create") == creates


def assert_request_changed(service: Service, response: Any, reads: int) -> None:
    """A 412 on `validate`: the confirm differs from the proposal. Nothing was
    read (the tracker was read `reads` times before) or written."""
    assert response.status_code == 412
    body = response.json()
    assert body["failed_step"] == "validate"
    assert body["error"]["code"] == "precondition_failed"
    assert body["error"]["message"] == (
        "The request changed since you reviewed this plan"
    )
    assert body["plan"] is None
    assert service.tracker.failures.calls("list_issues") == reads
    assert_nothing_written(service)


# Issues another user planned recently are skipped (a recent plan is a claim)

BOB_BLOCK = CalendarBlock(
    issue_id="demo-2",
    title="Review the PR",
    start="2026-11-10T09:00:00-05:00",
    end="2026-11-10T10:30:00-05:00",
    event_id="bob-event",
)


def bob_plans(service: Service, day: date, issue_id: str = "demo-2") -> uuid.UUID:
    """Another signed-in user, bob, saves a plan with `issue_id` on `day`."""
    bob = app_support.sign_in(service.client.app, sub="user_bob", name="bob").user_id
    service.store.save_plan(bob, day, [replace(BOB_BLOCK, issue_id=issue_id)])
    return bob


def proposed_ids(body: dict[str, Any]) -> list[str]:
    return [block["issue_id"] for block in body["plan"]["blocks"]]


def test_an_issue_another_user_planned_recently_is_skipped(service: Service) -> None:
    bob_plans(service, date(2026, 11, 17))

    body = service.propose(REQUEST).json()

    assert proposed_ids(body) == ["demo-1", "demo-3"]
    assert body["plan"]["unscheduled"] == []
    assert body["skipped_issues"] == [
        {
            "issue_id": "demo-2",
            "title": "Review the partner integration",
            "owner": "bob",
            "day": "2026-11-17",
        }
    ]


def test_skipped_issues_are_in_tracker_order_with_the_newest_plan_per_issue(
    service: Service,
) -> None:
    bob_plans(service, date(2026, 11, 16), "demo-3")
    bob_plans(service, date(2026, 11, 17), "demo-1")
    carol = app_support.sign_in(service.client.app, sub="user_carol", name="carol")
    service.store.save_plan(
        carol.user_id, date(2026, 11, 17), [replace(BOB_BLOCK, issue_id="demo-3")]
    )

    body = service.propose(REQUEST).json()

    assert [
        (item["issue_id"], item["owner"], item["day"])
        for item in body["skipped_issues"]
    ] == [("demo-1", "bob", "2026-11-17"), ("demo-3", "carol", "2026-11-17")]
    assert proposed_ids(body) == ["demo-2"]


def test_the_owner_is_a_display_name_not_a_user_id(service: Service) -> None:
    bob = bob_plans(service, date(2026, 11, 17))

    body = service.propose(REQUEST).json()

    assert str(bob) not in service.client.post("/v1/focus-day", json=REQUEST).text
    assert body["skipped_issues"][0]["owner"] == "bob"


def test_the_callers_own_plans_never_cause_a_skip(service: Service) -> None:
    service.store.save_plan(
        service.user_id, date(2026, 11, 17), [replace(BOB_BLOCK, issue_id="demo-2")]
    )

    body = service.propose(REQUEST).json()

    assert proposed_ids(body) == ["demo-1", "demo-2", "demo-3"]
    assert body["skipped_issues"] == []


def test_the_claim_window_is_seven_days_by_default(service: Service) -> None:
    # The request day is 2026-11-18: 11-11 is exactly 7 days before, 11-10 is 8.
    bob_plans(service, date(2026, 11, 11), "demo-1")
    bob_plans(service, date(2026, 11, 10), "demo-2")

    body = service.propose(REQUEST).json()

    assert [item["issue_id"] for item in body["skipped_issues"]] == ["demo-1"]
    assert proposed_ids(body) == ["demo-2", "demo-3"]


def test_a_future_plan_by_another_user_causes_a_skip(service: Service) -> None:
    bob_plans(service, date(2026, 11, 25))

    body = service.propose(REQUEST).json()

    assert [item["issue_id"] for item in body["skipped_issues"]] == ["demo-2"]
    assert body["skipped_issues"][0]["day"] == "2026-11-25"


@pytest.fixture
def two_day_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAIM_WINDOW_DAYS", "2")


def test_the_claim_window_is_configurable(
    two_day_window: None, service: Service
) -> None:
    bob_plans(service, date(2026, 11, 16), "demo-1")
    bob_plans(service, date(2026, 11, 15), "demo-2")

    body = service.propose(REQUEST).json()

    assert [item["issue_id"] for item in body["skipped_issues"]] == ["demo-1"]
    assert proposed_ids(body) == ["demo-2", "demo-3"]


def test_confirm_after_another_user_claims_an_issue_is_rejected(
    service: Service,
) -> None:
    approved = service.propose(REQUEST).json()["plan"]
    assert "demo-2" in [block["issue_id"] for block in approved["blocks"]]
    bob_plans(service, date(2026, 11, 17))

    response = service.confirm(REQUEST, approved)

    current = service.propose(REQUEST).json()
    assert "demo-2" not in proposed_ids(current)
    # Bob's own save_plan call is in the store's counters, so
    # assert_nothing_written does not apply; check what Tyler would have booked.
    assert response.status_code == 412
    body = response.json()
    assert body["failed_step"] == "plan"
    assert body["error"]["message"] == "The plan changed since you reviewed it"
    assert body["plan"] == current["plan"]
    assert service.calendar.events == {}
    assert service.storage.files == {}
    assert service.store.get_plan(service.user_id, DAY) is None


def test_a_store_failure_in_the_claim_lookup_fails_the_plan_step(
    service: Service,
) -> None:
    service.store.failures.fail(
        "find_issues_planned_by_others", StoreError(SECRET, cause="PoolTimeout")
    )

    response = service.post(REQUEST)

    assert response.status_code == 500
    body = response.json()
    assert body["failed_step"] == "plan"
    assert body["error"]["code"] == "internal_error"
    assert body["error"]["retryable"] is True
    assert SECRET not in response.text
    assert body["skipped_issues"] is None
    assert service.calendar.events == {}
    assert service.storage.files == {}


def assert_plan_changed(service: Service, response: Any, current: Any) -> None:
    """A 412 on `plan`, carrying the recomputed plan, with nothing written."""
    assert response.status_code == 412
    body = response.json()
    assert body["status"] == "failed"
    assert body["failed_step"] == "plan"
    assert body["error"] == {
        "code": "precondition_failed",
        "message": "The plan changed since you reviewed it",
        "details": None,
        "step": "plan",
        "retryable": False,
        "may_have_applied": False,
    }
    assert statuses(body) == READ_STEPS_OK | {"plan": "failed"}
    assert body["plan"] == current
    assert body["created"] == {}
    assert body["doc"] is None
    assert_nothing_written(service)


# How confirm, approved_plan and replay combine


def test_replay_without_confirm_is_rejected(service: Service) -> None:
    first = service.book(REQUEST).json()
    replay = replay_of(first)
    del replay["confirm"]
    events = dict(service.calendar.events)
    gets = service.calendar.failures.calls("get")

    response = service.post(replay)

    assert response.status_code == 422
    body = response.json()
    assert body["failed_step"] == "validate"
    assert [d["field"] for d in body["error"]["details"]] == ["confirm"]
    assert service.calendar.events == events
    assert service.calendar.failures.calls("get") == gets


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"approved_plan": {"blocks": [], "unscheduled": []}}, "approved_plan"),
        (
            {
                "confirm": True,
                "approved_plan": {"blocks": [], "unscheduled": []},
                "replay": {
                    "plan": {"blocks": [], "unscheduled": []},
                    "connection_ids": {},
                },
            },
            "approved_plan",
        ),
        (
            {
                "confirm": True,
                "approval_id": str(uuid.uuid4()),
                "replay": {
                    "plan": {"blocks": [], "unscheduled": []},
                    "connection_ids": {},
                },
            },
            "approval_id",
        ),
        ({"approval_id": str(uuid.uuid4())}, "approval_id"),
        (
            {"confirm": True, "approved_plan": {"blocks": [], "unscheduled": []}},
            "approval_id",
        ),
        ({"confirm": True, "approval_id": "not-a-uuid"}, "approval_id"),
        ({"confirm": "yes"}, "confirm"),
        ({"confirm": 1}, "confirm"),
        (
            {"confirm": True, "approved_plan": {"blocks": []}},
            "approved_plan.unscheduled",
        ),
    ],
)
def test_invalid_approval_fields_are_rejected(
    service: Service, change: dict[str, Any], field: str
) -> None:
    assert_rejected(service, REQUEST | change, field)
    assert_nothing_written(service)


# The same request sent again without `replay` (F5)


def test_same_request_again_is_rejected_before_any_event(service: Service) -> None:
    # Two proposals, so both approvals exist while only one run can book.
    spare = service.propose(REQUEST).json()["approval_id"]
    first = service.book(REQUEST).json()
    doc = service.storage.files[DOC_PATH]
    listed = service.tracker.failures.calls("list_issues")

    response = service.confirm(REQUEST, first["plan"], spare)

    assert response.status_code == 412
    body = response.json()
    assert body["status"] == "failed"
    assert body["failed_step"] == "check_doc"
    assert body["plan"] is None
    assert body["created"] == {}
    assert body["issues_truncated"] is None
    assert body["skipped_issues"] is None
    assert body["error"] == {
        "code": "precondition_failed",
        "message": (
            "A standup doc already exists for this day; "
            "replay the earlier response instead"
        ),
        "details": None,
        "step": "check_doc",
        "retryable": False,
        "may_have_applied": False,
    }
    assert statuses(body) == {
        "validate": "ok",
        "check_doc": "failed",
        "list_issues": "skipped",
        "plan": "skipped",
        "create_events": "skipped",
        "write_standup_doc": "skipped",
        "save_plan": "skipped",
    }
    # Only run 1's events exist, and its doc is untouched.
    assert set(service.calendar.events) == set(first["created"].values())
    assert service.storage.files[DOC_PATH] == doc
    assert service.tracker.failures.calls("list_issues") == listed


def test_proposing_a_booked_day_is_rejected(service: Service) -> None:
    """The proposal already says the day cannot be booked again."""
    service.book(REQUEST)

    response = service.post(REQUEST)

    assert response.status_code == 412
    body = response.json()
    assert body["failed_step"] == "check_doc"
    assert body["plan"] is None
    assert statuses(body)["list_issues"] == "skipped"


def test_a_doc_written_by_anyone_stops_the_run(service: Service) -> None:
    proposal = service.propose(REQUEST).json()
    service.storage.create(DOC_PATH, b"old")

    response = service.confirm(REQUEST, proposal["plan"])

    assert response.status_code == 412
    assert response.json()["failed_step"] == "check_doc"
    assert service.calendar.events == {}
    assert service.storage.files[DOC_PATH] == b"old"


def test_another_day_is_not_affected(service: Service) -> None:
    assert service.book(REQUEST).status_code == 200

    other_day = service.book(REQUEST | {"day": "2026-11-19", "busy": []})

    assert other_day.status_code == 200
    assert other_day.json()["doc"]["path"] == "/standup-2026-11-19.md"
    assert set(service.storage.files) == {DOC_PATH, "/standup-2026-11-19.md"}


def test_doc_check_failure_books_nothing(service: Service) -> None:
    proposal = service.propose(REQUEST).json()
    listed = service.tracker.failures.calls("list_issues")
    service.storage.failures.fail("get_metadata", ProviderUnavailableError(SECRET))

    response = service.confirm(REQUEST, proposal["plan"])

    assert response.status_code == 502
    body = response.json()
    assert body["status"] == "failed"
    assert body["failed_step"] == "check_doc"
    assert body["error"]["code"] == "provider_error"
    assert body["error"]["retryable"] is True
    assert body["error"]["may_have_applied"] is False
    assert service.tracker.failures.calls("list_issues") == listed
    assert service.calendar.failures.calls("create") == 0
    assert SECRET not in response.text


def test_replay_over_an_existing_doc_rewrites_it(service: Service) -> None:
    first = service.book(REQUEST).json()
    service.storage.files[DOC_PATH] = b"edited"

    response = service.post(replay_of(first))

    assert response.status_code == 200
    assert statuses(response.json())["check_doc"] == "skipped"
    assert service.storage.files[DOC_PATH].startswith(b"# Standup")


# Failures, one step at a time


def test_tracker_failure(service: Service) -> None:
    proposal = service.propose(REQUEST).json()
    service.tracker.failures.fail(
        "list_issues",
        ServiceError(ErrorCode.PROVIDER_ERROR, "The issue tracker is unavailable"),
    )

    response = service.confirm(REQUEST, proposal["plan"])

    assert response.status_code == 502
    body = response.json()
    assert body["status"] == "failed"
    assert body["failed_step"] == "list_issues"
    assert body["plan"] is None
    assert body["created"] == {}
    assert body["error"] == {
        "code": "provider_error",
        "message": "The issue tracker is unavailable",
        "details": None,
        "step": "list_issues",
        "retryable": True,
        "may_have_applied": False,
    }
    assert statuses(body) == {
        "validate": "ok",
        "check_doc": "ok",
        "list_issues": "failed",
        "plan": "skipped",
        "create_events": "skipped",
        "write_standup_doc": "skipped",
        "save_plan": "skipped",
    }
    assert body["steps"][2]["error"] == body["error"]
    assert body["issues_truncated"] is None
    assert body["skipped_issues"] is None
    assert service.calendar.failures.calls("create") == 0


def test_unexpected_tracker_exception_does_not_leak(
    service: Service, caplog: pytest.LogCaptureFixture
) -> None:
    proposal = service.propose(REQUEST).json()
    service.tracker.failures.fail("list_issues", RuntimeError(SECRET))

    response = service.confirm(REQUEST, proposal["plan"])

    assert response.status_code == 502
    assert SECRET not in response.text
    assert SECRET not in caplog.text
    assert response.json()["error"]["code"] == "provider_error"


def test_calendar_failure_on_block_two_of_three(service: Service) -> None:
    service.calendar.failures.fail(
        "create",
        CalendarError(CalendarCode.PROVIDER_UNAVAILABLE, SECRET, retryable=True),
        on_call=2,
    )

    response = service.book(REQUEST)

    assert response.status_code == 502
    body = response.json()
    assert body["status"] == "partial"
    assert body["failed_step"] == "create_events"
    assert body["created"] == {"demo-1": "fake-event-1"}
    assert len(body["plan"]["blocks"]) == 3
    assert body["error"]["retryable"] is True
    assert body["error"]["may_have_applied"] is False
    assert statuses(body) == {
        "validate": "ok",
        "check_doc": "ok",
        "list_issues": "ok",
        "plan": "ok",
        "create_events": "failed",
        "write_standup_doc": "skipped",
        "save_plan": "skipped",
    }
    assert DOC_PATH not in service.storage.files
    assert SECRET not in response.text


def test_uncertain_create_is_reported_and_not_retried(service: Service) -> None:
    service.calendar.failures.fail(
        "create",
        CalendarError(CalendarCode.PROVIDER_ERROR, "timeout", retryable=False),
    )

    response = service.book(REQUEST)

    assert response.status_code == 502
    body = response.json()
    assert body["status"] == "failed"
    assert body["created"] == {}
    assert body["error"]["may_have_applied"] is True
    assert body["error"]["retryable"] is False
    assert "Check the calendar before retrying" in body["error"]["message"]
    assert service.calendar.failures.calls("create") == 1


def test_revoked_calendar_grant_needs_a_reconnect(service: Service) -> None:
    """team5-calendar reports a revoked or invalid Google grant as a
    non-retryable PROVIDER_UNAVAILABLE (#113): the user connects Google
    Calendar again. The connection itself is marked by the connector
    (tests/connectors/test_google_calendar.py)."""
    service.calendar.failures.fail(
        "create",
        CalendarError(
            CalendarCode.PROVIDER_UNAVAILABLE, "re-run authorize", retryable=False
        ),
    )

    response = service.book(REQUEST)

    assert response.status_code == 409
    body = response.json()
    assert body["error"]["code"] == "reconnect_required"
    assert body["error"]["step"] == "create_events"
    assert body["error"]["details"] == {
        "provider": "google_calendar",
        "reason": "revoked",
    }
    assert body["error"]["retryable"] is False
    assert body["created"] == {}


def test_doc_failure_after_events_is_partial(service: Service) -> None:
    service.storage.failures.fail("replace", ProviderUnavailableError(SECRET))

    response = service.book(REQUEST)

    assert response.status_code == 502
    body = response.json()
    assert body["status"] == "partial"
    assert body["failed_step"] == "write_standup_doc"
    assert len(body["created"]) == 3
    assert body["error"]["retryable"] is True
    assert body["error"]["may_have_applied"] is True
    assert statuses(body)["create_events"] == "ok"
    assert SECRET not in response.text


def test_uncertain_doc_write_is_retryable(service: Service) -> None:
    """Rewriting the doc gives the same bytes, so an uncertain write is safe to repeat."""
    service.storage.failures.fail("replace", ProviderError(SECRET))

    response = service.book(REQUEST)

    assert response.status_code == 502
    body = response.json()
    assert body["status"] == "partial"
    assert body["failed_step"] == "write_standup_doc"
    assert body["error"]["code"] == "provider_error"
    assert body["error"]["retryable"] is True
    assert body["error"]["may_have_applied"] is True
    assert SECRET not in response.text


def test_no_doc_folder_is_needed(service: Service) -> None:
    """The doc is created at the root of the user's own storage (#114), so
    there is no operator step and no "folder missing" failure: a storage with
    no folders at all takes it."""
    assert service.storage.folders == set()

    response = service.book(REQUEST)

    assert response.status_code == 200
    assert response.json()["doc"]["path"] == DOC_PATH
    assert set(service.storage.files) == {DOC_PATH}
    assert service.storage.folders == set()


def test_storage_failure_with_no_events_is_failed(service: Service) -> None:
    booked = {"start": "2026-11-18T09:00:00-05:00", "end": "2026-11-18T17:00:00-05:00"}
    service.storage.failures.fail("replace", PermissionDeniedError("denied"))

    response = service.book(REQUEST | {"busy": [booked]})

    assert response.status_code == 403
    body = response.json()
    assert body["status"] == "failed"
    assert body["error"]["code"] == "access_denied"
    assert body["plan"]["blocks"] == []
    assert len(body["plan"]["unscheduled"]) == 3


# Replay


def test_replay_skips_events_that_exist(service: Service) -> None:
    first = service.book(REQUEST).json()
    checked = service.storage.failures.calls("get_metadata")
    listed = service.tracker.failures.calls("list_issues")

    response = service.post(replay_of(first))

    assert response.status_code == 200
    body = response.json()
    assert body["created"] == first["created"]
    assert body["plan"] == first["plan"]
    assert statuses(body) == {
        "validate": "ok",
        "check_doc": "skipped",
        "list_issues": "skipped",
        "plan": "skipped",
        "create_events": "ok",
        "write_standup_doc": "ok",
        "save_plan": "ok",
    }
    assert body["issues_truncated"] is None
    assert body["skipped_issues"] is None
    assert service.storage.failures.calls("get_metadata") == checked
    assert service.tracker.failures.calls("list_issues") == listed
    assert service.calendar.failures.calls("create") == 3
    assert service.calendar.failures.calls("get") == 3


def test_replay_recreates_an_event_that_was_not_found(service: Service) -> None:
    first = service.book(REQUEST).json()
    service.calendar.delete(first["created"]["demo-2"])

    body = service.post(replay_of(first)).json()

    assert body["status"] == "ok"
    assert body["created"] == {
        "demo-1": "fake-event-1",
        "demo-2": "fake-event-4",
        "demo-3": "fake-event-3",
    }
    assert set(service.calendar.events) == {
        "fake-event-1",
        "fake-event-3",
        "fake-event-4",
    }


def test_replay_after_a_calendar_failure_creates_only_the_missing_events(
    service: Service,
) -> None:
    service.calendar.failures.fail(
        "create",
        CalendarError(CalendarCode.PROVIDER_UNAVAILABLE, "down", retryable=True),
        on_call=2,
    )
    first = service.book(REQUEST).json()

    body = service.post(replay_of(first)).json()

    assert body["status"] == "ok"
    assert list(body["created"]) == ["demo-1", "demo-2", "demo-3"]
    assert body["created"]["demo-1"] == "fake-event-1"
    assert len(service.calendar.events) == 3


@pytest.mark.parametrize("block_index", [0, 1])
@pytest.mark.parametrize(
    "suffix", ["https://example.test", "[notes](https://example.test)"]
)
def test_replay_rejects_titles_with_links(
    service: Service, block_index: int, suffix: str
) -> None:
    service.calendar.failures.fail(
        "create",
        CalendarError(CalendarCode.PROVIDER_UNAVAILABLE, "down", retryable=True),
        on_call=2,
    )
    first = service.book(REQUEST).json()
    replay = copy.deepcopy(replay_of(first))
    replay["replay"]["plan"]["blocks"][block_index]["title"] += f" {suffix}"

    response = service.post(replay)

    assert response.status_code == 422
    assert response.json()["error"]["details"][0]["field"] == (
        f"replay.plan.blocks[{block_index}].title"
    )
    assert list(service.calendar.events) == [first["created"]["demo-1"]]
    assert service.calendar.failures.calls("create") == 2
    assert not service.storage.files
    assert service.store.get_plan(service.user_id, DAY) is None

    recovered = service.post(replay_of(first))
    assert recovered.status_code == 200
    assert recovered.json()["created"]["demo-1"] == first["created"]["demo-1"]


def test_replay_after_a_doc_failure_only_writes_the_doc(service: Service) -> None:
    service.storage.failures.fail("replace", ProviderUnavailableError("down"))
    first = service.book(REQUEST).json()

    body = service.post(replay_of(first)).json()

    assert body["status"] == "ok"
    assert body["created"] == first["created"]
    assert service.calendar.failures.calls("create") == 3
    assert DOC_PATH in service.storage.files


def test_replay_stops_when_an_event_cannot_be_checked(service: Service) -> None:
    first = service.book(REQUEST).json()
    service.calendar.failures.fail(
        "get", CalendarError(CalendarCode.ACCESS_DENIED, "no", retryable=False)
    )

    response = service.post(replay_of(first))

    assert response.status_code == 403
    body = response.json()
    assert body["status"] == "partial"
    assert body["created"] == first["created"]
    assert body["error"]["may_have_applied"] is False


# Invalid input: rejected in the `validate` step before any provider call


def assert_rejected(service: Service, body: dict[str, Any], field: str) -> None:
    response = service.post(body)

    assert response.status_code == 422
    result = response.json()
    assert result["status"] == "failed"
    assert result["failed_step"] == "validate"
    assert result["error"]["code"] == "invalid_input"
    assert result["error"]["step"] == "validate"
    assert [detail["field"] for detail in result["error"]["details"]] == [field]
    assert statuses(result) == {
        "validate": "failed",
        "check_doc": "skipped",
        "list_issues": "skipped",
        "plan": "skipped",
        "create_events": "skipped",
        "write_standup_doc": "skipped",
        "save_plan": "skipped",
    }
    assert service.tracker.failures.calls("list_issues") == 0
    assert service.storage.failures.calls("get_metadata") == 0
    assert service.calendar.failures.calls("create") == 0
    assert service.storage.files == {}
    assert result["issues_truncated"] is None
    assert result["skipped_issues"] is None


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"assignee": "tyler"}, "assignee"),
        ({"timezone": "Mars/Base"}, "timezone"),
        ({"working_window": {"start": "17:00", "end": "09:00"}}, "working_window"),
        (
            {"busy": [{"start": "2026-11-18T10:00:00", "end": "2026-11-18T11:00:00Z"}]},
            "busy[0].start",
        ),
        (
            {
                "busy": [
                    {
                        "start": "2026-11-18T11:00:00-05:00",
                        "end": "2026-11-18T10:00:00-05:00",
                    }
                ]
            },
            "busy[0]",
        ),
        # Schema errors use the same field names.
        ({"default_minutes": 0}, "default_minutes"),
        ({"day": "2026-02-30"}, "day"),
        ({"day": "18/11/2026"}, "day"),
        ({"working_window": {"start": "9:00", "end": "17:00"}}, "working_window.start"),
        ({"busy": [{"start": "x"}]}, "busy[0].end"),
        ({"surprise": True}, "surprise"),
    ],
)
def test_invalid_input_is_rejected_before_any_call(
    service: Service, change: dict[str, Any], field: str
) -> None:
    assert_rejected(service, REQUEST | change, field)


def test_missing_body_is_rejected(service: Service) -> None:
    response = service.client.post("/v1/focus-day")

    assert response.status_code == 422
    assert response.json()["failed_step"] == "validate"


def _replay_body(
    blocks: list[dict[str, str]], created: dict[str, str], connection_ids: Any
) -> Any:
    return REQUEST | {
        "confirm": True,
        "replay": {
            "plan": {"blocks": blocks, "unscheduled": []},
            "created": created,
            "connection_ids": connection_ids,
        },
    }


BLOCK = {
    "issue_id": "demo-1",
    "title": "Draft",
    "start": "2026-11-18T09:00:00-05:00",
    "end": "2026-11-18T10:30:00-05:00",
}


@pytest.mark.parametrize(
    ("blocks", "created", "field"),
    [
        ([BLOCK | {"end": "2026-11-18T08:00:00-05:00"}], {}, "replay.plan.blocks[0]"),
        ([BLOCK | {"start": "tomorrow"}], {}, "replay.plan.blocks[0].start"),
        ([BLOCK, BLOCK], {}, "replay.plan.blocks[1].issue_id"),
        ([BLOCK], {"demo-9": "fake-event-1"}, "replay.created"),
        # Nothing was booked, so this would book a plan nobody approved.
        ([BLOCK], {}, "replay.created"),
    ],
)
def test_invalid_replay_is_rejected_before_any_call(
    service: Service,
    blocks: list[dict[str, str]],
    created: dict[str, str],
    field: str,
) -> None:
    body = _replay_body(blocks, created, service.connection_ids())
    assert_rejected(service, body, field)
    assert service.calendar.failures.calls("get") == 0


# Routing


def test_unknown_route_uses_the_hw1_error_shape(service: Service) -> None:
    response = service.client.get("/v1/nothing")

    assert response.status_code == 404
    assert response.json() == {
        "error": {"code": "not_found", "message": "Resource not found"}
    }


def test_wrong_method_uses_the_hw1_error_shape(service: Service) -> None:
    response = service.client.get("/v1/focus-day")

    assert response.status_code == 405
    assert response.json() == {
        "error": {"code": "invalid_input", "message": "Request not supported"}
    }


# The approved plan (save_plan step)

DAY = date(2026, 11, 18)


def saved_blocks(body: dict[str, Any]) -> tuple[CalendarBlock, ...]:
    """The blocks a 200 response should have saved, with their event IDs."""
    return tuple(
        CalendarBlock(
            issue_id=block["issue_id"],
            title=block["title"],
            start=block["start"],
            end=block["end"],
            event_id=body["created"][block["issue_id"]],
        )
        for block in body["plan"]["blocks"]
    )


def test_success_saves_the_plan_with_event_ids(service: Service) -> None:
    body = service.book(REQUEST).json()

    plan = service.store.get_plan(service.user_id, DAY)

    assert plan == saved_blocks(body)
    assert [block.event_id for block in plan] == [
        "fake-event-1",
        "fake-event-2",
        "fake-event-3",
    ]


def test_unscheduled_issues_are_not_saved_as_blocks(service: Service) -> None:
    body = service.book(REQUEST | {"busy": [], "default_minutes": 240}).json()

    plan = service.store.get_plan(service.user_id, DAY)

    assert plan is not None
    assert [block.issue_id for block in plan] == ["demo-1", "demo-2"]
    assert plan == saved_blocks(body)


def test_a_later_save_replaces_the_saved_plan(service: Service) -> None:
    # A second run for the same day must be a replay (check_doc, F5), so a
    # replay with a shorter plan stands in for any later save.
    first = service.book(REQUEST).json()
    kept = first["plan"]["blocks"][:1]
    created = {kept[0]["issue_id"]: first["created"][kept[0]["issue_id"]]}
    replay = REQUEST | {
        "confirm": True,
        "replay": {
            "plan": {"blocks": kept, "unscheduled": []},
            "created": created,
            "connection_ids": first["connection_ids"],
        },
    }

    body = service.post(replay).json()

    assert body["status"] == "ok"
    assert service.store.get_plan(service.user_id, DAY) == saved_blocks(body)
    assert len(saved_blocks(body)) == 1


def test_partial_run_saves_nothing(service: Service) -> None:
    service.calendar.failures.fail(
        "create",
        CalendarError(CalendarCode.PROVIDER_UNAVAILABLE, "down", retryable=True),
        on_call=2,
    )

    body = service.book(REQUEST).json()

    assert body["status"] == "partial"
    assert statuses(body)["save_plan"] == "skipped"
    assert service.store.get_plan(service.user_id, DAY) is None
    assert service.store.failures.calls("save_plan") == 0


def test_failed_run_saves_nothing(service: Service) -> None:
    proposal = service.propose(REQUEST).json()
    service.tracker.failures.fail(
        "list_issues",
        ServiceError(ErrorCode.PROVIDER_ERROR, "The issue tracker is unavailable"),
    )

    assert service.confirm(REQUEST, proposal["plan"]).json()["status"] == "failed"
    assert service.store.get_plan(service.user_id, DAY) is None


def test_successful_replay_saves_the_plan(service: Service) -> None:
    service.storage.failures.fail("replace", ProviderUnavailableError("down"))
    first = service.book(REQUEST).json()
    assert service.store.get_plan(service.user_id, DAY) is None

    body = service.post(replay_of(first)).json()

    assert body["status"] == "ok"
    assert service.store.get_plan(service.user_id, DAY) == saved_blocks(body)


def test_save_failure_is_a_retryable_internal_error(service: Service) -> None:
    service.store.failures.fail(
        "save_plan", StoreError("The state store is unavailable", cause=SECRET)
    )

    response = service.book(REQUEST)

    assert response.status_code == 500
    body = response.json()
    assert body["status"] == "partial"
    assert body["failed_step"] == "save_plan"
    assert len(body["created"]) == 3
    assert body["error"] == {
        "code": "internal_error",
        "message": (
            "Your calendar blocks and standup doc are done, but the plan could"
            " not be saved. Retry with replay to save it."
        ),
        "details": None,
        "step": "save_plan",
        "retryable": True,
        "may_have_applied": False,
    }
    assert body["steps"] == [
        {"name": "validate", "status": "ok", "error": None},
        {"name": "check_doc", "status": "ok", "error": None},
        {"name": "list_issues", "status": "ok", "error": None},
        {"name": "plan", "status": "ok", "error": None},
        {"name": "create_events", "status": "ok", "error": None},
        {"name": "write_standup_doc", "status": "ok", "error": None},
        {"name": "save_plan", "status": "failed", "error": body["error"]},
    ]
    assert DOC_PATH in service.storage.files
    assert SECRET not in response.text
    assert service.store.get_plan(service.user_id, DAY) is None


def test_replay_after_a_save_failure_saves_without_new_events(
    service: Service,
) -> None:
    service.store.failures.fail("save_plan", StoreError("down"))
    first = service.book(REQUEST).json()

    body = service.post(replay_of(first)).json()

    assert body["status"] == "ok"
    assert body["created"] == first["created"]
    assert service.calendar.failures.calls("create") == 3
    assert service.store.get_plan(service.user_id, DAY) == saved_blocks(body)


def test_remaining_work_reduces_next_day_block_duration(
    service: Service,
) -> None:
    service.store.set_remaining(service.user_id, "demo-1", 25)

    response = service.propose(
        REQUEST
        | {
            "busy": [],
            "default_minutes": 90,
        }
    )

    blocks = response.json()["plan"]["blocks"]

    assert blocks[0]["issue_id"] == "demo-1"
    assert blocks[0]["start"] == "2026-11-18T09:00:00-05:00"
    assert blocks[0]["end"] == "2026-11-18T09:23:00-05:00"

    assert blocks[1]["issue_id"] == "demo-2"
    assert blocks[1]["start"] == "2026-11-18T09:23:00-05:00"
    assert blocks[1]["end"] == "2026-11-18T10:53:00-05:00"

    assert blocks[2]["issue_id"] == "demo-3"
    assert blocks[2]["start"] == "2026-11-18T10:53:00-05:00"
    assert blocks[2]["end"] == "2026-11-18T12:23:00-05:00"


def test_document_preview_matches_written_document(service: Service) -> None:
    proposal = service.propose(REQUEST).json()

    response = service.confirm(REQUEST, proposal["plan"])

    assert response.status_code == 200
    assert service.storage.files[DOC_PATH] == proposal["doc_preview"].encode("utf-8")


def test_link_free_preview_matches_calendar_and_storage(
    service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ospsd_team4_product import orchestrator

    original = "Review [design](https://example.test/design) https://example.test"
    service.tracker.issues = [Issue(id="demo-1", title=original)]
    proposal = service.propose(REQUEST).json()
    assert proposal["plan"]["blocks"][0]["title"] == "Review design"
    assert "- 11:00-12:30 `demo-1` Review design\n" in proposal["doc_preview"]
    assert "example.test" not in proposal["doc_preview"]

    def unexpected_render(*args: Any, **kwargs: Any) -> bytes:
        pytest.fail("the storage step rendered a second copy of the approved document")

    monkeypatch.setattr(orchestrator, "render_doc", unexpected_render)
    response = service.confirm(REQUEST, proposal["plan"])

    assert response.status_code == 200
    event_id = response.json()["created"]["demo-1"]
    assert (
        service.calendar.events[event_id].title == proposal["calendar_titles"]["demo-1"]
    )
    assert proposal["calendar_titles"]["demo-1"] == "Focus: Review design"
    assert service.storage.files[DOC_PATH] == proposal["doc_preview"].encode("utf-8")
    assert service.tracker.issues[0].title == original


def test_unrenderable_approved_plan_returns_validation_failure(
    service: Service,
) -> None:
    proposal = service.propose(REQUEST).json()
    plan = copy.deepcopy(proposal["plan"])
    plan["blocks"][0]["start"] = "tomorrow"

    response = service.confirm(REQUEST, plan)

    assert response.status_code == 422
    assert response.json()["error"]["details"][0]["field"] == "approved_plan"
    assert_nothing_written(service)
    assert service.confirm(REQUEST, proposal["plan"]).status_code == 200


def test_changed_document_invalidates_approval(
    service: Service,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proposal = service.propose(REQUEST).json()

    from ospsd_team4_product import main
    from ospsd_team4_product.doc import render_doc

    original_render = render_doc

    def changed_render(*args: Any, **kwargs: Any) -> bytes:
        return original_render(*args, **kwargs) + b"\nUnapproved content\n"

    monkeypatch.setattr(main, "render_doc", changed_render)

    response = service.confirm(REQUEST, proposal["plan"])

    assert response.status_code == 412
    assert_nothing_written(service)


def test_changed_calendar_title_invalidates_approval(
    service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ospsd_team4_product import approvals

    proposal = service.propose(REQUEST).json()
    monkeypatch.setattr(approvals, "event_title", lambda title: f"Changed: {title}")

    assert service.confirm(REQUEST, proposal["plan"]).status_code == 412
    assert_nothing_written(service)
