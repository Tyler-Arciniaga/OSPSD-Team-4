"""The real app in a real (pseudo-)terminal, as `focus-day` starts it.

`App.run_test()` is headless and missed a startup crash that only happened
in a terminal (see FocusDayApp.get_default_screen), so this test starts the
app the way a person does, with an unreachable API: it must open, show the
connection message, and quit with `q`.

The child gets keyring's fail backend and a temp `HOME`, so it never touches
the real keychain: one test signs in from a `--store-token-in-file` file,
the other starts signed out and shows the sign-in screen (#108).
"""

import json
import os
import re
import select
import sys
import time
from pathlib import Path

import pytest

from focus_day_tui.credentials import CREDENTIALS_FILE
from tests.conftest import signed_in

pty = pytest.importorskip("pty")

UNREACHABLE = "http://127.0.0.1:9"


def spawn(home: Path, state: Path, *args: str) -> tuple[int, int]:
    pid, fd = pty.fork()
    if pid == 0:  # the child: run the console script's entry point
        os.environ["TERM"] = "xterm-256color"
        os.environ["FOCUS_DAY_STATE_DIR"] = str(state)
        os.environ["HOME"] = str(home)
        os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"
        os.execv(
            sys.executable,
            [
                sys.executable,
                "-c",
                "from focus_day_tui.cli import main; main()",
                "--api-url",
                UNREACHABLE,
                *args,
            ],
        )
    return pid, fd


def wait_for(fd: int, expected: str, seconds: float = 30) -> str:
    output = b""
    shown = ""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        output += _read(fd, 0.2)
        shown = re.sub(
            r"\x1b\[[0-9;?<>=]*[A-Za-z~]", "", output.decode(errors="replace")
        )
        if expected in shown or "Traceback" in shown or "Error" in shown:
            break
    assert "Traceback" not in shown and "Error" not in shown, shown[-2000:]
    assert expected in shown
    return shown


def quits_on_q(pid: int, fd: int) -> None:
    os.write(fd, b"q")
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        done, status = os.waitpid(pid, os.WNOHANG)
        if done:
            assert os.waitstatus_to_exitcode(status) == 0
            return
        _read(fd, 0.2)
    os.kill(pid, 9)
    pytest.fail("the app did not quit on q")


def _read(fd: int, seconds: float) -> bytes:
    ready, _, _ = select.select([fd], [], [], seconds)
    if not ready:
        return b""
    try:
        return os.read(fd, 65536)
    except OSError:
        return b""


@pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX terminal")
def test_the_app_opens_in_a_terminal_when_the_api_is_unreachable(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    credentials = home / CREDENTIALS_FILE
    credentials.parent.mkdir(parents=True)
    credentials.write_text(json.dumps({UNREACHABLE: signed_in().to_json()}))
    credentials.chmod(0o600)
    pid, fd = spawn(home, tmp_path / "state", "--store-token-in-file")

    wait_for(fd, f"Cannot reach the service at {UNREACHABLE}. Is it running?")

    # The Status screen opens in a real terminal too (#102): Esc leaves the
    # form field, `s` switches; Esc again leaves the query box, then `q`.
    for key in (b"\x1b", b"s"):
        time.sleep(0.5)
        os.write(fd, key)
    wait_for(fd, "Ask about an issue", 15)
    time.sleep(0.5)
    os.write(fd, b"\x1b")
    time.sleep(0.5)
    quits_on_q(pid, fd)


@pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX terminal")
def test_signed_out_the_app_opens_on_the_sign_in_screen(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    pid, fd = spawn(home, tmp_path / "state")
    wait_for(fd, "Sign in with Google")
    time.sleep(0.5)
    quits_on_q(pid, fd)
    assert list(home.iterdir()) == []  # memory only: nothing written
