"""Response bodies copied from the product's documentation.

- OK: product/docs/DESIGN.md, 4.1 step 5 (the live run's 200 response).
- PROPOSED: product/docs/ERRORS.md, "Propose and confirm": the 200 body
  without `confirm`, for the same plan as OK (#90), with its `approval_id`
  (#116).
- PARTIAL and REPLAY_OK: product/docs/evidence/calendar-failure.md, the
  controlled outage on block 2 of 3 and its replay (the ERRORS.md example).
- Error bodies: product/docs/ERRORS.md, with the code, step and flags each
  table row documents.
"""

from typing import Any

DAY = "2026-11-19"
ZONE = "America/New_York"
APPROVAL_ID = "0b9e6c6a-5d0e-4f6e-9a55-3f3f4a4b7c11"
DOC_PREVIEW = "# Standup\n\n- `demo-1` [bold] [link=review.example]reference[/link]  \n"
# The connection row ids a run used (#116), sent back in `replay`.
CONNECTION_IDS = {
    "trello": "c1f0a0a2-0000-4000-8000-000000000001",
    "google_calendar": "c1f0a0a2-0000-4000-8000-000000000002",
    "dropbox": "c1f0a0a2-0000-4000-8000-000000000003",
}

OK: dict[str, Any] = {
    "status": "ok",
    "steps": [
        {"name": "list_issues", "status": "ok", "error": None},
        {"name": "plan", "status": "ok", "error": None},
        {"name": "create_events", "status": "ok", "error": None},
        {"name": "write_standup_doc", "status": "ok", "error": None},
    ],
    "plan": {
        "blocks": [
            {
                "issue_id": "6afbc544721ea7f145ad1445",
                "title": "fix auth bug",
                "start": "2026-11-19T09:00:00-05:00",
                "end": "2026-11-19T10:30:00-05:00",
            },
            {
                "issue_id": "6afbc54ac1bb3fbab0aa7860",
                "title": "update deployment docs",
                "start": "2026-11-19T10:30:00-05:00",
                "end": "2026-11-19T12:00:00-05:00",
            },
            {
                "issue_id": "6afbc55430fecf9043bc30e4",
                "title": "fix flaky idempotency test",
                "start": "2026-11-19T13:00:00-05:00",
                "end": "2026-11-19T14:30:00-05:00",
            },
        ],
        "unscheduled": [],
    },
    "created": {
        "6afbc544721ea7f145ad1445": "cnrnufjai4cf8av9rip72uk3sk",
        "6afbc54ac1bb3fbab0aa7860": "5b5a1mlvvijdrbu3652cv707q4",
        "6afbc55430fecf9043bc30e4": "jrvuc224n5m4hcejog2uva9egg",
    },
    "doc": {"path": "/standups/2026-11-19/tyler.md", "id": "id:oinkehfsr60AAAAAAAAADA"},
    "failed_step": None,
}

PROPOSED: dict[str, Any] = {
    "status": "proposed",
    "steps": [
        {"name": "validate", "status": "ok", "error": None},
        {"name": "check_doc", "status": "ok", "error": None},
        {"name": "list_issues", "status": "ok", "error": None},
        {"name": "plan", "status": "ok", "error": None},
        {"name": "create_events", "status": "skipped", "error": None},
        {"name": "write_standup_doc", "status": "skipped", "error": None},
        {"name": "save_plan", "status": "skipped", "error": None},
    ],
    "plan": OK["plan"],
    "approval_id": APPROVAL_ID,
    "doc_preview": DOC_PREVIEW,
    "issues_truncated": False,
}

CALENDAR_OUTAGE = {
    "code": "provider_error",
    "message": "The calendar is currently unavailable",
    "details": None,
    "step": "create_events",
    "retryable": True,
    "may_have_applied": False,
}

PARTIAL: dict[str, Any] = {
    "status": "partial",
    "steps": [
        {"name": "list_issues", "status": "ok", "error": None},
        {"name": "plan", "status": "ok", "error": None},
        {"name": "create_events", "status": "failed", "error": CALENDAR_OUTAGE},
        {"name": "write_standup_doc", "status": "skipped", "error": None},
    ],
    "plan": OK["plan"],
    "created": {"6afbc544721ea7f145ad1445": "fake-event-1"},
    "doc": None,
    "connection_ids": CONNECTION_IDS,
    "failed_step": "create_events",
    "error": CALENDAR_OUTAGE,
}

# As recorded in the evidence: the replay's 200 body (its `plan` was left out
# of the excerpt, which the TUI tolerates).
REPLAY_OK: dict[str, Any] = {
    "status": "ok",
    "steps": [
        {"name": "list_issues", "status": "skipped", "error": None},
        {"name": "plan", "status": "skipped", "error": None},
        {"name": "create_events", "status": "ok", "error": None},
        {"name": "write_standup_doc", "status": "ok", "error": None},
    ],
    "created": {
        "6afbc544721ea7f145ad1445": "fake-event-1",
        "6afbc54ac1bb3fbab0aa7860": "fake-event-2",
        "6afbc55430fecf9043bc30e4": "fake-event-3",
    },
    "doc": {"path": "/standups/2026-11-19/tyler.md", "id": "id:oinkehfsr60AAAAAAAAAFQ"},
    "failed_step": None,
    "error": None,
}


def failed(
    step: str,
    code: str,
    message: str,
    *,
    retryable: bool = False,
    may_have_applied: bool = False,
    details: object = None,
    plan: dict[str, Any] | None = None,
    created: dict[str, str] | None = None,
) -> dict[str, Any]:
    """An ERRORS.md error body for `step` failing with `code`."""
    error = {
        "code": code,
        "message": message,
        "details": details,
        "step": step,
        "retryable": retryable,
        "may_have_applied": may_have_applied,
    }
    order = ["list_issues", "plan", "create_events", "write_standup_doc"]
    index = order.index(step)
    steps = [
        {
            "name": name,
            "status": "ok" if i < index else "failed" if i == index else "skipped",
            "error": error if i == index else None,
        }
        for i, name in enumerate(order)
    ]
    return {
        "status": "partial" if created else "failed",
        "steps": steps,
        "plan": plan,
        "created": created or {},
        "doc": None,
        "failed_step": step,
        "error": error,
    }


def refused_at_validate(code: str, message: str) -> dict[str, Any]:
    """A confirm or replay the service refused before any provider call (#116):
    its approval is gone or expired, or the connections or request changed."""
    error = {
        "code": code,
        "message": message,
        "details": None,
        "step": "validate",
        "retryable": False,
        "may_have_applied": False,
    }
    steps = [{"name": "validate", "status": "failed", "error": error}] + [
        {"name": name, "status": "skipped", "error": None}
        for name in ("check_doc", "list_issues", "plan", "create_events")
        + ("write_standup_doc", "save_plan")
    ]
    return {
        "status": "failed",
        "steps": steps,
        "plan": None,
        "created": {},
        "doc": None,
        "connection_ids": None,
        "failed_step": "validate",
        "error": error,
    }


INVALID_INPUT = failed(
    "plan",
    "invalid_input",
    "The request is invalid",
    details=[
        {"field": "timezone", "message": "Unknown time zone"},
        {"field": "busy[0]", "message": "start is not before end"},
        {"field": "replay.created", "message": "names an issue with no block"},
    ],
)


# GET /v1/issue-status (#102). ANSWERED is product/tests/test_issue_status.py's
# `test_issue_id_is_answered_from_the_saved_plan`; the error bodies follow
# ERRORS.md, `GET /v1/issue-status`.

STATUS_DAY = "2026-11-20"
LOGIN = {"issue_id": "card-c", "title": "Login page"}

ANSWERED: dict[str, Any] = {
    "status": "answered",
    "issue": LOGIN,
    "owner": "tyler",
    "owner_is_you": False,
    "day": STATUS_DAY,
    "scheduled": {
        "start": "2026-11-20T09:00:00-05:00",
        "end": "2026-11-20T09:23:00-05:00",
    },
    "remaining_percent": 25,
    "last_planned_day": STATUS_DAY,
    "passed_without_report": False,
}


def answered(**changes: Any) -> dict[str, Any]:
    return {**ANSWERED, **changes}


NO_PLAN: dict[str, Any] = {
    "status": "no_approved_plan",
    "issue": {"issue_id": "card-s", "title": "Settings page"},
}

AMBIGUOUS: dict[str, Any] = {
    "status": "ambiguous",
    "matches": [
        {"issue_id": "card-c", "title": "Login page"},
        {"issue_id": "card-r", "title": "Login page redesign"},
        {"issue_id": "card-t", "title": "Login page tests"},
    ],
}


def status_failed(
    step: str,
    code: str,
    message: str,
    *,
    retryable: bool = False,
    details: object = None,
) -> dict[str, Any]:
    """An issue-status error body: `find_issue` or `read_plan` failing."""
    return {
        "status": "failed",
        "failed_step": step,
        "error": {
            "code": code,
            "message": message,
            "details": details,
            "step": step,
            "retryable": retryable,
            "may_have_applied": False,
        },
    }
