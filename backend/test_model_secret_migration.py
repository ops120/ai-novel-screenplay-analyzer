"""Tests for v003 secret encryption migration.

After migration:
  - No plaintext api_key in DB
  - API responses never expose api_key
  - Service can decrypt the stored secret
  - has_secret=true in safe response dicts
"""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

# Generate a valid 256-bit master key for testing
_TEST_MASTER_KEY_B64 = base64.b64encode(os.urandom(32)).decode("ascii")


def _make_temp_db_with_model(plain_key: str = "sk-secret") -> str:
    """Create a temp DB with legacy schema + one model row."""
    tmp = tempfile.NamedTemporaryFile(prefix="storymap_v003_", suffix=".db", delete=False)
    tmp.close()
    conn = sqlite3.connect(tmp.name)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute(
        "CREATE TABLE llm_models ("
        "id TEXT PRIMARY KEY, name TEXT NOT NULL, protocol TEXT NOT NULL, "
        "api_key TEXT NOT NULL, base_url TEXT NOT NULL, model_id TEXT NOT NULL, "
        "is_default INTEGER DEFAULT 0, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP"
        ")"
    )
    conn.execute(
        "INSERT INTO llm_models (id, name, protocol, api_key, base_url, model_id) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        ("llm_test1", "Test Model", "openai", plain_key, "https://api.example.com/v1", "gpt-4"),
    )
    conn.commit()
    conn.close()
    return tmp.name


def _import_model_service():
    """Import model_service with env-var master key set."""
    for mod_name in ("main", "services.model_service", "services", "migrations.v003_secret_encryption"):
        if mod_name in sys.modules:
            del sys.modules[mod_name]
    os.environ["STORYMAP_MASTER_KEY_B64"] = _TEST_MASTER_KEY_B64
    from services import model_service
    return model_service


class V003MigrationTest(unittest.TestCase):
    def setUp(self):
        self.db_path = _make_temp_db_with_model("sk-secret")

    def tearDown(self):
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.db_path + suffix)
            except FileNotFoundError:
                pass

    def test_migration_adds_columns_and_encrypts(self):
        ms = _import_model_service()
        result = ms.run_v003_migration(self.db_path)
        self.assertEqual(result["migrated"], 1)

        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM llm_models WHERE id='llm_test1'").fetchone()
        # api_key cleared
        self.assertEqual(row["api_key"], "")
        # ciphertext present
        self.assertIsNotNone(row["api_key_ciphertext"])
        envelope = json.loads(row["api_key_ciphertext"])
        self.assertEqual(envelope["algorithm"], "AES-256-GCM")
        self.assertIn("nonce", envelope)
        self.assertIn("ciphertext", envelope)
        self.assertEqual(envelope["key_version"], 1)
        # timestamps set
        self.assertIsNotNone(row["secret_migrated_at"])
        conn.close()

    def test_migration_no_plaintext_in_db(self):
        """After migration, no row should contain the original plaintext."""
        ms = _import_model_service()
        ms.run_v003_migration(self.db_path)

        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        # Search all text columns for the secret
        for row in conn.execute("SELECT * FROM llm_models").fetchall():
            for val in row:
                if isinstance(val, str):
                    self.assertNotIn("sk-secret", val,
                                     f"Plaintext 'sk-secret' found in DB: {val!r}")
        conn.close()

    def test_migration_verifies_decryption(self):
        """Service can decrypt the stored secret after migration."""
        ms = _import_model_service()
        ms.run_v003_migration(self.db_path)

        # Manually read the encrypted envelope and decrypt
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT api_key_ciphertext FROM llm_models WHERE id='llm_test1'").fetchone()
        envelope = json.loads(row["api_key_ciphertext"])

        key = ms._get_master_key_bytes()
        decrypted = ms._decrypt(key, envelope)
        self.assertEqual(decrypted, "sk-secret")
        conn.close()

    def test_migration_idempotent(self):
        """Running migration twice should not re-encrypt already-migrated rows."""
        ms = _import_model_service()
        r1 = ms.run_v003_migration(self.db_path)
        self.assertEqual(r1["migrated"], 1)
        r2 = ms.run_v003_migration(self.db_path)
        self.assertEqual(r2["migrated"], 0)
        self.assertTrue(r2.get("skipped"))

    def test_readiness_check(self):
        ms = _import_model_service()
        readiness = ms.check_readiness(self.db_path)
        self.assertTrue(readiness["ready"])
        self.assertEqual(readiness["unmigrated"], 1)

        ms.run_v003_migration(self.db_path)
        readiness = ms.check_readiness(self.db_path)
        self.assertEqual(readiness["unmigrated"], 0)

    def test_no_master_key_refuses_migration(self):
        """Without a master key, migration should raise RuntimeError."""
        for mod_name in ("main", "services.model_service", "services"):
            if mod_name in sys.modules:
                del sys.modules[mod_name]
        # Clear env var
        os.environ.pop("STORYMAP_MASTER_KEY_B64", None)

        from services import model_service
        with self.assertRaises(RuntimeError):
            model_service.run_v003_migration(self.db_path)

    def test_response_never_exposes_api_key(self):
        """API response dicts should never contain api_key."""
        ms = _import_model_service()
        ms.run_v003_migration(self.db_path)

        # Monkey-patch _get_db to use our temp DB
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row

        # Build a safe dict from the migrated row
        row = conn.execute("SELECT * FROM llm_models WHERE id='llm_test1'").fetchone()
        safe = ms._row_to_safe_dict(row)
        self.assertNotIn("api_key", safe)
        self.assertNotIn("api_key_ciphertext", safe)
        self.assertTrue(safe.get("has_secret"))
        conn.close()


class ModelServiceDecryptTest(unittest.TestCase):
    """Test that the service can round-trip encrypt/decrypt."""

    def test_encrypt_decrypt_round_trip(self):
        ms = _import_model_service()
        key = ms._get_master_key_bytes()
        secret = "sk-my-secret-key-12345"
        envelope = ms._encrypt(key, secret)
        self.assertEqual(envelope["algorithm"], "AES-256-GCM")
        decrypted = ms._decrypt(key, envelope)
        self.assertEqual(decrypted, secret)

    def test_different_encryptions_produce_different_ciphertext(self):
        """Same plaintext encrypted twice should produce different nonces/ciphertexts."""
        ms = _import_model_service()
        key = ms._get_master_key_bytes()
        e1 = ms._encrypt(key, "same-text")
        e2 = ms._encrypt(key, "same-text")
        self.assertNotEqual(e1["nonce"], e2["nonce"])
        self.assertNotEqual(e1["ciphertext"], e2["ciphertext"])


if __name__ == "__main__":
    unittest.main()
