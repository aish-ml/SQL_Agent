from __future__ import annotations

import math
import os
from typing import Sequence

from app.core.logging import get_logger

logger = get_logger(__name__)


class Embedder:
    def __init__(
        self,
        model_name: str = "all-MiniLM-L6-v2",
        provider: str = "huggingface",
        api_key_env: str = "OPENAI_API_KEY",
        openai_base_url: str = "https://api.openai.com/v1",
    ) -> None:
        self._provider = (provider or "huggingface").strip().lower()
        self._model_name = model_name.strip()

        if self._provider in {"huggingface", "hf", "sentence_transformers"} and self._model_name.lower().startswith("text-embedding-"):
            self._provider = "openai"

        if self._provider == "openai":
            api_key = os.getenv(api_key_env, "")
            if not api_key:
                raise RuntimeError(
                    f"Missing OpenAI API key. Set environment variable {api_key_env}"
                )

            from openai import OpenAI
            # Strip any endpoint-specific suffix — the SDK routes automatically
            base = openai_base_url.rstrip("/")
            for suffix in ("/embeddings", "/responses", "/chat/completions"):
                if base.endswith(suffix):
                    base = base[: -len(suffix)]
                    break

            self._client = OpenAI(api_key=api_key, base_url=base)
            logger.info(
                "OpenAI embeddings ready: model=%s | base_url=%s",
                self._model_name, base,
            )
            self._model = None
            return

        if self._provider not in {"huggingface", "hf", "sentence_transformers"}:
            raise ValueError(
                f"Unsupported embedding provider '{provider}'. Use 'huggingface' or 'openai'."
            )

        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise ImportError(
                "sentence-transformers is required for huggingface embeddings"
            ) from exc

        logger.info("Loading Hugging Face embedding model: %s", self._model_name)
        self._model = SentenceTransformer(self._model_name)
        self._client = None  # type: ignore[assignment]

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []

        if self._provider == "openai":
            return self._embed_documents_openai(texts)

        logger.info("Encoding %d chunks (batch_size=64) ...", len(texts))
        vectors = self._model.encode(
            list(texts),
            normalize_embeddings=True,
            show_progress_bar=True,
            batch_size=64,
        )
        return [vector.tolist() for vector in vectors]

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]

    def _embed_documents_openai(self, texts: Sequence[str]) -> list[list[float]]:
        """Encode texts using the official OpenAI SDK with batching."""
        # Increase batch_size to the OpenAI max limit
        batch_size = 2000 
        total_texts = len(texts)

        all_embeddings: list[list[float]] = []

        logger.info("Encoding %d chunks via OpenAI embeddings (batch_size=%d) ...", total_texts, batch_size)

        for i in range(0, total_texts, batch_size):
            batch = list(texts[i : i + batch_size])
            current_batch_num = (i // batch_size) + 1
            total_batches = math.ceil(total_texts / batch_size)

            logger.info("Processing batch %d/%d (%d texts)...", current_batch_num, total_batches, len(batch))

            try:
                response = self._client.embeddings.create(
                    model=self._model_name,
                    input=batch,
                    encoding_format="float",
                )

                usage = getattr(response, "usage", None)

                if usage:
                    prompt_tokens = getattr(usage, "prompt_tokens", None)
                    total_tokens = getattr(usage, "total_tokens", None)

                    # text-embedding-3-small: $0.02 per 1M tokens
                    tokens = usage.prompt_tokens
                    cost = (tokens / 1_000_000) * 0.02
                    logger.info(
                        "Embedding batch %d: prompt_tokens=%s, total_tokens=%s, cost=$%.6f",
                        current_batch_num, prompt_tokens, total_tokens, cost,
                    )

                # SDK returns data sorted by index already, but sort for safety
                data = sorted(response.data, key=lambda item: item.index)
                for item in data:
                    all_embeddings.append(self._normalize_vector(item.embedding))

            except Exception as exc:
                logger.error("Failed at batch %d: %s", current_batch_num, exc)
                raise RuntimeError(f"OpenAI Embedding request failed at batch {current_batch_num}") from exc

        if len(all_embeddings) != total_texts:
            raise RuntimeError(
                f"Embedding mismatch: expected {total_texts} vectors, got {len(all_embeddings)}"
            )

        return all_embeddings

    @staticmethod
    def _normalize_vector(vector: Sequence[float]) -> list[float]:
        norm = math.sqrt(sum(float(value) * float(value) for value in vector))
        if norm == 0:
            return [float(value) for value in vector]
        return [float(value) / norm for value in vector]
