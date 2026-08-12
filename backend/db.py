"""Shared database connection helper for platform services.

Extracted from main.py to allow repositories and services to access the DB
without importing main at module level (which would trigger app creation,
background threads, and schema init on import).
"""

import os
import sqlite3

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
_DEFAULT_DB = os.path.join(PROJECT_ROOT, "storymap.db")
DB_FILE = os.path.abspath(os.environ.get("STORYMAP_DB", _DEFAULT_DB))
DB_TIMEOUT = float(os.environ.get("STORYMAP_DB_TIMEOUT", "30"))


def get_connection() -> sqlite3.Connection:
    """Open a configured SQLite connection (WAL, FK on, row_factory)."""
    conn = sqlite3.connect(DB_FILE, isolation_level=None, timeout=DB_TIMEOUT)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout = {int(DB_TIMEOUT * 1000)}")
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        conn.execute("PRAGMA journal_mode = WAL")
    except sqlite3.OperationalError:
        pass
    return conn
