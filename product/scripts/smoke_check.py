"""Post-deployment smoke check for the product service.

Run by the product release workflow (.github/workflows/release-product.yml)
after a deploy.

1. Waits for /healthz, then for /readyz to be ready and report the commit.
2. Sends signed-out requests to the user endpoints, which must each answer
   401 `unauthenticated` before any provider is called: POST /v1/focus-day,
   GET /v1/connections and GET /v1/me.
3. If SMOKE_ACCESS_TOKEN holds a smoke user's access token (read from the
   environment, never printed), also checks, signed in, that GET /v1/me
   answers 200, that a focus-day proposal is accepted (200, or 409
   `reconnect_required` while the smoke user has connected nothing), and that
   a request that names a user (`user_id`) is refused with 422 `invalid_input`:
   the acting user comes only from the session.
   Without it, step 3 is skipped, as in the product release (docs/DEPLOYMENT.md,
   Level 4.1 one-time setup).

Every focus-day run belongs to the signed-in user (#109) and uses that
user's own connected accounts. A release has no connected accounts of its
own, so the full propose, confirm and replay flow is checked in process
instead (tests/test_focus_day.py) and by hand after a release
(docs/DEPLOYMENT.md).

It prints statuses and error codes only, and appends a summary to
$GITHUB_STEP_SUMMARY when it is set.

Usage: uv run python scripts/smoke_check.py --url <base-url> --commit <sha>
Exit status: 0 if every check passed, 1 otherwise.
"""

import argparse
import os
import sys
import time
from collections.abc import Callable
from typing import Any, Protocol

import httpx

READY_TIMEOUT_SECONDS = 300.0
READY_POLL_SECONDS = 10.0
REQUEST_TIMEOUT_SECONDS = 60.0

TOKEN_VARIABLE = "SMOKE_ACCESS_TOKEN"
FOCUS_DAY_REQUEST: dict[str, Any] = {"day": "2026-11-18"}
# (method, path, JSON body or None): each must refuse a signed-out caller.
SIGNED_OUT_CHECKS: tuple[tuple[str, str, dict[str, Any] | None], ...] = (
    ("POST", "/v1/focus-day", FOCUS_DAY_REQUEST),
    ("GET", "/v1/connections", None),
    ("GET", "/v1/me", None),
)


class Client(Protocol):
    """What the checks need from an HTTP client: an httpx.Client in a release,
    a FastAPI TestClient in tests. Responses need `status_code` and `json()`.
    """

    def get(self, url: str, *, headers: dict[str, str] | None = None) -> Any: ...
    def post(
        self, url: str, *, json: Any, headers: dict[str, str] | None = None
    ) -> Any: ...


class SmokeError(Exception):
    """A smoke check failed. The message is safe to print."""


def wait_until_ready(
    client: Client,
    commit: str,
    *,
    timeout: float = READY_TIMEOUT_SECONDS,
    poll: float = READY_POLL_SECONDS,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    deadline = clock() + timeout
    problem = "no response"
    while True:
        try:
            if client.get("/healthz").status_code == 200:
                ready = client.get("/readyz")
                body = ready.json()
                if ready.status_code == 200 and body.get("commit") == commit:
                    return
                problem = (
                    f"/readyz is {ready.status_code}, commit {body.get('commit')!r}"
                )
            else:
                problem = "/healthz is not 200"
        except (httpx.HTTPError, ValueError, AttributeError) as exc:
            problem = type(exc).__name__
        if clock() >= deadline:
            raise SmokeError(f"not ready with commit {commit}: {problem}")
        sleep(poll)


def check_signed_out(
    client: Client, method: str, path: str, body: dict[str, Any] | None
) -> str:
    """A signed-out request must get 401 with the `unauthenticated` code."""
    response = client.post(path, json=body) if method == "POST" else client.get(path)
    what = f"signed-out {method} {path}"
    try:
        payload = response.json()
    except ValueError:
        raise SmokeError(
            f"{what}: HTTP {response.status_code} with a non-JSON body"
        ) from None
    error = payload.get("error") if isinstance(payload, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    if response.status_code != 401 or code != "unauthenticated":
        raise SmokeError(f"{what}: HTTP {response.status_code}, code {code!r}")
    return f"{what}: 401 unauthenticated"


def _error_code(payload: Any) -> object:
    error = payload.get("error") if isinstance(payload, dict) else None
    return error.get("code") if isinstance(error, dict) else None


def check_signed_in(client: Client, access_token: str) -> list[str]:
    """What a smoke user's session may do: read /v1/me, propose a focus day,
    and not name a user. Nothing is booked or written."""
    headers = {"Authorization": f"Bearer {access_token}"}
    lines = []

    me = client.get("/v1/me", headers=headers)
    if me.status_code != 200:
        raise SmokeError(f"signed-in GET /v1/me: HTTP {me.status_code}")
    lines.append("signed-in GET /v1/me: 200")

    proposal = client.post("/v1/focus-day", json=FOCUS_DAY_REQUEST, headers=headers)
    code = _error_code(proposal.json())
    if proposal.status_code == 200:
        lines.append("signed-in POST /v1/focus-day: 200")
    elif proposal.status_code == 409 and code == "reconnect_required":
        lines.append("signed-in POST /v1/focus-day: 409 reconnect_required")
    else:
        raise SmokeError(
            f"signed-in POST /v1/focus-day: HTTP {proposal.status_code}, code {code!r}"
        )

    named = client.post(
        "/v1/focus-day",
        json=FOCUS_DAY_REQUEST | {"user_id": "someone-else"},
        headers=headers,
    )
    code = _error_code(named.json())
    if named.status_code != 422 or code != "invalid_input":
        raise SmokeError(
            f"signed-in POST /v1/focus-day naming a user: HTTP {named.status_code},"
            f" code {code!r}"
        )
    lines.append("signed-in POST /v1/focus-day naming a user: 422 invalid_input")
    return lines


def run(
    client: Client, *, commit: str, access_token: str | None = None, **ready: Any
) -> list[str]:
    wait_until_ready(client, commit, **ready)
    lines = [f"ready with commit {commit}"]
    lines += [check_signed_out(client, *check) for check in SIGNED_OUT_CHECKS]
    if access_token:
        lines += check_signed_in(client, access_token)
    return lines


def _summary(text: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", required=True)
    parser.add_argument("--commit", required=True)
    args = parser.parse_args(argv)

    with httpx.Client(
        base_url=args.url.rstrip("/"), timeout=REQUEST_TIMEOUT_SECONDS
    ) as client:
        token = os.environ.get(TOKEN_VARIABLE)
        try:
            lines = run(client, commit=args.commit, access_token=token)
        except SmokeError as exc:
            print(f"Smoke check FAILED: {exc}")
            _summary(f"## Product smoke check: FAILED\n\n{args.url}: {exc}")
            return 1
    if not token:
        lines.append(f"signed-in checks skipped: {TOKEN_VARIABLE} is not set")
    for line in lines:
        print(f"  PASS  {line}")
    _summary(
        f"## Product smoke check: passed\n\n{args.url}:\n\n"
        + "\n".join(f"- {line}" for line in lines)
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
