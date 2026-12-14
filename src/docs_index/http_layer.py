"""ASGI middleware for the HTTP transport: request ids, a health check, size and rate limits.

Order, outermost first: request context (id, one access-log line) -> /health -> request size limit
-> per-client rate limit -> bearer token -> MCP app. The rate limit sits in front of the token
check on purpose: a client guessing tokens is a client making requests, and is slowed the same
way. /health is answered before anything else and says only "ok" or "unavailable".
"""

from __future__ import annotations

import logging
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass

from starlette.responses import JSONResponse, PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from docs_index import __version__
from docs_index.observability import log_event, new_request_id, request_context, valid_request_id

log = logging.getLogger(__name__)

REQUEST_ID_HEADER = "x-request-id"
MAX_TRACKED_CLIENTS = 10_000


@dataclass(frozen=True, slots=True)
class HttpLimits:
    """Defaults suit one person or a small team behind a bearer token (see docs/security.md)."""

    max_body_bytes: int = 64 * 1024  # an MCP request is a few hundred bytes; 64 KiB is generous
    requests_per_minute: float = 120.0  # sustained rate per client
    burst: int = 30  # requests a quiet client may send at once
    trust_forwarded_for: bool = False  # only behind a proxy you control (Cloud Run: yes)


def _header(scope: Scope, name: str) -> str:
    wanted = name.lower().encode()
    for key, value in scope.get("headers", []):
        if key == wanted:
            return value.decode("latin-1")
    return ""


def client_key(scope: Scope, trust_forwarded_for: bool) -> str:
    """Who is calling: the peer address, or behind a trusted proxy the last X-Forwarded-For hop.

    The last hop is the one the proxy itself added; earlier hops are whatever the client claimed.
    """
    if trust_forwarded_for:
        forwarded = _header(scope, "x-forwarded-for").split(",")[-1].strip()
        if forwarded:
            return forwarded
    client = scope.get("client")
    return client[0] if client else "unknown"


class RequestContextMiddleware:
    """Give every request an id (the client's, if plain), echo it, and log one access line."""

    def __init__(self, app: ASGIApp, trust_forwarded_for: bool = False) -> None:
        self._app = app
        self._trust = trust_forwarded_for

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        request_id = valid_request_id(_header(scope, REQUEST_ID_HEADER)) or new_request_id()
        started = time.perf_counter()
        status = 500

        async def send_with_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = [(k, v) for k, v in message.get("headers", []) if k != b"x-request-id"]
                headers.append((b"x-request-id", request_id.encode()))
                message = {**message, "headers": headers}
            await send(message)

        with request_context(request_id):
            try:
                await self._app(scope, receive, send_with_id)
            finally:
                log_event(
                    log, "http_request",
                    method=scope.get("method"), path=scope.get("path"), status=status,
                    client=client_key(scope, self._trust),
                    duration_ms=round((time.perf_counter() - started) * 1000),
                )  # fmt: skip


class HealthMiddleware:
    """Answer ``GET /health`` without a token: 200 when the index opens, 503 when it does not."""

    def __init__(self, app: ASGIApp, check: Callable[[], bool]) -> None:
        self._app = app
        self._check = check

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope.get("path") == "/health":
            if scope.get("method") not in ("GET", "HEAD"):
                await PlainTextResponse("method not allowed", 405)(scope, receive, send)
                return
            ok = self._check()
            body = {"status": "ok" if ok else "unavailable", "version": __version__}
            await JSONResponse(body, status_code=200 if ok else 503)(scope, receive, send)
            return
        await self._app(scope, receive, send)


class BodySizeLimitMiddleware:
    """413 for a body over the limit, before the application sees any of it.

    A declared Content-Length over the limit is refused at once. Otherwise the body is read (at
    most ``max_bytes`` of it are ever held) and handed to the application afterwards: MCP requests
    are small JSON documents, so nothing is lost by not streaming them.
    """

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self._app = app
        self._max = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        declared = _header(scope, "content-length")
        if declared.isdigit() and int(declared) > self._max:
            await self._refuse(scope, receive, send)
            return
        buffered: list[Message] = []
        seen = 0
        while True:
            message = await receive()
            buffered.append(message)
            if message["type"] != "http.request":
                break  # the client went away
            seen += len(message.get("body", b""))
            if seen > self._max:
                await self._refuse(scope, receive, send)
                return
            if not message.get("more_body", False):
                break
        pending = iter(buffered)

        async def replay() -> Message:
            return next(pending, None) or await receive()

        await self._app(scope, replay, send)

    async def _refuse(self, scope: Scope, receive: Receive, send: Send) -> None:
        log_event(log, "request_too_large", logging.WARNING, limit_bytes=self._max)
        await PlainTextResponse("request body too large", status_code=413)(scope, receive, send)


class TokenBucket:
    """A bucket per client: ``burst`` requests at once, refilled at ``per_minute``."""

    def __init__(
        self,
        per_minute: float,
        burst: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._rate = per_minute / 60.0
        self._burst = float(burst)
        self._clock = clock
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()

    def take(self, key: str) -> float:
        """0.0 when the request may go ahead, else the seconds until it could."""
        now = self._clock()
        tokens, last = self._buckets.pop(key, (self._burst, now))
        tokens = min(self._burst, tokens + (now - last) * self._rate)
        allowed = tokens >= 1.0
        self._buckets[key] = (tokens - 1.0 if allowed else tokens, now)
        while len(self._buckets) > MAX_TRACKED_CLIENTS:
            self._buckets.popitem(last=False)  # the least recently seen client
        return 0.0 if allowed else (1.0 - tokens) / self._rate


class RateLimitMiddleware:
    """429 with Retry-After when one client sends more than its share."""

    def __init__(self, app: ASGIApp, limits: HttpLimits, bucket: TokenBucket | None = None) -> None:
        self._app = app
        self._limits = limits
        self._bucket = bucket or TokenBucket(limits.requests_per_minute, limits.burst)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        key = client_key(scope, self._limits.trust_forwarded_for)
        wait = self._bucket.take(key)
        if wait > 0:
            log_event(log, "rate_limited", logging.WARNING, client=key, retry_after=round(wait, 1))
            await PlainTextResponse(
                "too many requests",
                status_code=429,
                headers={"Retry-After": str(max(1, int(wait + 0.999)))},
            )(scope, receive, send)
            return
        await self._app(scope, receive, send)


def wrap(
    app: ASGIApp, authenticated: Callable[[ASGIApp], ASGIApp], limits: HttpLimits,
    health: Callable[[], bool],
) -> ASGIApp:  # fmt: skip
    """The full stack around the MCP app (see the module docstring for the order)."""
    inner = authenticated(app)
    inner = RateLimitMiddleware(inner, limits)
    inner = BodySizeLimitMiddleware(inner, limits.max_body_bytes)
    inner = HealthMiddleware(inner, health)
    return RequestContextMiddleware(inner, limits.trust_forwarded_for)


__all__ = [
    "BodySizeLimitMiddleware",
    "HealthMiddleware",
    "HttpLimits",
    "RateLimitMiddleware",
    "RequestContextMiddleware",
    "TokenBucket",
    "client_key",
    "wrap",
]
