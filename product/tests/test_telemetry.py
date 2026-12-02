"""The dashboard's metrics: what is recorded, and with which labels."""

import asyncio
from collections.abc import Iterator

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from ospsd_team4_agent.main import run_failure
from ospsd_team4_agent.service import run_agent
from ospsd_team4_product import telemetry
from tests.helpers import allow_scripted_tool

Points = dict[str, list[tuple[dict[str, str], float]]]


@pytest.fixture
def reader() -> Iterator[InMemoryMetricReader]:
    reader = InMemoryMetricReader()
    telemetry.use(telemetry.Metrics(MeterProvider(metric_readers=[reader]), env="test"))
    yield reader
    telemetry.use(None)


def points(reader: InMemoryMetricReader) -> Points:
    """Each metric's data points as (labels, value); histograms give count."""
    found: Points = {}
    data = reader.get_metrics_data()
    assert data is not None
    for resource in data.resource_metrics:
        for scope in resource.scope_metrics:
            for metric in scope.metrics:
                for point in metric.data.data_points:
                    value = getattr(point, "value", None)
                    if value is None:
                        value = point.count  # type: ignore[union-attr]
                    labels = {k: str(v) for k, v in (point.attributes or {}).items()}
                    found.setdefault(metric.name, []).append((labels, value))
    return found


def test_requests_are_labeled_by_route_template_not_raw_path(
    reader: InMemoryMetricReader,
) -> None:
    app = FastAPI()
    app.add_middleware(telemetry.RequestMetricsMiddleware)

    @app.get("/v1/plans/{day}")
    def plan(day: str) -> dict[str, str]:
        return {"day": day}

    client = TestClient(app)
    client.get("/v1/plans/2026-12-02?title=private")
    client.get("/nowhere")

    requests = points(reader)["focus_day_http_requests"]
    assert (
        {"env": "test", "route": "/v1/plans/{day}", "method": "GET", "status": "200"},
        1,
    ) in requests
    assert (
        {"env": "test", "route": "unmatched", "method": "GET", "status": "404"},
        1,
    ) in requests
    durations = points(reader)["focus_day_http_request_duration"]
    assert all(labels["status_class"] in {"2xx", "4xx"} for labels, _ in durations)


def test_unhandled_error_counts_as_500(reader: InMemoryMetricReader) -> None:
    app = FastAPI()
    app.add_middleware(telemetry.RequestMetricsMiddleware)

    @app.get("/boom")
    def boom() -> None:
        raise RuntimeError("boom")

    TestClient(app, raise_server_exceptions=False).get("/boom")

    labels, count = points(reader)["focus_day_http_requests"][0]
    assert labels["status"] == "500"
    assert count == 1


def test_agent_run_records_outcome_and_leaves_no_active_run(
    reader: InMemoryMetricReader,
) -> None:
    metrics = telemetry.metrics()
    with metrics.agent_run("message", run_failure) as run:
        run.outcome = "proposed"
    with (
        pytest.raises(HTTPException),
        metrics.agent_run("message", run_failure),
    ):
        raise HTTPException(409, "superseded")

    found = points(reader)
    assert sorted(labels["outcome"] for labels, _ in found["agent_runs"]) == [
        "conflict",
        "proposed",
    ]
    assert [value for _, value in found["agent_runs_active"]] == [0]


@pytest.mark.parametrize(
    ("exc", "outcome"),
    [
        (HTTPException(502, "bad"), "http_502"),
        (httpx.ReadTimeout("slow"), "timeout"),
        (
            httpx.HTTPStatusError(
                "busy",
                request=httpx.Request("POST", "http://gemini"),
                response=httpx.Response(429),
            ),
            "upstream_429",
        ),
        (RuntimeError("other"), "error"),
    ],
)
def test_run_failures_map_to_bounded_outcomes(exc: Exception, outcome: str) -> None:
    assert run_failure(exc) == outcome


def test_agent_counts_model_calls_tokens_and_tools(
    reader: InMemoryMetricReader,
) -> None:
    turns = iter(
        [
            {"functionCall": {"name": "get_issue_status", "args": {"title": "x"}}},
            {"text": "No plan yet."},
        ]
    )

    def gemini(request: httpx.Request) -> httpx.Response:
        content = {"role": "model", "parts": [next(turns)]}
        usage = {"promptTokenCount": 100, "candidatesTokenCount": 7}
        return httpx.Response(
            200, json={"candidates": [{"content": content}], "usageMetadata": usage}
        )

    def product(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "no_approved_plan"})

    async def run() -> None:
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(gemini)) as g,
            httpx.AsyncClient(
                base_url="http://product", transport=httpx.MockTransport(product)
            ) as p,
        ):
            await run_agent(
                "When?",
                gemini_client=g,
                product_client=p,
                check_tool=allow_scripted_tool,
                model="m",
                api_key="k",
            )

    asyncio.run(run())

    found = points(reader)
    assert found["agent_model_calls"] == [
        ({"env": "test", "model": "m", "outcome": "ok"}, 2)
    ]
    tokens = {labels["kind"]: value for labels, value in found["agent_model_tokens"]}
    assert tokens == {"prompt": 200, "output": 14}
    assert found["agent_tool_calls"] == [
        ({"env": "test", "tool": "get_issue_status", "accepted": "true"}, 1)
    ]


def test_gemini_rate_limit_is_counted_by_status(
    reader: InMemoryMetricReader,
) -> None:
    async def run() -> None:
        async with (
            httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _: httpx.Response(429))
            ) as g,
            httpx.AsyncClient(base_url="http://product") as p,
        ):
            await run_agent(
                "When?",
                gemini_client=g,
                product_client=p,
                check_tool=allow_scripted_tool,
                model="m",
                api_key="k",
            )

    asyncio.run(run())  # The agent answers "the model is busy" instead.

    labels, count = points(reader)["agent_model_calls"][0]
    assert (labels["outcome"], count) == ("http_429", 1)


def test_missing_endpoint_disables_export_instead_of_failing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("OTEL_ENABLED", "true")
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    provider = telemetry.build_provider("svc")
    assert "OTEL_EXPORTER_OTLP_ENDPOINT is unset" in caplog.text
    provider.shutdown()


def test_export_enabled_with_endpoint_builds_an_exporter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OTEL_ENABLED", "true")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:9")
    exporters: list[object] = []

    def reader(exporter: object) -> InMemoryMetricReader:
        exporters.append(exporter)
        return InMemoryMetricReader()

    monkeypatch.setattr(telemetry, "PeriodicExportingMetricReader", reader)
    telemetry.build_provider("svc").shutdown()
    assert [type(e).__name__ for e in exporters] == ["OTLPMetricExporter"]
