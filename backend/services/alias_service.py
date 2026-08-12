"""Alias service — business logic for entity alias management.

Validates:
  - alias != canonical
  - alias and canonical must be non-empty
  - unique per project (active aliases only)
  - delete = archive + audit event
"""

import json
import sqlite3

from repositories.aliases import AliasRepository
from repositories.events import EventRepository


class AliasValidationError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


def _normalize(label: str) -> str:
    """Strip and normalize a label."""
    return label.strip()


def create_alias(conn: sqlite3.Connection, project_id: str,
                 alias: str, canonical: str) -> dict:
    """Create a new alias rule with validation.

    Returns the created alias row.
    Raises AliasValidationError on validation failure.
    """
    repo = AliasRepository(conn)
    event_repo = EventRepository(conn)

    alias = _normalize(alias)
    canonical = _normalize(canonical)

    # Validation: non-empty
    if not alias:
        raise AliasValidationError("EMPTY_ALIAS", "Alias must not be empty")
    if not canonical:
        raise AliasValidationError("EMPTY_CANONICAL", "Canonical must not be empty")

    # Validation: alias != canonical
    if alias == canonical:
        raise AliasValidationError(
            "ALIAS_EQUALS_CANONICAL",
            "Alias and canonical must be different",
        )

    # Validation: unique per project (active)
    existing = repo.get_active_by_alias(project_id, alias)
    if existing is not None:
        raise AliasValidationError(
            "DUPLICATE_ALIAS",
            f"Active alias '{alias}' already exists for this project",
        )

    # Create
    alias_id = repo.create(project_id, alias, canonical)

    # Audit event
    event_repo.publish_event(
        "alias_created",
        project_id=project_id,
        resource_type="entity_alias",
        resource_id=alias_id,
        payload={"alias": alias, "canonical": canonical},
    )

    row = repo.get(alias_id)
    return _format_alias(row)


def delete_alias(conn: sqlite3.Connection, project_id: str,
                 alias_id: str) -> dict:
    """Archive (soft-delete) an alias rule and write an audit event.

    Returns the archived alias row.
    Raises AliasValidationError if not found.
    """
    repo = AliasRepository(conn)
    event_repo = EventRepository(conn)

    existing = repo.get(alias_id)
    if existing is None:
        raise AliasValidationError("NOT_FOUND", f"Alias {alias_id!r} not found")

    if existing["project_id"] != project_id:
        raise AliasValidationError("NOT_FOUND", f"Alias {alias_id!r} not found")

    if existing["archived_at"] is not None:
        raise AliasValidationError("ALREADY_ARCHIVED", "Alias is already archived")

    repo.archive(alias_id)

    # Audit event
    event_repo.publish_event(
        "alias_deleted",
        project_id=project_id,
        resource_type="entity_alias",
        resource_id=alias_id,
        payload={
            "alias": existing["alias"],
            "canonical": existing["canonical"],
        },
    )

    updated = repo.get(alias_id)
    return _format_alias(updated)


def list_aliases(conn: sqlite3.Connection, project_id: str,
                 include_legacy: bool = False) -> list[dict]:
    """List active alias rules for a project.

    If include_legacy=True, also reads from the legacy node_aliases table
    as a fallback source (items are merged, entity_alias_rules takes priority).
    """
    repo = AliasRepository(conn)

    active = repo.list_active(project_id)
    result = [_format_alias(r) for r in active]

    if include_legacy:
        # Build a set of aliases already in entity_alias_rules
        existing_aliases = {r["alias"] for r in active}
        legacy = repo.list_legacy_aliases(project_id)
        for lr in legacy:
            if lr["alias"] not in existing_aliases:
                result.append({
                    "id": lr.get("id", ""),
                    "alias": lr["alias"],
                    "canonical": lr["canonical"],
                    "source": "node_aliases",
                    "created_at": lr.get("created_at", ""),
                })

    return result


def _format_alias(row: dict) -> dict:
    """Format an alias row for API response."""
    return {
        "id": row["id"],
        "alias": row["alias"],
        "canonical": row["canonical"],
        "source": "entity_alias_rules",
        "created_at": row.get("created_at", ""),
    }
