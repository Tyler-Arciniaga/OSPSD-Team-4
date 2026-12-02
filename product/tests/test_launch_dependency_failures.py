"""Level 5, section 10.4: compare predicted dependency failures with actual outcomes."""

import asyncio
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from ospsd_team4_agent import main as agent_api
from ospsd_team4_agent import service as agent
from ospsd_team4_product.fakes.connectors import FakeGoogleCalendarOutageConnector
from ospsd_team4_product.main import app as product_app
from tests import app_support
from tests.test_focus_day import DOC_PATH, REQUEST, Service, replay_of


def test_slow_gemini_returns_timeout_answer_without_dispatching_a_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key, value in app_support.FAKES.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("PRODUCT_API_URL", "http://product")
    monkeypatch.setenv("GEMINI_API_KEY", "fake-key")
    monkeypatch.setenv("GEMINI_MODEL", "fake-model")
    monkeypatch.setattr(agent, "RUN_SECONDS", 0.1)

    model_calls = []
    workflow_calls = []

    async def route(
        self: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        if request.url.host == "product":
            if request.url.path != "/v1/agent-context" and (
                request.method,
                request.url.path,
            ) != ("GET", "/v1/agent-controls"):
                workflow_calls.append((request.method, request.url.path))
            return await httpx.ASGITransport(app=product_app).handle_async_request(
                request
            )

        model_calls.append(request.url.path)
        await asyncio.sleep(5)
        pytest.fail("The agent deadline should cancel the slow Gemini request.")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", route)

    with TestClient(product_app) as product, TestClient(agent_api.app) as interface:
        headers = app_support.sign_in(product.app).headers
        response = interface.post(
            "/v1/agent/messages",
            headers=headers,
            json={"question": "Plan my focus day for December 2."},
        )
        assert response.status_code == 200
        assert (
            response.json()["answer"]
            == "Time limit reached. No changes were submitted."
        )
        assert response.json().get("proposal") is None

        resumed = interface.get("/v1/agent/conversation", headers=headers)
        assert resumed.status_code == 200
        assert resumed.json()["answer"] == response.json()["answer"]
        assert len(model_calls) == 1
        assert workflow_calls == []


def test_calendar_outage_preserves_first_event_and_replay_finishes_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key, value in app_support.FAKES.items():
        monkeypatch.setenv(key, value)

    connectors = replace(
        app_support.current(),
        google_calendar=FakeGoogleCalendarOutageConnector(),
    )
    monkeypatch.setattr(app_support, "current", lambda: connectors)

    with TestClient(product_app) as product:
        service = Service(product)
        first = service.book(REQUEST)
        assert first.status_code == 502
        failure = first.json()
        assert failure["status"] == "partial"
        assert failure["failed_step"] == "create_events"
        assert failure["error"]["retryable"] is True
        assert failure["error"]["may_have_applied"] is False
        assert failure["created"] == {"demo-1": "fake-event-1"}
        assert len(service.calendar.events) == 1
        assert DOC_PATH not in service.storage.files

        retry = service.post(replay_of(failure))
        assert retry.status_code == 200
        recovered = retry.json()
        assert recovered["status"] == "ok"
        assert recovered["created"]["demo-1"] == failure["created"]["demo-1"]
        assert set(recovered["created"]) == {"demo-1", "demo-2", "demo-3"}
        assert len(service.calendar.events) == 3
        assert DOC_PATH in service.storage.files
