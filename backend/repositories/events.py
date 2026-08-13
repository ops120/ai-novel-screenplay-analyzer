"""Event log repository — append-only event stream for platform audit trail."""

import json
import sqlite3
import time


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


class EventRepository:
    """Append-only event log."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def publish_event(self, event_type: str, *,
                      project_id: str | None = None,
                      resource_type: str = "",
                      resource_id: str = "",
                      payload: dict | None = None) -> int:
        """Write one event row. Returns the autoincrement cursor."""
        cur = self.conn.execute(
            "INSERT INTO event_log "
            "(project_id, event_type, resource_type, resource_id, payload_json, occurred_at) "
            "VALUES (?,?,?,?,?,?)",
            (project_id, event_type, resource_type, resource_id,
             json.dumps(payload or {}, ensure_ascii=False), _now_iso()),
        )
        return cur.lastrowid

    def get_events(self, project_id: str | None = None, *,
                   after_cursor: int = 0, limit: int = 100) -> list[dict]:
        """Read events, optionally filtered by project and after a cursor."""
        if project_id:
            rows = self.conn.execute(
                "SELECT * FROM event_log "
                "WHERE project_id=? AND cursor>? "
                "ORDER BY cursor ASC LIMIT ?",
                (project_id, after_cursor, limit),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM event_log WHERE cursor>? "
                "ORDER BY cursor ASC LIMIT ?",
                (after_cursor, limit),
            ).fetchall()
        return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Module-level convenience functions (used by api_v1/events.py and tests)
# ---------------------------------------------------------------------------

def insert_event(conn: sqlite3.Connection, event_type: str,
                 project_id: str, resource_type: str = "",
                 resource_id: str = "", payload: dict | None = None) -> int:
    """Insert one event and return the autoincrement cursor (lastrowid)."""
    repo = EventRepository(conn)
    return repo.publish_event(
        event_type,
        project_id=project_id,
        resource_type=resource_type,
        resource_id=resource_id,
        payload=payload,
    )


def list_events(conn: sqlite3.Connection,
                project_id: str | None = None,
                after_cursor: int | None = None,
                limit: int = 100) -> tuple[list[dict], int | None, bool]:
    """Cursor-paginated event list.  Returns (items, next_cursor, has_more)."""
    ac = after_cursor if after_cursor is not None else 0
    repo = EventRepository(conn)
    # Fetch limit+1 to detect whether more pages exist.
    items = repo.get_events(project_id, after_cursor=ac, limit=limit + 1)
    has_more = len(items) > limit
    if has_more:
        items = items[:limit]
    next_cursor = items[-1]["cursor"] if items and has_more else None
    return items, next_cursor, has_more


def poll_events(conn: sqlite3.Connection,
                after_cursor: int = 0,
                project_id: str | None = None) -> list[dict]:
    """Return events after *after_cursor*, for use in SSE streaming."""
    repo = EventRepository(conn)
    return repo.get_events(project_id, after_cursor=after_cursor, limit=1000)
