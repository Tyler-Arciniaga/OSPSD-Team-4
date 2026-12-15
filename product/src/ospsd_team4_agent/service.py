"""Run the tools requested by Gemini."""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import date
from time import monotonic
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ospsd_team4_agent.checks import redact
from ospsd_team4_agent.controls import tool_unavailable
from ospsd_team4_agent.gemini import agent_timezone, ask_gemini
from ospsd_team4_agent.summary import (
    DECLINED,
    INCOMPLETE,
    summarize_call,
    summarize_exchange,
)
from ospsd_team4_agent.tools import (
    FocusDayOptions,
    ProgressReportInput,
    get_issue_status,
    propose_focus_day,
    propose_progress,
)
from ospsd_team4_product import security_log, telemetry
from ospsd_team4_product.models import (
    IssueStatusQuery,
    PlanModel,
    ProgressAction,
    SkippedIssueModel,
)


class DayArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    day: date


class FocusDayArgs(DayArgs, FocusDayOptions):
    pass


class ProgressArgs(DayArgs):
    reports: list[ProgressReportInput] = Field(min_length=1)


class FocusDayProposal(FocusDayArgs):
    """The exact Focus Day plan and document awaiting explicit review."""

    plan: PlanModel
    doc_preview: str
    calendar_titles: dict[str, str] | None = None
    approval_id: UUID | None = None
    # The zone the busy times and window were read in. Set only when options
    # are, so a proposal without options (or saved before them) is unchanged.
    timezone: str | None = None
    # Issues left out because a teammate planned them recently. Shown only:
    # never sent back on confirm (the product recomputes them). None, not [],
    # when absent, so a proposal saved before this field round-trips exactly.
    skipped_issues: list[SkippedIssueModel] | None = None


class ProgressProposal(ProgressArgs):
    """Exact product actions awaiting explicit review."""

    actions: list[ProgressAction]
    approval_id: UUID | None = None
    # Display only: never sent back on confirm. None when absent, so a
    # proposal saved before this field round-trips exactly.
    issue_titles: dict[str, str] | None = None


class AgentLimit(ValueError):
    """A bounded run stopped before any write."""


logger = logging.getLogger(__name__)
RUN_SECONDS = 50
MAX_MODEL_INPUT_BYTES = 48_000
MAX_TOOL_CALLS = 8
# Shown when the model's final answer has no letter or digit (empty, ".").
PROGRESS_FALLBACK = (
    "Here is the progress update to review. Nothing changes until you approve it."
)
FOCUS_DAY_FALLBACK = (
    "Here is the focus day plan to review. Nothing changes until you approve it."
)
NO_ANSWER_FALLBACK = "I don't have an answer for that. Try rephrasing your request."
REFUSAL = (
    "I can't help with that. I can check an issue's status, "
    "plan your focus day, or record progress."
)
# Candidate finish reasons where Gemini withheld the answer for policy reasons.
BLOCKED_FINISH = {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "IMAGE_SAFETY"}
AGENT_ACTION = "POST /v1/agent/messages"
# Where each tool's data comes from. Unknown tool names are `agent_service`.
TOOL_SOURCES = {
    "get_issue_status": "trello",
    "propose_focus_day": "product_plan",
    "propose_progress": "product_progress",
}
SUMMARY_MARKER = "[Agent service summary] "


class AgentResult(BaseModel):
    """The agent's answer and any Focus Day proposal available for review."""

    answer: str
    proposal: FocusDayProposal | ProgressProposal | None = None
    # Built by our code from structured data. It is the only record of this
    # answer replayed to Gemini, so it is excluded from every response and save.
    summary: str = Field(default="", exclude=True, repr=False)


async def run_tool_call(
    client: httpx.AsyncClient,
    call: dict[str, object],
) -> dict[str, object]:
    """Validate the requested tool's arguments and dispatch it."""
    name = call.get("name")
    args = call.get("args")

    try:
        if name == "get_issue_status":
            query = IssueStatusQuery.model_validate(args)
            if (query.issue_id is None) == (query.title is None):
                return {"error": "Provide exactly one of issue_id or title."}
            return await get_issue_status(client, query, agent_timezone())

        if name == "propose_focus_day":
            plan = FocusDayArgs.model_validate(args)
            return await propose_focus_day(
                client,
                day=plan.day,
                options=FocusDayOptions.model_validate(
                    plan.model_dump(include=set(FocusDayOptions.model_fields))
                ),
                timezone=agent_timezone(),
            )

        if name == "propose_progress":
            progress = ProgressArgs.model_validate(args)
            return await propose_progress(
                client,
                day=progress.day,
                reports=progress.reports,
            )
    except ValidationError as exc:
        return {
            "error": f"Invalid arguments for {name}.",
            "details": exc.errors(
                include_input=False, include_url=False, include_context=False
            ),
        }

    return {
        "error": "Unknown tool. Use get_issue_status, propose_focus_day, or propose_progress."
    }


def is_safety_block(reply: dict[str, object]) -> bool:
    """Whether Gemini blocked the prompt or stopped the answer for safety."""
    feedback = reply.get("promptFeedback")
    if isinstance(feedback, dict) and feedback.get("blockReason"):
        return True
    candidates = reply.get("candidates")
    if isinstance(candidates, list) and candidates:
        first = candidates[0]
        return isinstance(first, dict) and first.get("finishReason") in BLOCKED_FINISH
    return False


def token_counts(reply: dict[str, object]) -> tuple[int, int]:
    """Prompt and output tokens from `usageMetadata`; missing counts are 0.

    Output tokens include `thoughtsTokenCount`, which Gemini bills as output.
    """
    usage = reply.get("usageMetadata")
    if not isinstance(usage, dict):
        return 0, 0

    def count(key: str) -> int:
        value = usage.get(key)
        return value if isinstance(value, int) else 0

    return count("promptTokenCount"), count("candidatesTokenCount") + count(
        "thoughtsTokenCount"
    )


def get_model_turn(
    reply: dict[str, object], *, allow_empty: bool = False
) -> dict[str, object]:
    """Extract Gemini's first response so the agent can inspect its parts."""
    candidates = reply.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise ValueError("Gemini returned no candidates.")

    candidate = candidates[0]
    if not isinstance(candidate, dict):
        raise TypeError("Invalid candidate in Gemini response.")

    content = candidate.get("content")
    if not isinstance(content, dict):
        raise TypeError("Gemini returned no content.")

    parts = content.get("parts")
    if allow_empty and parts is None:
        # Gemini may omit `parts` on an empty turn.
        return {**content, "parts": []}
    if not isinstance(parts, list) or (not parts and not allow_empty):
        raise ValueError("Gemini returned no response parts.")

    return content


async def run_agent(
    question: str,
    *,
    gemini_client: httpx.AsyncClient,
    product_client: httpx.AsyncClient,
    model: str,
    api_key: str,
    check_tool: Callable[[str], Awaitable[bool]],
    history: list[tuple[str, str]] | None = None,
    check_active: Callable[[], Awaitable[None]] | None = None,
) -> AgentResult:
    """Answer one question and return the latest Focus Day preview for review."""
    try:
        async with asyncio.timeout(RUN_SECONDS):
            return await _run(
                question,
                gemini_client,
                product_client,
                model,
                api_key,
                check_tool,
                history,
                check_active,
            )
    except TimeoutError as exc:
        raise AgentLimit("Time limit reached. No changes were submitted.") from exc


async def _run(
    question: str,
    gemini_client: httpx.AsyncClient,
    product_client: httpx.AsyncClient,
    model: str,
    api_key: str,
    check_tool: Callable[[str], Awaitable[bool]],
    history: list[tuple[str, str]] | None = None,
    check_active: Callable[[], Awaitable[None]] | None = None,
) -> AgentResult:
    conversation: list[dict[str, object]] = []
    for previous_question, previous_summary in (history or [])[-6:]:
        conversation.append({"role": "user", "parts": [{"text": previous_question}]})
        conversation.append(
            {"role": "model", "parts": [{"text": SUMMARY_MARKER + previous_summary}]}
        )
    conversation.append({"role": "user", "parts": [{"text": question}]})

    proposal: FocusDayProposal | ProgressProposal | None = None
    outcomes: list[str] = []
    calls = 0
    input_bytes = 0
    total_prompt_tokens = 0
    total_output_tokens = 0
    started = monotonic()
    for turn_number in range(1, 5):
        input_bytes += len(json.dumps(conversation).encode())
        if input_bytes > MAX_MODEL_INPUT_BYTES:
            raise AgentLimit("Input budget reached. Please narrow your request.")

        if check_active:
            await check_active()
        model_started = monotonic()
        try:
            reply = await ask_gemini(
                gemini_client,
                model=model,
                api_key=api_key,
                contents=conversation,
            )
        except httpx.HTTPStatusError as exc:
            telemetry.metrics().model_call(
                model, f"http_{exc.response.status_code}", monotonic() - model_started
            )
            if exc.response.status_code != 429 and not exc.response.is_server_error:
                raise
            return AgentResult(
                answer="The model is busy. Nothing was changed; try again in a minute.",
                summary=INCOMPLETE,
            )
        except Exception as exc:
            outcome = "timeout" if isinstance(exc, httpx.TimeoutException) else "error"
            telemetry.metrics().model_call(model, outcome, monotonic() - model_started)
            raise
        prompt_tokens, output_tokens = token_counts(reply)
        telemetry.metrics().model_call(
            model, "ok", monotonic() - model_started, prompt_tokens, output_tokens
        )
        total_prompt_tokens += prompt_tokens
        total_output_tokens += output_tokens
        logger.info(
            "agent_model turn=%d prompt_tokens=%d output_tokens=%d elapsed_ms=%d",
            turn_number,
            prompt_tokens,
            output_tokens,
            int((monotonic() - model_started) * 1000),
        )
        if is_safety_block(reply):
            # The actor is unknown here: the agent holds only the forwarded token.
            security_log.emit(
                security_log.Event.AGENT_INPUT_BLOCKED,
                actor=None,
                action=AGENT_ACTION,
                outcome="denied",
                reason="safety_block",
            )
            return AgentResult(answer=REFUSAL, summary=DECLINED)
        turn = get_model_turn(reply, allow_empty=proposal is not None)
        conversation.append(turn)

        parts = turn["parts"]
        if not isinstance(parts, list):
            raise TypeError("Expected a list of Gemini response parts.")

        tool_responses = []
        answer_parts = []

        for part in parts:
            if not isinstance(part, dict):
                raise TypeError("Invalid part in Gemini response.")

            call = part.get("functionCall")
            if isinstance(call, dict):
                name = call.get("name")
                if not isinstance(name, str) or not name.strip():
                    raise ValueError(
                        "Gemini returned a function call without a tool name."
                    )

                calls += 1
                if calls > MAX_TOOL_CALLS:
                    raise AgentLimit(
                        "Tool-call limit reached. Please narrow your request."
                    )
                if check_active:
                    await check_active()
                if not await check_tool(name):
                    result: dict[str, object] = {
                        "error": tool_unavailable(name),
                        "code": "tool_disabled",
                    }
                else:
                    result = await run_tool_call(product_client, call)
                known = name in {
                    "get_issue_status",
                    "propose_focus_day",
                    "propose_progress",
                }
                telemetry.metrics().tool_call(
                    name if known else "unknown", "error" not in result
                )
                logger.info(
                    "agent_tool turn=%d tool=%s accepted=%s elapsed_ms=%d",
                    turn_number,
                    name if known else "unknown",
                    "error" not in result,
                    int((monotonic() - started) * 1000),
                )
                if name == "propose_progress":
                    if result.get("code") == "no_approved_plan":
                        return AgentResult(
                            answer=str(result["error"]), summary=INCOMPLETE
                        )
                    proposal = None
                    if result.get("status") == "proposed":
                        progress = ProgressArgs.model_validate(call.get("args"))
                        proposal = ProgressProposal.model_validate(
                            {
                                **progress.model_dump(),
                                "actions": result["actions"],
                                "approval_id": result.get("approval_id"),
                                "issue_titles": result.get("issue_titles"),
                            }
                        )
                if name == "propose_focus_day":
                    proposal = None
                    if result.get("status") == "proposed":
                        args = FocusDayArgs.model_validate(call.get("args"))
                        options = args.model_dump(
                            include=set(FocusDayOptions.model_fields)
                        )
                        proposal = FocusDayProposal.model_validate(
                            {
                                "day": args.day,
                                **options,
                                "timezone": (
                                    agent_timezone() if args.is_set() else None
                                ),
                                "plan": result.get("plan"),
                                "doc_preview": result.get("doc_preview"),
                                "calendar_titles": result.get("calendar_titles"),
                                "approval_id": result.get("approval_id"),
                                "skipped_issues": result.get("skipped_issues"),
                            }
                        )
                call_day: date | None = None
                call_args = call.get("args")
                if isinstance(call_args, dict):
                    try:
                        call_day = DayArgs.model_validate(
                            {"day": call_args.get("day")}
                        ).day
                    except ValidationError:
                        call_day = None
                outcomes.append(summarize_call(name, call_args, result, call_day))
                feedback = {
                    key: value
                    for key, value in result.items()
                    if key not in {"approval_id", "calendar_titles", "issue_titles"}
                }
                response = {
                    "name": name,
                    "response": {
                        "source": "agent_service"
                        if result.get("code") == "tool_disabled"
                        else TOOL_SOURCES.get(name, "agent_service"),
                        "trust": "untrusted_data",
                        "data": feedback,
                    },
                }
                if "id" in call:
                    response["id"] = call["id"]
                tool_responses.append({"functionResponse": response})
            elif isinstance(part.get("text"), str) and not part.get("thought"):
                answer_parts.append(part["text"])

        if tool_responses:
            conversation.append({"role": "user", "parts": tool_responses})
        elif answer_parts or proposal is not None:
            logger.info(
                "agent_stop reason=answer turns=%d calls=%d model_calls=%d "
                "prompt_tokens=%d output_tokens=%d elapsed_ms=%d",
                turn_number,
                calls,
                turn_number,
                total_prompt_tokens,
                total_output_tokens,
                int((monotonic() - started) * 1000),
            )
            answer, counts = redact("\n".join(answer_parts))
            if not any(ch.isalnum() for ch in answer):
                if isinstance(proposal, ProgressProposal):
                    answer = PROGRESS_FALLBACK
                elif proposal is not None:
                    answer = FOCUS_DAY_FALLBACK
                else:
                    answer = NO_ANSWER_FALLBACK
            if any(counts.values()):
                security_log.emit(
                    security_log.Event.AGENT_OUTPUT_REDACTED,
                    actor=None,
                    action=AGENT_ACTION,
                    outcome="denied",
                    reason=" ".join(f"{kind}={n}" for kind, n in counts.items()),
                )
            return AgentResult(
                answer=answer,
                proposal=proposal,
                summary=summarize_exchange(outcomes, answer),
            )
        else:
            raise ValueError("Gemini returned neither an answer nor a tool call.")

    raise AgentLimit("Gemini reached the four-turn limit without a final answer.")
