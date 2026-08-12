"""Idempotency-record repository.

Stores request fingerprints so that duplicate submissions with the same
idempotency key and body hash are replayed, while mismatched bodies
return 409 Conflict.
"""

import json
import time


def init_idempotency_schema(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS idempotency_records (
        idempotency_key TEXT PRIMARY KEY,
        request_hash TEXT NOT NULL,
        response_body TEXT NOT NULL,
        status_code INTEGER NOT NULL,
        created_at TEXT NOT NULL
    )''')


def get_record(conn, key):
    row = conn.execute(
        "SELECT * FROM idempotency_records WHERE idempotency_key=?",
        (key,),
    ).fetchone()
    if row is None:
        return None
    return {
        "idempotency_key": row["idempotency_key"],
        "request_hash": row["request_hash"],
        "response_body": row["response_body"],
        "status_code": row["status_code"],
        "created_at": row["created_at"],
    }


def create_record(conn, key, request_hash, response_body, status_code):
    now = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
    body_str = (
        json.dumps(response_body, ensure_ascii=False)
        if isinstance(response_body, dict)
        else str(response_body)
    )
    conn.execute(
        "INSERT INTO idempotency_records "
        "(idempotency_key, request_hash, response_body, status_code, created_at) "
        "VALUES (?,?,?,?,?)",
        (key, request_hash, body_str, status_code, now),
    )
