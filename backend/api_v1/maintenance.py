"""Maintenance routes -- backup, restore, purge, health checks."""

import os

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, ConfigDict

import operation_runner

router = APIRouter(tags=["maintenance"])

# ---------- Admin token config ----------

ADMIN_TOKEN = os.environ.get("STORYMAP_ADMIN_TOKEN", "admin-secret-token")


def _require_admin(request: Request) -> None:
    """Raise 403 if the request lacks a valid admin token."""
    token = request.headers.get("X-Admin-Token", "")
    if token != ADMIN_TOKEN:
        raise HTTPException(status_code=403, detail={
            "status": "error", "error": "admin_required",
            "message": "X-Admin-Token header is required for this operation",
        })


# ---------- Schemas ----------

class BackupJobIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    backup_dir: str = Field("", max_length=1000)


class RestoreJobIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    backup_path: str = Field(..., min_length=1, max_length=1000)


class MaintenanceJobIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    kind: str = Field(..., pattern="^(purge)$")
    project_id: str = Field("", max_length=128)
    revision: str = Field("", max_length=128)
    confirmation_token: str = Field("", max_length=256)


# ---------- Health endpoints ----------

@router.get("/admin/live")
def live():
    """Liveness probe -- always 200."""
    return {"status": "ok"}


@router.get("/admin/ready")
def ready():
    """Readiness probe -- 503 during maintenance."""
    if operation_runner.is_maintenance_mode():
        raise HTTPException(status_code=503, detail={
            "status": "error", "error": "maintenance_mode",
            "message": "System is in maintenance mode",
        })
    return {"status": "ok", "ready": True}


# ---------- Backup ----------

@router.post("/backup-jobs")
def create_backup_job(body: BackupJobIn):
    """Create an async backup job."""
    job = operation_runner.create_job(
        operation_runner.KIND_BACKUP,
        {"backup_dir": body.backup_dir},
    )
    return {"status": "success", **job}


# ---------- Restore (admin only) ----------

@router.post("/restore-jobs")
def create_restore_job(body: RestoreJobIn, request: Request):
    """Create an async restore job.  Admin-only."""
    _require_admin(request)

    if not os.path.exists(body.backup_path):
        raise HTTPException(status_code=404, detail={
            "status": "error", "error": "backup_not_found",
            "message": f"Backup file not found: {body.backup_path}",
        })

    job = operation_runner.create_job(
        operation_runner.KIND_RESTORE,
        {"backup_path": body.backup_path},
    )
    return {"status": "success", **job}


# ---------- Purge / maintenance ----------

@router.post("/maintenance-jobs")
def create_maintenance_job(body: MaintenanceJobIn, request: Request):
    """Create a purge maintenance job.  Admin-only."""
    _require_admin(request)

    if body.kind == "purge":
        if not body.project_id:
            raise HTTPException(status_code=422, detail={
                "status": "error", "error": "missing_project_id",
                "message": "project_id is required for purge",
            })
        if not body.revision:
            raise HTTPException(status_code=422, detail={
                "status": "error", "error": "missing_revision",
                "message": "revision is required for purge",
            })
        if not body.confirmation_token:
            raise HTTPException(status_code=422, detail={
                "status": "error", "error": "missing_confirmation_token",
                "message": "confirmation_token is required for purge",
            })
        job = operation_runner.create_job(
            operation_runner.KIND_PURGE,
            {
                "project_id": body.project_id,
                "revision": body.revision,
                "confirmation_token": body.confirmation_token,
            },
        )
        return {"status": "success", **job}

    raise HTTPException(status_code=400, detail={
        "status": "error", "error": "unknown_kind",
        "message": f"Unknown maintenance job kind: {body.kind!r}",
    })
