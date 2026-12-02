import json

import httpx
import pytest
from fastapi.testclient import TestClient

from ospsd_team4_agent.main import app
from ospsd_team4_product.store import AGENT_CONTROL_NAMES


@pytest.mark.parametrize(
    ("product_status", "outcome", "expected"),
    [
        (200, "ok", 200),
        (200, "proposed", 502),
        (404, "failed", 404),
        (412, "failed", 412),
    ],
)
def test_confirm_forwards_exact_proposal_once(
    monkeypatch: pytest.MonkeyPatch, product_status: int, outcome: str, expected: int
) -> None:
    approval_id = "1a59c168-9814-4391-83c3-6405793bb245"
    body = {
        "day": "2026-12-01",
        "approved_plan": {"blocks": [], "unscheduled": []},
    }
    requests: list[httpx.Request] = []

    async def capture(
        self: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        if request.url.path == "/v1/agent-controls":
            assert request.method == "GET"
            return httpx.Response(200, json=dict.fromkeys(AGENT_CONTROL_NAMES, True))
        if request.url.path == "/v1/agent-context":
            if request.method == "PUT":
                return httpx.Response(204)
            return httpx.Response(
                200,
                json={
                    "revision": 2,
                    "document": {
                        "phase": "review",
                        "result": {
                            "answer": "Review",
                            "proposal": {
                                "day": body["day"],
                                "plan": body["approved_plan"],
                                "doc_preview": "# Standup: Test User, 2026-12-01\n",
                                "approval_id": approval_id,
                                # Shown only; never part of the confirm body.
                                "skipped_issues": [
                                    {
                                        "issue_id": "demo-2",
                                        "title": "Fix login",
                                        "owner": "Bob",
                                        "day": "2026-11-30",
                                    }
                                ],
                            },
                        },
                    },
                },
            )
        requests.append(request)
        return httpx.Response(product_status, json={"status": outcome})

    monkeypatch.setenv("PRODUCT_API_URL", "http://product")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", capture)
    path = f"/v1/agent/approvals/{approval_id}/confirm"

    with TestClient(app) as client:
        assert client.post(path, json=body).status_code == 401
        assert requests == []

        response = client.post(
            path, json=body, headers={"Authorization": "Bearer test-token"}
        )

    assert response.status_code == expected
    if expected == 200:
        assert response.json() == {"answer": "Your focus day is booked."}

    assert len(requests) == 1
    request = requests[0]
    assert request.method == "POST"
    assert str(request.url) == "http://product/v1/focus-day"
    assert request.headers["Authorization"] == "Bearer test-token"
    assert json.loads(request.content) == {
        **body,
        "confirm": True,
        "approval_id": approval_id,
    }
