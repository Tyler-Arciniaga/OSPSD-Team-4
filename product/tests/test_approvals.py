"""Approvals bound to a user and a session, and replays to connections (#116).

Two users, alice (A) and bob (B), each connected to their own fake accounts,
run against the in-memory store and Postgres (the `rig` fixture, with a frozen
clock). Every criterion of the issue is a test; the ones about a propose and
confirm run for both `POST /v1/focus-day` and `POST /v1/progress`. The store
rules themselves are in tests/test_store.py.
"""

import uuid
from datetime import date
from typing import Any, ClassVar

import pytest
from cloud_storage_api import ProviderUnavailableError

from ospsd_team4_product.connections.connector import PROVIDERS, Provider
from ospsd_team4_product.fakes import InMemoryStateStore
from ospsd_team4_product.store import StoreError
from tests import app_support
from tests.app_support import SignedIn
from tests.connections.api import Api
from tests.connections.conftest import api  # noqa: F401  (the fixture)
from tests.connections.test_identity import Accounts
from tests.helpers import provider_calls

DAY = "2026-12-01"
PLANNED_DAY = date(2026, 12, 1)
NOT_FOUND = "This approval does not exist or was cancelled"
EXPIRED = "This approval expired; propose again"
CONNECTIONS_CHANGED = "Your connections changed since you reviewed this plan"


@pytest.fixture
def both(api: Api) -> Api:  # noqa: F811
    """A and B, signed in, each connected to their own accounts."""
    for name in ("alice", "bob"):
        api.sign_in(name)
        api.connect_all(name)
    return api


class Operation:
    """What differs between the two operations that propose and confirm."""

    path: ClassVar[str]

    def request(self) -> dict[str, Any]:
        raise NotImplementedError

    def confirm(self, proposal: dict[str, Any], approval_id: str) -> dict[str, Any]:
        raise NotImplementedError

    def snapshot(self, rig: Api, name: str) -> Any:
        """Everything the operation changes for `name`, to compare."""
        raise NotImplementedError

    def prepare(self, rig: Api) -> None:
        """What the operation needs before it can be proposed."""

    def post(self, rig: Api, session: SignedIn, body: dict[str, Any]) -> Any:
        return rig.client.post(self.path, json=body, headers=session.headers)

    def propose(self, rig: Api, session: SignedIn) -> Any:
        response = self.post(rig, session, self.request())
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "proposed"
        return response.json()

    def confirmed(self, rig: Api, session: SignedIn, proposal: dict[str, Any]) -> Any:
        """Confirm `proposal` with its own approval."""
        return self.post(rig, session, self.confirm(proposal, proposal["approval_id"]))

    def with_approval(
        self, rig: Api, session: SignedIn, proposal: dict[str, Any], approval_id: str
    ) -> Any:
        """Confirm `proposal`'s content with another approval id."""
        return self.post(rig, session, self.confirm(proposal, approval_id))


class FocusDayOperation(Operation):
    path = "/v1/focus-day"

    def request(self) -> dict[str, Any]:
        return {"day": DAY}

    def confirm(self, proposal: dict[str, Any], approval_id: str) -> dict[str, Any]:
        return self.request() | {
            "confirm": True,
            "approved_plan": proposal["plan"],
            "approval_id": approval_id,
        }

    def snapshot(self, rig: Api, name: str) -> Any:
        accounts = Accounts(name)
        store = rig.app.state.store
        return (
            dict(accounts.calendar.events),
            dict(accounts.storage.files),
            store.get_plan(rig.user_id(name), PLANNED_DAY),
        )


class ProgressOperation(Operation):
    path = "/v1/progress"

    def request(self) -> dict[str, Any]:
        return {
            "day": DAY,
            "reports": [
                {"issue_id": "demo-1", "remaining_percent": 0},
                {"issue_id": "demo-3", "remaining_percent": 25},
            ],
        }

    def confirm(self, proposal: dict[str, Any], approval_id: str) -> dict[str, Any]:
        return self.request() | {
            "confirm": True,
            "actions": proposal["actions"],
            "approval_id": approval_id,
        }

    def prepare(self, rig: Api) -> None:
        # Progress is reported against a booked plan.
        assert rig.book("alice").status_code == 200

    def snapshot(self, rig: Api, name: str) -> Any:
        accounts = Accounts(name)
        store = rig.app.state.store
        user_id = rig.user_id(name)
        return (
            {id_: event.title for id_, event in accounts.calendar.events.items()},
            [issue.id for issue in accounts.tracker.issues],
            store.get_remaining(user_id),
            store.get_log(user_id, PLANNED_DAY),
        )


OPERATIONS = [FocusDayOperation(), ProgressOperation()]


@pytest.fixture(params=OPERATIONS, ids=["focus-day", "progress"])
def op(request: pytest.FixtureRequest, both: Api) -> Operation:
    operation: Operation = request.param
    operation.prepare(both)
    return operation


def alice(rig: Api) -> SignedIn:
    return rig.users["alice"]


def bob(rig: Api) -> SignedIn:
    return rig.users["bob"]


def connection_ids(rig: Api, name: str) -> dict[str, str]:
    """The ids of `name`'s current connections."""
    ids: dict[str, str] = {}
    for provider in PROVIDERS:
        record = rig.record(name, provider)
        assert record is not None
        ids[provider] = str(record.id)
    return ids


def new_session(rig: Api, name: str) -> SignedIn:
    """Another session of the same user (a second device)."""
    return app_support.sign_in(rig.app, sub=f"user_{name}", name=name)


def assert_error(
    response: Any, status: int, code: str, message: str, step: str = "validate"
) -> None:
    assert response.status_code == status, response.text
    body = response.json()
    assert body["failed_step"] == step
    assert body["error"]["code"] == code
    assert body["error"]["message"] == message
    assert body["error"]["step"] == step
    assert body["error"]["retryable"] is False
    assert body["error"]["details"] is None


# Control


def test_control_propose_then_confirm_with_the_approval(
    both: Api, op: Operation
) -> None:
    before = op.snapshot(both, "alice")

    proposal = op.propose(both, alice(both))
    uuid.UUID(proposal["approval_id"])
    assert op.snapshot(both, "alice") == before  # a proposal changes nothing

    response = op.confirmed(both, alice(both), proposal)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "ok"
    assert op.snapshot(both, "alice") != before


def test_control_a_focus_day_books_writes_and_saves_the_plan(both: Api) -> None:
    accounts = Accounts("alice")
    operation = FocusDayOperation()
    proposal = operation.propose(both, alice(both))
    assert accounts.calendar.events == {}

    response = operation.confirmed(both, alice(both), proposal)
    again = operation.confirmed(both, alice(both), proposal)

    assert response.status_code == 200, response.text
    blocks = proposal["plan"]["blocks"]
    assert blocks
    assert len(accounts.calendar.events) == len(blocks)
    assert f"/standup-{DAY}.md" in accounts.storage.files
    saved = both.app.state.store.get_plan(both.user_id("alice"), PLANNED_DAY)
    assert saved is not None
    assert [block.issue_id for block in saved] == [b["issue_id"] for b in blocks]
    # The approval was used up: the same id books nothing more.
    assert_error(again, 404, "not_found", NOT_FOUND)
    assert len(accounts.calendar.events) == len(blocks)


def test_control_confirming_twice_with_the_same_approval_is_a_404(
    both: Api, op: Operation
) -> None:
    proposal = op.propose(both, alice(both))
    assert op.confirmed(both, alice(both), proposal).status_code == 200
    after_first = op.snapshot(both, "alice")
    calls = provider_calls()

    again = op.confirmed(both, alice(both), proposal)

    assert_error(again, 404, "not_found", NOT_FOUND)
    assert op.snapshot(both, "alice") == after_first
    assert provider_calls() == calls


# Isolation


def test_another_users_approval_is_a_404_identical_to_a_random_one(
    both: Api, op: Operation
) -> None:
    proposal = op.propose(both, alice(both))
    before = (op.snapshot(both, "alice"), op.snapshot(both, "bob"))
    calls = provider_calls()

    with_alices = op.with_approval(both, bob(both), proposal, proposal["approval_id"])
    with_random = op.with_approval(both, bob(both), proposal, str(uuid.uuid4()))

    assert_error(with_alices, 404, "not_found", NOT_FOUND)
    assert with_alices.content == with_random.content
    assert with_alices.status_code == with_random.status_code
    assert (op.snapshot(both, "alice"), op.snapshot(both, "bob")) == before
    assert provider_calls() == calls
    # A's approval still exists: B's attempt did not use it up.
    assert op.confirmed(both, alice(both), proposal).status_code == 200


def test_an_approval_is_not_valid_for_the_other_operation(both: Api) -> None:
    focus_day, progress = OPERATIONS
    for_focus_day = focus_day.propose(both, alice(both))
    booking = focus_day.propose(both, alice(both))
    assert focus_day.confirmed(both, alice(both), booking).status_code == 200
    for_progress = progress.propose(both, alice(both))
    before = (focus_day.snapshot(both, "alice"), progress.snapshot(both, "alice"))

    wrong_for_progress = progress.with_approval(
        both, alice(both), for_progress, for_focus_day["approval_id"]
    )
    wrong_for_focus_day = focus_day.with_approval(
        both, alice(both), for_focus_day, for_progress["approval_id"]
    )

    assert_error(wrong_for_progress, 404, "not_found", NOT_FOUND)
    assert_error(wrong_for_focus_day, 404, "not_found", NOT_FOUND)
    assert (
        focus_day.snapshot(both, "alice"),
        progress.snapshot(both, "alice"),
    ) == before


# Expiry


def test_an_expired_approval_is_a_412_and_books_nothing(
    both: Api, op: Operation
) -> None:
    proposal = op.propose(both, alice(both))
    before = op.snapshot(both, "alice")
    calls = provider_calls()

    both.clock.advance(minutes=31)
    response = op.confirmed(both, alice(both), proposal)

    assert_error(response, 412, "precondition_failed", EXPIRED)
    assert op.snapshot(both, "alice") == before
    assert provider_calls() == calls


def test_an_approval_is_good_until_it_expires(both: Api, op: Operation) -> None:
    proposal = op.propose(both, alice(both))

    both.clock.advance(minutes=29)

    assert op.confirmed(both, alice(both), proposal).status_code == 200


# Sessions


def test_signing_out_cancels_that_sessions_approvals(both: Api, op: Operation) -> None:
    s1 = alice(both)
    proposal = op.propose(both, s1)
    before = op.snapshot(both, "alice")
    s2 = new_session(both, "alice")

    assert both.client.post("/auth/logout", headers=s1.headers).status_code == 204
    response = op.confirmed(both, s2, proposal)

    assert_error(response, 404, "not_found", NOT_FOUND)
    assert op.snapshot(both, "alice") == before


def test_signing_out_of_one_session_leaves_the_others_and_logout_all_cancels_all(
    both: Api, op: Operation
) -> None:
    s1 = alice(both)
    s2, s3 = new_session(both, "alice"), new_session(both, "alice")
    on_s1 = op.propose(both, s1)
    on_s2 = op.propose(both, s2)
    also_on_s2 = op.propose(both, s2)
    on_s3 = op.propose(both, s3)

    assert both.client.post("/auth/logout", headers=s1.headers).status_code == 204
    # Sign-out only affects its own session's approvals.
    assert op.confirmed(both, s2, on_s2).status_code == 200
    before = op.snapshot(both, "alice")

    assert both.client.post("/auth/logout-all", headers=s3.headers).status_code == 204
    s4 = new_session(both, "alice")

    for stale in (on_s1, also_on_s2, on_s3):
        assert_error(op.confirmed(both, s4, stale), 404, "not_found", NOT_FOUND)
    assert op.snapshot(both, "alice") == before


def test_logout_all_leaves_another_users_approvals(both: Api, op: Operation) -> None:
    # Progress needs a plan for B's day too; B only proposes and confirms.
    proposal_for_bob = BOB_OPERATION.propose(both, bob(both))
    on_alice = op.propose(both, alice(both))

    assert (
        both.client.post("/auth/logout-all", headers=alice(both).headers).status_code
        == 204
    )

    assert_error(
        op.confirmed(both, new_session(both, "alice"), on_alice),
        404,
        "not_found",
        NOT_FOUND,
    )
    assert BOB_OPERATION.confirmed(both, bob(both), proposal_for_bob).status_code == 200


BOB_OPERATION = FocusDayOperation()


# Connections


@pytest.mark.parametrize("provider", ["trello", "google_calendar", "dropbox"])
def test_disconnecting_any_provider_cancels_the_approvals(
    both: Api, op: Operation, provider: Provider
) -> None:
    proposal = op.propose(both, alice(both))
    before = op.snapshot(both, "alice")

    assert both.delete("alice", provider).status_code == 200
    # Connect again, as the user would, so the 404 is the approval's and not
    # a missing connection's.
    assert both.connect("alice", provider).status_code == 200
    response = op.confirmed(both, alice(both), proposal)

    assert_error(response, 404, "not_found", NOT_FOUND)
    assert op.snapshot(both, "alice") == before


def test_disconnecting_dropbox_cancels_a_focus_day_approval(both: Api) -> None:
    operation = FocusDayOperation()
    proposal = operation.propose(both, alice(both))
    calls = provider_calls()

    assert both.delete("alice", "dropbox").status_code == 200
    response = operation.confirmed(both, alice(both), proposal)

    assert_error(response, 404, "not_found", NOT_FOUND)
    assert operation.snapshot(both, "alice")[0] == {}
    assert provider_calls() == calls


def test_disconnecting_cancels_every_session_and_only_that_users_approvals(
    both: Api, op: Operation
) -> None:
    s2 = new_session(both, "alice")
    on_s1 = op.propose(both, alice(both))
    on_s2 = op.propose(both, s2)
    bobs = BOB_OPERATION.propose(both, bob(both))

    assert both.delete("alice", "dropbox").status_code == 200

    assert_error(op.confirmed(both, alice(both), on_s1), 404, "not_found", NOT_FOUND)
    assert_error(op.confirmed(both, s2, on_s2), 404, "not_found", NOT_FOUND)
    assert BOB_OPERATION.confirmed(both, bob(both), bobs).status_code == 200


def test_reconnecting_changes_the_connections_and_is_a_412(
    both: Api, op: Operation
) -> None:
    proposal = op.propose(both, alice(both))
    before = op.snapshot(both, "alice")
    old = both.record("alice", "google_calendar")
    assert old is not None

    assert both.connect("alice", "google_calendar").status_code == 200
    new = both.record("alice", "google_calendar")
    assert new is not None and new.id != old.id
    calls = provider_calls()
    response = op.confirmed(both, alice(both), proposal)

    assert_error(response, 412, "precondition_failed", CONNECTIONS_CHANGED)
    assert op.snapshot(both, "alice") == before
    assert provider_calls() == calls


def test_a_new_proposal_after_reconnecting_confirms(both: Api, op: Operation) -> None:
    stale = op.propose(both, alice(both))
    assert both.connect("alice", "google_calendar").status_code == 200

    assert op.confirmed(both, alice(both), stale).status_code == 412
    fresh = op.propose(both, alice(both))

    assert op.confirmed(both, alice(both), fresh).status_code == 200


def test_another_users_reconnect_changes_nothing_for_me(
    both: Api, op: Operation
) -> None:
    proposal = op.propose(both, alice(both))

    assert both.connect("bob", "google_calendar").status_code == 200

    assert op.confirmed(both, alice(both), proposal).status_code == 200


# What the owner reviewed


def test_a_confirm_that_differs_from_the_proposal_is_a_412_and_keeps_the_approval(
    both: Api, op: Operation
) -> None:
    proposal = op.propose(both, alice(both))
    before = op.snapshot(both, "alice")
    edited = op.confirm(proposal, proposal["approval_id"]) | {"day": "2026-12-02"}
    edited_actions = edited.get("actions")
    if edited_actions is not None:
        edited["day"] = DAY
        edited["actions"] = edited_actions[:-1]

    response = op.post(both, alice(both), edited)

    assert_error(
        response,
        412,
        "precondition_failed",
        "The request changed since you reviewed this plan",
    )
    assert op.snapshot(both, "alice") == before
    assert op.confirmed(both, alice(both), proposal).status_code == 200


def test_a_confirm_needs_its_approval_id(both: Api, op: Operation) -> None:
    proposal = op.propose(both, alice(both))
    body = op.confirm(proposal, proposal["approval_id"])
    del body["approval_id"]
    before = op.snapshot(both, "alice")

    response = op.post(both, alice(both), body)

    assert response.status_code == 422
    assert [d["field"] for d in response.json()["error"]["details"]] == ["approval_id"]
    assert op.snapshot(both, "alice") == before
    # The proposal's approval was not touched.
    assert op.confirmed(both, alice(both), proposal).status_code == 200


def test_an_approval_id_without_confirm_is_a_422(both: Api, op: Operation) -> None:
    proposal = op.propose(both, alice(both))
    body = op.request() | {"approval_id": proposal["approval_id"]}

    response = op.post(both, alice(both), body)

    assert response.status_code == 422
    assert [d["field"] for d in response.json()["error"]["details"]] == ["approval_id"]


# Replay bound to connections


def failed_doc_write(rig: Api) -> dict[str, Any]:
    """A focus day whose events are booked but whose doc write fails: the
    response A replays."""
    Accounts("alice").storage.failures.fail("replace", ProviderUnavailableError("down"))
    operation = FocusDayOperation()
    proposal = operation.propose(rig, alice(rig))
    response = operation.confirmed(rig, alice(rig), proposal)
    assert response.status_code == 502, response.text
    body: dict[str, Any] = response.json()
    assert body["failed_step"] == "write_standup_doc"
    assert body["status"] == "partial"
    assert body["created"]
    return body


def replay_of(body: dict[str, Any]) -> dict[str, Any]:
    return {
        "day": DAY,
        "confirm": True,
        "replay": {
            "plan": body["plan"],
            "created": body["created"],
            "connection_ids": body["connection_ids"],
        },
    }


def test_control_a_replay_with_unchanged_connections_succeeds(both: Api) -> None:
    failed = failed_doc_write(both)
    assert set(failed["connection_ids"]) == {"trello", "google_calendar", "dropbox"}

    response = FocusDayOperation().post(both, alice(both), replay_of(failed))

    assert response.status_code == 200, response.text
    assert response.json()["created"] == failed["created"]
    assert f"/standup-{DAY}.md" in Accounts("alice").storage.files


def test_a_replay_after_disconnecting_and_reconnecting_dropbox_is_a_412(
    both: Api,
) -> None:
    failed = failed_doc_write(both)
    assert both.delete("alice", "dropbox").status_code == 200
    assert both.connect("alice", "dropbox").status_code == 200
    calls = provider_calls()
    accounts = Accounts("alice")
    events = dict(accounts.calendar.events)

    response = FocusDayOperation().post(both, alice(both), replay_of(failed))

    assert_error(
        response,
        412,
        "precondition_failed",
        "Your connections changed since this run; propose the day again",
    )
    # Nothing was called: no calendar `get`, no storage write.
    assert provider_calls() == calls
    assert accounts.calendar.events == events
    assert f"/standup-{DAY}.md" not in accounts.storage.files


@pytest.mark.parametrize("provider", ["trello", "google_calendar"])
def test_a_replay_after_reconnecting_any_provider_is_a_412(
    both: Api, provider: Provider
) -> None:
    failed = failed_doc_write(both)
    assert both.connect("alice", provider).status_code == 200
    calls = provider_calls()

    response = FocusDayOperation().post(both, alice(both), replay_of(failed))

    assert response.status_code == 412, response.text
    assert response.json()["failed_step"] == "validate"
    assert provider_calls() == calls


def test_a_replay_naming_another_users_connections_is_a_412(both: Api) -> None:
    failed = failed_doc_write(both)
    # B's connections are not A's, whatever the replay says.
    bobs = connection_ids(both, "bob")
    calls = provider_calls()

    response = FocusDayOperation().post(
        both,
        alice(both),
        replay_of(failed)
        | {"replay": replay_of(failed)["replay"] | {"connection_ids": bobs}},
    )

    assert response.status_code == 412, response.text
    assert provider_calls() == calls


@pytest.mark.parametrize(
    "change",
    [
        lambda ids: {p: i for p, i in ids.items() if p != "dropbox"},
        lambda ids: {},
    ],
    ids=["missing-provider", "empty"],
)
def test_a_replay_missing_a_connection_is_a_412(both: Api, change: Any) -> None:
    failed = failed_doc_write(both)
    body = replay_of(failed)
    body["replay"]["connection_ids"] = change(failed["connection_ids"])
    calls = provider_calls()

    response = FocusDayOperation().post(both, alice(both), body)

    assert response.status_code == 412, response.text
    assert provider_calls() == calls


def test_a_replay_must_carry_connection_ids(both: Api) -> None:
    failed = failed_doc_write(both)
    body = replay_of(failed)
    del body["replay"]["connection_ids"]
    calls = provider_calls()

    response = FocusDayOperation().post(both, alice(both), body)

    assert response.status_code == 422, response.text
    assert [d["field"] for d in response.json()["error"]["details"]] == [
        "replay.connection_ids"
    ]
    assert provider_calls() == calls


def test_responses_name_the_connections_a_replay_needs(both: Api) -> None:
    failed = failed_doc_write(both)

    assert failed["connection_ids"] == connection_ids(both, "alice")
    # Only a run that got as far as the providers reports them.
    refused = FocusDayOperation().with_approval(
        both,
        alice(both),
        {"plan": failed["plan"]},
        str(uuid.uuid4()),
    )
    assert refused.json()["connection_ids"] is None


# The store is down


def memory_store(rig: Api) -> InMemoryStateStore:
    store = rig.app.state.store
    if not isinstance(store, InMemoryStateStore):
        pytest.skip("failures are injected into the in-memory store")
    return store


def test_a_proposal_that_cannot_save_its_approval_fails_retryably(
    both: Api, op: Operation
) -> None:
    store = memory_store(both)
    store.failures.fail("create_approval", StoreError("down"))

    response = op.post(both, alice(both), op.request())

    assert response.status_code == 500
    body = response.json()
    assert body["status"] == "failed"
    assert body["error"]["code"] == "internal_error"
    assert body["error"]["retryable"] is True
    assert body["failed_step"] == (
        "plan" if op.path.endswith("focus-day") else "validate"
    )
    assert "approval_id" not in body
    assert op.propose(both, alice(both))["approval_id"]  # and a retry works


def test_a_confirm_that_cannot_check_its_approval_changes_nothing(
    both: Api, op: Operation
) -> None:
    store = memory_store(both)
    proposal = op.propose(both, alice(both))
    before = op.snapshot(both, "alice")
    calls = provider_calls()
    store.failures.fail("take_approval", StoreError("down"))

    response = op.confirmed(both, alice(both), proposal)

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert response.json()["error"]["retryable"] is True
    assert op.snapshot(both, "alice") == before
    assert provider_calls() == calls
    # Nothing was used up, so the same confirm can be sent again.
    assert op.confirmed(both, alice(both), proposal).status_code == 200
