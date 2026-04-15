from __future__ import annotations

import re


_DISALLOWED_SQL = (
    "insert",
    "update",
    "delete",
    "drop",
    "truncate",
    "alter",
    "create",
    "grant",
    "revoke",
    "comment",
    "copy",
    "vacuum",
    "analyze",
)


def clean_sql_text(sql_text: str) -> str:
    stripped = sql_text.strip()
    if stripped.startswith("```"):
        lines = [line for line in stripped.splitlines() if not line.strip().startswith("```")]
        stripped = "\n".join(lines).strip()
    return stripped


def validate_read_only_sql(sql_text: str) -> list[str]:
    warnings: list[str] = []
    normalized = " ".join(sql_text.strip().split()).lower()

    if not normalized:
        return ["Generated SQL is empty"]

    if ";" in normalized[:-1]:
        warnings.append("Generated SQL contains multiple statements; only single statement is allowed")

    starts_valid = normalized.startswith("select ") or normalized.startswith("with ")
    if not starts_valid:
        warnings.append("Generated SQL must start with SELECT or WITH")

    for keyword in _DISALLOWED_SQL:
        if re.search(rf"\b{keyword}\b", normalized):
            warnings.append(f"Disallowed SQL keyword detected: {keyword.upper()}")

    return warnings


def enforce_limit(sql_text: str, default_limit: int) -> str:
    normalized = sql_text.lower()
    if re.search(r"\blimit\s+\d+\b", normalized):
        return sql_text

    trimmed = sql_text.strip().rstrip(";")
    return f"{trimmed}\nLIMIT {default_limit};"


def detect_cross_source_reference(sql_text: str, selected_db: str) -> list[str]:
    warnings: list[str] = []
    triples = re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)\b", sql_text)
    for database_name, _schema_name, _table_name in triples:
        if database_name != selected_db:
            warnings.append(
                "Detected three-part reference outside selected source: "
                f"{database_name}.<schema>.<table>"
            )
    return warnings


def detect_possible_fk_name_filter(sql_text: str) -> list[str]:
    warnings: list[str] = []
    normalized = " ".join(sql_text.strip().split())
    patterns = [
        r"\bassigned_to\s*=\s*'[^']+'",
        r"\b[a-zA-Z_][a-zA-Z0-9_]*_id\s*=\s*'[^']+'",
    ]
    for pattern in patterns:
        if re.search(pattern, normalized, flags=re.IGNORECASE):
            warnings.append(
                "SQL appears to compare an ID-style foreign-key column to a string literal; verify join/filter logic"
            )
            break
    return warnings
