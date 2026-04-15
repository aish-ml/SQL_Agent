from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class DescriptionStore:
    payload: dict

    def table_description(self, table_key: str) -> str:
        return str((self.payload.get("tables", {}) or {}).get(table_key, "")).strip()

    def table_semantic(self, table_key: str) -> str:
        return str((self.payload.get("semantic", {}) or {}).get(table_key, "")).strip()

    def column_description(self, table_key: str, column_name: str) -> str:
        key = f"{table_key}.{column_name}"
        return str((self.payload.get("columns", {}) or {}).get(key, "")).strip()
