"""Tables for sign-in and sessions (#106, #107).

`PostgresStateStore.connect` runs SCHEMA right after the state store's own
schema, in the same transaction and under its advisory lock.

Every secret a caller presents (access token, refresh token, login code,
`state_C`) is stored only as its SHA-256 digest (`bytea`, 32 bytes). The
nonce is also stored hashed. The one value stored as-is is `verifier_c`, the
PKCE verifier this service sends to Clerk: it is single-use, deleted when the
callback consumes its row, and expires after 10 minutes.

Timestamps are always written from the service's clock, never `now()`, so
every expiry is decided by one clock (tests freeze it).
"""

SCHEMA = """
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
