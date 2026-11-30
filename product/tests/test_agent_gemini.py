import asyncio
import json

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

    assert asyncio.run(send_question()) == reply
