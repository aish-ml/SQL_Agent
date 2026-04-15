import argparse
import json

from app.ingest.run import run_ingestion


def main() -> None:
    parser = argparse.ArgumentParser(description="Run RAG ingestion")
    parser.add_argument("--config", required=True, help="Pipeline YAML config path")
    parser.add_argument(
        "--descriptions",
        required=False,
        default="",
        help="Optional JSON descriptions path (fallback/semantic layer)",
    )
    parser.add_argument("--mode", choices=["full", "incremental"], default="full")
    args = parser.parse_args()

    result = run_ingestion(args.config, args.descriptions or None, mode=args.mode)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
