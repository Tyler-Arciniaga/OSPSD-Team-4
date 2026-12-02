from loadtest.summarize import group, table


def test_operations_are_grouped_by_kind() -> None:
    assert group("GET /v1/me") == "api"
    assert group("agent task (lookup)") == "agent"
    assert group("429 agent_busy: agent task (lookup)") == "429"
    assert group("check: confirm with an unknown approval") == "check"


def test_table_gives_exact_nearest_rank_percentiles() -> None:
    rows = [{"name": "GET /v1/me", "ms": str(ms), "error": ""} for ms in range(1, 101)]
    rows.append({"name": "GET /v1/me", "ms": "500", "error": "1"})
    lines = table(rows, "**API requests**")
    assert "| `GET /v1/me` | 101 | 1 | 51 | 96 | 100 |" in lines
