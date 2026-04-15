from __future__ import annotations

from typing import Any, TypedDict

from app.core.config import PipelineConfig
from app.core.logging import get_logger
from app.core.models import QueryResponse, RetrievalHit
from app.embeddings.embedder import Embedder
from app.graph.age_builder import AgeGraphStore
from app.query.ranking import merge_and_rank
from app.query.response_builder import build_query_response
from app.storage.pgvector_store import PgVectorStore

logger = get_logger(__name__)


class QueryState(TypedDict):
    query: str
    query_embedding: list[float]
    vector_hits: list[RetrievalHit]
    graph_hits: list[RetrievalHit]
    ranked: list[dict[str, Any]]
    response: QueryResponse


def run_query_flow(config: PipelineConfig, user_query: str) -> QueryResponse:
    try:
        from langgraph.graph import END, StateGraph
    except ImportError as exc:
        raise ImportError("langgraph is required for query orchestration") from exc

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

    def embed_query(state: QueryState) -> dict[str, Any]:
        return {"query_embedding": embedder.embed_query(state["query"])}

    def retrieve_vector(state: QueryState) -> dict[str, Any]:
        vector_hits = vector_store.similarity_search(
            state["query_embedding"],
            top_k=config.top_k * 2,
            chunk_types=["table", "column", "semantic", "join_path"],
        )
        return {"vector_hits": vector_hits}

    def traverse_graph(state: QueryState) -> dict[str, Any]:
        anchors = []
        for hit in state["vector_hits"]:
            if hit.rag_chunk_id not in anchors:
                anchors.append(hit.rag_chunk_id)
            # if len(anchors) >= 5:
            #     break

        logger.info("Running graph traversal for %s anchor tables", len(anchors))
        try:
            rows = graph_store.related_tables(anchors, max_hops=3)
        except Exception:
            logger.exception(
                "Graph traversal failed; continuing with vector-only results for this query"
            )
            return {"graph_hits": []}

        graph_hits: list[RetrievalHit] = []
        best_hops_by_related: dict[str, dict] = {}
        for index, row in enumerate(rows):
            related = str(row.get("related", ""))
            if not related:
                continue
                
            hops_raw = row.get("max_hops") or "1"
            try:
                hops = int(hops_raw)
            except (TypeError, ValueError):
                hops = 1
                
            if related not in best_hops_by_related or hops < best_hops_by_related[related]["hops"]:
                best_hops_by_related[related] = {
                    "anchor": row.get("anchor"),
                    "hops": hops,
                    "index": index
                }
                
        for related, data in best_hops_by_related.items():
            hops = data["hops"]
            index = data["index"]
            score = 1.0 / max(hops, 1)
            graph_hits.append(
                RetrievalHit(
                    chunk_id=f"graph:{index}:{related}",
                    rag_chunk_id=related,
                    chunk_type="graph_relation",
                    text_content=f"Related table {related} in {hops} hops",
                    metadata={"anchor": data["anchor"], "hops": hops},
                    score=score,
                    source="graph",
                )
            )
        return {"graph_hits": graph_hits}

    def merge_rank(state: QueryState) -> dict[str, Any]:
        return {"ranked": merge_and_rank(state["vector_hits"], state["graph_hits"])}

    def format_response(state: QueryState) -> dict[str, Any]:
        return {"response": build_query_response(state["query"], state["ranked"])}

    graph = StateGraph(QueryState)
    graph.add_node("embed_query", embed_query)
    graph.add_node("retrieve_vector", retrieve_vector)
    graph.add_node("traverse_graph", traverse_graph)
    graph.add_node("merge_rank", merge_rank)
    graph.add_node("format_response", format_response)

    graph.set_entry_point("embed_query")
    graph.add_edge("embed_query", "retrieve_vector")
    graph.add_edge("retrieve_vector", "traverse_graph")
    graph.add_edge("traverse_graph", "merge_rank")
    graph.add_edge("merge_rank", "format_response")
    graph.add_edge("format_response", END)

    app = graph.compile()
    output = app.invoke(
        QueryState(
            query=user_query,
            query_embedding=[],
            vector_hits=[],
            graph_hits=[],
            ranked=[],
            response=build_query_response(user_query, []),
        )
    )
    return output["response"]
