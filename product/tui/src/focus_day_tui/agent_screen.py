"""Ask the agent a question from the terminal."""

from typing import TYPE_CHECKING, cast

from textual import on, work
from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, Footer, Input, Static

from focus_day_tui.client import AgentProposal, RequestFailure
from focus_day_tui.tabs import tab_line

if TYPE_CHECKING:
    from focus_day_tui.app import FocusDayApp


class AgentScreen(Screen[None]):
    pending: AgentProposal | None = None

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
        button = Button("Approve focus day", id="agent-approve", variant="primary")
        button.display = False
        yield button
        yield Footer()

    def on_screen_resume(self) -> None:
        self.query_one("#agent-question", Input).focus()

    @on(Input.Submitted, "#agent-question")
    def submit_question(self, event: Input.Submitted) -> None:
        question = event.value.strip()
        if question:
            self.clear_proposal()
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
            return

        proposal = result.proposal
        if proposal is None:
            answer.update(result.answer)
            return

        lines = [
            result.answer,
            "",
            f"Proposed focus day for {proposal.assignee} on {proposal.day}",
        ]
        for block in proposal.plan.blocks:
            lines.append(
                f"{block.start} – {block.end}  {block.title} ({block.issue_id})"
            )
        if not proposal.plan.blocks:
            lines.append("No scheduled blocks.")
        if proposal.plan.unscheduled:
            lines.append("Unscheduled: " + ", ".join(proposal.plan.unscheduled))
        answer.update("\n".join(lines))

        if proposal.approval_id is not None:
            self.pending = proposal
            self.query_one("#agent-approve", Button).display = True

    def clear_proposal(self) -> None:
        self.pending = None
        self.query_one("#agent-approve", Button).display = False

    @on(Button.Pressed, "#agent-approve")
    def approve(self) -> None:
        proposal = self.pending
        if proposal is None:
            return
        self.clear_proposal()
        self.query_one("#agent-question", Input).disabled = True
        self.query_one("#agent-answer", Static).update("Submitting approval…")
        self.confirm(proposal)

    @work(group="agent", exclusive=True)
    async def confirm(self, proposal: AgentProposal) -> None:
        app = self.focus_app
        try:
            result = await app.client.confirm_agent_focus_day(
                proposal, agent_base_url=app.agent_url
            )
            answer = self.query_one("#agent-answer", Static)
            if isinstance(result, RequestFailure):
                detail = (
                    f"HTTP {result.http_status}" if result.http_status else result.kind
                )
                answer.update(
                    f"Could not verify booking ({detail}). "
                    "Check your plan before retrying."
                )
            else:
                answer.update(result)
        finally:
            self.query_one("#agent-question", Input).disabled = False

    def switch_account(self) -> None:
        """Clear the previous user's question and answer when accounts change."""
        self.clear_proposal()
        self.query_one("#agent-question", Input).disabled = False
        self.workers.cancel_group(self, "agent")
        self.query_one("#agent-question", Input).value = ""
        self.query_one("#agent-answer", Static).update("")
