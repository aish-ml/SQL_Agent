#!/usr/bin/env bash
set -euo pipefail

PIPELINE_CONFIG="${PIPELINE_CONFIG:-configs/sources.compose.yaml}"
DESCRIPTIONS_PATH="${DESCRIPTIONS_PATH:-}"
INGEST_MODE="${INGEST_MODE:-full}"
AUTO_INGEST="${AUTO_INGEST:-true}"
RAG_DB_HOST="${RAG_DB_HOST:-rag-db}"
RAG_DB_PORT="${RAG_DB_PORT:-5432}"

echo "[startup] waiting for rag store at ${RAG_DB_HOST}:${RAG_DB_PORT}"
until nc -z "${RAG_DB_HOST}" "${RAG_DB_PORT}"; do
  sleep 2
done
echo "[startup] rag store is available"

echo "[startup] bootstrapping pgvector + AGE"
python main.py bootstrap --config "${PIPELINE_CONFIG}"

if [ "${AUTO_INGEST}" = "true" ]; then
  echo "[startup] running ingestion (${INGEST_MODE})"
  if [ -n "${DESCRIPTIONS_PATH}" ]; then
    python main.py ingest --config "${PIPELINE_CONFIG}" --descriptions "${DESCRIPTIONS_PATH}" --mode "${INGEST_MODE}"
  else
    python main.py ingest --config "${PIPELINE_CONFIG}" --mode "${INGEST_MODE}"
  fi
else
  echo "[startup] AUTO_INGEST=false, skipping ingestion"
fi

echo "[startup] CLI container ready. Use docker compose exec app-cli ..."
tail -f /dev/null
