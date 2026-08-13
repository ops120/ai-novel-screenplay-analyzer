"""Routes: POST/GET sources, POST/GET versions, GET content."""

from __future__ import annotations

import os
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from schemas_v1.sources import (
    SourceCreate, SourceOut, VersionCreate, VersionOut,
    ContentOut, ChapterDetectRequest, ChapterDetectResponse,
    BoundarySetOut, ManualBoundarySetCreate,
)
from services import source_service, chapter_service

router = APIRouter(prefix="/sources", tags=["sources-v1"])


# ---------- Source ----------


@router.post("", response_model=SourceOut)
def create_source(body: SourceCreate):
    from main import get_db
    conn = get_db()
    try:
        return source_service.create_source(conn, body.project_id, body.name)
    finally:
        conn.close()


@router.get("/{source_id}", response_model=SourceOut)
def get_source(source_id: str):
    from main import get_db
    conn = get_db()
    try:
        return source_service.get_source(conn, source_id)
    finally:
        conn.close()


@router.get("", response_model=list)
def list_sources(project_id: str):
    from main import get_db
    conn = get_db()
    try:
        return source_service.list_sources(conn, project_id)
    finally:
        conn.close()


# ---------- Source Version ----------


@router.post("/{source_id}/versions", response_model=VersionOut)
def create_version(source_id: str, body: VersionCreate):
    from main import get_db
    conn = get_db()
    try:
        ver, dedup = source_service.create_version(
            conn, source_id, body.text, body.external_revision_id,
        )
        return ver
    finally:
        conn.close()


@router.get("/{source_id}/versions", response_model=list)
def list_versions(source_id: str):
    from main import get_db
    conn = get_db()
    try:
        return source_service.list_versions(conn, source_id)
    finally:
        conn.close()


@router.get("/{source_id}/versions/{version_id}", response_model=VersionOut)
def get_version(source_id: str, version_id: str):
    from main import get_db
    conn = get_db()
    try:
        ver = source_service.get_version(conn, version_id)
        if ver["source_id"] != source_id:
            raise HTTPException(status_code=404, detail={
                "status": "error", "error": "version_not_found",
                "message": f"Version {version_id!r} does not belong to source {source_id!r}",
            })
        return ver
    finally:
        conn.close()


# ---------- Content ----------


@router.get("/{source_id}/versions/{version_id}/content", response_model=ContentOut)
def get_content(source_id: str, version_id: str):
    from main import get_db
    conn = get_db()
    try:
        content = source_service.get_version_content(conn, version_id)
        if content["source_id"] != source_id:
            raise HTTPException(status_code=404, detail={
                "status": "error", "error": "version_not_found",
                "message": f"Version {version_id!r} does not belong to source {source_id!r}",
            })
        return content
    finally:
        conn.close()


# ---------- Chapter Detection ----------


@router.post("/{source_id}/versions/{version_id}/chapter-detection",
             response_model=ChapterDetectResponse)
def run_chapter_detection(source_id: str, version_id: str,
                          body: ChapterDetectRequest):
    from main import get_db
    conn = get_db()
    try:
        return chapter_service.run_chapter_detection(
            conn, source_id, version_id, body.detector_version,
        )
    finally:
        conn.close()


# ---------- Manual Boundaries ----------


@router.post("/{source_id}/versions/{version_id}/boundaries",
             response_model=BoundarySetOut)
def create_manual_boundaries(source_id: str, version_id: str,
                             body: ManualBoundarySetCreate):
    from main import get_db
    conn = get_db()
    try:
        return chapter_service.create_manual_boundaries(
            conn, source_id, version_id,
            [b.model_dump() for b in body.boundaries],
        )
    finally:
        conn.close()


@router.get("/{source_id}/versions/{version_id}/boundaries",
            response_model=list)
def list_boundary_sets(source_id: str, version_id: str):
    from main import get_db
    conn = get_db()
    try:
        return chapter_service.list_boundary_sets(conn, source_id, version_id)
    finally:
        conn.close()
