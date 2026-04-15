Run app + pgvector + AGE with automatic ingestion on every compose start.

## 1) Prepare environment

- Copy `.env.compose.example` to `.env`
- Set at minimum:
  - `OPENAI_API_KEY`
  - `POSTGRES_PASSWORD`
- Confirm source DB in `configs/sources.compose.yaml` is reachable from container
  - default uses `host.docker.internal:5432`

## 2) Start stack

- `docker compose up --build`

On startup, `app-cli` will:
- wait for `rag-db`
- run `python main.py bootstrap --config configs/sources.compose.yaml`
- run `python main.py ingest --config configs/sources.compose.yaml --descriptions servicenow_schema_description.json --mode full`
- stay alive for CLI commands

Model download happens on first run only and is cached in named volumes:
- `hf_cache`
- `sentence_transformers_cache`
- `transformers_cache`

## 3) Run CLI queries

SQL generation:
- `docker compose exec app-cli python main.py sql-query --config configs/sources.compose.yaml --text "weekly open incidents for Aishwarya"`

RAG retrieval:
- `docker compose exec app-cli python main.py query --config configs/sources.compose.yaml --text "open incidents assigned to Aishwarya"`

## 4) Restart behavior

- Every `docker compose up` start runs bootstrap + ingestion again (as requested).
- Use `AUTO_INGEST=false` in `.env` if you temporarily want to skip ingestion.
