"""Re-encrypt every stored provider token under the current key (#111).

To rotate TOKEN_ENCRYPTION_KEYS:

1. Generate a key:
   `uv run python -c "from ospsd_team4_product.connections.crypto import new_key_entry; print(new_key_entry(2))"`
   (use the next unused version).
2. Put it FIRST in TOKEN_ENCRYPTION_KEYS, keeping the old key after it, e.g.
   `2:<new>,1:<old>`, and deploy: new writes use key 2, and rows still
   under key 1 keep decrypting.
3. Run this script with the same STATE_DB_URL and TOKEN_ENCRYPTION_KEYS:
   `uv run python scripts/rotate_token_key.py`
   It prints how many rows it re-encrypted and is safe to run again.
4. Remove the old key from TOKEN_ENCRYPTION_KEYS and deploy.

Keys never touch the database: each row records only its `key_version`.
The script prints counts only, never a key, token or database message.

Exit status: 0 on success, 1 if configuration or the database failed.
"""

import os
import sys
from collections.abc import Mapping

from ospsd_team4_product.config import STATE_DB_URL, ConfigError
from ospsd_team4_product.connections.crypto import DecryptionFailed, load_cipher
from ospsd_team4_product.connections.store import PostgresConnectionRepository
from ospsd_team4_product.store import PostgresStateStore, StoreError


def main(environ: Mapping[str, str] = os.environ) -> int:
    try:
        cipher = load_cipher(environ)
        url = environ.get(STATE_DB_URL)
        if not url:
            raise ConfigError(f"Missing required configuration: {STATE_DB_URL}")
        store = PostgresStateStore.connect(url, min_size=1, max_size=1)
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 1
    except StoreError:
        print(
            f"Cannot connect to state database; check {STATE_DB_URL}", file=sys.stderr
        )
        return 1
    try:
        rotated = PostgresConnectionRepository(store.pool, cipher).rotate_keys()
    except DecryptionFailed:
        print(
            "A row did not decrypt: TOKEN_ENCRYPTION_KEYS must still list the"
            " key it was written with",
            file=sys.stderr,
        )
        return 1
    except StoreError:
        print("The state database failed; nothing more was changed", file=sys.stderr)
        return 1
    finally:
        store.close()
    print(f"Re-encrypted {rotated} connection(s) under key {cipher.current_version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
