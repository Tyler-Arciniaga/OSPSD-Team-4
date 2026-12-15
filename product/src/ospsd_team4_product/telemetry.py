"""Metrics for the product API and the agent, for the Grafana dashboard.

Both processes record the same instruments through `METRICS`. They export to
Grafana Cloud over OTLP/HTTP only when `OTEL_ENABLED=true`; otherwise the
instruments record into a provider with no reader, which costs next to nothing.

The SDK reads the connection from the standard variables
`OTEL_EXPORTER_OTLP_ENDPOINT` and `OTEL_EXPORTER_OTLP_HEADERS` (a secret).
`OTEL_ENVIRONMENT` (`production`, `disposable`, `local` or `loadtest`) becomes
the `env` label on every series, so load-test traffic stays apart from real use.

Labels are low-cardinality on purpose: route templates (never raw paths),
status codes, outcomes and tool names. No user IDs, questions, issue titles or
tokens are recorded (product/docs/OBSERVABILITY.md).

Besides the HTTP and agent instruments, five counters measure the launch-week
outcomes of the product brief (issue #189). They are recorded by the API
handlers, so the TUI form path and the agent path are both counted:
`focus_day_proposals`, `focus_day_confirms`, `progress_proposals` and
`progress_confirms` (label `outcome`), and `issue_status_answers` (label
`status`).
"""

import logging
import os
import socket
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from time import perf_counter

from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricReader, PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Seconds. Ordinary API requests sit at the low end; agent runs can take up to
# RUN_SECONDS=50, so the run buckets reach past a minute.
REQUEST_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)
RUN_BUCKETS = (0.5, 1, 2, 5, 10, 15, 20, 30, 45, 60, 90)

logger = logging.getLogger(__name__)

_EXPORTER_LOGGERS = (
    "opentelemetry.exporter.otlp.proto.http.metric_exporter",
    "opentelemetry.sdk._shared_internal",
)


class _HideExportDetails(logging.Filter):
    """Exporter diagnostics can echo the endpoint or Grafana's response."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = "Metric export failed; check the OTLP connection settings."
        record.args = ()
        record.exc_info = None
        record.exc_text = None
        return True


def export_enabled() -> bool:
    return os.getenv("OTEL_ENABLED", "false").lower() == "true"


def environment() -> str:
    return os.getenv("OTEL_ENVIRONMENT", "local")


def build_provider(service_name: str) -> MeterProvider:
    readers: list[MetricReader] = []
    if export_enabled() and not os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip():
        # Metrics are not worth an outage: start without exporting.
        logger.warning("OTEL_ENABLED=true but OTEL_EXPORTER_OTLP_ENDPOINT is unset")
    elif export_enabled():
        # Imported only when exporting: it loads google.protobuf, which the
        # import-boundary test reserves for configured providers.
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
            OTLPMetricExporter,
        )

        for name in _EXPORTER_LOGGERS:
            logging.getLogger(name).addFilter(_HideExportDetails())
        readers.append(PeriodicExportingMetricReader(OTLPMetricExporter(timeout=5)))
    resource = Resource.create(
        {
            "service.name": service_name,
            # Two compose instances must not overwrite each other's counters.
            "service.instance.id": socket.gethostname(),
            "service.version": os.getenv("GIT_SHA", "unknown"),
        }
    )
    return MeterProvider(resource=resource, metric_readers=readers)


# Launch-week outcome labels (issue #189). A proposal is `proposed` or `failed`.
# A confirm is `ok`, `partial` or `failed` once the approval was accepted (the
# user approved, a provider step may still have failed), `changed` when the
# approval was refused because the request differs from the proposal (412
# `approval_request_changed`), or `rejected` for any other refusal before the
# approval was accepted.
PROPOSED = "proposed"
CHANGED = "changed"
REJECTED = "rejected"
CHANGED_CAUSE = "approval_request_changed"
# Issue-status results worth counting. Other failures (403, 422, 5xx) are left
# out: the HTTP request counter already covers them.
ISSUE_STATUSES = frozenset({"answered", "no_approved_plan", "ambiguous", "not_found"})


def decision_outcome(
    *, confirm: bool, status: str | None = None, refused_cause: str | None = None
) -> str:
    """The outcome label for one proposal or confirm.

    `status` is the response body's status. For a confirm that was refused
    before the approval was accepted, pass `refused_cause` (the StepError
    cause) instead.
    """
    if not confirm:
        return PROPOSED if status == PROPOSED else "failed"
    if status in ("ok", "partial", "failed"):
        return status
    return CHANGED if refused_cause == CHANGED_CAUSE else REJECTED


@dataclass
class Run:
    """The outcome of one agent run, set by the caller before it returns."""

    outcome: str = "unknown"


class Metrics:
    def __init__(self, provider: MeterProvider, env: str) -> None:
        self.provider = provider
        self.env = env
        meter = provider.get_meter("focus-day")
        self.requests = meter.create_counter(
            "focus_day_http_requests",
            unit="1",
            description="Completed HTTP requests by route template and status",
        )
        self.request_duration = meter.create_histogram(
            "focus_day_http_request_duration",
            unit="s",
            description="HTTP request duration by route template and status class",
            explicit_bucket_boundaries_advisory=REQUEST_BUCKETS,
        )
        self.agent_runs = meter.create_counter(
            "agent_runs",
            unit="1",
            description="Agent runs by kind (message or confirm) and outcome",
        )
        self.agent_run_duration = meter.create_histogram(
            "agent_run_duration",
            unit="s",
            description="Agent run duration: message = time to a proposal, "
            "confirm = time to the booked result",
            explicit_bucket_boundaries_advisory=RUN_BUCKETS,
        )
        self.agent_runs_active = meter.create_up_down_counter(
            "agent_runs_active",
            # Not "1": Grafana would add a `_ratio` suffix to this gauge.
            unit="{run}",
            description="Agent runs in progress",
        )
        self.model_calls = meter.create_counter(
            "agent_model_calls",
            unit="1",
            description="Gemini calls by model and outcome",
        )
        self.model_call_duration = meter.create_histogram(
            "agent_model_call_duration",
            unit="s",
            description="Gemini call duration",
            explicit_bucket_boundaries_advisory=RUN_BUCKETS,
        )
        self.model_tokens = meter.create_counter(
            "agent_model_tokens",
            unit="1",
            description="Gemini tokens by model and kind (prompt or output)",
        )
        self.focus_day_proposals = meter.create_counter(
            "focus_day_proposals",
            unit="1",
            description="Focus-day proposal requests by outcome",
        )
        self.focus_day_confirms = meter.create_counter(
            "focus_day_confirms",
            unit="1",
            description="Focus-day confirm requests by outcome (replays excluded)",
        )
        self.progress_proposals = meter.create_counter(
            "progress_proposals",
            unit="1",
            description="Progress proposal requests by outcome",
        )
        self.progress_confirms = meter.create_counter(
            "progress_confirms",
            unit="1",
            description="Progress confirm requests by outcome",
        )
        self.issue_status_answers = meter.create_counter(
            "issue_status_answers",
            unit="1",
            description="Issue-status results by status",
        )
        self.tool_calls = meter.create_counter(
            "agent_tool_calls",
            unit="1",
            description="Tool calls the model made, by tool and whether accepted",
        )

    def request(self, route: str, method: str, status: int, seconds: float) -> None:
        labels = {"env": self.env, "route": route, "method": method}
        self.requests.add(1, {**labels, "status": str(status)})
        self.request_duration.record(
            seconds, {**labels, "status_class": f"{status // 100}xx"}
        )

    @contextmanager
    def agent_run(
        self, kind: str, classify: Callable[[BaseException], str]
    ) -> Iterator[Run]:
        """Count one run, its duration, and keep it in the active gauge."""
        run = Run()
        active = {"env": self.env, "kind": kind}
        self.agent_runs_active.add(1, active)
        started = perf_counter()
        try:
            yield run
        except BaseException as exc:
            if run.outcome == "unknown":
                run.outcome = classify(exc)
            raise
        finally:
            self.agent_runs_active.add(-1, active)
            labels = {**active, "outcome": run.outcome}
            self.agent_runs.add(1, labels)
            self.agent_run_duration.record(perf_counter() - started, labels)

    def model_call(
        self,
        model: str,
        outcome: str,
        seconds: float,
        prompt_tokens: int = 0,
        output_tokens: int = 0,
    ) -> None:
        labels = {"env": self.env, "model": model}
        self.model_calls.add(1, {**labels, "outcome": outcome})
        self.model_call_duration.record(seconds, {**labels, "outcome": outcome})
        if prompt_tokens:
            self.model_tokens.add(prompt_tokens, {**labels, "kind": "prompt"})
        if output_tokens:
            self.model_tokens.add(output_tokens, {**labels, "kind": "output"})

    def focus_day_decision(self, *, confirm: bool, outcome: str) -> None:
        counter = self.focus_day_confirms if confirm else self.focus_day_proposals
        counter.add(1, {"env": self.env, "outcome": outcome})

    def progress_decision(self, *, confirm: bool, outcome: str) -> None:
        counter = self.progress_confirms if confirm else self.progress_proposals
        counter.add(1, {"env": self.env, "outcome": outcome})

    def issue_status_answer(self, status: str) -> None:
        if status in ISSUE_STATUSES:
            self.issue_status_answers.add(1, {"env": self.env, "status": status})

    def tool_call(self, tool: str, accepted: bool) -> None:
        self.tool_calls.add(
            1, {"env": self.env, "tool": tool, "accepted": str(accepted).lower()}
        )


_metrics: Metrics | None = None


def configure(service_name: str) -> Metrics:
    """Build the process's metrics once; the first caller names the service."""
    global _metrics
    if _metrics is None:
        _metrics = Metrics(build_provider(service_name), environment())
    return _metrics


def metrics() -> Metrics:
    """The configured metrics, or a non-exporting set (e.g. in unit tests)."""
    return _metrics if _metrics is not None else configure("focus-day-unconfigured")


def use(replacement: Metrics | None) -> None:
    """Swap the process's metrics (tests)."""
    global _metrics
    _metrics = replacement


class RequestMetricsMiddleware:
    """Records each HTTP request's route template, status and duration."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        status = 500
        started = perf_counter()

        async def send_status(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_status)
        finally:
            # FastAPI stores the matched route in the scope; unmatched paths
            # (404s, size-limit rejections) share one label.
            route = getattr(scope.get("route"), "path", "unmatched")
            metrics().request(route, scope["method"], status, perf_counter() - started)
