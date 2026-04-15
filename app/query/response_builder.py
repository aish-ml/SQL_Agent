from __future__ import annotations

from app.core.models import QueryResponse


def build_query_response(query: str, ranked_tables: list[dict]) -> QueryResponse:
    primary = ranked_tables[:5]
    related = ranked_tables[5:15]

    primary_tables = [
        {
            "rag_chunk_id": item["rag_chunk_id"],
            "score": item["score"],
        }
        for item in primary
    ]
    related_tables = [
        {
            "rag_chunk_id": item["rag_chunk_id"],
            "score": item["score"],
        }
        for item in related
    ]

    evidence = []
    for item in ranked_tables[:15]:
        clean_evidence = []
        for e in item.get("evidence", []):
            if "metadata" in e and "schema" in e["metadata"]:
                clean_schema = []
                for col in e["metadata"]["schema"]:
                    clean_col = {
                        k: v for k, v in col.items()
                        if k in ("name", "type", "nullable", "primary_key", "foreign_keys")
                    }
                    clean_schema.append(clean_col)
                e["metadata"]["schema"] = clean_schema
            clean_evidence.append(e)
            
        evidence.append({
            "rag_chunk_id": item["rag_chunk_id"],
            "evidence": clean_evidence,
        })

    return QueryResponse(
        query=query,
        primary_tables=primary_tables,
        related_tables=related_tables,
        evidence=evidence,
    )
