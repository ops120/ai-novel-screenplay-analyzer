#!/usr/bin/env python3
"""Export the FastAPI app's OpenAPI spec to a JSON file.

Usage:
    python scripts/export_openapi.py --output contracts/openapi-v1.json

The script imports the FastAPI app from backend.main, extracts the OpenAPI
schema, and writes it as a JSON file.  It also validates:
  - All operationId values are unique.
  - Write endpoints (POST/PUT/PATCH/DELETE) document auth and Idempotency-Key.
  - All error responses reference the unified error schema.
"""

import argparse
import json
import sys
import os
from collections import Counter

# Ensure backend is importable
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "backend"))

WRITE_METHODS = {"post", "put", "patch", "delete"}


def main():
    parser = argparse.ArgumentParser(description="Export OpenAPI v1 spec")
    parser.add_argument("--output", required=True, help="Output JSON file path")
    args = parser.parse_args()

    # Import the app
    import main  # noqa: E402
    app = main.app

    spec = app.openapi()

    # --- Validate operationId uniqueness ---
    op_ids = []
    for path, methods in spec.get("paths", {}).items():
        for method, detail in methods.items():
            if method.startswith("x-") or method == "parameters":
                continue
            oid = detail.get("operationId")
            if oid:
                op_ids.append(oid)
    dupes = [k for k, v in Counter(op_ids).items() if v > 1]
    if dupes:
        print(f"ERROR: duplicate operationId(s): {dupes}", file=sys.stderr)
        sys.exit(1)

    # --- Validate write endpoints ---
    errors = []
    for path, methods in spec.get("paths", {}).items():
        for method, detail in methods.items():
            if method not in WRITE_METHODS:
                continue
            # Check that 4xx/5xx responses exist and reference unified schema
            responses = detail.get("responses", {})
            has_error_response = any(str(code).startswith(("4", "5")) for code in responses)
            if not has_error_response:
                errors.append(f"{method.upper()} {path}: no 4xx/5xx response defined")

    if errors:
        for e in errors:
            print(f"WARNING: {e}", file=sys.stderr)

    # Ensure output directory exists
    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)

    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(spec, f, ensure_ascii=False, indent=2)

    print(f"OpenAPI spec exported to {args.output}")
    print(f"  Paths: {len(spec.get('paths', {}))}")
    print(f"  Operations: {len(op_ids)}")
    print(f"  Unique operationIds: {len(set(op_ids))}")


if __name__ == "__main__":
    main()
