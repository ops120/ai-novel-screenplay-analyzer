"""Client and pairing-code repository.

Tables:
  - api_clients: registered API clients with hashed tokens and scopes.
  - pairing_codes: ephemeral HMAC-signed codes for client pairing.
"""

import json
import time


def init_clients_schema(conn):
    """Create api_clients and pairing_codes tables."""
    conn.execute('''CREATE TABLE IF NOT EXISTS api_clients (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        token_hash TEXT NOT NULL UNIQUE,
        scopes TEXT NOT NULL DEFAULT '[]',
        mode TEXT NOT NULL DEFAULT 'external',
        revoked INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        last_used_at TEXT
    )''')
    conn.execute('''CREATE TABLE IF NOT EXISTS pairing_codes (
        code_hash TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        scopes TEXT NOT NULL DEFAULT '[]',
        mode TEXT NOT NULL DEFAULT 'external',
        used INTEGER NOT NULL DEFAULT 0,
        expires_at TEXT NOT NULL,
        created_at TEXT NOT NULL
    )''')


# --------------- api_clients CRUD ---------------

def _client_row(row):
    if row is None:
        return None
    return {
        "id": row["id"],
        "name": row["name"],
        "token_hash": row["token_hash"],
        "scopes": json.loads(row["scopes"]),
        "mode": row["mode"],
        "revoked": bool(row["revoked"]),
        "created_at": row["created_at"],
        "last_used_at": row["last_used_at"],
    }


def create_client(conn, client_id, name, token_hash, scopes, mode="external"):
    now = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
    conn.execute(
        "INSERT INTO api_clients (id, name, token_hash, scopes, mode, revoked, created_at) "
        "VALUES (?,?,?,?,?,0,?)",
        (client_id, name, token_hash, json.dumps(scopes), mode, now),
    )
    return {
        "id": client_id, "name": name, "token_hash": token_hash,
        "scopes": scopes, "mode": mode, "revoked": False,
        "created_at": now, "last_used_at": None,
    }


def get_client_by_token_hash(conn, token_hash):
    row = conn.execute(
        "SELECT * FROM api_clients WHERE token_hash=? AND revoked=0",
        (token_hash,),
    ).fetchone()
    return _client_row(row)


def get_client_by_id(conn, client_id):
    row = conn.execute(
        "SELECT * FROM api_clients WHERE id=?", (client_id,)
    ).fetchone()
    return _client_row(row)


def list_clients(conn):
    rows = conn.execute(
        "SELECT * FROM api_clients WHERE revoked=0 ORDER BY created_at DESC"
    ).fetchall()
    return [_client_row(r) for r in rows]


def revoke_client(conn, client_id):
    cur = conn.execute("UPDATE api_clients SET revoked=1 WHERE id=?", (client_id,))
    return cur.rowcount > 0


def delete_client(conn, client_id):
    cur = conn.execute("DELETE FROM api_clients WHERE id=?", (client_id,))
    return cur.rowcount > 0


def count_clients(conn):
    row = conn.execute("SELECT COUNT(*) AS cnt FROM api_clients").fetchone()
    return row["cnt"]


def update_last_used(conn, client_id):
    now = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
    conn.execute(
        "UPDATE api_clients SET last_used_at=? WHERE id=?", (now, client_id)
    )


# --------------- pairing_codes CRUD ---------------

def _code_row(row):
    if row is None:
        return None
    return {
        "code_hash": row["code_hash"],
        "name": row["name"],
        "scopes": json.loads(row["scopes"]),
        "mode": row["mode"],
        "used": bool(row["used"]),
        "expires_at": row["expires_at"],
        "created_at": row["created_at"],
    }


def create_pairing_code(conn, code_hash, name, scopes, mode, expires_at):
    now = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
    conn.execute(
        "INSERT INTO pairing_codes (code_hash, name, scopes, mode, used, expires_at, created_at) "
        "VALUES (?,?,?,?,0,?,?)",
        (code_hash, name, json.dumps(scopes), mode, expires_at, now),
    )


def get_pairing_code(conn, code_hash):
    row = conn.execute(
        "SELECT * FROM pairing_codes WHERE code_hash=?", (code_hash,)
    ).fetchone()
    return _code_row(row)


def mark_pairing_code_used(conn, code_hash):
    cur = conn.execute(
        "UPDATE pairing_codes SET used=1 WHERE code_hash=?", (code_hash,)
    )
    return cur.rowcount > 0
