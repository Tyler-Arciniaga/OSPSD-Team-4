from collections.abc import Awaitable, Callable

import httpx
import pytest
from fastapi.testclient import TestClient

from ospsd_team4_agent import main as agent
from ospsd_team4_agent.service import AgentResult
from ospsd_team4_product.store import AGENT_CONTROL_NAMES


def test_agent_forwards_session_token_only_to_product(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = "Bearer test-session-token"
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("GEMINI_MODEL", "test-model")
    monkeypatch.setenv("PRODUCT_API_URL", "http://product")

    async def check_clients(
        question: str,
        *,
        gemini_client: httpx.AsyncClient,
        product_client: httpx.AsyncClient,
        check_active: Callable[[], Awaitable[None]],
        check_tool: Callable[[str], Awaitable[bool]],
        history: list[tuple[str, str]],
        model: str,
        api_key: str,
    ) -> AgentResult:
        assert await check_tool("get_issue_status")
        product_request = product_client.build_request("GET", "/v1/issue-status")
        assert product_request.headers["Authorization"] == token

        gemini_request = gemini_client.build_request(
            "POST", "https://generativelanguage.googleapis.com/"
        )
        assert "Authorization" not in gemini_request.headers
        return AgentResult(answer="Lookup complete.")

    async def context_api(
        self: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        assert request.headers["Authorization"] == token
        if request.url.path == "/v1/agent-controls":
            assert request.method == "GET"
            return httpx.Response(200, json=dict.fromkeys(AGENT_CONTROL_NAMES, True))
        assert request.url.path == "/v1/agent-context"
        if request.method == "PUT":
            return httpx.Response(204)
        return httpx.Response(200, json={"revision": 0, "document": {}})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", context_api)
    monkeypatch.setattr(agent, "run_agent", check_clients)

    with TestClient(agent.app) as client:
        response = client.post(
            "/v1/agent/messages",
            headers={"Authorization": token},
            json={"question": "When is demo-1 scheduled?"},
        )

    assert response.status_code == 200
    assert response.json() == {"answer": "Lookup complete."}
