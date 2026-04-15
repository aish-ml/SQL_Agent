from __future__ import annotations

from app.core.config import PipelineConfig
from app.graph.age_builder import AgeGraphStore
from app.storage.pgvector_store import PgVectorStore


def bootstrap_storage(config: PipelineConfig) -> None:
    vector_store = PgVectorStore(
        db_url=config.rag_store_url,
        table_name=config.vector_table,
        embedding_dim=config.embedding_dim,
    )
    vector_store.init_schema()

    graph_store = AgeGraphStore(config.rag_store_url, config.graph_name)
    graph_store.init_graph()
