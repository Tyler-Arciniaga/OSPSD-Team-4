"""Gemini integration for the planning agent."""

import httpx

ISSUE_STATUS_TOOL = {
    "name": "get_issue_status",
    "description": (
        "Look up an issue in the user's approved plan to see whether "
        "and when it is scheduled. Provide exactly one of issue_id or title."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "issue_id": {
                "type": "string",
                "description": "The issue ID, if known.",
            },
            "title": {
                "type": "string",
                "description": "The issue title to search for.",
            },
            "day": {
                "type": "string",
                "description": "Optional day to check, in YYYY-MM-DD format.",
            },
        },
    },
}


async def ask_gemini(
    client: httpx.AsyncClient,
    *,
    model: str,
    api_key: str,
    contents: list[dict[str, object]],
) -> dict[str, object]:
    """Send one conversation turn to Gemini and return its response."""
    response = await client.post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        headers={"x-goog-api-key": api_key},
        json={
            "contents": contents,
            "tools": [{"functionDeclarations": [ISSUE_STATUS_TOOL]}],
        },
        timeout=30.0,
    )
    response.raise_for_status()

    result = response.json()
    if not isinstance(result, dict):
        raise TypeError("Expected a JSON object from Gemini.")
    return result
