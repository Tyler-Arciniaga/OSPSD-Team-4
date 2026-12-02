"""A stand-in for Gemini's generateContent, for load tests.

    uvicorn loadtest.fake_gemini:app

It answers the first model call of a task with one tool call chosen from the
question, and the second call (after a tool result) with a short text. Token
counts use the means measured in docs/LAUNCH.md (10.2), so the agent's token
logging works. Settings, all environment variables:

- FAKE_GEMINI_LATENCY_MS: base latency per call, default 900 (measured p50).
- FAKE_GEMINI_FAULT: none (default), 429, 500 or slow. `slow` sleeps past the
  agent's 30 s timeout.
- FAKE_GEMINI_FAULT_RATE: the share of calls (0 to 1) that hit the fault.

The question may name an issue ID (`lt01-2`) and a day (`2026-12-14`); they
are copied into the tool call.
"""

import asyncio
import os
import random
import re
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

app = FastAPI(title="Fake Gemini")

PROMPT_TOKENS = 650
OUTPUT_TOKENS = 40
JITTER = 0.2
SLOW_SECONDS = 35.0
DEFAULT_DAY = "2026-12-14"
DEFAULT_ISSUE = "demo-1"
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
ISSUE = re.compile(r"[A-Za-z][\w]*-\d+")


def _text_of(content: dict[str, Any]) -> str:
    return " ".join(part["text"] for part in content.get("parts", []) if "text" in part)


def _question(contents: list[dict[str, Any]]) -> str:
    for content in reversed(contents):
        if content.get("role") == "user" and _text_of(content):
            return _text_of(content)
    return ""


def _tool_call(question: str) -> dict[str, Any]:
    lowered = question.lower()
    day_match = DAY.search(question)
    issue_match = ISSUE.search(question)
    day = day_match.group() if day_match else DEFAULT_DAY
    issue = issue_match.group() if issue_match else DEFAULT_ISSUE
    if "plan" in lowered or "focus" in lowered:
        return {"name": "propose_focus_day", "args": {"day": day}}
    if "progress" in lowered or "done" in lowered or "left" in lowered:
        return {
            "name": "propose_progress",
            "args": {
                "day": day,
                "reports": [{"issue_id": issue, "remaining_percent": 25}],
            },
        }
    return {"name": "get_issue_status", "args": {"issue_id": issue}}


def _reply(part: dict[str, Any]) -> dict[str, Any]:
    return {
        "candidates": [
            {"content": {"role": "model", "parts": [part]}, "finishReason": "STOP"}
        ],
        "usageMetadata": {
            "promptTokenCount": PROMPT_TOKENS,
            "candidatesTokenCount": OUTPUT_TOKENS,
            "totalTokenCount": PROMPT_TOKENS + OUTPUT_TOKENS,
        },
    }


@app.get("/healthz")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/v1beta/models/{model}:generateContent")
async def generate_content(model: str, request: Request) -> JSONResponse:
    body = await request.json()
    contents: list[dict[str, Any]] = body.get("contents", [])

    latency = float(os.getenv("FAKE_GEMINI_LATENCY_MS", "900")) / 1000
    await asyncio.sleep(latency * random.uniform(1 - JITTER, 1 + JITTER))

    fault = os.getenv("FAKE_GEMINI_FAULT", "none")
    rate = float(os.getenv("FAKE_GEMINI_FAULT_RATE", "1"))
    if fault != "none" and random.random() < rate:
        if fault == "slow":
            await asyncio.sleep(SLOW_SECONDS)
        elif fault in ("429", "500"):
            return JSONResponse(
                {"error": {"code": int(fault), "message": "Injected fault."}},
                status_code=int(fault),
            )

    last = contents[-1] if contents else {}
    if any("functionResponse" in part for part in last.get("parts", [])):
        return JSONResponse(_reply({"text": "Here is what I found."}))
    return JSONResponse(_reply({"functionCall": _tool_call(_question(contents))}))
