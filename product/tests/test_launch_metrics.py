"""The launch-week outcome counters (#189), recorded at the API handlers."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from issue_tracker_contract.models import Issue
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from ospsd_team4_product.main import app
from ospsd_team4_product.store import StoreError
from tests.test_focus_day import (
    FAKES,
    REQUEST,
    Service,
    replay_of,
    service,  # noqa: F401  (the fixture)
)
from tests.test_issue_status import BEFORE_BLOCK, StatusService, seed
from tests.test_progress import PROGRESS_REQUEST, confirmation, post_progress
from tests.test_telemetry import (
    points,
    reader,  # noqa: F401  (the fixture)
)

LAUNCH_METRICS = (
    "focus_day_proposals",
    "focus_day_confirms",
    "progress_proposals",
    "progress_confirms",
    "issue_status_answers",
)
UNKNOWN_APPROVAL = "00000000-0000-4000-8000-000000000000"


@pytest.fixture
def status_service(monkeypatch: pytest.MonkeyPatch) -> Iterator[StatusService]:
    for name, value in FAKES.items():
        monkeypatch.setenv(name, value)
    with TestClient(app) as client:
        service = StatusService(client)
        service.now(BEFORE_BLOCK)
        service.tracker.issues = [
            Issue(id="card-d", title="Settings page"),
            Issue(id="card-c", title="Login page"),
        ]
        yield service


def counts(
    reader: InMemoryMetricReader,  # noqa: F811
    name: str,
) -> dict[str, float]:
    """The counter's values by its outcome or status label."""
    found = points(reader).get(name, [])
    return {labels.get("outcome") or labels["status"]: value for labels, value in found}


def test_focus_day_proposal_and_confirm_are_counted(
    service: Service,  # noqa: F811
    reader: InMemoryMetricReader,  # noqa: F811
) -> None:
    assert service.book(REQUEST).status_code == 200

    assert counts(reader, "focus_day_proposals") == {"proposed": 1}
    assert counts(reader, "focus_day_confirms") == {"ok": 1}


def test_a_focus_day_replay_is_not_a_new_decision(
    service: Service,  # noqa: F811
    reader: InMemoryMetricReader,  # noqa: F811
) -> None:
    busy = [{"start": "2026-11-18T00:00:00-05:00", "end": "2026-11-19T00:00:00-05:00"}]
    request = REQUEST | {"busy": busy}
    service.store.failures.fail("save_plan", StoreError("down"))
    first = service.book(request).json()
    assert first["failed_step"] == "save_plan"
    assert counts(reader, "focus_day_confirms") == {"failed": 1}

    replayed = service.post(replay_of(first) | {"busy": busy})

    assert replayed.status_code == 200, replayed.text
    assert counts(reader, "focus_day_proposals") == {"proposed": 1}
    assert counts(reader, "focus_day_confirms") == {"failed": 1}


def test_an_unchanged_progress_confirm_is_ok(
    service: Service,  # noqa: F811
    reader: InMemoryMetricReader,  # noqa: F811
) -> None:
    assert service.book(REQUEST).status_code == 200
    proposal = post_progress(service, PROGRESS_REQUEST)
    assert counts(reader, "progress_proposals") == {"proposed": 1}

    assert post_progress(service, confirmation(proposal)).status_code == 200

    assert counts(reader, "progress_confirms") == {"ok": 1}


def test_a_progress_confirm_with_edited_actions_is_changed(
    service: Service,  # noqa: F811
    reader: InMemoryMetricReader,  # noqa: F811
) -> None:
    assert service.book(REQUEST).status_code == 200
    proposal = post_progress(service, PROGRESS_REQUEST)
    actions = proposal.json()["actions"]
    actions[-1]["remaining_percent"] = 50

    response = post_progress(service, confirmation(proposal, actions=actions))

    assert response.status_code == 412
    assert counts(reader, "progress_confirms") == {"changed": 1}


def test_other_refused_confirms_are_rejected(
    service: Service,  # noqa: F811
    reader: InMemoryMetricReader,  # noqa: F811
) -> None:
    proposal = service.propose(REQUEST).json()
    refused = service.confirm(REQUEST, proposal["plan"], UNKNOWN_APPROVAL)
    assert refused.status_code == 404
    assert counts(reader, "focus_day_confirms") == {"rejected": 1}

    assert service.book(REQUEST).status_code == 200
    progress = post_progress(service, PROGRESS_REQUEST)
    refused = post_progress(
        service, confirmation(progress, approval_id=UNKNOWN_APPROVAL)
    )
    assert refused.status_code == 404
    assert counts(reader, "progress_confirms") == {"rejected": 1}


def test_issue_status_counts_each_result(
    status_service: StatusService,
    reader: InMemoryMetricReader,  # noqa: F811
) -> None:
    assert status_service.get(issue_id="card-c").status_code == 200  # in no plan yet
    seed(status_service)
    assert status_service.get(issue_id="card-c", day="2026-11-20").status_code == 200
    assert status_service.get(title="page").status_code == 200
    assert status_service.get(issue_id="card-z").status_code == 404
    assert status_service.get().status_code == 422  # not counted: HTTP metrics have it

    assert counts(reader, "issue_status_answers") == {
        "no_approved_plan": 1,
        "answered": 1,
        "ambiguous": 1,
        "not_found": 1,
    }


def test_labels_are_exactly_env_and_outcome(
    service: Service,  # noqa: F811
    reader: InMemoryMetricReader,  # noqa: F811
) -> None:
    """No user, title, issue or approval id reaches a label."""
    service.book(REQUEST)
    proposal = post_progress(service, PROGRESS_REQUEST)
    post_progress(service, confirmation(proposal))

    recorded = points(reader)
    for name in LAUNCH_METRICS[:4]:
        assert recorded[name]
        for labels, _ in recorded[name]:
            assert set(labels) == {"env", "outcome"}


def test_labels_are_exactly_env_and_status(
    status_service: StatusService,
    reader: InMemoryMetricReader,  # noqa: F811
) -> None:
    seed(status_service)
    status_service.get(issue_id="card-c", day="2026-11-20")
    status_service.get(issue_id="card-z")

    for labels, _ in points(reader)["issue_status_answers"]:
        assert set(labels) == {"env", "status"}
