"""The standup doc: where it is stored and what it says. Pure, no I/O.

The path holds only the day, so it always satisfies the shared storage path
rule (absolute, no empty, `.` or `..` segments) and the provider never
rejects our own input. It is at the root of the user's own Dropbox App
Folder, which is theirs alone, so it needs no per-user name and no folder
set up in advance.

The content is built from the plan, not read back from the calendar, and
contains no timestamps of its own: the same plan always gives the same
bytes, so writing it again is safe.
"""

from datetime import date, datetime

from ospsd_team4_product.planner import Plan


def doc_path(day: date) -> str:
    """`/standup-<YYYY-MM-DD>.md`, in the user's own storage."""
    return f"/standup-{day.isoformat()}.md"


def _one_line(text: str) -> str:
    """Keep a provider title on one Markdown line."""
    return " ".join(text.split())


def _clock(timestamp: str) -> str:
    return datetime.fromisoformat(timestamp).strftime("%H:%M")


def render_doc(plan: Plan, *, day: date, display_name: str, timezone: str) -> bytes:
    """The standup doc as UTF-8 Markdown."""
    lines = [
        f"# Standup: {_one_line(display_name)}, {day.isoformat()}",
        "",
        f"Times are in {timezone}.",
        "",
        "## Focus blocks",
        "",
    ]
    if plan.blocks:
        lines += [
            f"- {_clock(block.start)}-{_clock(block.end)} "
            f"`{block.issue_id}` {_one_line(block.title)}"
            for block in plan.blocks
        ]
    else:
        lines.append("None scheduled.")
    lines += ["", "## Unscheduled", ""]
    if plan.unscheduled:
        lines += [
            f"- `{item.issue_id}`: {item.reason.replace('_', ' ')}"
            for item in plan.unscheduled
        ]
    else:
        lines.append("None.")
    return ("\n".join(lines) + "\n").encode("utf-8")
