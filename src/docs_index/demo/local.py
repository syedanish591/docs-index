"""Run the demo app on your own machine: ``make demo-local`` (limits are per process, in memory)."""

from __future__ import annotations

from fastapi import FastAPI

from docs_index.demo.app import create_app
from docs_index.demo.runtime import runtime_from_environment
from docs_index.observability import configure_logging


def app() -> FastAPI:
    """Factory for ``uvicorn --factory``; reads ASSETS_DIR (default build/assets) and .env keys."""
    configure_logging("text")
    import os

    os.environ.setdefault("ASSETS_DIR", "build/assets")
    return create_app(runtime_from_environment)
