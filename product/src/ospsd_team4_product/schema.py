"""Every table of the state database, as an ordered list of migrations.

`PostgresStateStore.connect` (store.py) applies the migrations a database
has not had yet, in order, in one transaction under an advisory lock, and
records each one's number in `schema_migrations`. So every database (CI, a
local Postgres, production) and every instance ends at the same schema.

Changing the schema:

- Append a new migration. Never edit, reorder or remove one that has been
  released: a database that already applied it would never see the edit
  (tests/test_schema.py pins each migration's text). A change to a table is
  a new migration with `ALTER TABLE`, not an edit of its `CREATE TABLE`.
- Keep a migration additive (a new table, a nullable column or one with a
  default) while the release before it can still be rolled back to: the
  older code then runs on the newer schema. Reverting the code never undoes
  a migration.
- Migrations 1 and 2 use `IF NOT EXISTS` because databases created their
  tables before `schema_migrations` existed. Later ones need not.
- Migration 6 is the one deliberate exception to "additive": it drops and
  recreates the four state tables, because their old rows (keyed by a
  client-supplied `assignee`) have no owner to migrate them to (#109). It is
  not safe to roll back past; do not copy it for a change that can keep data.
- Plain SQL only. Only store.py runs it (tests/test_import_boundary.py).

Timestamps a migration's tables hold are written from the service's clock,
never `now()`, wherever an expiry depends on them (tests freeze the clock).
"""

from typing import LiteralString

# 1. The product's state: approved plans, remaining work and the
# completion log (store.py).
_STATE_TABLES = """
CREATE TABLE IF NOT EXISTS approved_plans (
    assignee text NOT NULL,
    day date NOT NULL,
    saved_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (assignee, day)
);

CREATE TABLE IF NOT EXISTS plan_blocks (
    assignee text NOT NULL,
    day date NOT NULL,
    position integer NOT NULL,
    issue_id text NOT NULL,
    title text NOT NULL,
    start_at text NOT NULL,
    end_at text NOT NULL,
    event_id text NOT NULL,
    PRIMARY KEY (assignee, day, position),
    UNIQUE (assignee, day, issue_id),
    FOREIGN KEY (assignee, day) REFERENCES approved_plans ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS plan_blocks_issue_id ON plan_blocks (issue_id);

CREATE TABLE IF NOT EXISTS remaining_work (
    assignee text NOT NULL,
    issue_id text NOT NULL,
    remaining_percent integer NOT NULL
        CHECK (remaining_percent BETWEEN 1 AND 100),
    PRIMARY KEY (assignee, issue_id)
);

CREATE TABLE IF NOT EXISTS progress_log (
    assignee text NOT NULL,
    day date NOT NULL,
    issue_id text NOT NULL,
    remaining_percent integer NOT NULL
        CHECK (remaining_percent BETWEEN 0 AND 100),
    recorded_at timestamptz NOT NULL,
    applied boolean NOT NULL DEFAULT false,
    PRIMARY KEY (assignee, day, issue_id)
);
"""

# 2. Sign-in and sessions (#106, #107; auth/store.py).
#
# Every secret a caller presents (access token, refresh token, login code,
# `state_C`) is stored only as its SHA-256 digest (`bytea`, 32 bytes). The
# nonce is also stored hashed. The one value stored as-is is `verifier_c`,
# the PKCE verifier this service sends to Clerk: it is single-use, deleted
# when the callback consumes its row, and expires after 10 minutes.
_SIGN_IN_TABLES = """
CREATE TABLE IF NOT EXISTS users (
    id uuid PRIMARY KEY,
    clerk_user_id text UNIQUE NOT NULL,
    display_name text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS sessions (
    id uuid PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES users ON DELETE CASCADE,
    access_hash bytea UNIQUE NOT NULL,
    access_expires_at timestamptz NOT NULL,
    -- The access token replaced by the last refresh, valid until it expires.
    previous_access_hash bytea,
    previous_access_expires_at timestamptz,
    refresh_hash bytea UNIQUE NOT NULL,
    refresh_expires_at timestamptz NOT NULL,
    -- The refresh token replaced by the last refresh: presenting it again
    -- revokes the session (reuse detection).
    previous_refresh_hash bytea,
    authenticated_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL,
    last_used_at timestamptz NOT NULL,
    revoked_at timestamptz
);

CREATE INDEX IF NOT EXISTS sessions_user_id ON sessions (user_id);
CREATE INDEX IF NOT EXISTS sessions_previous_access_hash
    ON sessions (previous_access_hash);
CREATE INDEX IF NOT EXISTS sessions_previous_refresh_hash
    ON sessions (previous_refresh_hash);

CREATE TABLE IF NOT EXISTS auth_requests (
    state_hash bytea PRIMARY KEY,
    nonce_hash bytea NOT NULL,
    verifier_c text NOT NULL,
    challenge_t text NOT NULL,
    state_t text NOT NULL,
    redirect_uri text NOT NULL,
    created_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS login_codes (
    code_hash bytea PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES users ON DELETE CASCADE,
    challenge_t text NOT NULL,
    redirect_uri text NOT NULL,
    created_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL,
    used_at timestamptz,
    -- The session the first use created, revoked if the code is used again.
    session_id uuid REFERENCES sessions ON DELETE SET NULL
);
"""

# 3. Per-user provider connections (#111; connections/repository.py).
#
# `provider_connections` holds tokens only as ciphertext (`access_ct`,
# `refresh_ct`, encrypted under key `key_version`); a row whose status is
# `reconnect_required` has its ciphertext nulled. `connect_requests` holds
# pending connects, found by `sha256(state)` and consumed once.
_CONNECTION_TABLES = """
CREATE TABLE provider_connections (
    id uuid PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    provider text NOT NULL
        CHECK (provider IN ('trello', 'google_calendar', 'dropbox')),
    status text NOT NULL CHECK (status IN ('active', 'reconnect_required')),
    external_account_id text NOT NULL,
    account_label text NOT NULL,
    scopes text[] NOT NULL DEFAULT '{}',
    settings jsonb NOT NULL DEFAULT '{}'::jsonb,
    access_ct bytea,
    refresh_ct bytea,
    key_version integer,
    access_expires_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id, provider),
    CHECK (
        status = 'reconnect_required'
        OR (access_ct IS NOT NULL AND key_version IS NOT NULL)
    )
);

CREATE TABLE connect_requests (
    state_hash bytea PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    -- The session that started the connect. Signing out deletes nothing here
    -- (sessions are revoked, not deleted), so the callback also checks
    -- revoked_at; deleting a session (or its user) removes its requests.
    session_id uuid NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    provider text NOT NULL
        CHECK (provider IN ('trello', 'google_calendar', 'dropbox')),
    pkce_verifier text NOT NULL,
    expires_at timestamptz NOT NULL
);
"""

# 4. Who booked each approved plan (#111), so disconnecting the calendar or
# the tracker can delete that user's plans (decision 12). Nullable: plans
# saved before #111 have no user. Migration 6 re-keys the state tables by
# user_id and drops this column along with them.
_PLAN_OWNER = """
ALTER TABLE approved_plans
    ADD COLUMN user_id uuid REFERENCES users(id) ON DELETE CASCADE;
CREATE INDEX approved_plans_user_id ON approved_plans (user_id);
"""

# 5. Rate limits shared by every instance (#117; ratelimit.py): one counter
# per key and one-minute window. `window_start` comes from the service's
# clock. Rows older than an hour are deleted at startup and on 1% of checks.
_RATE_LIMIT_TABLES = """
CREATE TABLE rate_limits (
    key text NOT NULL,
    window_start timestamptz NOT NULL,
    count integer NOT NULL,
    PRIMARY KEY (key, window_start)
);

CREATE INDEX rate_limits_window_start ON rate_limits (window_start);
"""

# Every table that holds a user's rows, by a `user_id` column that references
# `users`, in the order deleting an account empties them (#110): children
# before the tables they reference. `users` itself is deleted last, in the
# same transaction (auth/store.py `delete_user`).
#
# A migration that adds such a table adds it here too, as #109's re-keyed
# state tables (migration 6) and #116's `pending_approvals` (migration 7) did.
# `connect_requests` and `pending_approvals` reference `sessions`, so they go
# first; `plan_blocks` references `approved_plans`, so it goes before it.
# tests/auth/test_account.py fails if a table referencing `users` is missing.
# `auth_requests` holds no user: it is a sign-in still in progress.
USER_DATA_TABLES: tuple[LiteralString, ...] = (
    "connect_requests",
    "provider_connections",
    "pending_approvals",
    "plan_blocks",
    "approved_plans",
    "remaining_work",
    "progress_log",
    "login_codes",
    "sessions",
)

# 6. The state tables keyed by the signed-in user (#109), replacing the
# client-supplied `assignee`. Rows saved under an `assignee` name have no
# owner who can be identified, so they are dropped, not migrated (DEPLOYMENT.md).
_USER_KEYED_STATE = """
DROP TABLE IF EXISTS plan_blocks, approved_plans, remaining_work, progress_log
    CASCADE;

CREATE TABLE approved_plans (
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    day date NOT NULL,
    saved_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, day)
);

CREATE TABLE plan_blocks (
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    day date NOT NULL,
    position integer NOT NULL,
    issue_id text NOT NULL,
    title text NOT NULL,
    start_at text NOT NULL,
    end_at text NOT NULL,
    event_id text NOT NULL,
    PRIMARY KEY (user_id, day, position),
    UNIQUE (user_id, day, issue_id),
    FOREIGN KEY (user_id, day) REFERENCES approved_plans ON DELETE CASCADE
);

CREATE INDEX plan_blocks_issue_id ON plan_blocks (issue_id);

CREATE TABLE remaining_work (
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    issue_id text NOT NULL,
    remaining_percent integer NOT NULL
        CHECK (remaining_percent BETWEEN 1 AND 100),
    PRIMARY KEY (user_id, issue_id)
);

CREATE TABLE progress_log (
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    day date NOT NULL,
    issue_id text NOT NULL,
    remaining_percent integer NOT NULL
        CHECK (remaining_percent BETWEEN 0 AND 100),
    recorded_at timestamptz NOT NULL,
    applied boolean NOT NULL DEFAULT false,
    PRIMARY KEY (user_id, day, issue_id)
);
"""

# 7. Approvals bound to a user and a session (#116): a proposal's `approval_id`,
# single use, expiring after 30 minutes. `request_hash` is the SHA-256 of the
# canonical request and proposed plan; `connection_ids` the connection rows the
# proposal was made with. Sessions are revoked, not deleted, so signing out
# deletes the rows explicitly (auth/store.py); the cascade covers a session
# deleted later.
_PENDING_APPROVALS = """
CREATE TABLE pending_approvals (
    id uuid PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    session_id uuid NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    kind text NOT NULL CHECK (kind IN ('focus_day', 'progress')),
    request_hash bytea NOT NULL,
    connection_ids jsonb NOT NULL,
    created_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL
);

CREATE INDEX pending_approvals_user_id ON pending_approvals (user_id);
CREATE INDEX pending_approvals_session_id ON pending_approvals (session_id);
"""

# 7. Approvals bound to a user and a session (#116): a proposal's `approval_id`,
# single use, expiring after 30 minutes. `request_hash` is the SHA-256 of the
# canonical request and proposed plan; `connection_ids` the connection rows the
# proposal was made with. Sessions are revoked, not deleted, so signing out
# deletes the rows explicitly (auth/store.py); the cascade covers a session
# deleted later.
_PENDING_APPROVALS = """
CREATE TABLE pending_approvals (
    id uuid PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    session_id uuid NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    kind text NOT NULL CHECK (kind IN ('focus_day', 'progress')),
    request_hash bytea NOT NULL,
    connection_ids jsonb NOT NULL,
    created_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL
);

CREATE INDEX pending_approvals_user_id ON pending_approvals (user_id);
CREATE INDEX pending_approvals_session_id ON pending_approvals (session_id);
"""

# Migration N is MIGRATIONS[N - 1]. Append only.
MIGRATIONS: tuple[LiteralString, ...] = (
    _STATE_TABLES,
    _SIGN_IN_TABLES,
    _CONNECTION_TABLES,
    _PLAN_OWNER,
    _RATE_LIMIT_TABLES,
    _USER_KEYED_STATE,
    _PENDING_APPROVALS,
)
