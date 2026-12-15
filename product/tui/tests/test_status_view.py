"""The issue-status result view, with no app and no HTTP (#102, Result view).

Bodies are parsed with the real client parser, so each test starts from a
documented response.
"""

import ast
import re
from datetime import date
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from textual.content import Content

from focus_day_tui import status_view
from focus_day_tui.client import (
    IssueRef,
    RequestFailure,
    StatusAnswered,
    parse_issue_status,
)
from focus_day_tui.status_view import IssueCard, MatchList
from tests.bodies import AMBIGUOUS, NO_PLAN, answered

TODAY = date(2026, 11, 20)
NEW_YORK = ZoneInfo("America/New_York")
SRC = Path(__file__).parents[1] / "src" / "focus_day_tui"


def parsed(body: dict[str, Any]) -> StatusAnswered:
    status = parse_issue_status(200, body)
    assert isinstance(status, StatusAnswered)
    return status


def card(
    body: dict[str, Any], *, today: date = TODAY, zone: ZoneInfo = NEW_YORK
) -> IssueCard:
    status = parse_issue_status(200, body)
    assert not isinstance(status, RequestFailure)
    view = status_view.render(status, query="login", today=today, zone=zone)
    assert isinstance(view, IssueCard)
    return view


def plain(markup: str) -> str:
    return Content.from_markup(markup).plain


def row(view: IssueCard, label: str) -> str:
    return next(plain(r.markup) for r in view.rows if r.label == label)


# Badge: chosen only from the response fields


def test_a_block_with_no_flag_is_scheduled() -> None:
    badge = card(answered()).badge
    assert (badge.text, badge.css_class) == ("● Scheduled", "badge-scheduled")


def test_the_flag_gives_the_warning_badge() -> None:
    badge = card(answered(passed_without_report=True)).badge
    assert (badge.text, badge.css_class) == (
        "⚠ Block passed, no report",
        "badge-overdue",
    )


def test_the_flag_wins_even_with_no_block_on_the_day_asked() -> None:
    view = card(answered(day="2026-11-21", scheduled=None, passed_without_report=True))
    assert view.badge.text == "⚠ Block passed, no report"


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        ("2026-11-21", "○ Not scheduled tomorrow"),
        ("2026-11-24", "○ Not scheduled on Tue 2026-11-24"),
    ],
)
def test_no_block_and_no_flag_is_not_scheduled(day: str, expected: str) -> None:
    badge = card(answered(day=day, scheduled=None)).badge
    assert (badge.text, badge.css_class) == (expected, "badge-unscheduled")


def test_the_badges_differ_without_color() -> None:
    texts = [
        card(answered()).badge.text,
        card(answered(passed_without_report=True)).badge.text,
        card(answered(scheduled=None)).badge.text,
        card(NO_PLAN).badge.text,
    ]
    assert len({text[0] for text in texts}) == 4  # each starts with its own glyph


# When


def test_the_block_is_shown_in_the_display_zone() -> None:
    # The zone is named short; its full name heads the timeline.
    assert row(card(answered()), "When") == "today · 09:00–09:23 (23 min)  EST"
    utc = row(card(answered(), zone=ZoneInfo("UTC")), "When")
    assert "14:00–14:23 (23 min)" in utc
    assert "UTC" in utc and "-05:00" not in utc


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        (date(2026, 11, 20), "today"),
        (date(2026, 11, 21), "tomorrow"),
        (date(2026, 11, 19), "yesterday"),
        (date(2026, 11, 24), "Tue 2026-11-24"),
    ],
)
def test_relative_days(day: date, expected: str) -> None:
    assert status_view.relative_day(day, TODAY) == expected


def test_the_block_day_is_relative_to_today() -> None:
    assert row(card(answered(), today=date(2026, 11, 19)), "When").startswith(
        "tomorrow · 09:00–09:23"
    )


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        ("09:00", "09:23", "23 min"),
        ("09:00", "11:00", "2 h"),
        ("09:00", "10:30", "1 h 30 min"),
    ],
)
def test_durations(start: str, end: str, expected: str) -> None:
    body = answered(
        scheduled={
            "start": f"2026-11-20T{start}:00-05:00",
            "end": f"2026-11-20T{end}:00-05:00",
        }
    )
    assert f"({expected})" in row(card(body), "When")


def test_no_block_says_when_it_was_last_planned() -> None:
    view = card(answered(scheduled=None, last_planned_day="2026-11-19"))
    assert row(view, "When") == "Not scheduled today. Last planned yesterday."


# Remaining


@pytest.mark.parametrize(
    ("percent", "expected"),
    [
        (25, "███████████████░░░░░  25% left"),
        (0, "████████████████████  Nothing left"),
        (100, "░░░░░░░░░░░░░░░░░░░░  100% left"),
        (None, "No progress reported yet."),
    ],
)
def test_remaining(percent: int | None, expected: str) -> None:
    assert row(card(answered(remaining_percent=percent)), "Remaining") == expected


# Callout


def test_no_callout_without_the_flag() -> None:
    assert card(answered()).callout is None


def test_the_callout_names_the_block_end_and_day() -> None:
    assert card(answered(passed_without_report=True)).callout == (
        "Its block today ended at 09:23 with no progress report."
    )


def test_the_callout_has_no_end_time_when_another_day_was_asked() -> None:
    # The flag is about last_planned_day's block; the block in the answer is
    # for the day asked, so its end time would be the wrong one.
    view = card(
        answered(
            day="2026-11-24", last_planned_day="2026-11-19", passed_without_report=True
        )
    )
    assert view.callout == "Its block yesterday ended with no progress report."


# Summary (#88's wording)


def test_the_summary_sentence() -> None:
    assert card(answered()).summary == (
        "Owned by tyler. Scheduled today 09:00–09:23. 25% left."
    )
    assert card(answered(passed_without_report=True)).summary.endswith(
        "25% left. Its block passed with no report."
    )


# Timeline


def test_the_timeline_highlights_the_block() -> None:
    drawn = card(answered()).timeline
    assert drawn is not None
    assert "bold $accent" in drawn
    shown = plain(drawn)
    assert "Fri 2026-11-20" in shown
    assert "09:00 ▓▓ 09:00–09:23 Login page" in shown
    assert "▓▓ this issue" in shown  # the legend
    assert "window" not in shown  # the owner's window is not known here


def test_no_block_no_timeline() -> None:
    assert card(answered(scheduled=None)).timeline is None
    assert card(NO_PLAN).timeline is None


# Other shapes


def test_no_approved_plan() -> None:
    view = card(NO_PLAN)
    assert (view.title, view.issue_id) == ("Settings page", "card-s")
    assert (view.badge.text, view.badge.css_class) == (
        "◌ Not planned",
        "badge-unplanned",
    )
    assert view.summary == "No approved plan includes this issue yet."
    assert view.callout is None


def test_ambiguous_keeps_the_api_order() -> None:
    status = parse_issue_status(200, AMBIGUOUS)
    assert not isinstance(status, RequestFailure)
    view = status_view.render(status, query="login", today=TODAY, zone=NEW_YORK)
    assert isinstance(view, MatchList)
    assert view.header == '3 issues match "login". Pick one:'
    assert [match.issue_id for match in view.matches] == ["card-c", "card-r", "card-t"]


def test_a_long_title_is_cut_and_the_id_kept() -> None:
    match = IssueRef("6afbc544721ea7f145ad1445", "A very long title " * 10)
    shown = plain(status_view.option_markup(match, 72))
    assert len(shown) <= 72
    assert shown.endswith("…  (6afbc544721ea7f145ad1445)")


def test_a_short_title_is_kept_whole() -> None:
    shown = plain(status_view.option_markup(IssueRef("card-c", "Login page"), 72))
    assert shown == "Login page  (card-c)"


# Boundary and style


def _imports(module: str) -> list[ast.ImportFrom | ast.Import]:
    tree = ast.parse((SRC / module).read_text())
    return [n for n in ast.walk(tree) if isinstance(n, ast.Import | ast.ImportFrom)]


def test_the_view_uses_only_the_clients_result_types() -> None:
    names = set()
    for node in _imports("status_view.py"):
        if isinstance(node, ast.Import):
            assert all(a.name.split(".")[0] != "httpx" for a in node.names)
        elif node.module == "focus_day_tui.client":
            names |= {alias.name for alias in node.names}
        else:
            assert (node.module or "").split(".")[0] != "httpx"
    assert names <= {
        "IssueRef",
        "IssueStatus",
        "Scheduled",
        "StatusAmbiguous",
        "StatusAnswered",
        "StatusNoPlan",
    }


def test_no_hex_colors_in_python() -> None:
    assert not re.search(r"#[0-9a-fA-F]{6}\b", (SRC / "status_view.py").read_text())


# Parsing


@pytest.mark.parametrize(
    "body",
    [
        {"status": "answered"},
        answered(remaining_percent=True),
        answered(remaining_percent=101),
        answered(scheduled={"start": "2026-11-20T09:00:00", "end": "x"}),
        answered(
            scheduled={
                "start": "2026-11-20T10:00:00-05:00",
                "end": "2026-11-20T09:00:00-05:00",
            }
        ),
        answered(day="2026-02-30"),
        {"status": "maybe"},
        {"status": "ambiguous", "matches": [{"issue_id": 1, "title": "x"}]},
        [],
    ],
)
def test_an_unknown_200_is_unexpected(body: object) -> None:
    assert parse_issue_status(200, body) == RequestFailure("unexpected", 200)


def test_the_owner_is_you_when_the_caller_owns_it() -> None:
    view = card(answered(owner_is_you=True))
    assert view.summary.startswith("Owned by you. Scheduled")
    assert view.rows[0].markup == "You"


def test_a_later_planned_day_is_scheduled_with_the_block_shown() -> None:
    view = card(
        answered(
            day="2026-11-25",
            last_planned_day="2026-11-25",
            scheduled={
                "start": "2026-11-25T09:00:00-05:00",
                "end": "2026-11-25T10:30:00-05:00",
            },
        )
    )
    assert view.badge.text == "● Scheduled"
    assert view.timeline is not None
    assert "09:00–10:30" in view.summary


def test_an_older_server_without_owner_is_you_reads_as_false() -> None:
    body = answered()
    del body["owner_is_you"]
    assert parsed(body).owner_is_you is False


def test_answered_parses() -> None:
    status = parsed(answered(owner_is_you=True))
    assert status.owner == "tyler"
    assert status.owner_is_you is True
    assert status.scheduled is not None
    assert status.scheduled.start.utcoffset() is not None
