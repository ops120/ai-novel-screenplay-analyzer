"""Safe database migration runner.

Scans backend/migrations/ for files matching ``vNNN_*.py``, applies them in
version order inside ``BEGIN IMMEDIATE`` transactions, and records each
applied version + its SHA-256 checksum in a ``schema_migrations`` table.

Design constraints (from section 4.5 of the platform migration spec):
  - DDL and backfill each use BEGIN IMMEDIATE; any failure rolls back.
  - Applied versions carry a SHA-256; if the file changes after being
    applied the runner raises ``MigrationChecksumError`` and refuses to
    start.
  - On rollback the runner does NOT drop unknown new tables; it simply
    leaves them in place.
"""

from __future__ import annotations

import hashlib
import importlib
import os
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional


# ---------------------------------------------------------------------------
# Public exceptions
# ---------------------------------------------------------------------------

class MigrationChecksumError(Exception):
    """Raised when a previously-applied migration file has changed on disk."""


class MigrationError(Exception):
    """Generic migration failure."""


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

@dataclass
class MigrationFile:
    version: int
    name: str          # e.g. "v001_platform_schema"
    path: Path
    checksum: str      # SHA-256 hex of file bytes

    @property
    def module_qualname(self) -> str:
        """Dotted import path relative to the ``backend`` package.

        E.g. ``backend.migrations.v001_platform_schema``.
        """
        return f"backend.migrations.{self.name}"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_FILE_PATTERN = re.compile(r"^v(\d{3})_(.+)\.py$")

_PRAGMAS = [
    "PRAGMA busy_timeout = 30000",
    "PRAGMA foreign_keys = ON",
    "PRAGMA journal_mode = WAL",
]

_SCHEMA_MIGRATIONS_DDL = """\
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    INTEGER PRIMARY KEY,
    checksum   TEXT    NOT NULL,
    applied_at TEXT    NOT NULL
)
"""


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def discover_migrations(migrations_dir: Path) -> List[MigrationFile]:
    """Return migration files sorted by version number."""
    results: list[MigrationFile] = []
    for entry in sorted(migrations_dir.iterdir()):
        m = _FILE_PATTERN.match(entry.name)
        if m and entry.is_file():
            ver = int(m.group(1))
            name = m.group(0).removesuffix(".py")
            results.append(MigrationFile(
                version=ver,
                name=name,
                path=entry,
                checksum=_sha256_file(entry),
            ))
    results.sort(key=lambda mf: mf.version)
    return results


def _connect(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), isolation_level=None, timeout=30.0)
    conn.row_factory = sqlite3.Row
    for pragma in _PRAGMAS:
        conn.execute(pragma)
    return conn


def applied_versions(conn: sqlite3.Connection) -> dict[int, str]:
    """Return {version: checksum} for all applied migrations."""
    conn.execute(_SCHEMA_MIGRATIONS_DDL)
    rows = conn.execute(
        "SELECT version, checksum FROM schema_migrations ORDER BY version"
    ).fetchall()
    return {r["version"]: r["checksum"] for r in rows}


def _apply_one(conn: sqlite3.Connection, mf: MigrationFile) -> None:
    """Apply a single migration inside BEGIN IMMEDIATE."""
    # Import the migration module.
    mod = importlib.import_module(mf.module_qualname)
    upgrade_fn: Callable[[sqlite3.Connection], None] = getattr(mod, "upgrade")

    conn.execute("BEGIN IMMEDIATE")
    try:
        upgrade_fn(conn)
        conn.execute(
            "INSERT INTO schema_migrations (version, checksum, applied_at) "
            "VALUES (?, ?, ?)",
            (mf.version, mf.checksum, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
        )
        conn.commit()
    except Exception:
        conn.execute("ROLLBACK")
        raise


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def migrate(db_path: str | Path) -> list[int]:
    """Discover and apply all pending migrations. Returns list of newly-applied version numbers.

    Raises ``MigrationChecksumError`` if a previously-applied file changed.
    """
    migrations_dir = Path(__file__).resolve().parent
    all_migrations = discover_migrations(migrations_dir)

    conn = _connect(db_path)
    try:
        applied = applied_versions(conn)

        # Checksum verification
        for mf in all_migrations:
            if mf.version in applied and applied[mf.version] != mf.checksum:
                raise MigrationChecksumError(
                    f"Migration v{mf.version:03d} checksum changed "
                    f"(was {applied[mf.version]}, now {mf.checksum}). "
                    f"Refusing to start."
                )

        newly_applied: list[int] = []
        for mf in all_migrations:
            if mf.version in applied:
                continue
            _apply_one(conn, mf)
            newly_applied.append(mf.version)
        return newly_applied
    finally:
        conn.close()
