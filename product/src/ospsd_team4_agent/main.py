"""HTTP entry point for the agent service."""

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ospsd_team4_agent import conversation
from ospsd_team4_agent.controls import read_controls, tool_unavailable
from ospsd_team4_agent.service import (
    TOOL_SOURCES,
    AgentLimit,
    AgentResult,
    FocusDayArgs,
    FocusDayProposal,
    ProgressArgs,
    ProgressProposal,
    run_agent,
)
from ospsd_team4_agent.summary import DECLINED, INCOMPLETE
from ospsd_team4_agent.tools import FocusDayOptions, focus_day_request
from ospsd_team4_product import telemetry
from ospsd_team4_product.errors import AGENT_CONTROLS_UNAVAILABLE, AGENT_DISABLED
from ospsd_team4_product.models import PlanModel, ProgressAction

logger = logging.getLogger("ospsd_team4_agent")
# Uvicorn configures only its own loggers: without a handler the agent's
# `agent_*` lines (INFO) are dropped. Only this package, so no HTTP client logs.
logger.setLevel(logging.INFO)
logger.addHandler(logging.StreamHandler())

app = FastAPI(title="OSPSD Team 4 Agent")
telemetry.configure("focus-day-agent")
app.add_middleware(telemetry.RequestMetricsMiddleware)

PARTIAL = "Partially applied."


def run_failure(exc: BaseException) -> str:
    """The `outcome` label of an agent run that raised."""
    if isinstance(exc, AgentBusy):
        return "busy"
    if isinstance(exc, HTTPException):
        return "conflict" if exc.status_code == 409 else f"http_{exc.status_code}"
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"upstream_{exc.response.status_code}"
    if isinstance(exc, httpx.HTTPError):
        return "upstream_error"
    return "error"


DEFAULT_MAX_CONCURRENT_RUNS = 3
# One task takes about 2 s at the 95th percentile (docs/LAUNCH.md, 10.2), so a
# slot is usually free again within a few seconds.
BUSY_RETRY_SECONDS = 5


def max_concurrent_runs() -> int:
    """AGENT_MAX_CONCURRENT_RUNS, at least 1 (default 3, per instance)."""
    value = int(os.getenv("AGENT_MAX_CONCURRENT_RUNS", DEFAULT_MAX_CONCURRENT_RUNS))
    if value < 1:
        raise ValueError("AGENT_MAX_CONCURRENT_RUNS must be at least 1.")
    return value


run_slots = asyncio.Semaphore(max_concurrent_runs())


class AgentBusy(Exception):
    """Every run slot is taken."""


@asynccontextmanager
async def run_slot() -> AsyncIterator[None]:
    """Hold one run slot, or raise `AgentBusy` at once when none is free."""
    if run_slots.locked():
        logger.info("agent_busy max=%d", max_concurrent_runs())
        raise AgentBusy
    async with run_slots:
        yield


@app.exception_handler(AgentBusy)
async def agent_busy(request: Request, exc: AgentBusy) -> JSONResponse:
    message = f"The planner is busy; nothing was changed. Try again in {BUSY_RETRY_SECONDS} s."
    return JSONResponse(
        {"error": {"code": "agent_busy", "message": message}, "detail": message},
        status_code=429,
        headers={"Retry-After-Sec": str(BUSY_RETRY_SECONDS)},
    )


@app.get("/healthz")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
def ready() -> dict[str, str]:
    settings = ("GEMINI_API_KEY", "GEMINI_MODEL", "PRODUCT_API_URL")
    if not all(os.getenv(name) for name in settings):
        raise HTTPException(503, "Agent configuration is incomplete.")
    return {"status": "ready", "commit": os.getenv("GIT_SHA", "unknown")}


class AgentRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)


class FocusDayConfirmation(FocusDayArgs):
    approved_plan: PlanModel
    timezone: str | None = None


class ProgressConfirmation(ProgressArgs):
    actions: list[ProgressAction]


def product_client(request: Request) -> httpx.AsyncClient:
    authorization = request.headers.get("Authorization", "")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(401, "Sign in to use the agent.")
    url = os.getenv("PRODUCT_API_URL")
    if not url:
        raise HTTPException(503, "Product API URL is missing.")
    return httpx.AsyncClient(base_url=url, headers={"Authorization": authorization})


@asynccontextmanager
async def controlled_product(request: Request) -> AsyncIterator[httpx.AsyncClient]:
    async with product_client(request) as product:
        await read_controls(product)
        yield product


@app.exception_handler(httpx.HTTPError)
async def upstream_failure(request: Request, exc: httpx.HTTPError) -> JSONResponse:
    status = 502
    if isinstance(exc, httpx.TimeoutException):
        status = 504
    elif isinstance(exc, httpx.HTTPStatusError) and exc.response.is_client_error:
        status = exc.response.status_code
    elif (
        isinstance(exc, httpx.HTTPStatusError)
        and exc.request.url.path == "/v1/agent-context"
        and exc.response.status_code == 503
    ):
        try:
            body = exc.response.json()
        except ValueError:
            body = None
        error = body.get("error") if isinstance(body, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        if code == "agent_disabled":
            return JSONResponse({"detail": AGENT_DISABLED}, status_code=503)
        if code == "agent_controls_unavailable":
            return JSONResponse({"detail": AGENT_CONTROLS_UNAVAILABLE}, status_code=503)
    return JSONResponse(
        {"detail": "The upstream request did not complete successfully."},
        status_code=status,
    )


@app.post("/v1/agent/messages", response_model_exclude_none=True)
async def send_message(body: AgentRequest, request: Request) -> AgentResult:
    with telemetry.metrics().agent_run("message", run_failure) as run:
        async with (
            product_client(request) as product,
            run_slot(),
            httpx.AsyncClient() as gemini,
        ):
            await read_controls(product)
            api_key = os.getenv("GEMINI_API_KEY")
            model = os.getenv("GEMINI_MODEL")
            if not api_key or not model:
                raise HTTPException(503, "Agent configuration is incomplete.")
            state = await conversation.load(product)
            if state.document.phase == "executing":
                raise HTTPException(
                    409, "Check the execution outcome before starting another task."
                )
            state.document.phase = "thinking"
            state.document.result = None
            await conversation.save(product, state)

            async def check_active() -> None:
                if (await conversation.load(product)).revision != state.revision:
                    raise HTTPException(409, "The request was cancelled or superseded.")

            async def check_tool(name: str) -> bool:
                flags = await read_controls(product)
                return flags.get(name, name not in TOOL_SOURCES)

            try:
                result = await run_agent(
                    body.question,
                    gemini_client=gemini,
                    product_client=product,
                    check_active=check_active,
                    check_tool=check_tool,
                    model=model,
                    api_key=api_key,
                    history=[
                        (item.question, item.summary) for item in state.document.history
                    ],
                )
                run.outcome = (
                    "proposed"
                    if result.proposal is not None
                    else "declined"
                    if result.summary == DECLINED
                    else "incomplete"
                    if result.summary == INCOMPLETE
                    else "answered"
                )
            except AgentLimit as exc:
                logger.info("agent_stop reason=limit detail=%s", exc)
                result = AgentResult(answer=str(exc), summary=INCOMPLETE)
                run.outcome = "limit"
            except (ValueError, TypeError) as exc:
                run.outcome = "invalid_model_response"
                raise HTTPException(
                    502, "The agent returned an invalid response."
                ) from exc
            state.document.remember(body.question, result)
            await conversation.save(product, state)
            return result


async def trello_connected(product: httpx.AsyncClient) -> bool:
    response = await product.get("/v1/connections")
    response.raise_for_status()
    body = response.json()
    items = body.get("connections") if isinstance(body, dict) else None
    return isinstance(items, list) and any(
        isinstance(item, dict)
        and item.get("provider") == "trello"
        and item.get("status") == "connected"
        for item in items
    )


@app.get("/v1/agent/conversation", response_model_exclude_none=True)
async def resume(request: Request) -> AgentResult:
    async with controlled_product(request) as product:
        state = await conversation.load(product)
        record = state.document
        if record.phase == "review" and not await trello_connected(product):
            # Access may have changed since the preview: show no titles.
            record.result = AgentResult(
                answer="Your connections changed since this preview. "
                "Ask again for a fresh preview."
            )
            record.phase = "finished"
            await conversation.save(product, state)
    if record.phase == "executing":
        return AgentResult(
            answer="Confirmation was submitted. Check your plan before any retry."
        )
    if record.phase == "thinking":
        return AgentResult(
            answer="No proposal is ready. Ask again or cancel the pending request."
        )
    return record.result or AgentResult(answer="No pending review.")


@app.delete("/v1/agent/conversation", response_model_exclude_none=True)
async def cancel(request: Request) -> AgentResult:
    async with controlled_product(request) as product:
        state = await conversation.load(product)
        message = (
            "Review cleared. Execution was submitted and may still finish. Check affected records."
            if state.document.phase == "executing"
            else "Conversation cleared. Previously completed changes remain."
        )
        result = AgentResult(answer=message)
        state.document = conversation.Conversation(result=result)
        await conversation.save(product, state)
        return result


@app.post("/v1/agent/approvals/{approval_id}/confirm", response_model_exclude_none=True)
async def confirm_review(
    approval_id: UUID,
    body: FocusDayConfirmation | ProgressConfirmation,
    request: Request,
) -> AgentResult:
    async with controlled_product(request) as product:
        state = await conversation.load(product)
        saved = state.document.result.proposal if state.document.result else None
        if (
            state.document.phase != "review"
            or saved is None
            or saved.approval_id != approval_id
        ):
            raise HTTPException(404, "No pending approval for this session.")
        if isinstance(body, FocusDayConfirmation) and isinstance(
            saved, FocusDayProposal
        ):
            # The saved proposal is the record of what was reviewed. A client
            # that omits the options (e.g. an older TUI) confirms with them.
            body = body.model_copy(
                update={
                    name: getattr(saved, name)
                    for name in (*FocusDayOptions.model_fields, "timezone")
                    if name not in body.model_fields_set
                }
            )
        expected = saved.model_dump(
            mode="json",
            exclude={
                "approval_id",
                "doc_preview",
                "calendar_titles",
                "skipped_issues",
                "issue_titles",
            },
        )
        if "plan" in expected:
            expected["approved_plan"] = expected.pop("plan")
        if expected != body.model_dump(mode="json"):
            raise HTTPException(
                412, "The reviewed changes differ. Request a fresh preview."
            )
        tool = (
            "propose_progress"
            if isinstance(saved, ProgressProposal)
            else "propose_focus_day"
        )
        if not (await read_controls(product))[tool]:
            raise HTTPException(503, tool_unavailable(tool))
        state.document.phase = "executing"
        await conversation.save(product, state)
        try:
            if not (await read_controls(product))[tool]:
                raise HTTPException(503, tool_unavailable(tool))
        except httpx.HTTPError, HTTPException:
            # Nothing was submitted. Restore the review only if the product
            # still permits context writes and this revision still owns it.
            state.document.phase = "review"
            try:
                await conversation.save(product, state)
            except httpx.HTTPError, HTTPException:
                logger.warning("Could not restore agent review after control check")
            raise
        with telemetry.metrics().agent_run("confirm", run_failure) as run:
            try:
                result = await submit(product, approval_id, body)
            except httpx.HTTPError, HTTPException:
                state.document.result = AgentResult(
                    answer="Could not verify completion. Check the affected records before retrying."
                )
                state.document.phase = "finished"
                await conversation.save(product, state)
                raise
            run.outcome = (
                "partial" if result.answer.startswith(PARTIAL) else "completed"
            )
        state.document.result = result
        state.document.phase = "finished"
        await conversation.save(product, state)
        return result


async def submit(
    product: httpx.AsyncClient,
    approval_id: UUID,
    body: FocusDayConfirmation | ProgressConfirmation,
) -> AgentResult:
    progress = isinstance(body, ProgressConfirmation)
    path = "/v1/progress" if progress else "/v1/focus-day"
    if isinstance(body, FocusDayConfirmation):
        request = focus_day_request(
            body.day,
            FocusDayOptions.model_validate(
                body.model_dump(include=set(FocusDayOptions.model_fields))
            ),
            body.timezone,
        )
        payload = request.model_dump(mode="json", exclude_unset=True)
        payload["approved_plan"] = body.approved_plan.model_dump(mode="json")
    else:
        payload = body.model_dump(mode="json")
    payload.update(confirm=True, approval_id=str(approval_id))

    response = await product.post(path, json=payload)
    try:
        outcome = response.json()
    except ValueError:
        outcome = None
    if isinstance(outcome, dict) and outcome.get("status") == "partial":
        steps = outcome.get("steps", [])
        completed = [
            step["name"]
            for step in steps
            if isinstance(step, dict)
            and step.get("status") == "ok"
            and isinstance(step.get("name"), str)
        ]
        return AgentResult(
            answer=f"{PARTIAL} Completed steps: {', '.join(completed)}. "
            f"Failed step: {outcome.get('failed_step')}. Check affected records before retrying."
        )
    if response.is_error:
        raise HTTPException(
            status_code=response.status_code, detail="Could not confirm booking."
        )

    if response.status_code == 200:
        result = outcome
        if isinstance(result, dict) and result.get("status") == "ok":
            if progress:
                return AgentResult(answer="Your reviewed progress update was applied.")
            created = result.get("created")
            doc = result.get("doc")
            if (
                isinstance(created, dict)
                and isinstance(doc, dict)
                and isinstance(doc.get("path"), str)
            ):
                return AgentResult(
                    answer=f"Booked {len(created)} calendar blocks. Standup document: {doc['path']}"
                )
            return AgentResult(answer="Your focus day is booked.")

    raise HTTPException(status_code=502, detail="Booking outcome unknown.")
