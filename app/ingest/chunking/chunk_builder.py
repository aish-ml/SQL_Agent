from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict

from app.core.models import ChunkRecord, ColumnMetadata, RelationshipMetadata, TableMetadata
from app.ingest.descriptions.description_store import DescriptionStore


def build_table_chunk(
    table: TableMetadata,
    descriptions: DescriptionStore,
    all_edges: list[RelationshipMetadata],
) -> ChunkRecord:
    # 1. Parse high-level comments
    raw_table_comment = table.table_description or descriptions.table_description(table.table_key)
    comment_fields = _parse_comment_fields(raw_table_comment)

    purpose = comment_fields.get("purpose", "").strip()
    description = comment_fields.get("description", "").strip()
    extends = comment_fields.get("extends", "").strip()
    relationships_meta = comment_fields.get("relationships", "").strip()
    in_scope_refs = comment_fields.get("relationships_in_scope", "").strip()
    external_refs = comment_fields.get("external_references", "").strip()

    if not purpose and not description and raw_table_comment:
        description = raw_table_comment.strip()

    combined_description = " ".join(part for part in [purpose, description] if part).strip()
    table.table_description = combined_description or raw_table_comment

    # 2. Identify Foreign Keys for the DDL
    direct_relationships = _direct_relationships(table, all_edges)
    fk_map: dict[str, str] = {}
    for rel in direct_relationships:
        for source_col in rel.source_columns:
            # Map column name to the first target table key
            if source_col not in fk_map:
                fk_map[source_col] = rel.target_key

    # 3. Construct the Physical DDL String
    ddl_lines = []
    column_lines_for_text = [] # For the text_content search block
    
    for column in table.columns:
        # Generate DDL Line
        ddl_line = f"  {column.name} {column.data_type}"
        if not column.is_nullable:
            ddl_line += " NOT NULL"
        if column.name in table.primary_keys:
            ddl_line += " PRIMARY KEY"
        if column.name in fk_map:
            ddl_line += f" REFERENCES {fk_map[column.name]}"
        ddl_lines.append(ddl_line)
        
        # Generate Text Line (for vector similarity fallback)
        column_lines_for_text.append(_format_column_line(table, column))

    # The Final DDL string stored in metadata
    schema_ddl = f"CREATE TABLE {table.db_name}.{table.schema_name}.{table.table_name} (\n" + ",\n".join(ddl_lines) + "\n);"

    # 4. Prepare the Searchable Text Content (The "Bait")
    text_parts = [
        f"Table {table.table_name} in database {table.db_name}, schema {table.schema_name}.",
        f"Purpose: {purpose or 'No purpose provided'}",
        f"Description: {combined_description or 'No description provided'}",
        f"Extends: {extends or 'none'}",
        f"Primary keys: {', '.join(table.primary_keys) if table.primary_keys else 'none'}",
        "Columns:",
        "- " + "\n- ".join(column_lines_for_text)
    ]
    text_content = "\n".join(text_parts)

    return _make_chunk(
        rag_chunk_id=table.rag_chunk_id,
        chunk_type="table",
        text_content=text_content,
        metadata={
            "db": table.db_name,
            "schema_name": table.schema_name,
            "table": table.table_name,
            "purpose": purpose,
            "description": combined_description,
            "extends": extends,
            "row_count_hint": table.row_count_hint,
            "relationship_metadata": relationships_meta,
            "schema_ddl": schema_ddl, # <--- The actual DDL command
        },
    )

def build_column_chunks(table: TableMetadata) -> list[ChunkRecord]:
    chunks: list[ChunkRecord] = []
    for column in table.columns:
        text_content = (
            f"Column {column.name} in table {table.table_name} ({table.db_name}.{table.schema_name}). "
            f"Type: {column.data_type}. "
            f"Nullable: {column.is_nullable}. "
            f"Description: {_format_column_description(column.description or '') or 'No description provided.'}"
        )
        chunks.append(
            _make_chunk(
                rag_chunk_id=table.rag_chunk_id,
                chunk_type="column",
                text_content=text_content,
                metadata={
                    "db": table.db_name,
                    "schema_name": table.schema_name,
                    "table": table.table_name,
                    "column": column.name,
                    "data_type": column.data_type,
                    "nullable": column.is_nullable,
                    "primary_key": column.name in table.primary_keys,
                    "foreign_keys": _fk_targets(table, column.name),
                },
            )
        )
    return chunks

def build_semantic_chunk(table: TableMetadata, descriptions: DescriptionStore) -> ChunkRecord | None:
    # Use the table description as the basis for the semantic chunk
    semantic_text = table.table_description or descriptions.table_description(table.table_key)
    
    # Fallback to the purpose if description is empty
    if not semantic_text:
        semantic_text = descriptions.table_semantic(table.table_key)

    if not semantic_text:
        return None

    text_content = (
        f"Business Context for {table.table_name}: {semantic_text}. "
        f"This table should be used for queries involving {table.table_name} logic."
    )
    
    return _make_chunk(
        rag_chunk_id=table.rag_chunk_id,
        chunk_type="semantic",
        text_content=text_content,
        metadata={
            "db": table.db_name,
            "schema_name": table.schema_name,
            "table": table.table_name,
        },
    )


def build_join_path_chunk(anchor_rag_chunk_id: str, path_text: str, path_metadata: dict) -> ChunkRecord:
    return _make_chunk(
        rag_chunk_id=anchor_rag_chunk_id,
        chunk_type="join_path",
        text_content=path_text,
        metadata=path_metadata,
    )


def _column_description_for_text(description: str) -> str:
    if not description:
        return ""

    fields = _parse_comment_fields(description)
    if not fields:
        return description.strip()

    main_text = fields.get("description", "").strip()
    extras: list[str] = []

    for key in ("label", "reference", "type", "nullable", "primary_key"):
        value = fields.get(key, "").strip()
        if value:
            pretty_key = key.replace("_", " ")
            if key == "reference":
                target_table = _extract_reference_table_name(value)
                if target_table:
                    extras.append(f"reference: {target_table}")
                else:
                    extras.append(f"reference: {value}")
            else:
                extras.append(f"{pretty_key}: {value}")

    for key, value in fields.items():
        if key in {"description", "label", "reference", "type", "nullable", "primary_key"}:
            continue
        extras.append(f"{key.replace('_', ' ')}: {value}")

    if main_text and extras:
        return f"{main_text} ({'; '.join(extras)})"
    if main_text:
        return main_text
    if extras:
        return "; ".join(extras)
    return description.strip()


def _format_column_description(description: str) -> str:
    if not description:
        return ""
    return _column_description_for_text(description)


def _format_column_line(table: TableMetadata, column: ColumnMetadata) -> str:
    nullable = "nullable" if column.is_nullable else "not null"
    key_role = []
    if column.name in table.primary_keys:
        key_role.append("PK")
    fk_targets = _fk_targets(table, column.name)
    if fk_targets:
        key_role.append(f"FK -> {', '.join(fk_targets)}")

    role_text = f" ({'; '.join(key_role)})" if key_role else ""
    description_text = _format_column_description(column.description or "")
    description_part = f" - {description_text}" if description_text else ""
    return f"{column.name}: {column.data_type}, {nullable}{role_text}{description_part}"


def _direct_relationships(
    table: TableMetadata,
    all_edges: list[RelationshipMetadata],
) -> list[RelationshipMetadata]:
    relationships: list[RelationshipMetadata] = []
    seen: set[tuple[str, str, tuple[str, ...], tuple[str, ...]]] = set()

    for relationship in table.relationships:
        key = (
            relationship.source_key,
            relationship.target_key,
            tuple(relationship.source_columns),
            tuple(relationship.target_columns),
        )
        if key not in seen:
            seen.add(key)
            relationships.append(relationship)

    for relationship in all_edges:
        if relationship.source_key != table.table_key and relationship.target_key != table.table_key:
            continue
        key = (
            relationship.source_key,
            relationship.target_key,
            tuple(relationship.source_columns),
            tuple(relationship.target_columns),
        )
        if key in seen:
            continue
        seen.add(key)
        relationships.append(relationship)

    if relationships:
        return relationships

    comment_based = _relationships_from_column_comments(table)
    for relationship in comment_based:
        key = (
            relationship.source_key,
            relationship.target_key,
            tuple(relationship.source_columns),
            tuple(relationship.target_columns),
        )
        if key in seen:
            continue
        seen.add(key)
        relationships.append(relationship)

    return relationships


# def _format_relationship_line(relationship: RelationshipMetadata) -> str:
#     return (
#         f"{relationship.source_key} -> {relationship.target_key} "
#         f"on {', '.join(relationship.source_columns)} -> {', '.join(relationship.target_columns)} "
#         f"[{relationship.relation_type}; cardinality={relationship.cardinality_hint}; confidence={relationship.confidence:.2f}]"
#     )


# def _join_path_lines(
#     anchor: str,
#     all_edges: list[RelationshipMetadata],
#     max_hops: int,
# ) -> list[str]:
#     adjacency: dict[str, list[RelationshipMetadata]] = defaultdict(list)
#     for relationship in all_edges:
#         adjacency[relationship.source_key].append(relationship)

#     lines: list[str] = []
#     seen: set[str] = set()
#     for path in _walk_paths(anchor, adjacency, max_hops):
#         line = _format_join_path(anchor, path)
#         if line and line not in seen:
#             seen.add(line)
#             lines.append(line)
#     return lines


# def _format_join_path(anchor: str, path: list[RelationshipMetadata]) -> str:
#     if not path:
#         return ""

#     segments = [f"{anchor}"]
#     for relationship in path:
#         segments.append(
#             f"{relationship.target_key} via {', '.join(relationship.source_columns)} -> {', '.join(relationship.target_columns)} "
#             f"[{relationship.relation_type}; cardinality={relationship.cardinality_hint}; confidence={relationship.confidence:.2f}]"
#         )
#     return " | ".join(segments)


# def _walk_paths(
#     anchor: str,
#     adjacency: dict[str, list[RelationshipMetadata]],
#     max_hops: int,
# ) -> list[list[RelationshipMetadata]]:
#     results: list[list[RelationshipMetadata]] = []

#     def dfs(node: str, path: list[RelationshipMetadata], visited: set[str]) -> None:
#         if path:
#             results.append(path.copy())
#         if len(path) >= max_hops:
#             return

#         for relationship in adjacency.get(node, []):
#             target = relationship.target_key
            
#             if target == node:
#                 if relationship not in path:
#                     path.append(relationship)
#                     results.append(path.copy())
#                     path.pop()
#                 continue
                
#             if target in visited:
#                 continue
                
#             visited.add(target)
#             path.append(relationship)
#             dfs(target, path, visited)
#             path.pop()
#             visited.remove(target)

#     dfs(anchor, [], {anchor})
#     return results


def _fk_targets(table: TableMetadata, column_name: str) -> list[str]:
    targets: list[str] = []
    for relationship in table.relationships:
        if column_name in relationship.source_columns:
            targets.append(relationship.target_key)
    for relationship in _relationships_from_column_comments(table):
        if column_name in relationship.source_columns:
            targets.append(relationship.target_key)
    return targets


def _relationships_from_column_comments(table: TableMetadata) -> list[RelationshipMetadata]:
    relationships: list[RelationshipMetadata] = []
    for column in table.columns:
        desc = column.description or ""
        parsed = _parse_comment_fields(desc)
        target = parsed.get("foreign_key") or parsed.get("reference")
        
        target_table = ""
        if target:
            target_table = _extract_reference_table_name(target)
            
        if not target_table:
            match = re.search(r"\[(?:foreign key to|fk to)\s+([\w\s]+)\.sys[\s_]*id\]", desc, re.IGNORECASE)
            if match:
                target_table = match.group(1).strip().replace(" ", "_")

        if not target_table:
            continue

        relationships.append(
            RelationshipMetadata(
                source_key=table.table_key,
                target_key=f"{table.db_name}.{table.schema_name}.{target_table}",
                source_columns=[column.name],
                target_columns=["sys_id"],
                relation_type="COMMENT_FK",
                confidence=0.75,
                cardinality_hint="many_to_one",
                explicit=False,
            )
        )
    return relationships


def _extract_reference_table_name(reference_text: str) -> str:
    text = reference_text.strip()
    if not text:
        return ""

    direct_match = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\.sys_id", text)
    if direct_match:
        return direct_match.group(1)

    value_match = re.search(r"['\"]value['\"]\s*[:=]\s*['\"]([A-Za-z_][A-Za-z0-9_]*)['\"]", text)
    if value_match:
        return value_match.group(1)

    name_match = re.search(r"name['\"]?\s*[:=]\s*['\"]([A-Za-z_][A-Za-z0-9_]*)['\"]", text)
    if name_match:
        return name_match.group(1)

    return ""


def _parse_comment_fields(comment: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    if not comment:
        return fields

    comment_text = comment.strip()
    if comment_text.startswith("{") and comment_text.endswith("}"):
        try:
            payload = json.loads(comment_text)
            if isinstance(payload, dict):
                return {
                    str(key).strip().lower(): str(value).strip()
                    for key, value in payload.items()
                    if str(key).strip() and str(value).strip()
                }
        except Exception:
            pass

    for part in comment.split(";"):
        item = part.strip()
        if not item:
            continue
            
        idx_eq = item.find("=")
        idx_col = item.find(":")
        
        separator_index = -1
        if idx_eq >= 0 and idx_col >= 0:
            separator_index = min(idx_eq, idx_col)
        else:
            separator_index = max(idx_eq, idx_col)

        if separator_index < 0:
            continue

        key = item[:separator_index].strip().lower()
        value = item[separator_index + 1 :].strip()
        if key and value:
            fields[key] = value
    return fields


def _make_chunk(
    rag_chunk_id: str,
    chunk_type: str,
    text_content: str,
    metadata: dict,
) -> ChunkRecord:
    base = f"{rag_chunk_id}:{chunk_type}:{text_content}".encode("utf-8")
    digest = hashlib.sha256(base).hexdigest()[:16]
    chunk_id = f"{rag_chunk_id}:{chunk_type}:{digest}"
    return ChunkRecord(
        chunk_id=chunk_id,
        rag_chunk_id=rag_chunk_id,
        chunk_type=chunk_type,
        text_content=text_content,
        metadata=metadata,
    )
