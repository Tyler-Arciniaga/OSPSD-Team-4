"""Where the TUI keeps its sign-in between runs (#106 decision 4, #108).

A `Credential` is the session the API issued: an access token, a refresh
token, their expiry times and who is signed in. It is kept in one of:

- the OS keychain (`keyring`), as one JSON entry under service `focus-day`
  and username = the API base URL. The default.
- memory only, when there is no keychain (a Linux box without a Secret
  Service, a container): the person signs in each time focus-day starts.
- `~/.config/focus-day/credentials.json`, only with `--store-token-in-file`.
  The file is created `0600`, and a file that group or others can read is
  refused rather than used.

Token values never leave this module except to the API; nothing here logs.
"""

import json
import os
import stat
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

import keyring
import keyring.backends.chainer
import keyring.backends.fail
import keyring.backends.null
import keyring.errors

KEYRING_SERVICE = "focus-day"
CREDENTIALS_FILE = Path(".config") / "focus-day" / "credentials.json"

NO_KEYCHAIN = (
    "No system keychain found; you will need to sign in each time you start "
    "focus-day. Use --store-token-in-file to keep it in a file readable only by you."
)


def file_warning(path: Path) -> str:
    return (
        f"Your sign-in is saved in {path}, readable only by you. Anyone who can "
        "read that file can use focus-day as you; focus-day --sign-out deletes it."
    )


class CredentialStoreError(Exception):
    """The credential could not be saved; it is still kept in memory."""


class InsecureCredentialFile(Exception):
    """The credentials file can be read by other users, so it is not used."""

    def __init__(self, path: Path) -> None:
        self.path = path
        super().__init__(
            f"{path} can be read by other users, so focus-day did not use it. "
            f"Delete it (rm {path}) and sign in again."
        )


@dataclass(frozen=True)
class Credential:
    access_token: str
    access_expires_at: datetime
    refresh_token: str
    refresh_expires_at: datetime
    user_id: str
    display_name: str

    def __repr__(self) -> str:
        # Keep tokens out of tracebacks, logs and debugger output.
        return f"Credential(user_id={self.user_id!r}, display_name=...)"

    def to_json(self) -> dict[str, str]:
        return {
            "access_token": self.access_token,
            "access_expires_at": self.access_expires_at.isoformat(),
            "refresh_token": self.refresh_token,
            "refresh_expires_at": self.refresh_expires_at.isoformat(),
            "user_id": self.user_id,
            "display_name": self.display_name,
        }

    @classmethod
    def from_json(cls, data: object) -> Credential | None:
        """A credential, or None when `data` is not one (a damaged entry)."""
        if not isinstance(data, dict):
            return None
        try:
            values = {name: data[name] for name in _FIELDS}
            if not all(isinstance(value, str) for value in values.values()):
                return None
            access, refresh = (
                datetime.fromisoformat(values["access_expires_at"]),
                datetime.fromisoformat(values["refresh_expires_at"]),
            )
        except KeyError, ValueError:
            return None
        if access.tzinfo is None or refresh.tzinfo is None:
            return None
        return cls(
            access_token=values["access_token"],
            access_expires_at=access,
            refresh_token=values["refresh_token"],
            refresh_expires_at=refresh,
            user_id=values["user_id"],
            display_name=values["display_name"],
        )


_FIELDS = (
    "access_token",
    "access_expires_at",
    "refresh_token",
    "refresh_expires_at",
    "user_id",
    "display_name",
)


class CredentialStore(Protocol):
    def load(self) -> Credential | None: ...

    def save(self, credential: Credential) -> None:
        """Raises CredentialStoreError when it could not be kept."""

    def clear(self) -> None: ...


class MemoryStore:
    """Kept for this run only."""

    def __init__(self, credential: Credential | None = None) -> None:
        self.credential = credential

    def load(self) -> Credential | None:
        return self.credential

    def save(self, credential: Credential) -> None:
        self.credential = credential

    def clear(self) -> None:
        self.credential = None


class KeyringStore:
    """One JSON entry in the OS keychain per API base URL."""

    def __init__(self, api_url: str) -> None:
        self.api_url = api_url

    def load(self) -> Credential | None:
        try:
            value = keyring.get_password(KEYRING_SERVICE, self.api_url)
        except keyring.errors.KeyringError:
            return None  # a locked or refused keychain: sign in again
        if value is None:
            return None
        try:
            return Credential.from_json(json.loads(value))
        except ValueError:
            return None

    def save(self, credential: Credential) -> None:
        try:
            keyring.set_password(
                KEYRING_SERVICE, self.api_url, json.dumps(credential.to_json())
            )
        except keyring.errors.KeyringError as exc:
            raise CredentialStoreError(
                "Could not save your sign-in to the system keychain; "
                "you will need to sign in again next time."
            ) from exc

    def clear(self) -> None:
        try:
            keyring.delete_password(KEYRING_SERVICE, self.api_url)
        except keyring.errors.PasswordDeleteError:
            pass  # nothing stored
        except keyring.errors.KeyringError:
            pass  # the in-memory copy is still dropped by the caller


class FileStore:
    """`credentials.json`, mode 0600, holding one entry per API base URL."""

    def __init__(self, path: Path, api_url: str) -> None:
        self.path = path
        self.api_url = api_url

    def _read_all(self, *, check_mode: bool = True) -> dict[str, Any]:
        """Raises InsecureCredentialFile for a file others can read, unless
        `check_mode` is False."""
        try:
            descriptor = os.open(self.path, os.O_RDONLY)
        except FileNotFoundError:
            return {}
        try:
            info = os.fstat(descriptor)
            if check_mode and _too_open(info):
                raise InsecureCredentialFile(self.path)
            with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
                descriptor = -1
                data = json.load(handle)
        except ValueError:
            return {}
        finally:
            if descriptor != -1:
                os.close(descriptor)
        return data if isinstance(data, dict) else {}

    def load(self) -> Credential | None:
        return Credential.from_json(self._read_all().get(self.api_url))

    def load_ignoring_mode(self) -> Credential | None:
        """The entry even when others could read the file. For signing out
        only: its session is revoked and the file deleted, never used."""
        return Credential.from_json(self._read_all(check_mode=False).get(self.api_url))

    def save(self, credential: Credential) -> None:
        try:
            entries = self._read_all()
        except InsecureCredentialFile:
            entries = {}  # replaced below by a fresh 0600 file
        entries[self.api_url] = credential.to_json()
        try:
            self._write_all(entries)
        except OSError as exc:
            raise CredentialStoreError(
                f"Could not save your sign-in to {self.path}; "
                "you will need to sign in again next time."
            ) from exc

    def clear(self) -> None:
        try:
            entries = self._read_all()
        except InsecureCredentialFile:
            entries = {}
        entries.pop(self.api_url, None)
        try:
            if entries:
                self._write_all(entries)
            else:
                self.path.unlink(missing_ok=True)
        except OSError:
            pass

    def _write_all(self, entries: dict[str, Any]) -> None:
        """Write a new 0600 file and move it into place, so it is never
        readable by others, not even for a moment."""
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        temporary.unlink(missing_ok=True)
        descriptor = os.open(
            temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_TRUNC, 0o600
        )
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                descriptor = -1
                json.dump(entries, handle)
            os.replace(temporary, self.path)
        finally:
            if descriptor != -1:
                os.close(descriptor)
            temporary.unlink(missing_ok=True)


def _too_open(info: os.stat_result) -> bool:
    """Group or others may read it, or it is someone else's file (POSIX)."""
    if not hasattr(os, "getuid"):
        return False  # Windows: no POSIX modes; the profile folder is private
    return bool(stat.S_IMODE(info.st_mode) & 0o077) or info.st_uid != os.getuid()


def keychain_available() -> bool:
    """False for keyring's fail or null backend, or a chainer with none."""
    backend = keyring.get_keyring()
    if isinstance(
        backend, keyring.backends.fail.Keyring | keyring.backends.null.Keyring
    ):
        return False
    if isinstance(backend, keyring.backends.chainer.ChainerBackend):
        return bool(backend.backends)
    return True


def credentials_path(home: Path | None = None) -> Path:
    return (home or Path.home()) / CREDENTIALS_FILE


def device_stores(api_url: str, *, home: Path | None = None) -> list[CredentialStore]:
    """Every place on this device that may hold a sign-in for `api_url`: the
    keychain (when there is one) and the credentials file. Signing out looks
    in all of them, whichever one this run uses."""
    stores: list[CredentialStore] = []
    if keychain_available():
        stores.append(KeyringStore(api_url))
    stores.append(FileStore(credentials_path(home), api_url))
    return stores


@dataclass(frozen=True)
class OpenedStore:
    store: CredentialStore
    # Shown once at startup, when there is something to say.
    notice: str | None = None


def open_store(
    api_url: str, *, in_file: bool = False, home: Path | None = None
) -> OpenedStore:
    """The store for `api_url`: the file when asked, else the keychain, else
    memory."""
    if in_file:
        path = credentials_path(home)
        return OpenedStore(FileStore(path, api_url), file_warning(path))
    if keychain_available():
        return OpenedStore(KeyringStore(api_url))
    return OpenedStore(MemoryStore(), NO_KEYCHAIN)
