from __future__ import annotations

from dataclasses import asdict

from app.core.config import load_pipeline_config
from app.query.langgraph_flow import run_query_flow


def run_query(config_path: str, user_query: str) -> dict:
    config = load_pipeline_config(config_path)
    response = run_query_flow(config, user_query)
    return asdict(response)
