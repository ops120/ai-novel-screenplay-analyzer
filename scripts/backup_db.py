"""SQLite online backup using the sqlite3 backup API.

Usage:
    python scripts/backup_db.py --db ./storymap.db --output ./backups/pre-platform.db --verify

Options:
    --db       Path to source database (default: storymap.db in project root)
    --output   Path for the backup file (required)
    --verify   After backup, run an integrity check on the backup file
"""

import argparse
import os
import sqlite3
import sys
import time


def backup_database(src_path: str, dst_path: str) -> None:
    """Copy a SQLite database using the online backup API.

    This is safe to run while the source database is in use by other
    connections (WAL mode). The backup API handles checkpointing
    internally.
    """
    os.makedirs(os.path.dirname(os.path.abspath(dst_path)), exist_ok=True)

    src = sqlite3.connect(src_path)
    dst = sqlite3.connect(dst_path)
    try:
        src.backup(dst, pages=256, sleep=0.01)
    finally:
        dst.close()
        src.close()


def verify_backup(db_path: str) -> bool:
    """Run PRAGMA integrity_check on a database file."""
    conn = sqlite3.connect(db_path)
    try:
        result = conn.execute("PRAGMA integrity_check").fetchone()
        ok = result and result[0] == "ok"
        return ok
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description="SQLite database backup tool")
    parser.add_argument(
        "--db",
        default=os.path.join(
            os.path.abspath(os.path.join(os.path.dirname(__file__), "..")),
            "storymap.db",
        ),
        help="Path to source database (default: storymap.db in project root)",
    )
    parser.add_argument(
        "--output",
        required=True,
        help="Path for the backup file",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Run integrity_check on the backup after completion",
    )
    args = parser.parse_args()

    src = os.path.abspath(args.db)
    dst = os.path.abspath(args.output)

    if not os.path.exists(src):
        print(f"Error: source database not found: {src}", file=sys.stderr)
        sys.exit(1)

    print(f"Backing up {src} -> {dst}")
    t0 = time.time()
    backup_database(src, dst)
    elapsed = time.time() - t0
    size_mb = os.path.getsize(dst) / (1024 * 1024)
    print(f"Backup complete: {size_mb:.2f} MB in {elapsed:.2f}s")

    if args.verify:
        print("Running integrity_check on backup...")
        if verify_backup(dst):
            print("Integrity check: OK")
        else:
            print("Integrity check: FAILED", file=sys.stderr)
            sys.exit(1)


if __name__ == "__main__":
    main()
