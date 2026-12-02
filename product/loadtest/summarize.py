"""Summarize a Locust request log (LOCUST_REQUEST_LOG) per stage and operation.

    uv run python -m loadtest.summarize loadtest/.results/requests.csv

Prints Markdown tables: count, failures and p50/p95/p99 in milliseconds
(exact nearest-rank percentiles) for each operation, grouped as API requests,
agent tasks, 429 rejections and Section 9 checks.
"""

import csv
import sys
from collections import defaultdict
from pathlib import Path

from scripts.agent_usage import percentile

STAGES = ("declared", "burst", "after")


def group(name: str) -> str:
    if name.startswith("429 "):
        return "429"
    if name.startswith(("check:", "BREACH")):
        return "check"
    return "agent" if name.startswith("agent task") else "api"


def table(rows: list[dict[str, str]], title: str) -> list[str]:
    by_name: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        by_name[row["name"]].append(row)
    lines = [
        f"{title}",
        "",
        "| Operation | Count | Failures | p50 (ms) | p95 (ms) | p99 (ms) |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, items in sorted(by_name.items()):
        times = [float(item["ms"]) for item in items]
        failures = sum(1 for item in items if item["error"])
        lines.append(
            f"| `{name}` | {len(items)} | {failures} | {percentile(times, 50):.0f} "
            f"| {percentile(times, 95):.0f} | {percentile(times, 99):.0f} |"
        )
    pooled = [float(item["ms"]) for item in rows]
    if len(by_name) > 1 and pooled:
        lines.append(
            f"| **all** | {len(rows)} | {sum(1 for r in rows if r['error'])} "
            f"| {percentile(pooled, 50):.0f} | {percentile(pooled, 95):.0f} "
            f"| {percentile(pooled, 99):.0f} |"
        )
    return lines + [""]


def main() -> None:
    with Path(sys.argv[1]).open(newline="") as handle:
        rows = list(csv.DictReader(handle))
    for stage in STAGES:
        staged = [row for row in rows if row["stage"] == stage]
        if not staged:
            continue
        print(f"### Stage: {stage} ({len(staged)} requests)\n")
        for kind, title in (
            ("api", "API requests"),
            ("agent", "Agent tasks"),
            ("429", "429 rejections (not failures)"),
            ("check", "Section 9 checks"),
        ):
            part = [row for row in staged if group(row["name"]) == kind]
            if part:
                print("\n".join(table(part, f"**{title}**")))


if __name__ == "__main__":
    main()
