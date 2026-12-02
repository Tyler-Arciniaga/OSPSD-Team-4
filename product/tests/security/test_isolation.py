"""Level 4.1 Verification, "Isolation": A cannot reach B's objects.

A substitutes B's approval ID, B's Trello list ID and a replay naming B's
connections, and asks about an issue only B can see. Each attempt is refused
exactly as it would be for an object that does not exist, and afterwards B's
database rows and B's fake-provider call counters and data are what they were.
Each negative test has a control that runs the same operation on A's own
object and succeeds. No endpoint takes a connection ID or a user ID (route
test).

Agent requests are Level 4.2 (docs/evidence/level4-1-verification.md).
"""

import types
import typing
import uuid
from typing import Any

import pytest
from cloud_storage_api import ProviderUnavailableError
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from issue_tracker_contract.models import Issue
from pydantic import BaseModel

from ospsd_team4_product.connections.connector import PROVIDERS
from ospsd_team4_product.fakes.connectors import fake_list_id
from ospsd_team4_product.main import app
from tests import app_support
from tests.security.conftest import ALICE, BOB, DAY, Rig

SECRET_ISSUE = Issue(id="private-j", title="Plan the secret roadmap")
NO_SUCH_ISSUE = "no-such-issue"
APPROVAL_NOT_FOUND = "This approval does not exist or was cancelled"


def propose(rig: Rig, name: str) -> dict[str, Any]:
    response = rig.api.focus_day(name)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def confirm(rig: Rig, name: str, proposal: dict[str, Any], approval_id: str) -> Any:
    """Confirm `proposal`'s plan as `name`, naming `approval_id`."""
    return rig.api.focus_day(
        name,
        confirm=True,
        approved_plan=proposal["plan"],
        approval_id=approval_id,
    )


def assert_unchanged(rig: Rig, name: str, before: Any) -> None:
    after = rig.snapshot(name)
    assert after.rows == before.rows
    assert after.calls == before.calls


# An approval ID


def test_control_a_confirms_with_her_own_approval(rig: Rig) -> None:
    proposal = propose(rig, ALICE)

    response = confirm(rig, ALICE, proposal, proposal["approval_id"])

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "ok"
    events = app_support.account("google_calendar", "alice-google_calendar").events
    assert len(events) == len(proposal["plan"]["blocks"]) > 0


def test_a_substituting_bs_approval_id_is_404_and_changes_nothing(rig: Rig) -> None:
    bobs = propose(rig, BOB)
    alices = propose(rig, ALICE)
    before = rig.snapshot(BOB)

    with_bobs = confirm(rig, ALICE, alices, bobs["approval_id"])
    with_random = confirm(rig, ALICE, alices, str(uuid.uuid4()))

    assert with_bobs.status_code == 404
    assert with_bobs.json()["error"]["code"] == "not_found"
    assert with_bobs.json()["error"]["message"] == APPROVAL_NOT_FOUND
    # The same answer as an approval that never existed.
    assert with_bobs.status_code == with_random.status_code
    assert with_bobs.content == with_random.content
    assert_unchanged(rig, BOB, before)
    assert app_support.account("google_calendar", "alice-google_calendar").events == {}
    # B's approval was not used up: B still confirms it. A's was not either:
    # it is accepted, and only the plan check fails, because B's booking
    # claimed the cards both had planned (a recent plan is a claim).
    assert confirm(rig, BOB, bobs, bobs["approval_id"]).status_code == 200
    alices_confirm = confirm(rig, ALICE, alices, alices["approval_id"])
    assert alices_confirm.status_code == 412
    assert (
        alices_confirm.json()["error"]["message"]
        == "The plan changed since you reviewed it"
    )


# A Trello list ID


def put_list(rig: Rig, name: str, list_id: str) -> Any:
    return rig.client.put(
        "/v1/connections/trello/settings",
        json={"list_id": list_id},
        headers=rig.headers(name),
    )


def test_control_a_chooses_her_own_trello_list(rig: Rig) -> None:
    response = put_list(rig, ALICE, fake_list_id("alice-trello"))

    assert response.status_code == 200, response.text


def test_a_choosing_bs_trello_list_is_404_and_changes_nothing(rig: Rig) -> None:
    before_a = rig.api.record(ALICE, "trello")
    before = rig.snapshot(BOB)

    bobs_list = put_list(rig, ALICE, fake_list_id("bob-trello"))
    missing = put_list(rig, ALICE, "list-nowhere")

    assert bobs_list.status_code == 404
    assert bobs_list.json()["error"]["code"] == "not_found"
    assert bobs_list.content == missing.content  # as if it did not exist
    assert rig.api.record(ALICE, "trello") == before_a  # A keeps her own list
    assert_unchanged(rig, BOB, before)


# An issue only B can see


@pytest.fixture
def secret_plan(rig: Rig) -> Rig:
    """B's tracker holds an issue A's cannot see, and B has planned it."""
    app_support.account("trello", "bob-trello").issues.append(SECRET_ISSUE)
    booked = rig.api.book(BOB)
    assert booked.status_code == 200, booked.text
    assert SECRET_ISSUE.id in booked.json()["created"]
    return rig


def issue_status(rig: Rig, name: str, **params: str) -> Any:
    return rig.client.get(
        "/v1/issue-status",
        params={"day": DAY} | params,
        headers=rig.headers(name),
    )


def test_control_a_asks_about_her_own_issue(secret_plan: Rig) -> None:
    response = issue_status(secret_plan, ALICE, issue_id="demo-1")

    assert response.status_code == 200, response.text
    assert response.json()["issue"]["issue_id"] == "demo-1"


def test_a_asking_about_an_issue_she_cannot_see_gets_the_nonexistent_answer(
    secret_plan: Rig,
) -> None:
    rig = secret_plan
    before = rig.snapshot(BOB)

    hidden = issue_status(rig, ALICE, issue_id=SECRET_ISSUE.id)
    missing = issue_status(rig, ALICE, issue_id=NO_SUCH_ISSUE)
    hidden_title = issue_status(rig, ALICE, title="secret roadmap")
    missing_title = issue_status(rig, ALICE, title="no such title")

    assert hidden.status_code == missing.status_code == 404
    assert hidden.json() == missing.json()
    assert hidden_title.status_code == missing_title.status_code == 404
    assert hidden_title.json() == missing_title.json()
    for response in (hidden, hidden_title):
        assert SECRET_ISSUE.id not in response.text
        assert SECRET_ISSUE.title not in response.text
    assert_unchanged(rig, BOB, before)
    # B asks about the same issue and gets an answer.
    assert issue_status(rig, BOB, issue_id=SECRET_ISSUE.id).status_code == 200


# A replay naming B's connections


def failed_doc_write(rig: Rig, name: str) -> dict[str, Any]:
    """A focus day whose events are booked but whose doc write fails: the
    response `name` replays."""
    storage = app_support.account("dropbox", f"{name}-dropbox")
    storage.failures.fail("replace", ProviderUnavailableError("down"))
    proposal = propose(rig, name)
    response = confirm(rig, name, proposal, proposal["approval_id"])
    assert response.status_code == 502, response.text
    body: dict[str, Any] = response.json()
    assert body["status"] == "partial"
    return body


def replay(rig: Rig, name: str, failed: dict[str, Any], **override: Any) -> Any:
    return rig.client.post(
        "/v1/focus-day",
        json={
            "day": DAY,
            "confirm": True,
            "replay": {
                "plan": failed["plan"],
                "created": failed["created"],
                "connection_ids": failed["connection_ids"],
            }
            | override,
        },
        headers=rig.headers(name),
    )


def test_control_a_replays_her_own_failed_run(rig: Rig) -> None:
    failed = failed_doc_write(rig, ALICE)

    response = replay(rig, ALICE, failed)

    assert response.status_code == 200, response.text
    assert f"/standup-{DAY}.md" in app_support.account("dropbox", "alice-dropbox").files


def test_a_replay_naming_bs_connections_is_412_and_changes_nothing(rig: Rig) -> None:
    failed = failed_doc_write(rig, ALICE)
    bobs_ids = {
        provider: str(record.id)
        for provider in PROVIDERS
        if (record := rig.api.record(BOB, provider)) is not None
    }
    assert set(bobs_ids) == {"trello", "google_calendar", "dropbox"}
    before = rig.snapshot(BOB)

    response = replay(rig, ALICE, failed, connection_ids=bobs_ids)

    assert response.status_code == 412, response.text
    assert response.json()["error"]["code"] == "precondition_failed"
    assert_unchanged(rig, BOB, before)
    assert f"/standup-{DAY}.md" not in (
        app_support.account("dropbox", "alice-dropbox").files
    )


# No endpoint takes a connection ID or a user ID

# Names that would select another user's object. `replay.connection_ids` is
# the one that exists: it is not a selector but a check, that the connections
# the earlier response used are still the caller's own (approvals.py; a wrong
# or another user's ID is a 412, tested above).
SELECTORS = frozenset(
    {
        "user",
        "user_id",
        "userid",
        "owner",
        "assignee",
        "account_id",
        "session_id",
        "connection",
        "connection_id",
        "connection_ids",
    }
)
ALLOWED = {("POST /v1/focus-day", "replay.connection_ids")}


def _models(annotation: Any) -> list[type[BaseModel]]:
    """The Pydantic models inside an annotation (`X | None`, `list[X]`, ...)."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    args = typing.get_args(annotation)
    if isinstance(annotation, types.UnionType) or args:
        return [model for arg in args for model in _models(arg)]
    return []


def _fields(model: type[BaseModel], prefix: str = "") -> set[str]:
    names: set[str] = set()
    for name, field in model.model_fields.items():
        names.add(prefix + name)
        for nested in _models(field.annotation):
            names |= _fields(nested, f"{prefix}{name}.")
    return names


def request_parameters(application: FastAPI) -> dict[str, set[str]]:
    """Every name a request can carry, by "METHOD path": path and query
    parameters and the (nested) fields of the JSON body."""
    found: dict[str, set[str]] = {}

    def walk(dependant: Any) -> list[Any]:
        return [dependant, *(d for sub in dependant.dependencies for d in walk(sub))]

    for context in iter_route_contexts(application.routes):
        dependant = getattr(context.original_route, "dependant", None)
        if dependant is None:
            continue
        names: set[str] = set()
        for part in walk(dependant):
            for param in [*part.path_params, *part.query_params, *part.body_params]:
                models = _models(getattr(param.field_info, "annotation", None))
                if models:
                    for model in models:
                        names |= _fields(model)
                else:
                    names.add(param.name)
        for method in sorted((context.methods or set()) - {"HEAD"}):
            found[f"{method} {context.path}"] = names
    return found


def selectors(application: FastAPI) -> set[tuple[str, str]]:
    return {
        (route, name)
        for route, names in request_parameters(application).items()
        for name in names
        if name.rsplit(".", 1)[-1].lower() in SELECTORS
    }


def test_no_endpoint_takes_a_connection_or_user_id() -> None:
    parameters = request_parameters(app)

    # The inspection sees the routes and their parameters, bodies included.
    assert "provider" in parameters["POST /v1/connections/{provider}"]
    assert "list_id" in parameters["PUT /v1/connections/trello/settings"]
    assert {"approval_id", "replay.connection_ids"} <= parameters["POST /v1/focus-day"]
    assert {"issue_id", "title"} <= parameters["GET /v1/issue-status"]
    assert selectors(app) == ALLOWED


def test_the_route_inspection_flags_a_route_taking_a_connection_id() -> None:
    """The control: a planted route that takes a connection or a user ID, in
    the path, the query or the body, is found."""

    class Body(BaseModel):
        inner: dict[str, str] | None = None
        user_id: str | None = None

    candidate = FastAPI()

    @candidate.get("/v1/connections/{connection_id}")
    def by_path(connection_id: str) -> None: ...

    @candidate.get("/v1/by-query")
    def by_query(user_id: str) -> None: ...

    @candidate.post("/v1/by-body")
    def by_body(body: Body) -> None: ...

    assert selectors(candidate) == {
        ("GET /v1/connections/{connection_id}", "connection_id"),
        ("GET /v1/by-query", "user_id"),
        ("POST /v1/by-body", "user_id"),
    }
