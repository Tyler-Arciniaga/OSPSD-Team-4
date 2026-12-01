"""What a person sees, from Textual's SVG screenshot, and the committed
screenshots in docs/ (#115).

`check_snapshot` compares the screen's text with the text of the committed
SVG; `FOCUS_DAY_UPDATE_SCREENSHOTS=1` rewrites the SVG instead.
"""

import asyncio
import html
import os
import re
from collections.abc import Callable
from pathlib import Path

from textual.pilot import Pilot

from focus_day_tui.app import FocusDayApp

DOCS = Path(__file__).parents[1] / "docs"
UPDATE_SCREENSHOTS = os.environ.get("FOCUS_DAY_UPDATE_SCREENSHOTS") == "1"


def svg_text(svg: str) -> str:
    shown = html.unescape(re.sub(r"<[^>]+>", "", svg)).replace("\xa0", " ")
    return re.sub(r"\s+", " ", shown).strip()


def screen_text(app: FocusDayApp) -> str:
    """The screen as a person sees it, on one line."""
    return svg_text(app.export_screenshot())


def check_snapshot(app: FocusDayApp, name: str) -> None:
    """The screen reads as the committed `docs/<name>` does."""
    if UPDATE_SCREENSHOTS:
        app.save_screenshot(name, path=str(DOCS))
    committed = svg_text((DOCS / name).read_text())
    assert screen_text(app) == committed, (
        f"docs/{name} is out of date: run the tests with "
        "FOCUS_DAY_UPDATE_SCREENSHOTS=1 and commit it"
    )


async def until(
    pilot: Pilot[None], condition: Callable[[], bool], timeout: float = 5.0
) -> None:
    """Wait for `condition`, letting the app run."""
    async with asyncio.timeout(timeout):
        while not condition():
            await pilot.pause(0.02)


async def until_text(pilot: Pilot[None], app: FocusDayApp, text: str) -> None:
    """Wait for `text` to show on screen."""
    await until(pilot, lambda: text in screen_text(app))
