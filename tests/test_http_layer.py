"""HTTP hardening: request ids, /health, body size limit, per-client rate limit, bearer token."""

from __future__ import annotations

import hashlib
import json
import logging
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
import uvicorn
from starlette.types import Receive, Scope, Send

from docs_index.http_layer import (
    BodySizeLimitMiddleware,
    HealthMiddleware,
    HttpLimits,
    RateLimitMiddleware,
    RequestContextMiddleware,
    TokenBucket,
    client_key,
)
from docs_index.indexer import index_folder
from docs_index.mcp_server import BearerTokenMiddleware, build_server, http_app
from docs_index.observability import JsonFormatter
from docs_index.service import DocsService
from docs_index.store import Store
from tests.fake_embedder import FakeEmbedder
from tests.test_mcp_server import HEADERS, INITIALIZE, TOKEN

# -- token bucket ---------------------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_bucket_allows_a_burst_then_refuses_then_refills() -> None:
    clock = Clock()
    bucket = TokenBucket(per_minute=60, burst=3, clock=clock)
    assert [bucket.take("a") for _ in range(3)] == [0.0, 0.0, 0.0]
    wait = bucket.take("a")
    assert 0 < wait <= 1.0
    assert bucket.take("b") == 0.0  # another client has its own bucket
    clock.now += 1.0  # one token per second
    assert bucket.take("a") == 0.0
    assert bucket.take("a") > 0


def test_bucket_forgets_the_least_recent_clients(monkeypatch: pytest.MonkeyPatch) -> None:
    import docs_index.http_layer as layer

    monkeypatch.setattr(layer, "MAX_TRACKED_CLIENTS", 3)
    bucket = TokenBucket(60, 1, Clock())
    for name in "abcde":
        bucket.take(name)
    assert bucket.take("a") == 0.0  # "a" was evicted, so it starts with a full bucket again
    assert len(bucket._buckets) <= 3  # pyright: ignore[reportPrivateUsage]


def test_client_key_only_trusts_forwarded_for_when_told_to() -> None:
    scope: Scope = {
        "type": "http",
        "client": ("10.0.0.9", 1234),
        "headers": [(b"x-forwarded-for", b"6.6.6.6, 203.0.113.7")],
    }
    assert client_key(scope, False) == "10.0.0.9"
    assert client_key(scope, True) == "203.0.113.7"  # the proxy's own entry, not the client's claim
    assert client_key({"type": "http", "headers": []}, False) == "unknown"


# -- the middleware, one at a time, over a stub app -----------------------------------------------


async def stub_app(scope: Scope, receive: Receive, send: Send) -> None:
    body = b""
    while True:
        message = await receive()
        body += message.get("body", b"")
        if not message.get("more_body", False):
            break
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": f"got {len(body)}".encode()})


def client_for(app: object) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")  # type: ignore[arg-type]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_body_over_the_limit_is_refused_before_the_app_runs() -> None:
    calls: list[int] = []

    async def spy(scope: Scope, receive: Receive, send: Send) -> None:
        calls.append(1)
        await stub_app(scope, receive, send)

    async with client_for(BodySizeLimitMiddleware(spy, 100)) as http:
        assert (await http.post("/", content=b"x" * 100)).text == "got 100"
        refused = await http.post("/", content=b"x" * 101)
        assert refused.status_code == 413
    assert calls == [1]


@pytest.mark.anyio
async def test_a_chunked_body_is_counted_not_trusted() -> None:
    async def chunks() -> object:
        for _ in range(5):
            yield b"y" * 30  # no Content-Length: the size is only known by counting

    async with client_for(BodySizeLimitMiddleware(stub_app, 100)) as http:
        response = await http.post("/", content=chunks())  # type: ignore[arg-type]
        assert response.status_code == 413
        small = await http.post("/", content=chunks_of(2))  # type: ignore[arg-type]
        assert small.text == "got 60"


async def chunks_of(n: int) -> object:
    for _ in range(n):
        yield b"y" * 30


@pytest.mark.anyio
async def test_rate_limit_returns_429_with_retry_after_per_client() -> None:
    limits = HttpLimits(requests_per_minute=60, burst=2)
    bucket = TokenBucket(60, 2, Clock())
    async with client_for(RateLimitMiddleware(stub_app, limits, bucket)) as http:
        assert [(await http.get("/")).status_code for _ in range(2)] == [200, 200]
        limited = await http.get("/")
        assert limited.status_code == 429
        assert int(limited.headers["retry-after"]) >= 1


@pytest.mark.anyio
async def test_health_needs_no_token_and_reports_unavailable() -> None:
    healthy = {"ok": True}
    app = HealthMiddleware(BearerTokenMiddleware(stub_app, TOKEN), lambda: healthy["ok"])
    async with client_for(app) as http:
        good = await http.get("/health")
        assert good.status_code == 200 and good.json()["status"] == "ok"
        assert set(good.json()) == {"status", "version"}  # nothing about the index or the corpus
        healthy["ok"] = False
        bad = await http.get("/health")
        assert bad.status_code == 503 and bad.json()["status"] == "unavailable"
        assert (await http.post("/health")).status_code == 405
        assert (await http.get("/other")).status_code == 401  # everything else needs the token


@pytest.mark.anyio
async def test_request_id_is_echoed_generated_and_sanitised(
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = RequestContextMiddleware(stub_app)
    async with client_for(app) as http:
        assert (await http.get("/", headers={"X-Request-ID": "client-id-12345"})).headers[
            "x-request-id"
        ] == "client-id-12345"
        generated = (await http.get("/")).headers["x-request-id"]
        assert len(generated) == 16
        hostile = (await http.get("/", headers={"X-Request-ID": 'a" b{}'})).headers["x-request-id"]
        assert hostile != 'a" b{}' and len(hostile) == 16


@pytest.mark.anyio
async def test_the_access_log_has_the_id_and_never_the_query_string_or_token(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    app = RequestContextMiddleware(BearerTokenMiddleware(stub_app, TOKEN))
    async with client_for(app) as http:
        await http.get(
            "/mcp?api_key=SECRETQUERY", headers={"Authorization": "Bearer wrong-token-1"}
        )
        await http.get("/mcp", headers={"Authorization": f"Bearer {TOKEN}"})
    lines = [
        json.loads(JsonFormatter().format(r))
        for r in caplog.records
        if r.name.startswith("docs_index")  # the test client's own httpx lines are not ours
    ]
    access = [line for line in lines if line["event"] == "http_request"]
    assert [a["status"] for a in access] == [401, 200]
    assert all(a["request_id"] for a in access)
    failed = [line for line in lines if line["event"] == "auth_failed"]
    assert len(failed) == 1 and failed[0]["request_id"] == access[0]["request_id"]
    blob = json.dumps(lines)
    assert "SECRETQUERY" not in blob and "wrong-token-1" not in blob and TOKEN not in blob


def test_the_token_is_compared_by_digest_not_by_length_or_prefix() -> None:
    middleware = BearerTokenMiddleware(stub_app, TOKEN)
    assert middleware._digest == hashlib.sha256(TOKEN.encode()).digest()  # pyright: ignore[reportPrivateUsage]


# -- the whole stack over real HTTP ---------------------------------------------------------------


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[str]:
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "a.md").write_text("# Alpha\n\nThe alpha page is about apples.\n", encoding="utf-8")
    db = tmp_path / "i.db"
    store = Store.open(db)
    index_folder(folder, store, embedder=FakeEmbedder())
    store.close()
    service = DocsService(db, FakeEmbedder, folder)
    limits = HttpLimits(max_body_bytes=2048, requests_per_minute=60, burst=8)
    port = free_port()
    config = uvicorn.Config(
        http_app(build_server(service), TOKEN, limits=limits, health=service.healthy),
        host="127.0.0.1",
        port=port,
        log_level="error",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


def test_health_over_http_is_open_and_the_rest_is_not(stack: str) -> None:
    health = httpx.get(f"{stack}/health")
    assert health.status_code == 200 and health.json()["status"] == "ok"
    assert "x-request-id" in health.headers
    assert httpx.post(f"{stack}/mcp", json=INITIALIZE, headers=HEADERS).status_code == 401


def test_oversized_requests_get_413_even_with_a_valid_token(stack: str) -> None:
    headers = {**HEADERS, "Authorization": f"Bearer {TOKEN}"}
    huge = {**INITIALIZE, "padding": "x" * 5000}
    assert httpx.post(f"{stack}/mcp", json=huge, headers=headers).status_code == 413
    assert httpx.post(f"{stack}/mcp", json=INITIALIZE, headers=headers).status_code == 200


def test_a_flood_of_bad_tokens_is_rate_limited_and_does_not_lock_out_others(stack: str) -> None:
    codes = [
        httpx.post(
            f"{stack}/mcp", json=INITIALIZE, headers={**HEADERS, "Authorization": "Bearer nope"}
        ).status_code
        for _ in range(14)
    ]
    assert codes[:8] == [401] * 8  # the burst
    assert 429 in codes[8:]  # then the guesser is slowed, so token guessing stays impractical
    assert httpx.get(f"{stack}/health").status_code == 200  # the health check is never limited
