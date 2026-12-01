"""The Status screen's text box, turned into `GET /v1/issue-status` parameters.

This is a placeholder. The Level 3 agent's plain-language box replaces it:
the agent will choose the workflow and build the query, and the result view
(`status_view.py`) stays as it is. Keep the rule here trivial and in one
place, so replacing it touches nothing else.

The one rule: text starting with `id:` is an issue ID, anything else is a
title (the API matches titles by substring, ignoring case).
"""

from dataclasses import dataclass

from focus_day_tui.form import ISO_DAY, parse_day

ID_PREFIX = "id:"

EMPTY_QUERY = "Type an issue title, or id:<issue id>."
EMPTY_ID = "Give an issue ID after id:"
DAY_FORMAT = "Use YYYY-MM-DD, for example 2026-11-20"
NOT_A_DAY = "Not a real date"

# Problems by field: `query` (the text box) or `day`.
FieldProblems = dict[str, str]


@dataclass(frozen=True)
class StatusQuery:
    issue_id: str | None = None
    title: str | None = None
    day: str | None = None

    def describe(self) -> str:
        """What the loading line says is being looked up."""
        return f"issue {self.issue_id}" if self.issue_id else f'"{self.title}"'


def parse_status_query(text: str, day: str = "") -> StatusQuery | FieldProblems:
    """The query to send, or the problems to show next to each field."""
    problems: FieldProblems = {}
    text = text.strip()
    issue_id = title = None
    if text.lower().startswith(ID_PREFIX):
        issue_id = text[len(ID_PREFIX) :].strip()
        if not issue_id:
            problems["query"] = EMPTY_ID
    elif text:
        title = text
    else:
        problems["query"] = EMPTY_QUERY

    day = day.strip()
    if day and not ISO_DAY.match(day):
        problems["day"] = DAY_FORMAT
    elif day and parse_day(day) is None:
        problems["day"] = NOT_A_DAY

    if problems:
        return problems
    return StatusQuery(issue_id=issue_id or None, title=title, day=day or None)
