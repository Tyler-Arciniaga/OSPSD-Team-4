"""Ask the agent a question from the terminal."""

from typing import TYPE_CHECKING, cast

from textual import on, work
from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, Footer, Input, Static

from focus_day_tui.client import (
    AgentProposal,
    AgentReply,
    ProgressReview,
    RequestFailure,
)
from focus_day_tui.messages import skipped_lines
from focus_day_tui.tabs import tab_line

if TYPE_CHECKING:
    from focus_day_tui.app import FocusDayApp

# Printed by the TUI, never by the model, for every proposal (#148).
PREVIEW_LABEL = "Preview: nothing has been booked or changed yet."


class AgentScreen(Screen[None]):
    TAB = "agent"
    pending: AgentProposal | ProgressReview | None = None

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
            yield Static("", id="agent-doc-heading")
            yield Static("", id="agent-doc-preview", markup=False)
        button = Button("Approve focus day", id="agent-approve", variant="primary")
        button.display = False
        yield button
        yield Button("Resume conversation", id="agent-resume")
        yield Button("Clear conversation", id="agent-cancel")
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
        self.show_reply(result)

    @on(Button.Pressed, "#agent-resume")
    @on(Button.Pressed, "#agent-cancel")
    def review_state(self, event: Button.Pressed) -> None:
        self.clear_proposal()
        self.load_review(event.button.id == "agent-cancel")

    @work(group="agent", exclusive=True)
    async def load_review(self, cancel: bool) -> None:
        app = self.focus_app
        self.show_reply(
            await app.client.review_state(agent_base_url=app.agent_url, cancel=cancel)
        )

    def show_reply(self, result: AgentReply | RequestFailure) -> None:
        self.clear_proposal()
        answer = self.query_one("#agent-answer", Static)

        if isinstance(result, RequestFailure):
            detail = f"HTTP {result.http_status}" if result.http_status else result.kind
            answer.update(f"Agent request failed ({detail}).")
            return

        proposal = result.proposal
        if proposal is None:
            answer.update(result.answer)
            return

        lines = [result.answer, "", PREVIEW_LABEL, ""]
        if isinstance(proposal, ProgressReview):
            lines.append(f"Progress changes for {proposal.day}")
            lines.extend(proposal.descriptions)
            label = "Approve progress update"
        else:
            lines.append(f"Proposed focus day for {proposal.day}")
            for block in proposal.plan.blocks:
                title = (proposal.calendar_titles or {}).get(
                    block.issue_id, block.title
                )
                lines.append(f"{block.start} – {block.end}  {title} ({block.issue_id})")
            if not proposal.plan.blocks:
                lines.append("No scheduled blocks.")
            if proposal.plan.unscheduled:
                lines.append("Unscheduled: " + ", ".join(proposal.plan.unscheduled))
            lines.extend(skipped_lines(proposal.skipped))

            self.query_one("#agent-doc-heading", Static).update(
                "Standup document preview:"
            )
            self.query_one("#agent-doc-preview", Static).update(proposal.doc_preview)
            label = "Approve focus day"
        self.query_one("#agent-approve", Button).label = label
        answer.update("\n".join(lines))

        if proposal.approval_id is not None:
            self.pending = proposal
            self.query_one("#agent-approve", Button).display = True

    def clear_proposal(self) -> None:
        self.pending = None
        self.query_one("#agent-approve", Button).display = False
        self.query_one("#agent-doc-heading", Static).update("")
        self.query_one("#agent-doc-preview", Static).update("")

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
    async def confirm(self, proposal: AgentProposal | ProgressReview) -> None:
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
                    f"Could not verify the update ({detail}). "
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
