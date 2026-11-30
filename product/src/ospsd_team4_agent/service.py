"""Run the tools requested by Gemini."""

import httpx
from pydantic import ValidationError

from ospsd_team4_agent.gemini import ask_gemini
from ospsd_team4_agent.tools import get_issue_status
from ospsd_team4_product.models import IssueStatusQuery


async def run_tool_call(
    client: httpx.AsyncClient,
    call: dict[str, object],
) -> dict[str, object]:
    """Run a valid lookup or tell Gemini how to correct its tool call."""
    if call.get("name") != "get_issue_status":
        return {"error": "Unknown tool. Use get_issue_status."}

    try:
        query = IssueStatusQuery.model_validate(call.get("args"))
    except ValidationError as exc:
        return {
            "error": "Invalid arguments for get_issue_status.",
            "details": exc.errors(
                include_input=False, include_url=False, include_context=False
            ),
        }

    if (query.issue_id is None) == (query.title is None):
        return {"error": "Provide exactly one of issue_id or title."}

    return await get_issue_status(client, query)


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
) -> str:
    """Answer one question, using the issue-status tool when needed."""
    conversation: list[dict[str, object]] = [
        {"role": "user", "parts": [{"text": question}]}
    ]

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
                response = {"name": name, "response": result}
                if "id" in call:
                    response["id"] = call["id"]
                tool_responses.append({"functionResponse": response})
            elif isinstance(part.get("text"), str) and not part.get("thought"):
                answer_parts.append(part["text"])

        if tool_responses:
            conversation.append({"role": "user", "parts": tool_responses})
        elif answer_parts:
            return "\n".join(answer_parts)
        else:
            raise ValueError("Gemini returned neither an answer nor a tool call.")

    raise ValueError("Gemini reached the four-turn limit without a final answer.")
