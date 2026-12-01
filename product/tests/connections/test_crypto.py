"""Token encryption (connections/crypto.py) and TOKEN_ENCRYPTION_KEYS."""

import base64
import logging
import uuid

import pytest
from fastapi.testclient import TestClient

from ospsd_team4_product.config import ConfigError
from ospsd_team4_product.connections.crypto import (
    DecryptionFailed,
    TokenCipher,
    associated_data,
    new_key_entry,
    parse_keys,
)
from ospsd_team4_product.main import app
from tests.app_support import FAKES
from tests.connections.support import ALICE, BOB

KEY_1 = new_key_entry(1)
TOKEN = "trello-access-token-plaintext"


@pytest.fixture
def cipher() -> TokenCipher:
    return parse_keys(KEY_1)


def test_round_trip_and_a_fresh_nonce_each_time(cipher: TokenCipher) -> None:
    aad = associated_data(ALICE, "trello", "access")

    version, first = cipher.encrypt(TOKEN, aad)
    _, second = cipher.encrypt(TOKEN, aad)

    assert version == 1
    assert first != second
    assert TOKEN.encode() not in first
    assert cipher.decrypt(version, first, aad) == TOKEN
    assert cipher.decrypt(version, second, aad) == TOKEN


@pytest.mark.parametrize(
    ("user", "provider", "field"),
    [
        (BOB, "trello", "access"),  # A's ciphertext moved into B's row
        (ALICE, "trello", "refresh"),  # an access token in the refresh field
        (ALICE, "dropbox", "access"),  # another provider
    ],
)
def test_ciphertext_only_decrypts_in_its_own_place(
    cipher: TokenCipher, user: uuid.UUID, provider: str, field: str
) -> None:
    version, blob = cipher.encrypt(TOKEN, associated_data(ALICE, "trello", "access"))

    with pytest.raises(DecryptionFailed) as raised:
        cipher.decrypt(version, blob, associated_data(user, provider, field))  # type: ignore[arg-type]

    assert TOKEN not in str(raised.value)


def test_tampering_and_unknown_versions_fail(cipher: TokenCipher) -> None:
    aad = associated_data(ALICE, "trello", "access")
    version, blob = cipher.encrypt(TOKEN, aad)
    tampered = blob[:-1] + bytes([blob[-1] ^ 1])

    with pytest.raises(DecryptionFailed):
        cipher.decrypt(version, tampered, aad)
    with pytest.raises(DecryptionFailed):
        cipher.decrypt(7, blob, aad)


def test_the_first_key_is_current_and_older_keys_still_decrypt() -> None:
    aad = associated_data(ALICE, "dropbox", "refresh")
    old = parse_keys(KEY_1)
    version, blob = old.encrypt(TOKEN, aad)
    rotated = parse_keys(f"{new_key_entry(2)},{KEY_1}")

    assert rotated.current_version == 2
    assert rotated.encrypt(TOKEN, aad)[0] == 2
    assert rotated.decrypt(version, blob, aad) == TOKEN


SHORT_KEY = base64.b64encode(b"k" * 31).decode()
GOOD_KEY = base64.b64encode(b"s" * 32).decode()
BAD_VALUES = {
    "missing": None,
    "empty": "  ",
    "31-byte key": f"1:{SHORT_KEY}",
    "duplicate versions": f"1:{GOOD_KEY},1:{GOOD_KEY}",
    "not base64": "1:not*base64*at*all*but*long*enough*to*be*a*key==",
    "no version": GOOD_KEY,
}


@pytest.mark.parametrize("value", BAD_VALUES.values(), ids=BAD_VALUES.keys())
def test_bad_keys_are_refused_without_echoing_them(value: str | None) -> None:
    with pytest.raises(ConfigError) as raised:
        parse_keys(value)

    message = str(raised.value)
    assert "TOKEN_ENCRYPTION_KEYS" in message
    for secret in (SHORT_KEY, GOOD_KEY, "not*base64"):
        assert secret not in message


@pytest.mark.parametrize("value", BAD_VALUES.values(), ids=BAD_VALUES.keys())
def test_startup_refuses_bad_keys(
    value: str | None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    for name, setting in FAKES.items():
        monkeypatch.setenv(name, setting)
    if value is None:
        monkeypatch.delenv("TOKEN_ENCRYPTION_KEYS")
    else:
        monkeypatch.setenv("TOKEN_ENCRYPTION_KEYS", value)

    with pytest.raises(ConfigError, match="TOKEN_ENCRYPTION_KEYS"), TestClient(app):
        pass

    assert "startup_config_invalid" in caplog.text
    for secret in (SHORT_KEY, GOOD_KEY, "not*base64"):
        assert secret not in caplog.text
