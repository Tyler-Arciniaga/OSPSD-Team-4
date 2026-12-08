"""The product service's HTTP app.

`/healthz` and `/readyz` follow the HW2 service (docs/api.md#health-checks):
liveness checks nothing, readiness reports that startup configuration was
validated and which commit is running.

`POST /v1/focus-day` runs the focus-day operation (orchestrator.py): without
`confirm` it proposes a plan and returns its `approval_id`, with `confirm:
true` and that id it books the approved one. Approvals belong to the user and
session that proposed them, and replays to the connections they ran with
(approvals.py, #116). `GET /v1/issue-status` runs the issue-status one (issue_status.py) and
`POST /v1/progress` the progress report (progress.py). Their error bodies,
including those for a malformed request, are described in
product/docs/ERRORS.md.

All three need a session (`current_user`), take every identity from it (a
request names no user), and use the caller's own providers,
built per request from their connections (`ConnectionService.providers_for`,
#111); nothing is built at startup. A connection the operation needs that is
missing, expired or revoked fails the first step with 409
`reconnect_required` before any provider call. Issue-status counts against
the user's `api` rate limit (`current_user`); focus-day and progress change
data, so they also count against `write` (`write_user`). A confirmed focus
day or progress report also holds the user's write lock
(`StateStore.user_write_lock`) while it runs; a second one by the same user
gets 409 `request_in_progress`.

Sign-in (`/auth/*`) and the account (`GET`, `PATCH`, `DELETE /v1/me`) are
in auth/routes.py, and the connection endpoints (`/v1/connections`) in
connections/routes.py.

Hardening (#117): request-size limits and security headers (hardening.py),
rate limits shared through the state database (ratelimit.py), the security
event log (security_log.py), and no interactive API docs unless
ENVIRONMENT=development.
"""

import json
import logging
import os
import re
import uuid
from collections.abc import AsyncIterator, Callable, Collection, Mapping
from contextlib import ExitStack, asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from issue_tracker_contract.errors import (
    ErrorBody,
    ErrorCode,
    ErrorDetail,
    ErrorResponse,
)
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from ospsd_team4_product import access_log, pages, public_pages, telemetry
from ospsd_team4_product.adapters.calendar import CalendarAdapter
from ospsd_team4_product.adapters.storage import StorageAdapter
from ospsd_team4_product.adapters.tracker import TrackerAdapter
from ospsd_team4_product.approvals import Approvals
from ospsd_team4_product.auth.account import (
    AccountService,
    FlowConnections,
    ReauthenticationRequired,
)
from ospsd_team4_product.auth.clerk import ClerkClient, new_http_client
from ospsd_team4_product.auth.config import load_auth_config
from ospsd_team4_product.auth.dependencies import (
    current_user,
    reauthentication_response,
    store_unavailable_response,
    unauthenticated_response,
    write_user,
)
from ospsd_team4_product.auth.models import CurrentUser
from ospsd_team4_product.auth.routes import router as auth_router
from ospsd_team4_product.auth.service import AuthService, Unauthenticated
from ospsd_team4_product.config import (
    ConfigError,
    check_no_shared_credentials,
    docs_enabled,
    load_config,
    load_environment,
    load_site_verification,
)
from ospsd_team4_product.connections.connector import (
    PROVIDERS,
    Provider,
    ProviderSet,
    ProviderTemporarilyUnavailable,
    ReconnectRequired,
    SettingsRequired,
    connector_paths_from_env,
    load_connectors,
    reconnect_step_error,
)
from ospsd_team4_product.connections.crypto import load_cipher
from ospsd_team4_product.connections.flow import ConnectFlow
from ospsd_team4_product.connections.routes import router as connections_router
from ospsd_team4_product.connections.service import (
    ConnectionService,
    RepositoryConnectionService,
)
from ospsd_team4_product.connections.trello_routes import router as trello_router
from ospsd_team4_product.doc import render_doc
from ospsd_team4_product.errors import (
    AGENT_CONTROLS_UNAVAILABLE,
    AGENT_DISABLED,
    Step,
    StepError,
)
from ospsd_team4_product.factories import (
    build_auth_store,
    build_connection_repository,
    build_rate_counter,
    build_store,
)
from ospsd_team4_product.hardening import RequestLimits, SecurityHeaders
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
from ospsd_team4_product.orchestrator import (
    FocusDay,
    Outcome,
    check_approval_fields,
    failed_before_start,
    invalid_request,
    rejected_request,
)
from ospsd_team4_product.planner import PlanInputError
from ospsd_team4_product.progress import (
    Progress,
    ProgressOutcome,
    progress_failure,
)
from ospsd_team4_product.progress import (
    check_approval_fields as check_progress_approval_fields,
)
from ospsd_team4_product.ratelimit import (
    RateLimited,
    RateLimiter,
    RateLimitUnavailable,
    load_rate_limits,
)
from ospsd_team4_product.security_log import RequestContextMiddleware
from ospsd_team4_product.store import StateStore, StoreError, UserBusy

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
# The browser pages: their errors are HTML, never JSON.
BROWSER_PATHS = ("/auth/start", "/auth/callback")
CONNECTIONS_PATH_PREFIX = "/v1/connections/"

RATE_LIMITED_MESSAGE = "Too many requests. Try again later."
RATE_LIMIT_UNAVAILABLE_MESSAGE = (
    "The service is temporarily unavailable. Try again later."
)

# The connections each operation needs (providers_for builds only these).
FOCUS_DAY_NEEDS: frozenset[Provider] = frozenset(
    {"trello", "google_calendar", "dropbox"}
)
ISSUE_STATUS_NEEDS: frozenset[Provider] = frozenset({"trello"})
PROGRESS_NEEDS: frozenset[Provider] = frozenset({"trello", "google_calendar"})

REFRESH_UNAVAILABLE = "{provider} is unavailable. Try again later."
CONNECTIONS_UNAVAILABLE = "Your connections could not be read. Try again later."
ME_PATH = "/v1/me"
REQUEST_IN_PROGRESS = (
    "Another request of yours that changes data is still running. Wait for it"
    " to finish, then retry."
)
LOCK_UNAVAILABLE = "Your request could not be started. Try again later."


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
    """Validate configuration, build the connectors and connect to the state
    store before serving. The store is closed on shutdown. No provider is
    built: each request builds the caller's own.

    A failure stops startup, naming the variable concerned.
    """
    try:
        load_environment()
        site_verification = load_site_verification()
        config = load_config()
        auth_config = load_auth_config()
        connectors = load_connectors(connector_paths_from_env(os.environ))
        # Importing a connector can change the environment: Team 3's Dropbox
        # package loads a `.env` file when it is imported. Check again, so a
        # `.env` that brings back a removed variable stops startup.
        check_no_shared_credentials(os.environ)
        cipher = load_cipher()
        limits = load_rate_limits()
        store = build_store(config)
    except ConfigError as exc:
        logger.critical(
            json.dumps({"event": "startup_config_invalid", "message": str(exc)})
        )
        raise
    app.state.config = config
    app.state.site_verification = site_verification
    app.state.store = store
    clerk_http = new_http_client()
    auth_store = build_auth_store(config, store)
    clerk = ClerkClient(auth_config, clerk_http)
    # Its `clerk.http` may be replaced after startup, like the clock.
    app.state.auth = AuthService(store=auth_store, clerk=clerk)
    # Read on every request, so it can be replaced after startup.
    app.state.clock = utc_now
    app.state.rate_limiter = RateLimiter(build_rate_counter(config, store), limits)
    app.state.rate_limiter.cleanup(utc_now())
    repository = build_connection_repository(config, store, cipher)
    connections = RepositoryConnectionService(
        repository, connectors, now=lambda: app.state.clock()
    )
    app.state.connections = connections
    app.state.connectors = connectors
    app.state.connect_flow = ConnectFlow(
        service=connections,
        repository=repository,
        connectors=connectors,
        session_active=auth_store.session_active,
        now=lambda: app.state.clock(),
    )
    # Deleting an account disconnects (and revokes) each connection (#110).
    app.state.account = AccountService(
        store=auth_store,
        clerk=clerk,
        connections=FlowConnections(app.state.connect_flow),
    )
    try:
        yield
    finally:
        clerk_http.close()
        store.close()


# Interactive docs only with ENVIRONMENT=development (read here, at import;
# startup rejects an invalid value). None of them in production.
_DOCS = docs_enabled()
app = FastAPI(
    title="OSPSD Team 4 Product Service",
    lifespan=lifespan,
    docs_url="/docs" if _DOCS else None,
    redoc_url="/redoc" if _DOCS else None,
    openapi_url="/openapi.json" if _DOCS else None,
)
# Outermost last: request metrics, the request context, then headers, then
# the size limits.
telemetry.configure("focus-day-api")
app.add_middleware(RequestLimits)
app.add_middleware(SecurityHeaders)
app.add_middleware(RequestContextMiddleware)
app.add_middleware(telemetry.RequestMetricsMiddleware)
app.include_router(auth_router)
app.include_router(connections_router)
app.include_router(trello_router)
app.add_exception_handler(Unauthenticated, unauthenticated_response)
app.add_exception_handler(ReauthenticationRequired, reauthentication_response)
# The operations turn their own store failures into step errors; this
# catches the rest (sign-in, current_user) so an outage is not logged as a bug.
app.add_exception_handler(StoreError, store_unavailable_response)


def _limit_response(
    request: Request, status: int, code: str, message: str, retry_after: int | None
) -> Response:
    headers = {"Cache-Control": "no-store"}
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    if request.url.path in BROWSER_PATHS:
        return pages.html_page(message, status_code=status, headers=headers)
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": message}},
        headers=headers,
    )


@app.exception_handler(RateLimited)
def handle_rate_limited(request: Request, exc: RateLimited) -> Response:
    """Over a rate limit (ratelimit.py): 429 with Retry-After."""
    return _limit_response(
        request, 429, "rate_limited", RATE_LIMITED_MESSAGE, exc.retry_after
    )


@app.exception_handler(RateLimitUnavailable)
def handle_rate_limit_unavailable(
    request: Request, exc: RateLimitUnavailable
) -> Response:
    """The rate-limit counter is down on a fail-closed route: 503."""
    return _limit_response(
        request,
        503,
        "service_not_configured",
        RATE_LIMIT_UNAVAILABLE_MESSAGE,
        None,
    )


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def home(request: Request) -> HTMLResponse:
    """The public home page (Google's OAuth branding review needs one)."""
    return public_pages.public_html(
        public_pages.home_page(request.app.state.site_verification)
    )


@app.get("/privacy", response_class=HTMLResponse, include_in_schema=False)
def privacy() -> HTMLResponse:
    """The public privacy policy."""
    return public_pages.public_html(public_pages.privacy_page())


@app.get("/healthz", response_model=LivenessResponse)
def healthz() -> LivenessResponse:
    """Liveness: the process is up and serving HTTP. Checks nothing else."""
    return LivenessResponse(status="ok")


@app.get("/readyz", response_model=ReadinessResponse)
def readyz() -> ReadinessResponse:
    """Readiness: startup only completes once configuration is validated.

    No provider is built or contacted, so a partner outage never makes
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
    for status in (403, 404, 409, 412, 422, 500, 502, 503)
}


def _connection_error(
    exc: ReconnectRequired | ProviderTemporarilyUnavailable, step: Step
) -> StepError:
    """A needed connection is unusable: 409 `reconnect_required`, or a
    retryable `provider_error` if refreshing it failed transiently."""
    if isinstance(exc, ReconnectRequired):
        return reconnect_step_error(exc, step)
    return StepError(
        step,
        ErrorCode.PROVIDER_ERROR,
        REFRESH_UNAVAILABLE.format(provider=exc.provider),
        retryable=True,
        cause="token_refresh_unavailable",
    )


def _providers(
    request: Request, user_id: uuid.UUID, needs: Collection[Provider], step: Step
) -> ProviderSet:
    """The caller's own providers for `needs`; raises StepError."""
    connections: ConnectionService = request.app.state.connections
    try:
        return connections.providers_for(user_id, needs)
    except (ReconnectRequired, ProviderTemporarilyUnavailable) as exc:
        raise _connection_error(exc, step) from None
    except SettingsRequired as exc:
        # Before any provider is called: 412, naming the setting.
        raise StepError(
            step,
            ErrorCode.PRECONDITION_FAILED,
            exc.message,
            details=[ErrorDetail(field=exc.field, message=exc.message)],
            cause=f"{exc.field}_not_selected",
        ) from None
    except StoreError as exc:
        # Like the other state store failures (`save_plan`, `read_plan`):
        # retryable, and nothing was done yet.
        raise StepError(
            step,
            ErrorCode.INTERNAL_ERROR,
            CONNECTIONS_UNAVAILABLE,
            retryable=True,
            cause=exc.cause or "store_error",
        ) from None


def _approvals(
    request: Request, user: CurrentUser, needs: Collection[Provider]
) -> Approvals:
    """The caller's approvals for an operation needing `needs`, bound to their
    session and to the connections they have now (read, not refreshed: no
    provider is called). Raises StepError."""
    connections: ConnectionService = request.app.state.connections
    try:
        ids: dict[str, str] = {
            provider: str(record.id)
            for provider in PROVIDERS
            if provider in needs
            and (record := connections.record(user.id, provider)) is not None
        }
    except StoreError as exc:
        raise StepError(
            "validate",
            ErrorCode.INTERNAL_ERROR,
            CONNECTIONS_UNAVAILABLE,
            retryable=True,
            cause=exc.cause or "store_error",
        ) from None
    state = request.app.state
    return Approvals(
        state.store,
        user_id=user.id,
        session_id=user.session_id,
        connection_ids=ids,
        now=state.clock(),
    )


def _hold_user_write_lock(
    stack: ExitStack, store: StateStore, user_id: uuid.UUID
) -> None:
    """Take the user's write lock for `stack`'s block: one write operation
    per user at a time, across instances. Raises StepError, before anything
    else was done, if another is running (409 `request_in_progress`)."""
    try:
        stack.enter_context(store.user_write_lock(user_id))
    except UserBusy:
        raise StepError(
            "validate",
            ErrorCode.REQUEST_IN_PROGRESS,
            REQUEST_IN_PROGRESS,
            retryable=True,
            cause="user_busy",
        ) from None
    except StoreError as exc:
        raise StepError(
            "validate",
            ErrorCode.INTERNAL_ERROR,
            LOCK_UNAVAILABLE,
            retryable=True,
            cause=exc.cause or "store_error",
        ) from None


class AgentContext(BaseModel):
    revision: int = Field(ge=0)
    document: dict[str, Any]


class AgentControlUnavailable(Exception):
    def __init__(self, *, disabled: bool = False) -> None:
        self.disabled = disabled


@app.exception_handler(AgentControlUnavailable)
def handle_agent_control_unavailable(
    request: Request, exc: AgentControlUnavailable
) -> Response:
    if exc.disabled:
        return _limit_response(request, 503, "agent_disabled", AGENT_DISABLED, None)
    return _limit_response(
        request, 503, "agent_controls_unavailable", AGENT_CONTROLS_UNAVAILABLE, None
    )


def _agent_control_flags(store: StateStore) -> dict[str, bool]:
    try:
        return {
            name: control.enabled
            for name, control in store.get_agent_controls().items()
        }
    except StoreError:
        raise AgentControlUnavailable() from None


@app.get("/v1/agent-controls", dependencies=[Depends(current_user)])
def read_agent_controls(request: Request, response: Response) -> dict[str, bool]:
    """Return effective flags only, including the enabled defaults."""
    response.headers["Cache-Control"] = "no-store"
    return _agent_control_flags(request.app.state.store)


def _check_agent_enabled(store: StateStore) -> None:
    if not _agent_control_flags(store)["agent"]:
        raise AgentControlUnavailable(disabled=True)


@app.get("/v1/agent-context")
def read_agent_context(
    request: Request, user: Annotated[CurrentUser, Depends(current_user)]
) -> AgentContext:
    """Read this session's UI conversation. Its contents grant no product permissions."""
    store: StateStore = request.app.state.store
    _check_agent_enabled(store)
    revision, document = store.agent_context(user.session_id)
    return AgentContext(revision=revision, document=document)


@app.put("/v1/agent-context")
def save_agent_context(
    body: AgentContext,
    request: Request,
    user: Annotated[CurrentUser, Depends(write_user)],
) -> Response:
    """Publish only if another request has not already updated or cancelled this run."""
    store: StateStore = request.app.state.store
    _check_agent_enabled(store)
    if not store.update_agent_context(user.session_id, body.revision, body.document):
        return Response(status_code=409)
    return Response(status_code=204)


def _check_focus_day_approval(
    approvals: Approvals,
    body: FocusDayRequest,
    *,
    display_name: str,
    default_timezone: str,
) -> bytes | None:
    """Verify the approved plan and document before any provider call."""
    try:
        check_approval_fields(body)
    except PlanInputError as exc:
        raise invalid_request(exc) from None

    if body.replay is not None:
        approvals.check_replay(body.replay.connection_ids)
    elif body.confirm:
        assert body.approved_plan is not None

        try:
            document = render_doc(
                body.approved_plan.to_plan(),
                day=body.parsed_day(),
                display_name=display_name,
                timezone=body.timezone or default_timezone,
            )
        except ValueError:
            raise invalid_request(
                PlanInputError("approved_plan", "cannot render the standup document")
            ) from None
        approvals.take_focus_day(body, document.decode("utf-8"))
        return document
    return None


def _record(record: Callable[[], None]) -> None:
    """Run a metrics call; recording must never change a response."""
    try:
        record()
    except Exception:
        logger.warning("launch-week metric not recorded", exc_info=True)


def _with_connection_ids(outcome: Outcome, connection_ids: dict[str, str]) -> Outcome:
    """Add the connections a run used to its response, for a later replay."""
    body = outcome.body
    if isinstance(body, FocusDayResponse | FocusDayErrorResponse):
        body = body.model_copy(update={"connection_ids": connection_ids})
    return replace(outcome, body=body)


@app.post(
    "/v1/focus-day",
    response_model=FocusDayProposal | FocusDayResponse,
    responses=_ERROR_RESPONSES,
)
def focus_day(
    body: FocusDayRequest,
    request: Request,
    user: Annotated[CurrentUser, Depends(write_user)],
) -> JSONResponse:
    """Propose a day of focus blocks, or, with `confirm: true` and the
    approved plan, book them, write the standup doc, and save the plan, with
    the caller's own providers. The user's `api` and `write` rate limits
    apply first (#117)."""
    state = request.app.state
    with ExitStack() as stack:
        try:
            if body.confirm:  # a proposal writes nothing, so it takes no lock
                _hold_user_write_lock(stack, state.store, user.id)
            approvals = _approvals(request, user, FOCUS_DAY_NEEDS)
            approved_document = _check_focus_day_approval(
                approvals,
                body,
                display_name=user.display_name,
                default_timezone=state.config.default_timezone,
            )
            providers = _providers(request, user.id, FOCUS_DAY_NEEDS, "validate")
        except StepError as exc:
            outcome = failed_before_start(exc)
            refused = exc.cause
        else:
            refused = None
            operation = FocusDay(
                tracker=TrackerAdapter(providers.tracker),
                calendar=CalendarAdapter(providers.calendar),
                storage=StorageAdapter(providers.storage),
                store=state.store,
                config=state.config,
                user_id=user.id,
                display_name=user.display_name,
                approved_document=approved_document,
                record_approval=lambda plan, doc_preview: approvals.record_focus_day(
                    body, plan, doc_preview
                ),
            )
            outcome = _with_connection_ids(
                operation.run(body), approvals.connection_ids
            )
    if body.replay is None:  # a replay resumes an approved run: not a decision
        _record(
            lambda: telemetry.metrics().focus_day_decision(
                confirm=body.confirm,
                outcome=telemetry.decision_outcome(
                    confirm=body.confirm,
                    status=None if refused else outcome.body.status,
                    refused_cause=refused,
                ),
            )
        )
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


def _record_progress(confirm: bool, status: str | None, refused: str | None) -> None:
    _record(
        lambda: telemetry.metrics().progress_decision(
            confirm=confirm,
            outcome=telemetry.decision_outcome(
                confirm=confirm, status=status, refused_cause=refused
            ),
        )
    )


@app.post(
    PROGRESS_PATH,
    response_model=ProgressProposal | ProgressResponse,
    responses={
        status: {"model": ProgressErrorResponse}
        for status in (403, 404, 409, 412, 422, 500, 502, 503)
    },
)
def report_progress(
    body: ProgressRequest,
    request: Request,
    user: Annotated[CurrentUser, Depends(write_user)],
) -> JSONResponse:
    """Propose or apply an approved progress report, with the caller's own
    providers. The user's `api` and `write` rate limits apply first (#117)."""
    state = request.app.state
    with ExitStack() as stack:
        try:
            if body.confirm:  # a proposal writes nothing, so it takes no lock
                _hold_user_write_lock(stack, state.store, user.id)
            approvals = _approvals(request, user, PROGRESS_NEEDS)
            if (invalid := check_progress_approval_fields(body)) is not None:
                raise invalid
            if body.confirm:
                approvals.take_progress(body)
            providers = _providers(request, user.id, PROGRESS_NEEDS, "validate")
        except StepError as exc:
            _record_progress(body.confirm, None, exc.cause)
            return _progress_response(progress_failure(exc))
        operation = Progress(
            tracker=TrackerAdapter(providers.tracker),
            calendar=CalendarAdapter(providers.calendar),
            store=state.store,
            user_id=user.id,
            record_approval=lambda actions: approvals.record_progress(body, actions),
        )
        outcome = operation.run(body, now=state.clock())
    _record_progress(body.confirm, outcome.body.status, None)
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
        for status in (403, 404, 409, 422, 500, 502, 503)
    },
)
def issue_status(
    query: Annotated[IssueStatusQuery, Query()],
    request: Request,
    user: Annotated[CurrentUser, Depends(current_user)],
) -> JSONResponse:
    """Find an issue in the caller's own tracker and report on it from its
    owner's approved plan. The user's `api` rate limit applies first (#117)."""
    state = request.app.state
    try:
        providers = _providers(request, user.id, ISSUE_STATUS_NEEDS, "find_issue")
        operation = IssueStatus(
            tracker=TrackerAdapter(providers.tracker),
            store=state.store,
            config=state.config,
        )
        body = operation.run(query, now=state.clock())
    except StepError as exc:
        if exc.cause in ("no_match", "no_match_truncated"):
            _record(lambda: telemetry.metrics().issue_status_answer("not_found"))
        return _issue_status_failure(exc)
    _record(lambda: telemetry.metrics().issue_status_answer(body.status))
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
    if request.url.path == ME_PATH:
        return _plain_error(
            422, ErrorCode.INVALID_INPUT, "Request body is not valid", details
        )

    if request.url.path.startswith(CONNECTIONS_PATH_PREFIX):
        return _plain_error(
            422, ErrorCode.INVALID_INPUT, "The request is invalid", details
        )

    outcome = rejected_request(details)
    _log_failure(outcome)
    return JSONResponse(
        status_code=outcome.status_code, content=outcome.body.model_dump(mode="json")
    )


def _plain_error(
    status: int,
    code: ErrorCode,
    message: str,
    details: list[ErrorDetail] | None = None,
) -> JSONResponse:
    body = ErrorResponse(error=ErrorBody(code=code, message=message, details=details))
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
