"""Busy times, a working window and a block length reach the product, on propose
and identically on confirm."""

import asyncio
import json
from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient

from ospsd_team4_agent.gemini import FOCUS_DAY_TOOL
from ospsd_team4_agent.main import FocusDayConfirmation, app, submit
from ospsd_team4_agent.service import (
    AgentResult,
    FocusDayProposal,
    ProgressArgs,
    run_agent,
    run_tool_call,
)
from ospsd_team4_agent.tools import FocusDayOptions, propose_focus_day
from ospsd_team4_product.main import app as product_app
from ospsd_team4_product.store import AGENT_CONTROL_NAMES
from tests.helpers import allow_scripted_tool
from tests.test_focus_day import Service

pytest_plugins = ("tests.test_focus_day",)
DAY = "2026-12-01"
APPROVAL = "1a59c168-9814-4391-83c3-6405793bb245"
OPTIONS: dict[str, object] = {
    "busy": [{"start": "12:00", "end": "14:00"}],
    "working_window": {"start": "08:00", "end": "18:00"},
    "default_minutes": 45,
}
NOON_TO_TWO = [
    {"start": "2026-12-01T12:00:00-05:00", "end": "2026-12-01T14:00:00-05:00"}
]


@pytest.fixture(autouse=True)
def _zone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEFAULT_TIMEZONE", "America/New_York")


def _recording_client(bodies: list[dict[str, object]]) -> httpx.AsyncClient:
    def fake_product(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"status": "proposed", "plan": {}})

    return httpx.AsyncClient(
        base_url="http://product", transport=httpx.MockTransport(fake_product)
    )


def test_propose_sends_busy_window_and_minutes_to_the_product() -> None:
    bodies: list[dict[str, object]] = []

    async def run() -> None:
        async with _recording_client(bodies) as client:
            await propose_focus_day(
                client,
                day=date.fromisoformat(DAY),
                options=FocusDayOptions.model_validate(OPTIONS),
                timezone="America/New_York",
            )

    asyncio.run(run())
    assert bodies[0]["busy"] == NOON_TO_TWO
    assert bodies[0]["working_window"] == OPTIONS["working_window"]
    assert bodies[0]["default_minutes"] == 45
    assert bodies[0]["timezone"] == "America/New_York"
    assert bodies[0]["confirm"] is False


def test_propose_without_options_sends_what_it_did_before() -> None:
    bodies: list[dict[str, object]] = []

    async def run() -> None:
        async with _recording_client(bodies) as client:
            await run_tool_call(
                client, {"name": "propose_focus_day", "args": {"day": DAY}}
            )

    asyncio.run(run())
    assert bodies == [{"day": DAY, "busy": [], "confirm": False}]


@pytest.mark.parametrize(
    "bad",
    [
        {"busy": [{"start": "14:00", "end": "12:00"}]},
        {"busy": [{"start": "noon", "end": "14:00"}]},
        {"busy": [{"start": "12:00"}]},
        {"busy": "12:00-14:00"},
        {"working_window": {"start": "08:00", "end": "08:00"}},
        {"default_minutes": 0},
        {"timezone": "UTC"},
    ],
)
def test_invalid_options_return_feedback_instead_of_calling_the_product(
    bad: dict[str, object],
) -> None:
    bodies: list[dict[str, object]] = []

    async def run() -> dict[str, object]:
        async with _recording_client(bodies) as client:
            return await run_tool_call(
                client,
                {"name": "propose_focus_day", "args": {"day": DAY, **bad}},
            )

    result = asyncio.run(run())
    assert result["error"] == "Invalid arguments for propose_focus_day."
    assert result["details"]
    assert bodies == []


def test_progress_args_reject_focus_day_options() -> None:
    report = {"issue_id": "demo-1", "remaining_percent": 25}
    ProgressArgs.model_validate({"day": DAY, "reports": [report]})
    with pytest.raises(ValueError, match="busy"):
        ProgressArgs.model_validate(
            {"day": DAY, "reports": [report], "busy": OPTIONS["busy"]}
        )


def test_tool_schema_declares_the_options() -> None:
    parameters = FOCUS_DAY_TOOL["parameters"]
    assert isinstance(parameters, dict)
    assert set(parameters["properties"]) == {
        "day",
        "busy",
        "working_window",
        "default_minutes",
    }
    assert "pass them in busy" in str(FOCUS_DAY_TOOL["description"])


def test_old_saved_proposal_without_options_still_loads() -> None:
    proposal = FocusDayProposal.model_validate(
        {
            "day": DAY,
            "plan": {"blocks": [], "unscheduled": []},
            "doc_preview": "# Standup\n",
            "approval_id": APPROVAL,
        }
    )
    assert proposal.busy is None and proposal.timezone is None


def _run_propose(
    service: Service, args: dict[str, object]
) -> tuple[AgentResult, list[dict[str, object]]]:
    sent: list[dict[str, object]] = []

    def script(request: httpx.Request) -> httpx.Response:
        contents = json.loads(request.content)["contents"]
        part: dict[str, object] = (
            {"functionCall": {"name": "propose_focus_day", "args": args}}
            if len(contents) == 1
            else {"text": "Ready."}
        )
        return httpx.Response(
            200, json={"candidates": [{"content": {"role": "model", "parts": [part]}}]}
        )

    async def record(request: httpx.Request) -> None:
        sent.append(json.loads(request.content))

    async def run() -> AgentResult:
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(script)) as gemini,
            httpx.AsyncClient(
                base_url="http://product",
                headers=service.session.headers,
                transport=httpx.ASGITransport(app=product_app),
                event_hooks={"request": [record]},
            ) as product,
        ):
            return await run_agent(
                "Plan tomorrow, busy noon to 2.",
                gemini_client=gemini,
                product_client=product,
                model="m",
                api_key="k",
                check_tool=allow_scripted_tool,
            )

    return asyncio.run(run()), sent


def _confirm(service: Service, proposal: FocusDayProposal) -> str:
    body = FocusDayConfirmation(
        **proposal.model_dump(
            exclude={
                "plan",
                "doc_preview",
                "approval_id",
                "skipped_issues",
                "calendar_titles",
            }
        ),
        approved_plan=proposal.plan,
    )

    async def run() -> AgentResult:
        async with httpx.AsyncClient(
            base_url="http://product",
            headers=service.session.headers,
            transport=httpx.ASGITransport(app=product_app),
        ) as product:
            assert proposal.approval_id is not None
            return await submit(product, proposal.approval_id, body)

    return asyncio.run(run()).answer


def test_proposal_with_busy_times_avoids_them_and_confirms_without_412(
    service: Service,
) -> None:
    result, sent = _run_propose(service, {"day": DAY, **OPTIONS})
    proposal = result.proposal
    assert isinstance(proposal, FocusDayProposal)
    assert sent[0]["busy"] == NOON_TO_TWO and sent[0]["default_minutes"] == 45
    assert proposal.timezone == "America/New_York"
    assert proposal.plan.blocks
    for block in proposal.plan.blocks:
        assert (
            block.end <= NOON_TO_TWO[0]["start"]
            or block.start >= (NOON_TO_TWO[0]["end"])
        )
    assert _confirm(service, proposal).startswith("Booked")


def test_proposal_without_options_still_confirms(service: Service) -> None:
    result, sent = _run_propose(service, {"day": DAY})
    proposal = result.proposal
    assert isinstance(proposal, FocusDayProposal)
    assert "timezone" not in sent[0]
    assert proposal.timezone is None
    assert _confirm(service, proposal).startswith("Booked")


@pytest.mark.parametrize("send_options", [True, False], ids=["echoed", "omitted"])
def test_confirm_endpoint_carries_the_stored_options(
    monkeypatch: pytest.MonkeyPatch, send_options: bool
) -> None:
    confirms: list[dict[str, object]] = []
    plan: dict[str, object] = {"blocks": [], "unscheduled": []}
    stored = {
        "day": DAY,
        "plan": plan,
        "doc_preview": "# Standup\n",
        "approval_id": APPROVAL,
        "timezone": "America/New_York",
        **OPTIONS,
    }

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
                    "revision": 1,
                    "document": {
                        "phase": "review",
                        "result": {"answer": "Review", "proposal": stored},
                    },
                },
            )
        confirms.append(json.loads(request.content))
        return httpx.Response(
            200, json={"status": "ok", "created": {}, "doc": {"path": "/x"}}
        )

    monkeypatch.setenv("PRODUCT_API_URL", "http://product")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", capture)
    path = f"/v1/agent/approvals/{APPROVAL}/confirm"
    headers = {"Authorization": "Bearer t"}
    body: dict[str, object] = {"day": DAY, "approved_plan": plan}
    if send_options:
        body.update(OPTIONS, timezone="America/New_York")

    with TestClient(app) as client:
        assert client.post(path, json=body, headers=headers).status_code == 200
        sent = confirms[0]
        assert sent["busy"] == NOON_TO_TWO
        assert sent["working_window"] == OPTIONS["working_window"]
        assert sent["default_minutes"] == 45
        assert sent["timezone"] == "America/New_York"
        assert sent["confirm"] is True

        confirms.clear()
        changed = {**body, "default_minutes": 30}
        assert client.post(path, json=changed, headers=headers).status_code == 412
        assert confirms == []
