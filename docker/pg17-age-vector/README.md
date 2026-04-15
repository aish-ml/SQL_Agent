Build and run PostgreSQL 17 with both pgvector and Apache AGE in one container.

Build image:
- docker build -t pg17-age-vector:local docker/pg17-age-vector

Run container:
- docker run --name rag-db -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=rag_store -p 5433:5432 -d pg17-age-vector:local

Verify extensions:
- docker exec -i rag-db psql -U postgres -d rag_store -c "SELECT name FROM pg_available_extensions WHERE name IN ('vector','age') ORDER BY name;"
- docker exec -i rag-db psql -U postgres -d rag_store -c "CREATE EXTENSION IF NOT EXISTS vector;"
- docker exec -i rag-db psql -U postgres -d rag_store -c "CREATE EXTENSION IF NOT EXISTS age;"

Use in configs/sources.servicenow.yaml:
- rag_store_url: postgresql+psycopg://postgres:postgres@localhost:5433/rag_store
- sources[0].sqlalchemy_url: keep your source DB URL (e.g., localhost:5432/incident)
