"""Progress titles and the empty-answer fallback in the agent (#199)."""

import asyncio
import json
from typing import Any

import httpx
import pytest

from ospsd_team4_agent.service import (
    FOCUS_DAY_FALLBACK,
    NO_ANSWER_FALLBACK,
    PROGRESS_FALLBACK,
    AgentResult,
    ProgressProposal,
    run_agent,
)
from tests.helpers import allow_scripted_tool

APPROVAL = "1a59c168-9814-4391-83c3-6405793bb245"
ACTIONS = [
    {"type": "mark_block_done", "issue_id": "demo-1", "event_id": "event-1"},
    {"type": "delete_issue", "issue_id": "demo-1"},
]
TITLES = {"demo-1": "Flaky login test"}
PROGRESS_CALL = {
    "name": "propose_progress",
    "args": {
        "day": "2026-12-01",
        "reports": [{"issue_id": "demo-1", "remaining_percent": 0}],
    },
}
FOCUS_CALL = {"name": "propose_focus_day", "args": {"day": "2026-12-01"}}
PLAN: dict[str, Any] = {"blocks": [], "unscheduled": []}
PRODUCT_BODIES: dict[str, dict[str, Any]] = {
    "/v1/progress": {
        "status": "proposed",
        "actions": ACTIONS,
        "issue_titles": TITLES,
        "approval_id": APPROVAL,
    },
    "/v1/focus-day": {
        "status": "proposed",
        "plan": PLAN,
        "doc_preview": "# Standup\n",
        "approval_id": APPROVAL,
    },
}


def _run(
    call: dict[str, Any] | None, last_parts: list[dict[str, Any]] | None
) -> tuple[AgentResult, list[dict[str, Any]]]:
    """Run one turn with `call` (if any), then a last turn of `last_parts`."""
    seen: list[dict[str, Any]] = []

    def fake_gemini(request: httpx.Request) -> httpx.Response:
        contents = json.loads(request.content)["contents"]
        if call is not None and len(contents) == 1:
            parts: list[dict[str, Any]] | None = [{"functionCall": call}]
        else:
            if call is not None:
                seen.append(contents[-1]["parts"][0]["functionResponse"]["response"])
            parts = last_parts
        content: dict[str, Any] = {"role": "model"}
        if parts is not None:
            content["parts"] = parts
        return httpx.Response(200, json={"candidates": [{"content": content}]})

    def fake_product(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=PRODUCT_BODIES[request.url.path])

    async def go() -> AgentResult:
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(fake_gemini)) as gemini,
            httpx.AsyncClient(
                base_url="http://product", transport=httpx.MockTransport(fake_product)
            ) as product,
        ):
            return await run_agent(
                "Update my progress.",
                gemini_client=gemini,
                product_client=product,
                model="test-model",
                api_key="test-key",
                check_tool=allow_scripted_tool,
            )

    return asyncio.run(go()), seen


def test_progress_proposal_carries_titles_but_gemini_does_not_see_them() -> None:
    result, seen = _run(PROGRESS_CALL, [{"text": "Review this."}])

    assert isinstance(result.proposal, ProgressProposal)
    assert result.proposal.issue_titles == TITLES
    assert result.answer == "Review this."
    assert "issue_titles" not in seen[0]["data"]
    assert seen[0]["data"]["actions"] == ACTIONS
    dumped = result.proposal.model_dump(mode="json", exclude_none=True)
    assert dumped["issue_titles"] == TITLES


def test_proposal_without_titles_still_loads_and_round_trips() -> None:
    saved = {
        "day": "2026-12-01",
        "reports": [{"issue_id": "demo-1", "remaining_percent": 0}],
        "actions": ACTIONS,
        "approval_id": APPROVAL,
    }
    proposal = ProgressProposal.model_validate(saved)
    assert proposal.issue_titles is None
    assert proposal.model_dump(mode="json", exclude_none=True) == saved


@pytest.mark.parametrize("text", ["", "  ", ".", "...", "\n", "-", "\U0001f600"])
@pytest.mark.parametrize(
    ("call", "expected"),
    [
        (PROGRESS_CALL, PROGRESS_FALLBACK),
        (FOCUS_CALL, FOCUS_DAY_FALLBACK),
        (None, NO_ANSWER_FALLBACK),
    ],
)
def test_empty_final_answer_is_replaced(
    text: str, call: dict[str, Any] | None, expected: str
) -> None:
    result, _ = _run(call, [{"text": text}])

    assert result.answer == expected
    assert (result.proposal is not None) is (call is not None)


@pytest.mark.parametrize(
    ("call", "expected"),
    [(PROGRESS_CALL, PROGRESS_FALLBACK), (FOCUS_CALL, FOCUS_DAY_FALLBACK)],
)
@pytest.mark.parametrize(
    "last_parts", [[], None, [{"text": "thinking", "thought": True}], [{"text": ""}]]
)
def test_last_turn_without_text_after_a_proposal_returns_the_fallback(
    call: dict[str, Any], expected: str, last_parts: list[dict[str, Any]] | None
) -> None:
    result, _ = _run(call, last_parts)

    assert result.answer == expected
    assert result.proposal is not None


def test_last_turn_without_text_and_without_a_proposal_still_fails() -> None:
    with pytest.raises(ValueError, match="neither an answer nor a tool call"):
        _run(None, [{"text": "hmm", "thought": True}])


def test_a_normal_answer_is_untouched() -> None:
    result, _ = _run(PROGRESS_CALL, [{"text": "Here are 2 changes."}])

    assert result.answer == "Here are 2 changes."
