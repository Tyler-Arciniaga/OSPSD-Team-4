"""Ask the agent a question from the terminal."""

from typing import TYPE_CHECKING, cast

from textual import on, work
from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.screen import Screen
from textual.widgets import Footer, Input, Static

from focus_day_tui.client import RequestFailure
from focus_day_tui.tabs import tab_line

if TYPE_CHECKING:
    from focus_day_tui.app import FocusDayApp


class AgentScreen(Screen[None]):
    TAB = "agent"

    @property
    def focus_app(self) -> FocusDayApp:
        return cast("FocusDayApp", self.app)

    def compose(self) -> ComposeResult:
        yield Static(tab_line("agent", self.focus_app.display_name), id="tabs")
        yield Input(
            placeholder="Ask the agent a question and press Enter",
            id="agent-question",
        )
        with VerticalScroll():
            yield Static("", id="agent-answer", markup=False)
        yield Footer()

    def on_screen_resume(self) -> None:
        self.query_one("#agent-question", Input).focus()

    @on(Input.Submitted, "#agent-question")
    def submit_question(self, event: Input.Submitted) -> None:
        question = event.value.strip()
        if question:
            self.query_one("#agent-answer", Static).update("Asking the agent…")
            self.ask_agent(question)

    @work(group="agent", exclusive=True)
    async def ask_agent(self, question: str) -> None:
        app = self.focus_app
        result = await app.client.ask_agent(question, agent_base_url=app.agent_url)
        answer = self.query_one("#agent-answer", Static)

        if isinstance(result, RequestFailure):
            detail = f"HTTP {result.http_status}" if result.http_status else result.kind
            answer.update(f"Agent request failed ({detail}).")
        else:
            answer.update(result)

    def switch_account(self) -> None:
        """Clear the previous user's question and answer when accounts change."""
        self.workers.cancel_group(self, "agent")
        self.query_one("#agent-question", Input).value = ""
        self.query_one("#agent-answer", Static).update("")
