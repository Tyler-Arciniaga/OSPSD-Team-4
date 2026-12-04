"""The Textual app for Focus day, Status and Agent.

Submit asks the service to propose a plan, which books nothing; `b` books
that exact plan by confirming it (`confirm`, `approved_plan` and the
proposal's `approval_id`, #90 and #116).

Every HTTP call runs in a Textual worker, so the screen stays responsive
(`Esc` stops waiting, `q` quits) while the API works. The screen converts
the form into the API's request shape and shows what comes back; it never
decides what to plan, book or retry.

Status and Agent are installed screens. Opening either keeps the Focus day
form available underneath.

Sign-in (#108): with no credential, the sign-in screen (`signin_screen.py`)
is pushed over Focus day at start. When the session ends mid-run, the
client awaits `request_sign_in`, which pushes the same screen over the
current one and returns once signed in; the request is then retried and no
form loses its values. Sign out and Sign out everywhere are in the command
palette (Ctrl+P); they also end a sign-in kept in the keychain or the
credentials file by an earlier run (`signout.py`).

The screens hold one account's work: a proposal to book, a run to retry,
answers. When another account (or none) is signed in, they drop it
(`switch_account`), a request still running included, so nobody can book,
retry or read what the previous account left on screen. Signing in again as
the same account after a session ended keeps it all.
"""

import asyncio
import webbrowser
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, ClassVar, cast
from zoneinfo import ZoneInfo

import httpx
from textual import on, work
from textual.app import App, ComposeResult, SystemCommand
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.markup import escape
from textual.screen import ModalScreen, Screen
from textual.widgets import Button, Footer, Input, Label, LoadingIndicator, Static

from focus_day_tui import timeline
from focus_day_tui.account_screen import AccountScreen
from focus_day_tui.agent_screen import AgentScreen
from focus_day_tui.choose_list_screen import ChooseListScreen
from focus_day_tui.client import (
    ApiClient,
    ApiError,
    Connection,
    FocusDayResult,
    Plan,
    RequestFailure,
    needs_trello_list,
    plan_or_none,
    reconnect_provider,
)
from focus_day_tui.connect_flow import CONNECT_TIMEOUT, POLL_INTERVAL
from focus_day_tui.connections_screen import ConnectionsScreen
from focus_day_tui.credentials import CredentialStore
from focus_day_tui.form import (
    BusyRow,
    FormValues,
    build_request,
    form_key_for_api_field,
    parse_clock,
    parse_day,
    parse_zone,
)
from focus_day_tui.messages import (
    BOOK_HINT,
    FIX_AND_SUBMIT,
    NOTHING_TO_RETRY,
    PROPOSAL_DROPPED,
    PROPOSED,
    RETRY_HINT,
    SKIPPED_NOTE,
    error_lines,
    failure_lines,
    skipped_lines,
    step_lines,
)
from focus_day_tui.reconnect_banner import ReconnectBanner
from focus_day_tui.signin import SIGN_IN_TIMEOUT, OpenBrowser
from focus_day_tui.signin_screen import SignInScreen
from focus_day_tui.signout import sign_out_device
from focus_day_tui.state import LastRun, LocalStateStore, Preferences
from focus_day_tui.status_screen import StatusScreen
from focus_day_tui.tabs import Tab, tab_line
from focus_day_tui.zones import system_timezone

# The deployed service, so an installed `focus-day` works with no flags.
# Local development overrides them (README.md, "Local development").
DEFAULT_API_URL = "https://ospsd-team4-product.onrender.com"
DEFAULT_AGENT_URL = "https://ospsd-team4-product-agent.onrender.com"
DEFAULT_TIMEOUT = 60.0
STATUS_SCREEN = "status"
AGENT_SCREEN = "agent"
CONNECTIONS_SCREEN = "connections"
ACCOUNT_SCREEN = "account"
# The installed screen of each tab but Focus day, the base screen.
TAB_SCREENS: dict[Tab, str] = {
    "status": STATUS_SCREEN,
    "agent": AGENT_SCREEN,
    "connections": CONNECTIONS_SCREEN,
    "account": ACCOUNT_SCREEN,
}
TAB_ACTIONS = ("focus_day", "status", "agent", "connections", "account")

WAITING_PROPOSE = "Planning your focus blocks…"
WAITING_BOOK = "Booking your focus blocks…"
WAITING_RETRY = "Finishing your bookings…"
# Request fields that say what to do with the plan, not what to plan.
CONFIRM_FIELDS = ("confirm", "approved_plan", "approval_id", "replay")
STOPPED_WAITING = (
    "Stopped waiting. The service may still finish: "
    "check your calendar before submitting again."
)


@dataclass(frozen=True)
class Proposal:
    """A plan shown for approval, and the request that produced it."""

    request: dict[str, Any]
    plan: Plan
    approval_id: str

    def confirm_request(self) -> dict[str, Any]:
        """The same request, booking exactly this plan, sent back as received
        with the approval the service gave it."""
        return self.request | {
            "confirm": True,
            "approved_plan": self.plan.raw,
            "approval_id": self.approval_id,
        }


class BusyRowWidget(Vertical):
    """One busy interval: start and end as HH:MM, and a remove button."""

    def __init__(self, start: str = "", end: str = "") -> None:
        super().__init__(classes="busy-row")
        self._start, self._end = start, end

    def compose(self) -> ComposeResult:
        with Horizontal(classes="line"):
            yield Input(
                self._start, placeholder="HH:MM", classes="busy-start", compact=True
            )
            yield Static("–", classes="dash")
            yield Input(
                self._end, placeholder="HH:MM", classes="busy-end", compact=True
            )
            yield Button("remove", classes="remove-busy", compact=True)
        yield Static("", classes="field-error")

    @property
    def value(self) -> BusyRow:
        return BusyRow(
            start=self.query_one(".busy-start", Input).value,
            end=self.query_one(".busy-end", Input).value,
        )


class FocusDayScreen(Screen[None]):
    TAB = "focus_day"
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("b", "book", "Book"),
        Binding("r", "retry", "Retry"),
        # Reached only when Retry is unavailable (check_action hides it).
        Binding("r", "nothing_to_retry", show=False),
        Binding("c", "copy_doc", "Copy doc path"),
        Binding("escape", "stop_waiting", "Stop waiting"),
        Binding("escape", "leave_field", show=False),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.loading_text: str | None = None
        self.last_run: LastRun | None = None
        self.proposal: Proposal | None = None
        self.doc_path: str | None = None
        self.requested = False
        # Blocks of the last result, and the day/zone they were drawn for.
        self.result_items: list[timeline.Item] = []
        self.result_day: str | None = None

    @property
    def focus_app(self) -> FocusDayApp:
        return cast(FocusDayApp, self.app)

    # Layout

    def compose(self) -> ComposeResult:
        app = self.focus_app
        saved = app.store.load_preferences()
        yield Static(tab_line("focus_day", app.display_name), id="tabs")
        with Horizontal(id="main"):
            with VerticalScroll(id="form"):
                yield Static("", id="planning-as")
                yield from self._field(
                    "Day", "day", app.today.isoformat(), placeholder="YYYY-MM-DD"
                )
                with Horizontal(classes="line"):
                    yield Label("Window", classes="field-label")
                    yield Input(
                        saved.window_start,
                        placeholder="HH:MM",
                        id="window-start",
                        compact=True,
                    )
                    yield Static("–", classes="dash")
                    yield Input(
                        saved.window_end,
                        placeholder="HH:MM",
                        id="window-end",
                        compact=True,
                    )
                yield Static("", id="error-window", classes="field-error")
                yield from self._field(
                    "Block min",
                    "block_minutes",
                    saved.block_minutes,
                    placeholder="service default",
                )
                yield from self._field(
                    "Time zone", "timezone", saved.timezone or app.system_zone
                )
                yield Label("Busy", classes="section")
                yield Vertical(id="busy-rows")
                yield Button("+ add busy time", id="add-busy", compact=True)
                yield Button("Submit", id="submit", variant="primary", compact=True)
            with VerticalScroll(id="right"):
                yield Static("", id="timeline")
                yield Static("", id="unscheduled")
        with VerticalScroll(id="results"):
            with Horizontal(id="loading"):
                yield LoadingIndicator()
                yield Label("", id="loading-text")
            yield ReconnectBanner()
            yield Static("", id="steps")
            yield Static("", id="messages")
            yield Static("", id="doc")
            yield Static("", id="doc-preview", markup=False)
        yield Footer()

    def _field(
        self, label: str, key: str, value: str, placeholder: str = ""
    ) -> ComposeResult:
        with Horizontal(classes="line"):
            yield Label(label, classes="field-label")
            yield Input(
                value, placeholder=placeholder, id=key.replace("_", "-"), compact=True
            )
        yield Static("", id=f"error-{key.replace('_', '-')}", classes="field-error")

    def on_mount(self) -> None:
        self.last_run = self._own_last_run()
        self.query_one("#loading").display = False
        self.show_planning_as()
        self.refresh_timeline()
        self.check_service()

    def _own_last_run(self) -> LastRun | None:
        """The saved run to retry, when the signed-in account made it."""
        app = self.focus_app
        run = app.store.load_last_run()
        if run is None or app.account is None or run.user_id != app.account:
            return None
        return run

    def switch_account(self) -> None:
        """Another account, or none, is signed in: drop the previous one's
        proposal, run to retry and result, and any request still running.
        The form keeps what was typed."""
        self.workers.cancel_group(self, "request")
        self.show_waiting(None)
        self.proposal = None
        self.last_run = self._own_last_run()
        self.doc_path = None
        self.requested = False
        self.result_items = []
        self.result_day = None
        for selector in ("#steps", "#unscheduled", "#doc", "#doc-preview"):
            self.query_one(selector, Static).update("")
        self.query_one(ReconnectBanner).hide()
        self.show_planning_as()
        self.refresh_timeline()
        self.refresh_bindings()
        self.check_service()

    def show_planning_as(self) -> None:
        """Whose focus day this is: the signed-in account's."""
        name = self.focus_app.display_name
        self.query_one("#planning-as", Static).update(
            f"Planning as [b]{escape(name)}[/b]" if name else ""
        )

    def _get(self, widget_id: str) -> str:
        return self.query_one(f"#{widget_id}", Input).value

    # Form

    def form_values(self) -> FormValues:
        return FormValues(
            day=self._get("day"),
            window_start=self._get("window-start"),
            window_end=self._get("window-end"),
            block_minutes=self._get("block-minutes"),
            timezone=self._get("timezone"),
            busy=tuple(row.value for row in self.query(BusyRowWidget)),
        )

    def show_field_errors(self, errors: dict[str, str]) -> None:
        for widget in self.query("#form .field-error"):
            cast(Static, widget).update("")
        rows = list(self.query(BusyRowWidget))
        for key, message in errors.items():
            if key.startswith("busy["):
                index = int(key[5:-1])
                if index < len(rows):
                    rows[index].query_one(".field-error", Static).update(
                        escape(message)
                    )
                continue
            self.query_one(f"#error-{key.replace('_', '-')}", Static).update(
                escape(message)
            )

    def show_messages(self, lines: list[str], kind: str = "info") -> None:
        panel = self.query_one("#messages", Static)
        panel.set_classes(kind)
        panel.update(escape("\n".join(lines)))

    @on(Input.Changed)
    def _form_changed(self) -> None:
        self.drop_proposal()
        self.refresh_timeline()

    def drop_proposal(self) -> None:
        """Forget the proposal once the form no longer says what it planned."""
        if self.proposal is None:
            return
        self.proposal = None
        self.result_items = []
        self.query_one("#unscheduled", Static).update("")
        self.query_one("#doc-preview", Static).update("")
        self.show_messages([PROPOSAL_DROPPED])
        self.refresh_bindings()

    @on(Button.Pressed, "#add-busy")
    async def add_busy_row(self) -> None:
        row = BusyRowWidget()
        await self.query_one("#busy-rows").mount(row)
        row.query_one(".busy-start", Input).focus()

    @on(Button.Pressed, ".remove-busy")
    async def remove_busy_row(self, event: Button.Pressed) -> None:
        row = event.button.query_ancestor(BusyRowWidget)
        await row.remove()
        self.drop_proposal()
        self.refresh_timeline()

    @on(Button.Pressed, "#submit")
    @on(Input.Submitted)
    def submit(self) -> None:
        if self.loading_text is not None:
            return
        values = self.form_values()
        body, errors = build_request(values)
        self.show_field_errors(errors)
        if body is None:
            self.show_messages(["Some fields need fixing.", FIX_AND_SUBMIT], "error")
            return
        self.run_focus_day(body, waiting=WAITING_PROPOSE, values=values)

    # Timeline

    def refresh_timeline(self) -> None:
        """Draw what the form says now, plus the last result's blocks."""
        values = self.form_values()
        day = parse_day(values.day)
        zone_name = values.timezone.strip() or "UTC"
        start = parse_clock(values.window_start)
        end = parse_clock(values.window_end)
        window = (start, end) if start and end and start < end else None
        busy: list[tuple[time, time]] = []
        for row in values.busy:
            begin, finish = parse_clock(row.start), parse_clock(row.end)
            if begin and finish and begin < finish:
                busy.append((begin, finish))
        items = timeline.busy_items(busy)
        if day is not None and day.isoformat() == self.result_day:
            items += self.result_items
        self.query_one("#timeline", Static).update(
            timeline.render(day, zone_name, window, items)
        )

    # Requests

    def show_waiting(self, text: str | None) -> None:
        self.loading_text = text
        self.query_one("#loading").display = text is not None
        self.query_one("#loading-text", Label).update(text or "")
        self.query_one("#form").disabled = text is not None
        if text is not None:
            self.set_focus(None)
        self.refresh_bindings()

    @work(exclusive=True, group="ready")
    async def check_service(self) -> None:
        app = self.focus_app
        self.show_messages([f"Checking the service at {app.client.base_url}…"])
        failure = await app.client.ready()
        if self.requested:
            return  # the person already submitted; keep that result on screen
        if failure is not None:
            self.show_messages(
                failure_lines(
                    failure, api_url=app.client.base_url, timeout=app.client.timeout
                ),
                "error",
            )
        elif self.last_run is not None:
            request = self.last_run.request
            self.show_messages(
                [
                    f"The focus day for {request.get('day', '?')} stopped partway.",
                    RETRY_HINT,
                ]
            )
        else:
            self.show_messages(
                [
                    (
                        f"Connected to {app.client.base_url}. "
                        "Fill in the form and press Submit."
                    )
                ]
            )

    @work(exclusive=True, group="request")
    async def run_focus_day(
        self, body: dict[str, Any], *, waiting: str, values: FormValues | None
    ) -> None:
        self.requested = True
        self.proposal = None
        self.query_one("#doc-preview", Static).update("")
        self.query_one(ReconnectBanner).hide()
        self.show_waiting(waiting)
        try:
            outcome = await self.focus_app.client.focus_day(body)
        finally:
            self.show_waiting(None)
        if isinstance(outcome, RequestFailure):
            self.show_failure(outcome, values)
        else:
            self.show_result(outcome, body, values=values)

    def show_failure(self, failure: RequestFailure, values: FormValues | None) -> None:
        client = self.focus_app.client
        if failure.error and failure.error.code == "invalid_input":
            unplaced = self._place_details(failure.error.details, values)
            lines = error_lines(
                failure.error,
                http_status=failure.http_status,
                unplaced_details=unplaced,
            )
        else:
            lines = failure_lines(
                failure, api_url=client.base_url, timeout=client.timeout
            )
        self.show_messages(lines, "error")
        self.offer_next_step(failure.error)

    def offer_next_step(self, error: ApiError | None) -> None:
        """A 409 `reconnect_required` shows the reconnect banner; a 412 for a
        Trello list nobody chose opens Choose list. The form is not touched."""
        provider = reconnect_provider(error)
        banner = self.query_one(ReconnectBanner)
        if provider is not None:
            banner.show(provider)
        else:
            banner.hide()
        if needs_trello_list(error):
            self.focus_app.choose_list()

    def _place_details(
        self, details: tuple[tuple[str, str], ...], values: FormValues | None
    ) -> tuple[tuple[str, str], ...]:
        """Put each 422 detail next to its field; return those with no field."""
        placed: dict[str, str] = {}
        unplaced: list[tuple[str, str]] = []
        for name, message in details:
            key = form_key_for_api_field(name, values) if values else None
            if key is None:
                unplaced.append((name, message))
            else:
                placed[key] = f"{placed[key]}; {message}" if key in placed else message
        self.show_field_errors(placed)
        return tuple(unplaced)

    def show_result(
        self,
        result: FocusDayResult,
        body: dict[str, Any],
        *,
        values: FormValues | None,
    ) -> None:
        app = self.focus_app
        request = {
            key: value for key, value in body.items() if key not in CONFIRM_FIELDS
        }
        replay = body.get("replay")
        if result.plan is None and isinstance(replay, dict):
            # A replay answers for the plan it was sent.
            result = replace(result, plan=plan_or_none(replay.get("plan")))
        self.query_one("#steps", Static).update(escape("\n".join(step_lines(result))))

        day = parse_day(str(request.get("day", "")))
        zone = parse_zone(str(request.get("timezone", ""))) or ZoneInfo("UTC")
        self.result_day = day.isoformat() if day else None
        self.result_items = timeline.block_items(result, day, zone) if day else []
        self.refresh_timeline()
        unscheduled = result.plan.unscheduled if result.plan else ()
        listed = (
            ["Not scheduled (no free slot): " + ", ".join(unscheduled)]
            if unscheduled
            else []
        ) + skipped_lines(result.skipped)
        self.query_one("#unscheduled", Static).update(escape("\n".join(listed)))
        self.doc_path = result.doc_path
        self.query_one("#doc", Static).update(
            f"Standup doc: [b]{escape(result.doc_path)}[/b]  (press c to copy)"
            if result.doc_path
            else ""
        )
        self.query_one("#doc-preview", Static).update(
            "Standup document preview:\n\n" + result.doc_preview
            if result.status == "proposed" and result.doc_preview is not None
            else ""
        )

        # Only a proposal has an approval to book with: a plan the service
        # recomputed (a 412 on `plan`) is shown, then proposed again.
        self.proposal = (
            Proposal(request, result.plan, result.approval_id)
            if result.plan is not None and result.approval_id is not None
            else None
        )
        if result.status == "proposed":
            lines = [PROPOSED]
            if result.calendar_titles:
                lines.append("Calendar event titles")
                lines.extend(result.calendar_titles.values())
            if unscheduled:
                lines.append(f"{len(unscheduled)} issue(s) did not fit; see the list.")
            if result.skipped:
                lines.append(SKIPPED_NOTE.format(count=len(result.skipped)))
            lines.append(BOOK_HINT)
            self.show_messages(lines, "info")
        elif result.error is None:
            lines = ["Your focus day is booked."]
            if unscheduled:
                lines.append(f"{len(unscheduled)} issue(s) did not fit; see the list.")
            if result.skipped:
                lines.append(SKIPPED_NOTE.format(count=len(result.skipped)))
            try:
                app.store.save_preferences(Preferences.from_request(request))
                app.store.clear_last_run()
            except OSError:
                lines.append(f"Could not save to {app.store.directory}.")
            self.last_run = None
            self.show_messages(lines, "ok")
        else:
            unplaced = None
            if result.error.code == "invalid_input":
                unplaced = self._place_details(result.error.details, values)
            lines = error_lines(
                result.error,
                http_status=result.http_status,
                trace_id=result.trace_id,
                api_url=app.client.base_url,
                timeout=app.client.timeout,
                unplaced_details=unplaced,
            )
            if self.proposal is not None:
                lines.append(BOOK_HINT)
            if result.plan is not None and result.failed_step in (
                "create_events",
                "write_standup_doc",
            ):
                run = LastRun(
                    request=request,
                    plan=result.plan.raw,
                    created=result.created,
                    user_id=app.account or "",
                    connection_ids=result.connection_ids or {},
                )
                try:
                    app.store.save_last_run(run)
                    self.last_run = run
                    lines.append(RETRY_HINT)
                except OSError:
                    lines.append(
                        f"Could not save the run to {app.store.directory}, "
                        "so it cannot be retried from here."
                    )
            self.show_messages(lines, "error")
            self.offer_next_step(result.error)
        self.refresh_bindings()

    # Actions

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        waiting = self.loading_text is not None
        if action == "book":
            return self.proposal is not None and not waiting
        if action == "retry":
            return self.last_run is not None and not waiting
        if action == "copy_doc":
            return self.doc_path is not None
        if action == "stop_waiting":
            return waiting
        if action == "leave_field":
            return not waiting
        return True

    def action_book(self) -> None:
        if self.proposal is not None:
            self.run_focus_day(
                self.proposal.confirm_request(), waiting=WAITING_BOOK, values=None
            )

    def action_retry(self) -> None:
        if self.last_run is not None:
            self.run_focus_day(
                self.last_run.replay_request(), waiting=WAITING_RETRY, values=None
            )

    def action_nothing_to_retry(self) -> None:
        if self.loading_text is None:
            self.show_messages([NOTHING_TO_RETRY])

    def action_copy_doc(self) -> None:
        if self.doc_path:
            self.app.copy_to_clipboard(self.doc_path)
            self.notify(f"Copied {self.doc_path}")

    def action_stop_waiting(self) -> None:
        self.workers.cancel_group(self, "request")
        # A confirm may still book: do not offer to book the same plan again.
        self.proposal = None
        self.query_one("#doc-preview", Static).update("")
        self.show_waiting(None)
        self.show_messages([STOPPED_WAITING], "error")

    def action_leave_field(self) -> None:
        """Esc leaves a text field, so the single-key shortcuts work."""
        self.set_focus(None)


async def open_in_browser(url: str) -> bool:
    """`webbrowser.open` off the event loop (it may start a process)."""
    return await asyncio.to_thread(webbrowser.open, url)


class FocusDayApp(App[None]):
    TITLE = "focus-day"
    CSS_PATH = "app.tcss"
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("f", "focus_day", "Focus day"),
        Binding("s", "status", "Status"),
        Binding("a", "agent", "Agent"),
        Binding("n", "connections", "Connections"),
        Binding("u", "account", "Account"),
        Binding("escape", "leave_agent_field", show=False),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(
        self,
        *,
        api_url: str = DEFAULT_API_URL,
        agent_url: str = DEFAULT_AGENT_URL,
        timeout: float = DEFAULT_TIMEOUT,
        state_dir: Path,
        transport: httpx.AsyncBaseTransport | None = None,
        today: date | None = None,
        system_zone: str | None = None,
        credentials: CredentialStore | None = None,
        notice: str | None = None,
        open_browser: OpenBrowser = open_in_browser,
        sign_in_timeout: float = SIGN_IN_TIMEOUT,
        clock: Callable[[], datetime] | None = None,
        sign_out_stores: Sequence[CredentialStore] = (),
        connect_poll_interval: float = POLL_INTERVAL,
        connect_timeout: float = CONNECT_TIMEOUT,
    ) -> None:
        """`credentials` defaults to memory only (sign in at every start);
        `notice` is shown once at start (credentials.open_store).
        `sign_out_stores` are the other places a sign-in may be kept, ended
        too by Sign out (signout.other_stores). Connecting a provider polls
        every `connect_poll_interval` seconds for up to `connect_timeout`."""
        super().__init__()
        self.agent_url = agent_url
        self.client = ApiClient(
            api_url,
            timeout,
            transport,
            credentials=credentials,
            **({"clock": clock} if clock else {}),
        )
        self.client.sign_in_needed = self._sign_in_needed
        self.sign_out_stores = sign_out_stores
        # The account whose work the screens show (its user ID).
        credential = self.client.credential
        self.account: str | None = None if credential is None else credential.user_id
        self.store = LocalStateStore(state_dir)
        self.today = today or date.today()
        self.system_zone = system_zone or system_timezone()
        self.notice = notice
        self.open_browser = open_browser
        self.sign_in_timeout = sign_in_timeout
        self.connect_poll_interval = connect_poll_interval
        self.connect_timeout = connect_timeout
        self._signing_in: asyncio.Future[None] | None = None

    def get_default_screen(self) -> Screen[Any]:
        # The default screen, not an app mode: with MODES, a screen whose
        # Inputs start with a value fails in a real terminal (Textual 8.2.8,
        # ScreenStackError from Input._watch_selection while the mode's stack
        # is empty). Status is an installed screen pushed over it instead.
        return FocusDayScreen()

    def on_mount(self) -> None:
        self.install_screen(StatusScreen(), name=STATUS_SCREEN)
        self.install_screen(AgentScreen(), name=AGENT_SCREEN)
        self.install_screen(ConnectionsScreen(), name=CONNECTIONS_SCREEN)
        self.install_screen(AccountScreen(), name=ACCOUNT_SCREEN)
        if self.notice:
            self.notify(self.notice, severity="warning", timeout=20)
        if self.client.credential is None:
            self.request_sign_in(None)

    # Signing in and out

    @property
    def display_name(self) -> str | None:
        credential = self.client.credential
        return None if credential is None else credential.display_name

    def request_sign_in(self, message: str | None) -> asyncio.Future[None]:
        """Show the sign-in screen (once, however many ask); the future is
        done when the person has signed in."""
        if self._signing_in is not None and not self._signing_in.done():
            screen = self.screen
            if isinstance(screen, SignInScreen) and message:
                screen.show_message(message)
            return self._signing_in
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._signing_in = future

        def signed_in(_: None) -> None:
            self.refresh_account()
            self.account_changed()
            if not future.done():
                future.set_result(None)

        self.push_screen(SignInScreen(message), signed_in)
        return future

    async def _sign_in_needed(self, message: str) -> None:
        self.refresh_account()
        await self.request_sign_in(message)

    def _open_screens(self) -> list[Screen[Any]]:
        """The stacked screens, and the tab screens that are mounted but not
        shown."""
        screens: list[Screen[Any]] = list(self.screen_stack)
        for name in TAB_SCREENS.values():
            tab_screen = self.get_screen(name)
            if tab_screen not in screens and tab_screen.is_mounted:
                screens.append(tab_screen)
        return screens

    def account_changed(self) -> None:
        """After signing in or out: when the account is not the one whose
        work the screens show, they drop that work."""
        credential = self.client.credential
        current = None if credential is None else credential.user_id
        if current == self.account:
            return
        self.account = current
        for screen in self._open_screens():
            if isinstance(
                screen,
                FocusDayScreen
                | StatusScreen
                | AgentScreen
                | ConnectionsScreen
                | AccountScreen,
            ):
                screen.switch_account()

    def refresh_account(self) -> None:
        """Show who is signed in on every open screen's tab line (and, on
        Focus day, whose day it plans)."""
        for screen in self._open_screens():
            tab = getattr(screen, "TAB", None)
            if tab is None:
                continue
            line = tab_line(tab, self.display_name)
            for widget in screen.query("#tabs"):
                cast(Static, widget).update(line)
            if isinstance(screen, FocusDayScreen):
                screen.show_planning_as()

    def get_system_commands(self, screen: Screen[Any]) -> Iterable[SystemCommand]:
        yield from super().get_system_commands(screen)
        if self.client.credential is not None and not isinstance(screen, SignInScreen):
            yield SystemCommand(
                "Sign out", "End this session on this device", self.action_sign_out
            )
            yield SystemCommand(
                "Sign out everywhere",
                "End every session of your account, on every device",
                self.action_sign_out_everywhere,
            )

    def action_sign_out(self) -> None:
        self.run_sign_out(everywhere=False)

    def action_sign_out_everywhere(self) -> None:
        self.run_sign_out(everywhere=True)

    @work(exclusive=True, group="sign-out")
    async def run_sign_out(self, *, everywhere: bool) -> None:
        message = await sign_out_device(
            self.client, self.sign_out_stores, everywhere=everywhere
        )
        self.refresh_account()
        self.account_changed()
        self.request_sign_in(message)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "leave_agent_field":
            return isinstance(self.screen, AgentScreen) and isinstance(
                self.focused, Input
            )
        # Sign in first, and answer a dialog first: no switching screens
        # from either.
        return not (
            action in TAB_ACTIONS
            and isinstance(self.screen, SignInScreen | ModalScreen)
        )

    def show_tab(self, tab: Tab) -> None:
        """Switch to `tab`: back to the Focus day screen (which keeps its
        form), then the tab's screen over it."""
        if isinstance(self.screen, SignInScreen):
            return
        name = TAB_SCREENS.get(tab)
        if name is not None and self.screen is self.get_screen(name):
            return
        while len(self.screen_stack) > 1 and not isinstance(
            self.screen, FocusDayScreen
        ):
            self.pop_screen()
        if name is None:
            self.call_after_refresh(self._focus_day)
        else:
            self.push_screen(name)

    def _focus_day(self) -> None:
        if isinstance(self.screen, FocusDayScreen):
            self.screen.query_one("#day", Input).focus()

    def action_focus_day(self) -> None:
        self.show_tab("focus_day")

    def action_status(self) -> None:
        if isinstance(self.screen, StatusScreen):
            self.screen.query_one("#query", Input).focus()
        else:
            self.show_tab("status")

    def action_agent(self) -> None:
        self.show_tab("agent")
        self.call_after_refresh(self._focus_agent_question)

    def _focus_agent_question(self) -> None:
        if isinstance(self.screen, AgentScreen):
            self.screen.query_one("#agent-question", Input).focus()

    def action_leave_agent_field(self) -> None:
        self.screen.set_focus(None)

    def action_connections(self) -> None:
        self.show_tab("connections")

    def action_account(self) -> None:
        self.show_tab("account")

    # Connecting a provider, and choosing the Trello list (#115)

    def start_connect(self, provider: str) -> None:
        """Connect (or reconnect) `provider` on the Connections screen."""
        connections = cast(ConnectionsScreen, self.get_screen(CONNECTIONS_SCREEN))
        if self.screen is connections:
            connections.start_connect(provider)
            return
        connections.pending_connect = provider
        self.show_tab("connections")

    def choose_list(self) -> None:
        """Open Choose list, unless it is already open."""
        if not isinstance(self.screen, ChooseListScreen):
            self.push_screen(ChooseListScreen(), self._list_chosen)

    def _list_chosen(self, chosen: Connection | None) -> None:
        connections = cast(ConnectionsScreen, self.get_screen(CONNECTIONS_SCREEN))
        if chosen is not None and connections.is_mounted:
            connections.refresh_connections()
