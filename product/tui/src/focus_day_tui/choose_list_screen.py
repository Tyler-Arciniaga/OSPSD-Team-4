"""Choose list: pick the Trello list that focus blocks come from (#115).

A dialog over whatever screen opened it: after Trello connects, or when a
request fails with 412 because no list was chosen. The lists come from
`GET /v1/connections/trello/lists`, grouped by board, and the choice is
saved with `PUT /v1/connections/trello/settings`.
"""

from typing import TYPE_CHECKING, ClassVar, cast

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical
from textual.content import Content
from textual.markup import escape
from textual.screen import ModalScreen
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from focus_day_tui.client import Connection, RequestFailure, TrelloBoard
from focus_day_tui.messages import failure_lines, provider_name
from focus_day_tui.reconnect_banner import ReconnectBanner

if TYPE_CHECKING:
    from focus_day_tui.app import FocusDayApp

TITLE = "Choose a Trello list"
LOADING = "Loading your Trello lists…"
HINT = "Enter chooses the list. Esc closes without choosing."
NO_LISTS = (
    "Trello has no lists for you yet. Create one in Trello, then open this again."
)


class ChooseListScreen(ModalScreen[Connection | None]):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "close", "Close"),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.busy = False

    @property
    def focus_app(self) -> FocusDayApp:
        return cast("FocusDayApp", self.app)

    def compose(self) -> ComposeResult:
        with Vertical(id="choose-list"):
            yield Static(f"[b]{TITLE}[/b]", id="choose-list-title")
            yield Static(LOADING, id="choose-list-message")
            yield ReconnectBanner()
            yield OptionList(id="lists")
            yield Static(HINT, id="choose-list-hint")

    def on_mount(self) -> None:
        self.query_one("#lists").display = False
        self.load()

    def show_message(self, lines: list[str], kind: str = "info") -> None:
        panel = self.query_one("#choose-list-message", Static)
        panel.set_classes(kind)
        panel.update(escape("\n".join(lines)))
        panel.display = bool(lines)

    @work(exclusive=True, group="lists")
    async def load(self) -> None:
        client = self.focus_app.client
        boards = await client.trello_lists()
        if isinstance(boards, RequestFailure):
            self.show_failure(boards)
            return
        self.show_boards(boards)

    def show_boards(self, boards: tuple[TrelloBoard, ...]) -> None:
        options: list[Option] = []
        first: int | None = None
        for board in boards:
            if not board.lists:
                continue
            options.append(
                Option(Content.styled(board.board_name, "bold"), disabled=True)
            )
            for item in board.lists:
                if first is None:
                    first = len(options)
                options.append(Option(Content("  " + item.list_name), id=item.list_id))
        if first is None:
            self.show_message([NO_LISTS])
            return
        self.show_message([])
        lists = self.query_one("#lists", OptionList)
        lists.clear_options()
        lists.add_options(options)
        lists.display = True
        lists.highlighted = first
        lists.focus()

    def show_failure(self, failure: RequestFailure) -> None:
        client = self.focus_app.client
        self.show_message(
            failure_lines(failure, api_url=client.base_url, timeout=client.timeout),
            "error",
        )
        error = failure.error
        banner = self.query_one(ReconnectBanner)
        if error is not None and error.code == "reconnect_required":
            banner.show(error.provider or "trello")
        else:
            banner.hide()

    @on(OptionList.OptionSelected, "#lists")
    def choose(self, event: OptionList.OptionSelected) -> None:
        if event.option.id is not None and not self.busy:
            self.busy = True
            self.save(event.option.id)

    @work(exclusive=True, group="save-list")
    async def save(self, list_id: str) -> None:
        self.show_message([f"Saving your {provider_name('trello')} list…"])
        saved = await self.focus_app.client.choose_trello_list(list_id)
        self.busy = False
        if isinstance(saved, RequestFailure):
            self.show_failure(saved)
            return
        self.dismiss(saved)

    def action_close(self) -> None:
        self.dismiss(None)
