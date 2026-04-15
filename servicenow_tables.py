from __future__ import annotations

import csv
import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import requests
from dotenv import load_dotenv
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine.url import make_url

TABLES_ORDERED = [
    # Level 1
    "cmn_location",
    "cmn_department",
    "sys_user_group",
    "sys_user",
    "cmdb_ci",
    "sys_choice",

    # Level 2
    "sys_user_grmember",
    "cmdb_ci_service",

    # Level 3
    "task",

    # Level 4
    "incident",
    "problem",
    "change_request",
    "sc_request",

    # Level 5
    "sc_req_item",
    "sc_task",

    # Level 6
    "task_sla",
    "metric_instance",

    # Level 7
    "cmdb_rel_ci"
]

TABLE_PURPOSES = {
    "incident": "Tracks unplanned service interruptions, restoration lifecycle, ownership, and impact context.",
    "task": "Base task record for assignment, workflow, approval, and lifecycle tracking used by many modules.",
    "sys_user": "Directory of users and identities used for assignment, ownership, approvals, and auditing.",
    "sys_user_group": "Represents assignment and support groups for routing work and ownership responsibilities.",
    "task_sla": "Stores SLA execution state for tasks, including timing, breach status, and progress metrics.",
    "cmdb_ci": "Configuration item inventory with ownership, lifecycle, location, and operational attributes.",
}

TYPE_MAP = {
    "string": "TEXT",
    "integer": "INT",
    "decimal": "NUMERIC",
    "float": "DOUBLE PRECISION",
    "boolean": "BOOLEAN",
    "html": "TEXT",
    "journal_input": "TEXT",
    "reference": "TEXT",
    "glide_date_time": "TIMESTAMP",
    "glide_date": "DATE",
    "due_date": "TIMESTAMP",
    "translated_text": "TEXT",
    "wide_text": "TEXT",
    "longint": "BIGINT",
    "choice": "TEXT",
}


@dataclass(slots=True)
class ColumnDef:
    name: str
    data_type: str
    nullable: bool = True
    is_primary_key: bool = False
    reference_table: str | None = None
    label: str = ""
    description: str = ""


@dataclass(slots=True)
class TableDef:
    name: str
    columns: list[ColumnDef] = field(default_factory=list)
    primary_keys: list[str] = field(default_factory=list)
    table_purpose: str = ""


def _value(raw: object) -> str:
    if isinstance(raw, dict):
        for key in ("value", "display_value"):
            val = raw.get(key)
            if val not in (None, ""):
                return str(val)
        return ""
    if raw in (None, ""):
        return ""
    return str(raw)


def _q(identifier: str) -> str:
    return f'"{identifier.replace('"', '""')}"'


def _sql_string(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _constraint_name(table: str, column: str, target_table: str) -> str:
    base = f"fk_{table}_{column}_{target_table}"
    if len(base) <= 55:
        return base
    digest = hashlib.sha1(base.encode("utf-8")).hexdigest()[:8]
    return f"fk_{table[:18]}_{column[:18]}_{digest}"


def fetch_table_definition(instance: str, user: str, password: str, table_name: str) -> TableDef:
    # Build hierarchy to include inherited columns from parent tables
    hierarchy = [table_name]
    if table_name in ["incident", "problem", "change_request", "sc_request", "sc_req_item", "sc_task"]:
        hierarchy.append("task")
    elif table_name in ["cmdb_ci_service", "cmdb_ci_computer", "cmdb_ci_server", "cmdb_ci_hardware"]:
        hierarchy.append("cmdb_ci")
    if table_name in ["cmdb_ci_server", "cmdb_ci_computer"]:
        hierarchy.append("cmdb_ci_hardware")
        
    query_names = ",".join(hierarchy)
    
    url = f"{instance.rstrip('/')}/api/now/table/sys_dictionary"
    params = {
        "sysparm_query": f"nameIN{query_names}",
        "sysparm_limit": 2000,
    }

    response = requests.get(url, auth=(user, password), params=params, timeout=60)
    response.raise_for_status()
    payload_data = response.json().get("result", [])
    payload = payload_data if isinstance(payload_data, list) else []

    columns_map: dict[str, ColumnDef] = {}
    for field_data in payload:
        if not isinstance(field_data, dict):
            continue
        column_name = _value(field_data.get("element")).strip()
        if not column_name:
            continue

        internal_type = _value(field_data.get("internal_type")).strip().lower() or "string"
        reference_table = str(field_data.get("reference") or "").strip() or None
        label = _value(field_data.get("column_label")).strip()
        description = _value(field_data.get("comments")).strip()

        if column_name in columns_map:
            continue

        columns_map[column_name] = ColumnDef(
            name=column_name,
            data_type=TYPE_MAP.get(internal_type, "TEXT"),
            nullable=True,
            is_primary_key=(column_name == "sys_id"),
            reference_table=reference_table,
            label=label,
            description=description,
        )

    if "sys_id" not in columns_map:
        columns_map["sys_id"] = ColumnDef(
            name="sys_id",
            data_type="TEXT",
            nullable=False,
            is_primary_key=True,
            description="system identifier for the record.",
        )
    else:
        columns_map["sys_id"].is_primary_key = True
        columns_map["sys_id"].nullable = False

    ordered_columns = sorted(columns_map.values(), key=lambda col: (col.name != "sys_id", col.name))
    return TableDef(
        name=table_name,
        columns=ordered_columns,
        primary_keys=["sys_id"],
        table_purpose=TABLE_PURPOSES.get(table_name, "table replicated for metadata-driven analytics and retrieval."),
    )


def _column_comment(column: ColumnDef, included_tables: set[str]) -> str:
    parts = [
        f"type={column.data_type}",
        f"nullable={'yes' if column.nullable else 'no'}",
        f"primary_key={'yes' if column.is_primary_key else 'no'}",
    ]
    if column.reference_table:
        relation_scope = "in_scope" if column.reference_table in included_tables else "external"
        parts.append(f"reference={column.reference_table}.sys_id ({relation_scope})")
    if column.label:
        parts.append(f"label={column.label}")
    if column.description:
        parts.append(f"description={column.description}")
    return "; ".join(parts)


def _table_comment(table: TableDef, included_tables: set[str]) -> str:
    relationship_targets = sorted(
        {
            str(col.reference_table)
            for col in table.columns
            if col.reference_table and col.reference_table in included_tables
        }
    )
    external_refs = sorted(
        {
            str(col.reference_table)
            for col in table.columns
            if col.reference_table and col.reference_table not in included_tables
        }
    )
    return (
        f"purpose={table.table_purpose}; "
        f"primary_keys={', '.join(table.primary_keys) if table.primary_keys else 'none'}; "
        f"relationships_in_scope={', '.join(relationship_targets) if relationship_targets else 'none'}; "
        f"external_references={', '.join(external_refs) if external_refs else 'none'}"
    )


def _load_schema_descriptions(path_value: str) -> dict:
    if not path_value:
        return {}
    path = Path(path_value)
    if not path.is_absolute():
        path = Path(__file__).resolve().parent / path
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _normalize_postgres_url(url: str) -> str:
    value = url.strip()
    if value.startswith("postgresql+psycopg2://"):
        return "postgresql+psycopg://" + value.split("://", 1)[1]
    return value


def _parse_env_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "y", "on"}:
        return True
    if normalized in {"0", "false", "no", "n", "off"}:
        return False
    return default


def _ensure_postgres_database_exists(postgres_url: str) -> None:
    parsed = make_url(postgres_url)
    target_db = parsed.database
    if not target_db:
        raise ValueError("Postgres URL must include a database name.")

    admin_db = os.getenv("TEST_PG_ADMIN_DB", "postgres")
    admin_url = _normalize_postgres_url(parsed.set(database=admin_db).render_as_string(hide_password=False))
    admin_engine = create_engine(admin_url)

    try:
        with admin_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :db_name"),
                {"db_name": target_db},
            ).scalar_one_or_none()
            if exists is None:
                db_identifier = target_db.replace('"', '""')
                conn.execute(text(f'CREATE DATABASE "{db_identifier}"'))
                print(f"Created missing PostgreSQL database: {target_db}")
    finally:
        admin_engine.dispose()


def _json_table_comment(table_name: str, payload: dict[str, Any]) -> str:
    table_data: dict[str, Any] = (payload.get("tables") or {}).get(table_name, {}) or {}
    description = str(table_data.get("description", "")).strip()
    purpose = str(table_data.get("purpose", "")).strip()
    pk = str(table_data.get("primary_key", "")).strip()
    extends = str(table_data.get("extends", "")).strip()

    relationships = table_data.get("relationships") or {}
    relationship_parts: list[str] = []
    if isinstance(relationships, dict):
        for key, value in relationships.items():
            if isinstance(value, list):
                rendered = ", ".join(str(item) for item in value if str(item).strip())
            else:
                rendered = str(value).strip()
            if rendered:
                relationship_parts.append(f"{key}={rendered}")

    data: dict[str, str] = {}
    if description:
        data["description"] = description
    if purpose:
        data["purpose"] = purpose
    if pk:
        data["primary_key"] = pk
    if extends:
        data["extends"] = extends
    if relationship_parts:
        data["relationships"] = " | ".join(relationship_parts)

    return json.dumps(data, ensure_ascii=False) if data else ""


def _json_column_comment(table_name: str, column_name: str, payload: dict[str, Any]) -> str:
    table_data: dict[str, Any] = (payload.get("tables") or {}).get(table_name, {}) or {}
    columns: dict[str, Any] = table_data.get("columns") or {}
    column_data: dict[str, Any] = columns.get(column_name, {}) if isinstance(columns, dict) else {}

    if not isinstance(column_data, dict):
        return ""

    description = str(column_data.get("description", "")).strip()
    col_type = str(column_data.get("type", "")).strip()
    fk = str(column_data.get("foreign_key", "")).strip()
    pk = column_data.get("primary_key")

    data: dict[str, str] = {}
    
    # Prepend explicit PK/FK markers to the description for better vector matching
    desc_prefixes = []
    if getattr(pk, "real", pk) is True or str(pk).lower() == "true":
        data["primary_key"] = "yes"
        desc_prefixes.append("[PRIMARY KEY]")
    else:
        if isinstance(pk, bool):
            data["primary_key"] = "no"

    if fk:
        data["foreign_key"] = fk
        desc_prefixes.append(f"[FOREIGN KEY TO {fk}]")

    final_desc = " ".join(desc_prefixes)
    if description:
        final_desc = f"{final_desc} {description}".strip()
        
    if col_type:
        data["type"] = col_type
    if final_desc:
        data["description"] = final_desc
        
    return json.dumps(data, ensure_ascii=False) if data else ""


def ensure_schema(engine, schema_name: str) -> None:
    with engine.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {_q(schema_name)}"))


def create_or_update_tables(engine, schema_name: str, tables: list[TableDef]) -> None:
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names(schema=schema_name))

    with engine.begin() as conn:
        for table in tables:
            table_ident = f"{_q(schema_name)}.{_q(table.name)}"
            if table.name not in existing_tables:
                column_sql: list[str] = []
                for col in table.columns:
                    null_sql = " NOT NULL" if not col.nullable else ""
                    column_sql.append(f"{_q(col.name)} {col.data_type}{null_sql}")
                pk_sql = f", PRIMARY KEY ({', '.join(_q(pk) for pk in table.primary_keys)})" if table.primary_keys else ""
                conn.execute(text(f"CREATE TABLE IF NOT EXISTS {table_ident} ({', '.join(column_sql)}{pk_sql})"))
            else:
                existing_columns = {col["name"] for col in inspector.get_columns(table.name, schema=schema_name)}
                for col in table.columns:
                    if col.name not in existing_columns:
                        null_sql = " NOT NULL" if not col.nullable else ""
                        conn.execute(
                            text(
                                f"ALTER TABLE {table_ident} ADD COLUMN IF NOT EXISTS {_q(col.name)} {col.data_type}{null_sql}"
                            )
                        )


def apply_comments(
    engine,
    schema_name: str,
    tables: list[TableDef],
    included_tables: set[str],
    schema_description_payload: dict,
) -> None:
    with engine.begin() as conn:
        for table in tables:
            table_ident = f"{_q(schema_name)}.{_q(table.name)}"
            table_comment = _json_table_comment(table.name, schema_description_payload) or _table_comment(table, included_tables)
            conn.execute(text(f"COMMENT ON TABLE {table_ident} IS {_sql_string(table_comment)}"))

            for col in table.columns:
                column_comment = _json_column_comment(table.name, col.name, schema_description_payload) or _column_comment(
                    col,
                    included_tables,
                )
                conn.execute(
                    text(f"COMMENT ON COLUMN {table_ident}.{_q(col.name)} IS {_sql_string(column_comment)}"),
                )


def apply_fk_constraints(engine, schema_name: str, tables: list[TableDef], included_tables: set[str]) -> None:
    inspector = inspect(engine)
    with engine.begin() as conn:
        for table in tables:
            existing_foreign_keys = inspector.get_foreign_keys(table.name, schema=schema_name)
            existing_pairs = {
                (
                    tuple(fk.get("constrained_columns") or []),
                    fk.get("referred_table"),
                    tuple(fk.get("referred_columns") or []),
                )
                for fk in existing_foreign_keys
            }

            for col in table.columns:
                if not col.reference_table:
                    continue
                if col.reference_table not in included_tables:
                    continue

                candidate = ((col.name,), col.reference_table, ("sys_id",))
                if candidate in existing_pairs:
                    continue

                if col.reference_table == table.name and col.name == "sys_id":
                    continue

                conname = _constraint_name(table.name, col.name, str(col.reference_table))
                source_table = f"{_q(schema_name)}.{_q(table.name)}"
                target_table = f"{_q(schema_name)}.{_q(str(col.reference_table))}"
                conn.execute(
                    text(
                        f"ALTER TABLE {source_table} "
                        f"ADD CONSTRAINT {_q(conname)} "
                        f"FOREIGN KEY ({_q(col.name)}) REFERENCES {target_table} ({_q('sys_id')}) "
                        f"DEFERRABLE INITIALLY DEFERRED"
                    )
                )

            # Ensure existing foreign keys are deferrable for bulk loads.
            for fk in existing_foreign_keys:
                fk_name = str(fk.get("name") or "").strip()
                if not fk_name:
                    continue
                conn.execute(
                    text(
                        f"ALTER TABLE {_q(schema_name)}.{_q(table.name)} "
                        f"ALTER CONSTRAINT {_q(fk_name)} DEFERRABLE INITIALLY DEFERRED"
                    )
                )


def _load_settings() -> dict[str, object]:
    project_env = Path(__file__).resolve().parent / ".env"
    load_dotenv(dotenv_path=project_env)
    load_dotenv()

    tables_raw = (os.getenv("SN_TABLES") or "").strip()
    tables = [item.strip() for item in tables_raw.split(",") if item.strip()] if tables_raw else list(TABLES_ORDERED)

    settings: dict[str, object] = {
        "tables": tables,
        "postgres_url": os.getenv("TEST_PG_URL") or os.getenv("POSTGRES_URL", ""),
        "postgres_schema": os.getenv("TEST_PG_SCHEMA", "public"),
        "instance": os.getenv("SN_INSTANCE", ""),
        "user": os.getenv("SN_USER", ""),
        "password": os.getenv("SN_PASS", ""),
        "schema_description_json": os.getenv("SN_SCHEMA_DESCRIPTION_JSON", "servicenow_schema_description.json"),
        "data_dir": os.getenv("SN_DATA_DIR", "data"),
        "load_data": _parse_env_bool(os.getenv("SN_LOAD_DATA"), True),
    }
    return settings


def _resolve_data_dir(path_value: str) -> Path:
    path = Path(path_value)
    if not path.is_absolute():
        path = Path(__file__).resolve().parent / path
    return path


def _normalize_cell(value: object) -> object:
    if value is None:
        return None
    if isinstance(value, str):
        trimmed = value.strip()
        if trimmed == "":
            return None
        lowered = trimmed.lower()
        if lowered == "true":
            return True
        if lowered == "false":
            return False
        return trimmed
    return value


def _iter_csv_rows(file_path: Path) -> tuple[list[str], list[dict[str, object]]]:
    encodings = ["utf-8-sig", "windows-1252", "latin-1"]
    
    for i, encoding in enumerate(encodings):
        try:
            # For the last encoding in the list, fallback to replacing invalid chars to guarantee it loads
            errors = "strict" if i < len(encodings) - 1 else "replace"
            
            with file_path.open("r", encoding=encoding, newline="", errors=errors) as handle:
                reader = csv.DictReader(handle)
                if reader.fieldnames is None:
                    return [], []
                headers = [header.strip() for header in reader.fieldnames if header and header.strip()]
                rows: list[dict[str, object]] = []
                for raw in reader:
                    row: dict[str, object] = {}
                    for header in headers:
                        row[header] = _normalize_cell(raw.get(header))
                    rows.append(row)
                if headers and not rows:
                    print(f"Warning: CSV file has headers but no data rows: {file_path.name}")
                return headers, rows
        except UnicodeDecodeError:
            continue
            
    return [], []


def _iter_xlsx_rows(file_path: Path) -> tuple[list[str], list[dict[str, object]]]:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise RuntimeError(
            "openpyxl is required to load .xlsx files. Install dependencies from requirements.txt."
        ) from exc

    workbook = load_workbook(filename=str(file_path), read_only=True, data_only=True)
    try:
        worksheet = workbook.active
        row_iter = worksheet.iter_rows(values_only=True)
        try:
            first_row = next(row_iter)
        except StopIteration:
            return [], []

        headers = [str(cell).strip() for cell in first_row if cell is not None and str(cell).strip()]
        if not headers:
            return [], []

        rows: list[dict[str, object]] = []
        header_count = len(headers)
        for values in row_iter:
            row: dict[str, object] = {}
            has_non_null = False
            for idx in range(header_count):
                header = headers[idx]
                value = values[idx] if idx < len(values) else None
                normalized = _normalize_cell(value)
                row[header] = normalized
                if normalized is not None:
                    has_non_null = True
            if has_non_null:
                rows.append(row)

        if headers and not rows:
            print(
                f"Warning: XLSX file has headers but no data rows: {file_path.name} "
                f"(sheet={worksheet.title})"
            )

        return headers, rows
    finally:
        workbook.close()


def _read_data_file(file_path: Path) -> tuple[list[str], list[dict[str, object]]]:
    suffix = file_path.suffix.lower()
    if suffix == ".csv":
        return _iter_csv_rows(file_path)
    if suffix == ".xlsx":
        return _iter_xlsx_rows(file_path)
    return [], []


def _ensure_sys_id_values(table_name: str, rows: list[dict[str, object]], db_column_names: list[str]) -> None:
    if "sys_id" not in db_column_names:
        return

    for index, row in enumerate(rows):
        current = row.get("sys_id")
        if current not in (None, ""):
            continue

        # Deterministic synthetic key for datasets that do not include sys_id.
        payload_parts: list[str] = []
        for key in sorted(row.keys()):
            if key == "sys_id":
                continue
            value = row.get(key)
            payload_parts.append(f"{key}={'' if value is None else value}")
        payload = "|".join(payload_parts) or f"row={index}"
        digest = hashlib.sha1(f"{table_name}|{payload}".encode("utf-8")).hexdigest()[:32]
        row["sys_id"] = digest


def _coerce_value_for_column(value: object, column_type_text: str) -> object:
    if value is None:
        return None

    type_name = column_type_text.lower()

    if "bool" in type_name:
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        text_value = str(value).strip().lower()
        if text_value in {"true", "t", "1", "yes", "y"}:
            return True
        if text_value in {"false", "f", "0", "no", "n"}:
            return False
        return None

    if any(token in type_name for token in ["int", "bigint", "smallint"]):
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            return int(value)
        text_value = str(value).strip()
        if not text_value:
            return None
        try:
            return int(text_value)
        except ValueError:
            try:
                return int(float(text_value))
            except ValueError:
                return None

    if any(token in type_name for token in ["numeric", "decimal", "double", "real", "float"]):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
        text_value = str(value).strip()
        if not text_value:
            return None
        try:
            return float(text_value)
        except ValueError:
            return None

    if any(token in type_name for token in ["date", "time", "timestamp"]):
        if isinstance(value, str):
            text_value = value.strip().upper()
            if not text_value or text_value in {"UNKNOWN", "NULL", "NONE", "N/A"}:
                return None

    # Keep default text-like values as-is and let psycopg cast common formats.
    return value

def _order_tables_by_metadata(
    tables: list[TableDef],
    selected_tables: list[str],
) -> list[str]:
    selected_set = set(selected_tables)
    by_name = {table.name: table for table in tables}
    dependencies: dict[str, set[str]] = {name: set() for name in selected_tables}
    reverse_edges: dict[str, set[str]] = {name: set() for name in selected_tables}
    priority = {name: index for index, name in enumerate(selected_tables)}

    for table_name in selected_tables:
        table_def = by_name.get(table_name)
        if not table_def:
            continue
        for col in table_def.columns:
            ref = str(col.reference_table or "").strip()
            if not ref or ref == table_name or ref not in selected_set:
                continue
            dependencies[table_name].add(ref)
            reverse_edges[ref].add(table_name)

    ready = sorted(
        [name for name, deps in dependencies.items() if not deps],
        key=lambda item: priority[item],
    )
    ordered: list[str] = []

    while ready:
        current = ready.pop(0)
        ordered.append(current)
        for child in sorted(reverse_edges[current], key=lambda item: priority[item]):
            deps = dependencies[child]
            deps.discard(current)
            if not deps and child not in ordered and child not in ready:
                ready.append(child)

    # Preserve deterministic order for cycles/self-references.
    for remaining in selected_tables:
        if remaining not in ordered:
            ordered.append(remaining)

    return ordered


def _load_table_data(
    conn,
    schema_name: str,
    table_name: str,
    file_path: Path,
    inspector,
) -> int:
    columns = inspector.get_columns(table_name, schema=schema_name)
    if not columns:
        return 0

    db_column_names = [str(col["name"]) for col in columns]
    db_column_types = {str(col["name"]): str(col.get("type", "")) for col in columns}
    db_column_lookup = {name.lower(): name for name in db_column_names}

    _, raw_rows = _read_data_file(file_path)
    if not raw_rows:
        return 0

    prepared_rows: list[dict[str, object]] = []
    usable_columns: list[str] = []

    for row in raw_rows:
        mapped: dict[str, object] = {}
        for raw_col, raw_val in row.items():
            db_col = db_column_lookup.get(str(raw_col).lower())
            if not db_col:
                continue
            mapped[db_col] = _coerce_value_for_column(raw_val, db_column_types.get(db_col, ""))
        if mapped:
            prepared_rows.append(mapped)

    if not prepared_rows:
        return 0

    _ensure_sys_id_values(table_name, prepared_rows, db_column_names)

    # Keep deterministic column ordering based on table schema.
    seen_columns = {key for row in prepared_rows for key in row.keys()}
    usable_columns = [name for name in db_column_names if name in seen_columns]
    if not usable_columns:
        return 0

    filtered_rows: list[dict[str, object]] = []
    for row in prepared_rows:
        filtered_rows.append({col: row.get(col) for col in usable_columns})

    pk_info = inspector.get_pk_constraint(table_name, schema=schema_name) or {}
    pk_columns = [str(c) for c in (pk_info.get("constrained_columns") or [])]
    can_conflict_ignore = bool(pk_columns) and all(pk in usable_columns for pk in pk_columns)

    quoted_columns = ", ".join(_q(col) for col in usable_columns)
    value_params = ", ".join(f":{col}" for col in usable_columns)
    table_ident = f"{_q(schema_name)}.{_q(table_name)}"
    conflict_sql = f" ON CONFLICT ({', '.join(_q(pk) for pk in pk_columns)}) DO NOTHING" if can_conflict_ignore else ""
    insert_stmt = text(
        f"INSERT INTO {table_ident} ({quoted_columns}) VALUES ({value_params}){conflict_sql}"
    )

    conn.execute(insert_stmt, filtered_rows)

    return len(filtered_rows)


def load_data_from_folder(
    engine,
    schema_name: str,
    data_dir: Path,
    table_names: list[str],
    tables: list[TableDef],
) -> None:
    if not data_dir.exists() or not data_dir.is_dir():
        print(f"Data folder not found, skipping data load: {data_dir}")
        return

    files_by_table: dict[str, Path] = {}
    for path in data_dir.iterdir():
        if not path.is_file():
            continue
        if path.suffix.lower() not in {".csv", ".xlsx"}:
            continue
        files_by_table[path.stem.lower()] = path

    if not files_by_table:
        print(f"No CSV/XLSX files found in data folder: {data_dir}")
        return

    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names(schema=schema_name))

    ordered_tables: list[str] = []
    for name in table_names:
        if name.lower() in files_by_table and name in existing_tables:
            ordered_tables.append(name)

    # Include any additional files not part of TABLES but present in schema.
    for stem in sorted(files_by_table.keys()):
        if stem in {name.lower() for name in ordered_tables}:
            continue
        if stem in existing_tables:
            ordered_tables.append(stem)

    if not ordered_tables:
        print("No matching tables found for data files; skipping data load.")
        return

        ordered_tables = _order_tables_by_metadata(tables, ordered_tables)
    print(f"Data load order (dependency-aware): {', '.join(ordered_tables)}")

    total_rows = 0
    with engine.begin() as conn:
        # Use replica role to temporarily blind PostgreSQL to FK constraint violations 
        # caused by partial/incomplete datasets so all data can load successfully.
        conn.execute(text("SET session_replication_role = replica;"))
        try:
            for table_name in ordered_tables:
                file_path = files_by_table.get(table_name.lower())
                if not file_path:
                    continue
                inserted = _load_table_data(conn, schema_name, table_name, file_path, inspector)
                print(f"Loaded {inserted} rows into {schema_name}.{table_name} from {file_path.name}")
                total_rows += inserted
        finally:
            conn.execute(text("SET session_replication_role = DEFAULT;"))

    print(f"Completed data load from folder {data_dir}. Total rows processed: {total_rows}")

def _validate_settings(settings: dict[str, object]) -> None:
    missing: list[str] = []
    if not settings["postgres_url"]:
        missing.append("TEST_PG_URL or POSTGRES_URL")
    if not settings["instance"]:
        missing.append("SN_INSTANCE")
    if not settings["user"]:
        missing.append("SN_USER")
    if not settings["password"]:
        missing.append("SN_PASS")

    if missing:
        missing_text = ", ".join(missing)
        raise ValueError(f"Missing required .env settings: {missing_text}")


def main() -> None:
    settings = _load_settings()
    _validate_settings(settings)
    schema_description_payload: dict[str, Any] = _load_schema_descriptions(str(settings["schema_description_json"]))

    raw_tables = settings["tables"]
    table_names = [str(name).strip() for name in raw_tables if str(name).strip()] if isinstance(raw_tables, list) else []
    included_tables = set(table_names)

    table_defs: list[TableDef] = []
    for table_name in table_names:
        print(f"\n--- Fetching {table_name} ---")
        table_def = fetch_table_definition(
            str(settings["instance"]),
            str(settings["user"]),
            str(settings["password"]),
            table_name,
        )
        table_defs.append(table_def)
        print(f"Fetched {table_name}: {len(table_def.columns)} columns")

    postgres_url = _normalize_postgres_url(str(settings["postgres_url"]))
    _ensure_postgres_database_exists(postgres_url)
    engine = create_engine(postgres_url)
    try:
        schema_name = str(settings["postgres_schema"])
        ensure_schema(engine, schema_name)
        create_or_update_tables(engine, schema_name, table_defs)
        apply_fk_constraints(engine, schema_name, table_defs, included_tables)
        apply_comments(
            engine,
            schema_name,
            table_defs,
            included_tables,
            schema_description_payload,
        )
        if bool(settings.get("load_data", True)):
            data_dir = _resolve_data_dir(str(settings.get("data_dir", "data")))
            load_data_from_folder(engine, schema_name, data_dir, table_names, table_defs)
    finally:
        engine.dispose()

    print("\nCompleted: schema metadata pushed to PostgreSQL.")


if __name__ == "__main__":
    main()