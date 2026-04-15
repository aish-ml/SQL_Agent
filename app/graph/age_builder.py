from __future__ import annotations

from sqlalchemy import create_engine, text

from app.core.logging import get_logger
from app.core.models import RelationshipMetadata, TableMetadata

logger = get_logger(__name__)


class AgeGraphStore:
    def __init__(self, db_url: str, graph_name: str) -> None:
        self.engine = create_engine(db_url)
        self.graph_name = graph_name

    def init_graph(self) -> None:
        logger.info("Initializing AGE extension and graph '%s'", self.graph_name)
        with self.engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS age"))
            _prepare_age_session(conn)

            exists = conn.execute(
                text("SELECT 1 FROM ag_catalog.ag_graph WHERE name = :graph_name"),
                {"graph_name": self.graph_name},
            ).scalar_one_or_none()

            if exists is None:
                conn.execute(text(f"SELECT create_graph('{_escape(self.graph_name)}')"))
                logger.info("Created AGE graph '%s'", self.graph_name)
            else:
                logger.info("AGE graph '%s' already exists", self.graph_name)

    def upsert_table_nodes(self, tables: list[TableMetadata]) -> None:
        for table in tables:
            query = (
                "MERGE (t:Table {table_key: '"
                + _escape(table.table_key)
                + "'}) "
                "SET t.db='"
                + _escape(table.db_name)
                + "', "
                "t.schema='"
                + _escape(table.schema_name)
                + "', "
                "t.name='"
                + _escape(table.table_name)
                + "', "
                "t.rag_chunk_id='"
                + _escape(table.rag_chunk_id)
                + "', "
                "t.row_count_hint='"
                + _escape(str(table.row_count_hint) if table.row_count_hint is not None else "")
                + "'"
            )
            self._run_cypher(query)

    def upsert_edges(self, edges: list[RelationshipMetadata]) -> None:
        for edge in edges:
            query = (
                "MATCH (a:Table {table_key: '"
                + _escape(edge.source_key)
                + "'}), (b:Table {table_key: '"
                + _escape(edge.target_key)
                + "'}) "
                "MERGE (a)-[r:"
                + _escape_label(edge.relation_type)
                + "]->(b) "
                "SET r.source_columns='"
                + _escape(",".join(edge.source_columns))
                + "', "
                "r.target_columns='"
                + _escape(",".join(edge.target_columns))
                + "', "
                "r.cardinality_hint='"
                + _escape(edge.cardinality_hint)
                + "', "
                "r.confidence='"
                + _escape(f"{edge.confidence:.4f}")
                + "', "
                "r.explicit='"
                + _escape(str(edge.explicit).lower())
                + "'"
            )
            self._run_cypher(query)

    def related_tables(self, anchor_rag_chunk_ids: list[str], max_hops: int = 3) -> list[dict]:
        rows: list[dict] = []
        for rag_chunk_id in anchor_rag_chunk_ids:
            cypher = (
                "MATCH p=(a:Table {rag_chunk_id: '"
                + _escape(rag_chunk_id)
                + "'})-[*1.."
                + str(max_hops)
                + "]->(b:Table) "
                "RETURN a.rag_chunk_id AS anchor, b.rag_chunk_id AS related, length(p) AS hops"
            )
            rows.extend(self._run_cypher_return_rows(cypher, ["anchor", "related", "hops"]))
        return rows

    def related_table_edges(self, anchor_rag_chunk_ids: list[str], max_hops: int = 3) -> list[dict]:
        rows: list[dict] = []
        for rag_chunk_id in anchor_rag_chunk_ids:
            # We use [*1..max_hops] to find paths of variable length.
            # We use UNWIND relationships(p) to ensure every individual join 
            # in a multi-hop path is returned as a row of metadata for the LLM.
            cypher = (
                "MATCH p=(a:Table {rag_chunk_id: '" + _escape(rag_chunk_id) + "'})-[*1.." + str(max_hops) + "]->(b:Table) "
                "UNWIND relationships(p) AS r "
                "WITH startNode(r) AS src, endNode(r) AS tgt, r, a, b, length(p) AS p_length "
                "RETURN "
                "a.rag_chunk_id AS anchor, "
                "b.rag_chunk_id AS related, "
                "p_length AS hops, "
                "src.rag_chunk_id AS source_table, "
                "tgt.rag_chunk_id AS target_table, "
                "type(r) AS relation_type, "
                "r.source_columns AS source_columns, "
                "r.target_columns AS target_columns, "
                "r.cardinality_hint AS cardinality_hint, "
                "r.confidence AS confidence"
            )
            rows.extend(
                self._run_cypher_return_rows(
                    cypher,
                    [
                        "anchor",
                        "related",
                        "hops",
                        "source_table",
                        "target_table",
                        "relation_type",
                        "source_columns",
                        "target_columns",
                        "cardinality_hint",
                        "confidence",
                    ],
                )
            )
        return rows
    
    def _run_cypher(self, query: str) -> None:
        sql = text(
            f"SELECT * FROM cypher('{_escape(self.graph_name)}', $$ {query} $$) AS (result agtype)"
        )
        with self.engine.begin() as conn:
            _prepare_age_session(conn)
            conn.execute(sql)

    def _run_cypher_return_rows(self, query: str, aliases: list[str]) -> list[dict]:
        alias_sql = ", ".join(f"{name} agtype" for name in aliases)
        sql = text(
            f"SELECT * FROM cypher('{_escape(self.graph_name)}', $$ {query} $$) AS ({alias_sql})"
        )
        with self.engine.connect() as conn:
            _prepare_age_session(conn)
            rows = conn.execute(sql).mappings().all()

        cleaned: list[dict] = []
        for row in rows:
            cleaned.append({key: _strip_agtype(row[key]) for key in aliases})
        return cleaned


def _escape(value: str) -> str:
    return value.replace("'", "\\'")


def _escape_label(value: str) -> str:
    return "".join(ch for ch in value if ch.isalnum() or ch == "_") or "REL"


def _strip_agtype(value):
    if value is None:
        return None
    text_value = str(value)
    if text_value.endswith("::agtype"):
        text_value = text_value[: -len("::agtype")]
    return text_value.strip('"')


def _prepare_age_session(conn) -> None:
    conn.execute(text("LOAD 'age'"))
    conn.execute(text("SET search_path = ag_catalog, \"$user\", public"))
