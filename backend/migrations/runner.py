"""Versioned transactional migration runner.

Migrations are .sql files stored in backend/migrations/ with names like:
    001_create_schema.sql
    002_add_column.sql

Each file's SHA-256 is recorded in the schema_migrations table when applied.
On subsequent runs, already-applied migrations are skipped; if a previously
applied migration's checksum has changed, MigrationChecksumError is raised
and the application refuses to start.

Usage:
    from backend.migrations.runner import migrate, applied_versions

    migrate(db_path)                    # apply all pending
    versions = applied_versions(db_path)  # list applied version strings
"""

import hashlib
import os
import re
import sqlite3
from pathlib import Path

from backend.db import get_connection


class MigrationChecksumError(Exception):
    """Raised when a previously-applied migration file has been modified."""


# Directory containing .sql migration files (resolved relative to this file).
MIGRATIONS_DIR = Path(__file__).resolve().parent

# Pattern: NNN_description.sql — version is the leading digits.
_VERSION_RE = re.compile(r"^(\d+)_.*\.sql$")


def _discover_migrations() -> list[tuple[str, str, str]]:
    """Scan the migrations directory and return [(version, path, sha256), ...] sorted by version."""
    results: list[tuple[str, str, str]] = []
    if not MIGRATIONS_DIR.is_dir():
        return results
    for entry in sorted(MIGRATIONS_DIR.iterdir()):
        m = _VERSION_RE.match(entry.name)
        if m and entry.is_file():
            version = m.group(1)
            data = entry.read_bytes()
            checksum = hashlib.sha256(data).hexdigest()
            results.append((version, str(entry), checksum))
    results.sort(key=lambda t: int(t[0]))
    return results


def _ensure_schema_migrations_table(conn: sqlite3.Connection) -> None:
    """Create schema_migrations if it does not exist."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "  version TEXT PRIMARY KEY,"
        "  checksum TEXT NOT NULL,"
        "  applied_at TEXT NOT NULL DEFAULT (datetime('now'))"
        ")"
    )


def applied_versions(db_path: str) -> list[str]:
    """Return a sorted list of already-applied migration version strings."""
    conn = get_connection(db_path)
    try:
        _ensure_schema_migrations_table(conn)
        rows = conn.execute(
            "SELECT version FROM schema_migrations ORDER BY CAST(version AS INTEGER)"
        ).fetchall()
        return [r["version"] for r in rows]
    finally:
        conn.close()


def pending_migrations(db_path: str) -> list[tuple[str, str, str]]:
    """Return [(version, path, checksum), ...] for migrations not yet applied."""
    applied = set(applied_versions(db_path))
    return [(v, p, c) for v, p, c in _discover_migrations() if v not in applied]


def _read_sql_file(path: str) -> str:
    """Read a .sql file and return its text content."""
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def migrate(db_path: str) -> list[str]:
    """Apply all pending migrations in version order.

    Each migration runs inside a BEGIN IMMEDIATE transaction. If any
    statement fails, the entire transaction is rolled back and the error
    propagates.

    Args:
        db_path: Absolute path to the SQLite database file.

    Returns:
        List of version strings that were applied (may be empty if nothing
        was pending).

    Raises:
        MigrationChecksumError: If a previously-applied migration has been
            modified on disk.
    """
    discovered = _discover_migrations()
    conn = get_connection(db_path)
    try:
        _ensure_schema_migrations_table(conn)

        # Load already-applied versions with their checksums.
        existing = {
            r["version"]: r["checksum"]
            for r in conn.execute("SELECT version, checksum FROM schema_migrations").fetchall()
        }

        # Verify checksums of previously applied migrations.
        for version, path, checksum in discovered:
            if version in existing and existing[version] != checksum:
                raise MigrationChecksumError(
                    f"Migration {version} has been modified since it was applied. "
                    f"Expected checksum {existing[version]}, got {checksum}. "
                    f"Refusing to start."
                )

        applied: list[str] = []
        for version, path, checksum in discovered:
            if version in existing:
                continue

            sql = _read_sql_file(path)
            # executescript with isolation_level=None issues a COMMIT first
            # (no-op when no tx is active), then runs the script.  We include
            # BEGIN IMMEDIATE inside the script so the migration SQL and the
            # subsequent INSERT both execute inside one write transaction.
            tx_sql = f"BEGIN IMMEDIATE;\n{sql}"
            try:
                conn.executescript(tx_sql)
                conn.execute(
                    "INSERT INTO schema_migrations (version, checksum) VALUES (?, ?)",
                    (version, checksum),
                )
                conn.execute("COMMIT")
            except BaseException:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.OperationalError:
                    pass  # already rolled back by sqlite
                raise

            applied.append(version)

        return applied
    finally:
        conn.close()
