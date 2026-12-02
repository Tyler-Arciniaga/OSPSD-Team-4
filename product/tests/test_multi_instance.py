"""Several service instances share one state database (N >= 1).

Each test starts two real service processes (uvicorn, with the in-memory
providers) on different ports, both pointed at the TEST_STATE_DB_URL
database, the way docker-compose.yml runs them. Each process has its own
providers, its own connection pool and no shared memory, so anything one
instance can see that another saved came through the database.

Users, their sessions and their (encrypted) provider connections are written
to that database directly, and both instances use them: a session or a
connection made through one instance works on every other. The connectors
are tests/stateless_connectors.py, whose tokens any process accepts.

The plan an instance saved is also read through a third, independent store,
standing in for instance B's.
"""

import os
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from ospsd_team4_product.auth.service import AuthService
from ospsd_team4_product.auth.store import PostgresAuthStore
from ospsd_team4_product.connections.connector import PROVIDERS, load_connectors
from ospsd_team4_product.connections.crypto import parse_keys
from ospsd_team4_product.connections.service import RepositoryConnectionService
from ospsd_team4_product.connections.store import PostgresConnectionRepository
from ospsd_team4_product.store import PostgresStateStore
from tests import stateless_connectors
from tests.app_support import TEST_KEYS, sign_in
from tests.test_focus_day import FAKES, REQUEST, confirmed, replay_of

PRODUCT = Path(__file__).parents[1]
DAY = date(2026, 11, 18)
STARTUP_SECONDS = 30


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


@dataclass(frozen=True)
class Person:
    user_id: uuid.UUID
    headers: dict[str, str]


@dataclass
class Instance:
    process: subprocess.Popen[bytes]
    client: httpx.Client

    def focus_day(self, body: dict[str, Any], user: Person) -> Any:
        return self.client.post("/v1/focus-day", json=body, headers=user.headers)

    def book(self, body: dict[str, Any], user: Person) -> Any:
        """Propose, then confirm the proposed plan unchanged."""
        proposal = self.focus_day(body, user).json()
        return self.focus_day(
            confirmed(body, proposal["plan"], proposal["approval_id"]), user
        )


def start(url: str) -> Instance:
    port = free_port()
    environ = os.environ | FAKES | stateless_connectors.ENVIRONMENT
    environ["STATE_DB_URL"] = url
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "ospsd_team4_product.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=PRODUCT,
        env=environ,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    client = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10)
    deadline = time.monotonic() + STARTUP_SECONDS
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError(f"instance on port {port} exited at startup")
        try:
            if client.get("/readyz").status_code == 200:
                return Instance(process, client)
        except httpx.TransportError:
            pass
        time.sleep(0.1)
    process.kill()
    raise AssertionError(f"instance on port {port} did not become ready")


@pytest.fixture
def instances(postgres_url: str) -> Iterator[tuple[Instance, Instance]]:
    started: list[Instance] = []
    try:
        started.append(start(postgres_url))
        started.append(start(postgres_url))
        yield started[0], started[1]
    finally:
        for instance in started:
            instance.client.close()
            instance.process.terminate()
            instance.process.wait(timeout=10)


@pytest.fixture
def shared(postgres_url: str) -> Iterator[PostgresStateStore]:
    store = PostgresStateStore.connect(postgres_url)
    yield store
    store.close()


class _App:
    """Just what tests.app_support.sign_in uses, over the shared database."""

    def __init__(self, store: PostgresStateStore) -> None:
        self.state = SimpleNamespace(
            auth=AuthService(PostgresAuthStore(store.pool), clerk=None),  # type: ignore[arg-type]
            clock=lambda: datetime.now(UTC),
        )


def user(shared: PostgresStateStore, name: str) -> Person:
    """Sign `name` in and connect all three providers, through the database
    both instances share."""
    app = _App(shared)
    signed_in = sign_in(app, sub=f"user_{name}", name=name)
    repository = PostgresConnectionRepository(shared.pool, parse_keys(TEST_KEYS))
    connectors = load_connectors(stateless_connectors.ENVIRONMENT_PATHS)
    service = RepositoryConnectionService(repository, connectors)
    for provider in PROVIDERS:
        service.record_connection(
            signed_in.user_id,
            provider,
            stateless_connectors.tokens_for(f"{name}-{provider}"),
        )
    return Person(signed_in.user_id, signed_in.headers)


def test_a_plan_saved_through_one_instance_is_visible_to_another(
    instances: tuple[Instance, Instance], shared: PostgresStateStore
) -> None:
    a, b = instances
    alice, bob = user(shared, "alice"), user(shared, "bob")

    # Bob plans the same cards 8 days later, outside the claim window of
    # alice's plan (a recent plan is a claim), so both plans are saved.
    later = DAY + timedelta(days=8)
    request_b = REQUEST | {"day": later.isoformat(), "busy": []}

    body_a = a.book(REQUEST, alice).json()
    body_b = b.book(request_b, bob).json()

    assert body_a["status"] == body_b["status"] == "ok"
    for person, day, body in ((alice, DAY, body_a), (bob, later, body_b)):
        plan = shared.get_plan(person.user_id, day)
        assert plan is not None
        assert [block.event_id for block in plan] == list(body["created"].values())
    matches = shared.find_plans_with_issue("demo-1")
    assert {match.user_id for match in matches} == {alice.user_id, bob.user_id}
    assert {match.display_name for match in matches} == {"alice", "bob"}


def test_concurrent_saves_through_both_instances_leave_one_whole_plan(
    instances: tuple[Instance, Instance], shared: PostgresStateStore
) -> None:
    a, b = instances
    # A repeated run for the same day must be a replay (check_doc, F5), so
    # the concurrent saves are replays of one run, through both instances.
    # One user runs one write at a time (across instances): each replay
    # either runs whole or is refused with `request_in_progress`.
    tyler = user(shared, "tyler")
    first = a.book(REQUEST, tyler).json()
    replay = replay_of(first)

    with ThreadPoolExecutor(max_workers=10) as pool:
        responses = list(
            pool.map(lambda i: (a, b)[i % 2].focus_day(replay, tyler), range(10))
        )

    refused = [r for r in responses if r.status_code == 409]
    assert all(r.json()["error"]["code"] == "request_in_progress" for r in refused)
    done = [r for r in responses if r.status_code == 200]
    assert done
    assert len(done) + len(refused) == 10
    plan = shared.get_plan(tyler.user_id, DAY)
    assert plan is not None
    assert [block.issue_id for block in plan] == ["demo-1", "demo-2", "demo-3"]
    # Every block comes from the same response: one writer won, whole.
    winners = [r.json()["created"] for r in done]
    assert {block.issue_id: block.event_id for block in plan} in winners


def test_issue_status_on_one_instance_answers_from_a_plan_saved_on_another(
    instances: tuple[Instance, Instance], shared: PostgresStateStore
) -> None:
    a, b = instances

    alice = user(shared, "alice")
    saved = a.book(REQUEST, alice).json()
    response = b.client.get(
        "/v1/issue-status",
        params={"issue_id": "demo-1", "day": "2026-11-18"},
        headers=alice.headers,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "answered"
    assert body["owner"] == "alice"
    block = next(x for x in saved["plan"]["blocks"] if x["issue_id"] == "demo-1")
    assert body["scheduled"] == {"start": block["start"], "end": block["end"]}


def test_a_plan_proposed_on_one_instance_can_be_confirmed_on_another(
    instances: tuple[Instance, Instance], shared: PostgresStateStore
) -> None:
    """Approvals are in the shared database, so any instance can confirm."""
    a, b = instances
    tyler = user(shared, "tyler")

    proposal = a.focus_day(REQUEST, tyler).json()
    body = b.focus_day(
        confirmed(REQUEST, proposal["plan"], proposal["approval_id"]), tyler
    ).json()

    assert proposal["status"] == "proposed"
    assert body["status"] == "ok"
    assert body["plan"] == proposal["plan"]
    plan = shared.get_plan(tyler.user_id, DAY)
    assert plan is not None
    assert [block.event_id for block in plan] == list(body["created"].values())
