"""Seed the compose Postgres with load-test users, sessions and connections.

    uv run python -m loadtest.seed --users 30

Each user gets a session and active connections to Trello, Google Calendar
and Dropbox, written through the product's own stores (so token hashing and
AES-GCM encryption match what the API instances expect). The connections
use the tokens of `loadtest.connectors`. Bearer tokens are written to a JSON
file (gitignored) and printed for Locust. Re-running reuses the users and
connections and issues new sessions.
"""

import argparse
import json
import os
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

from loadtest.connectors import issue_ids, token_for
from ospsd_team4_product.auth.models import LoginCode, NewSession
from ospsd_team4_product.auth.service import ACCESS_PREFIX, REFRESH_PREFIX, digest
from ospsd_team4_product.auth.store import PostgresAuthStore
from ospsd_team4_product.connections.connector import PROVIDERS, Provider, TokenSet
from ospsd_team4_product.connections.crypto import (
    TOKEN_ENCRYPTION_KEYS,
    parse_keys,
)
from ospsd_team4_product.connections.repository import ConnectionRecord
from ospsd_team4_product.connections.store import PostgresConnectionRepository
from ospsd_team4_product.fakes.connectors import (
    DROPBOX_SCOPES,
    GOOGLE_CALENDAR_SCOPES,
    TRELLO_SCOPES,
    fake_list_id,
)
from ospsd_team4_product.store import PostgresStateStore

DEFAULT_DB_URL = "postgresql://focus_day:focus_day@localhost:55432/focus_day"
# The throwaway key docker-compose.yml gives the API instances.
COMPOSE_KEYS = "1:bG9jYWwtY29tcG9zZS1vbmx5LXRva2VuLWtleS0wMDA="
DEFAULT_OUTPUT = Path(__file__).with_name(".tokens.json")
SCOPES: dict[Provider, frozenset[str]] = {
    "trello": TRELLO_SCOPES,
    "google_calendar": GOOGLE_CALENDAR_SCOPES,
    "dropbox": DROPBOX_SCOPES,
}
SESSION_LIFETIME = timedelta(days=1)
NEVER = datetime(2099, 1, 1, tzinfo=UTC)


def seed(db_url: str, keys: str, users: int, prefix: str) -> list[dict[str, object]]:
    store = PostgresStateStore.connect(db_url, min_size=1, max_size=2)
    try:
        auth = PostgresAuthStore(store.pool)
        connections = PostgresConnectionRepository(store.pool, parse_keys(keys))
        return [
            seed_user(auth, connections, f"{prefix}{number:02d}")
            for number in range(1, users + 1)
        ]
    finally:
        store.close()


def seed_user(
    auth: PostgresAuthStore, connections: PostgresConnectionRepository, name: str
) -> dict[str, object]:
    now = datetime.now(UTC)
    user = auth.upsert_user(f"loadtest|{name}", name)
    access = ACCESS_PREFIX + secrets.token_urlsafe(32)
    refresh = REFRESH_PREFIX + secrets.token_urlsafe(32)
    code = secrets.token_urlsafe(32)
    auth.create_login_code(
        LoginCode(
            digest(code),
            user.id,
            "-",
            "http://127.0.0.1:1/callback",
            now,
            now + timedelta(minutes=1),
        )
    )
    session = NewSession(
        id=uuid.uuid4(),
        access_hash=digest(access),
        access_expires_at=now + SESSION_LIFETIME,
        refresh_hash=digest(refresh),
        refresh_expires_at=now + SESSION_LIFETIME,
        created_at=now,
    )
    if auth.exchange_login_code(digest(code), now, lambda _: True, session) is None:
        raise RuntimeError(f"could not create a session for {name}")
    for provider in PROVIDERS:
        connections.upsert(
            ConnectionRecord(
                id=uuid.uuid4(),
                user_id=user.id,
                provider=provider,
                status="active",
                external_account_id=name,
                account_label=f"{name}@{provider}.loadtest",
                scopes=SCOPES[provider],
                settings={"list_id": fake_list_id(name)}
                if provider == "trello"
                else {},
                tokens=TokenSet(
                    access_token=token_for(name),
                    refresh_token=None,
                    access_expires_at=NEVER,
                    scopes=SCOPES[provider],
                ),
                created_at=now,
                updated_at=now,
            )
        )
    return {
        "name": name,
        "user_id": str(user.id),
        "token": access,
        "issues": issue_ids(name),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--users", type=int, default=30)
    parser.add_argument("--prefix", default="lt")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    db_url = os.environ.get("STATE_DB_URL", DEFAULT_DB_URL)
    keys = os.environ.get(TOKEN_ENCRYPTION_KEYS, COMPOSE_KEYS)
    rows = seed(db_url, keys, args.users, args.prefix)
    args.output.write_text(json.dumps(rows, indent=2))
    args.output.chmod(0o600)
    for row in rows:
        print(f"{row['name']} {cast(str, row['token'])}")
    print(f"Wrote {len(rows)} users to {args.output}")


if __name__ == "__main__":
    main()
