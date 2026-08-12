"""Pydantic models for immutable analysis results (Task 10)."""

from pydantic import BaseModel, Field, ConfigDict
from typing import Optional, List


class EntityOut(BaseModel):
    """Published entity within a result set."""
    model_config = ConfigDict(extra="ignore", from_attributes=True)

    entity_key: str
    name: str
    type: str = ""
    sect: str = ""
    first_chapter: str = ""
    confidence: float = 0.0
    evidence_level: str = "chapter_only"


class RelationshipOccurrenceOut(BaseModel):
    """A single occurrence of a relationship (chapter-level evidence)."""
    model_config = ConfigDict(extra="ignore", from_attributes=True)

    ordinal: int
    chapter: str = ""
    stage: str = ""
    evidence_id: Optional[str] = None


class RelationshipOut(BaseModel):
    """Published relationship within a result set."""
    model_config = ConfigDict(extra="ignore", from_attributes=True)

    relationship_key: str
    source_key: str
    target_key: str
    raw_label: str
    normalized_type: str = ""
    direction: str = "directed"
    confidence: float = 0.0
    evidence_level: str = "chapter_only"
    occurrences: List[RelationshipOccurrenceOut] = Field(default_factory=list)


class EvidenceSpanOut(BaseModel):
    """Published evidence span."""
    model_config = ConfigDict(extra="ignore", from_attributes=True)

    id: str
    source_version_id: str = ""
    subject_type: str = ""
    subject_key: str = ""
    chapter: str = ""
    start_offset: int = 0
    end_offset: int = 0
    quote_hash: str = ""
    granularity: str = "chunk"


class ResultSetOut(BaseModel):
    """Immutable published result set."""
    model_config = ConfigDict(extra="ignore", from_attributes=True)

    id: str
    project_id: str
    job_id: Optional[str] = None
    version_no: int
    origin: str = "analysis"
    input_hash: str = ""
    profile: str = "default"
    model_id: str = ""
    prompt_version: str = ""
    coverage: dict = Field(default_factory=dict)
    warnings: List[str] = Field(default_factory=list)
    created_at: str = ""


class ResultSetDetail(ResultSetOut):
    """Full result set with embedded entities, relationships, and evidence."""
    entities: List[EntityOut] = Field(default_factory=list)
    relationships: List[RelationshipOut] = Field(default_factory=list)
    evidence: List[EvidenceSpanOut] = Field(default_factory=list)
