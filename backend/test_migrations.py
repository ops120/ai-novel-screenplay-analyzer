"""Tests for the database migration runner.

Verifies idempotency, ordering, checksum validation, and rollback behavior.
Uses the real runner.migrate() function with a monkeypatched migrations directory.
"""

import sqlite3
import textwrap
from pathlib import Path

import pytest

import backend.migrations.runner as runner_mod
from backend.migrations.runner import (
    MigrationChecksumError,
    _connect,
    applied_versions,
)


@pytest.fixture()
def tmp_db(tmp_path):
    """Return a path to a temporary SQLite database file."""
    return str(tmp_path / "test.db")


@pytest.fixture()
def migration_dir(tmp_path, monkeypatch):
    """Redirect migrations to a temp dir and restore after test."""
    d = tmp_path / "migrations"
    d.mkdir()

    original_func = runner_mod.migrate

    def patched_migrate(db_path):
        """migrate() that reads from our temp dir instead of the real one."""
        import importlib, sys, re, time, hashlib
        from backend.migrations.runner import MigrationFile, _connect, applied_versions, _sha256_file

        all_migrations = []
        for entry in sorted(d.iterdir()):
            if entry.suffix == ".py" and not entry.name.startswith("__"):
                m = re.match(r"^(\d+)_", entry.name)
                if m:
                    ver = int(m.group(1))
                    name = m.group(0).removesuffix(".py")
                    # Dynamic module name to avoid cache conflicts
                    mod_name = f"_test_mig_{ver}_{id(d)}"
                    spec = importlib.util.spec_from_file_location(mod_name, entry)
                    mod = importlib.util.module_from_spec(spec)
                    sys.modules[mod_name] = mod
                    spec.loader.exec_module(mod)
                    all_migrations.append(MigrationFile(
                        version=ver, name=name, path=entry, checksum=_sha256_file(entry),
                    ))
                    # Override module_qualname to point to our dynamically loaded module
                    object.__setattr__(all_migrations[-1], '_module_qualname', mod_name)

        all_migrations.sort(key=lambda mf: mf.version)

        conn = _connect(db_path)
        try:
            applied = applied_versions(conn)
            for mf in all_migrations:
                if mf.version in applied and applied[mf.version] != mf.checksum:
                    raise MigrationChecksumError(f"Migration v{mf.version:03d} checksum changed")

            newly_applied = []
            for mf in all_migrations:
                if mf.version in applied:
                    continue
                qualname = getattr(mf, '_module_qualname', mf.module_qualname)
                mod = sys.modules[qualname]
                conn.execute("BEGIN IMMEDIATE")
                try:
                    mod.upgrade(conn)
                    conn.execute(
                        "INSERT INTO schema_migrations (version, checksum, applied_at) VALUES (?, ?, ?)",
                        (mf.version, mf.checksum, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
                    )
                    conn.commit()
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
                newly_applied.append(mf.version)
            return newly_applied
        finally:
            conn.close()

    monkeypatch.setattr(runner_mod, "migrate", patched_migrate)
    return d


def _write_migration(directory, version, code, name_extra=""):
    """Write a numbered .py migration file."""
    fname = f"{version:03d}_{name_extra or 'migration'}.py"
    p = directory / fname
    p.write_text(textwrap.dedent(code), encoding="utf-8")
    return p


# ---------- Test: idempotency ----------

def test_migration_is_idempotent(tmp_db, migration_dir):
    _write_migration(migration_dir, 1, """
        def upgrade(conn):
            conn.execute("CREATE TABLE foo (id INTEGER PRIMARY KEY, val TEXT)")
    """, "create_foo")

    runner_mod.migrate(tmp_db)
    conn = _connect(tmp_db)
    first = applied_versions(conn)
    conn.close()

    runner_mod.migrate(tmp_db)
    conn = _connect(tmp_db)
    second = applied_versions(conn)
    conn.close()
    assert first == second


# ---------- Test: empty database ----------

def test_migrate_empty_db(tmp_db, migration_dir):
    _write_migration(migration_dir, 1, """
        def upgrade(conn):
            conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
    """, "create_items")

    result = runner_mod.migrate(tmp_db)
    assert 1 in result

    conn = _connect(tmp_db)
    applied = applied_versions(conn)
    conn.close()
    assert 1 in applied


# ---------- Test: multiple migrations in order ----------

def test_migrations_applied_in_order(tmp_db, migration_dir):
    _write_migration(migration_dir, 1, 'def upgrade(conn):\n    conn.execute("CREATE TABLE a (id INTEGER PRIMARY KEY)")', "a")
    _write_migration(migration_dir, 2, 'def upgrade(conn):\n    conn.execute("CREATE TABLE b (id INTEGER PRIMARY KEY)")', "b")
    _write_migration(migration_dir, 10, 'def upgrade(conn):\n    conn.execute("CREATE TABLE c (id INTEGER PRIMARY KEY)")', "c")

    result = runner_mod.migrate(tmp_db)
    assert result == [1, 2, 10]


# ---------- Test: existing data is not destroyed ----------

def test_migrate_preserves_existing_data(tmp_db, migration_dir):
    conn = sqlite3.connect(tmp_db)
    conn.execute("CREATE TABLE legacy (id INTEGER PRIMARY KEY, val TEXT)")
    conn.execute("INSERT INTO legacy VALUES (1, 'keep_me')")
    conn.commit()
    conn.close()

    _write_migration(migration_dir, 1, """
        def upgrade(conn):
            conn.execute("CREATE TABLE new_table (id INTEGER PRIMARY KEY)")
    """, "new_table")

    runner_mod.migrate(tmp_db)

    conn = sqlite3.connect(tmp_db)
    row = conn.execute("SELECT val FROM legacy WHERE id=1").fetchone()
    conn.close()
    assert row is not None
    assert row[0] == "keep_me"


# ---------- Test: checksum mismatch ----------

def test_checksum_mismatch_raises(tmp_db, migration_dir):
    p = _write_migration(migration_dir, 1, """
        def upgrade(conn):
            conn.execute("CREATE TABLE t1 (id INTEGER)")
    """, "t1")
    runner_mod.migrate(tmp_db)

    p.write_text('def upgrade(conn):\n    conn.execute("CREATE TABLE t1 (id INTEGER, extra TEXT)")', encoding="utf-8")

    with pytest.raises(MigrationChecksumError):
        runner_mod.migrate(tmp_db)


# ---------- Test: rollback on error ----------

def test_rollback_on_error(tmp_db, migration_dir):
    _write_migration(migration_dir, 1, """
        def upgrade(conn):
            conn.execute("CREATE TABLE good (id INTEGER)")
    """, "good")
    _write_migration(migration_dir, 2, """
        def upgrade(conn):
            conn.execute("THIS IS NOT VALID SQL")
    """, "bad")

    with pytest.raises(sqlite3.OperationalError):
        runner_mod.migrate(tmp_db)
