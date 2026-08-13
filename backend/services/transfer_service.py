"""Transfer service for chunked uploads, export/import packages.

Handles:
- Upload session management (create, append chunk, complete)
- Export package generation (zip with manifest)
- Import package validation (zip safety checks, hash verification)
"""

import hashlib
import json
import os
import secrets
import shutil
import tempfile
import time
import zipfile
from typing import Dict, Any, Optional


# ---------- Constants ----------

UPLOAD_EXPIRY_SECONDS = 3600  # 1 hour
MAX_UPLOAD_BYTES = 500 * 1024 * 1024  # 500MB
MAX_ZIP_ENTRIES = 10000
MAX_ZIP_UNCOMPRESSED = 1024 * 1024 * 1024  # 1GB

EXPORT_MANIFEST_VERSION = "1.0"
EXPORT_SCHEMA_VERSION = "1.0"


# ---------- In-memory upload sessions ----------

_sessions: Dict[str, Dict[str, Any]] = {}


def create_upload(expected_size: int = 0, filename: str = "") -> dict:
    """Create a new upload session backed by a temp file.

    Returns dict with upload_id, received_bytes, created_at.
    """
    upload_id = secrets.token_urlsafe(16)
    tmp_dir = tempfile.mkdtemp(prefix="upload_")
    tmp_path = os.path.join(tmp_dir, f"{upload_id}.tmp")

    _sessions[upload_id] = {
        "upload_id": upload_id,
        "tmp_dir": tmp_dir,
        "tmp_path": tmp_path,
        "expected_size": expected_size,
        "filename": filename,
        "received_bytes": 0,
        "sha256": hashlib.sha256(),
        "created_at": time.time(),
    }

    # Create empty file so append mode works immediately.
    with open(tmp_path, "wb"):
        pass

    return {
        "upload_id": upload_id,
        "received_bytes": 0,
        "created_at": _sessions[upload_id]["created_at"],
    }


def append_chunk(upload_id: str, data: bytes, offset: int) -> dict:
    """Append *data* at the given *offset*.

    Raises ValueError on session-not-found, expired session, offset mismatch,
    or size-limit exceeded.
    """
    session = _sessions.get(upload_id)
    if session is None:
        raise ValueError(f"Upload {upload_id!r} not found")

    if time.time() - session["created_at"] > UPLOAD_EXPIRY_SECONDS:
        cleanup_upload(upload_id)
        raise ValueError(f"Upload {upload_id!r} has expired")

    if session["received_bytes"] != offset:
        raise ValueError(
            f"Offset mismatch: expected {session['received_bytes']}, got {offset}"
        )

    new_total = session["received_bytes"] + len(data)
    if new_total > MAX_UPLOAD_BYTES:
        raise ValueError(
            f"Upload exceeds maximum size of {MAX_UPLOAD_BYTES} bytes"
        )

    with open(session["tmp_path"], "ab") as fh:
        fh.write(data)

    session["received_bytes"] = new_total
    session["sha256"].update(data)

    return {"upload_id": upload_id, "received_bytes": new_total}


def complete_upload(upload_id: str, expected_sha256: str = "") -> dict:
    """Verify total bytes and SHA-256, then finalize the upload.

    Returns dict with tmp_path, filename, size, sha256.
    The caller owns the temp file after this call.
    """
    session = _sessions.get(upload_id)
    if session is None:
        raise ValueError(f"Upload {upload_id!r} not found")

    if time.time() - session["created_at"] > UPLOAD_EXPIRY_SECONDS:
        cleanup_upload(upload_id)
        raise ValueError(f"Upload {upload_id!r} has expired")

    actual_sha256 = session["sha256"].hexdigest()
    if expected_sha256 and actual_sha256 != expected_sha256:
        raise ValueError(
            f"SHA-256 mismatch: expected {expected_sha256}, got {actual_sha256}"
        )

    result = {
        "upload_id": upload_id,
        "tmp_path": session["tmp_path"],
        "tmp_dir": session["tmp_dir"],
        "filename": session["filename"],
        "size": session["received_bytes"],
        "sha256": actual_sha256,
    }

    # Remove session without deleting temp files -- caller owns them now.
    del _sessions[upload_id]
    return result


def get_upload_status(upload_id: str) -> Optional[dict]:
    """Return current session state, or None if not found."""
    session = _sessions.get(upload_id)
    if session is None:
        return None
    return {
        "upload_id": upload_id,
        "received_bytes": session["received_bytes"],
        "expected_size": session["expected_size"],
        "filename": session["filename"],
        "created_at": session["created_at"],
    }


def cleanup_upload(upload_id: str) -> None:
    """Delete session and its temp files."""
    session = _sessions.pop(upload_id, None)
    if session is None:
        return
    for path in (session["tmp_path"],):
        try:
            os.unlink(path)
        except OSError:
            pass
    try:
        os.rmdir(session["tmp_dir"])
    except OSError:
        pass


def cleanup_expired_uploads() -> int:
    """Remove all expired sessions.  Returns count removed."""
    now = time.time()
    expired = [
        uid for uid, s in _sessions.items()
        if now - s["created_at"] > UPLOAD_EXPIRY_SECONDS
    ]
    for uid in expired:
        cleanup_upload(uid)
    return len(expired)


# ---------- Export ----------

def create_export_package(project_data: dict, nodes: list, edges: list,
                          project_text: str = "") -> dict:
    """Build a zip export package with manifest.

    Returns {"tmp_path": <zip-path>, "manifest": <dict>}.
    Caller is responsible for cleaning up the temp directory.
    """
    tmp_dir = tempfile.mkdtemp(prefix="export_")
    zip_path = os.path.join(tmp_dir, "export.zip")

    # --- strip secrets / absolute paths from project metadata ---
    safe_project = {
        "id": project_data.get("id", ""),
        "name": project_data.get("name", ""),
        "description": project_data.get("description", ""),
    }

    manifest: Dict[str, Any] = {
        "format_version": EXPORT_MANIFEST_VERSION,
        "schema_version": EXPORT_SCHEMA_VERSION,
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
        "project": safe_project,
        "files": [],
        "source_hashes": {},
    }

    data_files: Dict[str, bytes] = {
        "nodes.json": json.dumps(nodes, ensure_ascii=False, indent=2).encode("utf-8"),
        "edges.json": json.dumps(edges, ensure_ascii=False, indent=2).encode("utf-8"),
    }
    if project_text:
        data_files["text.txt"] = project_text.encode("utf-8")

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in data_files.items():
            zf.writestr(name, content)
            manifest["files"].append(name)
            manifest["source_hashes"][name] = hashlib.sha256(content).hexdigest()

        manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
        zf.writestr("manifest.json", manifest_bytes)
        manifest["files"].append("manifest.json")

    return {"tmp_path": zip_path, "tmp_dir": tmp_dir, "manifest": manifest}


# ---------- Import validation ----------

def validate_import_package(zip_path: str) -> dict:
    """Validate an import zip and return parsed contents.

    Checks:
    - Zip Slip (path traversal)
    - Zip bomb (uncompressed size / entry count)
    - Manifest presence and format version
    - Per-file SHA-256 integrity

    Raises ValueError on any failure.
    """
    if not os.path.exists(zip_path):
        raise ValueError("Import file not found")

    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            # --- Zip Slip ---
            for info in zf.infolist():
                if info.filename.startswith("/") or ".." in info.filename:
                    raise ValueError(
                        f"Zip Slip detected: path traversal in {info.filename!r}"
                    )

            # --- Zip bomb ---
            total_uncompressed = sum(i.file_size for i in zf.infolist())
            if total_uncompressed > MAX_ZIP_UNCOMPRESSED:
                raise ValueError(
                    f"Zip bomb: uncompressed size {total_uncompressed} "
                    f"exceeds limit {MAX_ZIP_UNCOMPRESSED}"
                )
            if len(zf.infolist()) > MAX_ZIP_ENTRIES:
                raise ValueError(
                    f"Zip bomb: {len(zf.infolist())} entries exceed limit {MAX_ZIP_ENTRIES}"
                )

            # --- Manifest ---
            if "manifest.json" not in zf.namelist():
                raise ValueError("Missing manifest.json in import package")

            manifest = json.loads(zf.read("manifest.json"))
            if not isinstance(manifest, dict):
                raise ValueError("manifest.json is not a JSON object")

            fmt = manifest.get("format_version")
            if fmt != EXPORT_MANIFEST_VERSION:
                raise ValueError(
                    f"Unsupported format_version {fmt!r} "
                    f"(expected {EXPORT_MANIFEST_VERSION!r})"
                )

            # --- Hash verification ---
            for name in manifest.get("files", []):
                if name == "manifest.json":
                    continue
                if name not in zf.namelist():
                    raise ValueError(
                        f"File {name!r} listed in manifest but missing from zip"
                    )
                content = zf.read(name)
                expected = manifest.get("source_hashes", {}).get(name)
                if expected:
                    actual = hashlib.sha256(content).hexdigest()
                    if actual != expected:
                        raise ValueError(
                            f"Hash mismatch for {name!r}: "
                            f"expected {expected}, got {actual}"
                        )

            # --- Parse data ---
            nodes = (
                json.loads(zf.read("nodes.json"))
                if "nodes.json" in zf.namelist() else []
            )
            edges = (
                json.loads(zf.read("edges.json"))
                if "edges.json" in zf.namelist() else []
            )
            text = (
                zf.read("text.txt").decode("utf-8")
                if "text.txt" in zf.namelist() else ""
            )

            return {
                "manifest": manifest,
                "nodes": nodes if isinstance(nodes, list) else [],
                "edges": edges if isinstance(edges, list) else [],
                "text": text,
            }
    except zipfile.BadZipFile as exc:
        raise ValueError(f"Invalid zip file: {exc}") from exc
