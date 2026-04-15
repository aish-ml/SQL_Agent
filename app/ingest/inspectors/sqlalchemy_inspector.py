from __future__ import annotations

import json

from sqlalchemy import create_engine, inspect, text

from app.core.config import DatabaseSourceConfig
from app.core.logging import get_logger
from app.core.models import ColumnMetadata, RelationshipMetadata, TableMetadata

logger = get_logger(__name__)


def inspect_sources(sources: list[DatabaseSourceConfig]) -> list[TableMetadata]:
    tables: list[TableMetadata] = []
    for source in sources:
        logger.info("Inspecting source database: %s", source.name)
        engine = create_engine(source.sqlalchemy_url)
        inspector = inspect(engine)
        is_postgres = engine.dialect.name.startswith("postgres")

        schemas = source.include_schemas or [
            schema
            for schema in inspector.get_schema_names()
            if schema not in {"information_schema", "pg_catalog"}
        ]

        for schema in schemas:
            for table_name in inspector.get_table_names(schema=schema):
                table_comment = ""
                column_comments: dict[str, str] = {}
                if is_postgres:
                    raw_table_comment, raw_column_comments = _load_postgres_comments(
                        engine,
                        schema,
                        table_name,
                    )
                    table_comment = raw_table_comment
                    column_comments = {
                        column_name: _column_description_from_comment(comment)
                        for column_name, comment in raw_column_comments.items()
                    }

                columns_raw = inspector.get_columns(table_name, schema=schema)
                columns = [
                    ColumnMetadata(
                        name=col["name"],
                        data_type=str(col.get("type", "unknown")),
                        is_nullable=bool(col.get("nullable", True)),
                        description=column_comments.get(col["name"], ""),
                    )
                    for col in columns_raw
                ]

                pk = inspector.get_pk_constraint(table_name, schema=schema) or {}
                primary_keys = list(pk.get("constrained_columns") or [])
                relationships = _extract_relationships(
                    source.name,
                    schema,
                    table_name,
                    inspector.get_foreign_keys(table_name, schema=schema),
                )

                tables.append(
                    TableMetadata(
                        db_name=source.name,
                        schema_name=schema,
                        table_name=table_name,
                        columns=columns,
                        primary_keys=primary_keys,
                        relationships=relationships,
                        row_count_hint=_row_count_hint(engine, schema, table_name),
                        table_description=table_comment,
                    )
                )

        engine.dispose()
    return tables


def _extract_relationships(
    db_name: str,
    schema_name: str,
    table_name: str,
    foreign_keys: list[dict],
) -> list[RelationshipMetadata]:
    source_key = f"{db_name}.{schema_name}.{table_name}"
    relationships: list[RelationshipMetadata] = []

    for fk in foreign_keys:
        target_schema = fk.get("referred_schema") or schema_name
        target_table = fk.get("referred_table")
        if not target_table:
            continue

        target_key = f"{db_name}.{target_schema}.{target_table}"
        relationships.append(
            RelationshipMetadata(
                source_key=source_key,
                target_key=target_key,
                source_columns=list(fk.get("constrained_columns") or []),
                target_columns=list(fk.get("referred_columns") or []),
                relation_type="FK_JOIN",
                confidence=1.0,
                cardinality_hint="many_to_one",
                explicit=True,
            )
        )
    return relationships


def _row_count_hint(engine, schema_name: str, table_name: str) -> int | None:
    query = text(
        """
        SELECT c.reltuples::bigint
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = :schema_name
          AND c.relname = :table_name
        """
    )
    try:
        with engine.connect() as conn:
            result = conn.execute(
                query,
                {"schema_name": schema_name, "table_name": table_name},
            ).scalar_one_or_none()
            return int(result) if result is not None else None
    except Exception:
        return None


def _load_postgres_comments(
    engine,
    schema_name: str,
    table_name: str,
) -> tuple[str, dict[str, str]]:
    table_comment_query = text(
        """
        SELECT obj_description(to_regclass(:relation_name), 'pg_class')
        """
    )
    column_comments_query = text(
        """
        SELECT
            a.attname AS column_name,
            col_description(c.oid, a.attnum) AS column_comment
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_attribute a ON a.attrelid = c.oid
        WHERE n.nspname = :schema_name
          AND c.relname = :table_name
          AND a.attnum > 0
          AND NOT a.attisdropped
        """
    )
    relation_name = f"{schema_name}.{table_name}"

    try:
        with engine.connect() as conn:
            table_comment = conn.execute(
                table_comment_query,
                {"relation_name": relation_name},
            ).scalar_one_or_none()
            rows = conn.execute(
                column_comments_query,
                {"schema_name": schema_name, "table_name": table_name},
            ).all()

        column_comments = {
            str(row.column_name): str(row.column_comment or "")
            for row in rows
        }
        return str(table_comment or ""), column_comments
    except Exception:
        return "", {}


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
            
        key = item[:separator_index].strip()
        value = item[separator_index + 1 :].strip()
        normalized_key = key.lower()
        normalized_value = value
        if normalized_key and normalized_value:
            fields[normalized_key] = normalized_value
    return fields


def _column_description_from_comment(comment: str) -> str:
    if not comment:
        return ""

    fields = _parse_comment_fields(comment)
    description = fields.get("description", "").strip()
    label = fields.get("label", "").strip()
    reference = fields.get("reference", "").strip()
    type_name = fields.get("type", "").strip()
    nullable = fields.get("nullable", "").strip()
    primary_key = fields.get("primary_key", "").strip()

    if description:
        extras: list[str] = []
        if label and label.lower() != description.lower():
            extras.append(f"label: {label}")
        if reference:
            extras.append(f"reference: {reference}")
        if type_name:
            extras.append(f"type: {type_name}")
        if nullable:
            extras.append(f"nullable: {nullable}")
        if primary_key:
            extras.append(f"primary key: {primary_key}")
        if extras:
            return f"{description} ({'; '.join(extras)})"
        return description

    parts: list[str] = []
    if label:
        parts.append(f"label: {label}")
    if reference:
        parts.append(f"reference: {reference}")
    if type_name:
        parts.append(f"type: {type_name}")
    if nullable:
        parts.append(f"nullable: {nullable}")
    if primary_key:
        parts.append(f"primary key: {primary_key}")

    for key, value in fields.items():
        if key in {"description", "label", "reference", "type", "nullable", "primary_key"}:
            continue
        parts.append(f"{key.replace('_', ' ')}: {value}")

    if parts:
        return "; ".join(parts)

    return comment.strip()
