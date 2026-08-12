r"""Reusable analysis core -- pure logic, no DB writes, no HTTP, no FastAPI.

Extracted from main.py / task_engine.py so that:
  - task_engine no longer needs "import main" at runtime.
  - analysis logic can be unit-tested without spinning up FastAPI.

Public surface:
  - canonical_direction(source, target, label_of)
  - parse_analyze_payload(raw) -> AnalyzeResponseDTO
  - salvage_partial_response(data) -> (nodes, edges, total)
  - detect_chapter_ranges(text) -> [{chapter, start}]
  - get_chapter_for_chunk(chunk_index, chunk_size, ranges) -> str
  - compute_chunk_index_by_chapter(ranges, chunk_start, chapter_from, chapter_to) -> int
  - normalize_entity_nodes(nodes, fallback_chapter) -> list[NormalizedNode]
  - standardize_relationships(edges, node_id_map, label_of, fallback_chapter) -> list[NormalizedEdge]

All return plain dataclasses or dicts.  No SQLite, no OpenAI, no FastAPI.
"""

from __future__ import annotations

import json
import re
import secrets
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


# ==================== DTOs ====================

@dataclass
class AnalyzeNodeDTO:
    id: str
    label: str
    sect: Optional[str] = None
    chapter: Optional[str] = None


@dataclass
class AnalyzeEdgeDTO:
    source: str
    target: str
    label: str = "related"
    chapter: Optional[str] = None


@dataclass
class AnalyzeResponseDTO:
    nodes: List[AnalyzeNodeDTO] = field(default_factory=list)
    edges: List[AnalyzeEdgeDTO] = field(default_factory=list)


@dataclass
class NormalizedNode:
    """Node ready for DB upsert."""
    node_id: str
    label: str
    sect: str
    chapter: str
    is_existing: bool = False
    existing_id: Optional[str] = None


@dataclass
class NormalizedEdge:
    """Edge ready for DB upsert."""
    source: str
    target: str
    label: str
    chapter: str
    is_existing: bool = False
    existing_edge_id: Optional[str] = None
    new_edge_id: Optional[str] = None
    canonical_source: Optional[str] = None
    canonical_target: Optional[str] = None


# ==================== Direction canonicalization ====================

def canonical_direction(source: str, target: str, label_of: dict) -> Tuple[str, str]:
    """Normalize edge direction by character name lexicographic order.

    A->B and B->A collapse to one canonical edge.
    """
    a = (label_of.get(source, source), source)
    b = (label_of.get(target, target), target)
    return (source, target) if a <= b else (target, source)


# ==================== Chapter detection ====================

_ZH_NUM = ["零", "一", "二", "三", "四", "五", "六", "七", "八", "九"]

_CHAPTER_PATTERNS = [
    r"^[^\n]{0,30}?第([零〇一二三四五六七八九十百千]+)章[ 　 ]*([^\n\r]{0,30})",
    r"^[^\n]{0,30}?第([零〇一二三四五六七八九十百千]+)回[ 　 ]*([^\n\r]{0,30})",
    r"^[^\n]{0,30}?(序章|序言)[ 　 ]*([^\n\r]{0,30})?",
    r"^[^\n]{0,30}?序[ 　 ]*([^\n\r]{0,30})?",
    r"^[^\n]{0,30}?(楔子|引子|终章)[ 　 ]*([^\n\r]{0,30})?",
]


def normalize_num(zh: str) -> str:
    """Normalize Chinese numeral: zero -> one (prevents LLM misread)."""
    if not zh:
        return zh
    if zh in ("零", "〇"):
        return "一"
    return zh


def format_chapter(match_text: str, group1: str, group2: Optional[str]) -> str:
    """Format matched chapter text consistently with JS chapterSplitter."""
    m = re.search(r"第([零〇一二三四五六七八九十百千]+)([章回])", match_text)
    if m:
        num = normalize_num(m.group(1))
        tag = m.group(2)
        title = match_text[m.end():].strip()
        return f"第{num}{tag} {title}" if title else f"第{num}{tag}"
    body = re.sub(r"^[^\n]{0,30}?", "", match_text)
    if body.startswith("序"):
        if body.startswith(("序章", "序言")):
            tag = body[:2]
        else:
            tag = "序"
        title = body[len(tag):].strip()
        return f"{tag} {title}" if title else tag
    tag = body[:2]
    title = (group1 or "").strip()
    return f"{tag} {title}" if title else tag


def detect_chapter_ranges(text: str) -> List[Dict[str, Any]]:
    """Detect chapter boundaries in text.  Port of JS detectChapterRanges.

    Returns [{chapter, start}] sorted by start, deduplicated.
    """
    if not isinstance(text, str) or not text:
        return []
    matches: list = []
    for pattern in _CHAPTER_PATTERNS:
        regex = re.compile(pattern, re.MULTILINE)
        for m in regex.finditer(text):
            chapter = format_chapter(
                m.group(0), m.group(1),
                m.group(2) if m.lastindex and m.lastindex >= 2 else None,
            )
            chapter = re.sub(r"\s+", " ", chapter).strip()
            if not chapter:
                continue
            matches.append({"chapter": chapter, "start": m.start()})
    if not matches:
        return []
    matches.sort(key=lambda x: x["start"])
    dedup: list = []
    for m in matches:
        if not dedup or m["start"] > dedup[-1]["start"]:
            dedup.append(m)
    return dedup


def get_chapter_for_chunk(chunk_index: int, chunk_size: int, ranges: list) -> str:
    """Get the chapter name for a given chunk.  Port of JS getChapterForChunk."""
    if not isinstance(chunk_index, int) or chunk_index < 0:
        return ""
    if not isinstance(chunk_size, int) or chunk_size <= 0:
        return ""
    if not ranges:
        return ""
    chunk_start = chunk_index * chunk_size
    if chunk_start < ranges[0]["start"]:
        return ranges[0]["chapter"]
    current = ""
    for r in ranges:
        if r["start"] <= chunk_start:
            current = r["chapter"]
        else:
            break
    return current


def compute_chunk_index_by_chapter(ranges: list, chunk_start: int,
                                    chapter_from: int, chapter_to: int) -> int:
    """Compute chapter ordinal for a chunk start offset.  Used for chapter filtering.

    Returns 1-based chapter index, 0 if no ranges.
    """
    if not ranges:
        return 0
    chapter_idx = 0
    for i, r in enumerate(ranges):
        if r["start"] <= chunk_start:
            chapter_idx = i + 1
        else:
            break
    return chapter_idx


# ==================== Prompt assembly ====================

def build_chunk_prompt(chunk_text: str, chapter: str) -> Tuple[str, str]:
    """Build the sliced text with chapter prefix.  Returns (sliced_text, chapter).

    Equivalent to the inline logic in main.py analyze endpoint + task_engine._process_chunk.
    """
    chapter = chapter or ""
    prefix = f"[current chapter:{chapter}]" if chapter else "[current chapter:unknown]"
    sliced = f"{prefix}\n{chunk_text}" if chunk_text else prefix
    return sliced, chapter


# ==================== Response parsing ====================

_PROTO_POLLUTION_KEYWORDS = frozenset({"__proto__", "constructor", "prototype"})


def salvage_partial_response(data: dict) -> Tuple[list, list, int]:
    """Validate nodes/edges individually, keeping valid ones.

    Returns (valid_nodes_as_dicts, valid_edges_as_dicts, total_count).
    Callers that need AnalyzeNodeDTO/AnalyzeEdgeDTO should convert afterwards.
    """
    nodes_field = data.get("nodes") if isinstance(data, dict) else None
    edges_field = data.get("edges") if isinstance(data, dict) else None
    nodes_list = nodes_field if isinstance(nodes_field, list) else []
    edges_list = edges_field if isinstance(edges_field, list) else []

    kept_nodes: list = []
    for item in nodes_list:
        if not isinstance(item, dict):
            continue
        if not item.get("id") or not item.get("label"):
            continue
        if str(item["id"]) in _PROTO_POLLUTION_KEYWORDS:
            continue
        if not re.match(r"^[^\s,]+$", str(item["id"])):
            continue
        kept_nodes.append(item)

    kept_edges: list = []
    for item in edges_list:
        if not isinstance(item, dict):
            continue
        src = item.get("source", "")
        tgt = item.get("target", "")
        if not src or not tgt:
            continue
        if str(src) in _PROTO_POLLUTION_KEYWORDS or str(tgt) in _PROTO_POLLUTION_KEYWORDS:
            continue
        if not re.match(r"^[^\s,]+$", str(src)) or not re.match(r"^[^\s,]+$", str(tgt)):
            continue
        kept_edges.append(item)

    return kept_nodes, kept_edges, len(nodes_list) + len(edges_list)


def parse_analyze_payload(raw: str) -> AnalyzeResponseDTO:
    """Extract the first valid JSON object from LLM response text.

    Returns an AnalyzeResponseDTO with nodes/edges lists.
    Raises ValueError if no valid JSON found, or if all nodes/edges are invalid.
    """
    decoder = json.JSONDecoder()
    idx = 0
    while idx < len(raw):
        if raw[idx] == '{':
            try:
                data, _ = decoder.raw_decode(raw[idx:])
            except json.JSONDecodeError:
                idx += 1
                continue
            if not isinstance(data, dict):
                idx += 1
                continue
            # Try full parse first
            nodes_raw = data.get("nodes", [])
            edges_raw = data.get("edges", [])
            if isinstance(nodes_raw, list) and isinstance(edges_raw, list):
                # Validate all nodes
                valid_nodes = []
                all_nodes_ok = True
                for n in nodes_raw:
                    if not isinstance(n, dict) or not n.get("id") or not n.get("label"):
                        all_nodes_ok = False
                        continue
                    if not all_nodes_ok:
                        continue
                    valid_nodes.append(AnalyzeNodeDTO(
                        id=str(n["id"]).strip(),
                        label=str(n["label"]).strip(),
                        sect=str(n.get("sect") or "").strip() or None,
                        chapter=str(n.get("chapter") or "").strip() or None,
                    ))
                # If we got here with all_nodes_ok=True and valid edges, try full parse
                if all_nodes_ok and len(valid_nodes) == len(nodes_raw):
                    valid_edges = []
                    all_edges_ok = True
                    for e in edges_raw:
                        if not isinstance(e, dict) or not e.get("source") or not e.get("target"):
                            all_edges_ok = False
                            break
                        valid_edges.append(AnalyzeEdgeDTO(
                            source=str(e["source"]).strip(),
                            target=str(e["target"]).strip(),
                            label=str(e.get("label") or "related").strip(),
                            chapter=str(e.get("chapter") or "").strip() or None,
                        ))
                    if all_edges_ok:
                        return AnalyzeResponseDTO(nodes=valid_nodes, edges=valid_edges)

                # Partial salvage path
                kept_n, kept_e, total = salvage_partial_response(data)
                if total == 0:
                    raise ValueError("JSON object has no nodes/edges fields")
                if not kept_n and not kept_e:
                    raise ValueError("All nodes/edges invalid after salvage")
                return AnalyzeResponseDTO(
                    nodes=[AnalyzeNodeDTO(
                        id=str(n["id"]).strip(),
                        label=str(n["label"]).strip(),
                        sect=str(n.get("sect") or "").strip() or None,
                        chapter=str(n.get("chapter") or "").strip() or None,
                    ) for n in kept_n],
                    edges=[AnalyzeEdgeDTO(
                        source=str(e["source"]).strip(),
                        target=str(e["target"]).strip(),
                        label=str(e.get("label") or "related").strip(),
                        chapter=str(e.get("chapter") or "").strip() or None,
                    ) for e in kept_e],
                )
        idx += 1
    raise ValueError("No JSON object found in response")


# ==================== Entity / Relationship normalization ====================

def normalize_entity_nodes(
    nodes: List[AnalyzeNodeDTO],
    fallback_chapter: str = "",
) -> List[NormalizedNode]:
    """Normalize node fields for DB upsert.  No DB access.

    Returns a list of NormalizedNode DTOs with cleaned fields.
    Caller is responsible for the DB lookup (existing check) and id remapping.
    """
    out: list = []
    for n in nodes:
        node_id = n.id.strip()
        label = n.label.strip()
        sect = (n.sect or "").strip() or "unknown"
        chapter = (n.chapter or "").strip() or fallback_chapter
        out.append(NormalizedNode(
            node_id=node_id, label=label, sect=sect, chapter=chapter,
        ))
    return out


def standardize_relationships(
    edges: List[AnalyzeEdgeDTO],
    node_id_map: Dict[str, str],
    label_of: Dict[str, str],
    fallback_chapter: str = "",
) -> List[NormalizedEdge]:
    """Remap edge endpoints through node_id_map and normalize fields.

    Returns NormalizedEdge DTOs.  Caller handles DB lookup + canonical_direction.
    Self-loop edges (source==target after remap) are excluded.
    """
    out: list = []
    for e in edges:
        source = node_id_map.get(e.source.strip(), e.source.strip())
        target = node_id_map.get(e.target.strip(), e.target.strip())
        label = (e.label or "related").strip()
        edge_chapter = (e.chapter or "").strip() or fallback_chapter
        if source == target:
            continue
        out.append(NormalizedEdge(
            source=source, target=target, label=label, chapter=edge_chapter,
        ))
    return out
