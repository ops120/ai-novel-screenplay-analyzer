"""Database connection helper with safe defaults.

Every connection returned by get_connection() sets:
  PRAGMA busy_timeout=30000
  PRAGMA foreign_keys=ON
  PRAGMA journal_mode=WAL

Usage:
    from backend.db import get_connection
    conn = get_connection(db_path)
    try:
        ...
    finally:
        conn.close()
"""

import sqlite3
import os

# Default PRAGMA values
BUSY_TIMEOUT_MS = 30000
DB_TIMEOUT_SECONDS = 30.0


def get_connection(db_path: str, *, readonly: bool = False) -> sqlite3.Connection:
    """Return a configured sqlite3 connection with safe PRAGMA defaults.

    Args:
        db_path: Absolute path to the SQLite database file.
        readonly: If True, open in immutable mode (no writes possible).

    Returns:
        A sqlite3.Connection with row_factory=sqlite3.Row and PRAGMAs applied.
    """
    if readonly:
        uri = f"file:{db_path}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, isolation_level=None,
                                timeout=DB_TIMEOUT_SECONDS)
    else:
        conn = sqlite3.connect(db_path, isolation_level=None,
                               timeout=DB_TIMEOUT_SECONDS)
    conn.row_factory = sqlite3.Row
    _apply_pragmas(conn)
    return conn


def _apply_pragmas(conn: sqlite3.Connection) -> None:
    """Apply the mandatory PRAGMAs to a connection.

    Order matters: busy_timeout first so subsequent PRAGMAs that need a
    write lock (journal_mode) wait instead of failing immediately.
    """
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        conn.execute("PRAGMA journal_mode = WAL")
    except sqlite3.OperationalError:
        # Read-only connections cannot change journal_mode; ignore.
        pass
