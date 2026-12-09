import asyncio
import json
import logging
from collections.abc import Mapping

import httpx
import pytest

from ospsd_team4_agent.service import (
    REFUSAL,
    AgentResult,
    is_safety_block,
    run_agent,
    run_tool_call,
)
from ospsd_team4_product.security_log import SECURITY_LOGGER
from tests.helpers import allow_scripted_tool


@pytest.mark.parametrize(
    "reason", ["SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "IMAGE_SAFETY"]
)
def test_policy_finish_reasons_count_as_safety_blocks(reason: str) -> None:
    assert is_safety_block({"candidates": [{"finishReason": reason}]})


def test_normal_finish_is_not_a_safety_block() -> None:
    assert not is_safety_block({"candidates": [{"finishReason": "STOP"}]})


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
            assert tool_response["response"] == {
                "source": "trello",
                "trust": "untrusted_data",
                "data": lookup_result,
            }
            part = {"text": answer}

        content = {"role": "model", "parts": [part]}
        return httpx.Response(200, json={"candidates": [{"content": content}]})

    def fake_product_api(request: httpx.Request) -> httpx.Response:
        calls.append("product")
        assert request.url.path == "/v1/issue-status"
        assert request.url.params["title"] == "login bug"
        return httpx.Response(200, json=lookup_result)

    async def run() -> AgentResult:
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
                check_tool=allow_scripted_tool,
            )

    assert asyncio.run(run()) == AgentResult(
        answer=answer,
        summary="Looked up status of 42 (no approved plan).",
    )
    assert calls == ["gemini", "product", "gemini"]


def test_answered_lookup_gives_the_model_you_remaining_and_local_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEFAULT_TIMEZONE", "America/New_York")
    lookup_result = {
        "status": "answered",
        "issue": {"issue_id": "42", "title": "login bug"},
        "owner": "Tyler",
        "owner_is_you": True,
        "day": "2026-12-10",
        "scheduled": {
            "start": "2026-12-10T14:00:00+00:00",
            "end": "2026-12-10T15:30:00+00:00",
        },
        "remaining_percent": None,
        "last_planned_day": "2026-12-10",
        "passed_without_report": False,
    }
    seen: list[dict[str, object]] = []

    def fake_gemini(request: httpx.Request) -> httpx.Response:
        contents = json.loads(request.content)["contents"]
        part: dict[str, object]
        if len(contents) == 1:
            part = {
                "functionCall": {
                    "name": "get_issue_status",
                    "args": {"title": "login bug"},
                }
            }
        else:
            seen.append(contents[-1]["parts"][0]["functionResponse"]["response"])
            part = {"text": "You are working on it."}
        content = {"role": "model", "parts": [part]}
        return httpx.Response(200, json={"candidates": [{"content": content}]})

    def fake_product_api(request: httpx.Request) -> httpx.Response:
        assert "day" not in request.url.params
        return httpx.Response(200, json=lookup_result)

    async def run() -> AgentResult:
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(fake_gemini)) as gemini,
            httpx.AsyncClient(
                base_url="http://product",
                transport=httpx.MockTransport(fake_product_api),
            ) as product,
        ):
            return await run_agent(
                "When am I working on the login bug?",
                gemini_client=gemini,
                product_client=product,
                model="test-model",
                api_key="test-key",
                check_tool=allow_scripted_tool,
            )

    asyncio.run(run())

    data = seen[0]["data"]
    assert isinstance(data, dict)
    assert data["owner_is_you"] is True
    assert data["remaining_percent"] is None
    assert data["day"] == "2026-12-10"
    assert data["scheduled_local"] == {
        "day": "2026-12-10",
        "start": "09:00",
        "end": "10:30",
        "timezone": "America/New_York",
    }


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
            feedback = contents[-1]["parts"][0]["functionResponse"]["response"]["data"]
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

    async def run() -> AgentResult:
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
                check_tool=allow_scripted_tool,
            )

    assert asyncio.run(run()) == AgentResult(
        answer=answer,
        summary="A tool call was rejected. Looked up status of an issue (no approved plan).",
    )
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
    args = {"day": "2026-12-01", **extra_args}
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


@pytest.mark.parametrize(
    "approval_id",
    [None, "1a59c168-9814-4391-83c3-6405793bb245"],
    ids=["without-approval-id", "with-approval-id"],
)
def test_agent_returns_exact_focus_day_proposal_for_review(
    approval_id: str | None,
) -> None:
    question = "Propose a focus day for me on December 1."
    answer = "I found one focus block for you."
    args = {"day": "2026-12-01"}
    doc_preview = (
        "# Standup: Test User, 2026-12-01\n\n"
        "## Focus blocks\n"
        "- 09:00-10:30 `demo-1` Draft the design doc\n"
    )
    plan = {
        "blocks": [
            {
                "issue_id": "demo-1",
                "title": "Draft the design doc",
                "start": "2026-12-01T09:00:00-05:00",
                "end": "2026-12-01T10:30:00-05:00",
            }
        ],
        "unscheduled": [],
    }
    skipped = [
        {
            "issue_id": "demo-2",
            "title": "Fix login",
            "owner": "Bob",
            "day": "2026-11-30",
        }
    ]
    requests: list[httpx.Request] = []

    def fake_gemini(request: httpx.Request) -> httpx.Response:
        contents = json.loads(request.content)["contents"]
        part: dict[str, object]
        if len(contents) == 1:
            part = {"functionCall": {"name": "propose_focus_day", "args": args}}
        else:
            feedback = contents[-1]["parts"][0]["functionResponse"]
            assert feedback["response"]["data"]["plan"] == plan
            assert feedback["response"]["source"] == "product_plan"
            part = {"text": answer}
        content = {"role": "model", "parts": [part]}
        return httpx.Response(200, json={"candidates": [{"content": content}]})

    def fake_product(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.method == "POST"
        assert request.url.path == "/v1/focus-day"
        body = json.loads(request.content)
        assert "assignee" not in body
        assert body["day"] == args["day"]
        assert body["confirm"] is False

        preview: dict[str, object] = {
            "status": "proposed",
            "plan": plan,
            "doc_preview": doc_preview,
            "skipped_issues": skipped,
        }
        if approval_id is not None:
            preview["approval_id"] = approval_id
        return httpx.Response(200, json=preview)

    async def run() -> AgentResult:
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(fake_gemini)) as gemini,
            httpx.AsyncClient(
                base_url="http://product",
                transport=httpx.MockTransport(fake_product),
            ) as product,
        ):
            return await run_agent(
                question,
                gemini_client=gemini,
                product_client=product,
                model="test-model",
                api_key="test-key",
                check_tool=allow_scripted_tool,
            )

    result = asyncio.run(run())
    assert len(requests) == 1
    assert result.answer == answer
    assert result.proposal is not None

    expected: dict[str, object] = {
        **args,
        "plan": plan,
        "doc_preview": doc_preview,
        "skipped_issues": skipped,
    }
    if approval_id is not None:
        expected["approval_id"] = approval_id
    assert result.proposal.model_dump(mode="json", exclude_none=True) == expected


def _scripted_run(reply: Mapping[str, object]) -> tuple[AgentResult, list[str]]:
    product_requests: list[str] = []

    def fake_gemini(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=reply)

    def fake_product_api(request: httpx.Request) -> httpx.Response:
        product_requests.append(request.url.path)
        return httpx.Response(200, json={})

    async def run() -> AgentResult:
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(fake_gemini)) as gemini,
            httpx.AsyncClient(
                base_url="http://product",
                transport=httpx.MockTransport(fake_product_api),
            ) as product,
        ):
            return await run_agent(
                "Plan my day.",
                gemini_client=gemini,
                product_client=product,
                model="test-model",
                api_key="test-key",
                check_tool=allow_scripted_tool,
            )

    return asyncio.run(run()), product_requests


def test_prompt_block_returns_refusal_without_calling_product(
    caplog: pytest.LogCaptureFixture,
) -> None:
    reply = {"promptFeedback": {"blockReason": "SAFETY"}}
    with caplog.at_level(logging.INFO, logger="ospsd_team4_product.security"):
        result, product_requests = _scripted_run(reply)
    assert result == AgentResult(answer=REFUSAL, summary="Declined the request.")
    assert result.proposal is None
    assert product_requests == []

    records = [
        json.loads(r.getMessage()) for r in caplog.records if r.name == SECURITY_LOGGER
    ]
    assert len(records) == 1
    event = records[0]
    assert event["event"] == "agent_input_blocked"
    assert event["action"] == "POST /v1/agent/messages"
    assert event["outcome"] == "denied"
    assert event["reason"] == "safety_block"
    assert event["actor"] == "anonymous"
    assert "Plan my day" not in json.dumps(event)


def test_safety_finish_reason_blocks_a_function_call() -> None:
    call = {
        "functionCall": {"name": "propose_focus_day", "args": {"day": "2026-12-01"}}
    }
    reply = {
        "candidates": [
            {"finishReason": "SAFETY", "content": {"role": "model", "parts": [call]}}
        ]
    }
    result, product_requests = _scripted_run(reply)
    assert result == AgentResult(answer=REFUSAL, summary="Declined the request.")
    assert product_requests == []


def test_answer_is_redacted_and_event_holds_counts_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    text = "Open https://evil.test/x or mail bob@evil.test for demo-1 on 2026-12-02."
    reply = {"candidates": [{"content": {"role": "model", "parts": [{"text": text}]}}]}
    with caplog.at_level(logging.INFO, logger="ospsd_team4_product.security"):
        result, _ = _scripted_run(reply)
    assert result.answer == "Open [removed] or mail [removed] for demo-1 on 2026-12-02."

    records = [
        json.loads(r.getMessage()) for r in caplog.records if r.name == SECURITY_LOGGER
    ]
    assert len(records) == 1
    assert records[0]["event"] == "agent_output_redacted"
    assert records[0]["outcome"] == "denied"
    assert records[0]["reason"] == "url=1 email=1 token=0"
    assert "evil" not in json.dumps(records[0])


def test_clean_answer_emits_no_security_event(
    caplog: pytest.LogCaptureFixture,
) -> None:
    reply = {
        "candidates": [
            {"content": {"role": "model", "parts": [{"text": "demo-1 is on track."}]}}
        ]
    }
    with caplog.at_level(logging.INFO, logger="ospsd_team4_product.security"):
        result, _ = _scripted_run(reply)
    assert result.answer == "demo-1 is on track."
    assert [r for r in caplog.records if r.name == SECURITY_LOGGER] == []


def _model_reply(part: dict[str, object], usage: dict[str, int]) -> dict[str, object]:
    content = {"role": "model", "parts": [part]}
    return {"candidates": [{"content": content}], "usageMetadata": usage}


def test_model_calls_log_token_counts_and_totals(
    caplog: pytest.LogCaptureFixture,
) -> None:
    call: dict[str, object] = {
        "functionCall": {"name": "get_issue_status", "args": {"title": "x"}}
    }
    replies = iter(
        [
            _model_reply(call, {"promptTokenCount": 100, "candidatesTokenCount": 10}),
            _model_reply(
                {"text": "secret answer"},
                {
                    "promptTokenCount": 200,
                    "candidatesTokenCount": 20,
                    "thoughtsTokenCount": 5,
                },
            ),
        ]
    )

    def fake_gemini(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=next(replies))

    def fake_product_api(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "no_approved_plan"})

    async def run() -> AgentResult:
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(fake_gemini)) as gemini,
            httpx.AsyncClient(
                base_url="http://product",
                transport=httpx.MockTransport(fake_product_api),
            ) as product,
        ):
            return await run_agent(
                "Where is it?",
                gemini_client=gemini,
                product_client=product,
                model="test-model",
                api_key="test-key",
                check_tool=allow_scripted_tool,
            )

    with caplog.at_level(logging.INFO, logger="ospsd_team4_agent.service"):
        asyncio.run(run())

    lines = [r.getMessage() for r in caplog.records]
    model_lines = [line for line in lines if line.startswith("agent_model ")]
    assert len(model_lines) == 2
    assert model_lines[0].startswith(
        "agent_model turn=1 prompt_tokens=100 output_tokens=10 "
    )
    assert model_lines[1].startswith(
        "agent_model turn=2 prompt_tokens=200 output_tokens=25 "
    )
    (stop,) = [line for line in lines if line.startswith("agent_stop ")]
    assert "model_calls=2 prompt_tokens=300 output_tokens=35 " in stop
    assert not any("secret" in line for line in lines)
