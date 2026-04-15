# RAG + AGE SQL Generation Agent

This project ingests relational database schemas into:

- **RAG (pgvector)** for semantic retrieval
- **Apache AGE graph** for table relationship traversal

Then uses **LangGraph** + **OpenAI** to generate PostgreSQL SQL from a user prompt.

## What is implemented

### Ingestion pipeline

- Reads schemas directly from configured databases
- Builds table/column/semantic/join-path chunks
- Stores embeddings in pgvector
- Upserts table nodes and relationship edges into AGE graph
- Supports optional table/column description overlay from JSON

### Query pipeline (`query`)

- Embeds user query
- Retrieves top semantic chunks from pgvector
- Traverses related tables from AGE graph
- Merges/ranks evidence and returns primary/related tables

### SQL agent (`sql-query`)

- Uses RAG + AGE evidence to build context
- Generates SQL via OpenAI through LangGraph flow
- Validates generated SQL as read-only
- Returns selected source DB, SQL, retrieved tables, and evidence
- **AI-only generation** (no hardcoded SQL fallback)

## Project structure

- `main.py` — entrypoint
- `app/cli.py` — CLI commands (`bootstrap`, `ingest`, `query`, `sql-query`)
- `app/ingest/` — schema inspection + chunk build + ingest orchestration
- `app/query/` — retrieval flow + SQL agent flow
- `app/graph/` — AGE graph upsert/traversal
- `app/storage/` — pgvector schema/upsert/search
- `configs/` — pipeline YAML configs
- `docker/` — DB image + app container assets
- `docker-compose.yml` — full docker stack

## Prerequisites

- Python 3.11+
- Docker Desktop (for containerized run)
- Access to source database(s)
- OpenAI API key for SQL generation

## Environment variables

At minimum:

- `OPENAI_API_KEY` — required for `sql-query`
- `EMBEDDING_PROVIDER` — `huggingface` or `openai`
- `EMBEDDING_MODEL` — embedding model name for the selected provider
- `EMBEDDING_DIM` — vector size for pgvector / similarity search

Optional/compose:

- `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `RAG_DB_PORT`
- `PIPELINE_CONFIG`, `DESCRIPTIONS_PATH`, `INGEST_MODE`, `AUTO_INGEST`
- `OPENAI_EMBEDDING_BASE_URL` — optional override for the OpenAI embeddings endpoint

---

## Run without Docker

### 1) Create virtual environment and install deps

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2) Set API key

```powershell
$env:OPENAI_API_KEY="<your_key>"
```

### 3) Configure sources

Use/modify:

- `configs/sources.servicenow.yaml`

Important values:

- `rag_store_url` (RAG store Postgres with pgvector+AGE)
- `sources[].sqlalchemy_url` (source DB to ingest)

### 4) Bootstrap storage

```powershell
python main.py bootstrap --config configs/sources.servicenow.yaml
```

### 5) Ingest schema into RAG + AGE

```powershell
python main.py ingest --config configs/sources.servicenow.yaml --descriptions servicenow_schema_description.json --mode full
```

### 6) Run retrieval query

```powershell
python main.py query --config configs/sources.servicenow.yaml --text "open incidents assigned to Aishwarya"
```

### 7) Run SQL generation query

```powershell
python main.py sql-query --config configs/sources.servicenow.yaml --text "weekly open incidents for Aishwarya"
```

---

## Run with Docker Compose

### 1) Prepare env

```powershell
Copy-Item .env.compose.example .env
```

Edit `.env` and set:

- `OPENAI_API_KEY`
- DB credentials if needed

### 2) Confirm compose config

- `configs/sources.compose.yaml` uses:
  - RAG store: `rag-db:5432`
  - source DB default: `host.docker.internal:5432`

Update source DB connection if your source DB is elsewhere.

### 3) Start stack

```powershell
docker compose up --build
```

On each compose startup, app container will automatically:

1. wait for `rag-db`
2. run `bootstrap`
3. run `ingest`
4. stay alive for CLI commands

### 4) Run queries through app container

SQL generation:

```powershell
docker compose exec app-cli python main.py sql-query --config configs/sources.compose.yaml --text "weekly open incidents for Aishwarya"
```

RAG retrieval:

```powershell
docker compose exec app-cli python main.py query --config configs/sources.compose.yaml --text "open incidents assigned to Aishwarya"
```

### 5) Faster repeated querying

Open shell once:

```powershell
docker compose exec app-cli bash
```

Then run multiple prompts without repeating full `docker compose exec ...`.

---

## Startup performance notes

Why first startup is slower:

- selected embedding model load/download
- schema ingestion + embedding generation

How delay is reduced now:

- Docker named volumes persist model cache:
  - `hf_cache`
  - `sentence_transformers_cache`
  - `transformers_cache`

Subsequent starts reuse cached model artifacts.

---

## CLI command reference

```powershell
python main.py bootstrap --config <config.yaml>
python main.py ingest --config <config.yaml> [--descriptions <json>] [--mode full|incremental]
python main.py query --config <config.yaml> --text "<user query>"
python main.py sql-query --config <config.yaml> --text "<user query>"
```

---

## Troubleshooting

### `Missing OpenAI API key`

Set `OPENAI_API_KEY` in shell or `.env`.

### Docker startup cannot reach source DB

Check `sources.compose.yaml` source URL and ensure host/port are reachable from container.

### Slow first query

Expected on first run while model cache is created.

### OpenAI transient API errors

SQL generation retries automatically; if request still fails, rerun query.

---

## Security note

Do not commit real secrets in `.env`.
Rotate keys immediately if they were printed in logs or terminal output.
