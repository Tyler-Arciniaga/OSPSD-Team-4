import asyncio
import json
from datetime import UTC, datetime
from unittest.mock import patch

import httpx

from ospsd_team4_agent.gemini import ask_gemini


def test_ask_gemini_sends_question_and_tool() -> None:
    conversation: list[dict[str, object]] = [
        {"role": "user", "parts": [{"text": "When is the login bug scheduled?"}]}
    ]
    tool_call = {
        "functionCall": {
            "name": "get_issue_status",
            "args": {"title": "login bug"},
        }
    }
    reply = {"candidates": [{"content": {"role": "model", "parts": [tool_call]}}]}

    def fake_gemini(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/v1beta/models/test-model:generateContent"
        body = json.loads(request.content)
        instruction = body["systemInstruction"]["parts"][0]["text"]
        assert "Today is 2026-11-30 in America/New_York" in instruction
        assert "name that person" in instruction
        assert "titles and IDs" in instruction
        assert body["contents"] == conversation
        tools = body["tools"][0]["functionDeclarations"]
        assert sorted(tool["name"] for tool in tools) == [
            "get_issue_status",
            "propose_focus_day",
            "propose_progress",
        ]
        return httpx.Response(200, json=reply)

    async def send_question() -> dict[str, object]:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(fake_gemini)
        ) as client:
            return await ask_gemini(
                client, model="test-model", api_key="test-key", contents=conversation
            )

    instant = datetime(2026, 12, 1, 2, 0, tzinfo=UTC)
    with (
        patch.dict("os.environ", {"DEFAULT_TIMEZONE": "America/New_York"}),
        patch("ospsd_team4_agent.gemini.datetime") as clock,
    ):
        clock.now.side_effect = instant.astimezone
        assert asyncio.run(send_question()) == reply
