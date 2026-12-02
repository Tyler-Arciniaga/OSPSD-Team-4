"""Inspect or update the agent controls in the shared state database."""

import argparse
import os
import sys
from collections.abc import Mapping, Sequence

from ospsd_team4_product.config import STATE_DB_URL
from ospsd_team4_product.store import (
    AGENT_CONTROL_NAMES,
    PostgresStateStore,
    StoreError,
)


def main(
    argv: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument("--list", action="store_true", help="show effective states")
    operation.add_argument("--disable", choices=AGENT_CONTROL_NAMES)
    operation.add_argument("--enable", choices=AGENT_CONTROL_NAMES)
    parser.add_argument("--reason", help="operator reason for disabling a control")
    args = parser.parse_args(argv)
    if args.disable and not (args.reason and args.reason.strip()):
        parser.error("--disable requires a nonempty --reason")
    if not args.disable and args.reason is not None:
        parser.error("--reason requires --disable")

    url = environ.get(STATE_DB_URL, "").strip()
    if not url or url == "memory://":
        print(f"Set {STATE_DB_URL} to the shared PostgreSQL database.", file=sys.stderr)
        return 1

    try:
        store = PostgresStateStore.connect(url, min_size=1, max_size=1)
        try:
            if args.list:
                for name, control in store.get_agent_controls().items():
                    print(f"{name}: {'enabled' if control.enabled else 'disabled'}")
            else:
                name = args.enable or args.disable
                enabled = args.enable is not None
                store.set_agent_control(name, enabled, reason=args.reason)
                print(f"{name}: {'enabled' if enabled else 'disabled'}")
        finally:
            store.close()
    except StoreError:
        print("Could not access the agent controls database.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
