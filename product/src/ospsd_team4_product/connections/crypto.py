"""Token encryption at rest (#111, step 1; #106 decision 10, option 1).

Provider tokens are stored only as AES-256-GCM ciphertext
(`cryptography`'s AESGCM). The keys come from one variable:

    TOKEN_ENCRYPTION_KEYS="<version>:<base64 of 32 bytes>[,<version>:<...>]"

The first entry is the current key: everything new is encrypted under it.
The others are only for decrypting rows written before a rotation
(`scripts/rotate_token_key.py` re-encrypts them). No key is ever stored in
the database; each row records only the `key_version` it was written with.

Every ciphertext is bound to its place by the associated data
`{user_id}:{provider}:{field}` (`field` is `access` or `refresh`), so a
ciphertext copied to another user's row, another provider or the other
token field fails to decrypt instead of being used there.

Configuration errors name the variable, never its value.
"""

import base64
import binascii
import os
import uuid
from collections.abc import Mapping
from typing import Literal

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ospsd_team4_product.config import ConfigError

TOKEN_ENCRYPTION_KEYS = "TOKEN_ENCRYPTION_KEYS"
KEY_BYTES = 32
NONCE_BYTES = 12

TokenField = Literal["access", "refresh"]


class DecryptionFailed(Exception):
    """A ciphertext did not decrypt: wrong associated data, an unknown key
    version, or tampering. Carries no key, ciphertext or plaintext."""


def associated_data(user_id: uuid.UUID, provider: str, field: TokenField) -> bytes:
    return f"{user_id}:{provider}:{field}".encode()


class TokenCipher:
    """Encrypts under the current key; decrypts under any configured one."""

    def __init__(self, keys: Mapping[int, bytes], current_version: int) -> None:
        if current_version not in keys:
            raise ValueError("the current key version must be one of the keys")
        self._keys = {version: AESGCM(key) for version, key in keys.items()}
        self.current_version = current_version

    @property
    def versions(self) -> frozenset[int]:
        return frozenset(self._keys)

    def encrypt(self, plaintext: str, aad: bytes) -> tuple[int, bytes]:
        """`(key_version, nonce ‖ ciphertext)`, with a fresh random nonce."""
        nonce = os.urandom(NONCE_BYTES)
        sealed = self._keys[self.current_version].encrypt(
            nonce, plaintext.encode(), aad
        )
        return self.current_version, nonce + sealed

    def decrypt(self, key_version: int, blob: bytes, aad: bytes) -> str:
        key = self._keys.get(key_version)
        if key is None:
            raise DecryptionFailed(f"no key with version {key_version}")
        nonce, sealed = bytes(blob[:NONCE_BYTES]), bytes(blob[NONCE_BYTES:])
        try:
            return key.decrypt(nonce, sealed, aad).decode()
        except InvalidTag, ValueError, UnicodeDecodeError:
            raise DecryptionFailed("ciphertext did not decrypt") from None


def parse_keys(value: str | None) -> TokenCipher:
    """The cipher for a TOKEN_ENCRYPTION_KEYS value; raises ConfigError."""
    if value is None or not value.strip():
        raise ConfigError(f"Missing required configuration: {TOKEN_ENCRYPTION_KEYS}")
    keys: dict[int, bytes] = {}
    current: int | None = None
    for entry in value.split(","):
        version_text, separator, encoded = entry.strip().partition(":")
        if not separator or not version_text.isdigit() or int(version_text) < 1:
            raise ConfigError(
                f"{TOKEN_ENCRYPTION_KEYS} entries must have the form"
                " <version>:<base64 key>, with a positive whole-number version"
            )
        version = int(version_text)
        if version in keys:
            raise ConfigError(f"{TOKEN_ENCRYPTION_KEYS} has duplicate key versions")
        try:
            key = base64.b64decode(encoded, validate=True)
        except binascii.Error, ValueError:
            raise ConfigError(
                f"{TOKEN_ENCRYPTION_KEYS} has a key that is not valid base64"
            ) from None
        if len(key) != KEY_BYTES:
            raise ConfigError(f"{TOKEN_ENCRYPTION_KEYS} keys must be {KEY_BYTES} bytes")
        keys[version] = key
        current = version if current is None else current
    assert current is not None
    return TokenCipher(keys, current)


def load_cipher(environ: Mapping[str, str] = os.environ) -> TokenCipher:
    return parse_keys(environ.get(TOKEN_ENCRYPTION_KEYS))


def new_key_entry(version: int) -> str:
    """A fresh `<version>:<base64 key>` entry, for setup and rotation."""
    return f"{version}:{base64.b64encode(os.urandom(KEY_BYTES)).decode()}"
