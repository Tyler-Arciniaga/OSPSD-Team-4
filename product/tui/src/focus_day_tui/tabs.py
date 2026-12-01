"""The tab line at the top of each screen; the active one is highlighted,
and who is signed in is shown after the tabs."""

from typing import Literal

from textual.markup import escape

Tab = Literal["focus_day", "status", "agent", "connections", "account"]
TABS: tuple[tuple[Tab, str, str], ...] = (
    ("focus_day", "f", "Focus day"),
    ("status", "s", "Status"),
    ("agent", "a", "Agent"),
    ("connections", "n", "Connections"),
    ("account", "u", "Account"),
)


def tab_line(active: Tab, display_name: str | None = None) -> str:
    parts = []
    for tab, key, label in TABS:
        if tab == active:
            parts.append(f"[b reverse] {key} [/] [b]{label}[/b]")
        else:
            parts.append(f"[dim] {key}  {label}[/dim]")
    line = "   ".join(parts)
    if display_name:
        # The name comes from the API (the person can change it): no markup.
        line += f"   [dim]│[/dim] Signed in as [b]{escape(display_name)}[/b]"
    return line
