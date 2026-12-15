"""The progress preview names cards by title, with the ID as a fallback (#199)."""

from typing import Any

import pytest

from focus_day_tui.client import AgentReply, ApiClient, ProgressReview

ID = "6b186c8cf0b0b9b61925af67"
ACTIONS: list[dict[str, Any]] = [
    {"type": "record_remaining", "issue_id": ID, "remaining_percent": 25},
    {"type": "mark_block_done", "issue_id": ID, "event_id": "event-1"},
    {"type": "delete_issue", "issue_id": ID},
]
APPROVAL = "1a59c168-9814-4391-83c3-6405793bb245"


def _review(actions: list[dict[str, Any]], **extra: Any) -> ProgressReview:
    proposal = {
        "approval_id": APPROVAL,
        "day": "2026-12-01",
        "reports": [],
        "actions": actions,
        **extra,
    }
    reply = ApiClient._agent_reply((200, {"answer": "ok", "proposal": proposal}, None))
    assert isinstance(reply, AgentReply)
    assert isinstance(reply.proposal, ProgressReview)
    assert reply.proposal.actions == actions
    return reply.proposal


def test_titles_are_shown_with_a_shortened_id() -> None:
    review = _review(ACTIONS, issue_titles={ID: "Flaky login test"})
    assert review.descriptions == (
        "Record 25% remaining on Flaky login test (6b186c8c…)",
        "Mark the calendar block done for Flaky login test (6b186c8c…)",
        "Delete tracker card Flaky login test (6b186c8c…)",
    )


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"issue_titles": None},
        {"issue_titles": {}},
        {"issue_titles": {ID: "   "}},
        {"issue_titles": {"other": "Unrelated"}},
        {"issue_titles": [ID, "Flaky login test"]},
        {"issue_titles": "Flaky login test"},
        {"issue_titles": {ID: ["Flaky login test"]}},
        {"issue_titles": {ID: 7}},
    ],
)
def test_missing_or_malformed_titles_fall_back_to_the_full_id(
    extra: dict[str, Any],
) -> None:
    assert _review(ACTIONS, **extra).descriptions == (
        f"Record 25% remaining on {ID}",
        f"Mark the calendar block done for {ID}",
        f"Delete tracker card {ID}",
    )


def test_a_partial_map_titles_only_the_issues_it_names() -> None:
    actions = [
        {"type": "delete_issue", "issue_id": ID},
        {"type": "delete_issue", "issue_id": "demo-2"},
    ]
    review = _review(actions, issue_titles={ID: "Flaky login test", 3: "bad key"})
    assert review.descriptions == (
        "Delete tracker card Flaky login test (6b186c8c…)",
        "Delete tracker card demo-2",
    )


def test_short_ids_are_not_truncated_and_titles_stay_on_one_line() -> None:
    actions = [{"type": "delete_issue", "issue_id": "demo-1"}]
    review = _review(actions, issue_titles={"demo-1": "Fix\n  the [b]bug[/b]"})
    assert review.descriptions == ("Delete tracker card Fix the [b]bug[/b] (demo-1)",)
