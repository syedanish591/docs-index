"""Contract tests: every MCP tool through an in-process MCP client, and the HTTP token check."""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import httpx2
import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.mcpserver import MCPServer

from docs_index.indexer import index_folder
from docs_index.mcp_server import (
    BearerTokenMiddleware,
    MissingTokenError,
    build_server,
    http_app,
    require_token,
)
from docs_index.service import RESULT_CHARS, DocsService
from docs_index.store import Store
from tests import builders
from tests.fake_embedder import FakeEmbedder

TOKEN = "t" * 32
OUTSIDE_TEXT = "outside-secret-contents"

GUIDE = """Intro text before any heading.

# Guide

Welcome to the guide about gardening tomatoes.

## Watering

Water the tomato plants every morning with a gentle spray.

## Pruning

Prune the lower leaves of tomato plants to improve airflow.

### Tools

Use clean sharp secateurs for pruning tomato stems.
"""


def long_section(word: str, paragraphs: int = 12) -> str:
    return "\n\n".join(f"{word} paragraph {i}: " + (f"{word} " * 60) for i in range(paragraphs))


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    root = tmp_path / "docs"
    (root / "guides").mkdir(parents=True)
    (root / "guides" / "tomatoes.md").write_text(GUIDE, encoding="utf-8")
    (root / "notes.txt").write_text("First note about rotating keys.\n\nSecond note.\n", "utf-8")
    (root / "report.pdf").write_bytes(
        builders.pdf(["Quarterly revenue grew strongly", "Costs fell"])
    )
    (root / "memo.docx").write_bytes(
        builders.docx(
            [
                ("Heading 1", "Policy"),
                ("", "Employees must lock their screens."),
                ("", "Second rule."),
            ]
        )
    )
    (root / "sales.xlsx").write_bytes(
        builders.xlsx({"Q1": [["item", "units"], ["widget", 10], ["gadget", 20]]})
    )
    (root / "broken.pdf").write_bytes(b"not a pdf at all")
    big = "\n\n".join(f"# Part {n}\n\n{long_section(f'bulk{n}', 3)}" for n in range(30))
    (root / "bulk.md").write_text(big, encoding="utf-8")
    (root / "huge.md").write_text(f"# Huge\n\n{long_section('giant', 40)}\n", encoding="utf-8")
    return root


@pytest.fixture
def service(folder: Path, tmp_path: Path) -> DocsService:
    db = tmp_path / "index.db"
    store = Store.open(db)
    index_folder(folder, store, embedder=FakeEmbedder())
    store.close()
    return DocsService(db, FakeEmbedder, folder)


@pytest.fixture
async def client(service: DocsService) -> AsyncIterator[Client]:
    async with Client(build_server(service)) as connected:
        yield connected


async def call(client: Client, tool: str, **arguments: Any) -> dict[str, Any]:
    result = await client.call_tool(tool, arguments)
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return result.structured_content


async def fails(client: Client, tool: str, **arguments: Any) -> str:
    result = await client.call_tool(tool, arguments)
    assert result.is_error
    return " ".join(getattr(block, "text", "") for block in result.content)


def size(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False))


# -- the tool list ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_exactly_five_read_only_tools(client: Client) -> None:
    tools = (await client.list_tools()).tools
    assert {t.name for t in tools} == {
        "search_documents",
        "read_page",
        "list_documents",
        "get_outline",
        "index_status",
    }
    for tool in tools:
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False
        assert tool.annotations.open_world_hint is False
        assert tool.description and len(tool.description) > 150  # written for a model
        assert tool.output_schema is not None


@pytest.mark.anyio
async def test_input_schemas_carry_the_limits(client: Client) -> None:
    tools = {t.name: t for t in (await client.list_tools()).tools}
    properties = tools["search_documents"].input_schema["properties"]
    assert properties["k"]["maximum"] == 20
    assert properties["k"]["minimum"] == 1
    assert set(tools["search_documents"].input_schema["required"]) == {"query"}
    assert set(tools["read_page"].input_schema["required"]) == {"file", "location"}
    assert "required" not in tools["index_status"].input_schema or not tools[
        "index_status"
    ].input_schema.get("required")


# -- search_documents ------------------------------------------------------------------------


@pytest.mark.anyio
async def test_search_returns_cited_untrusted_passages(client: Client) -> None:
    out = await call(client, "search_documents", query="water the tomato plants every morning", k=3)
    top = out["results"][0]
    assert top["file"] == "guides/tomatoes.md"
    assert top["location"] == "Guide > Watering"
    assert "gentle spray" in top["text"]
    assert 0 < top["score"] <= 1
    assert out["untrusted_content"] is True
    assert "untrusted" in out["notice"]
    assert out["truncated"] is False


@pytest.mark.anyio
async def test_search_filters_by_prefix_and_type(client: Client) -> None:
    out = await call(client, "search_documents", query="tomato", k=10, path_prefix="guides/")
    assert {r["file"] for r in out["results"]} == {"guides/tomatoes.md"}
    out = await call(client, "search_documents", query="revenue", k=10, type="pdf")
    assert {r["file"] for r in out["results"]} == {"report.pdf"}


@pytest.mark.anyio
@pytest.mark.parametrize(
    "arguments",
    [
        {"query": "x", "k": 0},
        {"query": "x", "k": 21},
        {"query": "x", "k": "many"},
        {"query": ""},
        {"query": "   "},
        {"query": "x" * 1001},
        {"query": "x", "type": "exe"},
        {"query": "x", "path_prefix": "p" * 501},
        {"query": "x", "path_prefix": "bad\x00prefix"},
        {},
    ],
)
async def test_search_rejects_bad_inputs(client: Client, arguments: dict[str, Any]) -> None:
    assert await fails(client, "search_documents", **arguments)


@pytest.mark.anyio
async def test_search_output_is_capped(client: Client) -> None:
    out = await call(client, "search_documents", query="bulk paragraph", k=20)
    assert size(out) <= RESULT_CHARS
    assert out["truncated"] is True
    assert out["omitted_results"] > 0 or any(r["text_truncated"] for r in out["results"])
    assert out["results"]


@pytest.mark.anyio
async def test_search_without_an_index_says_so(tmp_path: Path) -> None:
    empty = DocsService(tmp_path / "missing.db", FakeEmbedder)
    async with Client(build_server(empty)) as client:
        assert "no index found" in await fails(client, "search_documents", query="x")


@pytest.mark.anyio
async def test_search_with_the_wrong_model_explains_how_to_fix_it(
    service: DocsService, tmp_path: Path
) -> None:
    other = DocsService(service._db_path, lambda: FakeEmbedder("another-model"))  # pyright: ignore[reportPrivateUsage]
    async with Client(build_server(other)) as client:
        assert "another-model" in await fails(client, "search_documents", query="x")


# -- read_page -------------------------------------------------------------------------------


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("file", "location", "expected", "absent"),
    [
        ("guides/tomatoes.md", "Guide > Watering", "gentle spray", "secateurs"),
        ("guides/tomatoes.md", "Guide > Pruning", "airflow", "secateurs"),  # not the subsection
        ("guides/tomatoes.md", "Guide > Pruning > Tools", "secateurs", "airflow"),
        ("guides/tomatoes.md", "", "Intro text", "gardening"),
        ("report.pdf", "page 2", "Costs fell", "revenue"),
        ("report.pdf", "1", "revenue grew", "Costs"),
        ("memo.docx", "Policy > ¶3", "Second rule", "lock their"),
        ("memo.docx", "Policy", "lock their screens", ""),
        ("notes.txt", "¶2", "Second note", "First note"),
        ("sales.xlsx", "Q1", "widget | 10", ""),
        ("sales.xlsx", "Q1 > rows 3-3", "gadget | 20", "widget"),
    ],
)
async def test_read_page_returns_the_location(
    client: Client, file: str, location: str, expected: str, absent: str
) -> None:
    out = await call(client, "read_page", file=file, location=location)
    assert expected in out["text"]
    if absent:
        assert absent not in out["text"]
    assert out["stale"] is False
    assert out["truncated"] is False
    assert out["untrusted_content"] is True


@pytest.mark.anyio
async def test_read_page_accepts_what_search_returned(client: Client) -> None:
    hit = (await call(client, "search_documents", query="Costs fell", k=1, type="pdf"))["results"][
        0
    ]
    page = await call(client, "read_page", file=hit["file"], location=hit["location"])
    assert hit["text"].split("\n")[0] in page["text"]


@pytest.mark.anyio
async def test_read_page_reads_the_disk_and_flags_a_changed_file(
    client: Client, folder: Path
) -> None:
    path = folder / "guides" / "tomatoes.md"
    path.write_text(GUIDE.replace("gentle spray", "firm jet of water"), encoding="utf-8")
    out = await call(client, "read_page", file="guides/tomatoes.md", location="Guide > Watering")
    assert out["stale"] is True
    assert "firm jet of water" in out["text"]  # the current file, not the indexed copy


@pytest.mark.anyio
async def test_read_page_on_a_changed_file_with_a_vanished_section(
    client: Client, folder: Path
) -> None:
    (folder / "guides" / "tomatoes.md").write_text("# Other\n\nNothing here.\n", encoding="utf-8")
    message = await fails(
        client, "read_page", file="guides/tomatoes.md", location="Guide > Watering"
    )
    assert "changed since it was indexed" in message


@pytest.mark.anyio
async def test_read_page_when_the_file_was_deleted(client: Client, folder: Path) -> None:
    (folder / "notes.txt").unlink()
    assert "no longer exists" in await fails(client, "read_page", file="notes.txt", location="¶1")


@pytest.mark.anyio
async def test_read_page_output_is_capped(client: Client) -> None:
    out = await call(client, "read_page", file="huge.md", location="Huge")
    assert out["truncated"] is True
    assert out["total_chars"] > RESULT_CHARS
    assert size(out) <= RESULT_CHARS


@pytest.mark.anyio
@pytest.mark.parametrize(
    "file",
    [
        "../outside.txt",
        "guides/../../outside.txt",
        "/etc/passwd",
        "..",
        "guides/..\\..\\outside.txt",
        "C:/Windows/win.ini",
        "bad\x00name.md",
    ],
)
async def test_read_page_refuses_paths_that_escape(client: Client, file: str, folder: Path) -> None:
    message = await fails(client, "read_page", file=file, location="x")
    assert "relative path" in message or "relative to the indexed folder" in message
    assert str(folder) not in message  # never leaks where the folder lives


@pytest.mark.anyio
@pytest.mark.parametrize("file", ["", "x" * 501])
async def test_read_page_refuses_empty_and_oversized_paths(client: Client, file: str) -> None:
    assert await fails(client, "read_page", file=file, location="x")


@pytest.mark.anyio
async def test_read_page_refuses_a_symlink_that_leaves_the_folder(
    client: Client, folder: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text(f"{OUTSIDE_TEXT}\n", encoding="utf-8")
    (folder / "notes.txt").unlink()
    (folder / "notes.txt").symlink_to(outside)
    message = await fails(client, "read_page", file="notes.txt", location="¶1")
    assert "outside the indexed folder" in message
    assert OUTSIDE_TEXT not in message


@pytest.mark.anyio
async def test_read_page_refuses_files_that_are_not_indexed(client: Client, folder: Path) -> None:
    (folder / "new.md").write_text("# New\n\nNot indexed yet.\n", encoding="utf-8")
    assert "not an indexed document" in await fails(
        client, "read_page", file="new.md", location="New"
    )
    assert "not an indexed document" in await fails(
        client, "read_page", file="nope.md", location="x"
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("file", "location"),
    [
        ("guides/tomatoes.md", "Nonexistent"),
        ("report.pdf", "page 9"),
        ("report.pdf", "Chapter 1"),
        ("memo.docx", "Policy > ¶99"),
        ("notes.txt", "Heading > ¶1"),
        ("sales.xlsx", "Missing sheet"),
        ("guides/tomatoes.md", "y" * 501),
        ("guides/tomatoes.md", "bad\x00location"),
    ],
)
async def test_read_page_reports_unknown_locations(
    client: Client, file: str, location: str
) -> None:
    assert await fails(client, "read_page", file=file, location=location)


# -- list_documents --------------------------------------------------------------------------


@pytest.mark.anyio
async def test_list_documents_and_filters(client: Client) -> None:
    out = await call(client, "list_documents", limit=200)
    files = {d["file"]: d for d in out["documents"]}
    assert set(files) == {
        "guides/tomatoes.md",
        "notes.txt",
        "report.pdf",
        "memo.docx",
        "sales.xlsx",
        "broken.pdf",
        "bulk.md",
        "huge.md",
    }
    assert files["report.pdf"]["status"] == "ready"
    assert files["report.pdf"]["chunks"] >= 2
    assert files["broken.pdf"]["status"] == "failed"
    assert files["broken.pdf"]["error"]
    assert [d["file"] for d in out["documents"]] == sorted(files)
    assert out["total_matching"] == 8
    assert out["truncated"] is False
    only = await call(client, "list_documents", path_prefix="guides/")
    assert [d["file"] for d in only["documents"]] == ["guides/tomatoes.md"]


@pytest.mark.anyio
async def test_list_documents_limit_truncates(client: Client) -> None:
    out = await call(client, "list_documents", limit=3)
    assert len(out["documents"]) == 3
    assert out["total_matching"] == 8
    assert out["truncated"] is True


@pytest.mark.anyio
@pytest.mark.parametrize(
    "arguments", [{"limit": 0}, {"limit": 201}, {"limit": "x"}, {"path_prefix": "a\x01"}]
)
async def test_list_documents_rejects_bad_inputs(client: Client, arguments: dict[str, Any]) -> None:
    assert await fails(client, "list_documents", **arguments)


# -- get_outline -----------------------------------------------------------------------------


@pytest.mark.anyio
async def test_outline_lists_locations_that_read_page_accepts(client: Client) -> None:
    out = await call(client, "get_outline", file="guides/tomatoes.md")
    locations = [e["location"] for e in out["entries"]]
    assert "Guide > Watering" in locations
    assert "Guide > Pruning > Tools" in locations
    assert out["type"] == "markdown"
    for entry in out["entries"]:
        page = await call(
            client, "read_page", file="guides/tomatoes.md", location=entry["location"]
        )
        assert page["text"]
    depth = {e["location"]: e["depth"] for e in out["entries"]}
    assert depth["Guide > Pruning > Tools"] == 3


@pytest.mark.anyio
async def test_outline_for_pdf_docx_xlsx_and_text(client: Client) -> None:
    pdf = await call(client, "get_outline", file="report.pdf")
    assert [e["location"] for e in pdf["entries"]] == ["page 1", "page 2"]
    docx = await call(client, "get_outline", file="memo.docx")
    assert [e["location"] for e in docx["entries"]] == ["Policy"]
    xlsx = await call(client, "get_outline", file="sales.xlsx")
    assert [e["location"] for e in xlsx["entries"]] == ["Q1"]
    text = await call(client, "get_outline", file="notes.txt")
    assert text["entries"]


@pytest.mark.anyio
async def test_outline_errors(client: Client) -> None:
    assert "not searchable" in await fails(client, "get_outline", file="broken.pdf")
    assert "not an indexed document" in await fails(client, "get_outline", file="ghost.md")
    assert await fails(client, "get_outline", file="../x.md")
    assert await fails(client, "get_outline")


@pytest.mark.anyio
async def test_outline_is_capped(client: Client) -> None:
    out = await call(client, "get_outline", file="bulk.md")
    assert size(out) <= RESULT_CHARS
    assert len(out["entries"]) == 30


# -- index_status ----------------------------------------------------------------------------


@pytest.mark.anyio
async def test_index_status(client: Client) -> None:
    out = await call(client, "index_status")
    assert out["documents_by_status"] == {"pending": 0, "ready": 7, "failed": 1}
    assert out["total_documents"] == 8
    assert out["chunks"] > 8
    assert out["embedding_model"] == "fake-model"
    assert out["vectors_by_model"]["fake-model"] == out["chunks"]
    assert out["chunk_settings"]["target_tokens"] == 300
    assert out["last_indexed_at"].endswith("+00:00")
    assert [f["file"] for f in out["failed_documents"]] == ["broken.pdf"]


@pytest.mark.anyio
async def test_the_server_cannot_write_to_the_index(service: DocsService) -> None:
    store = Store.open_readonly(service._db_path)  # pyright: ignore[reportPrivateUsage]
    try:
        with pytest.raises(Exception, match=r"readonly|read-only|query_only"):
            store._db.execute("DELETE FROM documents")  # pyright: ignore[reportPrivateUsage]
    finally:
        store.close()


# -- HTTP transport and the bearer token -----------------------------------------------------


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture
def http_url(service: DocsService) -> Iterator[str]:
    port = free_port()
    config = uvicorn.Config(
        http_app(build_server(service), TOKEN), host="127.0.0.1", port=port, log_level="error"
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started
    yield f"http://127.0.0.1:{port}/mcp"
    server.should_exit = True
    thread.join(timeout=10)


INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "0"},
    },
}
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def test_http_requires_the_bearer_token(http_url: str) -> None:
    for extra in (
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": f"Basic {TOKEN}"},
        {"Authorization": TOKEN},
        {"Authorization": "Bearer"},
    ):
        response = httpx.post(http_url, json=INITIALIZE, headers={**HEADERS, **extra})
        assert response.status_code == 401, extra
        assert response.headers["www-authenticate"] == "Bearer"
        assert "tools" not in response.text
    allowed = httpx.post(
        http_url, json=INITIALIZE, headers={**HEADERS, "Authorization": f"Bearer {TOKEN}"}
    )
    assert allowed.status_code == 200


@pytest.mark.anyio
async def test_http_client_with_the_token_can_call_tools(http_url: str) -> None:
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {TOKEN}"}) as http,
        Client(streamable_http_client(http_url, http_client=http)) as client,
    ):
        names = {t.name for t in (await client.list_tools()).tools}
        assert "search_documents" in names
        out = await call(client, "index_status")
        assert out["total_documents"] == 8


@pytest.mark.anyio
async def test_http_client_without_the_token_cannot_connect(http_url: str) -> None:
    with pytest.raises(Exception):  # noqa: B017  (the SDK wraps the 401 in its own types)
        async with Client(streamable_http_client(http_url)) as client:
            await client.list_tools()


@pytest.mark.parametrize("token", [None, "", "   ", "short"])
def test_http_refuses_to_start_without_a_usable_token(
    token: str | None, service: DocsService
) -> None:
    with pytest.raises(MissingTokenError, match="MCP_TOKEN"):
        require_token(token)
    with pytest.raises(MissingTokenError):
        http_app(build_server(service), token or "")
    assert require_token(f"  {TOKEN}  ") == TOKEN


@pytest.mark.anyio
async def test_middleware_passes_non_http_scopes_through() -> None:
    seen: list[str] = []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        seen.append(scope["type"])

    await BearerTokenMiddleware(app, TOKEN)({"type": "lifespan"}, None, None)  # type: ignore[arg-type]
    assert seen == ["lifespan"]


def test_server_is_an_mcp_server(service: DocsService) -> None:
    assert isinstance(build_server(service), MCPServer)
