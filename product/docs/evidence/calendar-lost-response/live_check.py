"""RFD Test B (#190): retry after Google's reply to a create is lost.

Run from product/, with the token file of a *test* Google account:

    PYTHONPATH=. uv run python docs/evidence/calendar-lost-response/live_check.py run TOKEN
    PYTHONPATH=. uv run python docs/evidence/calendar-lost-response/live_check.py delete TOKEN

`run` books through the app with the real calendar connector, team5-calendar
and Google Calendar. Sign-in, tracker and storage are the test suite's fakes.
The fault sits below team5-calendar: Google answers the second insert, and
only then does the HTTP client raise TimeoutError. `run` writes
transcript.json beside this file; `delete` removes the events it lists.
"""

import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httplib2
import httpx
from calendar_contract import CalendarError, ErrorCode
from fastapi.testclient import TestClient
from google.oauth2.credentials import Credentials
from team5_calendar import create_calendar_service
from tests import app_support

from ospsd_team4_product.connections.connector import PROVIDERS, TokenSet
from ospsd_team4_product.connectors.google_calendar import (
    CALENDAR_EVENTS_SCOPE,
    GoogleCalendarConnector,
)

TRANSCRIPT = Path(__file__).with_name("transcript.json")
ZONE = ZoneInfo("America/New_York")
REPLAY_DAY, RECONFIRM_DAY = "2026-12-21", "2026-12-22"

mode, token_file = sys.argv[1], Path(sys.argv[2])
reader = create_calendar_service(token_file=token_file)


def events(day: str) -> list[dict[str, str]]:
    start = datetime.fromisoformat(day).replace(tzinfo=ZONE)
    found = reader.list_upcoming(start, start + timedelta(days=1))
    return [
        {"id": e.id, "title": e.title, "start": str(e.start), "end": str(e.end)}
        for e in found
    ]


def delete() -> None:
    for day in json.loads(TRANSCRIPT.read_text())["days"].values():
        for event in day["events_at_end"]:
            try:
                reader.delete(event["id"])
                print("deleted", event["id"], event["title"])
            except CalendarError as exc:
                if exc.code != ErrorCode.NOT_FOUND:
                    raise
                print("already gone", event["id"])


class LostResponse:
    """Drops Google's reply to the `lose`-th insert after arming."""

    def __init__(self) -> None:
        self.inserts: list[dict[str, Any]] = []
        self.lose = 0
        self._real = httplib2.Http.request
        fault = self

        def request(http: Any, uri: str, method: str = "GET", *a: Any, **k: Any) -> Any:
            response, content = fault._real(http, uri, method, *a, **k)
            if method != "POST" or "/calendars/primary/events" not in uri:
                return response, content
            lost = len(fault.inserts) + 1 == fault.lose
            fault.inserts.append(
                {
                    "google_status": response.status,
                    "event_id": json.loads(content).get("id"),
                    "response_lost": lost,
                }
            )
            if lost:
                raise TimeoutError("timed out")
            return response, content

        httplib2.Http.request = request

    def arm(self, lose: int) -> None:
        self.inserts, self.lose = [], lose


def real_connector() -> tuple[GoogleCalendarConnector, TokenSet]:
    """The product's connector, holding the test account's grant."""
    info = json.loads(token_file.read_text())
    connector = GoogleCalendarConnector(
        client_id=info["client_id"],
        client_secret=info["client_secret"],
        redirect_uri="http://127.0.0.1/unused",
        http=httpx.Client(timeout=10),
    )
    grant = Credentials.from_authorized_user_info(info)
    expiry = grant.expiry.replace(tzinfo=ZoneInfo("UTC"))
    scopes = frozenset({CALENDAR_EVENTS_SCOPE})
    stale = TokenSet(grant.token, grant.refresh_token, expiry, scopes)
    return connector, connector.refresh(stale)


def run() -> None:
    for day in (REPLAY_DAY, RECONFIRM_DAY):
        if found := events(day):
            sys.exit(f"{day} is not empty ({len(found)} events); nothing was booked")

    os.environ.update(app_support.FAKES)
    from ospsd_team4_product.main import app

    connector, tokens = real_connector()
    fake = app_support.reset().google_calendar
    fake.build = lambda _tokens, settings, hooks=None: connector.build(  # type: ignore[assignment,method-assign]
        tokens, settings
    )
    fault = LostResponse()
    days: dict[str, Any] = {}

    with TestClient(app) as client:
        app_support.bind_clock(app)
        session = app_support.sign_in(app)
        app_support.connect_all(app, session.user_id, "tyler")
        client.headers.update(session.headers)

        def send(name: str, body: dict[str, Any], lose: int = 0) -> Any:
            fault.arm(lose)
            response = client.post("/v1/focus-day", json=body)
            record = days.setdefault(body["day"], {"calls": []})
            record["calls"].append(
                {
                    "call": name,
                    "http_status": response.status_code,
                    "response": response.json(),
                    "google_inserts": fault.inserts,
                    "events_on_calendar": events(body["day"]),
                }
            )
            record["events_at_end"] = record["calls"][-1]["events_on_calendar"]
            TRANSCRIPT.write_text(
                json.dumps({"lost_insert": 2, "days": days}, indent=2) + "\n"
            )
            result = response.json()
            error = result.get("error") or {}
            print(
                body["day"], name, response.status_code, result.get("status"),
                {k: error.get(k) for k in ("code", "retryable", "may_have_applied")},
                "created:", len(result.get("created") or {}),
                "on calendar:", len(record["events_at_end"]),
            )  # fmt: skip
            return result

        def confirm(body: dict[str, Any], proposal: dict[str, Any]) -> dict[str, Any]:
            return body | {
                "confirm": True,
                "approved_plan": proposal["plan"],
                "approval_id": proposal["approval_id"],
            }

        window = {"start": "09:00", "end": "17:00"}
        for day in (REPLAY_DAY, RECONFIRM_DAY):
            body = {
                "day": day,
                "timezone": "America/New_York",
                "working_window": window,
                "default_minutes": 90,
            }
            approved = confirm(body, send("propose", body))
            failed = send("confirm, reply to insert 2 lost", approved, lose=2)
            if day == REPLAY_DAY:
                replay = {k: failed[k] for k in ("plan", "created", "connection_ids")}
                assert set(replay["connection_ids"]) == set(PROVIDERS)
                send("replay", body | {"confirm": True, "replay": replay})
            else:
                send("same confirm again", approved)
                again = send("propose again", body)
                send("confirm the new proposal", confirm(body, again))


if __name__ == "__main__":
    {"run": run, "delete": delete}[mode]()
