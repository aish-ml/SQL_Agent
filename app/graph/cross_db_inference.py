from __future__ import annotations

from app.core.models import RelationshipMetadata, TableMetadata


def infer_cross_db_edges(
    tables: list[TableMetadata],
    minimum_confidence: float = 0.75,
) -> list[RelationshipMetadata]:
    table_by_name: dict[str, list[TableMetadata]] = {}
    for table in tables:
        table_by_name.setdefault(_normalize_table_name(table.table_name), []).append(table)

    inferred: list[RelationshipMetadata] = []

    for source in tables:
        source_db = source.db_name
        source_columns = {column.name.lower(): column for column in source.columns}

        for column_name in source_columns:
            if not column_name.endswith("_id"):
                continue

            guessed_name = column_name[: -len("_id")]
            candidates = table_by_name.get(_normalize_table_name(guessed_name), [])

            for target in candidates:
                if target.db_name == source_db:
                    continue

                target_col_names = {column.name.lower() for column in target.columns}
                if "id" not in target_col_names:
                    continue

                confidence = _score(source, target, column_name)
                if confidence < minimum_confidence:
                    continue

                inferred.append(
                    RelationshipMetadata(
                        source_key=source.table_key,
                        target_key=target.table_key,
                        source_columns=[column_name],
                        target_columns=["id"],
                        relation_type="INFERRED_JOIN",
                        confidence=confidence,
                        cardinality_hint="many_to_one",
                        explicit=False,
                    )
                )

    unique: dict[tuple[str, str, str], RelationshipMetadata] = {}
    for edge in inferred:
        key = (edge.source_key, edge.target_key, edge.source_columns[0])
        previous = unique.get(key)
        if previous is None or edge.confidence > previous.confidence:
            unique[key] = edge
    return list(unique.values())


def _normalize_table_name(name: str) -> str:
    lowered = name.lower().strip()
    if lowered.endswith("s"):
        lowered = lowered[:-1]
    return lowered


def _score(source: TableMetadata, target: TableMetadata, source_column: str) -> float:
    score = 0.65
    if _normalize_table_name(target.table_name) in source_column.lower():
        score += 0.2
    if target.primary_keys and "id" in {pk.lower() for pk in target.primary_keys}:
        score += 0.1
    if source.schema_name == target.schema_name:
        score += 0.05
    return min(score, 0.99)
