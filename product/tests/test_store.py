"""The state store.

The behavior tests run on both implementations: the Postgres store (needs
TEST_STATE_DB_URL, see conftest.py) and the in-memory fake, so the fake used
by the focus-day tests and the disposable environment follows the same rules.
Restart, concurrency and constraint tests need Postgres only.

Every record is keyed by a user ID. `tyler`, `alice` and `bob` are users the
tests create (Postgres has a foreign key to `users`).
"""

import threading
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta, timezone

import psycopg
import pytest

from ospsd_team4_product.auth.store import PostgresAuthStore
from ospsd_team4_product.fakes import InMemoryStateStore
from ospsd_team4_product.store import (
    CalendarBlock,
    PlanBlock,
    PostgresStateStore,
    ProgressEntry,
    StateStore,
    StoreError,
    UserBusy,
)

DAY = date(2026, 11, 19)
NEXT_DAY = date(2026, 11, 20)
AT = datetime(2026, 11, 19, 15, 30, tzinfo=UTC)

# Display names of the in-memory store's users (UUIDs never repeat, so tests
# cannot see each other's).
NAMES: dict[uuid.UUID, str] = {}


def block(
    issue_id: str, start_hour: int = 9, event: str | None = None
) -> CalendarBlock:
    return CalendarBlock(
        issue_id=issue_id,
        title=f"Work on {issue_id}",
        start=f"2026-11-19T{start_hour:02d}:00:00-05:00",
        end=f"2026-11-19T{start_hour:02d}:45:00-05:00",
        event_id=event or f"event-{issue_id}",
    )


def entry(
    user_id: uuid.UUID,
    issue_id: str = "card-1",
    percent: int = 25,
    *,
    day: date = DAY,
    applied: bool = False,
) -> ProgressEntry:
    return ProgressEntry(
        user_id=user_id,
        day=day,
        issue_id=issue_id,
        remaining_percent=percent,
        recorded_at=AT,
        applied=applied,
    )


@pytest.fixture(params=["postgres", "memory"])
def store(request: pytest.FixtureRequest) -> Iterator[StateStore]:
    if request.param == "memory":
        yield InMemoryStateStore(display_names=NAMES.__getitem__)
        return
    url: str = request.getfixturevalue("postgres_url")
    postgres = PostgresStateStore.connect(url)
    yield postgres
    postgres.close()


def make_user(store: StateStore, name: str) -> uuid.UUID:
    """A user who can own state (Postgres has a foreign key to `users`)."""
    if isinstance(store, PostgresStateStore):
        return PostgresAuthStore(store.pool).upsert_user(f"user_{name}", name).id
    user_id = uuid.uuid4()
    NAMES[user_id] = name
    return user_id


@pytest.fixture
def tyler(store: StateStore) -> uuid.UUID:
    return make_user(store, "Tyler")


@pytest.fixture
def alice(store: StateStore) -> uuid.UUID:
    return make_user(store, "Alice")


@pytest.fixture
def bob(store: StateStore) -> uuid.UUID:
    return make_user(store, "Bob")


# Approved plans


def test_saved_plan_reads_back_in_order(store: StateStore, tyler: uuid.UUID) -> None:
    blocks = [block("card-2", 9), block("card-1", 10)]

    store.save_plan(tyler, DAY, blocks)

    assert store.get_plan(tyler, DAY) == tuple(blocks)


def test_missing_plan_is_none_and_an_empty_plan_is_empty(
    store: StateStore, tyler: uuid.UUID
) -> None:
    assert store.get_plan(tyler, DAY) is None

    store.save_plan(tyler, DAY, [])

    assert store.get_plan(tyler, DAY) == ()


def test_saving_again_replaces_the_plan(store: StateStore, tyler: uuid.UUID) -> None:
    store.save_plan(tyler, DAY, [block("card-1"), block("card-2", 10)])
    store.save_plan(tyler, DAY, [block("card-3", 11)])

    assert store.get_plan(tyler, DAY) == (block("card-3", 11),)
    assert store.find_plans_with_issue("card-1") == []


def test_a_failed_save_keeps_the_previous_plan(
    store: StateStore, tyler: uuid.UUID
) -> None:
    store.save_plan(tyler, DAY, [block("card-1")])

    # card-2 twice: rejected partway through (by a constraint in Postgres).
    with pytest.raises(StoreError) as raised:
        store.save_plan(
            tyler, DAY, [block("card-2"), block("card-3", 10), block("card-2", 11)]
        )

    assert str(raised.value) == "The plan could not be saved"
    assert store.get_plan(tyler, DAY) == (block("card-1"),)


def test_find_plans_with_issue_newest_day_first_with_owner_names(
    store: StateStore, tyler: uuid.UUID, alice: uuid.UUID, bob: uuid.UUID
) -> None:
    store.save_plan(tyler, DAY, [block("card-1", 9, "e1")])
    store.save_plan(bob, NEXT_DAY, [block("card-2"), block("card-1", 10, "e2")])
    store.save_plan(alice, NEXT_DAY, [block("card-1", 11, "e3")])
    store.save_plan(tyler, NEXT_DAY, [block("card-9")])

    assert store.find_plans_with_issue("card-1") == [
        PlanBlock(alice, "Alice", NEXT_DAY, block("card-1", 11, "e3")),
        PlanBlock(bob, "Bob", NEXT_DAY, block("card-1", 10, "e2")),
        PlanBlock(tyler, "Tyler", DAY, block("card-1", 9, "e1")),
    ]
    assert store.find_plans_with_issue("card-404") == []


def test_same_day_owner_is_the_latest_save(
    store: StateStore, alice: uuid.UUID, bob: uuid.UUID
) -> None:
    store.save_plan(alice, DAY, [block("card-1", 9, "e1")])
    store.save_plan(bob, DAY, [block("card-1", 10, "e2")])

    owners = [match.user_id for match in store.find_plans_with_issue("card-1")]
    assert owners == [bob, alice]


def test_delete_plans_deletes_only_that_users_plans(
    store: StateStore, alice: uuid.UUID, bob: uuid.UUID
) -> None:
    store.save_plan(alice, DAY, [block("card-1")])
    store.save_plan(alice, NEXT_DAY, [block("card-2")])
    store.save_plan(bob, DAY, [block("card-3")])

    store.delete_plans(alice)

    assert store.get_plan(alice, DAY) is None
    assert store.get_plan(alice, NEXT_DAY) is None
    assert store.get_plan(bob, DAY) == (block("card-3"),)


# Remaining share


@pytest.mark.parametrize("percent", [0, 101, -1, True])
def test_set_remaining_rejects_values_outside_1_to_100(
    store: StateStore, tyler: uuid.UUID, percent: int
) -> None:
    with pytest.raises(ValueError, match="1 to 100"):
        store.set_remaining(tyler, "card-1", percent)

    assert store.get_remaining(tyler) == {}


@pytest.mark.parametrize("percent", [1, 100])
def test_set_remaining_accepts_1_and_100(
    store: StateStore, tyler: uuid.UUID, percent: int
) -> None:
    store.set_remaining(tyler, "card-1", percent)

    assert store.get_remaining(tyler) == {"card-1": percent}


def test_remaining_is_updated_and_cleared(store: StateStore, tyler: uuid.UUID) -> None:
    store.set_remaining(tyler, "card-1", 50)
    store.set_remaining(tyler, "card-2", 75)
    store.set_remaining(tyler, "card-1", 25)

    assert store.get_remaining(tyler) == {"card-1": 25, "card-2": 75}

    store.clear_remaining(tyler, "card-1")
    store.clear_remaining(tyler, "card-404")

    assert store.get_remaining(tyler) == {"card-2": 75}


# Completion log


def test_logging_the_same_entry_twice_keeps_one_with_the_second_value(
    store: StateStore, tyler: uuid.UUID
) -> None:
    store.log_progress(entry(tyler, percent=50))
    store.log_progress(entry(tyler, percent=0, applied=True))

    assert store.get_log(tyler, DAY) == [entry(tyler, percent=0, applied=True)]


def test_log_is_per_day_ordered_by_issue(store: StateStore, tyler: uuid.UUID) -> None:
    store.log_progress(entry(tyler, issue_id="card-2"))
    store.log_progress(entry(tyler, issue_id="card-1", percent=0))
    store.log_progress(entry(tyler, issue_id="card-3", day=NEXT_DAY))

    assert store.get_log(tyler, DAY) == [
        entry(tyler, issue_id="card-1", percent=0),
        entry(tyler, issue_id="card-2"),
    ]
    assert store.get_log(tyler, date(2026, 1, 1)) == []


def test_mark_applied(store: StateStore, tyler: uuid.UUID, bob: uuid.UUID) -> None:
    store.log_progress(entry(tyler))

    assert store.mark_applied(tyler, DAY, "card-1") is True
    assert store.get_log(tyler, DAY) == [entry(tyler, applied=True)]
    assert store.mark_applied(tyler, DAY, "card-404") is False
    assert store.mark_applied(bob, DAY, "card-1") is False


def test_recorded_at_comes_back_as_the_same_instant(
    store: StateStore, tyler: uuid.UUID
) -> None:
    new_york = timezone(timedelta(hours=-5))
    store.log_progress(
        ProgressEntry(
            tyler, DAY, "card-1", 10, datetime(2026, 11, 19, 10, 30, tzinfo=new_york)
        )
    )

    [logged] = store.get_log(tyler, DAY)

    assert logged.recorded_at == AT
    assert logged.recorded_at.utcoffset() == timedelta(0)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"remaining_percent": 101}, "0 to 100"),
        ({"remaining_percent": -1}, "0 to 100"),
        # Naive on purpose: the entry must reject it.
        ({"recorded_at": AT.replace(tzinfo=None)}, "time zone"),
    ],
)
def test_progress_entry_rejects_bad_values(
    change: dict[str, object], message: str
) -> None:
    values: dict[str, object] = {
        "user_id": uuid.uuid4(),
        "day": DAY,
        "issue_id": "card-1",
        "remaining_percent": 0,
        "recorded_at": AT,
    }
    with pytest.raises(ValueError, match=message):
        ProgressEntry(**(values | change))  # type: ignore[arg-type]


# Users never see each other's rows


def test_reads_are_scoped_to_the_user(
    store: StateStore, alice: uuid.UUID, bob: uuid.UUID
) -> None:
    store.save_plan(alice, DAY, [block("card-a")])
    store.set_remaining(alice, "card-a", 40)
    store.log_progress(entry(alice, "card-a", 40))
    store.mark_applied(alice, DAY, "card-a")

    # B reads nothing A saved: same day, same issue.
    assert store.get_plan(bob, DAY) is None
    assert store.get_remaining(bob) == {}
    assert store.get_log(bob, DAY) == []
    assert store.get_plan(alice, DAY) == (block("card-a"),)
    assert store.get_remaining(alice) == {"card-a": 40}
    assert store.get_log(alice, DAY) == [entry(alice, "card-a", 40, applied=True)]


def test_writes_by_one_user_never_change_another_users_rows(
    store: StateStore, alice: uuid.UUID, bob: uuid.UUID
) -> None:
    store.save_plan(alice, DAY, [block("card-a")])
    store.set_remaining(alice, "card-a", 40)
    store.log_progress(entry(alice, "card-a", 40))

    store.save_plan(bob, DAY, [block("card-b")])
    store.set_remaining(bob, "card-a", 10)
    store.log_progress(entry(bob, "card-a", 10))
    store.clear_remaining(bob, "card-a")

    assert store.get_plan(alice, DAY) == (block("card-a"),)
    assert store.get_remaining(alice) == {"card-a": 40}
    assert store.get_log(alice, DAY) == [entry(alice, "card-a", 40)]


# The per-user write lock


def test_a_second_write_by_the_same_user_is_refused_while_one_runs(
    store: StateStore, alice: uuid.UUID, bob: uuid.UUID
) -> None:
    with store.user_write_lock(alice):
        with pytest.raises(UserBusy), store.user_write_lock(alice):
            pytest.fail("the lock was taken twice")
        # Another user is not blocked, and the store still works.
        with store.user_write_lock(bob):
            store.save_plan(alice, DAY, [block("card-1")])


def test_the_lock_is_released_when_the_block_ends_or_fails(
    store: StateStore, alice: uuid.UUID
) -> None:
    with store.user_write_lock(alice):
        pass
    with pytest.raises(RuntimeError), store.user_write_lock(alice):
        raise RuntimeError("the operation failed")

    with store.user_write_lock(alice):
        pass


# Postgres only


def test_plan_survives_closing_and_reopening(postgres_url: str) -> None:
    first = PostgresStateStore.connect(postgres_url)
    tyler = make_user(first, "Tyler")
    first.save_plan(tyler, DAY, [block("card-1"), block("card-2", 10)])
    first.close()

    second = PostgresStateStore.connect(postgres_url)
    try:
        assert second.get_plan(tyler, DAY) == (block("card-1"), block("card-2", 10))
    finally:
        second.close()


def test_deleting_a_user_deletes_their_state(postgres_url: str) -> None:
    store = PostgresStateStore.connect(postgres_url)
    try:
        alice = make_user(store, "Alice")
        store.save_plan(alice, DAY, [block("card-1")])
        store.set_remaining(alice, "card-1", 50)
        store.log_progress(entry(alice))

        with psycopg.connect(postgres_url) as conn:
            conn.execute("DELETE FROM users WHERE id = %s", (alice,))

        assert store.get_plan(alice, DAY) is None
        assert store.get_remaining(alice) == {}
        assert store.get_log(alice, DAY) == []
    finally:
        store.close()


def run_concurrently(count: int, work: Callable[[int], None]) -> list[BaseException]:
    """Run `work(i)` for i in range(count) in threads started together."""
    barrier = threading.Barrier(count)
    errors: list[BaseException] = []

    def target(index: int) -> None:
        try:
            barrier.wait()
            work(index)
        except BaseException as exc:  # noqa: BLE001  (reported by the test)
            errors.append(exc)

    threads = [threading.Thread(target=target, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return errors


def test_concurrent_writers_on_separate_connections_converge(
    postgres_url: str,
) -> None:
    """20 stores (standing in for 20 instances) write the same keys at once."""
    stores = [
        PostgresStateStore.connect(postgres_url, min_size=1, max_size=1)
        for _ in range(20)
    ]
    tyler = make_user(stores[0], "Tyler")
    try:

        def work(index: int) -> None:
            store = stores[index]
            store.log_progress(entry(tyler, percent=index))
            store.set_remaining(tyler, "card-1", index + 1)
            store.save_plan(
                tyler, DAY, [block(f"card-{index}-a"), block(f"card-{index}-b", 10)]
            )

        assert run_concurrently(20, work) == []

        reader = stores[0]
        [logged] = reader.get_log(tyler, DAY)
        assert 0 <= logged.remaining_percent < 20
        assert list(reader.get_remaining(tyler)) == ["card-1"]
        # One whole plan from one writer, never a mix of two.
        plan = reader.get_plan(tyler, DAY)
        assert plan is not None
        assert len(plan) == 2
        writer = plan[0].issue_id.removesuffix("-a")
        assert plan == (block(f"{writer}-a"), block(f"{writer}-b", 10))
    finally:
        for store in stores:
            store.close()


def test_instances_starting_together_create_the_tables_once(
    empty_postgres_url: str,
) -> None:
    opened: list[PostgresStateStore] = []

    def work(_: int) -> None:
        opened.append(
            PostgresStateStore.connect(empty_postgres_url, min_size=1, max_size=1)
        )

    try:
        assert run_concurrently(5, work) == []
        tyler = make_user(opened[0], "Tyler")
        opened[0].save_plan(tyler, DAY, [block("card-1")])
        assert opened[4].get_plan(tyler, DAY) == (block("card-1"),)
    finally:
        for store in opened:
            store.close()


def test_the_write_lock_holds_across_instances(postgres_url: str) -> None:
    """Two stores (two instances) share one lock per user."""
    first = PostgresStateStore.connect(postgres_url, min_size=1, max_size=1)
    second = PostgresStateStore.connect(postgres_url, min_size=1, max_size=1)
    try:
        alice = make_user(first, "Alice")
        bob = make_user(first, "Bob")
        with first.user_write_lock(alice):
            with pytest.raises(UserBusy), second.user_write_lock(alice):
                pytest.fail("the lock was taken twice")
            with second.user_write_lock(bob):
                pass
        with second.user_write_lock(alice):
            pass
    finally:
        first.close()
        second.close()


def test_holding_the_write_lock_never_starves_a_one_connection_pool(
    postgres_url: str,
) -> None:
    store = PostgresStateStore.connect(postgres_url, min_size=1, max_size=1)
    try:
        alice = make_user(store, "Alice")
        with store.user_write_lock(alice):
            store.save_plan(alice, DAY, [block("card-1")])
            assert store.get_plan(alice, DAY) == (block("card-1"),)
    finally:
        store.close()


def test_the_write_lock_is_released_when_its_connection_ends(
    postgres_url: str,
) -> None:
    """A crashed instance's lock goes with its connection, so a user is
    never locked out."""
    first = PostgresStateStore.connect(postgres_url, min_size=1, max_size=1)
    second = PostgresStateStore.connect(postgres_url, min_size=1, max_size=1)
    try:
        alice = make_user(first, "Alice")
        with pytest.raises(RuntimeError), first.user_write_lock(alice):
            raise RuntimeError("the instance failed")
        with second.user_write_lock(alice):
            pass
    finally:
        first.close()
        second.close()


LOG_COLUMNS = "progress_log (user_id, day, issue_id, remaining_percent, recorded_at)"


def remaining_zero(user_id: uuid.UUID) -> str:
    return f"INSERT INTO remaining_work VALUES ('{user_id}', 'card-1', 0)"


def log_101(user_id: uuid.UUID) -> str:
    return (
        f"INSERT INTO {LOG_COLUMNS} VALUES"
        f" ('{user_id}', '2026-11-19', 'card-1', 101, now())"
    )


def log_twice(user_id: uuid.UUID) -> str:
    return (
        f"INSERT INTO {LOG_COLUMNS} VALUES"
        f" ('{user_id}', '2026-11-19', 'card-1', 5, now()),"
        f" ('{user_id}', '2026-11-19', 'card-1', 6, now())"
    )


def orphan_block(user_id: uuid.UUID) -> str:
    return (
        "INSERT INTO plan_blocks VALUES"
        f" ('{user_id}', '2026-11-19', 0, 'card-1', 't', 's', 'e', 'ev')"
    )


@pytest.mark.parametrize(
    ("statement", "error"),
    [
        (remaining_zero, psycopg.errors.CheckViolation),
        (log_101, psycopg.errors.CheckViolation),
        (log_twice, psycopg.errors.UniqueViolation),
        (orphan_block, psycopg.errors.ForeignKeyViolation),
    ],
)
def test_rules_are_database_constraints(
    postgres_url: str,
    statement: Callable[[uuid.UUID], str],
    error: type[Exception],
) -> None:
    """The rules hold for any writer, not only through this module."""
    store = PostgresStateStore.connect(postgres_url)
    try:
        tyler = make_user(store, "Tyler")
    finally:
        store.close()
    with psycopg.connect(postgres_url) as conn, pytest.raises(error):
        conn.execute(statement(tyler).encode())


def test_state_rows_need_an_existing_user(postgres_url: str) -> None:
    store = PostgresStateStore.connect(postgres_url)
    try:
        with pytest.raises(StoreError):
            store.set_remaining(uuid.uuid4(), "card-1", 50)
    finally:
        store.close()


def test_operations_fail_with_store_error_once_unavailable(
    postgres_url: str,
) -> None:
    store = PostgresStateStore.connect(postgres_url)
    store.close()

    with pytest.raises(StoreError, match="unavailable"):
        store.get_plan(uuid.uuid4(), DAY)
    with pytest.raises(StoreError, match="could not be saved"):
        store.save_plan(uuid.uuid4(), DAY, [block("card-1")])


def test_unreachable_database_raises_without_the_url() -> None:
    url = "postgresql://focus:sk-SECRET-pw@127.0.0.1:1/focus_day"

    with pytest.raises(StoreError) as raised:
        PostgresStateStore.connect(url)

    assert str(raised.value) == "The state store is unavailable"
    assert "SECRET" not in repr(raised.value)
    assert raised.value.__cause__ is None
