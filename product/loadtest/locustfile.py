"""Locust load test for the declared load in docs/LAUNCH.md (10.3).

    uv run --group loadtest locust -f loadtest/locustfile.py --headless \\
        --csv loadtest/.results/run

Stages (one `LoadTestShape`): the declared load (10 users) for 15 minutes,
a burst to 30 users that all arrive at once, then back to 10 users. Every
Locust user has its own seeded token (`python -m loadtest.seed`).

Results are named per operation, so the CSV gives p50/p95/p99 for each:
`GET /v1/me`, `agent task (lookup)`, and so on. A 429 is not a failure: it
is recorded under its own name, `429 rate_limited ...` or `429 agent_busy
...`, after checking its header (`Retry-After-Sec` for agent_busy, `Retry-After` for
rate_limited) and message. Anything else
that is not the expected status is a failure. Rows starting `check:` are
the Section 9 assertions; a breach is a failure.

Settings (environment variables, for a short smoke run):
LOCUST_DECLARED_SECONDS, LOCUST_BURST_SECONDS, LOCUST_AFTER_SECONDS,
LOCUST_DECLARED_USERS, LOCUST_BURST_USERS, LOCUST_BROWSE_EVERY,
LOCUST_AGENT_EVERY, LOCUST_DIRECT_EVERY, LOCUST_CHECK_EVERY, LOCUST_REVIEW_SECONDS,
LOCUST_API_A, LOCUST_API_B, LOCUST_AGENT, LOCUST_TOKENS.

LOCUST_REQUEST_LOG names a CSV file that gets one row per request (time,
stage, name, milliseconds, error). `python -m loadtest.summarize` turns it
into percentiles per stage, with exact nearest-rank values.
"""

import itertools
import json
import os
import random
import re
import time
import uuid
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

from locust import HttpUser, LoadTestShape, constant, events, task
from locust.clients import ResponseContextManager


def setting(name: str, default: float) -> float:
    return float(os.environ.get(f"LOCUST_{name}", default))


DECLARED_SECONDS = setting("DECLARED_SECONDS", 15 * 60)
BURST_SECONDS = setting("BURST_SECONDS", 3 * 60)
AFTER_SECONDS = setting("AFTER_SECONDS", 2 * 60)
DECLARED_USERS = int(setting("DECLARED_USERS", 10))
BURST_USERS = int(setting("BURST_USERS", 30))
# Seconds between activities, per user (docs/LAUNCH.md, "Declared load").
BROWSE_EVERY = setting("BROWSE_EVERY", 10)
AGENT_EVERY = setting("AGENT_EVERY", 180)
DIRECT_EVERY = setting("DIRECT_EVERY", 300)
CHECK_EVERY = setting("CHECK_EVERY", 60)
# How long a person reads a proposal before confirming it. Others can try
# their approval in the meantime.
REVIEW_SECONDS = setting("REVIEW_SECONDS", 20)

APIS = [
    os.environ.get("LOCUST_API_A", "http://127.0.0.1:8001"),
    os.environ.get("LOCUST_API_B", "http://127.0.0.1:8002"),
]
AGENT = os.environ.get("LOCUST_AGENT", "http://127.0.0.1:8003")
TOKENS_FILE = Path(
    os.environ.get("LOCUST_TOKENS", Path(__file__).with_name(".tokens.json"))
)

BUSY_MESSAGE = re.compile(
    r"The planner is busy; nothing was changed\. Try again in (\d+) s\."
)
AGENT_TIMEOUT = 70
API_TIMEOUT = 30

SEEDED: list[dict[str, Any]] = json.loads(TOKENS_FILE.read_text())
NEXT_USER = itertools.count()
# The approval each user is holding between propose and confirm, so that
# another user can try to use it.
OPEN_APPROVALS: dict[str, str] = {}
# A random start so a re-run does not reuse the days of an earlier run.
FIRST_DAY = date(2027, 1, 4) + timedelta(days=random.randrange(0, 600))
# Days for agent previews, far from the days booked directly.
PREVIEW_DAY = date(2029, 1, 1)
STAGE = "declared"


REQUEST_LOG = os.environ.get("LOCUST_REQUEST_LOG")
LOGGED: list[str] = []


def log_request(
    name: str, response_time: float, exception: object, **_: object
) -> None:
    failed = "" if exception is None else "1"
    LOGGED.append(f'{time.time():.3f},{STAGE},"{name}",{response_time:.0f},{failed}\n')


def save_log(**_: object) -> None:
    if REQUEST_LOG:
        with Path(REQUEST_LOG).open("w") as handle:
            handle.write("time,stage,name,ms,error\n")
            handle.writelines(LOGGED)


events.request.add_listener(log_request)
events.quitting.add_listener(save_log)


class Stages(LoadTestShape):
    """Declared load, then a burst of BURST_USERS arriving at once, then the
    declared load again."""

    def tick(self) -> tuple[int, float] | None:
        global STAGE
        elapsed = self.get_run_time()
        if elapsed < DECLARED_SECONDS:
            STAGE = "declared"
            return DECLARED_USERS, DECLARED_USERS
        if elapsed < DECLARED_SECONDS + BURST_SECONDS:
            STAGE = "burst"
            return BURST_USERS, BURST_USERS
        if elapsed < DECLARED_SECONDS + BURST_SECONDS + AFTER_SECONDS:
            STAGE = "after"
            return DECLARED_USERS, BURST_USERS
        return None


class Journeys(HttpUser):
    """One signed-in person with a token of their own. Subclasses choose
    which activities they do."""

    abstract = True
    wait_time = constant(1)
    host = "http://127.0.0.1"
    browses = True
    asks = True
    books = False
    checks = False
    retries = False

    def on_start(self) -> None:
        self.index = next(NEXT_USER)
        self.me = SEEDED[self.index % len(SEEDED)]
        self.name_ = str(self.me["name"])
        self.headers = {"Authorization": f"Bearer {self.me['token']}"}
        self.calls = 0
        self.day = FIRST_DAY
        self.confirmed_day: date | None = None
        now = time.monotonic()
        self.next_browse = now + random.uniform(0, BROWSE_EVERY)
        # A user who arrives in the burst asks the agent straight away.
        self.next_ask = (
            now if STAGE == "burst" else now + random.uniform(0, AGENT_EVERY)
        )
        self.next_book = now + random.uniform(0, min(DIRECT_EVERY, 60))
        self.next_check = now + random.uniform(0, CHECK_EVERY)

    @task
    def step(self) -> None:
        now = time.monotonic()
        if self.browses and now >= self.next_browse:
            self.next_browse = now + BROWSE_EVERY
            self.browse()
        if self.asks and now >= self.next_ask:
            self.next_ask = now + AGENT_EVERY
            self.ask_agent()
        if self.books and now >= self.next_book:
            self.next_book = now + DIRECT_EVERY
            self.book_focus_day()
        if self.checks and now >= self.next_check:
            self.next_check = now + CHECK_EVERY
            self.check_isolation()

    # Requests

    def call(
        self,
        method: str,
        base: str,
        path: str,
        name: str,
        *,
        expect: int = 200,
        timeout: int = API_TIMEOUT,
        **kwargs: Any,
    ) -> tuple[int, Any, dict[str, str]]:
        """One request, recorded as `name`. A 429 is recorded under its own
        name after its header and message are checked; any other status but
        `expect` is a failure."""
        with self.client.request(
            method,
            base + path,
            name=name,
            headers=self.headers,
            timeout=timeout,
            catch_response=True,
            **kwargs,
        ) as response:
            body: Any = None
            try:
                body = response.json()
            except ValueError:
                pass
            if response.status_code == 429:
                judge_429(response, body)
            elif response.status_code == expect:
                response.success()
            else:
                response.failure(f"HTTP {response.status_code}")
            return response.status_code, body, dict(response.headers)

    def browse(self) -> None:
        self.calls += 1
        base = APIS[(self.calls + self.index) % 2]
        path = ["/v1/me", "/v1/connections", None][self.calls % 3]
        if path is None:
            issue = self.me["issues"][0]
            self.call(
                "GET",
                base,
                f"/v1/issue-status?issue_id={issue}",
                "GET /v1/issue-status",
            )
        else:
            self.call("GET", base, path, f"GET {path}")

    def ask_agent(self) -> None:
        kind = random.choices(["lookup", "focus", "progress"], [50, 25, 25])[0]
        issue = random.choice(self.me["issues"])
        if kind == "progress" and self.confirmed_day is None:
            kind = "lookup"  # nothing is planned yet to report progress on
        # A preview needs a day that is not booked. Progress needs one that is.
        if kind == "progress" and self.confirmed_day is not None:
            day = self.confirmed_day.isoformat()
        else:
            day = (PREVIEW_DAY + timedelta(days=random.randrange(300))).isoformat()
        question = {
            "lookup": f"What is the status of {issue}?",
            "focus": f"Plan my focus day for {day}",
            "progress": f"I have 25% left on {issue} for {day}",
        }[kind]
        status, _, headers = self.call(
            "POST",
            AGENT,
            "/v1/agent/messages",
            f"agent task ({kind})",
            json={"question": question},
            timeout=AGENT_TIMEOUT,
        )
        if status == 429 and self.retries:
            wait = float(headers.get("Retry-After-Sec", 5))
            time.sleep(wait)
            self.call(
                "POST",
                AGENT,
                "/v1/agent/messages",
                f"agent task retry ({kind})",
                json={"question": question},
                timeout=AGENT_TIMEOUT,
            )

    def book_focus_day(self) -> None:
        """Propose on one instance and confirm on the other, a different day
        each time, with the Section 9 approval checks in between."""
        self.day += timedelta(days=1)
        day = self.day.isoformat()
        first = APIS[self.index % 2]
        second = APIS[1 - self.index % 2]
        status, proposal, _ = self.call(
            "POST",
            first,
            "/v1/focus-day",
            "POST /v1/focus-day (propose)",
            json={"day": day},
        )
        if status != 200 or not isinstance(proposal, dict):
            return
        approval_id = str(proposal.get("approval_id"))
        plan = proposal.get("plan")
        OPEN_APPROVALS[self.name_] = approval_id

        def confirm(approval: str, name: str, expect: int) -> int:
            result, _, _ = self.call(
                "POST",
                second,
                "/v1/focus-day",
                name,
                expect=expect,
                json={
                    "day": day,
                    "confirm": True,
                    "approval_id": approval,
                    "approved_plan": plan,
                },
            )
            return result

        time.sleep(REVIEW_SECONDS)
        confirm(str(uuid.uuid4()), "check: confirm with an unknown approval", 404)
        others = [v for k, v in OPEN_APPROVALS.items() if k != self.name_]
        if others:
            confirm(
                random.choice(others),
                "check: confirm with another user's approval",
                404,
            )
        if confirm(approval_id, "POST /v1/focus-day (confirm)", 200) == 200:
            self.confirmed_day = self.day
        OPEN_APPROVALS.pop(self.name_, None)

    def check_isolation(self) -> None:
        """User A cannot read user B's data."""
        peers = [row for row in SEEDED if row["name"] != self.name_]
        peer = random.choice(peers)
        base = random.choice(APIS)
        issue = peer["issues"][0]
        status, body, _ = self.call(
            "GET",
            base,
            f"/v1/issue-status?issue_id={issue}",
            "check: another user's issue is not found",
            expect=404,
        )
        if status == 404 and f"Task {issue}" in json.dumps(body):
            self.breach("check: another user's issue is not found", "title leaked")
        status, context, _ = self.call(
            "GET", base, "/v1/agent-context", "check: agent-context is the user's own"
        )
        leaked = [v for k, v in OPEN_APPROVALS.items() if k != self.name_]
        if status == 200 and any(v in json.dumps(context) for v in leaked):
            self.breach("check: agent-context is the user's own", "approval leaked")

    def breach(self, name: str, reason: str) -> None:
        self.environment.events.request.fire(
            request_type="CHECK",
            name=f"BREACH {name}",
            response_time=0,
            response_length=0,
            exception=AssertionError(reason),
            context={},
        )


def judge_429(response: ResponseContextManager, body: Any) -> None:
    """Record a 429 under its own name, after checking it is a clear one."""
    code = body.get("error", {}).get("code") if isinstance(body, dict) else None
    name = response.request_meta["name"]
    header = "Retry-After-Sec" if code == "agent_busy" else "Retry-After"
    retry_after = response.headers.get(header, "")
    message = body.get("error", {}).get("message", "") if code else ""
    clear = retry_after.isdigit() and int(retry_after) > 0 and bool(message)
    if code == "agent_busy":
        match = BUSY_MESSAGE.fullmatch(message)
        clear = clear and match is not None and match.group(1) == retry_after
    if code in ("agent_busy", "rate_limited") and clear:
        cast(dict[str, Any], response.request_meta)["name"] = f"429 {code}: {name}"
        response.success()
    else:
        response.failure(f"unclear 429 (code {code!r})")


class JourneyUser(Journeys):
    """The declared load: browse, ask the agent, propose and confirm a focus
    day, and the Section 9 checks."""

    weight = 8
    books = True
    checks = True


class BrowseUser(Journeys):
    """Only browses."""

    weight = 1
    asks = False


class RetryUser(Journeys):
    """Asks the agent, and on a 429 waits for `Retry-After-Sec` and tries once more."""

    weight = 1
    retries = True
