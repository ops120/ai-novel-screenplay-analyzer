"""v003: Encrypt existing plaintext api_key in llm_models.

Adds columns:
  api_key_ciphertext, key_version, secret_migrated_at, archived_at, updated_at

For every row with a non-empty api_key and key_version IS NULL:
  1. Encrypt api_key with master key → envelope JSON
  2. Verify decryption matches original
  3. Store envelope in api_key_ciphertext
  4. Clear api_key to empty string
  All in a single transaction.
"""

from __future__ import annotations

import sys
import os

# Ensure backend/ is on the path so `services` and `main` can be imported.
_HERE = os.path.dirname(os.path.abspath(__file__))
_BACKEND = os.path.dirname(_HERE)
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)


def run(db_path: str | None = None) -> dict:
    """Execute the v003 migration. Returns {"migrated": int, ...}."""
    from services.model_service import run_v003_migration
    return run_v003_migration(db_path=db_path)


if __name__ == "__main__":
    result = run()
    print(f"v003 migration result: {result}")
