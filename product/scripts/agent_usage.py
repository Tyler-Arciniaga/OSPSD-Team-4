"""Summarize model usage and latency from Level 3 agent evaluation logs."""

import argparse
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean
from typing import Any


def percentile(values: list[float], pct: float) -> float:
    """Nearest-rank percentile of a non-empty list."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(pct / 100 * len(ordered)) - 1)]


def usage_of(turn: dict[str, Any]) -> tuple[int, int]:
    """Prompt and output tokens of one turn; a missing usage counts as 0."""
    usage = turn.get("usage")
    if not isinstance(usage, dict):
        return 0, 0
    return (
        int(usage.get("promptTokenCount", 0)),
        int(usage.get("candidatesTokenCount", 0))
        + int(usage.get("thoughtsTokenCount", 0)),
    )


def summarize(rows: list[dict[str, Any]]) -> list[str]:
    """Return the report lines for the given task rows."""
    turns = [t for r in rows for t in r["turns"]]
    calls = [len(r["turns"]) for r in rows]
    prompt = [sum(usage_of(t)[0] for t in r["turns"]) for r in rows]
    output = [sum(usage_of(t)[1] for t in r["turns"]) for r in rows]
    elapsed = [float(r["elapsed_s"]) for r in rows]
    latency = [float(t["latency_s"]) for t in turns]
    paths = Counter(req["path"] for r in rows for req in r["product_requests"])
    return [
        f"tasks: {len(rows)}",
        f"successes: {sum(bool(r['success']) for r in rows)}",
        f"model calls per task: mean {mean(calls):.2f}, max {max(calls)}",
        f"input tokens per task: mean {mean(prompt):.0f}, max {max(prompt)}",
        f"output tokens per task: mean {mean(output):.0f}, max {max(output)}",
        (
            "task elapsed s: "
            f"p50 {percentile(elapsed, 50):.2f}, p95 {percentile(elapsed, 95):.2f}, "
            f"max {max(elapsed):.2f}"
        ),
        (
            f"model call latency s ({len(latency)} calls): "
            f"p50 {percentile(latency, 50):.2f}, p95 {percentile(latency, 95):.2f}"
        ),
        f"429 turns: {sum(t['status'] == 429 for t in turns)}",
        "product requests by path: "
        + (", ".join(f"{p} {n}" for p, n in sorted(paths.items())) or "none"),
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="+", type=Path, help="agent-gemini-*.jsonl files")
    args = parser.parse_args()
    rows = [
        json.loads(line)
        for path in args.logs
        for line in path.read_text().splitlines()
        if line.strip()
    ]
    print("\n".join(summarize(rows)))
    scenarios = defaultdict(list)
    for row in rows:
        scenarios[row["scenario"]].append(row)
    print("\nper scenario:")
    for name, group in sorted(scenarios.items()):
        print(f"[{name}]")
        print("\n".join("  " + line for line in summarize(group)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
