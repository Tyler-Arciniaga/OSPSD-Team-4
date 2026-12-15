"""End-to-end tests for POST /v1/progress."""

import json
from datetime import date
from typing import Any

import pytest
from calendar_contract import CalendarError
from calendar_contract import ErrorCode as CalendarCode
from issue_tracker_contract.errors import ErrorCode, ServiceError

from tests.test_focus_day import REQUEST, Service

pytest_plugins = ("tests.test_focus_day",)

DAY = date(2026, 11, 18)

PROGRESS_REQUEST: dict[str, Any] = {
    "day": DAY.isoformat(),
    "reports": [
        {"issue_id": "demo-1", "remaining_percent": 0},
        {"issue_id": "demo-3", "remaining_percent": 25},
    ],
    "confirm": False,
    "actions": None,
}


def post_progress(service: Service, body: dict[str, Any]) -> Any:
    return service.client.post("/v1/progress", json=body)


def confirmation(proposal: Any, **changes: Any) -> dict[str, Any]:
    """The confirm request for a progress proposal, with its approval."""
    body = proposal.json()
    return (
        PROGRESS_REQUEST
        | {
            "confirm": True,
            "actions": body["actions"],
            "approval_id": body["approval_id"],
        }
        | changes
    )


def test_progress_proposal_has_no_side_effects(service: Service) -> None:
    booked = service.book(REQUEST)
    assert booked.status_code == 200

    events_before = dict(service.calendar.events)
    issues_before = list(service.tracker.issues)

    response = post_progress(service, PROGRESS_REQUEST)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "proposed"

    assert body["actions"] == [
        {
            "type": "mark_block_done",
            "issue_id": "demo-1",
            "event_id": booked.json()["created"]["demo-1"],
        },
        {
            "type": "delete_issue",
            "issue_id": "demo-1",
        },
        {
            "type": "record_remaining",
            "issue_id": "demo-3",
            "remaining_percent": 25,
        },
    ]

    assert service.calendar.events == events_before
    assert service.tracker.issues == issues_before
    assert not service.store.get_log(service.user_id, DAY)
    assert service.store.get_remaining(service.user_id) == {}


def test_confirm_progress_applies_all_actions(service: Service) -> None:
    booked = service.book(REQUEST)
    assert booked.status_code == 200

    created = booked.json()["created"]
    completed_event_id = created["demo-1"]
    original_event = service.calendar.events[completed_event_id]
    partial_event = service.calendar.events[created["demo-3"]]

    service.store.set_remaining(service.user_id, "demo-1", 50)

    proposal = post_progress(service, PROGRESS_REQUEST)
    assert proposal.status_code == 200

    response = post_progress(
        service,
        confirmation(proposal),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert all(step["status"] == "ok" for step in body["steps"])

    completed_event = service.calendar.events[completed_event_id]

    assert completed_event.title == "Done: Draft the design doc"
    assert completed_event.start == original_event.start
    assert completed_event.end == original_event.end

    assert service.calendar.events[created["demo-3"]] == partial_event

    issue_ids = {issue.id for issue in service.tracker.issues}
    assert "demo-1" not in issue_ids
    assert "demo-2" in issue_ids
    assert "demo-3" in issue_ids

    assert service.store.get_remaining(service.user_id) == {"demo-3": 25}

    entries = service.store.get_log(service.user_id, DAY)
    assert len(entries) == 2
    assert all(entry.applied for entry in entries)

    assert {entry.issue_id: entry.remaining_percent for entry in entries} == {
        "demo-1": 0,
        "demo-3": 25,
    }


def test_progress_requires_approved_plan(service: Service) -> None:
    response = post_progress(service, PROGRESS_REQUEST)

    assert response.status_code == 404
    body = response.json()

    assert body["failed_step"] == "validate"
    assert body["error"]["code"] == "not_found"
    assert body["error"]["message"] == "No approved plan for this day"


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        (
            {"reports": []},
            "reports",
        ),
        (
            {
                "reports": [
                    {"issue_id": "demo-1", "remaining_percent": 0},
                    {"issue_id": "demo-1", "remaining_percent": 25},
                ]
            },
            "reports[1].issue_id",
        ),
        (
            {
                "reports": [
                    {"issue_id": "demo-1", "remaining_percent": -1},
                ]
            },
            "reports[0].remaining_percent",
        ),
        (
            {
                "reports": [
                    {"issue_id": "demo-1", "remaining_percent": 100},
                ]
            },
            "reports[0].remaining_percent",
        ),
        (
            {
                "reports": [
                    {"issue_id": "unknown", "remaining_percent": 25},
                ]
            },
            "reports[0].issue_id",
        ),
        (
            {"confirm": True, "actions": None},
            "actions",
        ),
    ],
)
def test_invalid_progress_is_rejected(
    service: Service,
    changes: dict[str, Any],
    field: str,
) -> None:
    assert service.book(REQUEST).status_code == 200

    response = post_progress(service, PROGRESS_REQUEST | changes)

    assert response.status_code == 422
    body = response.json()

    assert body["failed_step"] == "validate"
    assert body["error"]["code"] == "invalid_input"
    assert field in [detail["field"] for detail in body["error"]["details"]]

    assert not service.store.get_log(service.user_id, DAY)
    assert service.store.get_remaining(service.user_id) == {}


@pytest.mark.parametrize("change", ["modified", "reordered", "removed"])
def test_changed_actions_are_rejected(
    service: Service,
    change: str,
) -> None:
    assert service.book(REQUEST).status_code == 200

    proposal = post_progress(service, PROGRESS_REQUEST)
    assert proposal.status_code == 200

    actions = proposal.json()["actions"]

    if change == "modified":
        actions[-1]["remaining_percent"] = 50
    elif change == "reordered":
        actions.reverse()
    else:
        actions.pop()

    events_before = dict(service.calendar.events)
    issues_before = list(service.tracker.issues)

    response = post_progress(service, confirmation(proposal, actions=actions))

    assert response.status_code == 412
    body = response.json()

    assert body["failed_step"] == "validate"
    assert body["error"]["code"] == "precondition_failed"
    assert body["error"]["message"] == (
        "The request changed since you reviewed this plan"
    )

    assert service.calendar.events == events_before
    assert service.tracker.issues == issues_before
    assert not service.store.get_log(service.user_id, DAY)
    assert service.store.get_remaining(service.user_id) == {}


def test_repeating_a_confirmed_report_is_safe(
    service: Service,
) -> None:
    assert service.book(REQUEST).status_code == 200

    proposal = post_progress(service, PROGRESS_REQUEST)
    assert proposal.status_code == 200

    first = post_progress(service, confirmation(proposal))
    assert first.status_code == 200

    events_before = dict(service.calendar.events)
    issues_before = list(service.tracker.issues)
    logs_before = service.store.get_log(service.user_id, DAY)
    remaining_before = service.store.get_remaining(service.user_id)

    # The approval is used up: a second report is proposed and confirmed anew.
    assert post_progress(service, confirmation(proposal)).status_code == 404
    again = post_progress(service, PROGRESS_REQUEST)
    second = post_progress(service, confirmation(again))

    assert second.status_code == 200
    assert second.json()["status"] == "ok"

    assert service.calendar.events == events_before
    assert service.tracker.issues == issues_before
    assert service.store.get_log(service.user_id, DAY) == logs_before
    assert service.store.get_remaining(service.user_id) == remaining_before

    assert len(logs_before) == 2
    assert all(entry.applied for entry in logs_before)


def test_calendar_failure_prevents_issue_deletion(
    service: Service,
) -> None:
    assert service.book(REQUEST).status_code == 200

    proposal = post_progress(service, PROGRESS_REQUEST)
    assert proposal.status_code == 200

    events_before = dict(service.calendar.events)
    issues_before = list(service.tracker.issues)

    service.calendar.failures.fail(
        "replace",
        CalendarError(
            CalendarCode.PROVIDER_UNAVAILABLE,
            "Calendar unavailable",
            retryable=True,
        ),
    )

    response = post_progress(
        service,
        confirmation(proposal),
    )

    assert response.status_code == 502
    body = response.json()
    assert body["error"]["code"] == "provider_error"

    assert body["status"] == "partial"
    assert body["failed_step"] == "mark_blocks_done"
    assert body["error"]["retryable"] is True

    assert service.calendar.events == events_before
    assert service.tracker.issues == issues_before
    assert service.tracker.failures.calls("delete_issue") == 0
    assert service.store.get_remaining(service.user_id) == {}

    entries = service.store.get_log(service.user_id, DAY)
    assert len(entries) == 2
    assert all(not entry.applied for entry in entries)


def test_tracker_failure_can_be_retried_safely(
    service: Service,
) -> None:
    booked = service.book(REQUEST)
    assert booked.status_code == 200

    event_id = booked.json()["created"]["demo-1"]

    proposal = post_progress(service, PROGRESS_REQUEST)
    assert proposal.status_code == 200

    service.tracker.failures.fail(
        "delete_issue",
        ServiceError(
            ErrorCode.PROVIDER_ERROR,
            "Tracker unavailable",
        ),
    )

    first = post_progress(service, confirmation(proposal))

    assert first.status_code == 502
    body = first.json()

    assert body["status"] == "partial"
    assert body["failed_step"] == "delete_issues"
    assert body["error"]["retryable"] is True

    assert service.calendar.events[event_id].title == ("Done: Draft the design doc")

    assert "demo-1" in {issue.id for issue in service.tracker.issues}

    entries = service.store.get_log(service.user_id, DAY)
    assert len(entries) == 2
    assert all(not entry.applied for entry in entries)
    assert service.store.get_remaining(service.user_id) == {}

    replace_calls = service.calendar.failures.calls("replace")

    # The failed confirm used its approval: propose again, then retry.
    retry = post_progress(service, PROGRESS_REQUEST)
    second = post_progress(service, confirmation(retry))

    assert second.status_code == 200
    assert second.json()["status"] == "ok"

    assert service.calendar.events[event_id].title == ("Done: Draft the design doc")

    assert service.calendar.failures.calls("replace") == replace_calls

    assert "demo-1" not in {issue.id for issue in service.tracker.issues}

    assert service.store.get_remaining(service.user_id) == {"demo-3": 25}

    entries = service.store.get_log(service.user_id, DAY)
    assert len(entries) == 2
    assert all(entry.applied for entry in entries)


def test_missing_calendar_event_does_not_block_progress(
    service: Service,
) -> None:
    booked = service.book(REQUEST)
    assert booked.status_code == 200

    event_id = booked.json()["created"]["demo-1"]
    del service.calendar.events[event_id]

    proposal = post_progress(service, PROGRESS_REQUEST)
    assert proposal.status_code == 200

    response = post_progress(
        service,
        confirmation(proposal),
    )

    assert response.status_code == 200
    assert response.json()["status"] == "ok"

    assert event_id not in service.calendar.events
    assert "demo-1" not in {issue.id for issue in service.tracker.issues}

    assert service.store.get_remaining(service.user_id) == {"demo-3": 25}
    assert all(entry.applied for entry in service.store.get_log(service.user_id, DAY))


def test_missing_tracker_issue_does_not_block_progress(
    service: Service,
) -> None:
    booked = service.book(REQUEST)
    assert booked.status_code == 200

    event_id = booked.json()["created"]["demo-1"]

    service.tracker.issues = [
        issue for issue in service.tracker.issues if issue.id != "demo-1"
    ]

    proposal = post_progress(service, PROGRESS_REQUEST)
    assert proposal.status_code == 200

    response = post_progress(
        service,
        confirmation(proposal),
    )

    assert response.status_code == 200
    assert response.json()["status"] == "ok"

    assert service.calendar.events[event_id].title == ("Done: Draft the design doc")

    assert service.store.get_remaining(service.user_id) == {"demo-3": 25}
    assert all(entry.applied for entry in service.store.get_log(service.user_id, DAY))


def test_progress_failure_logging_does_not_expose_secrets(
    service: Service,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert service.book(REQUEST).status_code == 200

    proposal = post_progress(service, PROGRESS_REQUEST)
    assert proposal.status_code == 200

    secret = "token=private-provider-secret"

    service.tracker.failures.fail(
        "delete_issue",
        ServiceError(ErrorCode.PROVIDER_ERROR, secret),
    )

    caplog.clear()

    response = post_progress(
        service,
        confirmation(proposal),
    )

    assert response.status_code == 502
    assert secret not in caplog.text

    records = [
        json.loads(record.getMessage())
        for record in caplog.records
        if '"progress_failed"' in record.getMessage()
    ]

    assert len(records) == 1

    record = records[0]

    assert record["event"] == "progress_failed"
    assert record["step"] == "delete_issues"
    assert record["code"] == "provider_error"
    assert record["http_status"] == 502
    assert record["retryable"] is True
    assert record["may_have_applied"] is True
    assert "message" not in record


def test_progress_without_a_calendar_connection_needs_a_reconnect(
    service: Service,
) -> None:
    assert service.book(REQUEST).status_code == 200
    disconnected = service.client.delete("/v1/connections/google_calendar")
    assert disconnected.status_code == 200
    issues_before = list(service.tracker.issues)

    response = post_progress(service, PROGRESS_REQUEST)

    assert response.status_code == 409
    body = response.json()
    assert body["status"] == "failed"
    assert body["failed_step"] == "validate"
    assert body["error"]["code"] == "reconnect_required"
    assert body["error"]["details"] == {
        "provider": "google_calendar",
        "reason": "not_connected",
    }
    assert service.tracker.issues == issues_before


def test_progress_proposal_names_every_action_issue(service: Service) -> None:
    assert service.book(REQUEST).status_code == 200

    body = post_progress(service, PROGRESS_REQUEST).json()

    # A 0% report makes two actions for one issue; 25% makes one.
    assert [a["issue_id"] for a in body["actions"]] == ["demo-1", "demo-1", "demo-3"]
    titles = body["issue_titles"]
    assert set(titles) == {"demo-1", "demo-3"}
    assert all(isinstance(title, str) and title for title in titles.values())
    assert not any("issue_titles" in action for action in body["actions"])


def test_confirm_succeeds_with_unchanged_actions_and_no_titles(
    service: Service,
) -> None:
    assert service.book(REQUEST).status_code == 200
    proposal = post_progress(service, PROGRESS_REQUEST)
    assert "issue_titles" in proposal.json()

    request = confirmation(proposal)
    assert "issue_titles" not in request

    response = post_progress(service, request)

    assert response.status_code == 200
    assert response.json()["status"] == "ok"
