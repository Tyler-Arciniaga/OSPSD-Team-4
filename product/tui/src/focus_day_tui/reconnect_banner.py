"""The banner for a 409 `reconnect_required`: "<Provider> needs reconnecting"
and a Reconnect button that runs the connect flow (#115).

It is hidden until a screen shows it; the screen keeps its inputs, so the
person reconnects and then tries again.
"""

from typing import TYPE_CHECKING, cast

from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.markup import escape
from textual.widgets import Button, Static

from focus_day_tui.messages import needs_reconnecting

if TYPE_CHECKING:
    from focus_day_tui.app import FocusDayApp


class ReconnectBanner(Horizontal):
    def __init__(self) -> None:
        super().__init__(classes="reconnect-banner")
        self.provider: str | None = None

    def compose(self) -> ComposeResult:
        yield Static("", classes="reconnect-text")
        yield Button("Reconnect", classes="reconnect-button", compact=True)

    def on_mount(self) -> None:
        self.display = False

    def show(self, provider: str) -> None:
        self.provider = provider
        self.query_one(".reconnect-text", Static).update(
            escape(needs_reconnecting(provider))
        )
        self.display = True

    def hide(self) -> None:
        self.provider = None
        self.display = False

    @on(Button.Pressed)
    def reconnect(self, event: Button.Pressed) -> None:
        event.stop()
        if self.provider is not None:
            cast("FocusDayApp", self.app).start_connect(self.provider)
