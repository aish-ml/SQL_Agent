from __future__ import annotations

from typing import Any, TypedDict
from dataclasses import asdict
import json
import re

from app.core.config import PipelineConfig
from app.core.logging import get_logger
from app.core.models import RetrievalHit, SqlAgentResponse
from app.embeddings.embedder import Embedder
from app.graph.age_builder import AgeGraphStore
from app.query.response_builder import build_query_response
from app.query.sql_guard import (
    clean_sql_text,
    detect_cross_source_reference,
    detect_possible_fk_name_filter,
    enforce_limit,
    validate_read_only_sql,
)
from app.query.sql_llm import OpenAISqlGenerator
from app.storage.pgvector_store import PgVectorStore
from app.query.reranker import SqlReranker

logger = get_logger(__name__)

# Column name patterns that indicate human-readable / display columns worth keeping in skeleton DDL
_SKELETON_KEEP_PATTERNS = re.compile(
    r"(name|label|title|display|number|short_description)", re.IGNORECASE
)


def _skeleton_ddl(full_ddl: str) -> str:
    """Extract a minimal DDL with only PK, FK, and human-readable columns.

    Given a full ``CREATE TABLE ... (col1 ..., col2 ..., ...)`` string,
    return a trimmed version keeping only the columns that are structurally
    essential for joins (PRIMARY KEY / REFERENCES) or provide human-readable
    context (name, label, title, display, number, short_description).
    """
    if not full_ddl or "(" not in full_ddl:
        return full_ddl

    # Split header ("CREATE TABLE ...") from column block
    paren_start = full_ddl.index("(")
    header = full_ddl[:paren_start].strip()

    # Find the matching closing paren
    paren_end = full_ddl.rfind(")")
    if paren_end <= paren_start:
        return full_ddl

    col_block = full_ddl[paren_start + 1 : paren_end]

    kept: list[str] = []
    for line in col_block.split(","):
        stripped = line.strip()
        if not stripped:
            continue

        # Always keep PK and FK columns
        upper = stripped.upper()
        if "PRIMARY KEY" in upper or "REFERENCES" in upper:
            kept.append(stripped)
            continue

        # Keep columns whose name matches human-readable patterns
        # Column name is the first token in the line
        col_name = stripped.split()[0] if stripped.split() else ""
        if _SKELETON_KEEP_PATTERNS.search(col_name):
            kept.append(stripped)

    if not kept:
        return full_ddl  # safety: if nothing matched, return original

    return f"{header} ({', '.join(kept)});"


class SqlQueryState(TypedDict):
    query: str
    query_embedding: list[float]
    vector_hits: list[RetrievalHit]
    graph_hits: list[RetrievalHit]
    ranked: list[dict[str, Any]]
    filtered_ranked: list[dict[str, Any]]
    selected_db: str
    sql_context: str
    sql_draft: str
    sql: str
    warnings: list[str]
    response: SqlAgentResponse


def run_sql_query_flow(config: PipelineConfig, user_query: str) -> SqlAgentResponse:
    try:
        from langgraph.graph import END, StateGraph
    except ImportError as exc:
        raise ImportError("langgraph is required for SQL query orchestration") from exc

    sql_generator = OpenAISqlGenerator(config)
    embedder = Embedder(
        model_name=config.embedding_model,
        provider=config.embedding_provider,
        api_key_env=config.openai_api_key_env,
        openai_base_url=config.openai_base_url,
    )
    vector_store = PgVectorStore(
        db_url=config.rag_store_url,
        table_name=config.vector_table,
        embedding_dim=config.embedding_dim,
    )
    graph_store = AgeGraphStore(config.rag_store_url, config.graph_name)

    reranker = SqlReranker()

    def embed_query(state: SqlQueryState) -> dict[str, Any]:
        return {"query_embedding": embedder.embed_query(state["query"])}

    def retrieve_vector(state: SqlQueryState) -> dict[str, Any]:
        # Bucket 1: Top 12 Tables and Semantic Contexts
        table_semantic_hits = vector_store.similarity_search(
            state["query_embedding"],
            top_k=config.top_k,
            chunk_types=["table", "semantic"]
        )
        
        # Bucket 2: Top 50 Columns (The Index Cards)
        column_hits = vector_store.similarity_search(
            state["query_embedding"],
            top_k=config.top_k * 5,
            chunk_types=["column"]
        )

        print(json.dumps([asdict(hit) for hit in table_semantic_hits + column_hits], indent=4, sort_keys=True))

        return {"vector_hits": table_semantic_hits + column_hits}

    def traverse_graph(state: SqlQueryState) -> dict[str, Any]:
        anchors = []
        for hit in state["vector_hits"]:
            if hit.rag_chunk_id not in anchors:
                anchors.append(hit.rag_chunk_id)

        try:
            rows = graph_store.related_table_edges(anchors, max_hops=3)
        except Exception:
            logger.exception("Graph traversal failed; continuing with vector-only results")
            return {"graph_hits": []}

        graph_hits: list[RetrievalHit] = []

        # Deduplicate graph hits by edge-level join signature.
        best_by_edge: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        for index, row in enumerate(rows):
            related = str(row.get("related", ""))
            if not related:
                continue

            hops_raw = row.get("hops") or "1"
            try:
                hops = int(hops_raw)
            except (TypeError, ValueError):
                hops = 1

            source_table = str(row.get("source_table") or row.get("anchor") or "")
            target_table = str(row.get("target_table") or related)
            relation_type = str(row.get("relation_type") or "REL")
            source_columns = str(row.get("source_columns") or "")
            target_columns = str(row.get("target_columns") or "")
            edge_key = (source_table, target_table, source_columns, target_columns)

            if edge_key not in best_by_edge or hops < int(best_by_edge[edge_key]["hops"]):
                best_by_edge[edge_key] = {
                    "anchor": row.get("anchor"),
                    "related": related,
                    "hops": hops,
                    "index": index,
                    "source_table": source_table,
                    "target_table": target_table,
                    "relation_type": relation_type,
                    "source_columns": source_columns,
                    "target_columns": target_columns,
                    "cardinality_hint": str(row.get("cardinality_hint") or "unknown"),
                    "confidence": str(row.get("confidence") or ""),
                }

        for _, data in best_by_edge.items():
            related = str(data["related"])
            hops = data["hops"]
            index = data["index"]
            relation_type = data["relation_type"]
            source_table = data["source_table"]
            target_table = data["target_table"]
            source_columns = data["source_columns"]
            target_columns = data["target_columns"]
            cardinality_hint = data["cardinality_hint"]
            confidence = data["confidence"]

            join_text = (
                f"Graph edge {relation_type}: {source_table}({source_columns or '?'}) "
                f"-> {target_table}({target_columns or '?'})"
            )
            if cardinality_hint:
                join_text += f", cardinality={cardinality_hint}"
            if confidence:
                join_text += f", confidence={confidence}"

            graph_hits.append(
                RetrievalHit(
                    chunk_id=f"graph:{index}:{related}",
                    rag_chunk_id=related,
                    chunk_type="graph_relation",
                    text_content=join_text,
                    metadata={
                        "anchor": data["anchor"],
                        "hops": hops,
                        "source_table": source_table,
                        "target_table": target_table,
                        "relation_type": relation_type,
                        "source_columns": source_columns,
                        "target_columns": target_columns,
                        "cardinality_hint": cardinality_hint,
                        "confidence": confidence,
                    },
                    score=1.0 / max(hops, 1),
                    source="graph",
                )
            )

        print("Graph hits: %d edges discovered", json.dumps([asdict(hit) for hit in graph_hits], indent=4, sort_keys=True))

        return {"graph_hits": graph_hits}

    def rerank_results(state: SqlQueryState) -> dict[str, Any]:
        combined_hits = state["vector_hits"] + state["graph_hits"]
        unique_hits = {h.chunk_id: h for h in combined_hits}.values()
        
        reranked_chunks = reranker.rerank(state["query"], list(unique_hits))
        
        table_map = {}
        for hit in reranked_chunks:
            tid = hit.rag_chunk_id
            if tid not in table_map:
                table_map[tid] = []
            table_map[tid].append(hit)
            
        sorted_table_ids = sorted(
            table_map.keys(),
            key=lambda tid: max(c.score for c in table_map[tid]),
            reverse=True
        )
        
        # Pass ALL tables through — Anchor/Bridge split happens in build_context
        final_ranked = []
        for tid in sorted_table_ids:
            chunks = table_map[tid]
            chunks.sort(key=lambda x: x.score, reverse=True)
            
            final_ranked.append({
                "rag_chunk_id": tid,
                "score": chunks[0].score,
                "evidence": [
                    {
                        "source": c.source,
                        "chunk_type": c.chunk_type,
                        "score": c.score,
                        "text_content": c.text_content,
                        "metadata": c.metadata,
                        "chunk_id": c.chunk_id
                    } for c in chunks
                ]
            })
            
        return {"ranked": final_ranked}

    def select_source(state: SqlQueryState) -> dict[str, Any]:
        db_scores: dict[str, float] = {}
        for item in state["ranked"]:
            rag_chunk_id = item["rag_chunk_id"]
            inferred_db = rag_chunk_id.split(".", 1)[0] if "." in rag_chunk_id else ""

            db_name = inferred_db
            for evidence_item in item.get("evidence", []):
                metadata = evidence_item.get("metadata") or {}
                db_name = metadata.get("db") or db_name
                if db_name:
                    break

            if not db_name:
                continue
            db_scores[db_name] = db_scores.get(db_name, 0.0) + float(item.get("score", 0.0))

        warnings = list(state["warnings"])
        if db_scores:
            selected_db = max(db_scores.items(), key=lambda pair: pair[1])[0]
            if config.sql_single_source_only and len(db_scores) > 1:
                warnings.append(
                    "Retrieved evidence spans multiple source databases; SQL generation is restricted to highest-score source."
                )
        elif config.sources:
            selected_db = config.sources[0].name
            warnings.append(
                f"Could not infer source from retrieval evidence; defaulting to configured source. The SQL may be less reliable."
            )
        else:
            selected_db = "unknown"
            warnings.append("No configured sources found; SQL may be less reliable")

        filtered_ranked: list[dict[str, Any]] = []
        for item in state["ranked"]:
            rag_chunk_id = item["rag_chunk_id"]
            item_db = rag_chunk_id.split(".", 1)[0] if "." in rag_chunk_id else ""
            if item_db == selected_db:
                filtered_ranked.append(item)

        if not filtered_ranked:
            filtered_ranked = state["ranked"]

        return {
            "selected_db": selected_db,
            "warnings": warnings,
            "filtered_ranked": filtered_ranked,
        }

    def build_context(state: SqlQueryState) -> dict[str, Any]:
        selected_tables = state["ranked"]
        table_ids = [t["rag_chunk_id"] for t in selected_tables]
        
        # Authoritative Fetch: Get master chunks (contains the DDL we baked in metadata)
        master_table_hits = vector_store.get_table_chunks(table_ids)
        master_map = {m.rag_chunk_id: m for m in master_table_hits}

        def clean(text: str) -> str:
            if not text: return ""
            return re.sub(r'\s+', ' ', text.replace('\n', ' ')).strip()

        # --- Anchor / Bridge Classification ---
        anchor_count = config.sql_anchor_count
        max_bridges = config.sql_max_bridge_tables
        anchor_tables = selected_tables[:anchor_count]
        bridge_tables = selected_tables[anchor_count:anchor_count + max_bridges]

        anchor_ids = {t["rag_chunk_id"] for t in anchor_tables}
        bridge_ids = {t["rag_chunk_id"] for t in bridge_tables}

        logger.info(
            "Context split: %d anchors %s, %d bridges %s",
            len(anchor_tables), sorted(anchor_ids),
            len(bridge_tables), sorted(bridge_ids),
        )

        # Build Global Join Plan from ALL graph evidence
        join_blueprint = []
        seen_joins = set()
        for item in selected_tables[:anchor_count + max_bridges]:
            for ev in item["evidence"]:
                if ev["chunk_type"] == "graph_relation":
                    content = clean(ev["text_content"])
                    if content not in seen_joins:
                        join_blueprint.append(content)
                        seen_joins.add(content)

        # Start the dense context string
        ctx = [f"DB:{state['selected_db']}", "JOINS:"]
        ctx.append(" ".join(join_blueprint) if join_blueprint else "none")

        # --- ANCHORS: Full DDL + DOC + Clues ---
        ctx.append("ANCHORS:")
        for table_data in anchor_tables:
            tid = table_data["rag_chunk_id"]
            master = master_map.get(tid)
            if not master:
                continue

            full_txt = master.text_content
            doc_part = full_txt.split("Columns:")[0] if "Columns:" in full_txt else full_txt
            
            t_block = f"TABLE:{tid} DOC:{clean(doc_part)} DDL:{clean(master.metadata.get('schema_ddl', ''))}"
            
            clues = []
            for ev in table_data["evidence"]:
                if ev["chunk_type"] in ("column", "semantic") and ev["chunk_id"] != master.chunk_id:
                    clues.append(f"[{ev['chunk_type']}]{clean(ev['text_content'])}")
            
            if clues:
                t_block += f" CLUES:{' '.join(clues)}"
            
            ctx.append(t_block)

        # --- BRIDGES: Skeleton DDL + Clues ---
        if bridge_tables:
            ctx.append("BRIDGES:")
            for table_data in bridge_tables:
                tid = table_data["rag_chunk_id"]
                master = master_map.get(tid)
                if not master:
                    continue

                full_ddl = master.metadata.get("schema_ddl", "")
                skeleton = _skeleton_ddl(full_ddl)
                
                clues = []
                for ev in table_data["evidence"]:
                    if ev["chunk_type"] in ("column", "semantic") and ev["chunk_id"] != master.chunk_id:
                        clues.append(f"[{ev['chunk_type']}]{clean(ev['text_content'])}")
                        
                t_block = f"BRIDGE:{tid}"
                if skeleton:
                    t_block += f" DDL:{clean(skeleton)}"
                if clues:
                    t_block += f" CLUES:{' '.join(clues)}"
                
                if skeleton or clues:
                    ctx.append(t_block.strip())

        # Join the entire context into one single line
        dense_context = " ".join(ctx)
        return {"sql_context": dense_context}
    
    def generate_sql(state: SqlQueryState) -> dict[str, Any]:
        sql_draft = sql_generator.generate_sql(
            user_query=state["query"],
            selected_db=state["selected_db"],
            sql_context=state["sql_context"],
            default_limit=config.sql_default_limit,
        )
        return {"sql_draft": sql_draft}

    def validate_sql(state: SqlQueryState) -> dict[str, Any]:
        warnings = list(state["warnings"])
        sql = clean_sql_text(state["sql_draft"])
        sql = enforce_limit(sql, config.sql_default_limit)
        warnings.extend(validate_read_only_sql(sql))
        if config.sql_single_source_only:
            warnings.extend(detect_cross_source_reference(sql, state["selected_db"]))
        warnings.extend(detect_possible_fk_name_filter(sql))
        return {
            "sql": sql,
            "warnings": warnings,
        }

    def format_response(state: SqlQueryState) -> dict[str, Any]:
        retrieval_response = build_query_response(state["query"], state["filtered_ranked"])
        response = SqlAgentResponse(
            query=state["query"],
            selected_db=state["selected_db"],
            sql=state["sql"],
            primary_tables=retrieval_response.primary_tables,
            related_tables=retrieval_response.related_tables,
            evidence=retrieval_response.evidence,
            warnings=state["warnings"],
        )
        return {"response": response}

    graph = StateGraph(SqlQueryState)
    graph.add_node("embed_query", embed_query)
    graph.add_node("retrieve_vector", retrieve_vector)
    graph.add_node("traverse_graph", traverse_graph)
    graph.add_node("rerank_results", rerank_results)
    graph.add_node("select_source", select_source)
    graph.add_node("build_context", build_context)
    graph.add_node("generate_sql", generate_sql)
    graph.add_node("validate_sql", validate_sql)
    graph.add_node("format_response", format_response)

    graph.set_entry_point("embed_query")
    graph.add_edge("embed_query", "retrieve_vector")
    graph.add_edge("retrieve_vector", "traverse_graph")
    graph.add_edge("traverse_graph", "rerank_results")
    graph.add_edge("rerank_results", "select_source")
    graph.add_edge("select_source", "build_context")
    graph.add_edge("build_context", "generate_sql")
    graph.add_edge("generate_sql", "validate_sql")
    graph.add_edge("validate_sql", "format_response")
    graph.add_edge("format_response", END)

    app = graph.compile()
    output = app.invoke(
        SqlQueryState(
            query=user_query,
            query_embedding=[],
            vector_hits=[],
            graph_hits=[],
            ranked=[],
            filtered_ranked=[],
            selected_db="",
            sql_context="",
            sql_draft="",
            sql="",
            warnings=[],
            response=SqlAgentResponse(
                query=user_query,
                selected_db="",
                sql="",
                primary_tables=[],
                related_tables=[],
                evidence=[],
                warnings=[],
            ),
        )
    )
    return output["response"]
