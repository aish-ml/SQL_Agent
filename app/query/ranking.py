from __future__ import annotations

from collections import defaultdict

from app.core.models import RetrievalHit


def merge_and_rank(
    vector_hits: list[RetrievalHit],
    graph_hits: list[RetrievalHit],
) -> list[dict]:
    scores: dict[str, float] = defaultdict(float)
    evidence: dict[str, list[dict]] = defaultdict(list)

    for hit in vector_hits:
        scores[hit.rag_chunk_id] += max(hit.score, 0.0) * 0.7
        evidence[hit.rag_chunk_id].append(
            {
                "source": "vector",
                "chunk_type": hit.chunk_type,
                "score": hit.score,
                "chunk_id": hit.chunk_id,
                "text_content": hit.text_content,
                "metadata": hit.metadata,
            }
        )

    for hit in graph_hits:
        scores[hit.rag_chunk_id] += max(hit.score, 0.0) * 0.3
        evidence[hit.rag_chunk_id].append(
            {
                "source": "graph",
                "chunk_type": hit.chunk_type,
                "score": hit.score,
                "chunk_id": hit.chunk_id,
                "text_content": hit.text_content,
                "metadata": hit.metadata,
            }
        )

    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    return [
        {
            "rag_chunk_id": rag_chunk_id,
            "score": score,
            "evidence": evidence[rag_chunk_id],
        }
        for rag_chunk_id, score in ranked
    ]
