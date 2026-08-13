"""Result reading API routes.

Routes:
  GET /result-sets                       — list result sets for a project
  GET /result-sets/{id}                  — single result set detail
  GET /result-sets/{id}/entities         — paginated entities
  GET /result-sets/{id}/relationships    — paginated relationships with occurrences
  GET /result-sets/{id}/evidence         — paginated evidence spans
  GET /result-sets/{id}/graph            — graph view (nodes + edges), max 20k edges
"""

from __future__ import annotations

import base64
import json
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, ConfigDict

from repositories.results import ResultRepository

router = APIRouter()

# --- Pagination constants ---
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 500
DEFAULT_GRAPH_MAX_EDGES = 20_000


def _get_conn():
    """Import main.get_db lazily to avoid circular imports at module level."""
    import main
    return main.get_db()


# --- Cursor encoding/decoding ---

def _encode_cursor(result_set_id: str, sort_key: str, primary_key: str) -> str:
    """Encode a cursor: base64(JSON({rs, sk, pk}))."""
    payload = json.dumps({"rs": result_set_id, "sk": sort_key, "pk": primary_key})
    return base64.urlsafe_b64encode(payload.encode()).decode()


def _decode_cursor(cursor: str, expected_rs: str) -> tuple[str, str]:
    """Decode cursor and validate it belongs to the expected result set.

    Returns (sort_key, primary_key).
    """
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode()))
    except Exception:
        raise HTTPException(
            status_code=422,
            detail={"error": "invalid_cursor", "message": "Malformed cursor"},
        )
    if payload.get("rs") != expected_rs:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "cursor_result_set_mismatch",
                "message": "Cursor does not belong to this result set",
            },
        )
    return payload.get("sk", ""), payload.get("pk", "")


# --- Response models ---

class ResultSetSummary(BaseModel):
    model_config = ConfigDict(extra="ignore", from_attributes=True)

    id: str
    project_id: str
    job_id: Optional[str] = None
    version_no: int
    origin: str = "analysis"
    profile: str = "default"
    model_id: str = ""
    created_at: str = ""


class ResultSetDetail(ResultSetSummary):
    input_hash: str = ""
    prompt_version: str = ""
    coverage: dict = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class EntityOut(BaseModel):
    model_config = ConfigDict(extra="ignore", from_attributes=True)

    entity_key: str
    name: str
    type: str = ""
    sect: str = ""
    first_chapter: str = ""
    confidence: float = 0.0
    evidence_level: str = "chapter_only"


class RelationshipOccurrenceOut(BaseModel):
    model_config = ConfigDict(extra="ignore", from_attributes=True)

    ordinal: int
    chapter: str = ""
    stage: str = ""
    evidence_id: Optional[str] = None


class RelationshipOut(BaseModel):
    model_config = ConfigDict(extra="ignore", from_attributes=True)

    relationship_key: str
    source_key: str
    target_key: str
    raw_label: str
    normalized_type: str = ""
    direction: str = "directed"
    confidence: float = 0.0
    evidence_level: str = "chapter_only"
    occurrence_count: int = 0
    occurrences: list[RelationshipOccurrenceOut] = Field(default_factory=list)


class EvidenceSpanOut(BaseModel):
    model_config = ConfigDict(extra="ignore", from_attributes=True)

    id: str
    source_version_id: str = ""
    subject_type: str = ""
    subject_key: str = ""
    chapter: str = ""
    start_offset: int = 0
    end_offset: int = 0
    quote_hash: str = ""
    granularity: str = "chunk"


class GraphNodeOut(BaseModel):
    model_config = ConfigDict(extra="ignore", from_attributes=True)

    id: str
    label: str
    type: str = ""
    confidence: float = 0.0


class GraphEdgeOut(BaseModel):
    model_config = ConfigDict(extra="ignore", from_attributes=True)

    source: str
    target: str
    label: str
    normalized_type: str = ""
    confidence: float = 0.0
    occurrence_count: int = 0


class PaginatedResponse(BaseModel):
    items: list = Field(default_factory=list)
    next_cursor: Optional[str] = None
    has_more: bool = False


class GraphTooLargeDetail(BaseModel):
    error: str = "GRAPH_TOO_LARGE"
    message: str = ""
    edge_count: int = 0
    max_edges: int = 0
    next_cursor: Optional[str] = None


# --- Routes ---

@router.get("/result-sets", response_model=list[ResultSetSummary])
def list_result_sets(project_id: str = Query(...)):
    """List all result sets for a project, newest version first."""
    conn = _get_conn()
    try:
        repo = ResultRepository(conn)
        rows = repo.list_result_sets(project_id)
        result = []
        for r in rows:
            coverage = {}
            try:
                coverage = json.loads(r.get("coverage_json", "{}"))
            except (json.JSONDecodeError, TypeError):
                pass
            result.append({
                "id": r["id"],
                "project_id": r["project_id"],
                "job_id": r.get("job_id"),
                "version_no": r["version_no"],
                "origin": r.get("origin", "analysis"),
                "profile": r.get("profile", "default"),
                "model_id": r.get("model_id", ""),
                "created_at": r.get("created_at", ""),
            })
        return result
    finally:
        conn.close()


@router.get("/result-sets/{result_set_id}", response_model=ResultSetDetail)
def get_result_set(result_set_id: str):
    """Get a single result set by ID."""
    conn = _get_conn()
    try:
        repo = ResultRepository(conn)
        r = repo.get_result_set(result_set_id)
        if r is None:
            raise HTTPException(
                status_code=404,
                detail={"error": "not_found", "message": f"Result set {result_set_id!r} not found"},
            )
        coverage = {}
        try:
            coverage = json.loads(r.get("coverage_json", "{}"))
        except (json.JSONDecodeError, TypeError):
            pass
        warnings = []
        try:
            warnings = json.loads(r.get("warnings_json", "[]"))
        except (json.JSONDecodeError, TypeError):
            pass
        return {
            "id": r["id"],
            "project_id": r["project_id"],
            "job_id": r.get("job_id"),
            "version_no": r["version_no"],
            "origin": r.get("origin", "analysis"),
            "input_hash": r.get("input_hash", ""),
            "profile": r.get("profile", "default"),
            "model_id": r.get("model_id", ""),
            "prompt_version": r.get("prompt_version", ""),
            "coverage": coverage,
            "warnings": warnings,
            "created_at": r.get("created_at", ""),
        }
    finally:
        conn.close()


@router.get("/result-sets/{result_set_id}/entities", response_model=PaginatedResponse)
def list_entities(
    result_set_id: str,
    cursor: Optional[str] = Query(None),
    limit: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
):
    """Paginated list of entities within a result set.

    Cursor encodes result_set_id + sort key (entity_key) + primary key.
    """
    conn = _get_conn()
    try:
        repo = ResultRepository(conn)
        # Verify result set exists
        rs = repo.get_result_set(result_set_id)
        if rs is None:
            raise HTTPException(
                status_code=404,
                detail={"error": "not_found", "message": f"Result set {result_set_id!r} not found"},
            )

        entities = repo.get_entities(result_set_id)

        # Apply cursor-based pagination
        start_idx = 0
        if cursor:
            sk, pk = _decode_cursor(cursor, result_set_id)
            # Find the position after the cursor
            for i, e in enumerate(entities):
                if e["entity_key"] == pk:
                    start_idx = i + 1
                    break

        page = entities[start_idx:start_idx + limit]
        has_more = (start_idx + limit) < len(entities)
        next_cursor = None
        if has_more and page:
            last = page[-1]
            next_cursor = _encode_cursor(result_set_id, last["entity_key"], last["entity_key"])

        items = [
            {
                "entity_key": e["entity_key"],
                "name": e["name"],
                "type": e.get("type", ""),
                "sect": e.get("sect", ""),
                "first_chapter": e.get("first_chapter", ""),
                "confidence": e.get("confidence", 0.0),
                "evidence_level": e.get("evidence_level", "chapter_only"),
            }
            for e in page
        ]

        return {"items": items, "next_cursor": next_cursor, "has_more": has_more}
    finally:
        conn.close()


@router.get("/result-sets/{result_set_id}/relationships", response_model=PaginatedResponse)
def list_relationships(
    result_set_id: str,
    cursor: Optional[str] = Query(None),
    limit: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
):
    """Paginated list of relationships with occurrences and occurrence_count."""
    conn = _get_conn()
    try:
        repo = ResultRepository(conn)
        rs = repo.get_result_set(result_set_id)
        if rs is None:
            raise HTTPException(
                status_code=404,
                detail={"error": "not_found", "message": f"Result set {result_set_id!r} not found"},
            )

        relationships = repo.get_relationships(result_set_id)
        all_occurrences = repo.get_occurrences(result_set_id)

        # Build occurrence map: relationship_key -> list of occurrences
        occ_map: dict[str, list[dict]] = {}
        for o in all_occurrences:
            rk = o["relationship_key"]
            occ_map.setdefault(rk, []).append(o)

        # Apply cursor-based pagination
        start_idx = 0
        if cursor:
            sk, pk = _decode_cursor(cursor, result_set_id)
            for i, r in enumerate(relationships):
                if r["relationship_key"] == pk:
                    start_idx = i + 1
                    break

        page = relationships[start_idx:start_idx + limit]
        has_more = (start_idx + limit) < len(relationships)
        next_cursor = None
        if has_more and page:
            last = page[-1]
            next_cursor = _encode_cursor(
                result_set_id, last["relationship_key"], last["relationship_key"]
            )

        items = []
        for r in page:
            rk = r["relationship_key"]
            occs = occ_map.get(rk, [])
            items.append({
                "relationship_key": rk,
                "source_key": r["source_key"],
                "target_key": r["target_key"],
                "raw_label": r["raw_label"],
                "normalized_type": r.get("normalized_type", ""),
                "direction": r.get("direction", "directed"),
                "confidence": r.get("confidence", 0.0),
                "evidence_level": r.get("evidence_level", "chapter_only"),
                "occurrence_count": len(occs),
                "occurrences": [
                    {
                        "ordinal": o["ordinal"],
                        "chapter": o.get("chapter", ""),
                        "stage": o.get("stage", ""),
                        "evidence_id": o.get("evidence_id"),
                    }
                    for o in occs
                ],
            })

        return {"items": items, "next_cursor": next_cursor, "has_more": has_more}
    finally:
        conn.close()


@router.get("/result-sets/{result_set_id}/evidence", response_model=PaginatedResponse)
def list_evidence(
    result_set_id: str,
    cursor: Optional[str] = Query(None),
    limit: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    granularity: Optional[str] = Query(None),
    subject_type: Optional[str] = Query(None),
):
    """Paginated list of evidence spans.

    Filters:
      - granularity: exact, chapter_only, inferred (or chunk)
      - subject_type: entity, relationship
    """
    conn = _get_conn()
    try:
        repo = ResultRepository(conn)
        rs = repo.get_result_set(result_set_id)
        if rs is None:
            raise HTTPException(
                status_code=404,
                detail={"error": "not_found", "message": f"Result set {result_set_id!r} not found"},
            )

        evidence = repo.get_evidence(result_set_id)

        # Apply filters
        if granularity:
            evidence = [e for e in evidence if e.get("granularity") == granularity]
        if subject_type:
            evidence = [e for e in evidence if e.get("subject_type") == subject_type]

        # Apply cursor-based pagination
        start_idx = 0
        if cursor:
            sk, pk = _decode_cursor(cursor, result_set_id)
            for i, e in enumerate(evidence):
                if e["id"] == pk:
                    start_idx = i + 1
                    break

        page = evidence[start_idx:start_idx + limit]
        has_more = (start_idx + limit) < len(evidence)
        next_cursor = None
        if has_more and page:
            last = page[-1]
            next_cursor = _encode_cursor(result_set_id, last["id"], last["id"])

        items = []
        for e in page:
            item = {
                "id": e["id"],
                "source_version_id": e.get("source_version_id", ""),
                "subject_type": e.get("subject_type", ""),
                "subject_key": e.get("subject_key", ""),
                "chapter": e.get("chapter", ""),
                "start_offset": e.get("start_offset", 0),
                "end_offset": e.get("end_offset", 0),
                "quote_hash": e.get("quote_hash", ""),
                "granularity": e.get("granularity", "chunk"),
            }
            # For non-exact evidence, include missing reason instead of fake offset
            if e.get("granularity") not in ("exact",):
                if e.get("start_offset", 0) == 0 and e.get("end_offset", 0) == 0:
                    item["missing_reason"] = f"granularity={e.get('granularity', 'chunk')}"
            items.append(item)

        return {"items": items, "next_cursor": next_cursor, "has_more": has_more}
    finally:
        conn.close()


@router.get("/result-sets/{result_set_id}/graph")
def get_graph(
    result_set_id: str,
    max_edges: int = Query(DEFAULT_GRAPH_MAX_EDGES, ge=1, le=100_000),
    cursor: Optional[str] = Query(None),
):
    """Graph view: nodes + edges for visualization.

    Default max 20,000 edges. If exceeded, returns 422 GRAPH_TOO_LARGE
    with a pagination cursor for fetching the next batch.
    """
    conn = _get_conn()
    try:
        repo = ResultRepository(conn)
        rs = repo.get_result_set(result_set_id)
        if rs is None:
            raise HTTPException(
                status_code=404,
                detail={"error": "not_found", "message": f"Result set {result_set_id!r} not found"},
            )

        entities = repo.get_entities(result_set_id)
        relationships = repo.get_relationships(result_set_id)
        all_occurrences = repo.get_occurrences(result_set_id)

        # Build occurrence count map
        occ_count_map: dict[str, int] = {}
        for o in all_occurrences:
            rk = o["relationship_key"]
            occ_count_map[rk] = occ_count_map.get(rk, 0) + 1

        # Build entity lookup for node labels
        entity_map = {e["entity_key"]: e for e in entities}

        # Determine edge window
        total_edges = len(relationships)
        start_idx = 0
        if cursor:
            sk, pk = _decode_cursor(cursor, result_set_id)
            for i, r in enumerate(relationships):
                if r["relationship_key"] == pk:
                    start_idx = i + 1
                    break

        edge_page = relationships[start_idx:start_idx + max_edges]
        has_more = (start_idx + max_edges) < total_edges

        # If we'd exceed the limit and it's the first page, return 422
        if total_edges > max_edges and start_idx == 0 and not cursor:
            next_cursor = None
            if edge_page:
                last = edge_page[-1]
                next_cursor = _encode_cursor(
                    result_set_id, last["relationship_key"], last["relationship_key"]
                )
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "GRAPH_TOO_LARGE",
                    "message": f"Graph has {total_edges} edges, exceeding the limit of {max_edges}",
                    "edge_count": total_edges,
                    "max_edges": max_edges,
                    "next_cursor": next_cursor,
                },
            )

        # Collect node keys referenced in this edge window
        referenced_keys: set[str] = set()
        for r in edge_page:
            referenced_keys.add(r["source_key"])
            referenced_keys.add(r["target_key"])

        # Build nodes
        nodes = [
            {
                "id": e["entity_key"],
                "label": e["name"],
                "type": e.get("type", ""),
                "confidence": e.get("confidence", 0.0),
            }
            for e in entities
            if e["entity_key"] in referenced_keys
        ]

        # Build edges
        edges = [
            {
                "source": r["source_key"],
                "target": r["target_key"],
                "label": r["raw_label"],
                "normalized_type": r.get("normalized_type", ""),
                "confidence": r.get("confidence", 0.0),
                "occurrence_count": occ_count_map.get(r["relationship_key"], 0),
            }
            for r in edge_page
        ]

        next_cursor = None
        if has_more and edge_page:
            last = edge_page[-1]
            next_cursor = _encode_cursor(
                result_set_id, last["relationship_key"], last["relationship_key"]
            )

        return {
            "nodes": nodes,
            "edges": edges,
            "has_more": has_more,
            "next_cursor": next_cursor,
            "total_edges": total_edges,
        }
    finally:
        conn.close()
