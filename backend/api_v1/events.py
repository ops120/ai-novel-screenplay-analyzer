"""API routes for platform events.

GET /api/events          -- cursor-paginated event list
GET /api/events/stream   -- SSE stream with Last-Event-ID reconnect
"""

import json
import threading
import queue

from fastapi import APIRouter, Request, Query
from fastapi.responses import StreamingResponse

from repositories import events as event_repo

router = APIRouter()

# Poll interval (seconds) for the SSE background thread.
POLL_INTERVAL_SEC = 2.0
# Heartbeat interval (seconds) for SSE keepalive.
HEARTBEAT_SEC = 15.0


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_db():
    """Open a connection using the same config as main.get_db."""
    import main
    return main.get_db()


def _format_sse(data: dict, event_id: int | None = None) -> str:
    """Format a dict as a Server-Sent Event."""
    lines = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"data: {json.dumps(data, ensure_ascii=False)}")
    return "\n".join(lines) + "\n\n"


def _row_to_sse(row: dict) -> str:
    """Convert a DB event row to an SSE frame string."""
    return _format_sse(
        {
            "cursor": row["cursor"],
            "event_type": row["event_type"],
            "project_id": row["project_id"],
            "resource_type": row["resource_type"],
            "resource_id": row["resource_id"],
            "payload": json.loads(row.get("payload_json") or "{}"),
            "occurred_at": row["occurred_at"],
        },
        event_id=row["cursor"],
    )


# ---------------------------------------------------------------------------
# GET /api/events  --  cursor-paginated list
# ---------------------------------------------------------------------------

@router.get("/api/events")
def list_events(
    project_id: str | None = Query(None),
    after: int | None = Query(None, alias="after"),
    limit: int = Query(100, ge=1, le=1000),
):
    """Return paginated events.  Query params: project_id, after (cursor), limit."""
    conn = _get_db()
    try:
        items, next_cursor, has_more = event_repo.list_events(
            conn, project_id=project_id, after_cursor=after, limit=limit,
        )
    finally:
        conn.close()
    return {
        "items": items,
        "next_cursor": next_cursor,
        "has_more": has_more,
    }


# ---------------------------------------------------------------------------
# GET /api/events/stream  --  SSE
# ---------------------------------------------------------------------------

_SENTINEL = object()


def _poller_thread(conn_factory, project_id, last_cursor, out_q, stop_event):
    """Background thread: polls DB for new events and pushes them into *out_q*.

    Stops when *stop_event* is set.  Sends _SENTINEL into the queue before
    returning so the generator knows the thread has exited.
    """
    conn = conn_factory()
    try:
        current_cursor = last_cursor
        while not stop_event.is_set():
            try:
                rows = event_repo.poll_events(conn, current_cursor, project_id)
                for row in rows:
                    current_cursor = row["cursor"]
                    out_q.put(row)
            except Exception:
                pass  # transient DB error; retry on next tick
            stop_event.wait(timeout=POLL_INTERVAL_SEC)
    finally:
        conn.close()
        out_q.put(_SENTINEL)


@router.get("/api/events/stream")
async def stream_events(request: Request, project_id: str | None = Query(None)):
    """SSE endpoint.

    Reconnect behaviour: pass ``Last-Event-ID`` header to resume from
    that cursor.  Without the header the stream starts from the latest
    event (only future events are delivered).
    """
    # Determine start cursor from Last-Event-ID header.
    last_id_header = request.headers.get("last-event-id")
    if last_id_header is not None:
        try:
            last_id = int(last_id_header)
        except (ValueError, TypeError):
            last_id = 0
    else:
        # No reconnect header: start from current max cursor (future-only).
        conn = _get_db()
        try:
            row = conn.execute(
                "SELECT COALESCE(MAX(cursor), 0) AS c FROM platform_events"
            ).fetchone()
            last_id = row["c"] if row else 0
        finally:
            conn.close()

    def _gen():
        # 1. Yield any existing events > last_id immediately (synchronous).
        conn = _get_db()
        try:
            existing = event_repo.poll_events(conn, last_id, project_id)
        finally:
            conn.close()

        current_cursor = last_id
        for row in existing:
            current_cursor = row["cursor"]
            yield _row_to_sse(row)

        # 2. Switch to background poller for future events.
        stop_event = threading.Event()
        event_queue: queue.Queue = queue.Queue()
        poller = threading.Thread(
            target=_poller_thread,
            args=(_get_db, project_id, current_cursor, event_queue, stop_event),
            daemon=True,
        )
        poller.start()

        try:
            while True:
                try:
                    item = event_queue.get(timeout=HEARTBEAT_SEC)
                except queue.Empty:
                    yield ": heartbeat\n\n"
                    continue

                if item is _SENTINEL:
                    break

                yield _row_to_sse(item)
        finally:
            stop_event.set()

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
