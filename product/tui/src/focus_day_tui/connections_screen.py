"""The Connections screen: which provider accounts are connected, and what
needs attention (#115).

One row per provider (Trello, Google Calendar, Dropbox) from
`GET /v1/connections`: its status, the account label and, for Trello, the
chosen list as "Board / List" (the API holds only the list id, so the names
come from `GET /v1/connections/trello/lists`). Each row offers Connect or
Reconnect, Disconnect and, for Trello, Choose list.

Connecting opens the provider's page in the browser, shows its address here
too, and polls until the provider shows `connected` (`connect_flow.py`).
Every HTTP call runs in a worker; the rows are loaded when the screen is
shown and after each action.
"""

from typing import TYPE_CHECKING, ClassVar, cast

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, VerticalScroll
from textual.markup import escape
from textual.screen import Screen
from textual.widgets import Button, Footer, Label, LoadingIndicator, Static

from focus_day_tui import connect_flow
from focus_day_tui.client import Connection, Disconnected, RequestFailure
from focus_day_tui.confirm_disconnect import ConfirmDisconnect
from focus_day_tui.messages import (
    LIST_NOT_CHOSEN,
    NOT_CONNECTED_TRY_AGAIN,
    STATUS_TEXT,
    failure_lines,
    open_to_connect,
    provider_name,
    revoke_hint,
)
from focus_day_tui.tabs import tab_line

if TYPE_CHECKING:
    from focus_day_tui.app import FocusDayApp

PROVIDERS = ("trello", "google_calendar", "dropbox")
INTRO = "Connect the services focus-day plans with."
CHECKING = "Checking…"
WAITING = "Waiting for you to finish in the browser…"


class ConnectionsScreen(Screen[None]):
    TAB = "connections"
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel_connect", "Cancel connecting"),
        Binding("escape", "leave_field", show=False),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.connections: dict[str, Connection] = {}
        self.loaded = False
        # list id -> "Board / List", from the lists lookup
        self.list_names: dict[str, str] = {}
        # The provider being connected, and a connect to start when shown
        # (the Reconnect button of another screen).
        self.connecting: str | None = None
        self.pending_connect: str | None = None

    @property
    def focus_app(self) -> FocusDayApp:
        return cast("FocusDayApp", self.app)

    # Layout

    def compose(self) -> ComposeResult:
        yield Static(tab_line("connections", self.focus_app.display_name), id="tabs")
        with VerticalScroll(id="connections-body"):
            yield Static(INTRO, id="connections-intro")
            for provider in PROVIDERS:
                with Horizontal(classes="provider-row", id=f"row-{provider}"):
                    yield Static(provider_name(provider), classes="provider-name")
                    yield Static("", classes="provider-status", id=f"status-{provider}")
                    yield Static("", classes="provider-detail", id=f"detail-{provider}")
                    yield Button(
                        "Connect",
                        id=f"connect-{provider}",
                        classes="connect-button",
                        compact=True,
                    )
                    yield Button(
                        "Disconnect",
                        id=f"disconnect-{provider}",
                        classes="disconnect-button",
                        compact=True,
                    )
                    if provider == "trello":
                        yield Button("Choose list", id="pick-list", compact=True)
            with Horizontal(id="connect-waiting"):
                yield LoadingIndicator()
                yield Label("", id="connect-text")
                yield Button("Cancel", id="cancel-connect", compact=True)
            yield Static("", id="connect-url")
            yield Static("", id="connections-message")
        yield Footer()

    def on_mount(self) -> None:
        self.show_connect_state(None)
        self.show_message([])
        self.render_rows()

    def on_screen_resume(self) -> None:
        self.refresh_connections()
        provider, self.pending_connect = self.pending_connect, None
        if provider is not None:
            self.start_connect(provider)

    def switch_account(self) -> None:
        """Another account, or none, is signed in: drop the previous one's
        connections and any connect still waiting."""
        self.workers.cancel_group(self, "connect")
        self.workers.cancel_group(self, "load")
        self.workers.cancel_group(self, "disconnect")
        self.connecting = None
        self.pending_connect = None
        self.connections = {}
        self.list_names = {}
        self.loaded = False
        self.show_connect_state(None)
        self.show_message([])
        self.render_rows()
        self.refresh_bindings()

    # Showing things

    def show_message(self, lines: list[str], kind: str = "info") -> None:
        panel = self.query_one("#connections-message", Static)
        panel.set_classes(kind)
        panel.update(escape("\n".join(lines)))
        panel.display = bool(lines)

    def show_failure(self, failure: RequestFailure) -> None:
        client = self.focus_app.client
        self.show_message(
            failure_lines(failure, api_url=client.base_url, timeout=client.timeout),
            "error",
        )

    def list_text(self, connection: Connection) -> str:
        if connection.list_id is None:
            return LIST_NOT_CHOSEN
        return self.list_names.get(connection.list_id, connection.list_id)

    def detail(self, connection: Connection) -> str:
        parts = []
        if connection.account_label:
            parts.append(connection.account_label)
        if connection.provider == "trello" and connection.status == "connected":
            parts.append(self.list_text(connection))
        return escape(" · ".join(parts))

    def render_rows(self) -> None:
        for provider in PROVIDERS:
            connection = self.connections.get(provider)
            if connection is None and self.loaded:
                connection = Connection(provider, "not_connected", None, None)
            status = "unknown" if connection is None else connection.status
            label = self.query_one(f"#status-{provider}", Static)
            label.set_classes(f"provider-status status-{status}")
            label.update(
                CHECKING if connection is None else STATUS_TEXT.get(status, status)
            )
            self.query_one(f"#detail-{provider}", Static).update(
                "" if connection is None else self.detail(connection)
            )
            connect = self.query_one(f"#connect-{provider}", Button)
            connect.display = status in ("not_connected", "reconnect_required")
            connect.label = "Reconnect" if status == "reconnect_required" else "Connect"
            self.query_one(f"#disconnect-{provider}", Button).display = status in (
                "connected",
                "reconnect_required",
            )
        trello = self.connections.get("trello")
        self.query_one("#pick-list", Button).display = (
            trello is not None and trello.status == "connected"
        )

    def show_connect_state(
        self, text: str | None, *, waiting: bool = False, url: str | None = None
    ) -> None:
        """The waiting row: `text` (None hides it), a spinner while `waiting`,
        and the address to open."""
        self.query_one("#connect-waiting").display = text is not None
        self.query_one("#connect-waiting LoadingIndicator").display = waiting
        self.query_one("#connect-text", Label).update(escape(text or ""))
        address = self.query_one("#connect-url", Static)
        address.update(escape(url or ""))
        address.display = url is not None
        self.refresh_bindings()

    # Loading

    @work(exclusive=True, group="load")
    async def refresh_connections(self) -> None:
        client = self.focus_app.client
        found = await client.connections()
        if isinstance(found, RequestFailure):
            self.show_failure(found)
            return
        self.connections = {connection.provider: connection for connection in found}
        self.loaded = True
        self.render_rows()
        trello = self.connections.get("trello")
        if (
            trello is not None
            and trello.status == "connected"
            and trello.list_id is not None
            and trello.list_id not in self.list_names
        ):
            boards = await client.trello_lists()
            if not isinstance(boards, RequestFailure):
                for board in boards:
                    for item in board.lists:
                        self.list_names[item.list_id] = (
                            f"{board.board_name} / {item.list_name}"
                        )
                self.render_rows()

    # Connecting

    @on(Button.Pressed, ".connect-button")
    def connect_pressed(self, event: Button.Pressed) -> None:
        self.start_connect((event.button.id or "").removeprefix("connect-"))

    def start_connect(self, provider: str) -> None:
        self.show_message([])
        self.connecting = provider
        self.show_connect_state(f"{WAITING} (Esc cancels)", waiting=True)
        self.run_connect(provider)

    @work(exclusive=True, group="connect")
    async def run_connect(self, provider: str) -> None:
        app = self.focus_app

        def show_url(url: str) -> None:
            self.query_one("#connect-url", Static).display = True
            self.query_one("#connect-url", Static).update(
                escape(open_to_connect(provider, url))
            )

        outcome = await connect_flow.connect(
            app.client,
            provider,
            open_browser=app.open_browser,
            show_url=show_url,
            interval=app.connect_poll_interval,
            timeout=app.connect_timeout,
        )
        self.connecting = None
        if isinstance(outcome, RequestFailure):
            self.show_connect_state(None)
            self.show_failure(outcome)
        elif outcome == "timed_out":
            # Cancel stays, to dismiss this; the row's Connect tries again.
            self.show_connect_state(NOT_CONNECTED_TRY_AGAIN)
        else:
            self.show_connect_state(None)
            self.show_message([f"{provider_name(provider)} is connected."], "ok")
            self.refresh_connections()
            if provider == "trello":
                app.choose_list()

    @on(Button.Pressed, "#cancel-connect")
    def cancel_pressed(self) -> None:
        self.action_cancel_connect()

    def action_cancel_connect(self) -> None:
        self.workers.cancel_group(self, "connect")
        self.connecting = None
        self.show_connect_state(None)

    def action_leave_field(self) -> None:
        self.set_focus(None)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "cancel_connect":
            return self.query_one("#connect-waiting").display
        if action == "leave_field":
            return not self.query_one("#connect-waiting").display
        return True

    # Choosing a list, and disconnecting

    @on(Button.Pressed, "#pick-list")
    def pick_list(self) -> None:
        self.focus_app.choose_list()

    @on(Button.Pressed, ".disconnect-button")
    def ask_disconnect(self, event: Button.Pressed) -> None:
        provider = (event.button.id or "").removeprefix("disconnect-")

        def answered(confirmed: bool | None) -> None:
            if confirmed:
                self.run_disconnect(provider)

        self.app.push_screen(ConfirmDisconnect(provider), answered)

    @work(exclusive=True, group="disconnect")
    async def run_disconnect(self, provider: str) -> None:
        outcome = await self.focus_app.client.disconnect(provider)
        if isinstance(outcome, RequestFailure):
            self.show_failure(outcome)
            return
        self.show_message(self.disconnected_lines(provider, outcome), "info")
        self.refresh_connections()

    @staticmethod
    def disconnected_lines(provider: str, outcome: Disconnected) -> list[str]:
        lines = [f"{provider_name(provider)} is disconnected."]
        if not outcome.revoked_at_provider and outcome.revoke_url:
            lines.append(revoke_hint(outcome.revoke_url))
        return lines
