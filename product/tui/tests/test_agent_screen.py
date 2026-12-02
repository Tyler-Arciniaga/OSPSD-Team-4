import json
from collections.abc import Callable

import pytest
from textual.content import Content
from textual.pilot import Pilot
from textual.widgets import Input, Static

from focus_day_tui.agent_screen import PREVIEW_LABEL, AgentScreen
from focus_day_tui.app import FocusDayApp, FocusDayScreen
from tests.bodies import DOC_PREVIEW
from tests.conftest import FakeApi, settle, signed_in


async def test_signed_in_user_can_ask_agent_and_return_to_focus_day(
    make_app: Callable[..., FocusDayApp],
    api: FakeApi,
) -> None:
    question = "What is the status of issue demo-1?"
    answer = "Alice has scheduled demo-1 for December 1."
    agent_url = "http://agent.test"
    api.reply(200, {"answer": answer})
    app = make_app(agent_url=agent_url)

    async with app.run_test(size=(120, 40)) as pilot:
        await settle(pilot)

        # Leave something in the form so we can check it survives switching tabs.
        app.screen.query_one("#window-start", Input).value = "10:15"
        await pilot.press("escape", "a")
        await settle(pilot)
        assert isinstance(app.screen, AgentScreen)

        # Submit the question the same way a user would.
        field = app.screen.query_one("#agent-question", Input)
        assert app.focused is field
        field.value = question
        await pilot.press("enter")
        await settle(pilot)

        # Check which service received the question and whose session it used.
        requests = [
            request
            for request in api.requests
            if request.url.path == "/v1/agent/messages"
        ]
        assert len(requests) == 1
        request = requests[0]
        assert request.method == "POST"
        assert str(request.url) == f"{agent_url}/v1/agent/messages"
        assert json.loads(request.content) == {"question": question}
        assert request.headers["Authorization"] == f"Bearer {signed_in().access_token}"

        # The answer should appear on the Agent screen.
        assert any(
            answer in str(widget.render())
            for widget in app.screen.query(Static)
            if widget.display
        )

        await pilot.press("escape", "f")
        await settle(pilot)
        assert isinstance(app.screen, FocusDayScreen)
        assert app.screen.query_one("#window-start", Input).value == "10:15"


async def test_agent_screen_shows_exact_focus_day_preview(
    make_app: Callable[..., FocusDayApp],
    api: FakeApi,
) -> None:
    # The written answer omits the issue and times. These details must come
    # from the structured proposal returned by the agent.
    api.reply(
        200,
        {
            "answer": "Here is your proposed focus day.",
            "proposal": {
                "day": "2026-12-01",
                "doc_preview": DOC_PREVIEW,
                "calendar_titles": {"demo-1": "Focus: Draft the design doc"},
                "skipped_issues": [
                    {
                        "issue_id": "demo-2",
                        "title": "Fix login",
                        "owner": "Bob",
                        "day": "2026-11-30",
                    }
                ],
                "plan": {
                    "blocks": [
                        {
                            "issue_id": "demo-1",
                            "title": "Draft the design doc",
                            "start": "2026-12-01T09:00:00-05:00",
                            "end": "2026-12-01T10:30:00-05:00",
                        }
                    ],
                    "unscheduled": [],
                },
            },
        },
    )
    app = make_app(agent_url="http://agent.test")

    async with app.run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        await pilot.press("escape", "a")
        await settle(pilot)
        assert isinstance(app.screen, AgentScreen)

        field = app.screen.query_one("#agent-question", Input)
        field.value = "Propose a focus day for me on December 1."
        await pilot.press("enter")
        await settle(pilot)

        visible_text = "\n".join(
            str(widget.render())
            for widget in app.screen.query(Static)
            if widget.display
        )
        assert "Here is your proposed focus day." in visible_text
        assert "demo-1" in visible_text
        assert "Draft the design doc" in visible_text
        assert "Focus: Draft the design doc" in visible_text
        assert "09:00" in visible_text
        assert "10:30" in visible_text
        assert "Skipped (a teammate planned it recently):" in visible_text
        assert "Fix login (demo-2): Bob, 2026-11-30" in visible_text
        preview = app.screen.query_one("#agent-doc-preview", Static).render()
        assert isinstance(preview, Content)
        assert str(preview) == DOC_PREVIEW
        assert not preview.spans
        assert api.posts == []
        assert not app.screen.query_one("#agent-approve").display

        replacement = "# Revised standup\n"
        api.reply(
            200,
            {
                "answer": "Revised proposal.",
                "proposal": {
                    "day": "2026-12-01",
                    "plan": {"blocks": [], "unscheduled": []},
                    "doc_preview": replacement,
                },
            },
        )
        await pilot.click("#agent-resume")
        await settle(pilot)
        widget = app.screen.query_one("#agent-doc-preview", Static)
        assert str(widget.render()) == replacement

        api.reply(200, {"answer": "Conversation cleared."})
        await pilot.click("#agent-cancel")
        await settle(pilot)
        assert str(widget.render()) == ""


@pytest.mark.parametrize("confirmation_status", [200, 412])
async def test_approve_submits_the_exact_focus_day_proposal_once(
    make_app: Callable[..., FocusDayApp],
    api: FakeApi,
    confirmation_status: int,
) -> None:
    approval_id = "1a59c168-9814-4391-83c3-6405793bb245"
    agent_url = "http://agent.test"
    confirm_path = f"/v1/agent/approvals/{approval_id}/confirm"
    plan = {
        "blocks": [
            {
                "issue_id": "demo-1",
                "title": "Draft the design doc",
                "start": "2026-12-01T09:00:00-05:00",
                "end": "2026-12-01T10:30:00-05:00",
            }
        ],
        "unscheduled": [],
    }
    api.reply(
        200,
        {
            "answer": "Here is your proposed focus day.",
            "proposal": {
                "approval_id": approval_id,
                "day": "2026-12-01",
                "plan": plan,
                "doc_preview": DOC_PREVIEW,
            },
        },
    )
    api.reply(
        confirmation_status,
        {"answer": "Your focus day is booked."}
        if confirmation_status == 200
        else {"detail": "The proposal changed since you reviewed it."},
    )
    app = make_app(agent_url=agent_url)

    async with app.run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        await pilot.press("escape", "a")
        await settle(pilot)

        field = app.screen.query_one("#agent-question", Input)
        field.value = "Propose a focus day for me on December 1."
        await pilot.press("enter")
        await settle(pilot)

        # Reviewing the proposal has only sent the original question.
        assert [r.url.path for r in api.requests if r.method == "POST"] == [
            "/v1/agent/messages"
        ]

        await pilot.click("#agent-approve")
        await settle(pilot)
        assert str(app.screen.query_one("#agent-doc-preview", Static).render()) == ""
        assert not app.screen.query_one("#agent-approve").display

        posts = [r for r in api.requests if r.method == "POST"]
        assert [r.url.path for r in posts] == ["/v1/agent/messages", confirm_path]
        confirmation = posts[1]
        assert str(confirmation.url) == f"{agent_url}{confirm_path}"
        assert (
            confirmation.headers["Authorization"]
            == f"Bearer {signed_in().access_token}"
        )
        assert json.loads(confirmation.content) == {
            "day": "2026-12-01",
            "approved_plan": plan,
        }


async def test_progress_review_shows_each_change_before_approval(
    make_app: Callable[..., FocusDayApp], api: FakeApi
) -> None:
    reports = [{"issue_id": "demo-1", "remaining_percent": 0}]
    actions = [
        {"type": "mark_block_done", "issue_id": "demo-1", "event_id": "event-1"},
        {"type": "delete_issue", "issue_id": "demo-1"},
    ]
    approval_id = "1a59c168-9814-4391-83c3-6405793bb245"
    api.reply(
        200,
        {
            "answer": "Review the changes.",
            "proposal": {
                "approval_id": approval_id,
                "day": "2026-12-01",
                "reports": reports,
                "actions": actions,
            },
        },
    )
    api.reply(200, {"answer": "Applied."})
    app = make_app(agent_url="http://agent.test")
    async with app.run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        await pilot.press("escape", "a")
        await settle(pilot)
        app.screen.query_one("#agent-question", Input).value = "I finished demo-1."
        await pilot.press("enter")
        await settle(pilot)
        shown = str(app.screen.query_one("#agent-answer", Static).render())
        assert "Delete tracker issue demo-1" in shown
        assert "Mark calendar event event-1 done for demo-1" in shown
        assert [r.url.path for r in api.requests if r.method == "POST"] == [
            "/v1/agent/messages"
        ]
        await pilot.click("#agent-approve")
        await settle(pilot)
        assert json.loads(api.requests[-1].content) == {
            "day": "2026-12-01",
            "reports": reports,
            "actions": actions,
        }


def _shown(app: FocusDayApp) -> str:
    return "\n".join(
        str(widget.render()) for widget in app.screen.query(Static) if widget.display
    )


async def _ask(app: FocusDayApp, pilot: Pilot[None], question: str) -> None:
    app.screen.query_one("#agent-question", Input).value = question
    await pilot.press("enter")
    await settle(pilot)


async def _open_agent(pilot: Pilot[None]) -> None:
    await settle(pilot)
    await pilot.press("escape", "a")
    await settle(pilot)


async def test_preview_label_is_shown_for_focus_day_and_progress_proposals(
    make_app: Callable[..., FocusDayApp], api: FakeApi
) -> None:
    approval_id = "1a59c168-9814-4391-83c3-6405793bb245"
    plan: dict[str, object] = {"blocks": [], "unscheduled": []}
    focus_day = {
        "approval_id": approval_id,
        "day": "2026-12-01",
        "plan": plan,
        "doc_preview": DOC_PREVIEW,
    }
    progress = {
        "approval_id": approval_id,
        "day": "2026-12-01",
        "reports": [{"issue_id": "demo-1", "remaining_percent": 0}],
        "actions": [{"type": "delete_issue", "issue_id": "demo-1"}],
    }
    api.reply(200, {"answer": "Booked it!", "proposal": focus_day})
    api.reply(200, {"answer": "Updated it!", "proposal": progress})
    app = make_app(agent_url="http://agent.test")
    async with app.run_test(size=(120, 40)) as pilot:
        await _open_agent(pilot)
        await _ask(app, pilot, "Plan my day.")
        assert "Booked it!" in _shown(app)
        assert PREVIEW_LABEL in _shown(app)
        await _ask(app, pilot, "I finished demo-1.")
        assert "Updated it!" in _shown(app)
        assert PREVIEW_LABEL in _shown(app)


async def test_preview_label_is_not_shown_after_confirming_or_without_proposal(
    make_app: Callable[..., FocusDayApp], api: FakeApi
) -> None:
    approval_id = "1a59c168-9814-4391-83c3-6405793bb245"
    proposal = {
        "approval_id": approval_id,
        "day": "2026-12-01",
        "plan": {"blocks": [], "unscheduled": []},
        "doc_preview": DOC_PREVIEW,
    }
    api.reply(200, {"answer": "Preview ready.", "proposal": proposal})
    api.reply(200, {"answer": "Your focus day is booked."})
    api.reply(200, {"answer": "demo-1 is on track."})
    app = make_app(agent_url="http://agent.test")
    async with app.run_test(size=(120, 40)) as pilot:
        await _open_agent(pilot)
        await _ask(app, pilot, "Plan my day.")
        assert PREVIEW_LABEL in _shown(app)
        await pilot.click("#agent-approve")
        await settle(pilot)
        assert "Your focus day is booked." in _shown(app)
        assert PREVIEW_LABEL not in _shown(app)

        await _ask(app, pilot, "Status of demo-1?")
        assert "demo-1 is on track." in _shown(app)
        assert PREVIEW_LABEL not in _shown(app)
