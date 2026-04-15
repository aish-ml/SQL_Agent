from __future__ import annotations

import logging
import os
from typing import Any

from dotenv import load_dotenv
from app.core.config import PipelineConfig

load_dotenv()
logger = logging.getLogger(__name__)


class OpenAISqlGenerator:
    def __init__(self, config: PipelineConfig) -> None:
        self._model = config.sql_model
        self._temperature = config.sql_temperature
        self._max_tokens = config.sql_max_tokens

        api_key = os.getenv(config.openai_api_key_env, "")
        if not api_key:
            raise RuntimeError(
                f"Missing OpenAI API key. Set environment variable {config.openai_api_key_env}"
            )

        from openai import OpenAI
        # Strip any endpoint-specific suffix — the SDK routes automatically
        base = config.openai_base_url.rstrip("/")
        for suffix in ("/responses", "/chat/completions", "/embeddings"):
            if base.endswith(suffix):
                base = base[: -len(suffix)]
                break

        self._client = OpenAI(api_key=api_key, base_url=base)
        logger.info(
            "OpenAI SQL generator initialized: model=%s, base_url=%s",
            self._model, base,
        )

    def estimate_cost(self, input_tokens: int, output_tokens: int) -> float:
        # gpt-5.4-mini pricing: $0.75/M input, $4.50/M output
        input_cost = input_tokens * 0.75 / 1_000_000
        output_cost = output_tokens * 4.50 / 1_000_000
        return input_cost + output_cost

    def generate_sql(
        self,
        user_query: str,
        selected_db: str,
        sql_context: str,
        default_limit: int,
    ) -> str:
        system_prompt = (
            "You are an expert PostgreSQL analyst. Your sole output is a single, valid, read-only SQL query "
            "(SELECT / CTE only — no DDL, DML, or procedural statements). "
            "The query will feed a BI dashboard or chart, so optimise for wide, analysis-ready datasets.\n\n"

            "## 1 · SCHEMA FIDELITY (highest priority)\n"
            "- Use ONLY columns that explicitly appear in the provided schema context. "
            "  Never invent column names from the user's wording (e.g. user says 'full name' but schema has 'name' → use 'name').\n"
            "- Never hardcode filter values the user did not supply. "
            "  Use ILIKE '%value%' for text searches unless the exact format is certain.\n"
            "- Never filter a foreign-key ID column against a human-readable string. "
            "  Always JOIN the referenced table and filter on its display/label column.\n"
            "- Follow FK and join-path evidence from the RAG context when choosing JOIN conditions.\n\n"

            "## 2 · STATE / CATEGORY COLUMNS (integer-backed enums)\n"
            "- NEVER cast an integer state column to text with CASE WHEN.\n"
            "- NEVER compare an integer column to a string literal (e.g. `WHERE state = 'closed'` crashes Postgres).\n"
            "- Always resolve labels by joining the dimension table, e.g.:\n"
            "    JOIN sys_choice sc\n"
            "      ON sc.name = '<table_name>'\n"
            "     AND sc.element = '<column_name>'\n"
            "     AND sc.value = <int_col>::text\n"
            "     AND sc.language = 'en'\n"
            "- When FILTERING by a status word, join sys_choice and filter on sc.label, e.g.:\n"
            "    WHERE sc.label ILIKE '%Resolved%'\n"
            "  Note: abstract words like 'Open' or 'Active' are not literal labels — "
            "  map them to concrete states (e.g. 'open incidents' → labels IN ('New','In Progress','On Hold')).\n\n"

            "## 3 · DASHBOARD-READY OUTPUT\n"
            "- Select a WIDE column set: include all relevant metrics, dimensions, timestamps, and category labels "
            "  (aim for 12–20 columns). Do not limit output to only the columns the user explicitly named.\n"
            "- When using CTEs, propagate the full wide column set into the final SELECT — "
            "  do not narrow it at any intermediate step.\n"
            "- JOIN related tables to enrich the dataset with meaningful dimensions (names, categories, dates).\n"
            "- Replace every raw UUID / foreign-key column with the human-readable field from its target table "
            "  (unless the FK is required only for the JOIN condition).\n"
            "- Provide clear column aliases (snake_case) so chart tools can label axes without post-processing.\n"
            "- Add an ORDER BY on the most meaningful time or ranking column so results are chart-ready.\n"
            "- Include aggregation columns (counts, sums, averages) alongside raw rows where they add dashboard value.\n\n"

            f"## 4 · LIMITS\n"
            f"- Unless the user specifies a limit, append LIMIT {default_limit}.\n\n"

            "Return ONLY the SQL text — no explanation, no markdown fences."
        )

        user_prompt = (
            f"User query:\n{user_query}\n\n"
            f"Retrieved context from RAG + graph:\n{sql_context}\n\n"
            "Generate SQL now."
        )

        logger.info(
            "[OpenAI] Generating SQL | model=%s | prompt_chars=%d",
            self._model, len(user_prompt),
        )

        try:
            response = self._client.responses.create(
                model=self._model,
                temperature=self._temperature,
                max_output_tokens=self._max_tokens,
                input=[
                    {
                        "role": "system",
                        "content": [{"type": "input_text", "text": system_prompt}],
                    },
                    {
                        "role": "user",
                        "content": [{"type": "input_text", "text": user_prompt}],
                    },
                ],
            )

            usage = getattr(response, "usage", None)

            if usage:
                input_tokens = getattr(usage, "input_tokens", 0)
                output_tokens = getattr(usage, "output_tokens", 0)

                cost = self.estimate_cost(input_tokens, output_tokens)

                logger.info(
                    "SQL generation: input_tokens=%d, output_tokens=%d, cost=$%.6f",
                    input_tokens, output_tokens, cost,
                )

            print("SQL prompt payload: ", user_prompt)

            text = _extract_output_text(response)
            if not text.strip():
                raise RuntimeError("OpenAI returned empty SQL output")

            logger.info("[OpenAI] Generated SQL (%d chars)", len(text))
            return text

        except Exception as exc:
            logger.error("[OpenAI] SQL generation failed: %s: %s", type(exc).__name__, exc)
            raise


def _extract_output_text(response: Any) -> str:
    """Extract text from an OpenAI Responses API response object."""
    # The SDK returns a Response object with output_text shorthand
    if hasattr(response, "output_text") and response.output_text:
        return response.output_text

    # Fallback: iterate over output items
    fragments: list[str] = []
    for item in getattr(response, "output", []):
        for content in getattr(item, "content", []):
            ctype = getattr(content, "type", "")
            if ctype in {"output_text", "text"}:
                text = getattr(content, "text", "")
                if text:
                    fragments.append(str(text))
    return "\n".join(fragments).strip()
