"""What the person sees: steps and errors in user terms, each with a next step.

The error codes and fields are those of product/docs/ERRORS.md. Each message
says what went wrong and what to do next; none decides anything for the
person.
"""

from focus_day_tui.client import (
    ApiError,
    FocusDayResult,
    RequestFailure,
    Skipped,
    Step,
    needs_trello_list,
)

STEP_LABELS = {
    "validate": "Checked your request",
    "list_issues": "Read your issues",
    "plan": "Planned your day",
    "create_events": "Booked calendar blocks",
    "write_standup_doc": "Wrote standup doc",
    "save_plan": "Saved plan",
}

# The service each step talks to, as the person knows it.
SERVICE_FOR_STEP = {
    "list_issues": "issue tracker",
    "create_events": "calendar",
    "write_standup_doc": "storage service",
    "save_plan": "plan store",
    # GET /v1/issue-status
    "find_issue": "issue tracker",
    "read_plan": "plan store",
}

# Where to look when a write may already have happened.
CHECK_FOR_STEP = {
    "list_issues": "the tracker",
    "create_events": "your calendar",
    "write_standup_doc": "storage",
    "save_plan": "the plan store",
}

FIX_AND_SUBMIT = "Fix these and submit again."
NOTHING_TO_RETRY = "Nothing to retry."
RETRY_HINT = "Press r to finish booking."
PROPOSED = "Here is the plan. Nothing is booked yet."
BOOK_HINT = "Press b to book these blocks, or change the form and submit again."
PLAN_CHANGED = (
    "The plan changed since you reviewed it: here is the new one. "
    "Submit the form again to approve it."
)
APPROVAL_GONE = "Submit the form again to see a new plan."
PROPOSAL_DROPPED = "The form changed. Submit again to see a new plan."
CHECK_QUERY = "Check the spelling, or search by ID with id:<issue id>."
# An ID is also looked up only among the newest 100 issues (DESIGN.md,
# Issue status), so id: does not help when the list was truncated.
CHECK_QUERY_TRUNCATED = (
    "Check the spelling. Older issues cannot be found here, by title or by ID."
)
# The only sign of a truncated list is ERRORS.md's documented message.
TRUNCATED_MARK = "newest 100 issues"
TRY_AGAIN = "Try again in a minute."
SAFE_TO_ASK_AGAIN = "Asking again is safe: this only reads."

# Connections and account (#115)
PROVIDER_NAMES = {
    "trello": "Trello",
    "google_calendar": "Google Calendar",
    "dropbox": "Dropbox",
}
STATUS_TEXT = {
    "connected": "Connected",
    "reconnect_required": "Needs reconnecting",
    "not_connected": "Not connected",
}
RECONNECT_THEN_RETRY = "Press Reconnect, then try again."
CHOOSE_LIST_THEN_RETRY = "Choose a Trello list, then try again."
NOT_CONNECTED_TRY_AGAIN = "Not connected. Try again."
LIST_NOT_CHOSEN = "List not chosen"
DISCONNECT_PLANS_GONE = (
    "This removes your saved plans and pending approvals, and cancels any "
    "unfinished replay. Events already in your calendar stay there."
)
DISCONNECT_PLANS_STAY = (
    "This cancels pending approvals and any unfinished replay. Your saved plans stay."
)
DELETE_ACCOUNT_WARNING = (
    "This deletes your account and everything the service saved for you. "
    "It cannot be undone."
)


def provider_name(provider: str) -> str:
    return PROVIDER_NAMES.get(provider, provider)


def needs_reconnecting(provider: str) -> str:
    return f"{provider_name(provider)} needs reconnecting"


def open_to_connect(provider: str, url: str) -> str:
    return f"Open this address to connect {provider_name(provider)}: {url}"


def revoke_hint(revoke_url: str) -> str:
    return f"Also revoke Focus Day at {revoke_url}"


def disconnect_warning(provider: str) -> str:
    return DISCONNECT_PLANS_STAY if provider == "dropbox" else DISCONNECT_PLANS_GONE


def step_label(name: str) -> str:
    return STEP_LABELS.get(name, name.replace("_", " ").capitalize())


def step_lines(result: FocusDayResult) -> list[str]:
    """One line per step: ✓ done, ✗ failed (with why), – skipped (or, for a
    plan waiting for approval, not run until it is booked)."""
    lines = []
    for step in result.steps:
        lines.append(_step_line(step, result))
    return lines


def _step_line(step: Step, result: FocusDayResult) -> str:
    label = step_label(step.name)
    if step.status == "ok":
        if step.name == "list_issues" and result.plan is not None:
            count = len(result.plan.blocks) + len(result.plan.unscheduled)
            label += f" ({count})"
        return f"✓ {label}"
    if step.status == "failed":
        error = step.error or result.error
        return f"✗ {label}: {error.message}" if error else f"✗ {label}"
    if result.proposes:
        return f"– {label} (once you book)"
    return f"– {label} (skipped)"


def _sentence(text: str) -> str:
    text = text.strip()
    return text if text.endswith((".", "!", "?")) else f"{text}."


def _naming(service: str, message: str) -> str:
    """The API's message, prefixed with the service unless it names it."""
    if service.split()[0] in message.lower():
        return _sentence(message)
    return f"The {service} reported a problem: {_sentence(message)}"


def _service(step: str | None) -> str:
    return SERVICE_FOR_STEP.get(step or "", "service")


SIGNED_OUT_LINE = "You are signed out. Sign in again, then repeat this."


def error_lines(
    error: ApiError | None,
    *,
    kind: str = "error",
    http_status: int | None = None,
    trace_id: str | None = None,
    api_url: str = "",
    timeout: float = 0,
    unplaced_details: tuple[tuple[str, str], ...] | None = None,
) -> list[str]:
    """The error panel's lines for one failed request.

    `unplaced_details` are the `invalid_input` details that have no form
    field to sit next to; None means all of them.
    """
    if kind == "unreachable":
        return [f"Cannot reach the service at {api_url}. Is it running?"]
    if kind == "signed_out":
        return [SIGNED_OUT_LINE]
    if kind == "timeout":
        return [
            (
                f"The service did not answer within {timeout:g}s. "
                "It may still finish: check before retrying."
            )
        ]
    if kind == "unexpected" or error is None:
        status = "no status" if http_status is None else str(http_status)
        return [f"The service returned an unexpected response (HTTP {status})."]

    service = _service(error.step)
    lines: list[str]
    match error.code:
        case "invalid_input" if error.step in SERVICE_FOR_STEP and not error.details:
            # A provider refused what the service sent: nothing on the form
            # can fix it.
            lines = [
                _sentence(error.message),
                (
                    f"The {service} refused the request. "
                    "Ask the operator to check its configuration."
                ),
            ]
        case "invalid_input":
            details = error.details if unplaced_details is None else unplaced_details
            lines = [_sentence(error.message)] if not details else []
            lines += [f"{name}: {message}" for name, message in details]
            lines.append(FIX_AND_SUBMIT)
        case "not_found" if error.step == "validate":
            # The approval is gone: expired, used, signed out, or disconnected.
            lines = [_sentence(error.message), APPROVAL_GONE]
        case "not_found":
            if error.step is None:
                check = (
                    f"Check the API URL ({api_url}): it does not look like the "
                    "focus-day service."
                )
            else:
                check = (
                    f"Check that what the {service} needs still exists "
                    "(ask the operator if unsure)."
                )
            lines = [_sentence(error.message), check]
        case "access_denied":
            lines = [
                f"The {service} denied access.",
                "Ask the account owner to check permissions.",
            ]
        case "service_not_configured":
            lines = [
                f"The {service} is not configured.",
                "Ask the operator to re-authorize or configure it.",
            ]
        case "reconnect_required":
            name = provider_name(error.provider or "the provider")
            lines = [f"{name} needs reconnecting.", RECONNECT_THEN_RETRY]
        case "precondition_failed" if needs_trello_list(error):
            lines = [_sentence(error.message), CHOOSE_LIST_THEN_RETRY]
        case "precondition_failed" if error.step == "plan":
            lines = [PLAN_CHANGED]
        case "precondition_failed" if error.step == "validate":
            # The approval expired, or the connections or request changed.
            lines = [_sentence(error.message), APPROVAL_GONE]
        case "precondition_failed":
            # For example check_doc: the day already has a standup doc.
            lines = [_sentence(error.message)]
        case "provider_error" if error.retryable:
            lines = [_naming(service, error.message), TRY_AGAIN]
        case "provider_error":
            lines = [_naming(service, error.message)]
        case "internal_error":
            trace = trace_id or "none was returned; give the time it happened"
            lines = [
                (
                    "The service hit an unexpected error. "
                    f"Report it with this trace ID: {trace}."
                )
            ]
        case _:
            lines = [f"{error.message} ({error.code})."]

    if error.may_have_applied:
        where = CHECK_FOR_STEP.get(
            error.step or "", "your calendar, tracker or storage"
        )
        lines.append(
            f"This change may already have been applied. Check {where} before retrying."
        )
    return lines


def failure_lines(
    failure: RequestFailure, *, api_url: str, timeout: float
) -> list[str]:
    return error_lines(
        failure.error,
        kind=failure.kind,
        http_status=failure.http_status,
        trace_id=failure.trace_id,
        api_url=api_url,
        timeout=timeout,
    )


def _report(trace_id: str | None) -> str:
    if trace_id:
        return f"If it keeps happening, report it with trace ID {trace_id}."
    return "If it keeps happening, report it with the time it happened."


def status_failure_lines(
    failure: RequestFailure,
    *,
    api_url: str,
    timeout: float,
    unplaced_details: tuple[tuple[str, str], ...] | None = None,
) -> list[str]:
    """The error panel for `GET /v1/issue-status` (ERRORS.md).

    It differs from focus-day's where the endpoint being read-only, or the
    question itself, changes the next step:

    - no match: check the query (no `id:` hint when the list was truncated,
      since IDs are searched in the same 100 issues);
    - plan store down: the API's own "try again" message, not a second one;
    - timeout: asking again is safe, nothing was written;
    - an unexpected tracker failure or response: report it.

    The rest is the shared table.
    """
    error = failure.error
    report = _report(failure.trace_id)
    if failure.kind == "timeout":
        return [
            f"The service did not answer within {timeout:g}s.",
            SAFE_TO_ASK_AGAIN,
        ]
    if failure.kind == "unexpected" or (failure.kind == "error" and error is None):
        status = "no status" if failure.http_status is None else failure.http_status
        return [
            f"The service returned an unexpected response (HTTP {status}).",
            report,
        ]
    if failure.kind == "error" and error is not None:
        if error.code == "not_found" and error.step == "find_issue":
            truncated = TRUNCATED_MARK in error.message
            return [
                _sentence(error.message),
                CHECK_QUERY_TRUNCATED if truncated else CHECK_QUERY,
            ]
        if error.code == "internal_error" and error.step == "read_plan":
            lines = [_sentence(error.message)]
            if error.retryable and "try again" not in error.message.lower():
                lines.append(TRY_AGAIN)
            if failure.trace_id:
                lines.append(report)
            return lines
        if error.code == "provider_error" and not error.retryable:
            return [_naming(_service(error.step), error.message), report]
    return error_lines(
        error,
        kind=failure.kind,
        http_status=failure.http_status,
        trace_id=failure.trace_id,
        api_url=api_url,
        timeout=timeout,
        unplaced_details=unplaced_details,
    )


SKIPPED_HEADING = "Skipped (a teammate planned it recently):"
SKIPPED_NOTE = "{count} issue(s) skipped: a teammate planned them; see the list."


def skipped_lines(skipped: tuple[Skipped, ...]) -> list[str]:
    """One line per issue left out because a teammate planned it, naming who
    and for which day; nothing when none was skipped."""
    if not skipped:
        return []
    return [SKIPPED_HEADING] + [
        f"  {item.title} ({item.issue_id}): {item.owner}, {item.day}"
        for item in skipped
    ]
