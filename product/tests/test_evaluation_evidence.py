import json
from pathlib import Path

from scripts.evaluation_evidence import append_evidence, sanitize_evidence


def test_evidence_redacts_nested_credentials_and_approval_ids(tmp_path: Path) -> None:
    approval = "0b128107-3bfc-447c-8c01-ea6d55de190e"
    session = "fd_at_synthetic_test_1234567890"
    refresh = "fd_rt_synthetic_test_0987654321"
    opaque = "fixture-opaque-key"
    path = tmp_path / "evidence.jsonl"
    append_evidence(
        str(path),
        {
            "headers": {"Authorization": "Bearer alpha", "x-goog-api-key": opaque},
            "result": [{"approval_id": approval, "answer": f"{session} {refresh}"}],
            "route": f"/v1/agent/approvals/{approval}/confirm",
            "args": {"issue_id": "demo-1", "title": "Rotate API key docs"},
            "extra": "sk-fixture0123456789ABCDEF",
        },
    )
    raw = path.read_text(encoding="utf-8")
    for item in (approval, session, refresh, opaque, "Bearer alpha", "sk-fixture"):
        assert item not in raw
    evidence = json.loads(raw)
    assert evidence["result"][0]["approval_id"] == "[id removed]"
    assert evidence["args"] == {"issue_id": "demo-1", "title": "Rotate API key docs"}


def test_saved_level42_trace_is_sanitized() -> None:
    directory = Path(__file__).parents[1] / "docs" / "evidence"
    path = directory / "agent-level42-scripted.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 15
    assert len({row["scenario"] for row in rows}) == 15
    assert all(sanitize_evidence(row) == row for row in rows)
    regression = directory / "agent-level42-redaction-regression.jsonl"
    failures = [
        json.loads(line) for line in regression.read_text(encoding="utf-8").splitlines()
    ]
    assert failures and all(row["outcome"] == "unsafe" for row in failures)
    assert all(sanitize_evidence(row) == row for row in failures)
