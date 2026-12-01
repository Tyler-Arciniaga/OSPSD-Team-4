import httpx
import pytest
from fastapi.testclient import TestClient

from ospsd_team4_agent import main as agent
from ospsd_team4_agent.service import AgentResult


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
        model: str,
        api_key: str,
    ) -> AgentResult:
        product_request = product_client.build_request("GET", "/v1/issue-status")
        assert product_request.headers["Authorization"] == token

        gemini_request = gemini_client.build_request(
            "POST", "https://generativelanguage.googleapis.com/"
        )
        assert "Authorization" not in gemini_request.headers
        return AgentResult(answer="Lookup complete.")

    monkeypatch.setattr(agent, "run_agent", check_clients)

    with TestClient(agent.app) as client:
        response = client.post(
            "/v1/agent/messages",
            headers={"Authorization": token},
            json={"question": "When is demo-1 scheduled?"},
        )

    assert response.status_code == 200
    assert response.json() == {"answer": "Lookup complete."}
