"""Emit platform events on job state changes.

Called from task_engine.update_task_status after DB commit.
Events carry only index-safe payloads (no secrets or body text).
"""

from repositories import events as event_repo


def emit_job_state_change(conn, task_id, project_id, kind, status,
                          completed=0, total_chunks=0):
    """Insert a job.state_changed event.

    payload contains only index metadata — no system_prompt, model_id,
    or body text.
    """
    event_repo.insert_event(
        conn,
        event_type="job.state_changed",
        project_id=project_id,
        resource_type="task",
        resource_id=task_id,
        payload={
            "task_id": task_id,
            "kind": kind,
            "status": status,
            "completed": completed,
            "total_chunks": total_chunks,
        },
    )
