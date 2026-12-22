"""The demo's HTTP app: one page, a few JSON endpoints, no state of its own.

Order of work for a question: validate, then (a) an example answered at build time is returned at
once; otherwise (b) count the request, (c) look in the answer cache, (d) count a live answer, ask
the model, verify, cache. Counting happens before any work that costs something.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Request, Response
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from docs_index import __version__
from docs_index.demo.payload import (
    MAX_QUESTION_CHARS,
    Payload,
    QuestionError,
    cacheable,
    clean_question,
    question_key,
    to_payload,
)
from docs_index.demo.quota import Verdict
from docs_index.demo.runtime import Runtime
from docs_index.llm import AllProvidersFailed, ProviderError
from docs_index.observability import log_event
from docs_index.search import ModelMismatchError, retrieve

log = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "static"
MAX_BODY_BYTES = 2_048
MAX_SOURCE_CHARS = 6_000
REPO_URL = "https://github.com/syedanish591/docs-index"

# Everything the page loads comes from this origin; nothing is inline, nothing can be framed.
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "geolocation=(), microphone=(), camera=()",
}
LIMIT_MESSAGES = {
    Verdict.VISITOR_LIMIT: "You have used today's share of this demo. Try again tomorrow, or run "
    "the project locally (see the repository). The example questions still work.",
    Verdict.GLOBAL_LIMIT: "The demo has reached its daily limit so the free LLM quotas last. "
    "Try again tomorrow. The example questions still work.",
    Verdict.UNAVAILABLE: "The demo is busy right now. Please try again in a minute.",
}
_CHUNK_ID = re.compile(r"[0-9a-f]{20}")


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: Annotated[str, Field(max_length=MAX_QUESTION_CHARS * 2)]


def _limit_response(verdict: Verdict) -> JSONResponse:
    status = 503 if verdict is Verdict.UNAVAILABLE else 429
    body = {"error": verdict.value, "message": LIMIT_MESSAGES[verdict]}
    return JSONResponse(body, status_code=status, headers={"Retry-After": "3600"})


def create_app(runtime: Runtime | Callable[[], Runtime]) -> FastAPI:
    """``runtime`` may be a factory, called on first use, so start-up errors surface per request."""
    app = FastAPI(
        title="docs-index demo",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    holder: dict[str, Runtime] = {}
    lock = threading.Lock()  # one live answer at a time per container; the global limit is shared

    def current() -> Runtime:
        if "runtime" not in holder:
            holder["runtime"] = runtime() if callable(runtime) else runtime
        return holder["runtime"]

    @app.middleware("http")
    async def protect(  # pyright: ignore[reportUnusedFunction]
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        declared = request.headers.get("content-length", "0")
        if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
            response: Response = JSONResponse({"error": "too_large"}, status_code=413)
        else:
            response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers[name] = value
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    def static(name: str, media_type: str) -> Response:
        return Response(
            (STATIC / name).read_bytes(),
            media_type=media_type,
            headers={"Cache-Control": "public, max-age=300"},
        )

    @app.get("/", include_in_schema=False)
    def page() -> Response:  # pyright: ignore[reportUnusedFunction]
        return static("index.html", "text/html; charset=utf-8")

    @app.get("/app.js", include_in_schema=False)
    def script() -> Response:  # pyright: ignore[reportUnusedFunction]
        return static("app.js", "text/javascript; charset=utf-8")

    @app.get("/app.css", include_in_schema=False)
    def styles() -> Response:  # pyright: ignore[reportUnusedFunction]
        return static("app.css", "text/css; charset=utf-8")

    @app.get("/health", include_in_schema=False)
    def health() -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        try:
            rt = current()
            # A canary search with no LLM call: proves the model, the index and the vectors work.
            hits = retrieve(rt.store, rt.embedder, "request body", 1).hits
            if not hits:
                raise RuntimeError("the canary search found nothing")
        except Exception:
            log.exception("health check failed")
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return JSONResponse({"status": "ok", "version": __version__})

    @app.get("/api/info")
    def info() -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        rt = current()
        limits = rt.quota.limits
        return JSONResponse(
            {
                "examples": rt.example_questions,
                "about": rt.about,
                "repo": REPO_URL,
                "index": {
                    "documents": rt.info.documents,
                    "chunks": rt.info.chunks,
                    "model": rt.info.model,
                },
                "limits": {
                    "answers_per_visitor_per_day": limits.visitor_answers,
                    "max_question_chars": MAX_QUESTION_CHARS,
                },
                "live": rt.llm is not None,
            }
        )

    @app.get("/api/source/{chunk_id}")
    def source(  # pyright: ignore[reportUnusedFunction]
        chunk_id: Annotated[str, PathParam(min_length=20, max_length=20)],
    ) -> JSONResponse:
        chunk = current().store.chunk(chunk_id) if _CHUNK_ID.fullmatch(chunk_id) else None
        if chunk is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        kind_location = current().store.citation_of(chunk_id) or ""
        return JSONResponse(
            {
                "chunk_id": chunk.id,
                "file": chunk.document,
                "location": kind_location,
                "text": chunk.text[:MAX_SOURCE_CHARS],
                "truncated": len(chunk.text) > MAX_SOURCE_CHARS,
            }
        )

    @app.post("/api/ask")
    def ask(request: Request, body: AskRequest) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        rt = current()
        try:
            question = clean_question(body.question)
        except QuestionError as error:
            return JSONResponse({"error": "bad_question", "message": str(error)}, status_code=400)

        prepared = rt.example(question)
        if prepared is not None:
            log_event(log, "demo_ask", source="example")
            return JSONResponse({**prepared, "source": "example"})

        client = request.client.host if request.client else "unknown"
        visitor = rt.quota.visitor(client)
        verdict = rt.quota.admit_request(visitor)
        if verdict is not Verdict.OK:
            log_event(log, "demo_ask", source="refused", verdict=verdict.value)
            return _limit_response(verdict)

        key = question_key(question, rt.info.fingerprint)
        hit = rt.quota.cached(key)
        if hit is not None:
            log_event(log, "demo_ask", source="cache")
            return JSONResponse({**hit, "source": "cache"})

        if rt.llm is None:
            log_event(log, "demo_ask", source="refused", verdict="no_llm")
            return _limit_response(Verdict.UNAVAILABLE)
        verdict = rt.quota.admit_answer(visitor)
        if verdict is not Verdict.OK:
            log_event(log, "demo_ask", source="refused", verdict=verdict.value)
            return _limit_response(verdict)

        try:
            with lock:
                answer = rt.ask(question)
        except (AllProvidersFailed, ProviderError, ModelMismatchError, ValueError):
            rt.quota.refund_answer(visitor)
            log_event(log, "demo_ask", source="failed")
            return _limit_response(Verdict.UNAVAILABLE)
        payload: Payload = to_payload(answer)
        if cacheable(answer):
            rt.quota.remember(key, payload)
        log_event(log, "demo_ask", source="live", status=payload["status"])
        return JSONResponse({**payload, "source": "live"})

    return app
