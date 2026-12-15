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


def test_progress_confirm_ignores_display_only_issue_titles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    approval_id = "1a59c168-9814-4391-83c3-6405793bb245"
    body = {
        "day": "2026-12-01",
        "reports": [{"issue_id": "demo-1", "remaining_percent": 0}],
        "actions": [{"type": "delete_issue", "issue_id": "demo-1"}],
    }
    requests: list[httpx.Request] = []

    async def capture(
        self: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        if request.url.path == "/v1/agent-controls":
            return httpx.Response(200, json=dict.fromkeys(AGENT_CONTROL_NAMES, True))
        if request.url.path == "/v1/connections":
            connected = {"provider": "trello", "status": "connected"}
            return httpx.Response(200, json={"connections": [connected]})
        if request.url.path == "/v1/agent-context":
            if request.method == "PUT":
                return httpx.Response(204)
            proposal = {
                **body,
                "approval_id": approval_id,
                "issue_titles": {"demo-1": "Flaky login test"},
            }
            document = {
                "phase": "review",
                "result": {"answer": "Review", "proposal": proposal},
            }
            return httpx.Response(200, json={"revision": 2, "document": document})
        requests.append(request)
        return httpx.Response(200, json={"status": "ok"})

    monkeypatch.setenv("PRODUCT_API_URL", "http://product")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", capture)
    path = f"/v1/agent/approvals/{approval_id}/confirm"
    headers = {"Authorization": "Bearer test-token"}

    with TestClient(app) as client:
        conversation = client.get("/v1/agent/conversation", headers=headers)
        assert conversation.json()["proposal"]["issue_titles"] == {
            "demo-1": "Flaky login test"
        }
        response = client.post(path, json=body, headers=headers)

    assert response.status_code == 200
    assert len(requests) == 1
    assert str(requests[0].url) == "http://product/v1/progress"
    assert json.loads(requests[0].content) == {
        **body,
        "confirm": True,
        "approval_id": approval_id,
    }
