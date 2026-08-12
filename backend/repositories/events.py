"""Repository for durable platform events.

Provides insert / list / poll operations backed by an auto-increment
cursor in SQLite.
"""

import json
import time


def init_events_schema(conn):
    """Create the platform_events table.  Called from init_db()."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS platform_events (
            cursor      INTEGER PRIMARY KEY AUTOINCREMENT,
            event_type  TEXT    NOT NULL,
            project_id  TEXT    NOT NULL,
            resource_type TEXT  NOT NULL DEFAULT '',
            resource_id TEXT    NOT NULL DEFAULT '',
            payload_json TEXT   NOT NULL DEFAULT '{}',
            occurred_at TEXT    NOT NULL
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pe_proj_cursor "
        "ON platform_events(project_id, cursor)"
    )


def insert_event(conn, event_type, project_id, resource_type, resource_id, payload):
    """Insert one event. Returns the new cursor."""
    now = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
    payload_str = json.dumps(payload, ensure_ascii=False) if payload else "{}"
    cur = conn.execute(
        "INSERT INTO platform_events "
        "(event_type, project_id, resource_type, resource_id, payload_json, occurred_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (event_type, project_id, resource_type, resource_id, payload_str, now),
    )
    return cur.lastrowid


def list_events(conn, project_id=None, after_cursor=None, limit=100):
    """Return (items, next_cursor, has_more) with cursor pagination."""
    limit = max(1, min(int(limit or 100), 1000))
    query = "SELECT * FROM platform_events WHERE 1=1"
    params: list = []
    if project_id:
        query += " AND project_id = ?"
        params.append(project_id)
    if after_cursor is not None:
        query += " AND cursor > ?"
        params.append(int(after_cursor))
    query += " ORDER BY cursor ASC LIMIT ?"
    params.append(limit + 1)  # fetch one extra to detect has_more

    rows = conn.execute(query, params).fetchall()
    has_more = len(rows) > limit
    items = [dict(r) for r in rows[:limit]]
    next_cursor = items[-1]["cursor"] if (items and has_more) else None
    return items, next_cursor, has_more


def poll_events(conn, after_cursor, project_id=None):
    """Return events with cursor > after_cursor (newest only).

    Used by the SSE poller background thread.
    """
    query = "SELECT * FROM platform_events WHERE cursor > ?"
    params: list = [int(after_cursor)]
    if project_id:
        query += " AND project_id = ?"
        params.append(project_id)
    query += " ORDER BY cursor ASC"
    return [dict(r) for r in conn.execute(query, params).fetchall()]
