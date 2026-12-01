import asyncio
import json

import httpx
import pytest

from ospsd_team4_agent.service import run_agent, run_tool_call


def test_agent_sends_lookup_result_back_to_gemini() -> None:
    question = "When am I working on the login bug?"
    lookup_result = {
        "status": "no_approved_plan",
        "issue": {"issue_id": "42", "title": "login bug"},
    }
    answer = "There is no approved plan for the login bug."
    calls: list[str] = []

    def fake_gemini(request: httpx.Request) -> httpx.Response:
        contents = json.loads(request.content)["contents"]
        calls.append("gemini")

        part: dict[str, object]
        if len(calls) == 1:
            assert contents == [{"role": "user", "parts": [{"text": question}]}]
            part = {
                "functionCall": {
                    "name": "get_issue_status",
                    "args": {"title": "login bug"},
                }
            }
        else:
            tool_response = contents[-1]["parts"][0]["functionResponse"]
            assert tool_response["name"] == "get_issue_status"
            assert tool_response["response"] == lookup_result
            part = {"text": answer}

        content = {"role": "model", "parts": [part]}
        return httpx.Response(200, json={"candidates": [{"content": content}]})

    def fake_product_api(request: httpx.Request) -> httpx.Response:
        calls.append("product")
        assert request.url.path == "/v1/issue-status"
        assert request.url.params["title"] == "login bug"
        return httpx.Response(200, json=lookup_result)

    async def run() -> str:
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(fake_gemini)) as gemini,
            httpx.AsyncClient(
                base_url="http://product",
                transport=httpx.MockTransport(fake_product_api),
            ) as product,
        ):
            return await run_agent(
                question,
                gemini_client=gemini,
                product_client=product,
                model="test-model",
                api_key="test-key",
            )

    assert asyncio.run(run()) == answer
    assert calls == ["gemini", "product", "gemini"]


def test_agent_recovers_from_invalid_lookup() -> None:
    calls: list[str] = []
    answer = "There is no approved plan for demo-1."

    def fake_gemini(request: httpx.Request) -> httpx.Response:
        calls.append("gemini")
        contents = json.loads(request.content)["contents"]
        part: dict[str, object]

        if len(contents) == 1:
            # First attempt: Gemini supplies both fields.
            part = {
                "functionCall": {
                    "name": "get_issue_status",
                    "args": {"issue_id": "demo-1", "title": "Draft the design doc"},
                }
            }
        else:
            feedback = contents[-1]["parts"][0]["functionResponse"]["response"]
            if "error" in feedback:
                # Gemini sees the validation error and retries using only the ID.
                assert feedback["error"] == "Provide exactly one of issue_id or title."
                part = {
                    "functionCall": {
                        "name": "get_issue_status",
                        "args": {"issue_id": "demo-1"},
                    }
                }
            else:
                assert feedback["status"] == "no_approved_plan"
                part = {"text": answer}

        content = {"role": "model", "parts": [part]}
        return httpx.Response(200, json={"candidates": [{"content": content}]})

    def fake_product_api(request: httpx.Request) -> httpx.Response:
        calls.append("product")
        assert dict(request.url.params) == {"issue_id": "demo-1"}
        return httpx.Response(200, json={"status": "no_approved_plan"})

    async def run() -> str:
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(fake_gemini)) as gemini,
            httpx.AsyncClient(
                base_url="http://product",
                transport=httpx.MockTransport(fake_product_api),
            ) as product,
        ):
            return await run_agent(
                "When is demo-1 scheduled?",
                gemini_client=gemini,
                product_client=product,
                model="test-model",
                api_key="test-key",
            )

    assert asyncio.run(run()) == answer
    assert calls == ["gemini", "gemini", "product", "gemini"]


@pytest.mark.parametrize(
    ("tool_name", "expected_path", "extra_args"),
    [
        ("propose_focus_day", "/v1/focus-day", {}),
        (
            "propose_progress",
            "/v1/progress",
            {"reports": [{"issue_id": "demo-1", "remaining_percent": 25}]},
        ),
    ],
)
def test_preview_tool_routes(
    tool_name: str,
    expected_path: str,
    extra_args: dict[str, object],
) -> None:
    args = {"assignee": "alice", "day": "2026-12-01", **extra_args}
    call: dict[str, object] = {"name": tool_name, "args": args}

    def fake_product_api(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == expected_path

        body = json.loads(request.content)
        assert body["confirm"] is False
        for key, value in args.items():
            assert body[key] == value

        return httpx.Response(200, json={"status": "proposed"})

    async def run() -> dict[str, object]:
        async with httpx.AsyncClient(
            base_url="http://product",
            transport=httpx.MockTransport(fake_product_api),
        ) as client:
            return await run_tool_call(client, call)

    assert asyncio.run(run()) == {"status": "proposed"}
