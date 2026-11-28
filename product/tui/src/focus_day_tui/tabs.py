"""The tab line at the top of each screen; the active one is highlighted."""

from typing import Literal

Tab = Literal["focus_day", "status"]
TABS: tuple[tuple[Tab, str, str], ...] = (
    ("focus_day", "f", "Focus day"),
    ("status", "s", "Status"),
)


def tab_line(active: Tab) -> str:
    parts = []
    for tab, key, label in TABS:
        if tab == active:
            parts.append(f"[b reverse] {key} [/] [b]{label}[/b]")
        else:
            parts.append(f"[dim] {key}  {label}[/dim]")
    return "   ".join(parts)
