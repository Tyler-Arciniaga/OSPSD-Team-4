"""The placeholder input rule: `id:` means an issue ID, else a title (#102)."""

import ast
from pathlib import Path

import pytest

from focus_day_tui.status_query import (
    DAY_FORMAT,
    EMPTY_ID,
    EMPTY_QUERY,
    NOT_A_DAY,
    StatusQuery,
    parse_status_query,
)

SRC = Path(__file__).parents[1] / "src" / "focus_day_tui"


@pytest.mark.parametrize(
    ("text", "day", "expected"),
    [
        ("login", "", StatusQuery(title="login")),
        ("  Login page  ", "", StatusQuery(title="Login page")),
        ("id:card-a", "", StatusQuery(issue_id="card-a")),
        ("id: card-a ", "2026-11-20", StatusQuery(issue_id="card-a", day="2026-11-20")),
        ("ID:card-a", "", StatusQuery(issue_id="card-a")),
        ("fix id: parsing", "", StatusQuery(title="fix id: parsing")),
    ],
)
def test_queries(text: str, day: str, expected: StatusQuery) -> None:
    assert parse_status_query(text, day) == expected


@pytest.mark.parametrize(
    ("text", "day", "expected"),
    [
        ("", "", {"query": EMPTY_QUERY}),
        ("   ", "", {"query": EMPTY_QUERY}),
        ("id:", "", {"query": EMPTY_ID}),
        ("id:   ", "", {"query": EMPTY_ID}),
        ("login", "20-11-2026", {"day": DAY_FORMAT}),
        ("login", "2026-02-30", {"day": NOT_A_DAY}),
        ("", "tomorrow", {"query": EMPTY_QUERY, "day": DAY_FORMAT}),
    ],
)
def test_problems(text: str, day: str, expected: dict[str, str]) -> None:
    assert parse_status_query(text, day) == expected


def test_describe() -> None:
    assert StatusQuery(title="login").describe() == '"login"'
    assert StatusQuery(issue_id="card-a").describe() == "issue card-a"


@pytest.mark.parametrize("module", ["status_query.py", "form.py"])
def test_the_rule_needs_no_textual_or_httpx(module: str) -> None:
    """status_query.py and what it imports are replaceable without the UI."""
    tree = ast.parse((SRC / module).read_text())
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    assert roots & {"textual", "httpx"} == set()
