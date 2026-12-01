"""The sign-in screen: shown when there is no credential or the session ended.

It is pushed over whatever screen was open, so a form keeps its values while
the person signs in again. It closes (dismisses) only once signed in; `q`
still quits. The flow itself is `signin.py`.
"""

from typing import TYPE_CHECKING, ClassVar, cast

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.markup import escape
from textual.screen import Screen
from textual.widgets import Button, Footer, Label, LoadingIndicator, Static

from focus_day_tui import signin
from focus_day_tui.signin import SignInFailed

if TYPE_CHECKING:
    from focus_day_tui.app import FocusDayApp

INTRO = "Sign in to plan and book your focus day."
WAITING = "Waiting for you to finish in the browser… (Esc stops waiting)"
OPEN_THIS = "If your browser did not open, go to:"
STOPPED = "Stopped waiting. Sign in again when you are ready."


class SignInScreen(Screen[None]):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "stop_waiting", "Stop waiting"),
    ]

    def __init__(self, message: str | None = None) -> None:
        super().__init__(id="sign-in-screen")
        self.message = message
        self.waiting = False

    @property
    def focus_app(self) -> FocusDayApp:
        return cast("FocusDayApp", self.app)

    def compose(self) -> ComposeResult:
        yield Static("[b]focus-day[/b]", id="tabs")
        with Vertical(id="sign-in"):
            yield Static(INTRO, id="sign-in-intro")
            yield Static("", id="sign-in-message")
            yield Button("Sign in with Google", id="sign-in-button", variant="primary")
            with Horizontal(id="sign-in-waiting"):
                yield LoadingIndicator()
                yield Label(WAITING)
            yield Static("", id="sign-in-url")
        yield Footer()

    def on_mount(self) -> None:
        self.show_message(self.message)
        self.show_waiting(False)
        self.query_one("#sign-in-button", Button).focus()

    def show_message(self, message: str | None, kind: str = "info") -> None:
        self.message = message
        panel = self.query_one("#sign-in-message", Static)
        panel.set_classes(kind)
        panel.update(escape(message or ""))
        panel.display = bool(message)

    def show_url(self, url: str) -> None:
        self.query_one("#sign-in-url", Static).update(f"{OPEN_THIS}\n{escape(url)}")

    def show_waiting(self, waiting: bool) -> None:
        self.waiting = waiting
        self.query_one("#sign-in-waiting").display = waiting
        self.query_one("#sign-in-url").display = waiting
        self.query_one("#sign-in-button", Button).disabled = waiting
        if not waiting:
            self.query_one("#sign-in-button", Button).focus()
        self.refresh_bindings()

    @on(Button.Pressed, "#sign-in-button")
    def start(self) -> None:
        if not self.waiting:
            self.show_waiting(True)
            self.run_sign_in()

    @work(exclusive=True, group="sign-in")
    async def run_sign_in(self) -> None:
        app = self.focus_app
        try:
            credential = await signin.sign_in(
                app.client,
                open_browser=app.open_browser,
                show_url=self.show_url,
                timeout=app.sign_in_timeout,
            )
        except SignInFailed as exc:
            self.show_waiting(False)
            self.show_message(str(exc), "error")
            return
        warning = app.client.adopt(credential)
        if warning is not None:
            app.notify(warning, severity="warning", timeout=20)
        self.dismiss(None)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "stop_waiting":
            return self.waiting
        return True

    def action_stop_waiting(self) -> None:
        # Cancelling the worker closes the listener (signin.sign_in's finally).
        self.workers.cancel_group(self, "sign-in")
        self.show_waiting(False)
        self.show_message(STOPPED)
