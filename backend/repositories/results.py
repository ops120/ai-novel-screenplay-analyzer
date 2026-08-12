"""Result repository — CRUD for result_sets, result_entities,
result_relationships, relationship_occurrences, evidence_spans,
and project_result_heads.
"""

import json
import secrets
import sqlite3
import time


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


def _new_result_id() -> str:
    return "rs_" + secrets.token_urlsafe(12)


def _new_evidence_id() -> str:
    return "ev_" + secrets.token_urlsafe(12)


class ResultRepository:
    """Low-level DB operations for immutable result sets."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    # ---- Version allocation ----

    def next_version_no(self, project_id: str) -> int:
        """Return the next version_no for a project (max+1 or 1)."""
        row = self.conn.execute(
            "SELECT COALESCE(MAX(version_no), 0) + 1 as v "
            "FROM result_sets WHERE project_id=?",
            (project_id,),
        ).fetchone()
        return row["v"]

    # ---- Result set CRUD ----

    def create_result_set(self, project_id: str, version_no: int, *,
                          job_id: str | None = None,
                          origin: str = "analysis",
                          input_hash: str = "",
                          profile: str = "default",
                          model_id: str = "",
                          prompt_version: str = "",
                          coverage_json: str = "{}",
                          warnings_json: str = "[]") -> str:
        rs_id = _new_result_id()
        self.conn.execute(
            "INSERT INTO result_sets "
            "(id, project_id, job_id, version_no, origin, input_hash, "
            "profile, model_id, prompt_version, coverage_json, warnings_json, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (rs_id, project_id, job_id, version_no, origin, input_hash,
             profile, model_id, prompt_version, coverage_json, warnings_json,
             _now_iso()),
        )
        return rs_id

    def get_result_set(self, result_set_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM result_sets WHERE id=?", (result_set_id,)
        ).fetchone()
        return dict(row) if row else None

    def list_result_sets(self, project_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM result_sets WHERE project_id=? ORDER BY version_no DESC",
            (project_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    # ---- Result entities ----

    def insert_entity(self, result_set_id: str, entity_key: str, *,
                      name: str, type: str = "", sect: str = "",
                      first_chapter: str = "", confidence: float = 0.0,
                      evidence_level: str = "chapter_only"):
        self.conn.execute(
            "INSERT INTO result_entities "
            "(result_set_id, entity_key, name, type, sect, first_chapter, "
            "confidence, evidence_level) VALUES (?,?,?,?,?,?,?,?)",
            (result_set_id, entity_key, name, type, sect, first_chapter,
             confidence, evidence_level),
        )

    def get_entities(self, result_set_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM result_entities WHERE result_set_id=?",
            (result_set_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    # ---- Result relationships ----

    def insert_relationship(self, result_set_id: str, relationship_key: str, *,
                            source_key: str, target_key: str,
                            raw_label: str, normalized_type: str = "",
                            direction: str = "directed",
                            confidence: float = 0.0,
                            evidence_level: str = "chapter_only"):
        self.conn.execute(
            "INSERT INTO result_relationships "
            "(result_set_id, relationship_key, source_key, target_key, "
            "raw_label, normalized_type, direction, confidence, evidence_level) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (result_set_id, relationship_key, source_key, target_key,
             raw_label, normalized_type, direction, confidence, evidence_level),
        )

    def get_relationships(self, result_set_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM result_relationships WHERE result_set_id=?",
            (result_set_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    # ---- Relationship occurrences ----

    def insert_occurrence(self, result_set_id: str, relationship_key: str, *,
                          ordinal: int, chapter: str = "", stage: str = "",
                          evidence_id: str | None = None):
        self.conn.execute(
            "INSERT INTO relationship_occurrences "
            "(result_set_id, relationship_key, ordinal, chapter, stage, evidence_id) "
            "VALUES (?,?,?,?,?,?)",
            (result_set_id, relationship_key, ordinal, chapter, stage, evidence_id),
        )

    def get_occurrences(self, result_set_id: str,
                        relationship_key: str | None = None) -> list[dict]:
        if relationship_key:
            rows = self.conn.execute(
                "SELECT * FROM relationship_occurrences "
                "WHERE result_set_id=? AND relationship_key=? "
                "ORDER BY ordinal",
                (result_set_id, relationship_key),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM relationship_occurrences WHERE result_set_id=? "
                "ORDER BY relationship_key, ordinal",
                (result_set_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    # ---- Evidence spans ----

    def insert_evidence(self, result_set_id: str, *,
                        source_version_id: str = "",
                        subject_type: str = "", subject_key: str = "",
                        chapter: str = "", start_offset: int = 0,
                        end_offset: int = 0, quote_hash: str = "",
                        granularity: str = "chunk") -> str:
        ev_id = _new_evidence_id()
        self.conn.execute(
            "INSERT INTO evidence_spans "
            "(id, result_set_id, source_version_id, subject_type, subject_key, "
            "chapter, start_offset, end_offset, quote_hash, granularity) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (ev_id, result_set_id, source_version_id, subject_type, subject_key,
             chapter, start_offset, end_offset, quote_hash, granularity),
        )
        return ev_id

    def get_evidence(self, result_set_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM evidence_spans WHERE result_set_id=?",
            (result_set_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    # ---- Project result heads ----

    def update_head(self, project_id: str, result_set_id: str):
        now = _now_iso()
        self.conn.execute(
            "INSERT INTO project_result_heads (project_id, result_set_id, updated_at) "
            "VALUES (?,?,?) "
            "ON CONFLICT(project_id) DO UPDATE SET "
            "result_set_id=excluded.result_set_id, updated_at=excluded.updated_at",
            (project_id, result_set_id, now),
        )

    def get_head(self, project_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM project_result_heads WHERE project_id=?",
            (project_id,),
        ).fetchone()
        return dict(row) if row else None

    # ---- Hash helper for verification ----

    def compute_result_hash(self, result_set_id: str) -> str:
        """SHA-256 of all entities + relationships for immutability verification."""
        import hashlib
        entities = self.get_entities(result_set_id)
        rels = self.get_relationships(result_set_id)
        occs = self.get_occurrences(result_set_id)
        payload = json.dumps(
            {"entities": entities, "relationships": rels, "occurrences": occs},
            sort_keys=True, ensure_ascii=False,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()
