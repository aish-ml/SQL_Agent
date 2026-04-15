from sentence_transformers import CrossEncoder

class SqlReranker:
    def __init__(self, model_name="cross-encoder/ms-marco-MiniLM-L-6-v2"):
        self.model = CrossEncoder(model_name)

    def rerank(self, query: str, hits: list) -> list:
        if not hits: return []
        
        # Prepare pairs: (Query, Document Text)
        pairs = [[query, hit.text_content] for hit in hits]
        scores = self.model.predict(pairs)
        
        # Attach scores and sort
        for i, hit in enumerate(hits):
            hit.score = float(scores[i])
            
        return sorted(hits, key=lambda x: x.score, reverse=True)