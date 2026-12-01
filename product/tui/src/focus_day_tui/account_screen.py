"""The Account screen: rename, sign out, delete the account (#115).

The name comes from `GET /v1/me` (the stored sign-in's name until it
answers). Rename is `PATCH /v1/me`; a 422 is shown under the box. Deleting
asks you to type your display name first, then `DELETE /v1/me`, forgets the
stored sign-in and goes back to sign-in. A 403 `reauthentication_required`
on rename or delete is handled by the client: it signs in again, then
repeats the request once.
"""

from typing import TYPE_CHECKING, ClassVar, cast

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, VerticalScroll
from textual.markup import escape
from textual.screen import Screen
from textual.widgets import Button, Footer, Input, Label, Static

from focus_day_tui.client import RequestFailure
from focus_day_tui.messages import DELETE_ACCOUNT_WARNING, failure_lines
from focus_day_tui.tabs import tab_line

if TYPE_CHECKING:
    from focus_day_tui.app import FocusDayApp

ENTER_A_NAME = "Enter a display name."
ACCOUNT_DELETED = "Your account was deleted."


class AccountScreen(Screen[None]):
    TAB = "account"
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "leave_field", show=False),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.shown_name = ""

    @property
    def focus_app(self) -> FocusDayApp:
        return cast("FocusDayApp", self.app)

    # Layout

    def compose(self) -> ComposeResult:
        yield Static(tab_line("account", self.focus_app.display_name), id="tabs")
        with VerticalScroll(id="account-body"):
            with Horizontal(classes="line"):
                yield Label("Display name", classes="account-label")
                yield Static("", id="account-name")
            with Horizontal(classes="line"):
                yield Label("Rename", classes="account-label")
                yield Input(placeholder="new display name", id="rename", compact=True)
                yield Button("Rename", id="rename-button", compact=True)
            yield Static("", id="error-rename", classes="field-error")
            with Horizontal(classes="line"):
                yield Label("Sessions", classes="account-label")
                yield Button("Sign out", id="sign-out", compact=True)
                yield Button("Sign out everywhere", id="sign-out-all", compact=True)
            yield Label("Delete account", classes="section")
            yield Static(DELETE_ACCOUNT_WARNING, id="delete-warning")
            with Horizontal(classes="line"):
                yield Input(
                    placeholder="Type your display name to confirm",
                    id="delete-confirm",
                    compact=True,
                )
                yield Button(
                    "Delete account",
                    id="delete-account",
                    variant="error",
                    compact=True,
                    disabled=True,
                )
            yield Static("", id="account-message")
        yield Footer()

    def on_mount(self) -> None:
        self.shown_name = self.focus_app.display_name or ""
        self.show_name()

    def on_screen_resume(self) -> None:
        self.load()

    def switch_account(self) -> None:
        """Another account, or none, is signed in: forget the previous one's
        name and whatever was typed."""
        self.workers.cancel_group(self, "load")
        self.workers.cancel_group(self, "act")
        self.shown_name = self.focus_app.display_name or ""
        for selector in ("#rename", "#delete-confirm"):
            self.query_one(selector, Input).value = ""
        self.show_message([])
        self.show_error("")
        self.show_name()

    # Showing things

    def show_name(self) -> None:
        self.query_one("#account-name", Static).update(
            f"[b]{escape(self.shown_name)}[/b]"
        )
        self._check_delete()

    def show_message(self, lines: list[str], kind: str = "info") -> None:
        panel = self.query_one("#account-message", Static)
        panel.set_classes(kind)
        panel.update(escape("\n".join(lines)))
        panel.display = bool(lines)

    def show_error(self, text: str) -> None:
        self.query_one("#error-rename", Static).update(escape(text))

    def show_failure(self, failure: RequestFailure) -> None:
        client = self.focus_app.client
        self.show_message(
            failure_lines(failure, api_url=client.base_url, timeout=client.timeout),
            "error",
        )

    def _check_delete(self) -> None:
        typed = self.query_one("#delete-confirm", Input).value
        self.query_one("#delete-account", Button).disabled = (
            not self.shown_name or typed != self.shown_name
        )

    @on(Input.Changed, "#delete-confirm")
    def delete_input_changed(self) -> None:
        self._check_delete()

    # Loading, renaming

    @work(exclusive=True, group="load")
    async def load(self) -> None:
        account = await self.focus_app.client.me()
        if isinstance(account, RequestFailure):
            self.show_failure(account)
            return
        self.shown_name = account.display_name
        self.show_name()

    @on(Button.Pressed, "#rename-button")
    @on(Input.Submitted, "#rename")
    def rename(self) -> None:
        name = self.query_one("#rename", Input).value.strip()
        self.show_error("")
        self.show_message([])
        if not name:
            self.show_error(ENTER_A_NAME)
            return
        self.run_rename(name)

    @work(exclusive=True, group="act")
    async def run_rename(self, name: str) -> None:
        app = self.focus_app
        account = await app.client.rename(name)
        if isinstance(account, RequestFailure):
            error = account.error
            if error is not None and error.code == "invalid_input":
                messages = [message for _, message in error.details]
                self.show_error("; ".join(messages) or error.message)
            else:
                self.show_failure(account)
            return
        self.shown_name = account.display_name
        self.query_one("#rename", Input).value = ""
        self.show_name()
        app.refresh_account()
        self.show_message([f"Renamed to {account.display_name}."], "ok")

    # Signing out, deleting

    @on(Button.Pressed, "#sign-out")
    def sign_out(self) -> None:
        self.focus_app.run_sign_out(everywhere=False)

    @on(Button.Pressed, "#sign-out-all")
    def sign_out_everywhere(self) -> None:
        self.focus_app.run_sign_out(everywhere=True)

    @on(Button.Pressed, "#delete-account")
    def delete(self) -> None:
        if not self.query_one("#delete-account", Button).disabled:
            self.run_delete()

    @work(exclusive=True, group="act")
    async def run_delete(self) -> None:
        app = self.focus_app
        outcome = await app.client.delete_account()
        if isinstance(outcome, RequestFailure):
            self.show_failure(outcome)
            return
        app.client.forget()
        app.refresh_account()
        app.account_changed()
        app.request_sign_in(ACCOUNT_DELETED)

    def action_leave_field(self) -> None:
        self.set_focus(None)
