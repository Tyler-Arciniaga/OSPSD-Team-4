"""Time zones must work without an operating-system IANA database."""

import os
import subprocess
import sys


def test_form_resolves_zones_without_system_tzdata() -> None:
    # A fresh process avoids cached ZoneInfo objects and changes to global state.
    script = """\
from datetime import date, time
from focus_day_tui.form import parse_zone, to_iso

for name in ("America/New_York", "UTC", "Europe/Paris"):
    zone = parse_zone(name)
    assert zone is not None, name
    assert zone.key == name

zone = parse_zone("America/New_York")
assert zone is not None
assert to_iso(date(2026, 12, 9), time(9), zone) == "2026-12-09T09:00:00-05:00"
assert to_iso(date(2026, 7, 9), time(9), zone) == "2026-07-09T09:00:00-04:00"
assert parse_zone("Mars/Base") is None
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        check=False,
        env={**os.environ, "PYTHONTZPATH": ""},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
