"""The dialog that says what disconnecting a provider invalidates (#115).

Cancel (or Esc) sends nothing: only Disconnect dismisses with True.
"""

from typing import ClassVar

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.markup import escape
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from focus_day_tui.messages import disconnect_warning, provider_name


class ConfirmDisconnect(ModalScreen[bool]):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", "Cancel"),
    ]

    def __init__(self, provider: str) -> None:
        super().__init__()
        self.provider = provider

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-disconnect"):
            yield Static(
                f"[b]Disconnect {escape(provider_name(self.provider))}?[/b]",
                id="confirm-title",
            )
            yield Static(escape(disconnect_warning(self.provider)), id="confirm-text")
            with Horizontal(id="confirm-buttons"):
                yield Button("Disconnect", id="confirm-disconnect-yes", variant="error")
                yield Button("Cancel", id="confirm-disconnect-no")

    def on_mount(self) -> None:
        self.query_one("#confirm-disconnect-no", Button).focus()

    @on(Button.Pressed, "#confirm-disconnect-yes")
    def confirm(self) -> None:
        self.dismiss(True)

    @on(Button.Pressed, "#confirm-disconnect-no")
    def action_cancel(self) -> None:
        self.dismiss(False)
