from __future__ import annotations

from collections import defaultdict

from app.core.models import ChunkRecord, RelationshipMetadata, TableMetadata
from app.ingest.chunking.chunk_builder import build_join_path_chunk


def serialize_join_paths(
    tables: list[TableMetadata],
    relationships: list[RelationshipMetadata],
    max_hops: int = 3,
) -> list[ChunkRecord]:
    adjacency: dict[str, list[RelationshipMetadata]] = defaultdict(list)
    for relationship in relationships:
        adjacency[relationship.source_key].append(relationship)

    chunks: list[ChunkRecord] = []
    for table in tables:
        anchor = table.table_key
        paths = _walk_paths(anchor, adjacency, max_hops)
        for path in paths:
            path_text = _path_to_text(anchor, path)
            chunk = build_join_path_chunk(
                anchor_rag_chunk_id=table.rag_chunk_id,
                path_text=path_text,
                path_metadata={
                    "db": table.db_name,
                    "schema": table.schema_name,
                    "table": table.table_name,
                    "hops": len(path),
                    "target_table": path[-1].target_key,
                },
            )
            chunks.append(chunk)
    return chunks


def _walk_paths(
    anchor: str,
    adjacency: dict[str, list[RelationshipMetadata]],
    max_hops: int,
) -> list[list[RelationshipMetadata]]:
    results: list[list[RelationshipMetadata]] = []

    def dfs(node: str, path: list[RelationshipMetadata], visited: set[str]) -> None:
        if path:
            results.append(path.copy())
        if len(path) >= max_hops:
            return

        for relationship in adjacency.get(node, []):
            if relationship.target_key in visited:
                continue
            visited.add(relationship.target_key)
            path.append(relationship)
            dfs(relationship.target_key, path, visited)
            path.pop()
            visited.remove(relationship.target_key)

    dfs(anchor, [], {anchor})
    return results


def _path_to_text(anchor: str, path: list[RelationshipMetadata]) -> str:
    if not path:
        return f"Join path from {anchor}: none"

    fragments = [f"Join path from {anchor}"]
    for index, relationship in enumerate(path, start=1):
        fragments.append(
            f"{index}. {relationship.source_key}({', '.join(relationship.source_columns)}) -> "
            f"{relationship.target_key}({', '.join(relationship.target_columns)}) "
            f"[{relationship.relation_type}; cardinality={relationship.cardinality_hint}; confidence={relationship.confidence:.2f}]"
        )
    return "\n".join(fragments)
