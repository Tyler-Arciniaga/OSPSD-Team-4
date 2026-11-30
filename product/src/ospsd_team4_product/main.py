"""The product service's HTTP app.

`/healthz` and `/readyz` follow the HW2 service (docs/api.md#health-checks):
liveness checks nothing, readiness reports that startup configuration was
validated and which commit is running.

`POST /v1/focus-day` runs the focus-day operation (orchestrator.py): without
`confirm` it proposes a plan, with `confirm: true` it books the approved
one. `GET /v1/issue-status` runs the issue-status one (issue_status.py).
Their error bodies, including those for a malformed request, are described in
product/docs/ERRORS.md.

Sign-in (`/auth/*`) and `GET /v1/me` are in auth/routes.py.
"""

import json
import logging
import os
import re
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from issue_tracker_contract.errors import (
    ErrorBody,
    ErrorCode,
    ErrorDetail,
    ErrorResponse,
)
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from ospsd_team4_product import access_log
from ospsd_team4_product.adapters.calendar import CalendarAdapter
from ospsd_team4_product.adapters.storage import StorageAdapter
from ospsd_team4_product.adapters.tracker import TrackerAdapter
from ospsd_team4_product.auth.clerk import ClerkClient, new_http_client
from ospsd_team4_product.auth.config import load_auth_config
from ospsd_team4_product.auth.dependencies import (
    store_unavailable_response,
    unauthenticated_response,
)
from ospsd_team4_product.auth.routes import router as auth_router
from ospsd_team4_product.auth.service import AuthService, Unauthenticated
from ospsd_team4_product.config import ConfigError, load_config
from ospsd_team4_product.errors import StepError
from ospsd_team4_product.factories import (
    build_auth_store,
    build_providers,
    build_store,
)
from ospsd_team4_product.issue_status import IssueStatus, invalid_query
from ospsd_team4_product.models import (
    FocusDayErrorBody,
    FocusDayErrorResponse,
    FocusDayProposal,
    FocusDayRequest,
    FocusDayResponse,
    IssueStatusErrorResponse,
    IssueStatusQuery,
    IssueStatusResponse,
    ProgressErrorResponse,
    ProgressProposal,
    ProgressRequest,
    ProgressResponse,
)
from ospsd_team4_product.orchestrator import FocusDay, Outcome, rejected_request
from ospsd_team4_product.progress import (
    Progress,
    ProgressOutcome,
    progress_failure,
)
from ospsd_team4_product.store import StoreError

logger = logging.getLogger("ospsd_team4_product")

# Installed at import, which uvicorn does after configuring its loggers, so
# no access-log line is ever written with a query string (codes, state,
# issue titles). See access_log.py.
access_log.install()

# A Git commit ID, full or abbreviated. Anything else is reported as unknown,
# so a misconfigured variable can never echo arbitrary text.
COMMIT_PATTERN = r"[0-9a-f]{7,40}"

ISSUE_STATUS_PATH = "/v1/issue-status"
PROGRESS_PATH = "/v1/progress"
AUTH_PATH_PREFIX = "/auth/"


class LivenessResponse(BaseModel):
    status: Literal["ok"]


class ReadinessResponse(BaseModel):
    status: Literal["ready"]
    checks: dict[str, Literal["ok"]]
    commit: str


def deployed_commit(environ: Mapping[str, str] = os.environ) -> str:
    """Return the commit this process was built from, or "unknown".

    RENDER_GIT_COMMIT takes precedence over GIT_SHA (the image's build
    argument), as in the HW2 service.
    """
    for name in ("RENDER_GIT_COMMIT", "GIT_SHA"):
        value = environ.get(name, "")
        if re.fullmatch(COMMIT_PATTERN, value):
            return value
    return "unknown"


def utc_now() -> datetime:
    return datetime.now(UTC)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Validate configuration, build the providers and connect to the state
    store before serving. The store is closed on shutdown.

    A failure stops startup, naming the variable concerned.
    """
    try:
        config = load_config()
        auth_config = load_auth_config()
        providers = build_providers(config)
        store = build_store(config)
    except ConfigError as exc:
        logger.critical(
            json.dumps({"event": "startup_config_invalid", "message": str(exc)})
        )
        raise
    app.state.providers = providers
    app.state.store = store
    clerk_http = new_http_client()
    # Its `clerk.http` may be replaced after startup, like the clock.
    app.state.auth = AuthService(
        store=build_auth_store(config, store),
        clerk=ClerkClient(auth_config, clerk_http),
    )
    # Read on every request, so it can be replaced after startup.
    app.state.clock = utc_now
    tracker = TrackerAdapter(providers.tracker)
    app.state.focus_day = FocusDay(
        tracker=tracker,
        calendar=CalendarAdapter(providers.calendar),
        storage=StorageAdapter(providers.storage),
        store=store,
        config=config,
    )
    app.state.issue_status = IssueStatus(tracker=tracker, store=store, config=config)

    app.state.progress = Progress(
        tracker=tracker,
        calendar=CalendarAdapter(providers.calendar),
        store=store,
    )

    try:
        yield
    finally:
        clerk_http.close()
        store.close()


app = FastAPI(title="OSPSD Team 4 Product Service", lifespan=lifespan)
app.include_router(auth_router)
app.add_exception_handler(Unauthenticated, unauthenticated_response)
# The operations turn their own store failures into step errors; this
# catches the rest (sign-in, current_user) so an outage is not logged as a bug.
app.add_exception_handler(StoreError, store_unavailable_response)


@app.get("/healthz", response_model=LivenessResponse)
def healthz() -> LivenessResponse:
    """Liveness: the process is up and serving HTTP. Checks nothing else."""
    return LivenessResponse(status="ok")


@app.get("/readyz", response_model=ReadinessResponse)
def readyz() -> ReadinessResponse:
    """Readiness: startup only completes once configuration is validated.

    Providers are built but not contacted, so a partner outage never makes
    the platform restart the service.
    """
    return ReadinessResponse(
        status="ready", checks={"config": "ok"}, commit=deployed_commit()
    )


def _log_failure(outcome: Outcome) -> None:
    """One JSON line per failed request: codes and flags, never messages."""
    body = outcome.body
    if not isinstance(body, FocusDayErrorResponse):
        return
    logger.warning(
        json.dumps(
            {
                "event": "focus_day_failed",
                "status": body.status,
                "http_status": outcome.status_code,
                "step": body.failed_step,
                "code": body.error.code.value,
                "retryable": body.error.retryable,
                "may_have_applied": body.error.may_have_applied,
                "created_events": len(body.created),
                "cause": outcome.cause,
            }
        )
    )


_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    status: {"model": FocusDayErrorResponse}
    for status in (403, 404, 412, 422, 500, 502, 503)
}


@app.post(
    "/v1/focus-day",
    response_model=FocusDayProposal | FocusDayResponse,
    responses=_ERROR_RESPONSES,
)
def focus_day(body: FocusDayRequest, request: Request) -> JSONResponse:
    """Propose a day of focus blocks, or, with `confirm: true` and the
    approved plan, book them, write the standup doc, and save the plan."""
    operation: FocusDay = request.app.state.focus_day
    outcome = operation.run(body)
    _log_failure(outcome)
    return JSONResponse(
        status_code=outcome.status_code, content=outcome.body.model_dump(mode="json")
    )


def _progress_response(outcome: ProgressOutcome) -> JSONResponse:
    """Return the progress response and log failures without provider text."""
    body = outcome.body

    if isinstance(body, ProgressErrorResponse):
        logger.warning(
            json.dumps(
                {
                    "event": "progress_failed",
                    "status": body.status,
                    "http_status": outcome.status_code,
                    "step": body.failed_step,
                    "code": body.error.code.value,
                    "retryable": body.error.retryable,
                    "may_have_applied": body.error.may_have_applied,
                }
            )
        )

    return JSONResponse(
        status_code=outcome.status_code,
        content=body.model_dump(mode="json"),
    )


@app.post(
    PROGRESS_PATH,
    response_model=ProgressProposal | ProgressResponse,
    responses={
        status: {"model": ProgressErrorResponse}
        for status in (403, 404, 412, 422, 500, 502, 503)
    },
)
def report_progress(body: ProgressRequest, request: Request) -> JSONResponse:
    """Propose or apply an approved progress report."""
    operation: Progress = request.app.state.progress
    outcome = operation.run(body, now=request.app.state.clock())
    return _progress_response(outcome)


def _issue_status_failure(exc: StepError) -> JSONResponse:
    """The error body, after logging one JSON line: never messages."""
    logger.warning(
        json.dumps(
            {
                "event": "issue_status_failed",
                "status": "failed",
                "http_status": exc.status,
                "step": exc.step,
                "code": exc.code.value,
                "retryable": exc.retryable,
                "may_have_applied": exc.may_have_applied,
                "cause": exc.cause,
            }
        )
    )
    body = IssueStatusErrorResponse(
        status="failed",
        failed_step=exc.step,
        error=FocusDayErrorBody(
            code=exc.code,
            message=exc.message,
            details=exc.details,
            step=exc.step,
            retryable=exc.retryable,
            may_have_applied=exc.may_have_applied,
        ),
    )
    return JSONResponse(status_code=exc.status, content=body.model_dump(mode="json"))


@app.get(
    ISSUE_STATUS_PATH,
    response_model=IssueStatusResponse,
    responses={
        status: {"model": IssueStatusErrorResponse}
        for status in (403, 404, 422, 500, 502, 503)
    },
)
def issue_status(
    query: Annotated[IssueStatusQuery, Query()], request: Request
) -> JSONResponse:
    """Find an issue and report on it from its owner's approved plan."""
    operation: IssueStatus = request.app.state.issue_status
    try:
        body = operation.run(query, now=request.app.state.clock())
    except StepError as exc:
        return _issue_status_failure(exc)
    return JSONResponse(content=body.model_dump(mode="json"))


def _field(location: tuple[int | str, ...]) -> str:
    """("body", "busy", 0, "start") -> "busy[0].start"."""
    name = ""
    for part in location[1:]:
        name += f"[{part}]" if isinstance(part, int) else f".{part}" if name else part
    return name or "body"


@app.exception_handler(RequestValidationError)
def handle_validation_error(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """A malformed body fails the `validate` step (`find_issue` for
    issue-status) before any provider call."""
    details = [
        ErrorDetail(field=_field(tuple(error["loc"])), message=error["msg"])
        for error in exc.errors()
    ]
    if request.url.path == ISSUE_STATUS_PATH:
        return _issue_status_failure(invalid_query(details))

    if request.url.path == PROGRESS_PATH:
        return _progress_response(
            progress_failure(
                StepError(
                    "validate",
                    ErrorCode.INVALID_INPUT,
                    "The request is invalid",
                    details=details,
                    cause="invalid_input",
                )
            )
        )

    if request.url.path.startswith(AUTH_PATH_PREFIX):
        return _plain_error(422, ErrorCode.INVALID_INPUT, "Request body is not valid")

    outcome = rejected_request(details)
    _log_failure(outcome)
    return JSONResponse(
        status_code=outcome.status_code, content=outcome.body.model_dump(mode="json")
    )


def _plain_error(status: int, code: ErrorCode, message: str) -> JSONResponse:
    body = ErrorResponse(error=ErrorBody(code=code, message=message))
    return JSONResponse(
        status_code=status, content=body.model_dump(mode="json", exclude_none=True)
    )


@app.exception_handler(StarletteHTTPException)
def handle_http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    """Unknown paths and wrong methods, in the HW1 error shape."""
    if exc.status_code == 404:
        return _plain_error(404, ErrorCode.NOT_FOUND, "Resource not found")
    return _plain_error(
        exc.status_code, ErrorCode.INVALID_INPUT, "Request not supported"
    )


@app.exception_handler(Exception)
def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    """A bug: hide it from the caller, log its trace."""
    logger.error(
        json.dumps({"event": "unexpected_error", "cause": type(exc).__name__}),
        exc_info=exc,
    )
    return _plain_error(500, ErrorCode.INTERNAL_ERROR, "Internal server error")
