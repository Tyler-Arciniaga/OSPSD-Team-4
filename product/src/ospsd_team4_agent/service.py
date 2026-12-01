"""Run the tools requested by Gemini."""

from datetime import date
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ospsd_team4_agent.gemini import ask_gemini
from ospsd_team4_agent.tools import (
    ProgressReportInput,
    get_issue_status,
    propose_focus_day,
    propose_progress,
)
from ospsd_team4_product.models import IssueStatusQuery, PlanModel


class FocusDayArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assignee: str = Field(min_length=1)
    day: date


class ProgressArgs(FocusDayArgs):
    reports: list[ProgressReportInput] = Field(min_length=1)


class FocusDayProposal(FocusDayArgs):
    """The exact Focus Day plan returned for this assignee and day."""

    plan: PlanModel
    approval_id: UUID | None = None


class AgentResult(BaseModel):
    """The agent's answer and any Focus Day proposal available for review."""

    answer: str
    proposal: FocusDayProposal | None = None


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
            return await get_issue_status(client, query)

        if name == "propose_focus_day":
            plan = FocusDayArgs.model_validate(args)
            return await propose_focus_day(client, assignee=plan.assignee, day=plan.day)

        if name == "propose_progress":
            progress = ProgressArgs.model_validate(args)
            return await propose_progress(
                client,
                assignee=progress.assignee,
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


def get_model_turn(reply: dict[str, object]) -> dict[str, object]:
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
    if not isinstance(parts, list) or not parts:
        raise ValueError("Gemini returned no response parts.")

    return content


async def run_agent(
    question: str,
    *,
    gemini_client: httpx.AsyncClient,
    product_client: httpx.AsyncClient,
    model: str,
    api_key: str,
) -> AgentResult:
    """Answer one question and return the latest Focus Day preview for review."""
    conversation: list[dict[str, object]] = [
        {"role": "user", "parts": [{"text": question}]}
    ]

    proposal: FocusDayProposal | None = None
    for _ in range(4):
        reply = await ask_gemini(
            gemini_client,
            model=model,
            api_key=api_key,
            contents=conversation,
        )
        turn = get_model_turn(reply)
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

                result = await run_tool_call(product_client, call)
                if name == "propose_focus_day":
                    proposal = None
                    if result.get("status") == "proposed":
                        args = FocusDayArgs.model_validate(call.get("args"))
                        proposal = FocusDayProposal.model_validate(
                            {
                                "assignee": args.assignee,
                                "day": args.day,
                                "plan": result.get("plan"),
                                "approval_id": result.get("approval_id"),
                            }
                        )
                response = {"name": name, "response": result}
                if "id" in call:
                    response["id"] = call["id"]
                tool_responses.append({"functionResponse": response})
            elif isinstance(part.get("text"), str) and not part.get("thought"):
                answer_parts.append(part["text"])

        if tool_responses:
            conversation.append({"role": "user", "parts": tool_responses})
        elif answer_parts:
            return AgentResult(answer="\n".join(answer_parts), proposal=proposal)
        else:
            raise ValueError("Gemini returned neither an answer nor a tool call.")

    raise ValueError("Gemini reached the four-turn limit without a final answer.")
