"""Database migration script with optional dry-run mode.

Usage:
    python scripts/migrate_db.py --db ./storymap.db --dry-run
    python scripts/migrate_db.py --db ./storymap.db

Options:
    --db       Path to the database file (default: storymap.db in project root)
    --dry-run  Show pending migrations without modifying the database
"""

import argparse
import os
import sys

# Ensure the project root is on sys.path so `backend.*` imports work.
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from backend.migrations.runner import (
    migrate,
    applied_versions,
    pending_migrations,
    MigrationChecksumError,
)


def main():
    parser = argparse.ArgumentParser(description="Database migration runner")
    parser.add_argument(
        "--db",
        default=os.path.join(PROJECT_ROOT, "storymap.db"),
        help="Path to the database file (default: storymap.db in project root)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show pending migrations without applying them",
    )
    args = parser.parse_args()

    db_path = os.path.abspath(args.db)

    if args.dry_run:
        print(f"Database: {db_path}")
        applied = applied_versions(db_path)
        print(f"Applied versions: {applied or '(none)'}")
        pending = pending_migrations(db_path)
        if not pending:
            print("No pending migrations.")
        else:
            print(f"\nPending migrations ({len(pending)}):")
            for version, path, checksum in pending:
                print(f"  {version}: {os.path.basename(path)}  [sha256:{checksum[:16]}...]")
        return

    # Apply migrations.
    print(f"Applying migrations to {db_path}...")
    try:
        applied = migrate(db_path)
    except MigrationChecksumError as e:
        print(f"FATAL: {e}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"Migration failed: {type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(1)

    if applied:
        print(f"Applied {len(applied)} migration(s): {', '.join(applied)}")
    else:
        print("Database is up to date. No migrations applied.")


if __name__ == "__main__":
    main()
