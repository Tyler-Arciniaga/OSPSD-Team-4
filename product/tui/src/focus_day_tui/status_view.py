"""What an issue-status answer looks like, independent of how it was asked.

Pure: an `IssueStatus` plus today and the display time zone in, plain values
and Textual markup out, so it is tested without an app or HTTP. The Status
screen's text box asks today; the Level 3 agent will ask later, and both
show the answer through this module unchanged.

Every state shown comes from the response. Lateness in particular is the
API's `passed_without_report`, never worked out here from the clock.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from textual.markup import escape

from focus_day_tui import timeline
from focus_day_tui.client import (
    IssueRef,
    IssueStatus,
    Scheduled,
    StatusAmbiguous,
    StatusAnswered,
    StatusNoPlan,
)

BAR_CELLS = 20
NO_PLAN = "No approved plan includes this issue yet."
NO_PROGRESS = "No progress reported yet."
NOTHING_LEFT = "Nothing left"

# One CSS class per kind in app.tcss: `badge-<kind>`.
BadgeKind = Literal["scheduled", "overdue", "unscheduled", "unplanned"]


@dataclass(frozen=True)
class Badge:
    text: str  # starts with a glyph, so the states differ without color
    kind: BadgeKind

    @property
    def css_class(self) -> str:
        return f"badge-{self.kind}"


@dataclass(frozen=True)
class Row:
    label: str
    markup: str


@dataclass(frozen=True)
class IssueCard:
    """`answered` or `no_approved_plan`: one issue's card."""

    title: str
    issue_id: str
    badge: Badge
    rows: tuple[Row, ...]
    callout: str | None  # the warning when its block passed with no report
    summary: str  # the answer as one plain sentence (#88's wording)
    timeline: str | None  # markup, only when there is a block to draw


@dataclass(frozen=True)
class MatchList:
    """`ambiguous`: the person picks one match."""

    header: str
    matches: tuple[IssueRef, ...]


StatusView = IssueCard | MatchList


def relative_day(day: date, today: date) -> str:
    """`today`, `tomorrow`, `yesterday`, otherwise `Tue 2026-11-24`."""
    match (day - today).days:
        case 0:
            return "today"
        case 1:
            return "tomorrow"
        case -1:
            return "yesterday"
    return day.strftime("%a %Y-%m-%d")


def on_day(day: date, today: date) -> str:
    """`relative_day` as a phrase: `today`, or `on Tue 2026-11-24`."""
    text = relative_day(day, today)
    return text if text in ("today", "tomorrow", "yesterday") else f"on {text}"


def duration(start: datetime, end: datetime) -> str:
    """`23 min`, `2 h`, `1 h 30 min`."""
    minutes = int((end - start).total_seconds() // 60)
    hours, rest = divmod(minutes, 60)
    if not hours:
        return f"{rest} min"
    return f"{hours} h" if not rest else f"{hours} h {rest} min"


def remaining_markup(percent: int | None) -> str:
    """A bar of the share done, then what is left."""
    if percent is None:
        return f"[dim]{NO_PROGRESS}[/dim]"
    done = round((100 - percent) * BAR_CELLS / 100)
    bar = f"[$success]{'█' * done}[/][dim]{'░' * (BAR_CELLS - done)}[/dim]"
    left = NOTHING_LEFT if percent == 0 else f"{percent}% left"
    return f"{bar}  {left}"


def _remaining_sentence(percent: int | None) -> str:
    if percent is None:
        return NO_PROGRESS
    return f"{NOTHING_LEFT}." if percent == 0 else f"{percent}% left."


def _local(block: Scheduled, zone: ZoneInfo) -> tuple[datetime, datetime]:
    return block.start.astimezone(zone), block.end.astimezone(zone)


def _span(start: datetime, end: datetime) -> str:
    return f"{start:%H:%M}–{end:%H:%M}"


def badge(status: StatusAnswered, today: date) -> Badge:
    if status.passed_without_report:
        return Badge("⚠ Block passed, no report", "overdue")
    if status.scheduled is not None:
        return Badge("● Scheduled", "scheduled")
    return Badge(f"○ Not scheduled {on_day(status.day, today)}", "unscheduled")


def _callout(status: StatusAnswered, today: date, zone: ZoneInfo) -> str | None:
    if not status.passed_without_report:
        return None
    when = on_day(status.last_planned_day, today)
    # The flag is about the block on `last_planned_day`; its end time is
    # known only when that is also the day asked about.
    if status.scheduled is not None and status.day == status.last_planned_day:
        _, end = _local(status.scheduled, zone)
        return f"Its block {when} ended at {end:%H:%M} with no progress report."
    return f"Its block {when} ended with no progress report."


def _timeline(title: str, block: Scheduled, zone: ZoneInfo) -> str:
    start, end = _local(block, zone)
    day = start.date()
    midnight = datetime.combine(day, datetime.min.time(), zone)
    first = int((start - midnight) / timedelta(minutes=1))
    last = int((end - midnight) / timedelta(minutes=1))
    slot = timeline.SLOT_MINUTES
    shown = (max(0, first - first % slot - slot), last + slot - last % slot + slot)
    return timeline.render(
        day,
        zone.key,
        None,
        [timeline.Item("status", first, last, title)],
        span=shown,
        legend_kinds=("status",),
    )


def answered_card(status: StatusAnswered, today: date, zone: ZoneInfo) -> IssueCard:
    if status.owner_is_you:
        rows = [Row("Owner", "You")]
        summary = ["Owned by you."]
    else:
        rows = [Row("Owner", escape(status.owner))]
        summary = [f"Owned by {status.owner}."]
    if status.scheduled is not None:
        start, end = _local(status.scheduled, zone)
        day = relative_day(start.date(), today)
        rows.append(
            Row(
                "When",
                f"{day} · [b]{_span(start, end)}[/b] ({duration(start, end)})"
                f"  [dim]{start.tzname() or zone.key}[/dim]",
            )
        )
        summary.append(f"Scheduled {day} {_span(start, end)}.")
    else:
        rows.append(
            Row(
                "When",
                f"Not scheduled {on_day(status.day, today)}. Last planned "
                f"{on_day(status.last_planned_day, today)}.",
            )
        )
        summary.append(f"Not scheduled {on_day(status.day, today)}.")
    rows.append(Row("Remaining", remaining_markup(status.remaining_percent)))
    summary.append(_remaining_sentence(status.remaining_percent))
    if status.passed_without_report:
        summary.append("Its block passed with no report.")
    return IssueCard(
        title=status.issue.title,
        issue_id=status.issue.issue_id,
        badge=badge(status, today),
        rows=tuple(rows),
        callout=_callout(status, today, zone),
        summary=" ".join(summary),
        timeline=None
        if status.scheduled is None
        else _timeline(status.issue.title, status.scheduled, zone),
    )


def no_plan_card(status: StatusNoPlan) -> IssueCard:
    return IssueCard(
        title=status.issue.title,
        issue_id=status.issue.issue_id,
        badge=Badge("◌ Not planned", "unplanned"),
        rows=(Row("Plan", NO_PLAN),),
        callout=None,
        summary=NO_PLAN,
        timeline=None,
    )


def match_list(status: StatusAmbiguous, query: str) -> MatchList:
    count = len(status.matches)
    asked = f' "{query}"' if query else ""
    return MatchList(f"{count} issues match{asked}. Pick one:", status.matches)


def render(
    status: IssueStatus, *, query: str, today: date, zone: ZoneInfo
) -> StatusView:
    """The view for one answer. `query` is what was asked, for the match list."""
    match status:
        case StatusAnswered():
            return answered_card(status, today, zone)
        case StatusNoPlan():
            return no_plan_card(status)
        case StatusAmbiguous():
            return match_list(status, query)


def option_markup(match: IssueRef, width: int) -> str:
    """`title  (id)` in at most `width` cells: a long title is cut with `…`,
    the ID is always kept whole."""
    suffix = f"  ({match.issue_id})"
    room = max(1, width - len(suffix))
    title = match.title
    if len(title) > room:
        title = title[: max(0, room - 1)].rstrip() + "…"
    return f"{escape(title)}[dim]{escape(suffix)}[/dim]"
