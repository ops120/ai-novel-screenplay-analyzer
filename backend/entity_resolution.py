"""Project-scoped, non-destructive entity resolution primitives.

This module deliberately has no dependency on ``main`` or ``task_engine``.
Callers provide a configured SQLite connection and authoritative text metadata.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
import unicodedata
import uuid
from typing import Any


NORMALIZATION_VERSION = 1
MAX_NARRATIVE_DISTANCE = 20_000
RARE_NEIGHBOR_MAX_DEGREE = 50
SOFT_PAIR_CAP = 200
SOFT_RESULT_LIMIT = 5
# Every strict identity grammar permits at most eight non-delimiter characters
# between the two literal names.  A small fixed lookup window safely covers the
# marker itself and Unicode whitespace without comparing every name in a clause.
MAX_IDENTITY_NAME_DISTANCE = 32
IDENTITY_CONNECTORS = (
    "道号",
    "法名",
    "乳名",
    "本名",
    "原名",
    "字",
    "号",
    "即",
    "就是",
    "正是",
    "乃是",
    "不是",
    "并非",
    "绝非",
)


class AuthoritativeTextMismatch(ValueError):
    """Raised when evidence offsets do not map to the authoritative project text."""


class TextRevisionConflict(ValueError):
    """Raised when a worker writes against a stale project-text revision."""


class VersionConflict(RuntimeError):
    pass


class GenerationConflict(RuntimeError):
    pass


class ScanLocked(RuntimeError):
    pass


class ScanCASConflict(RuntimeError):
    pass


class CandidateVersionConflict(RuntimeError):
    pass


class SoftBlockerRequiresOverride(RuntimeError):
    pass


class HardConstraintViolation(RuntimeError):
    pass


class AliasConflict(RuntimeError):
    pass


class DecisionStateConflict(RuntimeError):
    pass


REUSABLE_ALIAS_KINDS = frozenset(
    {
        "proper_name",
        "birth_name",
        "childhood_name",
        "courtesy_name",
        "dao_name",
        "dharma_name",
    }
)


IDENTITY_BLOCKERS = (
    "误以为",
    "以为",
    "被认为",
    "自称",
    "假冒",
    "冒充",
    "假扮",
    "化名",
    "所谓",
    "莫非",
    "据称",
    "据说",
    "传闻",
    "似乎",
    "可能",
    "或许",
    "未必",
)


_IDENTITY_RIGHT_BOUNDARY = r"(?=\s*(?:$|[。！？!?；;，,:：、）)\]】」』”’]))"


_IDENTITY_PATTERNS = (
    ("DIRECT_DAO_NAME", "dao_name", r"{left}[^。！？!?；;\n]{{0,8}}道号(?:叫|是|为)?{right}" + _IDENTITY_RIGHT_BOUNDARY),
    ("DIRECT_DHARMA_NAME", "dharma_name", r"{left}[^。！？!?；;\n]{{0,8}}法名(?:叫|是|为)?{right}" + _IDENTITY_RIGHT_BOUNDARY),
    ("DIRECT_CHILDHOOD_NAME", "childhood_name", r"{left}[^。！？!?；;\n]{{0,8}}乳名(?:叫|是|为)?{right}" + _IDENTITY_RIGHT_BOUNDARY),
    ("DIRECT_PERSONAL_NAME", "proper_name", r"{left}[^。！？!?；;\n]{{0,8}}本名(?:叫|是|为)?{right}" + _IDENTITY_RIGHT_BOUNDARY),
    ("DIRECT_FORMER_NAME", "birth_name", r"{left}[^。！？!?；;\n]{{0,8}}原名(?:叫|是|为)?{right}" + _IDENTITY_RIGHT_BOUNDARY),
    ("DIRECT_COURTESY_NAME", "courtesy_name", r"{left}[^。！？!?；;\n]{{0,8}}字(?:叫|是|为)?{right}" + _IDENTITY_RIGHT_BOUNDARY),
    ("DIRECT_STYLE_NAME", "courtesy_name", r"{left}[^。！？!?；;\n]{{0,8}}号(?:叫|是|为)?{right}" + _IDENTITY_RIGHT_BOUNDARY),
    ("DIRECT_EQUIVALENCE", None, r"{left}[^。！？!?；;\n]{{0,8}}(?:即|即是|即为|就是|正是|乃是){right}" + _IDENTITY_RIGHT_BOUNDARY),
)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _stable_digest(kind: str, *parts: Any) -> str:
    payload = json.dumps(
        [kind, *parts], ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def text_hash(text: str) -> str:
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()


def normalize_alias(value: str) -> str:
    """Normalize spelling conservatively without erasing semantic titles."""
    normalized = unicodedata.normalize("NFKC", str(value or "")).casefold().strip()
    return re.sub(r"\s+", " ", normalized)


def _authoritative_chunk(
    project_text: str, chunk_start: int, raw_chunk_text: str, text_revision: int
) -> None:
    if int(text_revision) <= 0 or int(chunk_start) < 0:
        raise AuthoritativeTextMismatch("text revision and chunk start must be authoritative")
    expected = project_text[chunk_start : chunk_start + len(raw_chunk_text)]
    if expected != raw_chunk_text:
        raise AuthoritativeTextMismatch(
            "raw chunk does not match authoritative project_text; chapter prefixes are forbidden"
        )


def find_strict_identity_evidence(
    project_text: str,
    *,
    text_revision: int,
    chunk_start: int,
    raw_chunk_text: str,
    left_name: str,
    right_name: str,
) -> dict[str, Any] | None:
    """Find a same-clause, literal-name identity assertion.

    Plain co-occurrence is deliberately ignored.  Blocked/reportative assertions
    are returned as review evidence but can never be auto eligible.
    """
    _authoritative_chunk(project_text, chunk_start, raw_chunk_text, text_revision)
    if not left_name or not right_name or left_name == right_name:
        return None

    clause_pattern = re.compile(r"[^。！？!?；;\n]+[。！？!?；;]?|\n")
    escaped = {
        "left": re.escape(left_name),
        "right": re.escape(right_name),
    }
    for clause_match in clause_pattern.finditer(raw_chunk_text):
        clause = clause_match.group(0)
        if left_name not in clause or right_name not in clause:
            continue
        negative_template = (
            r"{left}[^。！？!?；;\n]{{0,8}}(?:不是|并非|绝非){right}"
            + _IDENTITY_RIGHT_BOUNDARY
        )
        negative_direction = None
        if re.search(negative_template.format(**escaped), clause):
            negative_direction = (left_name, right_name)
        else:
            reverse = {"left": escaped["right"], "right": escaped["left"]}
            if re.search(negative_template.format(**reverse), clause):
                negative_direction = (right_name, left_name)
        if negative_direction is not None:
            global_start = chunk_start + clause_match.start()
            global_end = chunk_start + clause_match.end()
            quote = project_text[global_start:global_end]
            return {
                "text_revision": int(text_revision),
                "global_start": global_start,
                "global_end": global_end,
                "quote": quote,
                "quote_hash": hashlib.sha256(quote.encode("utf-8")).hexdigest(),
                "pattern_id": "DIRECT_DIFFERENT_FROM",
                "alias_kind": None,
                "left_name": negative_direction[0],
                "right_name": negative_direction[1],
                "blockers": ["different_from"],
                "assertion_mode": "different_from",
                "auto_eligible": False,
            }
        matched_pattern = None
        matched_kind = None
        matched_identity = None
        direction = (left_name, right_name)
        for pattern_id, alias_kind, template in _IDENTITY_PATTERNS:
            match = re.search(template.format(**escaped), clause)
            if match:
                matched_pattern = pattern_id
                matched_kind = alias_kind
                matched_identity = match
                break
            reverse = {"left": escaped["right"], "right": escaped["left"]}
            match = re.search(template.format(**reverse), clause)
            if match:
                matched_pattern = pattern_id
                matched_kind = alias_kind
                matched_identity = match
                direction = (right_name, left_name)
                break
        if matched_pattern is None:
            continue

        blockers = [term for term in IDENTITY_BLOCKERS if term in clause]
        attribution_prefix = clause[: int(matched_identity.start())]
        if re.search(
            r"(?:说(?:道)?|告诉|介绍(?:道)?|表示|声称|称|喊道|写道|提到)"
            r"[^。！？!?；;\n]{0,24}[：:，,]\s*$",
            attribution_prefix,
        ):
            blockers.append("third_party_attribution")
        global_start = chunk_start + clause_match.start()
        global_end = chunk_start + clause_match.end()
        quote = project_text[global_start:global_end]
        if quote != clause:
            raise AuthoritativeTextMismatch("evidence quote does not match authoritative offsets")
        return {
            "text_revision": int(text_revision),
            "global_start": global_start,
            "global_end": global_end,
            "quote": quote,
            "quote_hash": hashlib.sha256(quote.encode("utf-8")).hexdigest(),
            "pattern_id": matched_pattern,
            "alias_kind": matched_kind,
            "left_name": direction[0],
            "right_name": direction[1],
            "blockers": blockers,
            "assertion_mode": "identity",
            "auto_eligible": not blockers,
        }
    return None


def score_soft_candidate(
    *,
    narrative_distance: int | None,
    common_neighbor_degrees: dict[str, int] | None,
    same_sect: bool,
    matching_description: bool,
) -> dict[str, Any]:
    """Score deterministic soft evidence; the score can never grant AUTO."""
    score = 0
    reasons: list[str] = []
    if narrative_distance is not None and 0 <= narrative_distance <= MAX_NARRATIVE_DISTANCE:
        score += 20
        reasons.append("bounded_narrative_continuity")

    rare_neighbors = sorted(
        name
        for name, degree in (common_neighbor_degrees or {}).items()
        if 0 <= int(degree) <= RARE_NEIGHBOR_MAX_DEGREE
    )
    if rare_neighbors:
        score += 15
        reasons.append(f"rare_common_neighbor:{rare_neighbors[0]}")

    if same_sect:
        score += 5
        reasons.append("same_sect")
    if matching_description:
        score += 5
        reasons.append("matching_description")
    return {"score": min(score, 100), "reason_codes": reasons}


def candidate_disposition(
    score: int, *, auto_reason: str | None, blockers: list[str] | tuple[str, ...]
) -> str:
    if auto_reason in {"verified_alias", "direct_identity"} and not blockers:
        return "auto"
    return "pending" if int(score) >= 40 else "unresolved"


def select_candidate_blocks(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep all strong candidates and only the best five soft candidates."""
    strong = [item for item in candidates if bool(item.get("strong"))]
    soft = [item for item in candidates if not bool(item.get("strong"))]
    soft.sort(key=lambda item: (-int(item.get("score", 0)), str(item.get("id", ""))))
    bounded_soft = soft[:SOFT_PAIR_CAP]
    return strong + bounded_soft[:SOFT_RESULT_LIMIT]


def stable_node_occurrence_key(
    project_id: str,
    text_revision: int,
    global_start: int,
    global_end: int,
    surface_norm: str,
) -> str:
    """Return an idempotency key independent of LLM local IDs and array order."""
    digest = _stable_digest(
        "node-occurrence-v1",
        project_id,
        int(text_revision),
        int(global_start),
        int(global_end),
        normalize_alias(surface_norm),
    )
    return f"node_occ_{digest[:32]}"


def stable_edge_occurrence_key(
    project_id: str,
    text_revision: int,
    global_start: int,
    global_end: int,
    source_raw_node_id: str,
    target_raw_node_id: str,
    label: str,
) -> str:
    """Return a direction-preserving relationship occurrence key."""
    digest = _stable_digest(
        "edge-occurrence-v1",
        project_id,
        int(text_revision),
        int(global_start),
        int(global_end),
        source_raw_node_id,
        target_raw_node_id,
        normalize_alias(label),
    )
    return f"edge_occ_{digest[:32]}"


def _stable_unanchored_node_key(
    project_id: str,
    text_revision: int,
    chunk_start: int,
    chunk_digest: str,
    surface_norm: str,
    sect: str,
    chapter: str,
) -> str:
    digest = _stable_digest(
        "node-unanchored-v2",
        project_id,
        int(text_revision),
        int(chunk_start),
        chunk_digest,
        surface_norm,
    )
    return f"node_unanchored_{digest[:32]}"


def _stable_unanchored_edge_key(
    project_id: str,
    text_revision: int,
    chunk_start: int,
    chunk_digest: str,
    source_raw_node_id: str,
    target_raw_node_id: str,
    label: str,
    chapter: str,
    stage: str,
) -> str:
    normalized_fact = _stable_digest(
        "edge-fact-v1",
        normalize_alias(label),
        normalize_alias(chapter),
        normalize_alias(stage),
    )
    digest = _stable_digest(
        "edge-unanchored-v2",
        project_id,
        int(text_revision),
        int(chunk_start),
        chunk_digest,
        source_raw_node_id,
        target_raw_node_id,
        normalized_fact,
    )
    return f"edge_unanchored_{digest[:32]}"


def init_schema(conn) -> None:
    """Create the additive entity-resolution schema and safety indexes."""
    conn.execute(
        """CREATE TABLE IF NOT EXISTS entity_node_observations (
            occurrence_key TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            raw_node_id TEXT NOT NULL,
            local_id TEXT NOT NULL DEFAULT '',
            surface TEXT NOT NULL,
            surface_norm TEXT NOT NULL,
            sect TEXT NOT NULL DEFAULT '',
            chapter TEXT NOT NULL DEFAULT '',
            name_kind TEXT,
            text_revision INTEGER NOT NULL,
            chunk_index INTEGER NOT NULL,
            global_start INTEGER NOT NULL,
            global_end INTEGER NOT NULL,
            quote TEXT NOT NULL DEFAULT '',
            anchored INTEGER NOT NULL DEFAULT 1 CHECK (anchored IN (0, 1)),
            normalization_version INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )"""
    )
    conn.execute(
        """CREATE INDEX IF NOT EXISTS idx_entity_node_obs_offsets
           ON entity_node_observations(project_id, text_revision, global_start, global_end)"""
    )
    conn.execute(
        """CREATE INDEX IF NOT EXISTS idx_entity_node_obs_project_raw
           ON entity_node_observations(project_id, raw_node_id)"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS entity_edge_observations (
            occurrence_key TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            raw_edge_id TEXT NOT NULL,
            source_raw_node_id TEXT NOT NULL,
            target_raw_node_id TEXT NOT NULL,
            label TEXT NOT NULL,
            chapter TEXT NOT NULL DEFAULT '',
            stage TEXT NOT NULL DEFAULT '',
            text_revision INTEGER NOT NULL,
            chunk_index INTEGER NOT NULL,
            global_start INTEGER NOT NULL,
            global_end INTEGER NOT NULL,
            quote TEXT NOT NULL DEFAULT '',
            anchored INTEGER NOT NULL DEFAULT 1 CHECK (anchored IN (0, 1)),
            created_at TEXT NOT NULL,
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS entity_resolution_evidence (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            text_revision INTEGER NOT NULL,
            chunk_index INTEGER NOT NULL,
            global_start INTEGER NOT NULL,
            global_end INTEGER NOT NULL,
            quote TEXT NOT NULL,
            quote_hash TEXT NOT NULL,
            pattern_id TEXT NOT NULL,
            assertion_mode TEXT NOT NULL,
            blockers_json TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL,
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )"""
    )
    conn.execute(
        """CREATE INDEX IF NOT EXISTS idx_entity_evidence_offsets
           ON entity_resolution_evidence(project_id, text_revision, global_start, global_end)"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS entity_aliases (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            alias TEXT NOT NULL,
            alias_norm TEXT NOT NULL,
            canonical_node_id TEXT NOT NULL,
            alias_kind TEXT,
            verified_by TEXT NOT NULL,
            evidence_id TEXT,
            source_resolution_id TEXT,
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            version INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            deactivated_at TEXT,
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )"""
    )
    conn.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS uq_entity_alias_active_owner
           ON entity_aliases(project_id, alias_norm) WHERE active=1"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS entity_canonical_mappings (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            source_node_id TEXT NOT NULL,
            canonical_node_id TEXT NOT NULL,
            resolution_id TEXT NOT NULL,
            parent_resolution_id TEXT,
            mapping_kind TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            version INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            deactivated_at TEXT,
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )"""
    )
    conn.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS uq_entity_mapping_active_source
           ON entity_canonical_mappings(project_id, source_node_id) WHERE active=1"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS entity_resolution_candidates (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            source_node_id TEXT NOT NULL,
            target_node_id TEXT NOT NULL,
            suggested_canonical_node_id TEXT,
            alias TEXT NOT NULL DEFAULT '',
            alias_kind TEXT,
            score INTEGER NOT NULL DEFAULT 0 CHECK (score BETWEEN 0 AND 100),
            status TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            scan_generation INTEGER NOT NULL DEFAULT 0,
            auto_eligible INTEGER NOT NULL DEFAULT 0 CHECK (auto_eligible IN (0, 1)),
            new_strong_evidence INTEGER NOT NULL DEFAULT 0 CHECK (new_strong_evidence IN (0, 1)),
            evidence_json TEXT NOT NULL DEFAULT '[]',
            blockers_json TEXT NOT NULL DEFAULT '[]',
            hard_constraints_json TEXT NOT NULL DEFAULT '[]',
            reason_codes_json TEXT NOT NULL DEFAULT '[]',
            text_revision INTEGER NOT NULL DEFAULT 0,
            resolver_version TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )"""
    )
    conn.execute(
        """CREATE INDEX IF NOT EXISTS idx_entity_candidates_status
           ON entity_resolution_candidates(project_id, status, score DESC)"""
    )
    candidate_columns = {
        str(row[1]) for row in conn.execute("PRAGMA table_info(entity_resolution_candidates)")
    }
    if "text_revision" not in candidate_columns:
        conn.execute(
            "ALTER TABLE entity_resolution_candidates ADD COLUMN text_revision INTEGER NOT NULL DEFAULT 0"
        )
    if "resolver_version" not in candidate_columns:
        conn.execute(
            "ALTER TABLE entity_resolution_candidates ADD COLUMN resolver_version TEXT NOT NULL DEFAULT ''"
        )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS entity_resolution_events (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            candidate_id TEXT,
            action TEXT NOT NULL,
            before_json TEXT NOT NULL,
            after_json TEXT NOT NULL,
            actor TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            expected_version INTEGER NOT NULL,
            resulting_version INTEGER NOT NULL,
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_at TEXT NOT NULL,
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS entity_resolution_state (
            project_id TEXT PRIMARY KEY,
            version INTEGER NOT NULL DEFAULT 0,
            project_generation INTEGER NOT NULL DEFAULT 0,
            generation INTEGER NOT NULL DEFAULT 0,
            scan_status TEXT NOT NULL DEFAULT 'pending',
            scan_error TEXT NOT NULL DEFAULT '',
            resolver_version TEXT NOT NULL DEFAULT '',
            text_revision INTEGER NOT NULL DEFAULT 0,
            lock_owner TEXT,
            lock_expires_at INTEGER,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS entity_resolution_scans (
            project_id TEXT NOT NULL,
            generation INTEGER NOT NULL,
            status TEXT NOT NULL,
            owner_token TEXT NOT NULL,
            base_version INTEGER NOT NULL,
            text_revision INTEGER NOT NULL,
            resolver_version TEXT NOT NULL,
            error TEXT NOT NULL DEFAULT '',
            started_at TEXT NOT NULL,
            finished_at TEXT,
            PRIMARY KEY (project_id, generation),
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS entity_cannot_links (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            left_node_id TEXT NOT NULL,
            right_node_id TEXT NOT NULL,
            reason TEXT NOT NULL,
            evidence_id TEXT,
            source_resolution_id TEXT,
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            version INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            deactivated_at TEXT,
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS entity_provisional_names (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            display_name TEXT NOT NULL,
            display_name_norm TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            version INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            deactivated_at TEXT,
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS entity_provisional_memberships (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            provisional_name_id TEXT NOT NULL,
            raw_node_id TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            version INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            deactivated_at TEXT,
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE,
            FOREIGN KEY (provisional_name_id)
                REFERENCES entity_provisional_names(id) ON DELETE CASCADE
        )"""
    )
    conn.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS uq_entity_provisional_member_active
           ON entity_provisional_memberships(project_id, raw_node_id) WHERE active=1"""
    )
    conn.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS uq_entity_provisional_name_active_norm
           ON entity_provisional_names(project_id, display_name_norm) WHERE active=1"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS entity_legacy_backfills (
            project_id TEXT NOT NULL,
            text_revision INTEGER NOT NULL,
            label_digest TEXT NOT NULL,
            status TEXT NOT NULL,
            patterns_scanned INTEGER NOT NULL DEFAULT 0,
            inserted_occurrences INTEGER NOT NULL DEFAULT 0,
            completed_at TEXT NOT NULL,
            PRIMARY KEY (project_id, text_revision, label_digest),
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )"""
    )


def ensure_resolution_state(conn, project_id: str) -> dict[str, Any]:
    now = _now_iso()
    owns_tx = not conn.in_transaction
    conn.execute(
        """INSERT OR IGNORE INTO entity_resolution_state
           (project_id, version, project_generation, generation, scan_status,
            text_revision, updated_at)
           VALUES (?, 0, 0, 0, 'pending',
                   COALESCE((SELECT revision FROM project_text WHERE project_id=?), 0), ?)""",
        (project_id, project_id, now),
    )
    if owns_tx:
        conn.commit()
    row = conn.execute(
        "SELECT * FROM entity_resolution_state WHERE project_id=?", (project_id,)
    ).fetchone()
    return dict(row)


def get_resolution_state(conn, project_id: str) -> dict[str, Any]:
    return ensure_resolution_state(conn, project_id)


def _begin_service_tx(conn, name: str) -> bool:
    started = not conn.in_transaction
    if started:
        conn.execute("BEGIN IMMEDIATE")
    else:
        conn.execute(f"SAVEPOINT {name}")
    return started


def _finish_service_tx(conn, name: str, started: bool, *, error: bool) -> None:
    if error:
        if started:
            conn.execute("ROLLBACK")
        else:
            conn.execute(f"ROLLBACK TO SAVEPOINT {name}")
            conn.execute(f"RELEASE SAVEPOINT {name}")
    elif started:
        conn.execute("COMMIT")
    else:
        conn.execute(f"RELEASE SAVEPOINT {name}")


def start_resolution_scan(
    conn,
    project_id: str,
    *,
    owner_token: str,
    expected_version: int,
    expected_project_generation: int,
    text_revision: int,
    resolver_version: str,
    lease_seconds: int = 60,
    now_epoch: int | None = None,
    _authority: dict[str, Any] | None = None,
) -> dict[str, Any]:
    now_epoch = int(time.time() if now_epoch is None else now_epoch)
    now = _now_iso()
    started = _begin_service_tx(conn, "entity_scan_start")
    try:
        authority = _authority or _load_authoritative_text(conn, project_id)
        if _authority is not None:
            _assert_authority_snapshot(conn, project_id, authority)
        if int(authority["revision"]) != int(text_revision):
            raise TextRevisionConflict("scan text revision is stale")
        state = ensure_resolution_state(conn, project_id)
        if int(state["version"]) != int(expected_version):
            raise VersionConflict("resolution version changed")
        if int(state["project_generation"]) != int(expected_project_generation):
            raise GenerationConflict("project generation changed")
        expires = state.get("lock_expires_at")
        if (
            state.get("scan_status") == "running"
            and state.get("lock_owner")
            and int(expires or 0) > now_epoch
        ):
            if state.get("lock_owner") != owner_token:
                raise ScanLocked("another scan owns the unexpired project lease")
            current = conn.execute(
                """SELECT * FROM entity_resolution_scans
                   WHERE project_id=? AND generation=? AND owner_token=? AND status='running'""",
                (project_id, int(state["generation"]), owner_token),
            ).fetchone()
            if current is None:
                raise ScanCASConflict("running scan state has no matching history row")
            _finish_service_tx(conn, "entity_scan_start", started, error=False)
            return {
                "project_id": project_id,
                "generation": int(state["generation"]),
                "status": "running",
                "owner_token": owner_token,
                "base_version": int(current["base_version"]),
                "project_generation": int(expected_project_generation),
                "text_revision": int(current["text_revision"]),
                "idempotent": True,
            }

        previous_generation = int(state["generation"])
        if state.get("scan_status") == "running" and previous_generation:
            conn.execute(
                """UPDATE entity_resolution_scans
                   SET status='failed', error='lease_expired', finished_at=?
                   WHERE project_id=? AND generation=? AND status='running'""",
                (now, project_id, previous_generation),
            )
        generation = previous_generation + 1
        conn.execute(
            """INSERT INTO entity_resolution_scans
               (project_id,generation,status,owner_token,base_version,text_revision,
                resolver_version,error,started_at)
               VALUES (?,?,'running',?,?,?,?, '',?)""",
            (
                project_id,
                generation,
                owner_token,
                int(expected_version),
                int(text_revision),
                resolver_version,
                now,
            ),
        )
        conn.execute(
            """UPDATE entity_resolution_state
               SET generation=?, scan_status='running', scan_error='',
                   resolver_version=?, text_revision=?, lock_owner=?,
                   lock_expires_at=?, updated_at=?
               WHERE project_id=?""",
            (
                generation,
                resolver_version,
                int(text_revision),
                owner_token,
                now_epoch + max(int(lease_seconds), 1),
                now,
                project_id,
            ),
        )
        _finish_service_tx(conn, "entity_scan_start", started, error=False)
    except Exception:
        _finish_service_tx(conn, "entity_scan_start", started, error=True)
        raise
    return {
        "project_id": project_id,
        "generation": generation,
        "status": "running",
        "owner_token": owner_token,
        "base_version": int(expected_version),
        "project_generation": int(expected_project_generation),
        "text_revision": int(text_revision),
    }


def finish_resolution_scan(
    conn,
    project_id: str,
    *,
    generation: int,
    owner_token: str,
    expected_project_generation: int,
    text_revision: int,
    status: str,
    error: str = "",
    _authority: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if status not in {"completed", "failed"}:
        raise ValueError("scan status must be completed or failed")
    now = _now_iso()
    started = _begin_service_tx(conn, "entity_scan_finish")
    try:
        state = ensure_resolution_state(conn, project_id)
        authority = _authority or _load_authoritative_text(conn, project_id)
        if _authority is not None:
            _assert_authority_snapshot(conn, project_id, authority)
        if (
            state.get("scan_status") != "running"
            or int(state["generation"]) != int(generation)
            or state.get("lock_owner") != owner_token
            or int(state["project_generation"]) != int(expected_project_generation)
            or int(state["text_revision"]) != int(text_revision)
            or int(authority["revision"]) != int(text_revision)
        ):
            raise ScanCASConflict("scan owner/generation/revision snapshot is stale")
        changed = conn.execute(
            """UPDATE entity_resolution_scans
               SET status=?, error=?, finished_at=?
               WHERE project_id=? AND generation=? AND owner_token=? AND status='running'""",
            (status, error[:1000], now, project_id, int(generation), owner_token),
        ).rowcount
        if changed != 1:
            raise ScanCASConflict("scan history row no longer belongs to this owner")
        conn.execute(
            """UPDATE entity_resolution_state
               SET scan_status=?, scan_error=?, lock_owner=NULL,
                   lock_expires_at=NULL, updated_at=?
               WHERE project_id=?""",
            (status, error[:1000], now, project_id),
        )
        _finish_service_tx(conn, "entity_scan_finish", started, error=False)
    except Exception:
        _finish_service_tx(conn, "entity_scan_finish", started, error=True)
        raise
    return get_resolution_state(conn, project_id)


def heartbeat_resolution_scan(
    conn,
    project_id: str,
    *,
    generation: int,
    owner_token: str,
    lease_seconds: int = 60,
    now_epoch: int | None = None,
) -> dict[str, Any]:
    """Extend only the currently owned running scan lease."""
    now_epoch = int(time.time() if now_epoch is None else now_epoch)
    started = _begin_service_tx(conn, "entity_scan_heartbeat")
    try:
        changed = conn.execute(
            """UPDATE entity_resolution_state
               SET lock_expires_at=?,updated_at=?
               WHERE project_id=? AND generation=? AND scan_status='running'
                 AND lock_owner=?""",
            (
                now_epoch + max(int(lease_seconds), 1),
                _now_iso(),
                project_id,
                int(generation),
                owner_token,
            ),
        ).rowcount
        if changed != 1:
            raise ScanCASConflict("scan heartbeat lost its owner/generation lease")
        state = ensure_resolution_state(conn, project_id)
        _finish_service_tx(conn, "entity_scan_heartbeat", started, error=False)
    except Exception:
        _finish_service_tx(conn, "entity_scan_heartbeat", started, error=True)
        raise
    return state


def replace_authoritative_text(
    conn,
    project_id: str,
    new_text: str,
    *,
    expected_text_revision: int,
    expected_version: int,
) -> dict[str, Any]:
    now = _now_iso()
    started = _begin_service_tx(conn, "entity_text_replace")
    try:
        state = ensure_resolution_state(conn, project_id)
        authority = _load_authoritative_text(conn, project_id)
        if int(state["version"]) != int(expected_version):
            raise VersionConflict("resolution version changed")
        if int(authority["revision"]) != int(expected_text_revision):
            raise TextRevisionConflict("project text revision changed")
        next_revision = int(authority["revision"]) + 1
        conn.execute(
            """UPDATE project_text SET text=?, revision=?, content_hash=?
               WHERE project_id=?""",
            (new_text, next_revision, text_hash(new_text), project_id),
        )
        conn.execute(
            """UPDATE entity_resolution_scans
               SET status='failed', error='text_revision_changed', finished_at=?
               WHERE project_id=? AND status='running'""",
            (now, project_id),
        )
        conn.execute(
            """UPDATE entity_resolution_state
               SET version=version+1,
                   project_generation=project_generation+1,
                   scan_status='pending', scan_error='', text_revision=?,
                   lock_owner=NULL, lock_expires_at=NULL, updated_at=?
               WHERE project_id=?""",
            (next_revision, now, project_id),
        )
        result = dict(
            conn.execute(
                "SELECT * FROM entity_resolution_state WHERE project_id=?", (project_id,)
            ).fetchone()
        )
        _finish_service_tx(conn, "entity_text_replace", started, error=False)
    except Exception:
        _finish_service_tx(conn, "entity_text_replace", started, error=True)
        raise
    result["text_revision"] = next_revision
    return result


def _field(item: Any, name: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        return item.get(name, default)
    return getattr(item, name, default)


def _validated_literal_span(
    raw_chunk_text: str,
    surface: str,
    supplied_start: Any,
    supplied_end: Any,
) -> tuple[int, int, bool]:
    """Return one authoritative local span, or an unanchored sentinel."""
    if supplied_start is None and supplied_end is None:
        matches = [match.span() for match in re.finditer(re.escape(surface), raw_chunk_text)]
        if len(matches) == 1:
            return matches[0][0], matches[0][1], True
        return -1, -1, False
    try:
        start = int(supplied_start)
        end = int(supplied_end)
    except (TypeError, ValueError):
        return -1, -1, False
    if (
        0 <= start < end <= len(raw_chunk_text)
        and normalize_alias(raw_chunk_text[start:end]) == normalize_alias(surface)
    ):
        return start, end, True
    return -1, -1, False


def _validated_fact_span(
    raw_chunk_text: str,
    supplied_start: Any,
    supplied_end: Any,
    *,
    label: str,
    endpoint_spans: tuple[tuple[int, int, bool], tuple[int, int, bool]],
) -> tuple[int, int, bool]:
    try:
        start = int(supplied_start)
        end = int(supplied_end)
    except (TypeError, ValueError):
        return -1, -1, False
    if not (0 <= start < end <= len(raw_chunk_text)):
        return -1, -1, False
    if any(not anchored for _, _, anchored in endpoint_spans):
        return -1, -1, False
    if any(not (start <= endpoint_start < endpoint_end <= end) for endpoint_start, endpoint_end, _ in endpoint_spans):
        return -1, -1, False
    if normalize_alias(label) not in normalize_alias(raw_chunk_text[start:end]):
        return -1, -1, False
    return start, end, True


def _load_authoritative_text(conn, project_id: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT text, revision, content_hash FROM project_text WHERE project_id=?",
        (project_id,),
    ).fetchone()
    if row is None:
        raise AuthoritativeTextMismatch("project has no authoritative project_text")
    result = dict(row)
    expected_hash = result.get("content_hash") or ""
    actual_hash = text_hash(result["text"])
    if expected_hash and expected_hash != actual_hash:
        raise AuthoritativeTextMismatch("project_text hash does not match stored content")
    result["content_hash"] = actual_hash
    return result


def _assert_authority_snapshot(conn, project_id: str, authority: dict[str, Any]) -> None:
    """Validate a cached authority after acquiring the current write transaction."""
    row = conn.execute(
        "SELECT revision,content_hash FROM project_text WHERE project_id=?", (project_id,)
    ).fetchone()
    if row is None or int(row["revision"]) != int(authority["revision"]):
        raise TextRevisionConflict("authoritative text revision changed")
    stored_hash = str(row["content_hash"] or "")
    if stored_hash and stored_hash != str(authority.get("content_hash") or ""):
        raise TextRevisionConflict("authoritative text content hash changed")


def _bump_project_generation(conn, project_id: str, *, now: str) -> None:
    ensure_resolution_state(conn, project_id)
    conn.execute(
        """UPDATE entity_resolution_state
           SET version=version+1,
               project_generation=project_generation+1,
               updated_at=?
           WHERE project_id=?""",
        (now, project_id),
    )


def backfill_legacy_mentions(
    conn,
    project_id: str,
    *,
    max_patterns: int = 5_000,
    max_hits_per_surface: int = 2_000,
    _authority: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build an authoritative, bounded mention index for legacy raw nodes.

    Labels are escaped and matched together in one regex pass.  A surface with
    multiple legacy node owners is deliberately skipped: assigning its spans to
    either owner would silently create identity evidence.  The observation table
    is the idempotence cache; a completed marker avoids rescanning unchanged text
    and label sets.
    """
    if int(max_patterns) <= 0 or int(max_hits_per_surface) <= 0:
        raise ValueError("legacy backfill limits must be positive")
    started = _begin_service_tx(conn, "entity_legacy_backfill")
    try:
        authority = _authority or _load_authoritative_text(conn, project_id)
        if _authority is not None:
            _assert_authority_snapshot(conn, project_id, authority)
        revision = int(authority["revision"])
        node_rows = [
            dict(row)
            for row in conn.execute(
                """SELECT id,label,COALESCE(sect,'') AS sect,COALESCE(chapter,'') AS chapter
                   FROM nodes WHERE project_id=? AND TRIM(COALESCE(label,''))<>''
                   ORDER BY id""",
                (project_id,),
            ).fetchall()
        ]
        owners_by_norm: dict[str, list[dict[str, Any]]] = {}
        for row in node_rows:
            owners_by_norm.setdefault(normalize_alias(str(row["label"])), []).append(row)
        ambiguous_surfaces = sorted(
            {str(row["label"]) for rows in owners_by_norm.values() if len(rows) != 1 for row in rows}
        )
        unique_owners = [rows[0] for rows in owners_by_norm.values() if len(rows) == 1]
        unique_owners.sort(
            key=lambda row: (-len(str(row["label"])), normalize_alias(str(row["label"])), str(row["id"]))
        )
        label_digest = _stable_digest(
            "legacy-labels-v1",
            revision,
            *(
                f"{row['id']}:{normalize_alias(str(row['label']))}"
                for row in unique_owners
            ),
            *(f"ambiguous:{item}" for item in ambiguous_surfaces),
        )
        cached = conn.execute(
            """SELECT * FROM entity_legacy_backfills
               WHERE project_id=? AND text_revision=? AND label_digest=? AND status='completed'""",
            (project_id, revision, label_digest),
        ).fetchone()
        if cached is not None:
            _finish_service_tx(conn, "entity_legacy_backfill", started, error=False)
            return {
                "cached": True,
                "patterns_scanned": 0,
                "inserted_occurrences": 0,
                "ambiguous_surfaces": ambiguous_surfaces,
                "truncated": False,
                "text_revision": revision,
            }

        selected = unique_owners[: int(max_patterns)]
        truncated_patterns = len(selected) < len(unique_owners)
        owner_by_surface = {str(row["label"]): row for row in selected}
        hit_counts = {surface: 0 for surface in owner_by_surface}
        inserted = 0
        truncated_hits = False
        now = _now_iso()
        if selected:
            # Longest-first prevents a prefix label from consuming a longer one.
            combined = re.compile("|".join(re.escape(str(row["label"])) for row in selected))
            for match in combined.finditer(authority["text"]):
                surface = match.group(0)
                if hit_counts[surface] >= int(max_hits_per_surface):
                    truncated_hits = True
                    continue
                hit_counts[surface] += 1
                owner = owner_by_surface[surface]
                global_start, global_end = match.span()
                occurrence_key = stable_node_occurrence_key(
                    project_id,
                    revision,
                    global_start,
                    global_end,
                    normalize_alias(surface),
                )
                cur = conn.execute(
                    """INSERT OR IGNORE INTO entity_node_observations
                       (occurrence_key,project_id,raw_node_id,local_id,surface,surface_norm,
                        sect,chapter,name_kind,text_revision,chunk_index,global_start,
                        global_end,quote,anchored,normalization_version,created_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        occurrence_key,
                        project_id,
                        str(owner["id"]),
                        "",
                        surface,
                        normalize_alias(surface),
                        str(owner.get("sect", "") or ""),
                        str(owner.get("chapter", "") or ""),
                        None,
                        revision,
                        -1,
                        global_start,
                        global_end,
                        authority["text"][global_start:global_end],
                        1,
                        NORMALIZATION_VERSION,
                        now,
                    ),
                )
                inserted += max(int(cur.rowcount), 0)

        truncated = bool(truncated_patterns or truncated_hits)
        if inserted:
            _bump_project_generation(conn, project_id, now=now)
        if not truncated:
            conn.execute(
                """INSERT OR REPLACE INTO entity_legacy_backfills
                   (project_id,text_revision,label_digest,status,patterns_scanned,
                    inserted_occurrences,completed_at)
                   VALUES (?,?,?,'completed',?,?,?)""",
                (project_id, revision, label_digest, len(selected), inserted, now),
            )
        _finish_service_tx(conn, "entity_legacy_backfill", started, error=False)
    except Exception:
        _finish_service_tx(conn, "entity_legacy_backfill", started, error=True)
        raise
    return {
        "cached": False,
        "patterns_scanned": len(selected),
        "inserted_occurrences": inserted,
        "ambiguous_surfaces": ambiguous_surfaces,
        "truncated": truncated,
        "text_revision": revision,
    }


def persist_analysis_result(
    conn,
    project_id: str,
    data: Any,
    *,
    chunk_index: int,
    chunk_start: int,
    raw_chunk_text: str,
    expected_text_revision: int,
    fallback_chapter: str = "",
) -> dict[str, Any]:
    """Idempotently persist immutable raw observations and compatibility rows.

    The authoritative text row supplies revision and offsets.  LLM local IDs are
    used only to connect edges within this one response.
    """
    inserted_node_observations = 0
    inserted_edge_observations = 0
    local_to_raw: dict[str, str] = {}
    local_spans: dict[str, tuple[int, int, bool]] = {}
    auto_eligible_raw_node_ids: list[str] = []
    revision = 0
    started_transaction = not conn.in_transaction
    if started_transaction:
        conn.execute("BEGIN IMMEDIATE")
    else:
        conn.execute("SAVEPOINT entity_resolution_persist")
    try:
        authority = _load_authoritative_text(conn, project_id)
        revision = int(authority["revision"])
        if revision != int(expected_text_revision):
            raise TextRevisionConflict(
                f"expected text revision {expected_text_revision}, found {revision}"
            )
        _authoritative_chunk(authority["text"], chunk_start, raw_chunk_text, revision)
        chunk_digest = text_hash(raw_chunk_text)
        now = _now_iso()
        for node in list(_field(data, "nodes", []) or []):
            local_id = str(_field(node, "id", "") or "").strip()
            surface = str(_field(node, "label", "") or "").strip()
            if not local_id or not surface:
                raise ValueError("each raw node requires response-local id and label")
            if local_id in local_to_raw:
                raise ValueError(f"duplicate response-local node id: {local_id}")
            sect = str(_field(node, "sect", "") or "").strip()
            chapter = str(_field(node, "chapter", "") or "").strip() or fallback_chapter
            name_kind = _field(node, "name_kind", None)
            local_start, local_end, anchored = _validated_literal_span(
                raw_chunk_text,
                surface,
                _field(node, "start", None),
                _field(node, "end", None),
            )
            surface_norm = normalize_alias(surface)
            if anchored:
                global_start = int(chunk_start) + local_start
                global_end = int(chunk_start) + local_end
                occurrence_key = stable_node_occurrence_key(
                    project_id,
                    revision,
                    global_start,
                    global_end,
                    surface_norm,
                )
                quote = authority["text"][global_start:global_end]
            else:
                global_start = global_end = -1
                occurrence_key = _stable_unanchored_node_key(
                    project_id,
                    revision,
                    chunk_start,
                    chunk_digest,
                    surface_norm,
                    sect,
                    chapter,
                )
                quote = ""
            raw_node_id = "raw_node_" + _stable_digest(
                "raw-node-v1", project_id, occurrence_key
            )[:24]
            local_to_raw[local_id] = raw_node_id
            local_spans[local_id] = (local_start, local_end, anchored)
            if anchored:
                auto_eligible_raw_node_ids.append(raw_node_id)

            conn.execute(
                """INSERT OR IGNORE INTO nodes
                   (id, label, sect, chapter, project_id) VALUES (?,?,?,?,?)""",
                (raw_node_id, surface, sect, chapter, project_id),
            )
            cur = conn.execute(
                """INSERT OR IGNORE INTO entity_node_observations
                   (occurrence_key, project_id, raw_node_id, local_id, surface,
                    surface_norm, sect, chapter, name_kind, text_revision,
                    chunk_index, global_start, global_end, quote, anchored,
                    normalization_version, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    occurrence_key,
                    project_id,
                    raw_node_id,
                    local_id,
                    surface,
                    surface_norm,
                    sect,
                    chapter,
                    name_kind,
                    revision,
                    int(chunk_index),
                    global_start,
                    global_end,
                    quote,
                    int(anchored),
                    NORMALIZATION_VERSION,
                    now,
                ),
            )
            inserted_node_observations += max(cur.rowcount, 0)

        for edge in list(_field(data, "edges", []) or []):
            source_local = str(_field(edge, "source", "") or "").strip()
            target_local = str(_field(edge, "target", "") or "").strip()
            if source_local not in local_to_raw or target_local not in local_to_raw:
                raise ValueError("raw edge references a missing response-local node")
            source_raw = local_to_raw[source_local]
            target_raw = local_to_raw[target_local]
            label = str(_field(edge, "label", "关联") or "关联").strip()
            chapter = str(_field(edge, "chapter", "") or "").strip() or fallback_chapter
            stage = str(_field(edge, "stage", "") or "").strip()
            local_start, local_end, anchored = _validated_fact_span(
                raw_chunk_text,
                _field(edge, "start", None),
                _field(edge, "end", None),
                label=label,
                endpoint_spans=(local_spans[source_local], local_spans[target_local]),
            )
            if anchored:
                global_start = int(chunk_start) + local_start
                global_end = int(chunk_start) + local_end
                occurrence_key = stable_edge_occurrence_key(
                    project_id,
                    revision,
                    global_start,
                    global_end,
                    source_raw,
                    target_raw,
                    label,
                )
                quote = authority["text"][global_start:global_end]
            else:
                global_start = global_end = -1
                occurrence_key = _stable_unanchored_edge_key(
                    project_id,
                    revision,
                    chunk_start,
                    chunk_digest,
                    source_raw,
                    target_raw,
                    label,
                    chapter,
                    stage,
                )
                quote = ""
            raw_edge_id = "raw_edge_" + _stable_digest(
                "raw-edge-v1", project_id, occurrence_key
            )[:24]
            conn.execute(
                """INSERT OR IGNORE INTO edges
                   (id, source, target, label, project_id, chapter, occurrence, stage)
                   VALUES (?,?,?,?,?,?,1,?)""",
                (raw_edge_id, source_raw, target_raw, label, project_id, chapter, stage),
            )
            cur = conn.execute(
                """INSERT OR IGNORE INTO entity_edge_observations
                   (occurrence_key, project_id, raw_edge_id, source_raw_node_id,
                    target_raw_node_id, label, chapter, stage, text_revision,
                    chunk_index, global_start, global_end, quote, anchored, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    occurrence_key,
                    project_id,
                    raw_edge_id,
                    source_raw,
                    target_raw,
                    label,
                    chapter,
                    stage,
                    revision,
                    int(chunk_index),
                    global_start,
                    global_end,
                    quote,
                    int(anchored),
                    now,
                ),
            )
            inserted_edge_observations += max(cur.rowcount, 0)

        if inserted_node_observations or inserted_edge_observations:
            _bump_project_generation(conn, project_id, now=now)
        if started_transaction:
            conn.execute("COMMIT")
        else:
            conn.execute("RELEASE SAVEPOINT entity_resolution_persist")
    except Exception:
        if started_transaction:
            conn.execute("ROLLBACK")
        else:
            conn.execute("ROLLBACK TO SAVEPOINT entity_resolution_persist")
            conn.execute("RELEASE SAVEPOINT entity_resolution_persist")
        raise

    return {
        "inserted_node_occurrences": inserted_node_observations,
        "inserted_edge_occurrences": inserted_edge_observations,
        "raw_node_id_map": local_to_raw,
        "auto_eligible_raw_node_ids": sorted(set(auto_eligible_raw_node_ids)),
        "text_revision": revision,
    }


IDENTITY_MAPPING_KINDS = frozenset(
    {
        "manual_identity",
        "explicit_identity_auto",
        "verified_alias_auto",
        "node_only",
        "reusable_alias",
    }
)


def _canonical_map(
    raw_node_ids: list[str], mappings: list[dict[str, Any]]
) -> tuple[dict[str, str], list[str]]:
    targets: dict[str, list[str]] = {}
    for row in mappings:
        if not bool(row.get("active", 1)):
            continue
        if row.get("mapping_kind") not in IDENTITY_MAPPING_KINDS:
            continue
        source = str(row.get("source_node_id", ""))
        target = str(row.get("canonical_node_id", ""))
        if source and target and source != target:
            targets.setdefault(source, []).append(target)
    direct = {source: sorted(set(options))[0] for source, options in targets.items()}

    result: dict[str, str] = {}
    warnings: list[str] = []
    for raw_id in raw_node_ids:
        current = raw_id
        visited: set[str] = set()
        cycle = False
        while current in direct:
            if current in visited:
                cycle = True
                break
            visited.add(current)
            current = direct[current]
        if cycle:
            result[raw_id] = raw_id
            warnings.append(f"mapping_cycle:{raw_id}")
        else:
            result[raw_id] = current
    return result, sorted(set(warnings))


def build_resolved_graph(
    raw_nodes: list[dict[str, Any]],
    raw_edges: list[dict[str, Any]],
    *,
    mappings: list[dict[str, Any]],
    aliases: list[dict[str, Any]] | None = None,
    provisional_names: list[dict[str, Any]] | None = None,
    provisional_memberships: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a non-destructive resolved projection over immutable raw rows."""
    nodes_by_id = {str(node["id"]): dict(node) for node in raw_nodes}
    canonical_map, warnings = _canonical_map(sorted(nodes_by_id), list(mappings))

    active_provisional = {
        str(item["id"]): dict(item)
        for item in (provisional_names or [])
        if bool(item.get("active", 1))
    }
    canonical_members: dict[str, list[str]] = {}
    for raw_id in sorted(nodes_by_id):
        canonical_members.setdefault(canonical_map.get(raw_id, raw_id), []).append(raw_id)

    # Provisional ownership is a display-only layer.  A raw occurrence that has
    # entered a verified canonical component leaves the provisional display
    # group without changing or deleting its membership history.
    provisional_map: dict[str, str] = {}
    for item in provisional_memberships or []:
        raw_id = str(item.get("raw_node_id", ""))
        provisional_id = str(item.get("provisional_name_id", ""))
        canonical_root = canonical_map.get(raw_id, raw_id)
        if (
            bool(item.get("active", 1))
            and raw_id in nodes_by_id
            and provisional_id in active_provisional
            and canonical_root == raw_id
            and len(canonical_members.get(canonical_root, [])) == 1
        ):
            provisional_map[raw_id] = provisional_id

    display_map = {
        raw_id: provisional_map.get(raw_id, canonical_map.get(raw_id, raw_id))
        for raw_id in nodes_by_id
    }
    members_by_root: dict[str, list[str]] = {}
    for raw_id in sorted(nodes_by_id):
        members_by_root.setdefault(display_map[raw_id], []).append(raw_id)

    active_aliases = [item for item in (aliases or []) if bool(item.get("active", 1))]
    projected_nodes: list[dict[str, Any]] = []
    for root in sorted(members_by_root):
        members = members_by_root[root]
        base = dict(nodes_by_id.get(root) or nodes_by_id[members[0]])
        base["id"] = root
        base["rawNodeIds"] = list(members)
        if root in active_provisional:
            display_name = str(active_provisional[root].get("display_name", "") or "")
            if display_name:
                base["label"] = display_name
        for field in ("sect", "chapter"):
            if not base.get(field):
                base[field] = next(
                    (nodes_by_id[item].get(field) for item in members if nodes_by_id[item].get(field)),
                    "",
                )
        base["aliases"] = sorted(
            {
                str(alias.get("alias", ""))
                for alias in active_aliases
                if canonical_map.get(str(alias.get("canonical_node_id", "")), str(alias.get("canonical_node_id", "")))
                == root
                and alias.get("alias")
            }
        )
        if root in active_provisional:
            base["identityStatus"] = "provisional"
        elif len(members) > 1:
            base["identityStatus"] = "verified"
        else:
            base["identityStatus"] = "raw"
        projected_nodes.append(base)

    grouped: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
    for raw_edge in raw_edges:
        edge = dict(raw_edge)
        raw_source = str(edge.get("source", ""))
        raw_target = str(edge.get("target", ""))
        source = display_map.get(raw_source, canonical_map.get(raw_source, raw_source))
        target = display_map.get(raw_target, canonical_map.get(raw_target, raw_target))
        if source == target:
            continue
        if bool(edge.get("symmetric", False)) and target < source:
            source, target = target, source
        label = str(edge.get("label", ""))
        chapter = str(edge.get("chapter", "") or "")
        stage = str(edge.get("stage", "") or "")
        key = (source, target, label, chapter, stage)
        if key not in grouped:
            projected = dict(edge)
            projected.update(
                {
                    "id": "resolved_edge_"
                    + _stable_digest("resolved-edge-v1", *key)[:24],
                    "source": source,
                    "target": target,
                    "chapter": chapter,
                    "stage": stage,
                    "occurrence": 0,
                    "rawEdgeIds": [],
                }
            )
            grouped[key] = projected
        grouped[key]["occurrence"] += max(int(edge.get("occurrence", 1) or 1), 1)
        if edge.get("id") is not None:
            grouped[key]["rawEdgeIds"].append(str(edge["id"]))

    # Keep first-appearance order of raw edges: the graph "preview" scope and
    # the timeline both rely on edge order (early chapters first). Sorting the
    # merged keys destroyed the original chapter order and made preview show
    # arbitrary chapters (e.g. only chapter 2004 content).
    projected_edges = []
    for key in grouped:
        item = grouped[key]
        item["rawEdgeIds"] = sorted(set(item["rawEdgeIds"]))
        projected_edges.append(item)
    timeline = [dict(item) for item in projected_edges]
    return {
        "nodes": projected_nodes,
        "edges": projected_edges,
        "timeline": timeline,
        "canonicalNodeMap": canonical_map,
        "provisionalDisplayGroupMap": provisional_map,
        "resolutionWarnings": warnings,
    }


def _new_id(prefix: str, project_id: str, *parts: Any) -> str:
    return prefix + _stable_digest(
        prefix, project_id, uuid.uuid4().hex, *parts
    )[:24]


def _json_array(value: Any) -> list[Any]:
    if value in (None, ""):
        return []
    if isinstance(value, list):
        return value
    try:
        decoded = json.loads(value)
    except (TypeError, ValueError, json.JSONDecodeError):
        return []
    return decoded if isinstance(decoded, list) else []


def _active_identity_mappings(conn, project_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT source_node_id,canonical_node_id,mapping_kind,active
           FROM entity_canonical_mappings WHERE project_id=? AND active=1""",
        (project_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def _resolve_db_root(conn, project_id: str, node_id: str) -> str:
    direct = {
        str(row["source_node_id"]): str(row["canonical_node_id"])
        for row in _active_identity_mappings(conn, project_id)
        if row["mapping_kind"] in IDENTITY_MAPPING_KINDS
    }
    current = node_id
    visited: set[str] = set()
    while current in direct:
        if current in visited:
            raise HardConstraintViolation("active canonical mappings contain a cycle")
        visited.add(current)
        current = direct[current]
    return current


_NAME_KIND_RANK = {
    "proper_name": 0,
    "birth_name": 0,
    "former_name": 1,
    "childhood_name": 2,
    "courtesy_name": 2,
    "dao_name": 3,
    "dharma_name": 3,
    "nickname": 4,
}


def _root_rank(conn, project_id: str, node_id: str) -> tuple[int, int, int, str]:
    accepted_root = conn.execute(
        """SELECT COUNT(*) FROM entity_canonical_mappings
           WHERE project_id=? AND canonical_node_id=? AND active=1""",
        (project_id, node_id),
    ).fetchone()[0]
    row = conn.execute(
        """SELECT name_kind,
                  MIN(CASE WHEN anchored=1 THEN global_start ELSE NULL END) AS first_start
           FROM entity_node_observations
           WHERE project_id=? AND raw_node_id=?""",
        (project_id, node_id),
    ).fetchone()
    name_kind = row["name_kind"] if row else None
    first_start = row["first_start"] if row else None
    return (
        0 if accepted_root else 1,
        _NAME_KIND_RANK.get(name_kind, 9),
        int(first_start) if first_start is not None else 2**62,
        node_id,
    )


def choose_canonical_root(conn, project_id: str, left_id: str, right_id: str) -> str:
    """Choose a root independently of candidate/worker arrival direction."""
    left_root = _resolve_db_root(conn, project_id, left_id)
    right_root = _resolve_db_root(conn, project_id, right_id)
    if left_root == right_root:
        return left_root
    return min((left_root, right_root), key=lambda node_id: _root_rank(conn, project_id, node_id))


def _decision_state(conn, project_id: str, expected_version: int) -> dict[str, Any]:
    state = ensure_resolution_state(conn, project_id)
    if int(state["version"]) != int(expected_version):
        raise VersionConflict(
            f"expected resolution version {expected_version}, found {state['version']}"
        )
    if (
        state.get("scan_status") == "running"
        and state.get("lock_owner")
        and int(state.get("lock_expires_at") or 0) > int(time.time())
    ):
        raise ScanLocked("manual decisions wait for the active scan lease")
    return state


def _candidate_row(conn, project_id: str, candidate_id: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM entity_resolution_candidates WHERE project_id=? AND id=?",
        (project_id, candidate_id),
    ).fetchone()
    if row is None:
        raise KeyError(f"candidate {candidate_id!r} not found")
    return dict(row)


def _node_exists(conn, project_id: str, node_id: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM nodes WHERE project_id=? AND id=?", (project_id, node_id)
        ).fetchone()
        is not None
    )


def _active_cannot_link(conn, project_id: str, left: str, right: str) -> bool:
    left_root = _resolve_db_root(conn, project_id, left)
    right_root = _resolve_db_root(conn, project_id, right)
    for row in conn.execute(
        """SELECT left_node_id,right_node_id FROM entity_cannot_links
           WHERE project_id=? AND active=1""",
        (project_id,),
    ).fetchall():
        blocked_left = _resolve_db_root(conn, project_id, str(row[0]))
        blocked_right = _resolve_db_root(conn, project_id, str(row[1]))
        if {blocked_left, blocked_right} == {left_root, right_root}:
            return True
        if blocked_left == blocked_right and blocked_left in {left_root, right_root}:
            return True
    return False


def _components_have_raw_edge(conn, project_id: str, left: str, right: str) -> bool:
    left_root = _resolve_db_root(conn, project_id, left)
    right_root = _resolve_db_root(conn, project_id, right)
    for row in conn.execute(
        "SELECT source,target FROM edges WHERE project_id=?", (project_id,)
    ).fetchall():
        source_root = _resolve_db_root(conn, project_id, str(row[0] or ""))
        target_root = _resolve_db_root(conn, project_id, str(row[1] or ""))
        if {source_root, target_root} == {left_root, right_root}:
            return True
    return False


def _component_node_ids(conn, project_id: str, node_id: str) -> list[str]:
    root = _resolve_db_root(conn, project_id, node_id)
    return sorted(
        str(row[0])
        for row in conn.execute(
            "SELECT id FROM nodes WHERE project_id=?", (project_id,)
        ).fetchall()
        if _resolve_db_root(conn, project_id, str(row[0])) == root
    )


def _append_event(
    conn,
    project_id: str,
    *,
    candidate_id: str | None,
    action: str,
    before: Any,
    after: Any,
    actor: str,
    reason: str,
    expected_version: int,
    resulting_version: int,
) -> str:
    event_id = _new_id("resolution_event_", project_id, candidate_id, action)
    conn.execute(
        """INSERT INTO entity_resolution_events
           (id,project_id,candidate_id,action,before_json,after_json,actor,reason,
            expected_version,resulting_version,active,created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,1,?)""",
        (
            event_id,
            project_id,
            candidate_id,
            action,
            json.dumps(before, ensure_ascii=False, sort_keys=True),
            json.dumps(after, ensure_ascii=False, sort_keys=True),
            actor,
            reason,
            int(expected_version),
            int(resulting_version),
            _now_iso(),
        ),
    )
    return event_id


def _current_node_label(conn, project_id: str, node_id: str) -> str:
    row = conn.execute(
        "SELECT label FROM nodes WHERE project_id=? AND id=?", (project_id, node_id)
    ).fetchone()
    return str(row["label"] if row else "")


def decide_candidate(
    conn,
    project_id: str,
    candidate_id: str,
    *,
    action: str,
    expected_version: int,
    expected_candidate_version: int,
    register_alias: bool = False,
    alias_kind: str | None = None,
    override_blockers: bool = False,
    create_cannot_link: bool = False,
    reason: str = "",
    actor: str = "user",
    auto_reason: str | None = None,
    canonical_node_id: str | None = None,
) -> dict[str, Any]:
    if action not in {"accept", "reject", "reopen"}:
        raise ValueError("action must be accept, reject, or reopen")
    if auto_reason is not None and (
        action != "accept" or actor != "resolver" or auto_reason != "direct_identity"
    ):
        raise ValueError("auto_reason is reserved for resolver direct-identity acceptance")
    if auto_reason is not None and canonical_node_id is not None:
        raise ValueError("automatic acceptance cannot choose a caller-supplied canonical node")
    started = _begin_service_tx(conn, "entity_decide")
    try:
        decision_state = _decision_state(conn, project_id, expected_version)
        candidate = _candidate_row(conn, project_id, candidate_id)
        if int(candidate["version"]) != int(expected_candidate_version):
            raise CandidateVersionConflict("candidate version changed")
        if (
            int(candidate.get("scan_generation") or 0)
            != int(decision_state.get("generation") or 0)
            or int(candidate.get("text_revision") or 0)
            != int(decision_state.get("text_revision") or 0)
            or str(candidate.get("resolver_version") or "")
            != str(decision_state.get("resolver_version") or "")
        ):
            raise CandidateVersionConflict("candidate evidence snapshot is stale")
        before = dict(candidate)
        now = _now_iso()
        source = str(candidate["source_node_id"])
        target = str(candidate["target_node_id"])
        if not _node_exists(conn, project_id, source) or not _node_exists(
            conn, project_id, target
        ):
            raise HardConstraintViolation("candidate references a missing raw node")

        mapping_id = None
        alias_id = None
        if action == "accept":
            if candidate["status"] != "pending":
                raise DecisionStateConflict("only pending candidates can be accepted")
            if auto_reason and not bool(candidate.get("auto_eligible")):
                raise HardConstraintViolation("candidate is not eligible for automatic acceptance")
            hard = _json_array(candidate.get("hard_constraints_json"))
            if hard or _active_cannot_link(conn, project_id, source, target):
                raise HardConstraintViolation("candidate has a non-overridable constraint")
            blockers = _json_array(candidate.get("blockers_json"))
            if _components_have_raw_edge(conn, project_id, source, target):
                blockers = sorted(set([*blockers, "graph_edge_between_nodes"]))
            if blockers and not override_blockers:
                raise SoftBlockerRequiresOverride("candidate has AUTO-only blockers")

            source_root = _resolve_db_root(conn, project_id, source)
            target_root = _resolve_db_root(conn, project_id, target)
            if canonical_node_id is None:
                winner = choose_canonical_root(conn, project_id, source, target)
            else:
                if not _node_exists(conn, project_id, canonical_node_id):
                    raise HardConstraintViolation("selected canonical node does not exist")
                selected_root = _resolve_db_root(conn, project_id, canonical_node_id)
                if selected_root not in {source_root, target_root}:
                    raise HardConstraintViolation(
                        "selected canonical node is outside both candidate components"
                    )
                winner = selected_root
            loser = target_root if winner == source_root else source_root

            alias_surface = str(candidate.get("alias") or _current_node_label(conn, project_id, source))
            effective_alias_kind = alias_kind or candidate.get("alias_kind")
            if auto_reason:
                owner = conn.execute(
                    """SELECT canonical_node_id FROM entity_aliases
                       WHERE project_id=? AND alias_norm=? AND active=1""",
                    (project_id, normalize_alias(alias_surface)),
                ).fetchone()
                if owner and _resolve_db_root(
                    conn, project_id, str(owner["canonical_node_id"])
                ) != winner:
                    raise AliasConflict("active alias conflict blocks automatic acceptance")
            if register_alias:
                if effective_alias_kind not in REUSABLE_ALIAS_KINDS:
                    raise ValueError("register_alias requires an explicit reusable alias_kind")
                alias_norm = normalize_alias(alias_surface)
                owner = conn.execute(
                    """SELECT canonical_node_id FROM entity_aliases
                       WHERE project_id=? AND alias_norm=? AND active=1""",
                    (project_id, alias_norm),
                ).fetchone()
                if owner and _resolve_db_root(
                    conn, project_id, str(owner["canonical_node_id"])
                ) != winner:
                    raise AliasConflict("active alias belongs to another canonical identity")

            if loser != winner:
                if _resolve_db_root(conn, project_id, winner) == loser:
                    raise HardConstraintViolation("mapping would create a cycle")
                mapping_id = _new_id("entity_mapping_", project_id, candidate_id, loser, winner)
                conn.execute(
                    """INSERT INTO entity_canonical_mappings
                       (id,project_id,source_node_id,canonical_node_id,resolution_id,
                        mapping_kind,active,version,created_at)
                       VALUES (?,?,?,?,?,?,1,1,?)""",
                    (
                        mapping_id,
                        project_id,
                        loser,
                        winner,
                        candidate_id,
                        "explicit_identity_auto" if auto_reason else "manual_identity",
                        now,
                    ),
                )
            if register_alias:
                alias_norm = normalize_alias(alias_surface)
                owner = conn.execute(
                    """SELECT id FROM entity_aliases
                       WHERE project_id=? AND alias_norm=? AND active=1""",
                    (project_id, alias_norm),
                ).fetchone()
                if owner is None:
                    alias_id = _new_id("entity_alias_", project_id, alias_norm, winner)
                    conn.execute(
                        """INSERT INTO entity_aliases
                           (id,project_id,alias,alias_norm,canonical_node_id,alias_kind,
                            verified_by,source_resolution_id,active,version,created_at)
                           VALUES (?,?,?,?,?,?,?, ?,1,1,?)""",
                        (
                            alias_id,
                            project_id,
                            alias_surface,
                            alias_norm,
                            winner,
                            effective_alias_kind,
                            "direct_text" if auto_reason else "manual",
                            candidate_id,
                            now,
                        ),
                    )
            conn.execute(
                """UPDATE entity_resolution_candidates
                   SET status='accepted',version=version+1,updated_at=? WHERE id=?""",
                (now, candidate_id),
            )
        elif action == "reject":
            if candidate["status"] not in {"pending", "undone"}:
                raise DecisionStateConflict("candidate cannot be rejected from this state")
            conn.execute(
                """UPDATE entity_resolution_candidates
                   SET status='rejected',version=version+1,updated_at=? WHERE id=?""",
                (now, candidate_id),
            )
            if create_cannot_link:
                left, right = sorted((source, target))
                cannot_id = _new_id("cannot_link_", project_id, candidate_id, left, right)
                conn.execute(
                    """INSERT INTO entity_cannot_links
                       (id,project_id,left_node_id,right_node_id,reason,
                        source_resolution_id,active,version,created_at)
                       VALUES (?,?,?,?,?,?,1,1,?)""",
                    (cannot_id, project_id, left, right, reason, candidate_id, now),
                )
        else:
            if candidate["status"] != "rejected":
                raise DecisionStateConflict("only rejected candidates can be reopened")
            conn.execute(
                """UPDATE entity_cannot_links
                   SET active=0,version=version+1,deactivated_at=?
                   WHERE project_id=? AND source_resolution_id=? AND active=1""",
                (now, project_id, candidate_id),
            )
            conn.execute(
                """UPDATE entity_resolution_candidates
                   SET status='pending',version=version+1,new_strong_evidence=0,updated_at=?
                   WHERE id=?""",
                (now, candidate_id),
            )

        _bump_project_generation(conn, project_id, now=now)
        state = ensure_resolution_state(conn, project_id)
        updated_candidate = _candidate_row(conn, project_id, candidate_id)
        mapping_snapshot = None
        if mapping_id:
            row = conn.execute(
                "SELECT * FROM entity_canonical_mappings WHERE project_id=? AND id=?",
                (project_id, mapping_id),
            ).fetchone()
            mapping_snapshot = dict(row) if row else None
        alias_snapshot = None
        if alias_id:
            row = conn.execute(
                "SELECT * FROM entity_aliases WHERE project_id=? AND id=?",
                (project_id, alias_id),
            ).fetchone()
            alias_snapshot = dict(row) if row else None
        event_id = _append_event(
            conn,
            project_id,
            candidate_id=candidate_id,
            action="auto_accept" if auto_reason else action,
            before=before,
            after={
                "candidate": updated_candidate,
                "mapping_id": mapping_id,
                "alias_id": alias_id,
                "mapping": mapping_snapshot,
                "alias": alias_snapshot,
                "override_blockers": bool(override_blockers),
            },
            actor=actor,
            reason=reason,
            expected_version=expected_version,
            resulting_version=int(state["version"]),
        )
        _finish_service_tx(conn, "entity_decide", started, error=False)
    except Exception:
        _finish_service_tx(conn, "entity_decide", started, error=True)
        raise
    return {
        "candidate": updated_candidate,
        "event_id": event_id,
        "mapping_id": mapping_id,
        "alias_id": alias_id,
        "version": int(state["version"]),
        "project_generation": int(state["project_generation"]),
    }


def _insert_alias_candidate(
    conn,
    project_id: str,
    source_node_id: str,
    target_node_id: str,
    alias: str,
    alias_kind: str | None,
    *,
    status: str,
    blockers: list[str],
    hard_constraints: list[str],
    parent_resolution_id: str | None,
    state: dict[str, Any],
    text_revision: int,
) -> str:
    candidate_id = "entity_candidate_" + _stable_digest(
        "verified-alias-candidate-v1",
        project_id,
        source_node_id,
        target_node_id,
        int(text_revision),
    )[:24]
    now = _now_iso()
    conn.execute(
        """INSERT INTO entity_resolution_candidates
           (id,project_id,source_node_id,target_node_id,suggested_canonical_node_id,
            alias,alias_kind,score,status,version,scan_generation,auto_eligible,
            evidence_json,blockers_json,hard_constraints_json,reason_codes_json,
            text_revision,resolver_version,created_at,updated_at)
           VALUES (?,?,?,?,?,?,?,100,?,1,?,?, '[]',?,?,?,?, ?,?,?)""",
        (
            candidate_id,
            project_id,
            source_node_id,
            target_node_id,
            target_node_id,
            alias,
            alias_kind,
            status,
            int(state.get("generation") or 0),
            int(status == "accepted" and not blockers and not hard_constraints),
            json.dumps(blockers, ensure_ascii=False),
            json.dumps(hard_constraints, ensure_ascii=False),
            json.dumps(["verified_alias"], ensure_ascii=False),
            int(text_revision),
            str(state.get("resolver_version") or ""),
            now,
            now,
        ),
    )
    return candidate_id


def apply_verified_alias(
    conn,
    project_id: str,
    source_node_id: str,
    *,
    expected_version: int,
) -> dict[str, Any]:
    """Apply an exact verified alias only after all raw nodes/edges are durable."""
    started = _begin_service_tx(conn, "entity_alias_apply")
    try:
        decision_state = _decision_state(conn, project_id, expected_version)
        node = conn.execute(
            "SELECT label FROM nodes WHERE project_id=? AND id=?",
            (project_id, source_node_id),
        ).fetchone()
        if node is None:
            raise KeyError(source_node_id)
        alias_norm = normalize_alias(node["label"])
        alias = conn.execute(
            """SELECT * FROM entity_aliases
               WHERE project_id=? AND alias_norm=? AND active=1""",
            (project_id, alias_norm),
        ).fetchone()
        if alias is None:
            return_value = {"status": "unresolved", "reason": "no_verified_alias"}
            _finish_service_tx(conn, "entity_alias_apply", started, error=False)
            return return_value
        alias = dict(alias)
        authority = _load_authoritative_text(conn, project_id)
        observations = conn.execute(
            """SELECT * FROM entity_node_observations
               WHERE project_id=? AND raw_node_id=? AND surface_norm=? AND anchored=1
                 AND text_revision=?""",
            (project_id, source_node_id, alias_norm, int(authority["revision"])),
        ).fetchall()
        valid_observations = [
            row
            for row in observations
            if 0 <= int(row["global_start"]) < int(row["global_end"]) <= len(authority["text"])
            and authority["text"][int(row["global_start"]):int(row["global_end"])]
            == row["quote"]
            == row["surface"]
        ]
        blockers: list[str] = []
        hard_constraints: list[str] = []
        if len(valid_observations) != 1:
            blockers.append("unanchored_or_ambiguous_alias_occurrence")
        target = _resolve_db_root(conn, project_id, str(alias["canonical_node_id"]))

        existing_mapping = conn.execute(
            """SELECT * FROM entity_canonical_mappings
               WHERE project_id=? AND source_node_id=? AND active=1""",
            (project_id, source_node_id),
        ).fetchone()
        source_root = _resolve_db_root(conn, project_id, source_node_id)
        if source_root == target:
            existing_candidate = conn.execute(
                """SELECT * FROM entity_resolution_candidates
                   WHERE project_id=? AND source_node_id=? AND status='accepted'
                   ORDER BY updated_at DESC,id DESC LIMIT 1""",
                (project_id, source_node_id),
            ).fetchone()
            if existing_candidate is not None:
                existing_event = conn.execute(
                    """SELECT id FROM entity_resolution_events
                       WHERE project_id=? AND candidate_id=? AND action='auto_accept'
                       ORDER BY created_at DESC,id DESC LIMIT 1""",
                    (project_id, existing_candidate["id"]),
                ).fetchone()
                _finish_service_tx(conn, "entity_alias_apply", started, error=False)
                return {
                    "status": "accepted",
                    "candidate_id": existing_candidate["id"],
                    "mapping_id": existing_mapping["id"] if existing_mapping else None,
                    "event_id": existing_event["id"] if existing_event else None,
                    "version": int(decision_state["version"]),
                    "idempotent": True,
                }
            if existing_mapping is not None:
                existing_event = conn.execute(
                    """SELECT id FROM entity_resolution_events
                       WHERE project_id=? AND candidate_id=? AND active=1
                       ORDER BY created_at DESC,id DESC LIMIT 1""",
                    (project_id, existing_mapping["resolution_id"]),
                ).fetchone()
                _finish_service_tx(conn, "entity_alias_apply", started, error=False)
                return {
                    "status": "accepted",
                    "candidate_id": existing_mapping["resolution_id"],
                    "mapping_id": existing_mapping["id"],
                    "event_id": existing_event["id"] if existing_event else None,
                    "version": int(decision_state["version"]),
                    "idempotent": True,
                }
        elif existing_mapping is not None:
            hard_constraints.append("conflicting_active_mapping")

        if valid_observations:
            chunk_index = int(valid_observations[0]["chunk_index"])
            source_observation = valid_observations[0]
            clause_start, clause_end = _clause_bounds(
                authority["text"],
                int(source_observation["global_start"]),
                int(source_observation["global_end"]),
            )
            competing_same_surface = conn.execute(
                """SELECT COUNT(*) FROM entity_node_observations
                   WHERE project_id=? AND text_revision=? AND chunk_index=?
                     AND surface_norm=? AND anchored=1
                     AND global_start>=? AND global_end<=?""",
                (
                    project_id,
                    int(authority["revision"]),
                    chunk_index,
                    alias_norm,
                    clause_start,
                    clause_end,
                ),
            ).fetchone()[0]
            if int(competing_same_surface) != 1:
                blockers.append("competing_same_surface_occurrences")

            clause = authority["text"][clause_start:clause_end]
            for member_id in _component_node_ids(conn, project_id, target):
                target_label = _current_node_label(conn, project_id, member_id)
                if not target_label or target_label == str(node["label"]):
                    continue
                evidence = find_strict_identity_evidence(
                    authority["text"],
                    text_revision=int(authority["revision"]),
                    chunk_start=clause_start,
                    raw_chunk_text=clause,
                    left_name=str(node["label"]),
                    right_name=target_label,
                )
                if evidence and evidence.get("assertion_mode") == "different_from":
                    hard_constraints.append("validated_different_from")
                    break

            other_observations = conn.execute(
                """SELECT DISTINCT o.raw_node_id,o.surface,o.global_start,o.global_end
                   FROM entity_node_observations o
                   WHERE o.project_id=? AND o.text_revision=? AND o.chunk_index=?
                     AND o.anchored=1 AND o.raw_node_id<>?""",
                (
                    project_id,
                    int(authority["revision"]),
                    chunk_index,
                    source_node_id,
                ),
            ).fetchall()
            for other in other_observations:
                if not (
                    clause_start <= int(other["global_start"])
                    < int(other["global_end"])
                    <= clause_end
                ):
                    continue
                evidence = find_strict_identity_evidence(
                    authority["text"],
                    text_revision=int(authority["revision"]),
                    chunk_start=clause_start,
                    raw_chunk_text=clause,
                    left_name=str(node["label"]),
                    right_name=str(other["surface"]),
                )
                if (
                    evidence
                    and evidence.get("assertion_mode") == "identity"
                    and _resolve_db_root(conn, project_id, str(other["raw_node_id"])) != target
                ):
                    hard_constraints.append("competing_strong_identity")
                    break

        if _active_cannot_link(conn, project_id, source_node_id, target):
            hard_constraints.append("cannot_link")
        if _components_have_raw_edge(conn, project_id, source_node_id, target):
            blockers.append("graph_edge_between_nodes")
        blockers = sorted(set(blockers))
        hard_constraints = sorted(set(hard_constraints))
        status = "pending" if blockers or hard_constraints else "accepted"
        candidate_id = _insert_alias_candidate(
            conn,
            project_id,
            source_node_id,
            target,
            str(node["label"]),
            alias.get("alias_kind"),
            status=status,
            blockers=blockers,
            hard_constraints=hard_constraints,
            parent_resolution_id=alias.get("source_resolution_id"),
            state=decision_state,
            text_revision=int(authority["revision"]),
        )
        mapping_id = None
        if status == "accepted" and source_node_id != target:
            mapping_id = _new_id("entity_mapping_", project_id, candidate_id, source_node_id, target)
            conn.execute(
                """INSERT INTO entity_canonical_mappings
                   (id,project_id,source_node_id,canonical_node_id,resolution_id,
                    parent_resolution_id,mapping_kind,active,version,created_at)
                   VALUES (?,?,?,?,?,?, 'verified_alias_auto',1,1,?)""",
                (
                    mapping_id,
                    project_id,
                    source_node_id,
                    target,
                    candidate_id,
                    alias.get("source_resolution_id"),
                    _now_iso(),
                ),
            )
        if "validated_different_from" in hard_constraints and not _active_cannot_link(
            conn, project_id, source_node_id, target
        ):
            left, right = sorted((source_node_id, target))
            cannot_id = "cannot_link_" + _stable_digest(
                "validated-alias-different-v1", project_id, left, right, authority["revision"]
            )[:24]
            conn.execute(
                """INSERT OR IGNORE INTO entity_cannot_links
                   (id,project_id,left_node_id,right_node_id,reason,source_resolution_id,
                    active,version,created_at)
                   VALUES (?,?,?,?,?,?,1,1,?)""",
                (
                    cannot_id,
                    project_id,
                    left,
                    right,
                    "validated different_from in authoritative alias clause",
                    candidate_id,
                    _now_iso(),
                ),
            )
        now = _now_iso()
        _bump_project_generation(conn, project_id, now=now)
        state = ensure_resolution_state(conn, project_id)
        candidate_snapshot = _candidate_row(conn, project_id, candidate_id)
        mapping_snapshot = None
        if mapping_id:
            row = conn.execute(
                "SELECT * FROM entity_canonical_mappings WHERE project_id=? AND id=?",
                (project_id, mapping_id),
            ).fetchone()
            mapping_snapshot = dict(row) if row else None
        event_id = _append_event(
            conn,
            project_id,
            candidate_id=candidate_id,
            action="auto_accept" if status == "accepted" else "alias_pending",
            before={},
            after={
                "candidate": candidate_snapshot,
                "status": status,
                "mapping_id": mapping_id,
                "mapping": mapping_snapshot,
                "blockers": blockers,
                "hard_constraints": hard_constraints,
            },
            actor="resolver",
            reason="verified alias lookup after raw slice persistence",
            expected_version=expected_version,
            resulting_version=int(state["version"]),
        )
        _finish_service_tx(conn, "entity_alias_apply", started, error=False)
    except Exception:
        _finish_service_tx(conn, "entity_alias_apply", started, error=True)
        raise
    return {
        "status": status,
        "candidate_id": candidate_id,
        "mapping_id": mapping_id,
        "event_id": event_id,
        "version": int(state["version"]),
    }


def undo_resolution(
    conn,
    project_id: str,
    event_id: str,
    *,
    expected_version: int,
    reason: str = "",
    actor: str = "user",
) -> dict[str, Any]:
    started = _begin_service_tx(conn, "entity_undo")
    try:
        _decision_state(conn, project_id, expected_version)
        event_row = conn.execute(
            """SELECT * FROM entity_resolution_events
               WHERE project_id=? AND id=? AND active=1""",
            (project_id, event_id),
        ).fetchone()
        if event_row is None:
            raise DecisionStateConflict("decision event is missing or already undone")
        event = dict(event_row)
        candidate_id = event.get("candidate_id")
        now = _now_iso()
        candidate: dict[str, Any] | None = None
        updated: dict[str, Any] | None = None
        if event["action"] == "provisional_split":
            event_before = json.loads(event["before_json"] or "{}")
            event_after = json.loads(event["after_json"] or "{}")
            before_memberships = list(event_before.get("memberships") or [])
            after_by_id = {
                str(item.get("id", "")): item
                for item in (event_after.get("memberships") or [])
            }
            if not before_memberships:
                raise DecisionStateConflict("split event has no membership snapshot")
            ownership_before = dict(event_before.get("ownership") or {})
            ownership_after = dict(event_after.get("ownership") or {})
            if ownership_before:
                current_owner_row = conn.execute(
                    """SELECT * FROM entity_provisional_names
                       WHERE project_id=? AND id=?""",
                    (project_id, ownership_before.get("id")),
                ).fetchone()
                if current_owner_row is None:
                    raise VersionConflict("provisional ownership was removed after split")
                current_owner = dict(current_owner_row)
                if (
                    int(current_owner.get("active", 0))
                    != int(ownership_after.get("active", ownership_before.get("active", 0)))
                    or int(current_owner.get("version", 0))
                    != int(ownership_after.get("version", ownership_before.get("version", 0)))
                ):
                    raise VersionConflict("provisional ownership changed after split")
            restored_ids: list[str] = []
            for snapshot in before_memberships:
                membership_id = str(snapshot.get("id", ""))
                current_row = conn.execute(
                    """SELECT * FROM entity_provisional_memberships
                       WHERE project_id=? AND id=?""",
                    (project_id, membership_id),
                ).fetchone()
                expected_after = after_by_id.get(membership_id, {})
                if current_row is None:
                    raise VersionConflict("provisional membership was removed after split")
                current = dict(current_row)
                if (
                    int(current.get("active", 0)) != 0
                    or int(current.get("version", 0))
                    != int(expected_after.get("version", int(snapshot.get("version", 0)) + 1))
                ):
                    raise VersionConflict("provisional membership changed after split")
                competing = conn.execute(
                    """SELECT 1 FROM entity_provisional_memberships
                       WHERE project_id=? AND raw_node_id=? AND active=1 AND id<>?""",
                    (project_id, current["raw_node_id"], membership_id),
                ).fetchone()
                if competing is not None:
                    raise VersionConflict("raw occurrence joined another provisional group")
                restored_ids.append(membership_id)
            placeholders = ",".join("?" for _ in restored_ids)
            changed = conn.execute(
                f"""UPDATE entity_provisional_memberships
                    SET active=1,version=version+1,deactivated_at=NULL
                    WHERE project_id=? AND id IN ({placeholders}) AND active=0""",
                (project_id, *restored_ids),
            ).rowcount
            if changed != len(restored_ids):
                raise VersionConflict("provisional memberships changed during undo")
            if ownership_before and int(ownership_before.get("active", 0)) == 1 and int(
                ownership_after.get("active", 1)
            ) == 0:
                conflict = conn.execute(
                    """SELECT 1 FROM entity_provisional_names
                       WHERE project_id=? AND display_name_norm=? AND active=1 AND id<>?""",
                    (
                        project_id,
                        ownership_before.get("display_name_norm"),
                        ownership_before.get("id"),
                    ),
                ).fetchone()
                if conflict is not None:
                    raise VersionConflict("another active provisional ownership now exists")
                conn.execute(
                    """UPDATE entity_provisional_names
                       SET active=1,version=version+1,deactivated_at=NULL
                       WHERE project_id=? AND id=? AND active=0""",
                    (project_id, ownership_before.get("id")),
                )
            before = {"event": event, "memberships": event_after.get("memberships", [])}
            updated = None
        else:
            candidate = _candidate_row(conn, project_id, candidate_id)
            before = {"event": event, "candidate": candidate}
            event_after_snapshot = json.loads(event.get("after_json") or "{}")
            expected_candidate = event_after_snapshot.get("candidate")
            if expected_candidate and (
                candidate.get("status") != expected_candidate.get("status")
                or int(candidate.get("version") or 0)
                != int(expected_candidate.get("version") or 0)
            ):
                raise VersionConflict("candidate changed after the decision event")

        if event["action"] in {"accept", "auto_accept"}:
            if candidate is None or candidate.get("status") != "accepted":
                raise VersionConflict("accepted candidate changed after the decision event")
            event_after = json.loads(event["after_json"] or "{}")
            mapping_id = event_after.get("mapping_id")
            alias_id = event_after.get("alias_id")
            if mapping_id:
                mapping_row = conn.execute(
                    """SELECT * FROM entity_canonical_mappings
                       WHERE project_id=? AND id=? AND active=1
                         AND resolution_id=?""",
                    (project_id, mapping_id, candidate_id),
                ).fetchone()
                expected_mapping = event_after.get("mapping")
                if mapping_row is None or (
                    expected_mapping
                    and any(
                        mapping_row[field] != expected_mapping.get(field)
                        for field in (
                            "source_node_id",
                            "canonical_node_id",
                            "resolution_id",
                            "parent_resolution_id",
                            "mapping_kind",
                            "active",
                            "version",
                        )
                    )
                ):
                    raise VersionConflict("decision mapping changed after acceptance")
            if alias_id:
                alias_row = conn.execute(
                    """SELECT * FROM entity_aliases
                       WHERE project_id=? AND id=? AND active=1
                         AND source_resolution_id=?""",
                    (project_id, alias_id, candidate_id),
                ).fetchone()
                expected_alias = event_after.get("alias")
                if alias_row is None or (
                    expected_alias
                    and any(
                        alias_row[field] != expected_alias.get(field)
                        for field in (
                            "alias_norm",
                            "canonical_node_id",
                            "alias_kind",
                            "verified_by",
                            "source_resolution_id",
                            "active",
                            "version",
                        )
                    )
                ):
                    raise VersionConflict("decision alias changed after acceptance")
            derived = [
                row[0]
                for row in conn.execute(
                    """SELECT resolution_id FROM entity_canonical_mappings
                       WHERE project_id=? AND active=1
                         AND (resolution_id=? OR parent_resolution_id=?)""",
                    (project_id, candidate_id, candidate_id),
                ).fetchall()
            ]
            conn.execute(
                """UPDATE entity_canonical_mappings
                   SET active=0,version=version+1,deactivated_at=?
                   WHERE project_id=? AND active=1
                     AND (resolution_id=? OR parent_resolution_id=?)""",
                (now, project_id, candidate_id, candidate_id),
            )
            conn.execute(
                """UPDATE entity_aliases
                   SET active=0,version=version+1,deactivated_at=?
                   WHERE project_id=? AND source_resolution_id=? AND active=1""",
                (now, project_id, candidate_id),
            )
            affected_candidates = sorted(set([candidate_id, *derived]))
            placeholders = ",".join("?" for _ in affected_candidates)
            conn.execute(
                f"""UPDATE entity_resolution_candidates
                    SET status='undone',version=version+1,updated_at=?
                    WHERE project_id=? AND id IN ({placeholders})""",
                (now, project_id, *affected_candidates),
            )
        elif event["action"] == "reject":
            if candidate is None or candidate.get("status") != "rejected":
                raise VersionConflict("rejected candidate changed after the decision event")
            conn.execute(
                """UPDATE entity_cannot_links
                   SET active=0,version=version+1,deactivated_at=?
                   WHERE project_id=? AND source_resolution_id=? AND active=1""",
                (now, project_id, candidate_id),
            )
            conn.execute(
                """UPDATE entity_resolution_candidates
                   SET status='pending',version=version+1,updated_at=? WHERE id=?""",
                (now, candidate_id),
            )
        elif event["action"] == "provisional_split":
            pass
        else:
            raise DecisionStateConflict("this event type is not undoable")
        conn.execute(
            "UPDATE entity_resolution_events SET active=0 WHERE id=?", (event_id,)
        )
        _bump_project_generation(conn, project_id, now=now)
        state = ensure_resolution_state(conn, project_id)
        if candidate_id is not None:
            updated = _candidate_row(conn, project_id, candidate_id)
        undo_event_id = _append_event(
            conn,
            project_id,
            candidate_id=candidate_id,
            action="undo",
            before=before,
            after={"candidate": updated, "undone_event_id": event_id},
            actor=actor,
            reason=reason,
            expected_version=expected_version,
            resulting_version=int(state["version"]),
        )
        _finish_service_tx(conn, "entity_undo", started, error=False)
    except Exception:
        _finish_service_tx(conn, "entity_undo", started, error=True)
        raise
    return {
        "candidate": updated,
        "event_id": undo_event_id,
        "version": int(state["version"]),
        "project_generation": int(state["project_generation"]),
    }


def create_provisional_name(
    conn,
    project_id: str,
    display_name: str,
    raw_node_ids: list[str],
    *,
    expected_version: int,
    reason: str = "",
) -> dict[str, Any]:
    started = _begin_service_tx(conn, "entity_provisional_create")
    try:
        _decision_state(conn, project_id, expected_version)
        members = sorted(set(raw_node_ids))
        if not members or any(not _node_exists(conn, project_id, item) for item in members):
            raise ValueError("provisional group members must be existing raw nodes")
        now = _now_iso()
        provisional_id = _new_id("provisional_name_", project_id, display_name, *members)
        conn.execute(
            """INSERT INTO entity_provisional_names
               (id,project_id,display_name,display_name_norm,reason,active,version,created_at)
               VALUES (?,?,?,?,?,1,1,?)""",
            (
                provisional_id,
                project_id,
                display_name,
                normalize_alias(display_name),
                reason,
                now,
            ),
        )
        for raw_node_id in members:
            membership_id = _new_id(
                "provisional_member_", project_id, provisional_id, raw_node_id
            )
            conn.execute(
                """INSERT INTO entity_provisional_memberships
                   (id,project_id,provisional_name_id,raw_node_id,active,version,created_at)
                   VALUES (?,?,?,?,1,1,?)""",
                (membership_id, project_id, provisional_id, raw_node_id, now),
            )
        _bump_project_generation(conn, project_id, now=now)
        state = ensure_resolution_state(conn, project_id)
        event_id = _append_event(
            conn,
            project_id,
            candidate_id=None,
            action="provisional_group",
            before={},
            after={"provisional_name_id": provisional_id, "members": members},
            actor="resolver",
            reason=reason,
            expected_version=expected_version,
            resulting_version=int(state["version"]),
        )
        _finish_service_tx(conn, "entity_provisional_create", started, error=False)
    except Exception:
        _finish_service_tx(conn, "entity_provisional_create", started, error=True)
        raise
    return {
        "id": provisional_id,
        "event_id": event_id,
        "version": int(state["version"]),
        "project_generation": int(state["project_generation"]),
    }


def deactivate_provisional_memberships(
    conn,
    project_id: str,
    provisional_name_id: str,
    raw_node_ids: list[str],
    *,
    expected_version: int,
    reason: str = "",
    actor: str = "user",
) -> dict[str, Any]:
    """Atomically split one or more raw occurrences from a display-only group."""
    started = _begin_service_tx(conn, "entity_provisional_split")
    try:
        _decision_state(conn, project_id, expected_version)
        members = sorted({str(item) for item in raw_node_ids if str(item)})
        if not members:
            raise ValueError("source_node_ids must contain at least one raw node")
        placeholders = ",".join("?" for _ in members)
        rows = [
            dict(row)
            for row in conn.execute(
                f"""SELECT id,provisional_name_id,raw_node_id,active,version,deactivated_at
                    FROM entity_provisional_memberships
                    WHERE project_id=? AND provisional_name_id=?
                      AND raw_node_id IN ({placeholders}) AND active=1
                    ORDER BY raw_node_id""",
                (project_id, provisional_name_id, *members),
            ).fetchall()
        ]
        if len(rows) != len(members) or [row["raw_node_id"] for row in rows] != members:
            raise DecisionStateConflict("one or more active provisional memberships were not found")
        ownership_row = conn.execute(
            """SELECT id,display_name,display_name_norm,active,version,deactivated_at
               FROM entity_provisional_names
               WHERE project_id=? AND id=?""",
            (project_id, provisional_name_id),
        ).fetchone()
        if ownership_row is None or not bool(ownership_row["active"]):
            raise DecisionStateConflict("active provisional ownership not found")
        ownership_before = dict(ownership_row)
        now = _now_iso()
        changed = conn.execute(
            f"""UPDATE entity_provisional_memberships
               SET active=0,version=version+1,deactivated_at=?
               WHERE project_id=? AND provisional_name_id=?
                 AND raw_node_id IN ({placeholders}) AND active=1""",
            (now, project_id, provisional_name_id, *members),
        ).rowcount
        if changed != len(members):
            raise DecisionStateConflict("provisional membership batch changed concurrently")
        after_memberships = [
            {
                **row,
                "active": 0,
                "version": int(row["version"]) + 1,
                "deactivated_at": now,
            }
            for row in rows
        ]
        remaining_active = conn.execute(
            """SELECT COUNT(*) FROM entity_provisional_memberships
               WHERE project_id=? AND provisional_name_id=? AND active=1""",
            (project_id, provisional_name_id),
        ).fetchone()[0]
        ownership_after = dict(ownership_before)
        if int(remaining_active) == 0:
            changed_owner = conn.execute(
                """UPDATE entity_provisional_names
                   SET active=0,version=version+1,deactivated_at=?
                   WHERE project_id=? AND id=? AND active=1""",
                (now, project_id, provisional_name_id),
            ).rowcount
            if changed_owner != 1:
                raise DecisionStateConflict("provisional ownership changed concurrently")
            ownership_after.update(
                {
                    "active": 0,
                    "version": int(ownership_before["version"]) + 1,
                    "deactivated_at": now,
                }
            )
        _bump_project_generation(conn, project_id, now=now)
        state = ensure_resolution_state(conn, project_id)
        event_id = _append_event(
            conn,
            project_id,
            candidate_id=None,
            action="provisional_split",
            before={
                "provisional_name_id": provisional_name_id,
                "memberships": rows,
                "ownership": ownership_before,
            },
            after={
                "provisional_name_id": provisional_name_id,
                "memberships": after_memberships,
                "ownership": ownership_after,
            },
            actor=actor,
            reason=reason,
            expected_version=expected_version,
            resulting_version=int(state["version"]),
        )
        _finish_service_tx(conn, "entity_provisional_split", started, error=False)
    except Exception:
        _finish_service_tx(conn, "entity_provisional_split", started, error=True)
        raise
    return {
        "event_id": event_id,
        "source_node_ids": members,
        "version": int(state["version"]),
        "project_generation": int(state["project_generation"]),
    }


def deactivate_provisional_membership(
    conn,
    project_id: str,
    provisional_name_id: str,
    raw_node_id: str,
    *,
    expected_version: int,
    reason: str = "",
    actor: str = "user",
) -> dict[str, Any]:
    """Compatibility wrapper for callers that split a single occurrence."""
    return deactivate_provisional_memberships(
        conn,
        project_id,
        provisional_name_id,
        [raw_node_id],
        expected_version=expected_version,
        reason=reason,
        actor=actor,
    )


def _clause_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    delimiters = "。！？；\n"
    clause_start = 0
    for index in range(max(int(start), 0) - 1, -1, -1):
        if text[index] in delimiters:
            clause_start = index + 1
            break
    clause_end = len(text)
    for index in range(max(int(end), 0), len(text)):
        if text[index] in delimiters:
            clause_end = index + 1
            break
    return clause_start, clause_end


def _matching_context_description(
    project_text: str, left: dict[str, Any], right: dict[str, Any]
) -> bool:
    """Conservative soft context overlap; it never grants AUTO eligibility."""

    def grams(item: dict[str, Any]) -> set[str]:
        starts = list(item.get("positions") or [])
        result: set[str] = set()
        for start, end in starts[:8]:
            context = project_text[max(0, start - 32) : min(len(project_text), end + 32)]
            for removable in (
                str(item.get("surface", "") or ""),
                str(item.get("sect", "") or ""),
            ):
                if removable:
                    context = context.replace(removable, "")
            for token in re.findall(r"[\w\u3400-\u9fff]+", context, flags=re.UNICODE):
                for offset in range(max(len(token) - 3, 0)):
                    gram = token[offset : offset + 4]
                    # Long filler runs are narrative distance, not descriptions.
                    if len(gram) == 4 and len(set(gram)) >= 2:
                        result.add(gram)
        return result

    return bool(grams(left) & grams(right))


def _minimum_position_distance(
    left_positions: list[tuple[int, int]], right_positions: list[tuple[int, int]]
) -> int:
    """Find the closest occurrence starts without a positions Cartesian product."""
    left_starts = sorted(int(start) for start, _ in left_positions)
    right_starts = sorted(int(start) for start, _ in right_positions)
    if not left_starts or not right_starts:
        return MAX_NARRATIVE_DISTANCE + 1
    left_index = right_index = 0
    best = abs(left_starts[0] - right_starts[0])
    while left_index < len(left_starts) and right_index < len(right_starts):
        left_start = left_starts[left_index]
        right_start = right_starts[right_index]
        best = min(best, abs(left_start - right_start))
        if left_start < right_start:
            left_index += 1
        else:
            right_index += 1
    return best


def _scan_observations(conn, project_id: str, text_revision: int) -> dict[str, dict[str, Any]]:
    mapped_sources = {
        str(row[0])
        for row in conn.execute(
            """SELECT source_node_id FROM entity_canonical_mappings
               WHERE project_id=? AND active=1 AND mapping_kind IN
               ('manual_identity','explicit_identity_auto','verified_alias_auto',
                'node_only','reusable_alias')""",
            (project_id,),
        ).fetchall()
    }
    result: dict[str, dict[str, Any]] = {}
    rows = conn.execute(
        """SELECT o.*,n.label AS node_label
           FROM entity_node_observations o
           JOIN nodes n ON n.project_id=o.project_id AND n.id=o.raw_node_id
           WHERE o.project_id=? AND o.text_revision=? AND o.anchored=1
             AND o.global_start>=0 AND o.global_end>o.global_start
           ORDER BY o.global_start,o.global_end,o.raw_node_id""",
        (project_id, int(text_revision)),
    ).fetchall()
    for source in rows:
        row = dict(source)
        raw_id = str(row["raw_node_id"])
        if raw_id in mapped_sources:
            continue
        item = result.setdefault(
            raw_id,
            {
                "raw_node_id": raw_id,
                "surface": str(row.get("surface") or row.get("node_label") or ""),
                "surface_norm": str(row.get("surface_norm") or ""),
                "sect": str(row.get("sect") or ""),
                "name_kind": row.get("name_kind"),
                "positions": [],
            },
        )
        item["positions"].append((int(row["global_start"]), int(row["global_end"])))
        if item.get("name_kind") is None and row.get("name_kind") is not None:
            item["name_kind"] = row.get("name_kind")
        if not item.get("sect") and row.get("sect"):
            item["sect"] = str(row["sect"])
    return result


def _scan_adjacency(conn, project_id: str) -> dict[str, set[str]]:
    adjacency: dict[str, set[str]] = {}
    for row in conn.execute(
        "SELECT source,target FROM edges WHERE project_id=?", (project_id,)
    ).fetchall():
        source, target = str(row[0] or ""), str(row[1] or "")
        if not source or not target or source == target:
            continue
        adjacency.setdefault(source, set()).add(target)
        adjacency.setdefault(target, set()).add(source)
    return adjacency


def _sync_scan_provisional_groups(
    conn,
    project_id: str,
    observations: dict[str, dict[str, Any]],
    *,
    now: str,
    project_text: str,
) -> dict[str, Any]:
    groups: dict[str, list[str]] = {}
    for raw_id, item in observations.items():
        if item.get("surface_norm"):
            groups.setdefault(str(item["surface_norm"]), []).append(raw_id)
    names_created = 0
    memberships_created = 0
    memberships_invalidated = 0
    audits: list[dict[str, Any]] = []
    for surface_norm in sorted(groups):
        group_names_before = names_created
        group_memberships_before = memberships_created
        members = sorted(set(groups[surface_norm]))
        if len(members) < 2:
            continue
        # Two literal same-name participants in one clause are not a safe display
        # aggregation.  Neither are pairs already declared different.
        existing = conn.execute(
            """SELECT * FROM entity_provisional_names
               WHERE project_id=? AND display_name_norm=? AND active=1""",
            (project_id, surface_norm),
        ).fetchone()
        clause_members: dict[tuple[int, int], set[str]] = {}
        for raw_id in members:
            for start, end in observations[raw_id]["positions"]:
                clause_members.setdefault(_clause_bounds(project_text, start, end), set()).add(raw_id)
        same_clause_competition = any(len(items) > 1 for items in clause_members.values())
        member_roots = {
            _resolve_db_root(conn, project_id, raw_id) for raw_id in members
        }
        cannot_conflict = False
        for cannot in conn.execute(
            """SELECT left_node_id,right_node_id FROM entity_cannot_links
               WHERE project_id=? AND active=1""",
            (project_id,),
        ).fetchall():
            left_root = _resolve_db_root(conn, project_id, str(cannot[0]))
            right_root = _resolve_db_root(conn, project_id, str(cannot[1]))
            if left_root in member_roots and right_root in member_roots:
                cannot_conflict = True
                break
        unsafe = same_clause_competition or cannot_conflict
        if unsafe:
            if existing is None:
                continue
            provisional_id = str(existing["id"])
            before_members = [
                dict(row)
                for row in conn.execute(
                    """SELECT * FROM entity_provisional_memberships
                       WHERE project_id=? AND provisional_name_id=? AND active=1
                       ORDER BY raw_node_id""",
                    (project_id, provisional_id),
                ).fetchall()
            ]
            if not before_members:
                continue
            conn.execute(
                """UPDATE entity_provisional_memberships
                   SET active=0,version=version+1,deactivated_at=?
                   WHERE project_id=? AND provisional_name_id=? AND active=1""",
                (now, project_id, provisional_id),
            )
            conn.execute(
                """UPDATE entity_provisional_names
                   SET active=0,version=version+1,deactivated_at=?
                   WHERE project_id=? AND id=? AND active=1""",
                (now, project_id, provisional_id),
            )
            memberships_invalidated += len(before_members)
            after_members = [
                {**row, "active": 0, "version": int(row["version"]) + 1, "deactivated_at": now}
                for row in before_members
            ]
            audits.append(
                {
                    "action": "provisional_invalidate",
                    "before": {"ownership": dict(existing), "members": before_members},
                    "after": {
                        "ownership": {
                            **dict(existing),
                            "active": 0,
                            "version": int(existing["version"]) + 1,
                            "deactivated_at": now,
                        },
                        "members": after_members,
                        "reason": "cannot_link" if cannot_conflict else "same_clause_competition",
                    },
                }
            )
            continue

        before_owner = dict(existing) if existing is not None else None
        before_members = []
        if existing is not None:
            before_members = [
                dict(row)
                for row in conn.execute(
                    """SELECT * FROM entity_provisional_memberships
                       WHERE project_id=? AND provisional_name_id=? AND active=1
                       ORDER BY raw_node_id""",
                    (project_id, str(existing["id"])),
                ).fetchall()
            ]
        if existing is None:
            inactive = conn.execute(
                """SELECT id FROM entity_provisional_names
                   WHERE project_id=? AND display_name_norm=? LIMIT 1""",
                (project_id, surface_norm),
            ).fetchone()
            if inactive is not None:
                # A manually deactivated ownership is never silently resurrected.
                continue
            provisional_id = "provisional_name_" + _stable_digest(
                "scan-provisional-v1", project_id, surface_norm
            )[:24]
            display_name = str(observations[members[0]]["surface"])
            cur = conn.execute(
                """INSERT OR IGNORE INTO entity_provisional_names
                   (id,project_id,display_name,display_name_norm,reason,active,version,created_at)
                   VALUES (?,?,?,?,'same_literal_surface',1,1,?)""",
                (provisional_id, project_id, display_name, surface_norm, now),
            )
            names_created += max(int(cur.rowcount), 0)
        else:
            provisional_id = str(existing["id"])
        for raw_id in members:
            membership_id = "provisional_member_" + _stable_digest(
                "scan-provisional-member-v1", project_id, provisional_id, raw_id
            )[:24]
            try:
                cur = conn.execute(
                    """INSERT OR IGNORE INTO entity_provisional_memberships
                       (id,project_id,provisional_name_id,raw_node_id,active,version,created_at)
                       VALUES (?,?,?,?,1,1,?)""",
                    (membership_id, project_id, provisional_id, raw_id, now),
                )
            except sqlite3.IntegrityError:
                # Existing ownership wins; a scanner never moves membership.
                continue
            memberships_created += max(int(cur.rowcount), 0)
        if (
            names_created != group_names_before
            or memberships_created != group_memberships_before
        ):
            after_owner_row = conn.execute(
                "SELECT * FROM entity_provisional_names WHERE project_id=? AND id=?",
                (project_id, provisional_id),
            ).fetchone()
            after_members = [
                dict(row)
                for row in conn.execute(
                    """SELECT * FROM entity_provisional_memberships
                       WHERE project_id=? AND provisional_name_id=? AND active=1
                       ORDER BY raw_node_id""",
                    (project_id, provisional_id),
                ).fetchall()
            ]
            if before_owner != dict(after_owner_row) or before_members != after_members:
                audits.append(
                    {
                        "action": "scan_provisional_sync",
                        "before": {"ownership": before_owner, "members": before_members},
                        "after": {"ownership": dict(after_owner_row), "members": after_members},
                    }
                )
    return {
        "names_created": names_created,
        "memberships_created": memberships_created,
        "memberships_invalidated": memberships_invalidated,
        "audits": audits,
    }


def _candidate_payloads(
    conn,
    project_id: str,
    authority: dict[str, Any],
    observations: dict[str, dict[str, Any]],
    *,
    heartbeat=None,
) -> list[dict[str, Any]]:
    project_text = str(authority["text"])
    revision = int(authority["revision"])
    adjacency = _scan_adjacency(conn, project_id)
    raw_ids = sorted(observations)
    strong_by_pair: dict[tuple[str, str], dict[str, Any]] = {}

    # Strong evidence is discovered outside all soft caps, but only among raw
    # occurrences sharing an authoritative clause.  This avoids an O(N²) scan
    # over every character occurrence in a long project.
    clause_occurrences: dict[tuple[int, int], list[tuple[int, int, str]]] = {}
    for raw_id in raw_ids:
        for start, end in observations[raw_id]["positions"]:
            clause_occurrences.setdefault(_clause_bounds(project_text, start, end), []).append(
                (int(start), int(end), raw_id)
            )
    work_units = 0
    for (clause_start, clause_end), occurrences in sorted(clause_occurrences.items()):
        ordered = sorted(set(occurrences))
        checked_clause_pairs: set[tuple[str, str]] = set()
        for index, (left_start, left_end, left_id) in enumerate(ordered):
            for right_start, _right_end, right_id in ordered[index + 1 :]:
                if right_start - left_end > MAX_IDENTITY_NAME_DISTANCE:
                    break
                work_units += 1
                if heartbeat and work_units % 500 == 0:
                    heartbeat()
                if left_id == right_id:
                    continue
                pair = tuple(sorted((left_id, right_id)))
                if pair in strong_by_pair or pair in checked_clause_pairs:
                    continue
                checked_clause_pairs.add(pair)
                between = project_text[left_end:right_start]
                if not any(marker in between for marker in IDENTITY_CONNECTORS):
                    continue
                left = observations[left_id]
                right = observations[right_id]
                if left["surface"] == right["surface"]:
                    continue
                clause = project_text[clause_start:clause_end]
                evidence = find_strict_identity_evidence(
                    project_text,
                    text_revision=revision,
                    chunk_start=clause_start,
                    raw_chunk_text=clause,
                    left_name=str(left["surface"]),
                    right_name=str(right["surface"]),
                )
                if evidence is not None:
                    strong_by_pair[pair] = evidence

    # Soft recall is based on low-degree common neighbors.  Same sect never
    # creates a block by itself.
    observed_ids = set(raw_ids)
    bounded_soft: list[tuple[str, str]] = []
    seen_soft: set[tuple[str, str]] = set()
    pair_counts = {raw_id: 0 for raw_id in raw_ids}
    for neighbor in sorted(adjacency):
        if len(adjacency[neighbor]) > RARE_NEIGHBOR_MAX_DEGREE:
            continue
        members = sorted(adjacency[neighbor] & observed_ids)
        for index, left_id in enumerate(members):
            for right_id in members[index + 1 :]:
                work_units += 1
                if heartbeat and work_units % 500 == 0:
                    heartbeat()
                pair = (left_id, right_id)
                if pair in seen_soft:
                    continue
                if (
                    pair_counts[left_id] >= SOFT_PAIR_CAP
                    or pair_counts[right_id] >= SOFT_PAIR_CAP
                ):
                    continue
                seen_soft.add(pair)
                pair_counts[left_id] += 1
                pair_counts[right_id] += 1
                bounded_soft.append(pair)

    records: list[dict[str, Any]] = []
    all_pairs = sorted(set(bounded_soft) | set(strong_by_pair))
    for left_id, right_id in all_pairs:
        if _resolve_db_root(conn, project_id, left_id) == _resolve_db_root(
            conn, project_id, right_id
        ):
            continue
        left, right = observations[left_id], observations[right_id]
        evidence = strong_by_pair.get((left_id, right_id))
        rare_common = {
            neighbor: len(adjacency.get(neighbor, set()))
            for neighbor in sorted(adjacency.get(left_id, set()) & adjacency.get(right_id, set()))
            if len(adjacency.get(neighbor, set())) <= RARE_NEIGHBOR_MAX_DEGREE
        }
        distance = _minimum_position_distance(left["positions"], right["positions"])
        soft = score_soft_candidate(
            narrative_distance=distance,
            common_neighbor_degrees=rare_common,
            same_sect=bool(left.get("sect")) and left.get("sect") == right.get("sect"),
            matching_description=_matching_context_description(project_text, left, right),
        )
        assertion_mode = str(evidence.get("assertion_mode")) if evidence else ""
        strong = evidence is not None
        score = 100 if strong else int(soft["score"])
        reason_codes = list(soft["reason_codes"])
        if evidence:
            reason_codes.insert(0, str(evidence["pattern_id"]))
        if not strong and score < 40:
            continue
        winner = choose_canonical_root(conn, project_id, left_id, right_id)
        source = right_id if winner == left_id else left_id
        target = winner
        blockers = list(evidence.get("blockers") or []) if evidence else []
        if right_id in adjacency.get(left_id, set()):
            blockers.append("graph_edge_between_nodes")
        hard_constraints: list[str] = []
        if _active_cannot_link(conn, project_id, left_id, right_id):
            hard_constraints.append("cannot_link")
        if assertion_mode == "different_from":
            hard_constraints.append("validated_different_from")
        alias_kind = None
        if evidence and str(observations[source]["surface"]) == str(evidence.get("right_name")):
            alias_kind = evidence.get("alias_kind")
        alias_owner = conn.execute(
            """SELECT canonical_node_id FROM entity_aliases
               WHERE project_id=? AND alias_norm=? AND active=1""",
            (project_id, normalize_alias(str(observations[source]["surface"]))),
        ).fetchone()
        if alias_owner and _resolve_db_root(
            conn, project_id, str(alias_owner["canonical_node_id"])
        ) != _resolve_db_root(conn, project_id, target):
            blockers.append("alias_conflict")
            reason_codes.append("alias_conflict")
        blockers = sorted(set(blockers))
        hard_constraints = sorted(set(hard_constraints))
        record_id = "resolution_candidate_" + _stable_digest(
            "candidate-pair-v1", project_id, *sorted((left_id, right_id))
        )[:24]
        records.append(
            {
                "id": record_id,
                "source_node_id": source,
                "target_node_id": target,
                "suggested_canonical_node_id": target,
                "alias": str(observations[source]["surface"]),
                "alias_kind": alias_kind,
                "score": score,
                "auto_eligible": bool(
                    evidence
                    and assertion_mode == "identity"
                    and evidence.get("auto_eligible")
                    and not blockers
                    and not hard_constraints
                ),
                "evidence": [evidence] if evidence else [],
                "blockers": sorted(set(blockers)),
                "hard_constraints": sorted(set(hard_constraints)),
                "reason_codes": reason_codes,
                "strong": strong,
            }
        )

    strong_records = [record for record in records if record["strong"]]
    soft_records = sorted(
        (record for record in records if not record["strong"]),
        key=lambda record: (-int(record["score"]), str(record["id"])),
    )
    selected_soft: list[dict[str, Any]] = []
    result_counts = {raw_id: 0 for raw_id in raw_ids}
    for record in soft_records:
        source, target = record["source_node_id"], record["target_node_id"]
        if (
            result_counts.get(source, 0) >= SOFT_RESULT_LIMIT
            or result_counts.get(target, 0) >= SOFT_RESULT_LIMIT
        ):
            continue
        result_counts[source] = result_counts.get(source, 0) + 1
        result_counts[target] = result_counts.get(target, 0) + 1
        selected_soft.append(record)
    return sorted(strong_records + selected_soft, key=lambda record: str(record["id"]))


def _upsert_scan_candidates(
    conn,
    project_id: str,
    generation: int,
    records: list[dict[str, Any]],
    *,
    now: str,
) -> dict[str, Any]:
    scan_state = ensure_resolution_state(conn, project_id)
    text_revision = int(scan_state.get("text_revision") or 0)
    resolver_version = str(scan_state.get("resolver_version") or "")
    inserted = 0
    updated = 0
    auto_candidate_ids: list[str] = []
    for record in records:
        evidence_json = json.dumps(record["evidence"], ensure_ascii=False, sort_keys=True)
        blockers_json = json.dumps(record["blockers"], ensure_ascii=False, sort_keys=True)
        hard_json = json.dumps(record["hard_constraints"], ensure_ascii=False, sort_keys=True)
        reasons_json = json.dumps(record["reason_codes"], ensure_ascii=False, sort_keys=True)
        existing_row = conn.execute(
            "SELECT * FROM entity_resolution_candidates WHERE project_id=? AND id=?",
            (project_id, record["id"]),
        ).fetchone()
        if existing_row is None:
            conn.execute(
                """INSERT INTO entity_resolution_candidates
                   (id,project_id,source_node_id,target_node_id,suggested_canonical_node_id,
                    alias,alias_kind,score,status,version,scan_generation,auto_eligible,
                    new_strong_evidence,evidence_json,blockers_json,hard_constraints_json,
                    reason_codes_json,text_revision,resolver_version,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?, 'pending',1,?,?,0,?,?,?,?,?,?,?,?)""",
                (
                    record["id"],
                    project_id,
                    record["source_node_id"],
                    record["target_node_id"],
                    record["suggested_canonical_node_id"],
                    record["alias"],
                    record["alias_kind"],
                    int(record["score"]),
                    int(generation),
                    int(bool(record["auto_eligible"])),
                    evidence_json,
                    blockers_json,
                    hard_json,
                    reasons_json,
                    text_revision,
                    resolver_version,
                    now,
                    now,
                ),
            )
            inserted += 1
        else:
            existing = dict(existing_row)
            content_changed = any(
                existing.get(column) != value
                for column, value in (
                    ("source_node_id", record["source_node_id"]),
                    ("target_node_id", record["target_node_id"]),
                    ("suggested_canonical_node_id", record["suggested_canonical_node_id"]),
                    ("alias", record["alias"]),
                    ("alias_kind", record["alias_kind"]),
                    ("score", int(record["score"])),
                    ("auto_eligible", int(bool(record["auto_eligible"]))),
                    ("evidence_json", evidence_json),
                    ("blockers_json", blockers_json),
                    ("hard_constraints_json", hard_json),
                    ("reason_codes_json", reasons_json),
                )
            )
            snapshot_changed = any(
                existing.get(column) != value
                for column, value in (
                    ("scan_generation", int(generation)),
                    ("text_revision", text_revision),
                    ("resolver_version", resolver_version),
                )
            )
            changed_evidence = content_changed or snapshot_changed
            new_strong = int(
                existing.get("status") == "rejected"
                and bool(record["strong"])
                and content_changed
            )
            if existing.get("status") == "pending":
                conn.execute(
                    """UPDATE entity_resolution_candidates
                       SET source_node_id=?,target_node_id=?,suggested_canonical_node_id=?,
                           alias=?,alias_kind=?,score=?,scan_generation=?,auto_eligible=?,
                           evidence_json=?,blockers_json=?,hard_constraints_json=?,
                           reason_codes_json=?,text_revision=?,resolver_version=?,
                           version=version+?,updated_at=?
                       WHERE project_id=? AND id=?""",
                    (
                        record["source_node_id"],
                        record["target_node_id"],
                        record["suggested_canonical_node_id"],
                        record["alias"],
                        record["alias_kind"],
                        int(record["score"]),
                        int(generation),
                        int(bool(record["auto_eligible"])),
                        evidence_json,
                        blockers_json,
                        hard_json,
                        reasons_json,
                        text_revision,
                        resolver_version,
                        int(changed_evidence),
                        now,
                        project_id,
                        record["id"],
                    ),
                )
                updated += 1
            else:
                conn.execute(
                    """UPDATE entity_resolution_candidates
                       SET scan_generation=?,new_strong_evidence=MAX(new_strong_evidence,?),
                            text_revision=?,resolver_version=?,version=version+?,updated_at=?
                        WHERE project_id=? AND id=?""",
                    (
                        int(generation),
                        new_strong,
                        text_revision,
                        resolver_version,
                        int(bool(snapshot_changed or new_strong)),
                        now,
                        project_id,
                        record["id"],
                    ),
                )
        if record["auto_eligible"]:
            auto_candidate_ids.append(str(record["id"]))
        for evidence in record["evidence"]:
            evidence_id = "resolution_evidence_" + _stable_digest(
                "evidence-v1",
                project_id,
                evidence["text_revision"],
                evidence["global_start"],
                evidence["global_end"],
                evidence["pattern_id"],
            )[:24]
            conn.execute(
                """INSERT OR IGNORE INTO entity_resolution_evidence
                   (id,project_id,text_revision,chunk_index,global_start,global_end,
                    quote,quote_hash,pattern_id,assertion_mode,blockers_json,created_at)
                   VALUES (?,?,?,-1,?,?,?,?,?,?,?,?)""",
                (
                    evidence_id,
                    project_id,
                    int(evidence["text_revision"]),
                    int(evidence["global_start"]),
                    int(evidence["global_end"]),
                    str(evidence["quote"]),
                    str(evidence["quote_hash"]),
                    str(evidence["pattern_id"]),
                    str(evidence["assertion_mode"]),
                    json.dumps(evidence.get("blockers") or [], ensure_ascii=False),
                    now,
                ),
            )
    return {
        "inserted": inserted,
        "updated": updated,
        "auto_candidate_ids": sorted(set(auto_candidate_ids)),
    }


def scan_project(
    conn_factory,
    project_id: str,
    *,
    owner_token: str | None = None,
    resolver_version: str = "entity-resolution-v1",
    lease_seconds: int = 60,
) -> dict[str, Any]:
    """Run the deterministic, no-LLM candidate scanner under a project lease."""
    conn = conn_factory()
    conn.row_factory = sqlite3.Row
    scan: dict[str, Any] | None = None
    backfill: dict[str, Any] | None = None
    authority: dict[str, Any] | None = None
    try:
        init_schema(conn)
        authority = _load_authoritative_text(conn, project_id)
        backfill = backfill_legacy_mentions(conn, project_id, _authority=authority)
        state = get_resolution_state(conn, project_id)
        owner = owner_token or (
            "scan_owner_" + _stable_digest("scan-owner-v1", project_id, time.time_ns())[:24]
        )
        scan = start_resolution_scan(
            conn,
            project_id,
            owner_token=owner,
            expected_version=int(state["version"]),
            expected_project_generation=int(state["project_generation"]),
            text_revision=int(authority["revision"]),
            resolver_version=resolver_version,
            lease_seconds=lease_seconds,
            _authority=authority,
        )
        observations = _scan_observations(conn, project_id, int(authority["revision"]))
        heartbeat_resolution_scan(
            conn,
            project_id,
            generation=int(scan["generation"]),
            owner_token=owner,
            lease_seconds=lease_seconds,
        )

        def keep_scan_alive() -> None:
            heartbeat_resolution_scan(
                conn,
                project_id,
                generation=int(scan["generation"]),
                owner_token=owner,
                lease_seconds=lease_seconds,
            )

        records = _candidate_payloads(
            conn,
            project_id,
            authority,
            observations,
            heartbeat=keep_scan_alive,
        )
        keep_scan_alive()
        started = _begin_service_tx(conn, "entity_scan_apply")
        try:
            current = ensure_resolution_state(conn, project_id)
            current_authority = conn.execute(
                "SELECT revision,content_hash FROM project_text WHERE project_id=?",
                (project_id,),
            ).fetchone()
            if (
                current_authority is None
                or
                current.get("scan_status") != "running"
                or int(current["generation"]) != int(scan["generation"])
                or current.get("lock_owner") != owner
                or int(current["project_generation"])
                != int(scan["project_generation"])
                or int(current_authority["revision"]) != int(authority["revision"])
                or str(current_authority["content_hash"] or "")
                != str(authority["content_hash"])
            ):
                raise ScanCASConflict("scan snapshot changed before candidate apply")
            now = _now_iso()
            provisional = _sync_scan_provisional_groups(
                conn,
                project_id,
                observations,
                now=now,
                project_text=str(authority["text"]),
            )
            candidate_counts = _upsert_scan_candidates(
                conn,
                project_id,
                int(scan["generation"]),
                records,
                now=now,
            )
            if (
                provisional["names_created"]
                or provisional["memberships_created"]
                or provisional["memberships_invalidated"]
            ):
                _bump_project_generation(conn, project_id, now=now)
            applied_state = ensure_resolution_state(conn, project_id)
            for audit in provisional["audits"]:
                _append_event(
                    conn,
                    project_id,
                    candidate_id=None,
                    action=str(audit["action"]),
                    before=audit["before"],
                    after={
                        **audit["after"],
                        "scan_generation": int(scan["generation"]),
                        "project_generation": int(applied_state["project_generation"]),
                    },
                    actor="resolver",
                    reason="deterministic provisional scan",
                    expected_version=int(scan["base_version"]),
                    resulting_version=int(applied_state["version"]),
                )
            finished = finish_resolution_scan(
                conn,
                project_id,
                generation=int(scan["generation"]),
                owner_token=owner,
                expected_project_generation=int(applied_state["project_generation"]),
                text_revision=int(scan["text_revision"]),
                status="completed",
                _authority=authority,
            )
            _finish_service_tx(conn, "entity_scan_apply", started, error=False)
        except Exception:
            _finish_service_tx(conn, "entity_scan_apply", started, error=True)
            raise
        auto_accepted: list[str] = []
        record_by_id = {str(record["id"]): record for record in records}
        for candidate_id in candidate_counts["auto_candidate_ids"]:
            record = record_by_id[candidate_id]
            endpoints = {record["source_node_id"], record["target_node_id"]}
            competing_scores = [
                int(other["score"])
                for other in records
                if other["id"] != candidate_id
                and endpoints
                & {other["source_node_id"], other["target_node_id"]}
            ]
            if competing_scores and int(record["score"]) - max(competing_scores) < 25:
                continue
            candidate = _candidate_row(conn, project_id, candidate_id)
            if candidate["status"] != "pending" or not bool(candidate["auto_eligible"]):
                continue
            current_state = get_resolution_state(conn, project_id)
            try:
                decide_candidate(
                    conn,
                    project_id,
                    candidate_id,
                    action="accept",
                    expected_version=int(current_state["version"]),
                    expected_candidate_version=int(candidate["version"]),
                    register_alias=candidate.get("alias_kind") in REUSABLE_ALIAS_KINDS,
                    alias_kind=candidate.get("alias_kind"),
                    override_blockers=False,
                    reason="strict same-clause identity evidence",
                    actor="resolver",
                    auto_reason="direct_identity",
                )
                auto_accepted.append(candidate_id)
            except (
                AliasConflict,
                CandidateVersionConflict,
                DecisionStateConflict,
                GenerationConflict,
                HardConstraintViolation,
                SoftBlockerRequiresOverride,
                VersionConflict,
            ):
                # Concurrent decisions or safety constraints leave the candidate
                # pending for review; scanner completion remains independent.
                continue
        candidate_counts["auto_accepted"] = auto_accepted
        finished = get_resolution_state(conn, project_id)
        return {
            "projectId": project_id,
            "generation": int(scan["generation"]),
            "status": str(finished["scan_status"]),
            "createdOrUpdatedCandidates": candidate_counts["inserted"]
            + candidate_counts["updated"],
            "candidateCounts": candidate_counts,
            "provisionalGroups": provisional,
            "backfill": backfill,
            "version": int(finished["version"]),
            "projectGeneration": int(finished["project_generation"]),
        }
    except Exception as exc:
        if scan is not None:
            try:
                current = get_resolution_state(conn, project_id)
                if (
                    current.get("scan_status") == "running"
                    and int(current.get("generation", -1)) == int(scan["generation"])
                    and current.get("lock_owner") == scan["owner_token"]
                ):
                    finish_resolution_scan(
                        conn,
                        project_id,
                        generation=int(scan["generation"]),
                        owner_token=str(scan["owner_token"]),
                        expected_project_generation=int(current["project_generation"]),
                        text_revision=int(scan["text_revision"]),
                        status="failed",
                        error=str(exc),
                        _authority=authority,
                    )
            except Exception:
                pass
        raise
    finally:
        conn.close()


def list_resolutions(
    conn, project_id: str, status: str | None = None
) -> dict[str, Any]:
    """Return UI-ready candidate items and an independent scan/status summary."""
    allowed = {"pending", "accepted", "rejected", "undone"}
    if status is not None and status not in allowed:
        raise ValueError("unknown candidate status")
    state = get_resolution_state(conn, project_id)
    where = ["c.project_id=?"]
    params: list[Any] = [project_id]
    if status is not None:
        where.append("c.status=?")
        params.append(status)
    current_pending_sql = (
        "c.scan_generation=? AND c.text_revision=? AND c.resolver_version=?"
    )
    current_snapshot = (
        int(state["generation"]),
        int(state.get("text_revision") or 0),
        str(state.get("resolver_version") or ""),
    )
    if status in {None, "pending"}:
        where.append(f"(c.status<>'pending' OR ({current_pending_sql}))")
        params.extend(current_snapshot)
    rows = conn.execute(
        f"""SELECT c.*,sn.label AS source_label,sn.sect AS source_sect,
                   sn.chapter AS source_chapter,tn.label AS target_label,
                   tn.sect AS target_sect,tn.chapter AS target_chapter
            FROM entity_resolution_candidates c
            LEFT JOIN nodes sn ON sn.project_id=c.project_id AND sn.id=c.source_node_id
            LEFT JOIN nodes tn ON tn.project_id=c.project_id AND tn.id=c.target_node_id
            WHERE {' AND '.join(where)}
            ORDER BY c.score DESC,c.updated_at DESC,c.id""",
        tuple(params),
    ).fetchall()
    items: list[dict[str, Any]] = []
    for source in rows:
        row = dict(source)
        items.append(
            {
                "id": row["id"],
                "sourceNode": {
                    "id": row["source_node_id"],
                    "label": row.get("source_label") or "",
                    "sect": row.get("source_sect") or "",
                    "chapter": row.get("source_chapter") or "",
                },
                "targetNode": {
                    "id": row["target_node_id"],
                    "label": row.get("target_label") or "",
                    "sect": row.get("target_sect") or "",
                    "chapter": row.get("target_chapter") or "",
                },
                "suggestedCanonicalNodeId": row.get("suggested_canonical_node_id"),
                "alias": row.get("alias") or "",
                "aliasKind": row.get("alias_kind"),
                "score": int(row["score"]),
                "status": row["status"],
                "candidateVersion": int(row["version"]),
                "scanGeneration": int(row["scan_generation"]),
                "autoEligible": bool(row["auto_eligible"]),
                "newStrongEvidence": bool(row["new_strong_evidence"]),
                "evidence": _json_array(row.get("evidence_json")),
                "blockers": _json_array(row.get("blockers_json")),
                "hardConstraints": _json_array(row.get("hard_constraints_json")),
                "reasonCodes": _json_array(row.get("reason_codes_json")),
                "updatedAt": row.get("updated_at"),
            }
        )
    include_provisional = status in {None, "pending"}
    provisional_count = 0
    if include_provisional:
        raw_node_ids = [
            str(row[0])
            for row in conn.execute(
                "SELECT id FROM nodes WHERE project_id=? ORDER BY id", (project_id,)
            ).fetchall()
        ]
        canonical_map, _mapping_warnings = _canonical_map(
            raw_node_ids, _active_identity_mappings(conn, project_id)
        )
        component_sizes: dict[str, int] = {}
        for raw_id in raw_node_ids:
            root = canonical_map.get(raw_id, raw_id)
            component_sizes[root] = component_sizes.get(root, 0) + 1
        provisional_rows = conn.execute(
            """SELECT p.*,m.id AS membership_id,m.raw_node_id,
                      m.version AS membership_version,n.label AS raw_label,
                      n.sect AS raw_sect,n.chapter AS raw_chapter
               FROM entity_provisional_names p
               JOIN entity_provisional_memberships m
                 ON m.project_id=p.project_id AND m.provisional_name_id=p.id
                AND m.active=1
               LEFT JOIN nodes n
                 ON n.project_id=m.project_id AND n.id=m.raw_node_id
               WHERE p.project_id=? AND p.active=1
               ORDER BY p.id,m.raw_node_id""",
            (project_id,),
        ).fetchall()
        grouped: dict[str, dict[str, Any]] = {}
        for source in provisional_rows:
            row = dict(source)
            raw_id = str(row["raw_node_id"])
            canonical_root = canonical_map.get(raw_id, raw_id)
            if canonical_root != raw_id or component_sizes.get(canonical_root, 1) != 1:
                continue
            group_id = str(row["id"])
            item = grouped.setdefault(
                group_id,
                {
                    "id": group_id,
                    "itemType": "provisional_group",
                    "identityStatus": "provisional",
                    "status": "pending",
                    "provisionalGroupId": group_id,
                    "displayName": row.get("display_name") or "",
                    "reason": row.get("reason") or "",
                    "groupVersion": int(row.get("version") or 0),
                    "expectedVersion": int(state["version"]),
                    "sourceNodeIds": [],
                    "members": [],
                    "provisionalRawNodeIds": [],
                    "provisionalRawMembers": [],
                    "updatedAt": row.get("created_at"),
                },
            )
            item["sourceNodeIds"].append(raw_id)
            item["provisionalRawNodeIds"].append(raw_id)
            member = {
                "id": raw_id,
                "label": row.get("raw_label") or "",
                "sect": row.get("raw_sect") or "",
                "chapter": row.get("raw_chapter") or "",
                "membershipId": row.get("membership_id"),
                "membershipVersion": int(row.get("membership_version") or 0),
                "identityStatus": "provisional",
            }
            item["members"].append(member)
            item["provisionalRawMembers"].append(member)
        provisional_items = [grouped[key] for key in sorted(grouped)]
        provisional_count = len(provisional_items)
        items.extend(provisional_items)

    counts = {key: 0 for key in allowed}
    for row in conn.execute(
        f"""SELECT status,COUNT(*) AS count FROM entity_resolution_candidates c
            WHERE c.project_id=?
              AND (c.status<>'pending' OR ({current_pending_sql}))
            GROUP BY status""",
        (project_id, *current_snapshot),
    ).fetchall():
        counts[str(row["status"])] = int(row["count"])
    counts["pending"] += provisional_count
    counts["total"] = sum(counts.get(key, 0) for key in allowed)
    return {
        "items": items,
        "summary": counts,
        "version": int(state["version"]),
        "projectGeneration": int(state["project_generation"]),
        "scan": {
            "status": state["scan_status"],
            "generation": int(state["generation"]),
            "error": state.get("scan_error") or "",
            "resolverVersion": state.get("resolver_version") or "",
            "textRevision": int(state.get("text_revision") or 0),
        },
    }
