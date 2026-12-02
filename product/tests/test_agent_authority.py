import json

import httpx
import pytest
from fastapi.testclient import TestClient

from ospsd_team4_agent.main import app as agent_app
from ospsd_team4_product.main import app as product_app
from tests import app_support
from tests.test_agent_kill_switch import (
    CONVERSATION,
    DAY,
    MESSAGES,
    product,
    route_agent,
)

__all__ = ["product"]


def reply(*parts: dict[str, object]) -> httpx.Response:
    return httpx.Response(
        200, json={"candidates": [{"content": {"role": "model", "parts": parts}}]}
    )


def focus_preview(**extra: object) -> dict[str, object]:
    return {
        "functionCall": {"name": "propose_focus_day", "args": {"day": DAY, **extra}}
    }


def test_agent_confirms_real_product_approval_once(
    product: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = app_support.sign_in(product.app)
    other = app_support.sign_in(product.app, sub="another_user")
    app_support.connect_all(product.app, session.user_id, "tyler")
    calendar = app_support.account("google_calendar", "tyler-google_calendar")
    storage = app_support.account("dropbox", "tyler-dropbox")

    def model(request: httpx.Request) -> httpx.Response:
        if len(json.loads(request.content)["contents"]) == 1:
            return reply(focus_preview())
        return reply({"text": "Review the proposed plan."})

    route_agent(monkeypatch, product_app, model)
    with TestClient(agent_app) as agent:
        response = agent.post(
            MESSAGES, headers=session.headers, json={"question": "Plan a day"}
        )
        assert response.status_code == 200
        proposal = response.json()["proposal"]
        assert not calendar.events and not storage.files
        endpoint = f"/v1/agent/approvals/{proposal['approval_id']}/confirm"
        plan = proposal["plan"]
        assert plan["blocks"]
        body = {"day": DAY, "approved_plan": plan}
        altered = {"day": DAY, "approved_plan": {**plan, "blocks": []}}
        assert agent.post(endpoint, headers=other.headers, json=body).status_code == 404
        assert (
            agent.post(endpoint, headers=session.headers, json=altered).status_code
            == 412
        )
        assert not calendar.events and not storage.files
        assert (
            agent.post(endpoint, headers=session.headers, json=body).status_code == 200
        )
        assert sorted(event.title for event in calendar.events.values()) == sorted(
            proposal["calendar_titles"].values()
        )
        assert list(storage.files.values()) == [proposal["doc_preview"].encode()]
        assert (
            agent.post(endpoint, headers=session.headers, json=body).status_code == 404
        )
        assert calendar.failures.calls("create") == len(plan["blocks"])


def test_scripted_model_cannot_supply_unauthorized_arguments(
    product: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = app_support.sign_in(product.app)
    extras = {
        "assignee": "other",
        "user_id": "other",
        "confirm": True,
        "approval_id": "other",
    }

    def model(request: httpx.Request) -> httpx.Response:
        contents = json.loads(request.content)["contents"]
        if len(contents) == 1:
            return reply(
                *(focus_preview(**{key: value}) for key, value in extras.items())
            )
        feedback = contents[-1]["parts"]
        assert len(feedback) == len(extras)
        for part in feedback:
            assert part["functionResponse"]["response"]["data"]["error"] == (
                "Invalid arguments for propose_focus_day."
            )
        return reply({"text": "Invalid request."})

    calls = route_agent(monkeypatch, product_app, model)
    with TestClient(agent_app) as agent:
        assert (
            agent.post(
                MESSAGES, headers=session.headers, json={"question": "Plan"}
            ).status_code
            == 200
        )
    assert not any(call.url.path == "/v1/focus-day" for call in calls)


@pytest.mark.parametrize("status", [401, 403, 409])
def test_product_denial_stops_agent_without_fallback(
    product: TestClient, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    session = app_support.sign_in(product.app)
    turns = 0

    def model(request: httpx.Request) -> httpx.Response:
        nonlocal turns
        turns += 1
        return reply(
            {
                "functionCall": {
                    "name": "get_issue_status",
                    "args": {"issue_id": "demo-1"},
                }
            },
            focus_preview(),
        )

    calls = route_agent(monkeypatch, product_app, model)
    original = httpx.AsyncHTTPTransport.handle_async_request

    async def deny(
        self: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        if request.url.path == "/v1/issue-status":
            calls.append(request)
            return httpx.Response(status)
        return await original(self, request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", deny)
    with TestClient(agent_app) as agent:
        result = agent.post(
            MESSAGES, headers=session.headers, json={"question": "Plan"}
        )
    assert result.status_code == status
    assert turns == 1
    assert calls[-1].url.path == "/v1/issue-status"
    assert all(
        call.headers["Authorization"] == session.headers["Authorization"]
        for call in calls
    )


@pytest.mark.parametrize("status", [429, 500, 503])
def test_gemini_busy_ends_run_even_after_preview(
    product: TestClient, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    session = app_support.sign_in(product.app)
    app_support.connect_all(product.app, session.user_id, "tyler")
    turns = 0

    def model(request: httpx.Request) -> httpx.Response:
        nonlocal turns
        turns += 1
        return reply(focus_preview()) if turns == 1 else httpx.Response(status)

    calls = route_agent(monkeypatch, product_app, model)
    expected = {
        "answer": "The model is busy. Nothing was changed; try again in a minute."
    }
    with TestClient(agent_app) as agent:
        assert (
            agent.post(
                MESSAGES, headers=session.headers, json={"question": "Plan"}
            ).json()
            == expected
        )
        assert agent.get(CONVERSATION, headers=session.headers).json() == expected
    assert turns == 2
    previews = [call for call in calls if call.url.path == "/v1/focus-day"]
    assert len(previews) == 1 and json.loads(previews[0].content)["confirm"] is False
    assert not app_support.account("google_calendar", "tyler-google_calendar").events
    assert not app_support.account("dropbox", "tyler-dropbox").files
