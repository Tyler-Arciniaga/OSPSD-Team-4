"""The Status screen: ask about one issue, see `GET /v1/issue-status`'s answer.

The input is a placeholder (`status_query.py`); the answer is drawn by
`status_view.py`, which does not care how the question was asked. The HTTP
call runs in a Textual worker. Each request gets a number, and only the
latest one may draw its result, so a request that was stopped (`Esc`) or
replaced by a newer one never shows up late.
"""

from typing import TYPE_CHECKING, ClassVar, cast
from zoneinfo import ZoneInfo

from textual import events, on, work
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.markup import escape
from textual.screen import Screen
from textual.widgets import Footer, Input, Label, LoadingIndicator, OptionList, Static
from textual.widgets.option_list import Option

from focus_day_tui import status_view
from focus_day_tui.client import (
    IssueRef,
    RequestFailure,
    needs_trello_list,
    reconnect_provider,
)
from focus_day_tui.form import parse_zone
from focus_day_tui.messages import status_failure_lines
from focus_day_tui.reconnect_banner import ReconnectBanner
from focus_day_tui.status_query import FieldProblems, StatusQuery, parse_status_query
from focus_day_tui.status_view import IssueCard, MatchList
from focus_day_tui.tabs import tab_line

if TYPE_CHECKING:
    from focus_day_tui.app import FocusDayApp

HINT = "Type an issue title, or id:<issue id>, and press Enter."
STOPPED = "Stopped waiting."
# Below this width the timeline goes under the card instead of beside it.
SIDE_BY_SIDE_WIDTH = 100
ROW_LABEL_WIDTH = 10

# Which input each `invalid_input` detail belongs next to (ERRORS.md).
FIELD_FOR_API = {"issue_id": "query", "title": "query", "day": "day"}
ERROR_WIDGET = {"query": "#error-query", "day": "#error-status-day"}


class StatusScreen(Screen[None]):
    TAB = "status"
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "stop_waiting", "Stop waiting"),
        # Reached when nothing is loading (check_action). Shown, because
        # the footer hides the single-key shortcuts while a field has focus.
        Binding("escape", "back", "Back"),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.loading_text: str | None = None
        self.request_number = 0
        self.matches: tuple[IssueRef, ...] = ()
        self.card: IssueCard | None = None

    @property
    def focus_app(self) -> FocusDayApp:
        return cast("FocusDayApp", self.app)

    # Layout

    def compose(self) -> ComposeResult:
        yield Static(tab_line("status", self.focus_app.display_name), id="tabs")
        with Vertical(id="ask"):
            with Horizontal(classes="line"):
                yield Label("Ask about an issue", id="query-label")
                yield Input(
                    placeholder="issue title, or id:<issue id>",
                    id="query",
                    compact=True,
                )
                yield Label("Day", id="status-day-label")
                yield Input(placeholder="YYYY-MM-DD", id="status-day", compact=True)
            yield Static("", id="error-query", classes="field-error")
            yield Static("", id="error-status-day", classes="field-error")
        with VerticalScroll(id="answer"):
            with Horizontal(id="status-loading"):
                yield LoadingIndicator()
                yield Label("", id="status-loading-text")
            yield ReconnectBanner()
            yield Static("", id="status-messages")
            yield Static("", id="matches-header")
            yield OptionList(id="matches")
            with Horizontal(id="result"):
                with Vertical(id="card"):
                    with Horizontal(id="card-head"):
                        yield Static("", id="card-title")
                        yield Static("", id="card-id")
                    yield Static("", id="badge")
                    yield Static("", id="card-rows")
                    yield Static("", id="callout")
                yield Static("", id="status-timeline")
            yield Static("", id="summary")
        yield Footer()

    def on_mount(self) -> None:
        self.show_waiting(None)
        self.clear_answer()
        self.show_messages([HINT])
        self._fit_layout(self.app.size.width)

    def switch_account(self) -> None:
        """Another account, or none, is signed in: drop the previous one's
        answer, and any question still on its way."""
        self.request_number += 1
        self.workers.cancel_group(self, "status")
        self.show_waiting(None)
        self.clear_answer()
        self.show_messages([HINT])

    def on_screen_resume(self) -> None:
        if self.loading_text is None:
            self.query_one("#query", Input).focus()

    def on_resize(self, event: events.Resize) -> None:
        self._fit_layout(event.size.width)

    def _fit_layout(self, width: int) -> None:
        self.query_one("#result").set_class(width < SIDE_BY_SIDE_WIDTH, "narrow")

    @property
    def display_zone(self) -> ZoneInfo:
        return parse_zone(self.focus_app.system_zone) or ZoneInfo("UTC")

    # Showing things

    def show_messages(self, lines: list[str], kind: str = "info") -> None:
        panel = self.query_one("#status-messages", Static)
        panel.set_classes(kind)
        panel.update(escape("\n".join(lines)))
        panel.display = bool(lines)

    def show_field_errors(self, problems: FieldProblems) -> None:
        for field, selector in ERROR_WIDGET.items():
            widget = self.query_one(selector, Static)
            widget.update(escape(problems.get(field, "")))
            widget.display = field in problems

    def show_waiting(self, text: str | None) -> None:
        self.loading_text = text
        self.query_one("#status-loading").display = text is not None
        self.query_one("#status-loading-text", Label).update(escape(text or ""))
        self.refresh_bindings()

    def clear_answer(self) -> None:
        """Nothing of an earlier answer stays on screen."""
        self.card = None
        self.matches = ()
        for selector in ("#matches-header", "#matches", "#result", "#summary"):
            self.query_one(selector).display = False
        self.query_one("#matches", OptionList).clear_options()
        self.show_messages([])
        self.query_one(ReconnectBanner).hide()

    def show_card(self, card: IssueCard) -> None:
        self.card = card
        self.query_one("#card-title", Static).update(f"[b]{escape(card.title)}[/b]")
        self.query_one("#card-id", Static).update(escape(card.issue_id))
        badge = self.query_one("#badge", Static)
        badge.set_classes(card.badge.css_class)
        badge.update(escape(card.badge.text))
        self.query_one("#card-rows", Static).update(
            "\n".join(
                f"[b]{row.label:<{ROW_LABEL_WIDTH}}[/b] {row.markup}"
                for row in card.rows
            )
        )
        callout = self.query_one("#callout", Static)
        callout.update(escape(card.callout or ""))
        callout.display = card.callout is not None
        drawn = self.query_one("#status-timeline", Static)
        drawn.update(card.timeline or "")
        drawn.display = card.timeline is not None
        summary = self.query_one("#summary", Static)
        summary.update(escape(card.summary))
        self.query_one("#result").display = True
        summary.display = True

    def show_matches(self, matches: MatchList) -> None:
        self.matches = matches.matches
        header = self.query_one("#matches-header", Static)
        header.update(escape(matches.header))
        header.display = True
        options = self.query_one("#matches", OptionList)
        width = max(20, self.app.size.width - 8)
        options.add_options(
            Option(
                Content.from_markup(status_view.option_markup(match, width)),
                id=str(index),
            )
            for index, match in enumerate(matches.matches)
        )
        options.display = True
        options.highlighted = 0
        options.focus()

    # Asking

    @on(Input.Submitted)
    def submit(self) -> None:
        parsed = parse_status_query(
            self.query_one("#query", Input).value,
            self.query_one("#status-day", Input).value,
        )
        if isinstance(parsed, dict):
            self.show_field_errors(parsed)
            return
        self.show_field_errors({})
        self.ask(parsed, self.query_one("#query", Input).value.strip())

    @on(OptionList.OptionSelected, "#matches")
    def pick(self, event: OptionList.OptionSelected) -> None:
        match = self.matches[int(event.option.id or 0)]
        day = self.query_one("#status-day", Input).value.strip() or None
        self.ask(StatusQuery(issue_id=match.issue_id, day=day), match.title)
        self.query_one("#query", Input).focus()

    def ask(self, query: StatusQuery, asked: str) -> None:
        self.request_number += 1
        self.clear_answer()
        self.show_waiting(f"Looking up {query.describe()}…")
        self.run_query(query, asked, self.request_number)

    @work(exclusive=True, group="status")
    async def run_query(self, query: StatusQuery, asked: str, number: int) -> None:
        app = self.focus_app
        outcome = await app.client.issue_status(
            issue_id=query.issue_id, title=query.title, day=query.day
        )
        if number != self.request_number:
            return  # stopped, or replaced by a newer question
        self.show_waiting(None)
        if isinstance(outcome, RequestFailure):
            self.show_failure(outcome)
            return
        view = status_view.render(
            outcome, query=asked, today=app.today, zone=self.display_zone
        )
        if isinstance(view, MatchList):
            self.show_matches(view)
        else:
            self.show_card(view)

    def show_failure(self, failure: RequestFailure) -> None:
        client = self.focus_app.client
        unplaced = None
        if failure.error is not None and failure.error.code == "invalid_input":
            placed: FieldProblems = {}
            rest: list[tuple[str, str]] = []
            for name, message in failure.error.details:
                field = FIELD_FOR_API.get(name)
                if field is None:
                    rest.append((name, message))
                else:
                    placed[field] = (
                        f"{placed[field]}; {message}" if field in placed else message
                    )
            self.show_field_errors(placed)
            unplaced = tuple(rest)
        self.show_messages(
            status_failure_lines(
                failure,
                api_url=client.base_url,
                timeout=client.timeout,
                unplaced_details=unplaced,
            ),
            "error",
        )
        provider = reconnect_provider(failure.error)
        if provider is not None:
            self.query_one(ReconnectBanner).show(provider)
        if needs_trello_list(failure.error):
            self.focus_app.choose_list()

    # Actions

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        waiting = self.loading_text is not None
        if action == "stop_waiting":
            return waiting
        if action == "back":
            return not waiting
        return True

    def action_stop_waiting(self) -> None:
        self.request_number += 1  # whatever comes back now is not drawn
        self.workers.cancel_group(self, "status")
        self.show_waiting(None)
        self.show_messages([STOPPED], "error")

    def action_back(self) -> None:
        """Esc: from the match list back to the query, else out of the field
        (so the single-key shortcuts work)."""
        if self.focused is self.query_one("#matches"):
            self.query_one("#query", Input).focus()
        else:
            self.set_focus(None)
