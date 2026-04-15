from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class ColumnMetadata:
    name: str
    data_type: str
    is_nullable: bool
    description: str = ""


@dataclass(slots=True)
class RelationshipMetadata:
    source_key: str
    target_key: str
    source_columns: list[str]
    target_columns: list[str]
    relation_type: str
    confidence: float = 1.0
    cardinality_hint: str = "unknown"
    explicit: bool = True


@dataclass(slots=True)
class TableMetadata:
    db_name: str
    schema_name: str
    table_name: str
    columns: list[ColumnMetadata]
    primary_keys: list[str]
    relationships: list[RelationshipMetadata] = field(default_factory=list)
    row_count_hint: int | None = None
    table_description: str = ""
    semantic_description: str = ""

    @property
    def table_key(self) -> str:
        return f"{self.db_name}.{self.schema_name}.{self.table_name}"

    @property
    def rag_chunk_id(self) -> str:
        return self.table_key


@dataclass(slots=True)
class ChunkRecord:
    chunk_id: str
    rag_chunk_id: str
    chunk_type: str
    text_content: str
    metadata: dict[str, Any]


@dataclass(slots=True)
class RetrievalHit:
    chunk_id: str
    rag_chunk_id: str
    chunk_type: str
    text_content: str
    metadata: dict[str, Any]
    score: float
    source: str


@dataclass(slots=True)
class QueryResponse:
    query: str
    primary_tables: list[dict[str, Any]]
    related_tables: list[dict[str, Any]]
    evidence: list[dict[str, Any]]


@dataclass(slots=True)
class SqlAgentResponse:
    query: str
    selected_db: str
    sql: str
    primary_tables: list[dict[str, Any]]
    related_tables: list[dict[str, Any]]
    evidence: list[dict[str, Any]]
    warnings: list[str] = field(default_factory=list)
