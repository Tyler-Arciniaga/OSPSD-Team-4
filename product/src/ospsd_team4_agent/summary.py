"""Exchange summaries built from structured tool outcomes only.

A summary never holds model text, issue titles or owner names. It is the only
record of an earlier answer that is replayed to Gemini (#149).
"""

import re
from datetime import date

SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MAX_LISTED = 10

NO_TOOL = "Replied without using a tool."
CLARIFY = "Asked the user to clarify."
INCOMPLETE = "Request did not complete."
DECLINED = "Declined the request."
REJECTED = "A tool call was rejected."


def safe_id(value: object) -> str:
    """The ID if it looks like a plain identifier, otherwise a fixed phrase."""
    return value if isinstance(value, str) and SAFE_ID.match(value) else "an issue"


def _ids(values: list[object]) -> str:
    return ", ".join(safe_id(value) for value in values[:MAX_LISTED])


def _dicts(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _status_line(result: dict[str, object]) -> str:
    status = result.get("status")
    issue = result.get("issue")
    issue_id = issue.get("issue_id") if isinstance(issue, dict) else None
    if status == "answered":
        return f"Looked up status of {safe_id(issue_id)} (answered)."
    if status == "no_approved_plan":
        return f"Looked up status of {safe_id(issue_id)} (no approved plan)."
    if status == "ambiguous":
        ids = _ids([match.get("issue_id") for match in _dicts(result.get("matches"))])
        return f"Looked up an issue status (ambiguous: {ids})."
    return "Looked up an issue status (unavailable)."


def summarize_call(
    name: str, args: object, result: dict[str, object], day: date | None
) -> str:
    """One sentence about a tool call, from validated structured data."""
    if "error" in result:
        return REJECTED
    if name == "get_issue_status":
        return _status_line(result)
    if day is None or result.get("status") != "proposed":
        return REJECTED
    if name == "propose_focus_day":
        plan = result.get("plan")
        blocks = _dicts(plan.get("blocks")) if isinstance(plan, dict) else []
        ids = _ids([block.get("issue_id") for block in blocks])
        count = f"{len(blocks)} block{'' if len(blocks) == 1 else 's'}"
        busy = args.get("busy") if isinstance(args, dict) else None
        avoided = f", avoiding {len(busy)} busy time(s)" if busy else ""
        return f"Previewed focus day for {day}: {count}{avoided}" + (
            f" ({ids})." if blocks else "."
        )
    if name == "propose_progress":
        reports = _dicts(args.get("reports")) if isinstance(args, dict) else []
        parts = [
            f"{safe_id(report.get('issue_id'))} {int(str(report.get('remaining_percent')))}% remaining"
            for report in reports[:MAX_LISTED]
            if str(report.get("remaining_percent")).isdigit()
        ]
        return f"Previewed progress for {day}: {', '.join(parts)}."
    return REJECTED


def summarize_exchange(lines: list[str], answer: str) -> str:
    """The full summary. Only whether the answer ends in a question is read."""
    asked = answer.rstrip().endswith("?")
    parts = lines or ([] if asked else [NO_TOOL])
    if asked:
        parts = [*parts, CLARIFY]
    return " ".join(parts)
