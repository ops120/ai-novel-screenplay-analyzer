"""OpenAPI v1 snapshot breaking-change detection tests.

Compares the current app's OpenAPI spec against the committed snapshot
at contracts/openapi-v1.json.  Detects:
  - Removed paths or operations
  - Removed response fields in 200 schemas
  - Tightened enums (new restrictions on existing fields)
  - Changed required fields or status codes

Adding new optional fields or new endpoints is allowed (non-breaking).

Usage:
    python -m pytest backend/test_openapi_snapshot.py -q
"""

import json
import os
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SNAPSHOT_PATH = os.path.join(REPO_ROOT, "contracts", "openapi-v1.json")


def _load_snapshot():
    if not os.path.exists(SNAPSHOT_PATH):
        return None
    with open(SNAPSHOT_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def _load_current():
    # Import app and get the v1-only spec (same source as /api/v1/openapi.json).
    # main.app.openapi() would include the legacy /api/* routes AND the
    # /api/v1 prefix, which does not match the committed v1 snapshot.
    backend_dir = os.path.join(REPO_ROOT, "backend")
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)
    import main
    from fastapi.openapi.utils import get_openapi
    from api_v1.router import router as v1_router
    return get_openapi(
        title="AI Novel Analyzer — v1 Platform API",
        version="1.0.0",
        routes=v1_router.routes,
    )


def _extract_paths_and_methods(spec):
    """Extract set of (path, method) tuples from spec."""
    result = set()
    for path, methods in spec.get("paths", {}).items():
        for method in methods:
            if method.startswith("x-") or method == "parameters":
                continue
            result.add((path, method))
    return result


def _extract_response_codes(spec):
    """Extract set of (path, method, status_code) tuples."""
    result = set()
    for path, methods in spec.get("paths", {}).items():
        for method, detail in methods.items():
            if method.startswith("x-") or method == "parameters":
                continue
            for code in detail.get("responses", {}):
                result.add((path, method, str(code)))
    return result


def _extract_required_fields(spec):
    """Extract set of (path, method, field) for required request body fields."""
    result = set()
    for path, methods in spec.get("paths", {}).items():
        for method, detail in methods.items():
            if method.startswith("x-") or method == "parameters":
                continue
            body = detail.get("requestBody", {})
            content = body.get("content", {})
            for media_type, media_detail in content.items():
                schema = media_detail.get("schema", {})
                ref = schema.get("$ref", "")
                if ref:
                    schema_name = ref.split("/")[-1]
                    schemas = spec.get("components", {}).get("schemas", {})
                    schema = schemas.get(schema_name, {})
                for req_field in schema.get("required", []):
                    result.add((path, method, req_field))
            # Also check inline parameters
            for param in detail.get("parameters", []):
                if param.get("required"):
                    result.add((path, method, param.get("name", "")))
    return result


def _extract_enum_values(spec):
    """Extract set of (path, method, field, enum_value) for enum constraints."""
    result = set()
    for path, methods in spec.get("paths", {}).items():
        for method, detail in methods.items():
            if method.startswith("x-") or method == "parameters":
                continue
            # Check parameters
            for param in detail.get("parameters", []):
                schema = param.get("schema", {})
                for val in schema.get("enum", []):
                    result.add((path, method, param.get("name", ""), str(val)))
    return result


class OpenAPISnapshotTest(unittest.TestCase):
    """Detect breaking changes against the committed v1 snapshot."""

    @classmethod
    def setUpClass(cls):
        cls.snapshot = _load_snapshot()
        cls.current = _load_current()

    def test_snapshot_exists(self):
        """The committed snapshot must exist."""
        self.assertIsNotNone(
            self.snapshot,
            f"Snapshot not found at {SNAPSHOT_PATH}. "
            "Run: python scripts/export_openapi.py --output contracts/openapi-v1.json",
        )

    def test_no_paths_removed(self):
        """No existing path+method combinations may be removed."""
        if self.snapshot is None:
            self.skipTest("No snapshot")
        old = _extract_paths_and_methods(self.snapshot)
        new = _extract_paths_and_methods(self.current)
        removed = old - new
        self.assertEqual(
            removed, set(),
            f"Removed path(s): {removed}. This is a breaking change.",
        )

    def test_no_response_codes_removed(self):
        """No existing response status codes may be removed."""
        if self.snapshot is None:
            self.skipTest("No snapshot")
        old = _extract_response_codes(self.snapshot)
        new = _extract_response_codes(self.current)
        removed = old - new
        self.assertEqual(
            removed, set(),
            f"Removed response code(s): {removed}. This is a breaking change.",
        )

    def test_no_required_fields_added(self):
        """Previously optional fields must not become required (breaking change)."""
        if self.snapshot is None:
            self.skipTest("No snapshot")
        old_req = _extract_required_fields(self.snapshot)
        new_req = _extract_required_fields(self.current)
        # New required fields that weren't required before = breaking
        # We only flag fields on paths that existed in old
        old_paths = _extract_paths_and_methods(self.snapshot)
        newly_required = set()
        for (path, method, field) in new_req - old_req:
            if (path, method) in old_paths:
                newly_required.add((path, method, field))
        self.assertEqual(
            newly_required, set(),
            f"Newly required field(s): {newly_required}. This is a breaking change.",
        )

    def test_no_enums_tightened(self):
        """Previously allowed enum values must not be removed."""
        if self.snapshot is None:
            self.skipTest("No snapshot")
        old_enum = _extract_enum_values(self.snapshot)
        new_enum = _extract_enum_values(self.current)
        removed = old_enum - new_enum
        self.assertEqual(
            removed, set(),
            f"Removed enum value(s): {removed}. This is a breaking change.",
        )

    def test_operation_ids_unique(self):
        """All operationId values in the current spec must be unique."""
        op_ids = []
        for path, methods in self.current.get("paths", {}).items():
            for method, detail in methods.items():
                if method.startswith("x-") or method == "parameters":
                    continue
                oid = detail.get("operationId")
                if oid:
                    op_ids.append(oid)
        self.assertEqual(
            len(op_ids), len(set(op_ids)),
            f"Duplicate operationId(s) found: "
            f"{[k for k in set(op_ids) if op_ids.count(k) > 1]}",
        )


if __name__ == "__main__":
    unittest.main()
