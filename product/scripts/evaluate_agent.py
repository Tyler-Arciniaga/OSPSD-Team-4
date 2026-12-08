"""Run the Level 3 evaluation against freshly seeded local provider fakes."""

import argparse
import json
import os
import subprocess
import sys
from collections import defaultdict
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
    args = parser.parse_args()
    if args.live and not os.getenv("GEMINI_API_KEY"):
        parser.error("Set GEMINI_API_KEY in the shell that runs this evaluation.")
    dest = args.output.resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("x", encoding="utf-8"):
        pass
    env = dict(
        os.environ,
        LEVEL3_EVAL_MODE="gemini" if args.live else "scripted",
        LEVEL3_RESULTS=str(dest),
        LEVEL3_SCENARIOS=",".join(args.scenario),
    )
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "tests/test_agent_scenarios.py"],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
        env=env,
    )
    rows = defaultdict(list)
    for line in dest.read_text().splitlines():
        record = json.loads(line)
        rows[record["scenario"]].append(record)
    for scenario, trials in sorted(rows.items()):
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
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
