from __future__ import annotations

import time

from app.core.config import PipelineConfig, load_descriptions, load_pipeline_config
from app.core.logging import get_logger
from app.core.models import ChunkRecord, RelationshipMetadata
from app.embeddings.embedder import Embedder
from app.graph.age_builder import AgeGraphStore
from app.graph.cross_db_inference import infer_cross_db_edges
from app.ingest.chunking.chunk_builder import (
    build_column_chunks,
    build_semantic_chunk,
    build_table_chunk,
)
from app.ingest.descriptions.description_store import DescriptionStore
from app.ingest.inspectors.sqlalchemy_inspector import inspect_sources
from app.storage.pgvector_store import PgVectorStore

logger = get_logger(__name__)


def run_full_ingestion(config: PipelineConfig, descriptions_payload: dict) -> dict:
    started_at = time.perf_counter()
    logger.info("[1/7] Starting ingestion pipeline")

    descriptions = DescriptionStore(descriptions_payload)
    logger.info("[2/7] Inspecting source schemas")
    inspect_started = time.perf_counter()
    tables = inspect_sources(config.sources)
    logger.info(
        "[2/7] Completed inspection: discovered %s tables in %.2fs",
        len(tables),
        time.perf_counter() - inspect_started,
    )

    all_chunks: list[ChunkRecord] = []
    explicit_edges: list[RelationshipMetadata] = []

    logger.info("[3/7] Building table/column/semantic chunks")
    chunk_started = time.perf_counter()
    explicit_edges.extend(rel for table in tables for rel in table.relationships)
    
    from app.ingest.chunking.chunk_builder import _relationships_from_column_comments
    for table in tables:
        for column in table.columns:
            if not column.description:
                column.description = descriptions.column_description(table.table_key, column.name)
        explicit_edges.extend(_relationships_from_column_comments(table))

    inferred_edges = infer_cross_db_edges(tables)
    all_edges = explicit_edges + inferred_edges

    for table in tables:
        all_chunks.append(build_table_chunk(table, descriptions, all_edges))
        all_chunks.extend(build_column_chunks(table))
        semantic_chunk = build_semantic_chunk(table, descriptions)
        if semantic_chunk is not None:
            all_chunks.append(semantic_chunk)
    logger.info(
        "[3/7] Completed chunk build: %s chunks | explicit edges=%s | inferred edges=%s in %.2fs",
        len(all_chunks),
        len(explicit_edges),
        len(inferred_edges),
        time.perf_counter() - chunk_started,
    )

    logger.info("[4/7] Loading embedding model and encoding %s chunks", len(all_chunks))
    embed_started = time.perf_counter()
    embedder = Embedder(
        model_name=config.embedding_model,
        provider=config.embedding_provider,
        api_key_env=config.openai_api_key_env,
        openai_base_url=config.openai_base_url,
    )
    vectors = embedder.embed_documents([chunk.text_content for chunk in all_chunks])
    logger.info(
        "[4/7] Completed embedding generation: %s vectors in %.2fs",
        len(vectors),
        time.perf_counter() - embed_started,
    )

    logger.info("[5/7] Initializing pgvector schema and upserting chunks")
    vector_started = time.perf_counter()
    vector_store = PgVectorStore(
        db_url=config.rag_store_url,
        table_name=config.vector_table,
        embedding_dim=config.embedding_dim,
    )
    vector_store.init_schema()
    vector_store.upsert_chunks(all_chunks, vectors)
    logger.info(
        "[5/7] Completed vector upsert in %.2fs",
        time.perf_counter() - vector_started,
    )

    logger.info("[6/7] Initializing AGE graph and upserting graph entities")
    graph_started = time.perf_counter()
    graph_store = AgeGraphStore(config.rag_store_url, config.graph_name)
    try:
        graph_store.init_graph()
        graph_store.upsert_table_nodes(tables)
        graph_store.upsert_edges(all_edges)
    except Exception:
        logger.exception(
            "[6/7] AGE graph stage failed after vector upsert. "
            "Your vector data is already stored; install/enable AGE to complete graph ingestion."
        )
        raise
    logger.info(
        "[6/7] Completed graph upsert in %.2fs",
        time.perf_counter() - graph_started,
    )

    logger.info("[7/7] Ingestion pipeline completed in %.2fs", time.perf_counter() - started_at)

    return {
        "tables": len(tables),
        "chunks": len(all_chunks),
        "explicit_edges": len(explicit_edges),
        "inferred_edges": len(inferred_edges),
    }


def run_incremental_ingestion(config: PipelineConfig, descriptions_payload: dict) -> dict:
    logger.info("Incremental mode currently reuses full ingestion pipeline")
    return run_full_ingestion(config, descriptions_payload)


def run_ingestion(
    config_path: str,
    descriptions_path: str | None = None,
    mode: str = "full",
) -> dict:
    config = load_pipeline_config(config_path)
    descriptions = load_descriptions(descriptions_path) if descriptions_path else {}
    if mode == "incremental":
        return run_incremental_ingestion(config, descriptions)
    return run_full_ingestion(config, descriptions)
