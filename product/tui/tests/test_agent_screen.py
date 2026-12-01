import json
from collections.abc import Callable

from textual.widgets import Input, Static

from focus_day_tui.agent_screen import AgentScreen
from focus_day_tui.app import FocusDayApp, FocusDayScreen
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
