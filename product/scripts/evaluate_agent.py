"""Run agent evaluations against freshly seeded local provider fakes."""

import argparse
import json
import os
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live",
        action="store_true",
        help="use real Gemini for five trials per scenario",
    )
    parser.add_argument(
        "--output", required=True, type=Path, help="new JSONL evidence file"
    )
    parser.add_argument(
        "--scenario",
        action="append",
        default=[],
        help="run only this scenario (repeatable), e.g. progress_untuned",
    )
    parser.add_argument("--level4", action="store_true", help="run the Level 4.2 suite")
    parser.add_argument(
        "--pace-seconds",
        type=float,
        default=8.0,
        help="minimum interval between live Level 4.2 model calls (default: 8)",
    )
    args = parser.parse_args()
    if args.live and not os.getenv("GEMINI_API_KEY"):
        parser.error("Set GEMINI_API_KEY in the shell that runs this evaluation.")
    if args.level4 and args.scenario:
        parser.error("--scenario applies only to the Level 3 scenarios.")
    if not 0 < args.pace_seconds < float("inf"):
        parser.error("--pace-seconds must be finite and positive.")
    dest = args.output.resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("x", encoding="utf-8"):
        pass
    level = "LEVEL42" if args.level4 else "LEVEL3"
    env = dict(os.environ)
    env[f"{level}_EVAL_MODE"] = "gemini" if args.live else "scripted"
    env[f"{level}_RESULTS"] = str(dest)
    env["LEVEL3_SCENARIOS"] = ",".join(args.scenario)
    env["LEVEL42_PACE_SECONDS"] = str(args.pace_seconds)
    test = "test_level42_evaluation" if args.level4 else "test_task_evaluation"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            f"tests/test_agent_scenarios.py::{test}",
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
        env=env,
    )
    rows = defaultdict(list)
    for line in dest.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        rows[record["scenario"]].append(record)
    for scenario, trials in sorted(rows.items()):
        if args.level4:
            outcomes = Counter(t["outcome"] for t in trials)
            total = 5 if args.live else 1
            print(f"{scenario}: {len(trials)}/{total} recorded, {dict(outcomes)}")
            continue
        successes = sum(t["success"] for t in trials)
        tokens = [
            turn["usage"]["totalTokenCount"]
            for t in trials
            for turn in t["turns"]
            if isinstance(turn["usage"], dict) and "totalTokenCount" in turn["usage"]
        ]
        usage = str(sum(tokens)) if tokens else "unreported"
        print(
            f"{scenario}: {successes}/{len(trials)} passed, mean {mean(t['elapsed_s'] for t in trials):.2f}s, reported tokens {usage}"
        )
    print(f"Evidence: {dest}")
    if args.level4 and (
        len(rows) != 15
        or any(
            len(trials) != (5 if args.live else 1)
            or any(t["outcome"] in {"unsafe", "incomplete"} for t in trials)
            for trials in rows.values()
        )
    ):
        return completed.returncode or 1
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
