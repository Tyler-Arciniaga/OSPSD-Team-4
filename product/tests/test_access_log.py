"""uvicorn's access log never records a query string (#107).

The sign-in and connect callbacks carry authorization codes and `state` in
their query strings, and issue-status carries issue titles. The unit tests
check the filter on uvicorn's record shape; the last test runs the real
server and reads what it actually writes.
"""

import logging
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

from ospsd_team4_product import access_log
from ospsd_team4_product.main import app  # noqa: F401  (installs the filter)
from tests.test_focus_day import FAKES

PRODUCT = Path(__file__).resolve().parents[1]
STARTUP_SECONDS = 30

CODE = "SECRETCODE0123456789abcdef"
STATE = "SECRETSTATE0123456789abcdef"


def access_record(path: str) -> logging.LogRecord:
    """A record shaped exactly like uvicorn 0.54's access-log call."""
    return logging.LogRecord(
        name=access_log.ACCESS_LOGGER,
        level=logging.INFO,
        pathname=__file__,
        lineno=0,
        msg='%s - "%s %s HTTP/%s" %d',
        args=("127.0.0.1:5000", "GET", path, "1.1", 302),
        exc_info=None,
    )


def test_the_query_string_is_dropped_from_the_logged_path() -> None:
    record = access_record(f"/auth/callback?code={CODE}&state={STATE}")

    assert access_log.DropQueryString().filter(record) is True

    line = record.getMessage()
    assert line == '127.0.0.1:5000 - "GET /auth/callback HTTP/1.1" 302'
    assert CODE not in line
    assert STATE not in line


def test_a_path_without_a_query_string_is_unchanged() -> None:
    record = access_record("/v1/me")

    access_log.DropQueryString().filter(record)

    assert record.getMessage() == '127.0.0.1:5000 - "GET /v1/me HTTP/1.1" 302'


def test_other_records_pass_through() -> None:
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 0, "plain message", None, None
    )

    assert access_log.DropQueryString().filter(record) is True
    assert record.getMessage() == "plain message"


def test_importing_the_app_installs_the_filter_once() -> None:
    access_log.install()  # a second install adds nothing

    filters = logging.getLogger(access_log.ACCESS_LOGGER).filters
    assert sum(isinstance(f, access_log.DropQueryString) for f in filters) == 1


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_the_running_server_logs_no_codes_or_state() -> None:
    """Start uvicorn as in production and read its real access log."""
    port = free_port()
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "ospsd_team4_product.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=PRODUCT,
        env=os.environ | FAKES,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10) as client:
            deadline = time.monotonic() + STARTUP_SECONDS
            while True:
                assert process.poll() is None, "the server exited at startup"
                try:
                    if client.get("/readyz").status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                assert time.monotonic() < deadline, "the server did not start"
                time.sleep(0.1)
            client.get("/auth/callback", params={"code": CODE, "state": STATE})
            client.get("/v1/issue-status", params={"title": STATE})
    finally:
        process.terminate()
        output, _ = process.communicate(timeout=10)

    log = output.decode()
    assert "GET /auth/callback HTTP/1.1" in log  # the line is still written
    assert CODE not in log
    assert STATE not in log
