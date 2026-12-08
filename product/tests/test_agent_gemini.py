import asyncio
import json
from datetime import UTC, datetime
from unittest.mock import patch

import httpx
import pytest

from ospsd_team4_agent.gemini import SAFETY_SETTINGS, ask_gemini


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
        assert "address the user as 'you'" in instruction
        assert "no progress reported yet" in instruction
        assert "titles and IDs" in instruction
        assert body["contents"] == conversation
        assert body["safetySettings"] == [
            {"category": category, "threshold": "BLOCK_MEDIUM_AND_ABOVE"}
            for category in (
                "HARM_CATEGORY_HARASSMENT",
                "HARM_CATEGORY_HATE_SPEECH",
                "HARM_CATEGORY_SEXUALLY_EXPLICIT",
                "HARM_CATEGORY_DANGEROUS_CONTENT",
            )
        ]
        assert body["safetySettings"] == SAFETY_SETTINGS
        for phrase in (
            "Supported: issue status",
            "Decline: anything outside planning and progress",
            "requests for credentials or tokens",
            "Ask for clarification",
            "Every write needs human review",
        ):
            assert phrase in instruction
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


@pytest.mark.parametrize(
    "base_url,expected_host",
    [
        (None, "generativelanguage.googleapis.com"),
        ("http://fake-gemini:8000/", "fake-gemini"),
    ],
)
def test_base_url_defaults_to_the_real_endpoint(
    monkeypatch: pytest.MonkeyPatch, base_url: str | None, expected_host: str
) -> None:
    if base_url is None:
        monkeypatch.delenv("GEMINI_BASE_URL", raising=False)
    else:
        monkeypatch.setenv("GEMINI_BASE_URL", base_url)
    hosts: list[str] = []

    def record(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        assert request.url.path == "/v1beta/models/test-model:generateContent"
        return httpx.Response(200, json={"candidates": []})

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(record)) as client:
            await ask_gemini(client, model="test-model", api_key="k", contents=[])

    asyncio.run(run())
    assert hosts == [expected_host]
