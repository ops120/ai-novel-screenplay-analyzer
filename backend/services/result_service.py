"""Emit platform events on result publish.

Called from the analyze endpoint after nodes/edges are persisted.
Events carry only index-safe payloads (no body or evidence).
"""

from repositories import events as event_repo


def emit_result_published(conn, project_id, task_id, node_count, edge_count):
    """Insert a result_set.published event.

    payload contains only counts and IDs — no actual node/edge data.
    """
    event_repo.insert_event(
        conn,
        event_type="result_set.published",
        project_id=project_id,
        resource_type="result_set",
        resource_id=task_id or project_id,
        payload={
            "task_id": task_id or "",
            "node_count": node_count,
            "edge_count": edge_count,
        },
    )
