from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import json
import os

from dotenv import load_dotenv
import yaml


load_dotenv()


@dataclass(slots=True)
class DatabaseSourceConfig:
    name: str
    sqlalchemy_url: str
    include_schemas: list[str] = field(default_factory=list)


@dataclass(slots=True)
class PipelineConfig:
    rag_store_url: str
    graph_name: str = "rag_graph"
    vector_table: str = "rag_chunks"
    embedding_provider: str = "huggingface"
    embedding_model: str = "all-MiniLM-L6-v2"
    embedding_dim: int = 384
    top_k: int = 12
    sql_model: str = "gpt-5.4-mini"
    sql_temperature: float = 0.0
    sql_max_tokens: int = 4000
    sql_default_limit: int = 200
    sql_max_context_tables: int = 8
    sql_max_evidence: int = 20
    sql_anchor_count: int = 5
    sql_max_bridge_tables: int = 20
    sql_single_source_only: bool = True
    openai_api_key_env: str = "OPENAI_API_KEY"
    openai_base_url: str = "https://api.openai.com/v1"
    sources: list[DatabaseSourceConfig] = field(default_factory=list)


def _env_or_payload(payload: dict[str, Any], env_name: str, payload_key: str, default: Any) -> Any:
    value = os.getenv(env_name)
    if value is not None and value.strip() != "":
        return value
    return payload.get(payload_key, default)


def _env_value(env_name: str) -> str | None:
    value = os.getenv(env_name)
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _default_embedding_model(provider: str) -> str:
    if provider == "openai":
        return "text-embedding-3-large"
    return "BAAI/bge-m3"


def _default_embedding_dim(provider: str, model_name: str) -> int:
    normalized_model = model_name.strip().lower()
    if provider == "openai":
        if "text-embedding-3-large" in normalized_model:
            return 3072
        return 1536
    if "bge-m3" in normalized_model:
        return 1024
    if "all-minilm-l6-v2" in normalized_model:
        return 384
    return 384


def _infer_embedding_provider(model_name: str) -> str:
    normalized_model = model_name.strip().lower()
    if normalized_model.startswith("text-embedding-"):
        return "openai"
    return "huggingface"


def load_pipeline_config(path: str | Path) -> PipelineConfig:
    config_path = Path(path)
    payload = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    provider_env = _env_value("EMBEDDING_PROVIDER")
    model_env = _env_value("EMBEDDING_MODEL")
    dim_env = _env_value("EMBEDDING_DIM")

    payload_provider = str(payload.get("embedding_provider", "")).strip().lower()
    provider = provider_env or payload_provider
    if not provider:
        provider = _infer_embedding_provider(model_env or str(payload.get("embedding_model", "")))
    provider = provider.lower()

    if model_env:
        model_name = model_env
    elif provider_env:
        model_name = _default_embedding_model(provider)
    else:
        model_name = str(payload.get("embedding_model", _default_embedding_model(provider))).strip()

    if dim_env:
        embedding_dim = int(dim_env)
    elif provider_env or model_env:
        embedding_dim = _default_embedding_dim(provider, model_name)
    else:
        embedding_dim = int(payload.get("embedding_dim", _default_embedding_dim(provider, model_name)))

    source_configs = [
        DatabaseSourceConfig(
            name=item["name"],
            sqlalchemy_url=item["sqlalchemy_url"],
            include_schemas=item.get("include_schemas", []),
        )
        for item in payload.get("sources", [])
    ]

    return PipelineConfig(
        rag_store_url=payload["rag_store_url"],
        graph_name=payload.get("graph_name", "rag_graph"),
        vector_table=payload.get("vector_table", "rag_chunks"),
        embedding_provider=provider,
        embedding_model=model_name,
        embedding_dim=embedding_dim,
        top_k=int(payload.get("top_k", 12)),
        sql_model=payload.get("sql_model", "gpt-5.4-mini"),
        sql_temperature=float(payload.get("sql_temperature", 0.0)),
        sql_max_tokens=int(payload.get("sql_max_tokens", 700)),
        sql_default_limit=int(payload.get("sql_default_limit", 200)),
        sql_max_context_tables=int(payload.get("sql_max_context_tables", 8)),
        sql_max_evidence=int(payload.get("sql_max_evidence", 20)),
        sql_anchor_count=int(payload.get("sql_anchor_count", 5)),
        sql_max_bridge_tables=int(payload.get("sql_max_bridge_tables", 20)),
        sql_single_source_only=bool(payload.get("sql_single_source_only", True)),
        openai_api_key_env=payload.get("openai_api_key_env", "OPENAI_API_KEY"),
        openai_base_url=str(
            _env_or_payload(payload, "OPENAI_BASE_URL", "openai_base_url", "https://api.openai.com/v1")
        ).rstrip("/"),
        sources=source_configs,
    )


def load_descriptions(path: str | Path) -> dict[str, Any]:
    data_path = Path(path)
    if not data_path.exists():
        return {}
    return json.loads(data_path.read_text(encoding="utf-8"))
