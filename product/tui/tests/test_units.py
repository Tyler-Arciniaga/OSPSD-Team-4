"""Pure pieces: form conversion, state files, time zone, timeline."""

import json
from datetime import date, time
from pathlib import Path
from zoneinfo import ZoneInfo

from focus_day_tui import timeline
from focus_day_tui.client import FocusDayResult, RequestFailure, parse_focus_day
from focus_day_tui.form import BusyRow, FormValues, build_request, to_iso
from focus_day_tui.state import (
    LastRun,
    LocalStateStore,
    Preferences,
    default_state_dir,
)
from focus_day_tui.zones import system_timezone
from tests.bodies import CONNECTION_IDS, OK, PARTIAL, PROPOSED


def values(**overrides: object) -> FormValues:
    base: dict[str, object] = {
        "day": "2026-03-08",
        "window_start": "",
        "window_end": "",
        "block_minutes": "",
        "timezone": "America/New_York",
        "busy": (),
    }
    base.update(overrides)
    return FormValues(**base)  # type: ignore[arg-type]


def test_busy_times_use_the_offset_of_that_day() -> None:
    """2026-03-08 is the US daylight saving switch: 01:00 is -05:00, 03:00 -04:00."""
    body, errors = build_request(
        values(busy=(BusyRow("01:00", "01:30"), BusyRow("03:00", "03:30")))
    )
    assert errors == {}
    assert body is not None
    assert body["busy"] == [
        {"start": "2026-03-08T01:00:00-05:00", "end": "2026-03-08T01:30:00-05:00"},
        {"start": "2026-03-08T03:00:00-04:00", "end": "2026-03-08T03:30:00-04:00"},
    ]


def test_iso_times_have_whole_seconds_and_an_offset() -> None:
    stamp = to_iso(date(2026, 11, 19), time(9, 5), ZoneInfo("Asia/Kolkata"))
    assert stamp == "2026-11-19T09:05:00+05:30"


def test_minutes_are_sent_as_a_number_and_the_range_is_left_to_the_api() -> None:
    body, errors = build_request(values(block_minutes="5000"))
    assert errors == {}
    assert body is not None and body["default_minutes"] == 5000


def test_state_dir_comes_from_the_environment(tmp_path: Path) -> None:
    assert default_state_dir({"FOCUS_DAY_STATE_DIR": str(tmp_path)}) == tmp_path
    assert default_state_dir({}) == Path.home() / ".focus-day"


def test_unreadable_state_files_are_treated_as_empty(tmp_path: Path) -> None:
    store = LocalStateStore(tmp_path)
    (tmp_path / "preferences.json").write_text("{not json")
    (tmp_path / "last-focus-day.json").write_text(json.dumps({"plan": []}))
    assert store.load_preferences() == Preferences()
    assert store.load_last_run() is None


def test_the_last_run_round_trips(tmp_path: Path) -> None:
    store = LocalStateStore(tmp_path / "new")
    run = LastRun({"day": "2026-11-19"}, PARTIAL["plan"], PARTIAL["created"])
    store.save_last_run(run)
    assert store.load_last_run() == run
    store.clear_last_run()
    store.clear_last_run()  # deleting twice is fine
    assert store.load_last_run() is None


def test_system_timezone(tmp_path: Path) -> None:
    link = tmp_path / "localtime"
    link.symlink_to("/var/db/timezone/zoneinfo/Europe/Paris")
    missing = tmp_path / "none"
    assert system_timezone({"TZ": ":Asia/Tokyo"}, link, missing) == "Asia/Tokyo"
    assert system_timezone({}, link, missing) == "Europe/Paris"
    assert system_timezone({}, missing, missing) == "UTC"


def test_a_failure_at_the_doc_step_shows_every_block_booked() -> None:
    body = json.loads(json.dumps(PARTIAL))
    body["created"] = OK["created"]
    body["failed_step"] = "write_standup_doc"
    result = parse_focus_day(502, body)
    assert isinstance(result, FocusDayResult)
    items = timeline.block_items(
        result, date(2026, 11, 19), ZoneInfo("America/New_York")
    )
    assert [item.kind for item in items] == ["booked", "booked", "booked"]


def test_a_proposal_is_parsed_and_one_with_bookings_is_not() -> None:
    result = parse_focus_day(200, PROPOSED)
    assert isinstance(result, FocusDayResult)
    assert result.proposes
    assert result.created == {}
    items = timeline.block_items(
        result, date(2026, 11, 19), ZoneInfo("America/New_York")
    )
    assert [item.kind for item in items] == ["proposed"] * 3

    booked = PROPOSED | {"created": OK["created"]}
    assert isinstance(parse_focus_day(200, booked), RequestFailure)
    assert isinstance(parse_focus_day(502, PROPOSED), RequestFailure)


def test_a_replay_is_confirmed_even_from_a_run_saved_before_confirm() -> None:
    """Runs saved before #90 have no `confirm`, and `approved_plan` must
    never go out with `replay` (a 422)."""
    request = {"day": "2026-11-19", "approved_plan": PARTIAL["plan"]}
    body = LastRun(request, PARTIAL["plan"], PARTIAL["created"]).replay_request()
    assert body == {
        "day": "2026-11-19",
        "confirm": True,
        "replay": {
            "plan": PARTIAL["plan"],
            "created": PARTIAL["created"],
            "connection_ids": {},
        },
    }


def test_titles_cannot_inject_markup() -> None:
    item = timeline.Item("booked", 9 * 60, 10 * 60, "[red]x[/red]")
    rendered = timeline.render(date(2026, 11, 19), "UTC", None, [item])
    assert "\\[red]x" in rendered


def test_a_replay_leaves_out_a_user_name_saved_before_the_service_used_the_session() -> (
    None
):
    request = {"assignee": "tyler", "day": "2026-11-19", "timezone": "UTC", "busy": []}
    body = LastRun(request, PARTIAL["plan"], PARTIAL["created"]).replay_request()
    assert body == {
        "day": "2026-11-19",
        "timezone": "UTC",
        "busy": [],
        "confirm": True,
        "replay": {
            "plan": PARTIAL["plan"],
            "created": PARTIAL["created"],
            "connection_ids": {},
        },
    }


def test_a_run_keeps_the_connections_it_used_for_its_replay(tmp_path: Path) -> None:
    store = LocalStateStore(tmp_path)
    run = LastRun(
        {"day": "2026-11-19"},
        PARTIAL["plan"],
        PARTIAL["created"],
        "user-1",
        CONNECTION_IDS,
    )

    store.save_last_run(run)

    assert store.load_last_run() == run
    assert run.replay_request()["replay"]["connection_ids"] == CONNECTION_IDS


def test_a_run_saved_before_replays_were_bound_to_connections_still_loads(
    tmp_path: Path,
) -> None:
    (tmp_path / "last-focus-day.json").write_text(
        json.dumps(
            {
                "request": {"day": "2026-11-19"},
                "plan": PARTIAL["plan"],
                "created": PARTIAL["created"],
                "user_id": "user-1",
            }
        )
    )

    run = LocalStateStore(tmp_path).load_last_run()

    assert run is not None
    assert run.connection_ids == {}
    # The service refuses it (412), and the day is proposed again.
    assert run.replay_request()["replay"]["connection_ids"] == {}


def test_a_proposal_without_an_approval_is_not_understood() -> None:
    body = {key: value for key, value in PROPOSED.items() if key != "approval_id"}

    assert isinstance(parse_focus_day(200, body), RequestFailure)


def test_a_proposal_and_a_failed_run_carry_what_the_next_request_needs() -> None:
    proposed = parse_focus_day(200, PROPOSED)
    partial = parse_focus_day(502, PARTIAL)

    assert isinstance(proposed, FocusDayResult)
    assert proposed.approval_id == PROPOSED["approval_id"]
    assert isinstance(partial, FocusDayResult)
    assert partial.connection_ids == CONNECTION_IDS
    assert partial.approval_id is None


def test_preferences_saved_with_an_assignee_still_load(tmp_path: Path) -> None:
    store = LocalStateStore(tmp_path)
    (tmp_path / "preferences.json").write_text(
        json.dumps({"assignee": "tyler", "window_start": "08:30", "timezone": "UTC"})
    )
    assert store.load_preferences() == Preferences(window_start="08:30", timezone="UTC")
