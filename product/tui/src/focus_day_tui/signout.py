"""Signing out on this device, wherever the sign-in is kept (#108).

A run of focus-day keeps its sign-in in one place: the keychain, memory, or
(with `--store-token-in-file`) the credentials file. An earlier run may have
used another, so Sign out and Sign out everywhere, from the command palette
or as `--sign-out` / `--sign-out-all`, always look in the keychain and the
file too, whichever one this run uses. Each session found is revoked and its
entry deleted.

A credentials file that others could read is never used to sign in
(credentials.py), but signing out still revokes its session and deletes it:
that is exactly when the session should end.
"""

from collections.abc import Sequence
from pathlib import Path

from focus_day_tui.client import (
    ALREADY_ENDED,
    NOT_SIGNED_IN,
    SIGNED_OUT_EVERYWHERE,
    ApiClient,
)
from focus_day_tui.credentials import (
    Credential,
    CredentialStore,
    FileStore,
    InsecureCredentialFile,
    device_stores,
)


class _ExposedFile:
    """A credentials file others could read, opened only to sign it out."""

    def __init__(self, file: FileStore) -> None:
        self.file = file

    def load(self) -> Credential | None:
        return self.file.load_ignoring_mode()

    def save(self, credential: Credential) -> None:
        pass  # never kept: this session is being ended

    def clear(self) -> None:
        self.file.clear()


def other_stores(
    store: CredentialStore, api_url: str, *, home: Path | None = None
) -> list[CredentialStore]:
    """The places on this device, other than `store`'s kind, that may hold a
    sign-in for `api_url`."""
    return [
        other
        for other in device_stores(api_url, home=home)
        if type(other) is not type(store)
    ]


def _client_for(store: CredentialStore, like: ApiClient) -> ApiClient:
    try:
        return like.for_store(store)
    except InsecureCredentialFile:
        assert isinstance(store, FileStore)
        return like.for_store(_ExposedFile(store))


async def sign_out_device(
    client: ApiClient, stores: Sequence[CredentialStore], *, everywhere: bool
) -> str:
    """Sign out `client`, then every sign-in in `stores` (for the same API).

    Each session is revoked once. With `everywhere`, an account whose
    sessions were all ended already only has its other entries revoked and
    deleted. Returns what to tell the person, one line per distinct outcome.
    """
    messages: list[str] = []
    seen: set[str] = set()
    ended_everywhere: set[str] = set()
    for each in [client, *(_client_for(store, client) for store in stores)]:
        credential = each.credential
        if credential is None or credential.access_token in seen:
            each.forget()
            continue
        seen.add(credential.access_token)
        repeat = credential.user_id in ended_everywhere
        message = await each.sign_out(everywhere=everywhere and not repeat)
        if message == SIGNED_OUT_EVERYWHERE:
            ended_everywhere.add(credential.user_id)
        if not repeat and message not in messages:
            messages.append(message)
    if SIGNED_OUT_EVERYWHERE in messages and ALREADY_ENDED in messages:
        # Another entry's session was live and signed the account out.
        messages.remove(ALREADY_ENDED)
    return "\n".join(messages) or NOT_SIGNED_IN
