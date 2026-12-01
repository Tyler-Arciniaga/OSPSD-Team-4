"""Records of the sign-in tables (schema.py) and the acting user.

Fields ending in `_hash` hold `sha256(secret)`, never the secret itself.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class CurrentUser:
    """The verified caller, as the `current_user` dependency returns it.

    `authenticated_at` is when the user last signed in with Clerk (refreshing
    keeps it), for checks on sensitive actions (#110).
    """

    id: uuid.UUID
    display_name: str
    session_id: uuid.UUID
    authenticated_at: datetime


@dataclass(frozen=True)
class User:
    id: uuid.UUID
    display_name: str


@dataclass(frozen=True)
class Account:
    """A user's own account record, as `GET /v1/me` shows it (#110)."""

    id: uuid.UUID
    display_name: str
    created_at: datetime


@dataclass(frozen=True)
class AuthRequest:
    """A pending sign-in: this service's values for Clerk, and the TUI's."""

    state_hash: bytes
    nonce_hash: bytes
    verifier_c: str
    challenge_t: str
    state_t: str
    redirect_uri: str
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class LoginCode:
    """A one-time code the TUI exchanges for a session."""

    code_hash: bytes
    user_id: uuid.UUID
    challenge_t: str
    redirect_uri: str
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class NewSession:
    """A session about to be created: its token hashes and expiries."""

    id: uuid.UUID
    access_hash: bytes
    access_expires_at: datetime
    refresh_hash: bytes
    refresh_expires_at: datetime
    created_at: datetime


@dataclass(frozen=True)
class Rotation:
    """New tokens for a session being refreshed."""

    access_hash: bytes
    access_expires_at: datetime
    refresh_hash: bytes


@dataclass(frozen=True)
class SessionInfo:
    """What a refresh needs to know about the session it rotated."""

    id: uuid.UUID
    user: User
    created_at: datetime
    refresh_expires_at: datetime


@dataclass(frozen=True)
class ReuseDetected:
    """A refresh presented the token the last rotation replaced: the session
    was revoked (reuse detection)."""

    session_id: uuid.UUID
    user_id: uuid.UUID
