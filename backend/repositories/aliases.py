"""Alias repository — CRUD for entity_alias_rules.

Provides project-scoped alias management with soft-delete (archive) semantics.
Also reads from the legacy node_aliases table as a fallback source.
"""

import secrets
import sqlite3
import time


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


def _new_id() -> str:
    return "alias_" + secrets.token_urlsafe(12)


class AliasRepository:
    """Low-level DB operations for entity alias rules."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def create(self, project_id: str, alias: str, canonical: str) -> str:
        """Create a new active alias rule. Returns the new ID."""
        alias_id = _new_id()
        self.conn.execute(
            "INSERT INTO entity_alias_rules "
            "(id, project_id, alias, canonical, created_at) "
            "VALUES (?,?,?,?,?)",
            (alias_id, project_id, alias, canonical, _now_iso()),
        )
        return alias_id

    def get(self, alias_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM entity_alias_rules WHERE id=?", (alias_id,)
        ).fetchone()
        return dict(row) if row else None

    def get_active_by_alias(self, project_id: str, alias: str) -> dict | None:
        """Find an active (non-archived) alias rule by alias label."""
        row = self.conn.execute(
            "SELECT * FROM entity_alias_rules "
            "WHERE project_id=? AND alias=? AND archived_at IS NULL",
            (project_id, alias),
        ).fetchone()
        return dict(row) if row else None

    def list_active(self, project_id: str) -> list[dict]:
        """List all active (non-archived) alias rules for a project."""
        rows = self.conn.execute(
            "SELECT * FROM entity_alias_rules "
            "WHERE project_id=? AND archived_at IS NULL "
            "ORDER BY created_at DESC",
            (project_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def archive(self, alias_id: str) -> bool:
        """Soft-delete: set archived_at. Returns True if a row was updated."""
        cur = self.conn.execute(
            "UPDATE entity_alias_rules SET archived_at=? "
            "WHERE id=? AND archived_at IS NULL",
            (_now_iso(), alias_id),
        )
        return cur.rowcount > 0

    def list_all_including_archived(self, project_id: str) -> list[dict]:
        """List all alias rules including archived ones (for audit)."""
        rows = self.conn.execute(
            "SELECT * FROM entity_alias_rules "
            "WHERE project_id=? ORDER BY created_at DESC",
            (project_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    # --- Legacy node_aliases fallback ---

    def list_legacy_aliases(self, project_id: str) -> list[dict]:
        """Read aliases from the legacy node_aliases table as fallback."""
        try:
            rows = self.conn.execute(
                "SELECT id, project_id, alias_label AS alias, "
                "main_label AS canonical, created_at "
                "FROM node_aliases WHERE project_id=?",
                (project_id,),
            ).fetchall()
            return [dict(r) for r in rows]
        except sqlite3.OperationalError:
            # node_aliases table may not exist
            return []
