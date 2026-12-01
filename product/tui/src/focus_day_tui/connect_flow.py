"""Connect a provider: ask the API for its authorize URL, open it in the
browser, then poll until the provider shows `connected` (#115).

The callback lands on the API over HTTPS, not on the TUI, so the TUI only
watches `GET /v1/connections`. The authorize URL carries a one-time `state`:
it is handed to the browser and to `show_url` (the screen) and goes nowhere
else, never a log or a notification.

Polling stops at once when the provider is connected, when `timeout` has
passed, or when the worker running this is cancelled.
"""

import asyncio
from collections.abc import Callable
from typing import Literal

from focus_day_tui.client import ApiClient, RequestFailure
from focus_day_tui.signin import OpenBrowser

POLL_INTERVAL = 2.0
CONNECT_TIMEOUT = 600.0  # 10 minutes

ConnectOutcome = Literal["connected", "timed_out"]


async def connect(
    client: ApiClient,
    provider: str,
    *,
    open_browser: OpenBrowser,
    show_url: Callable[[str], None],
    interval: float = POLL_INTERVAL,
    timeout: float = CONNECT_TIMEOUT,
) -> ConnectOutcome | RequestFailure:
    """Connect `provider`: "connected", "timed_out", or why it did not start."""
    url = await client.connect(provider)
    if isinstance(url, RequestFailure):
        return url
    await open_browser(url)
    show_url(url)
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return "timed_out"
        await asyncio.sleep(min(interval, remaining))
        found = await client.connections()
        if isinstance(found, RequestFailure):
            if found.kind in ("unreachable", "timeout"):
                continue  # a hiccup: the next poll may work
            return found
        if any(c.provider == provider and c.status == "connected" for c in found):
            return "connected"
