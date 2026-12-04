"""`focus-day [--api-url URL] [--agent-url URL] [--timeout SECONDS]
[--store-token-in-file] [--sign-out | --sign-out-all] [--version]`: open the
TUI, sign out, or print the version.

With no options it talks to the deployed service (app.py: DEFAULT_API_URL).

Launch options are checked before the UI opens; a bad one exits with code 2
and a usage message (argparse's behavior). An unreachable API does not stop
the app: it opens and shows the connection problem. A credentials file that
other users can read stops it with code 1 (credentials.py).

`--sign-out` and `--sign-out-all` look in the keychain and the credentials
file, with or without `--store-token-in-file` (signout.py); a file others
can read has its session revoked and is deleted.
"""

import argparse
import asyncio
import os
import sys
from collections.abc import Mapping, Sequence
from importlib.metadata import version

import httpx

from focus_day_tui.app import (
    DEFAULT_AGENT_URL,
    DEFAULT_API_URL,
    DEFAULT_TIMEOUT,
    FocusDayApp,
)
from focus_day_tui.client import ApiClient
from focus_day_tui.credentials import (
    InsecureCredentialFile,
    MemoryStore,
    device_stores,
    open_store,
)
from focus_day_tui.signout import other_stores, sign_out_device
from focus_day_tui.state import default_state_dir

API_URL_ENV = "FOCUS_DAY_API_URL"


def _url(value: str) -> str:
    if not value.startswith(("http://", "https://")) or len(value) <= len("https://"):
        raise argparse.ArgumentTypeError(f"{value!r} is not an http:// or https:// URL")
    return value.rstrip("/")


def _seconds(value: str) -> float:
    try:
        seconds = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not a number") from None
    if not 0 < seconds < float("inf"):
        raise argparse.ArgumentTypeError("must be a positive number of seconds")
    return seconds


def parse_args(
    argv: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ
) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="focus-day",
        description="Plan and book a focus day through the product API.",
    )
    parser.add_argument(
        "--version",
        action="version",
        # Read from the installed package's metadata, so it always equals
        # pyproject.toml; the PyInstaller build bundles it (packaging/).
        version=f"focus-day {version('focus-day-tui')}",
    )
    parser.add_argument(
        "--api-url",
        type=_url,
        default=None,
        help=f"the product API (env {API_URL_ENV}, default {DEFAULT_API_URL})",
    )
    parser.add_argument(
        "--agent-url",
        type=_url,
        default=environ.get("FOCUS_DAY_AGENT_URL") or DEFAULT_AGENT_URL,
        help=f"the agent service (env FOCUS_DAY_AGENT_URL, default {DEFAULT_AGENT_URL})",
    )
    parser.add_argument(
        "--timeout",
        type=_seconds,
        default=DEFAULT_TIMEOUT,
        help=f"seconds to wait for each request (default {DEFAULT_TIMEOUT:g})",
    )
    parser.add_argument(
        "--store-token-in-file",
        action="store_true",
        help=(
            "keep your sign-in in ~/.config/focus-day/credentials.json (mode 0600) "
            "instead of the system keychain, e.g. on a Linux box without one"
        ),
    )
    sign_out = parser.add_mutually_exclusive_group()
    sign_out.add_argument(
        "--sign-out",
        action="store_true",
        help=(
            "end this device's sessions and delete its stored sign-ins "
            "(keychain and file), then exit"
        ),
    )
    sign_out.add_argument(
        "--sign-out-all",
        action="store_true",
        help="end every session of your account, on every device, then exit",
    )
    args = parser.parse_args(argv)
    if args.api_url is None:
        try:
            args.api_url = _url(environ.get(API_URL_ENV) or DEFAULT_API_URL)
        except argparse.ArgumentTypeError as exc:
            parser.error(f"{API_URL_ENV}: {exc}")
    return args


def main(
    argv: Sequence[str] | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    """`transport` is for tests (a fake API for --sign-out)."""
    args = parse_args(argv)
    opened = open_store(args.api_url, in_file=args.store_token_in_file)
    try:
        if args.sign_out or args.sign_out_all:
            # Every place on this device, not only the one this run would use
            # (signout.py): with or without --store-token-in-file.
            client = ApiClient(
                args.api_url, args.timeout, transport, credentials=MemoryStore()
            )
            stores = device_stores(args.api_url)
            print(
                asyncio.run(
                    sign_out_device(client, stores, everywhere=args.sign_out_all)
                )
            )
            return
        app = FocusDayApp(
            api_url=args.api_url,
            agent_url=args.agent_url,
            timeout=args.timeout,
            state_dir=default_state_dir(),
            transport=transport,
            credentials=opened.store,
            notice=opened.notice,
            sign_out_stores=other_stores(opened.store, args.api_url),
        )
    except InsecureCredentialFile as exc:
        print(f"focus-day: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
    app.run()
