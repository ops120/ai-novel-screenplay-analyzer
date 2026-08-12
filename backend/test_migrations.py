"""Tests for the migration runner.

Covers:
- Idempotency (running migrate twice produces the same result)
- Empty database (fresh migration from scratch)
- Existing database with prior data (non-destructive)
- Checksum change detection (MigrationChecksumError)
- Rollback on error (failed migration does not leave partial state)
"""

import os
import sqlite3
import textwrap

import pytest

from backend.migrations.runner import (
    migrate,
    applied_versions,
    pending_migrations,
    MigrationChecksumError,
    MIGRATIONS_DIR,
    _VERSION_RE,
)


@pytest.fixture()
def tmp_db(tmp_path):
    """Return a path to a temporary SQLite database file."""
    return str(tmp_path / "test.db")


@pytest.fixture()
def migration_dir(tmp_path, monkeypatch):
    """Redirect the migrations directory to a temporary folder for isolation."""
    d = tmp_path / "migrations"
    d.mkdir()
    monkeypatch.setattr("backend.migrations.runner.MIGRATIONS_DIR", d)
    return d


def _write_migration(directory, version, sql, name_extra=""):
    """Helper: write a numbered .sql file into the migration directory."""
    fname = f"{version:03d}_{name_extra or 'migration'}.sql"
    p = directory / fname
    p.write_text(textwrap.dedent(sql), encoding="utf-8")
    return p


# ---------- Test: idempotency ----------

def test_migration_is_idempotent(tmp_db, migration_dir):
    _write_migration(migration_dir, 1, """
        CREATE TABLE foo (id INTEGER PRIMARY KEY, val TEXT);
    """, "create_foo")

    migrate(tmp_db)
    first = applied_versions(tmp_db)

    migrate(tmp_db)
    assert applied_versions(tmp_db) == first


# ---------- Test: empty database ----------

def test_migrate_empty_db(tmp_db, migration_dir):
    _write_migration(migration_dir, 1, """
        CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT);
    """, "create_items")

    result = migrate(tmp_db)
    assert result == ["001"]
    assert applied_versions(tmp_db) == ["001"]

    conn = sqlite3.connect(tmp_db)
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='items'"
    ).fetchall()]
    conn.close()
    assert "items" in tables


# ---------- Test: multiple migrations in order ----------

def test_migrations_applied_in_order(tmp_db, migration_dir):
    _write_migration(migration_dir, 1, "CREATE TABLE a (id INTEGER PRIMARY KEY);", "create_a")
    _write_migration(migration_dir, 2, "CREATE TABLE b (id INTEGER PRIMARY KEY);", "create_b")
    _write_migration(migration_dir, 10, "CREATE TABLE c (id INTEGER PRIMARY KEY);", "create_c")

    result = migrate(tmp_db)
    assert result == ["001", "002", "010"]


# ---------- Test: existing database with prior data is not destroyed ----------

def test_migrate_does_not_destroy_existing_data(tmp_db, migration_dir):
    # Create a table manually before migration.
    conn = sqlite3.connect(tmp_db)
    conn.execute("CREATE TABLE legacy (id INTEGER PRIMARY KEY, val TEXT)")
    conn.execute("INSERT INTO legacy VALUES (1, 'keep_me')")
    conn.commit()
    conn.close()

    _write_migration(migration_dir, 1, """
        CREATE TABLE new_table (id INTEGER PRIMARY KEY);
    """, "new_table")

    migrate(tmp_db)

    conn = sqlite3.connect(tmp_db)
    row = conn.execute("SELECT val FROM legacy WHERE id=1").fetchone()
    conn.close()
    assert row is not None
    assert row[0] == "keep_me"


# ---------- Test: checksum mismatch raises MigrationChecksumError ----------

def test_checksum_mismatch_raises(tmp_db, migration_dir):
    p = _write_migration(migration_dir, 1, "CREATE TABLE t1 (id INTEGER);", "t1")
    migrate(tmp_db)

    # Modify the file after it has been applied.
    p.write_text("CREATE TABLE t1 (id INTEGER, extra TEXT);", encoding="utf-8")

    with pytest.raises(MigrationChecksumError):
        migrate(tmp_db)


# ---------- Test: rollback on error (failed migration leaves DB unchanged) ----------

def test_rollback_on_error(tmp_db, migration_dir):
    _write_migration(migration_dir, 1, "CREATE TABLE good (id INTEGER);", "good")
    # Second migration has invalid SQL.
    _write_migration(migration_dir, 2, "THIS IS NOT VALID SQL;", "bad")

    with pytest.raises(sqlite3.OperationalError):
        migrate(tmp_db)

    # Only migration 1 should be recorded; migration 2 was rolled back.
    versions = applied_versions(tmp_db)
    assert versions == ["001"]


# ---------- Test: pending_migrations returns only unapplied ones ----------

def test_pending_migrations(tmp_db, migration_dir):
    _write_migration(migration_dir, 1, "CREATE TABLE x (id INTEGER);", "x")
    _write_migration(migration_dir, 2, "CREATE TABLE y (id INTEGER);", "y")

    pending = pending_migrations(tmp_db)
    assert len(pending) == 2

    migrate(tmp_db)

    pending = pending_migrations(tmp_db)
    assert len(pending) == 0


# ---------- Test: schema_migrations table structure ----------

def test_schema_migrations_table_has_expected_columns(tmp_db, migration_dir):
    _write_migration(migration_dir, 1, "CREATE TABLE z (id INTEGER);", "z")
    migrate(tmp_db)

    conn = sqlite3.connect(tmp_db)
    cursor = conn.execute("PRAGMA table_info(schema_migrations)")
    columns = {row[1] for row in cursor.fetchall()}
    conn.close()

    assert "version" in columns
    assert "checksum" in columns
    assert "applied_at" in columns
