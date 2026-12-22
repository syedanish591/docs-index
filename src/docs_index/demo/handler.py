"""AWS Lambda entry point ``docs_index.demo.handler.handler`` (Function URL, payload format 2.0)."""

from __future__ import annotations

import logging
from typing import Any

from mangum import Mangum

from docs_index.demo.app import create_app
from docs_index.demo.runtime import runtime_from_environment
from docs_index.observability import configure_logging

_adapter: Mangum | None = None


def handler(event: dict[str, Any], context: Any) -> Any:
    """Build the app on the first call of a container; later calls reuse it (the warm path)."""
    global _adapter
    if _adapter is None:
        configure_logging("json", logging.INFO)
        _adapter = Mangum(create_app(runtime_from_environment), lifespan="off")
    return _adapter(event, context)
