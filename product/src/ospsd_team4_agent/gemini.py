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

FOCUS_DAY_TOOL = {
    "name": "propose_focus_day",
    "description": (
        "Preview a focus schedule when the user asks to plan their day. "
        "Ask for the assignee or date if unknown. This only previews the plan."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "assignee": {"type": "string", "description": "The assignee's name."},
            "day": {"type": "string", "description": "The date in YYYY-MM-DD format."},
        },
        "required": ["assignee", "day"],
    },
}

PROGRESS_TOOL = {
    "name": "propose_progress",
    "description": (
        "Preview updates when the user reports progress on one or more issues. "
        "Convert percent done to percent remaining: 75% done means 25 remaining, "
        "and finished means 0. Ask for missing issue IDs, assignee, or date."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "assignee": {"type": "string", "description": "The assignee's name."},
            "day": {"type": "string", "description": "The date in YYYY-MM-DD format."},
            "reports": {
                "type": "array",
                "description": "One or more issue progress reports.",
                "items": {
                    "type": "object",
                    "properties": {
                        "issue_id": {"type": "string"},
                        "remaining_percent": {
                            "type": "integer",
                            "description": "Whole percent remaining, from 0 to 99.",
                        },
                    },
                    "required": ["issue_id", "remaining_percent"],
                },
            },
        },
        "required": ["assignee", "day", "reports"],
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
            "tools": [
                {
                    "functionDeclarations": [
                        ISSUE_STATUS_TOOL,
                        FOCUS_DAY_TOOL,
                        PROGRESS_TOOL,
                    ]
                }
            ],
        },
        timeout=30.0,
    )
    response.raise_for_status()

    result = response.json()
    if not isinstance(result, dict):
        raise TypeError("Expected a JSON object from Gemini.")
    return result
