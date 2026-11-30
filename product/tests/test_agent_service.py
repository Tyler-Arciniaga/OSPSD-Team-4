import asyncio
import json

import httpx

from ospsd_team4_agent.service import run_agent


def test_agent_sends_lookup_result_back_to_gemini() -> None:
    question = "When am I working on the login bug?"
    lookup_result = {"status": "no_plan", "issue": {"id": "42", "title": "login bug"}}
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
