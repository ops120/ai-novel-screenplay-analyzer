"""Model service: encryption-at-rest for LLM model secrets.

Master key sources (checked in order):
  1. OS keyring  → storymap/model-master-key/v1
  2. Environment → STORYMAP_MASTER_KEY_B64  (base64-encoded 32 bytes)

First run: loopback admin initializes a 256-bit master key.
No keyring + no env var → ready=false, refuse v003 migration.

Envelope format (JSON stored in api_key_ciphertext):
  {"algorithm":"AES-256-GCM","nonce":"<base64>","ciphertext":"<base64>","key_version":1}

Per-row migration:
  encrypt plaintext → verify decryption matches → clear plaintext column.
  Entire batch wrapped in a single transaction.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Dict, Optional


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_KEYRING_SERVICE = "storymap/model-master-key"
_KEYRING_USERNAME = "v1"
_ENV_VAR = "STORYMAP_MASTER_KEY_B64"
_KEY_VERSION = 1
_TEST_CONCURRENCY = 4
_TEST_TIMEOUT = 15


# ---------------------------------------------------------------------------
# Database helpers (mirrors main.py patterns)
# ---------------------------------------------------------------------------

def _get_main():
    """Lazy import main to avoid circular import at module level."""
    import main  # noqa: F811
    return main


def _connect_to(db_path: str) -> sqlite3.Connection:
    """Open a WAL-mode connection to *db_path* with FK enabled."""
    conn = sqlite3.connect(db_path, isolation_level=None, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        conn.execute("PRAGMA journal_mode = WAL")
    except sqlite3.OperationalError:
        pass
    return conn


def _get_db():
    """Get a connection via main's get_db()."""
    return _get_main().get_db()


def _db_file() -> str:
    return _get_main().DB_FILE


# ---------------------------------------------------------------------------
# Master key management
# ---------------------------------------------------------------------------

def _get_master_key_bytes() -> bytes:
    """Retrieve the 32-byte master key. Raises RuntimeError if unavailable."""
    # 1. Try keyring
    try:
        import keyring  # type: ignore
        stored = keyring.get_password(_KEYRING_SERVICE, _KEYRING_USERNAME)
        if stored:
            key = base64.b64decode(stored)
            if len(key) == 32:
                return key
    except Exception:
        pass

    # 2. Try environment variable
    b64 = os.environ.get(_ENV_VAR, "")
    if b64:
        key = base64.b64decode(b64)
        if len(key) == 32:
            return key

    raise RuntimeError(
        "Model secret master key unavailable. "
        "Set STORYMAP_MASTER_KEY_B64 (base64-encoded 32 bytes) "
        "or configure OS keyring."
    )


def _get_master_key_or_none() -> Optional[bytes]:
    """Return the master key bytes, or None if unavailable."""
    try:
        return _get_master_key_bytes()
    except RuntimeError:
        return None


def _init_master_key() -> bytes:
    """Generate and persist a new 256-bit master key. Returns the key bytes.

    Tries keyring first; falls back to env-var guidance.
    """
    key = secrets.token_bytes(32)
    b64 = base64.b64encode(key).decode("ascii")

    try:
        import keyring  # type: ignore
        keyring.set_password(_KEYRING_SERVICE, _KEYRING_USERNAME, b64)
        return key
    except Exception:
        pass

    # Keyring unavailable — store in env (caller must set it externally)
    os.environ[_ENV_VAR] = b64
    return key


# ---------------------------------------------------------------------------
# Encryption / Decryption
# ---------------------------------------------------------------------------

def _encrypt(key: bytes, plaintext: str) -> dict:
    """Encrypt *plaintext* with AES-256-GCM. Returns envelope dict."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = secrets.token_bytes(12)
    ct = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), None)
    return {
        "algorithm": "AES-256-GCM",
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(ct).decode("ascii"),
        "key_version": _KEY_VERSION,
    }


def _decrypt(key: bytes, envelope: dict) -> str:
    """Decrypt an envelope dict produced by _encrypt()."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = base64.b64decode(envelope["nonce"])
    ct = base64.b64decode(envelope["ciphertext"])
    return AESGCM(key).decrypt(nonce, ct, None).decode("utf-8")


# ---------------------------------------------------------------------------
# Migration v003: encrypt existing plaintext keys
# ---------------------------------------------------------------------------

_SECRET_COLUMNS = ("api_key_ciphertext", "key_version", "secret_migrated_at", "archived_at", "updated_at")


def _secret_columns_exist(conn: sqlite3.Connection) -> bool:
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(llm_models)").fetchall()}
    return all(c in cols for c in _SECRET_COLUMNS)


def run_v003_migration(db_path: Optional[str] = None) -> dict:
    """Encrypt all plaintext api_key rows in llm_models.

    Returns {"migrated": int}. Raises RuntimeError if master key unavailable.
    The entire migration runs in a single transaction.
    """
    path = db_path or _db_file()
    conn = _connect_to(path)
    try:
        if _secret_columns_exist(conn):
            return {"migrated": 0, "skipped": True, "reason": "columns_exist"}

        # Add new columns
        for col, ddl in [
            ("api_key_ciphertext", "ALTER TABLE llm_models ADD COLUMN api_key_ciphertext TEXT"),
            ("key_version",        "ALTER TABLE llm_models ADD COLUMN key_version INTEGER"),
            ("secret_migrated_at", "ALTER TABLE llm_models ADD COLUMN secret_migrated_at TEXT"),
            ("archived_at",        "ALTER TABLE llm_models ADD COLUMN archived_at TEXT"),
            ("updated_at",         "ALTER TABLE llm_models ADD COLUMN updated_at TEXT"),
        ]:
            try:
                conn.execute(ddl)
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    raise

        master_key = _get_master_key_bytes()
        if master_key is None:
            raise RuntimeError(
                "Master key unavailable — cannot migrate. "
                "Set STORYMAP_MASTER_KEY_B64 or configure keyring before running v003."
            )

        rows = conn.execute(
            "SELECT id, api_key FROM llm_models WHERE key_version IS NULL AND api_key != ''"
        ).fetchall()

        migrated = 0
        for row in rows:
            plain = row["api_key"]
            envelope = _encrypt(master_key, plain)
            # Verify round-trip before clearing plaintext
            check = _decrypt(master_key, envelope)
            if check != plain:
                raise RuntimeError(f"Decryption verification failed for model {row['id']}")

            now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            conn.execute(
                "UPDATE llm_models SET api_key_ciphertext=?, key_version=?, "
                "secret_migrated_at=?, api_key='' WHERE id=?",
                (json.dumps(envelope), _KEY_VERSION, now, row["id"]),
            )
            migrated += 1

        conn.commit()
        return {"migrated": migrated, "skipped": False}
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Readiness check
# ---------------------------------------------------------------------------

def check_readiness(db_path: Optional[str] = None) -> dict:
    """Return {"ready": bool, "source": str, "unmigrated": int}."""
    key = _get_master_key_or_none()
    source = "none"
    if key is not None:
        try:
            import keyring  # type: ignore
            stored = keyring.get_password(_KEYRING_SERVICE, _KEYRING_USERNAME)
            if stored:
                source = "keyring"
            else:
                source = "env"
        except Exception:
            source = "env"

    unmigrated = 0
    if key is not None:
        path = db_path or _db_file()
        conn = _connect_to(path)
        try:
            # If key_version column doesn't exist yet, all rows with api_key are unmigrated
            if _secret_columns_exist(conn):
                r = conn.execute(
                    "SELECT COUNT(*) AS c FROM llm_models "
                    "WHERE key_version IS NULL AND api_key != ''"
                ).fetchone()
                unmigrated = r["c"] if r else 0
            else:
                r = conn.execute(
                    "SELECT COUNT(*) AS c FROM llm_models WHERE api_key != ''"
                ).fetchone()
                unmigrated = r["c"] if r else 0
        finally:
            conn.close()

    return {"ready": key is not None, "source": source, "unmigrated": unmigrated}


# ---------------------------------------------------------------------------
# Test concurrency gate
# ---------------------------------------------------------------------------

_test_semaphore = asyncio.Semaphore(_TEST_CONCURRENCY)


@contextmanager
def _test_slot():
    """Acquire one test concurrency slot (blocking)."""
    loop = asyncio.get_event_loop()
    loop.run_until_complete(_test_semaphore.acquire())
    try:
        yield
    finally:
        _test_semaphore.release()


# ---------------------------------------------------------------------------
# Core model helpers
# ---------------------------------------------------------------------------

def _decrypt_api_key_for_model(row: sqlite3.Row) -> str:
    """Return the plaintext api_key for a model row.

    Prefers encrypted envelope; falls back to legacy plaintext.
    """
    ct_raw = row["api_key_ciphertext"] if "api_key_ciphertext" in row.keys() else None
    if ct_raw:
        envelope = json.loads(ct_raw) if isinstance(ct_raw, str) else ct_raw
        return _decrypt(_get_master_key_bytes(), envelope)
    return row["api_key"]


def get_model_decrypted(model_id: str, conn: Optional[sqlite3.Connection] = None) -> dict:
    """Fetch a model by id, decrypt its api_key. Raises 404-style dict if not found."""
    close = conn is None
    if conn is None:
        conn = _get_db()
    try:
        row = conn.execute("SELECT * FROM llm_models WHERE id=?", (model_id,)).fetchone()
        if not row or (row["archived_at"] if "archived_at" in row.keys() else None):
            raise ValueError(f"model {model_id!r} not found")
        api_key = _decrypt_api_key_for_model(row)
        return {
            "id": row["id"],
            "name": row["name"],
            "protocol": row["protocol"],
            "api_key": api_key,
            "base_url": row["base_url"],
            "model_id": row["model_id"],
            "is_default": bool(row["is_default"]),
        }
    finally:
        if close:
            conn.close()


def create_model(data: dict) -> dict:
    """Create a new LLM model. Returns {"status": "success", "id": ...}.

    *data* must contain: name, protocol, api_key, base_url, model_id.
    Optional: is_default (bool).
    """
    api_key = data.get("api_key", "")
    if not api_key:
        raise ValueError("api_key is required for new models")

    model_id = f"llm_{secrets.token_hex(8)}"
    master_key = _get_master_key_bytes()
    envelope = _encrypt(master_key, api_key)

    conn = _get_db()
    try:
        if data.get("is_default"):
            conn.execute("UPDATE llm_models SET is_default = 0")

        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        conn.execute(
            "INSERT INTO llm_models "
            "(id, name, protocol, api_key, base_url, model_id, is_default, "
            " api_key_ciphertext, key_version, secret_migrated_at, updated_at) "
            "VALUES (?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?)",
            (
                model_id,
                data["name"],
                data["protocol"],
                data["base_url"],
                data["model_id"],
                1 if data.get("is_default") else 0,
                json.dumps(envelope),
                _KEY_VERSION,
                now,
                now,
            ),
        )
        conn.commit()
        return {"status": "success", "id": model_id}
    finally:
        conn.close()


def update_model(model_id: str, data: dict) -> dict:
    """Update an existing LLM model. If data lacks api_key, the existing key is preserved."""
    conn = _get_db()
    try:
        row = conn.execute("SELECT * FROM llm_models WHERE id=?", (model_id,)).fetchone()
        if not row:
            raise ValueError(f"model {model_id!r} not found")
        if row["archived_at"] if "archived_at" in row.keys() else None:
            raise ValueError(f"model {model_id!r} is archived")

        api_key = data.get("api_key", "")
        if api_key:
            master_key = _get_master_key_bytes()
            envelope = _encrypt(master_key, api_key)
            # Verify round-trip
            check = _decrypt(master_key, envelope)
            if check != api_key:
                raise RuntimeError("encryption verification failed")

        if data.get("is_default"):
            conn.execute("UPDATE llm_models SET is_default = 0")

        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        if api_key:
            conn.execute(
                "UPDATE llm_models SET name=?, protocol=?, api_key='', base_url=?, "
                "model_id=?, is_default=?, api_key_ciphertext=?, key_version=?, "
                "secret_migrated_at=?, updated_at=? WHERE id=?",
                (
                    data.get("name", row["name"]),
                    data.get("protocol", row["protocol"]),
                    data.get("base_url", row["base_url"]),
                    data.get("model_id", row["model_id"]),
                    1 if data.get("is_default") else 0,
                    json.dumps(envelope),
                    _KEY_VERSION,
                    now,
                    now,
                    model_id,
                ),
            )
        else:
            conn.execute(
                "UPDATE llm_models SET name=?, protocol=?, base_url=?, "
                "model_id=?, is_default=?, updated_at=? WHERE id=?",
                (
                    data.get("name", row["name"]),
                    data.get("protocol", row["protocol"]),
                    data.get("base_url", row["base_url"]),
                    data.get("model_id", row["model_id"]),
                    1 if data.get("is_default") else 0,
                    now,
                    model_id,
                ),
            )
        conn.commit()
        return {"status": "success", "id": model_id}
    finally:
        conn.close()


def list_models() -> list:
    """List all non-archived models (never exposes api_key)."""
    conn = _get_db()
    try:
        rows = conn.execute(
            "SELECT * FROM llm_models "
            "WHERE archived_at IS NULL "
            "ORDER BY is_default DESC, created_at DESC"
        ).fetchall()
        return [_row_to_safe_dict(r) for r in rows]
    finally:
        conn.close()


def get_model(model_id: str) -> dict:
    """Fetch a single model (safe dict, no api_key). Raises ValueError if not found."""
    conn = _get_db()
    try:
        row = conn.execute("SELECT * FROM llm_models WHERE id=?", (model_id,)).fetchone()
        if not row:
            raise ValueError(f"model {model_id!r} not found")
        if row["archived_at"] if "archived_at" in row.keys() else None:
            raise ValueError(f"model {model_id!r} is archived")
        return _row_to_safe_dict(row)
    finally:
        conn.close()


def delete_model(model_id: str) -> dict:
    """Soft-delete: set archived_at instead of physically deleting."""
    conn = _get_db()
    try:
        row = conn.execute("SELECT id FROM llm_models WHERE id=?", (model_id,)).fetchone()
        if not row:
            raise ValueError(f"model {model_id!r} not found")
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        conn.execute("UPDATE llm_models SET archived_at=?, updated_at=? WHERE id=?",
                      (now, now, model_id))
        conn.commit()
        return {"status": "success", "archived": True}
    finally:
        conn.close()


async def test_model(model_id: str, conn: Optional[sqlite3.Connection] = None) -> dict:
    """Test model connectivity. 15s timeout, concurrency-limited.

    Returns {"status":"success", "message":..., "response":..., "model":...}.
    Raises ValueError (not found) or TimeoutError / Exception (upstream).
    """
    cfg = get_model_decrypted(model_id, conn=conn)
    api_key = cfg["api_key"]
    base_url = cfg["base_url"]
    protocol = cfg["protocol"]
    upstream_model = cfg["model_id"]

    headers = {}
    if protocol == "volcano":
        headers = {"Authorization": f"Bearer {api_key}"}
    elif protocol == "bailian":
        headers = {"Authorization": f"Bearer {api_key}", "X-DashScope-SSE": "enable"}

    def _do_test():
        from openai import OpenAI
        client = OpenAI(
            api_key=api_key,
            base_url=base_url,
            default_headers=headers if headers else None,
            timeout=10.0,
            max_retries=1,
        )
        return client.chat.completions.create(
            model=upstream_model,
            messages=[{"role": "user", "content": "hello, reply 'ok'"}],
            max_tokens=10,
        )

    await _test_semaphore.acquire()
    try:
        resp = await asyncio.wait_for(asyncio.to_thread(_do_test), timeout=_TEST_TIMEOUT)
    finally:
        _test_semaphore.release()

    content = (resp.choices[0].message.content or "").strip()
    return {
        "status": "success",
        "message": "connection OK",
        "response": content,
        "model": resp.model,
    }


# ---------------------------------------------------------------------------
# Old-API compatibility (called from main.py)
# ---------------------------------------------------------------------------

def legacy_list_models() -> list:
    """List models for the old /api/llm-models endpoint. Returns safe dicts."""
    return list_models()


def legacy_get_model(model_id: str) -> Optional[dict]:
    """Get a single model for old API, or None if not found."""
    try:
        return get_model(model_id)
    except ValueError:
        return None


def legacy_get_default() -> Optional[dict]:
    """Get the default model for old API, or None."""
    conn = _get_db()
    try:
        row = conn.execute(
            "SELECT * FROM llm_models WHERE is_default=1 AND archived_at IS NULL LIMIT 1"
        ).fetchone()
        if not row:
            return None
        return _row_to_safe_dict(row)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Response-safe dict builder (never exposes api_key)
# ---------------------------------------------------------------------------

def _row_to_safe_dict(row: sqlite3.Row) -> dict:
    """Convert a model row to a safe dict for API responses. Never includes api_key."""
    d = dict(row)
    d.pop("api_key", None)
    d.pop("api_key_ciphertext", None)
    d["has_secret"] = bool(
        d.get("key_version")
        or (d.get("api_key_ciphertext") if "api_key_ciphertext" in d else False)
    )
    d["is_default"] = bool(d.get("is_default"))
    d["is_archived"] = bool(d.get("archived_at"))
    for k in ("key_version", "secret_migrated_at", "archived_at", "updated_at"):
        if k in d and d[k] is not None:
            d[k] = str(d[k])
    return d
