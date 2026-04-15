from __future__ import annotations

import argparse
import json

from app.core.config import load_pipeline_config
from app.ingest.run import run_ingestion
from app.query.run import run_query
from app.query.sql_run import run_sql_query
from app.storage.bootstrap import bootstrap_storage


def main() -> None:
    parser = argparse.ArgumentParser(description="RAG + Graph pipeline")
    subparsers = parser.add_subparsers(dest="command", required=True)

    bootstrap_parser = subparsers.add_parser("bootstrap", help="Initialize pgvector + AGE")
    bootstrap_parser.add_argument("--config", required=True, help="Pipeline YAML config path")

    ingest_parser = subparsers.add_parser("ingest", help="Run schema ingestion")
    ingest_parser.add_argument("--config", required=True, help="Pipeline YAML config path")
    ingest_parser.add_argument(
        "--descriptions",
        required=False,
        default="",
        help="Optional JSON descriptions path (fallback/semantic layer)",
    )
    ingest_parser.add_argument(
        "--mode",
        choices=["full", "incremental"],
        default="full",
        help="Ingestion mode",
    )

    query_parser = subparsers.add_parser("query", help="Run balanced retrieval query")
    query_parser.add_argument("--config", required=True, help="Pipeline YAML config path")
    query_parser.add_argument("--text", required=True, help="User query text")

    sql_query_parser = subparsers.add_parser(
        "sql-query",
        help="Run SQL generation agent using RAG + AGE context",
    )
    sql_query_parser.add_argument("--config", required=True, help="Pipeline YAML config path")
    sql_query_parser.add_argument("--text", required=True, help="User query text")

    args = parser.parse_args()

    if args.command == "bootstrap":
        config = load_pipeline_config(args.config)
        bootstrap_storage(config)
        print(json.dumps({"status": "ok", "action": "bootstrap"}, indent=2))
        return

    if args.command == "ingest":
        result = run_ingestion(
            args.config,
            args.descriptions or None,
            mode=args.mode,
        )
        print(json.dumps(result, indent=2))
        return

    if args.command == "query":
        response = run_query(args.config, args.text)
        print(json.dumps(response, indent=2))
        return

    if args.command == "sql-query":
        response = run_sql_query(args.config, args.text)
        print(json.dumps(response, indent=2))
        return


if __name__ == "__main__":
    main()
