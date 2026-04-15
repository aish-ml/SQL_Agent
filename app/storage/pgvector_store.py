from __future__ import annotations

import json
import logging

from sqlalchemy import create_engine, text

from app.core.models import ChunkRecord, RetrievalHit

logger = logging.getLogger(__name__)


class PgVectorStore:
    def __init__(self, db_url: str, table_name: str, embedding_dim: int) -> None:
        self.engine = create_engine(db_url)
        self.table_name = table_name
        self.embedding_dim = embedding_dim

    def init_schema(self) -> None:
        create_extension = text("CREATE EXTENSION IF NOT EXISTS vector")

        with self.engine.begin() as conn:
            conn.execute(create_extension)

            # Check if table exists and has a different vector dimension
            existing_dim = self._get_existing_vector_dim(conn)
            if existing_dim is not None and existing_dim != self.embedding_dim:
                logger.warning(
                    "Vector dimension mismatch: table '%s' has %d-dim vectors, "
                    "but config requires %d. Dropping and recreating table.",
                    self.table_name, existing_dim, self.embedding_dim,
                )
                conn.execute(text(f"DROP TABLE IF EXISTS {self.table_name} CASCADE"))

            create_table = text(
                f"""
                CREATE TABLE IF NOT EXISTS {self.table_name} (
                    chunk_id TEXT PRIMARY KEY,
                    rag_chunk_id TEXT NOT NULL,
                    chunk_type TEXT NOT NULL,
                    text_content TEXT NOT NULL,
                    metadata JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                    embedding vector({self.embedding_dim}) NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
            conn.execute(create_table)
            conn.execute(text(
                f"CREATE INDEX IF NOT EXISTS idx_{self.table_name}_rag_chunk_id ON {self.table_name}(rag_chunk_id)"
            ))
            conn.execute(text(
                f"CREATE INDEX IF NOT EXISTS idx_{self.table_name}_chunk_type ON {self.table_name}(chunk_type)"
            ))

    def _get_existing_vector_dim(self, conn) -> int | None:
        """Return the dimension of the existing vector column, or None if table doesn't exist."""
        result = conn.execute(
            text("""
                SELECT atttypmod
                FROM pg_attribute a
                JOIN pg_class c ON c.oid = a.attrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public'
                  AND c.relname = :table_name
                  AND a.attname = 'embedding'
                  AND a.attnum > 0
                  AND NOT a.attisdropped
            """),
            {"table_name": self.table_name},
        ).scalar_one_or_none()
        return int(result) if result is not None else None

    def upsert_chunks(self, chunks: list[ChunkRecord], embeddings: list[list[float]]) -> None:
        if len(chunks) != len(embeddings):
            raise ValueError("chunks and embeddings length mismatch")
        if not chunks:
            return

        statement = text(
            f"""
            INSERT INTO {self.table_name}
                (chunk_id, rag_chunk_id, chunk_type, text_content, metadata, embedding)
            VALUES
                (:chunk_id, :rag_chunk_id, :chunk_type, :text_content, CAST(:metadata AS jsonb), CAST(:embedding AS vector))
            ON CONFLICT (chunk_id)
            DO UPDATE SET
                rag_chunk_id = EXCLUDED.rag_chunk_id,
                chunk_type = EXCLUDED.chunk_type,
                text_content = EXCLUDED.text_content,
                metadata = EXCLUDED.metadata,
                embedding = EXCLUDED.embedding,
                updated_at = now()
            """
        )

        with self.engine.begin() as conn:
            for chunk, vector in zip(chunks, embeddings):
                conn.execute(
                    statement,
                    {
                        "chunk_id": chunk.chunk_id,
                        "rag_chunk_id": chunk.rag_chunk_id,
                        "chunk_type": chunk.chunk_type,
                        "text_content": chunk.text_content,
                        "metadata": json.dumps(chunk.metadata),
                        "embedding": _to_pgvector_literal(vector),
                    },
                )

    def similarity_search(
        self,
        query_embedding: list[float],
        top_k: int,
        chunk_types: list[str] | None = None,
    ) -> list[RetrievalHit]:
        where_clauses = ["1=1"]
        params: dict[str, object] = {
            "embedding": _to_pgvector_literal(query_embedding),
            "top_k": top_k,
        }

        if chunk_types:
            placeholders = []
            for index, value in enumerate(chunk_types):
                key = f"chunk_type_{index}"
                params[key] = value
                placeholders.append(f":{key}")
            where_clauses.append(f"chunk_type IN ({', '.join(placeholders)})")

        query = text(
            f"""
            SELECT
                chunk_id,
                rag_chunk_id,
                chunk_type,
                text_content,
                metadata,
                1 - (embedding <=> CAST(:embedding AS vector)) AS score
            FROM {self.table_name}
            WHERE {' AND '.join(where_clauses)}
            ORDER BY embedding <=> CAST(:embedding AS vector)
            LIMIT :top_k
            """
        )

        hits: list[RetrievalHit] = []
        with self.engine.connect() as conn:
            rows = conn.execute(query, params).mappings().all()
            for row in rows:
                hits.append(
                    RetrievalHit(
                        chunk_id=row["chunk_id"],
                        rag_chunk_id=row["rag_chunk_id"],
                        chunk_type=row["chunk_type"],
                        text_content=row["text_content"],
                        metadata=row["metadata"],
                        score=float(row["score"]),
                        source="vector",
                    )
                )
        return hits

    def get_table_chunks(self, rag_chunk_ids: list[str]) -> list[RetrievalHit]:
            """Directly fetches the [table] chunks for a specific list of tables bypassing vector search."""
            if not rag_chunk_ids:
                return []
                
            # Create placeholders for the IN clause to prevent SQL injection
            placeholders = ", ".join(f":id_{i}" for i in range(len(rag_chunk_ids)))
            params = {f"id_{i}": tid for i, tid in enumerate(rag_chunk_ids)}
            
            query = text(f"""
                SELECT 
                    chunk_id, 
                    rag_chunk_id, 
                    chunk_type, 
                    text_content, 
                    metadata,
                    1.0 AS score
                FROM {self.table_name}
                WHERE chunk_type = 'table' AND rag_chunk_id IN ({placeholders})
            """)
            
            hits: list[RetrievalHit] = []
            with self.engine.connect() as conn:
                rows = conn.execute(query, params).mappings().all()
                for row in rows:
                    hits.append(
                        RetrievalHit(
                            chunk_id=row["chunk_id"],
                            rag_chunk_id=row["rag_chunk_id"],
                            chunk_type=row["chunk_type"],
                            text_content=row["text_content"],
                            metadata=row["metadata"],
                            score=float(row["score"]),
                            source="exact_match",
                        )
                    )
            return hits

def _to_pgvector_literal(vector: list[float]) -> str:
    return "[" + ",".join(f"{value:.8f}" for value in vector) + "]"
