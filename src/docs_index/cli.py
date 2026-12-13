"""Command-line entry point."""

from __future__ import annotations

import argparse
import logging
import statistics
import sys
from collections.abc import Sequence
from pathlib import Path

from docs_index import __version__
from docs_index.answer import Answer, answer_question
from docs_index.chunker import DEFAULT_CONFIG, ChunkConfig
from docs_index.embeddings import (
    DEFAULT_CACHE,
    DEFAULT_MODEL,
    DEFAULT_MODEL_DIR,
    CachedEmbedder,
    FastEmbedder,
)
from docs_index.indexer import IndexReport, index_folder
from docs_index.llm import DEFAULT_CACHE as LLM_CACHE
from docs_index.llm import AllProvidersFailed, ResponseCache, build_chain
from docs_index.models import DocumentType
from docs_index.search import Filters, ModelMismatchError, SearchHit, search
from docs_index.settings import Settings
from docs_index.store import Store

DEFAULT_DB = Path(".docs-index/index.db")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="docs-index", description=__doc__)
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command")
    index = commands.add_parser("index", help="index a folder of documents into a SQLite file")
    index.add_argument("folder", type=Path)
    index.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"default: {DEFAULT_DB}")
    index.add_argument(
        "--chunk-tokens", type=int, default=DEFAULT_CONFIG.target_tokens, help="target chunk size"
    )
    index.add_argument(
        "--min-chunk-chars",
        type=int,
        default=DEFAULT_CONFIG.min_chars,
        help="merge chunks shorter than this into a neighbour of the same section",
    )
    index.add_argument("--model", default=DEFAULT_MODEL, help=f"default: {DEFAULT_MODEL}")
    index.add_argument(
        "--no-embed", action="store_true", help="index text only, without vectors (no model needed)"
    )
    index.add_argument("--embedding-cache", type=Path, default=DEFAULT_CACHE)
    find = commands.add_parser("search", help="semantic search over an index")
    find.add_argument("query")
    find.add_argument("-k", type=int, default=5, help="number of results (default 5)")
    find.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"default: {DEFAULT_DB}")
    find.add_argument("--model", default=DEFAULT_MODEL, help=f"default: {DEFAULT_MODEL}")
    find.add_argument("--path-prefix", help="only documents whose path starts with this")
    find.add_argument(
        "--type",
        action="append",
        choices=[t.value for t in DocumentType],
        help="only this document type (repeatable)",
    )
    find.add_argument("--full", action="store_true", help="print whole chunks, not a snippet")
    ask = commands.add_parser("ask", help="answer a question from the index, with citations")
    ask.add_argument("question")
    ask.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"default: {DEFAULT_DB}")
    ask.add_argument(
        "--model", default=DEFAULT_MODEL, help=f"embedding model, default {DEFAULT_MODEL}"
    )
    ask.add_argument(
        "--threshold",
        type=float,
        help="refuse when the best chunk scores below this (default: REFUSAL_THRESHOLD setting)",
    )
    ask.add_argument("--cache", action="store_true", help=f"cache LLM replies in {LLM_CACHE}")
    ask.add_argument("-v", "--verbose", action="store_true", help="log which provider answered")
    serve = commands.add_parser(
        "serve",
        help="serve the index to MCP clients (stdio by default, --http for Streamable HTTP)",
    )
    serve.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"default: {DEFAULT_DB}")
    serve.add_argument(
        "--root", type=Path, help="the indexed folder (default: the one recorded in the index)"
    )
    serve.add_argument(
        "--model", default=DEFAULT_MODEL, help=f"embedding model, default {DEFAULT_MODEL}"
    )
    serve.add_argument("--http", action="store_true", help="Streamable HTTP; needs MCP_TOKEN")
    serve.add_argument("--host", help="HTTP bind address (default 127.0.0.1, or MCP_HOST)")
    serve.add_argument("--port", type=int, help="HTTP port (default 8765, or MCP_PORT)")
    return parser


def format_answer(answer: Answer) -> str:
    lines = [answer.text]
    if answer.citations:
        lines += ["", "Sources:"]
        for number, citation in enumerate(answer.citations, start=1):
            place = f"  [{citation.location}]" if citation.location else ""
            lines.append(f"  [{number}] {citation.file}{place}  ->  {citation.link}")
    return "\n".join(lines)


def format_hits(hits: list[SearchHit], full: bool = False) -> str:
    if not hits:
        return "no results"
    blocks: list[str] = []
    for rank, hit in enumerate(hits, start=1):
        body = hit.text if full else " ".join(hit.text.split())[:240]
        place = f"{hit.file}  [{hit.location}]" if hit.location else hit.file
        blocks.append(f"{rank}. {hit.score:.3f}  {place}\n   {body}")
    return "\n".join(blocks)


def format_report(report: IndexReport, sizes: list[int]) -> str:
    lines = [
        f"new: {report.new}  unchanged: {report.unchanged}  updated: {report.updated}  "
        f"failed: {report.failed}  removed: {report.removed}  (skipped files: {report.skipped})"
    ]
    for path, error in report.failures:
        lines.append(f"  failed: {path}: {error}")
    if sizes:
        ordered = sorted(sizes)
        lines.append(
            f"chunks: {len(sizes)}  chars min/median/p95/max: {ordered[0]}/"
            f"{int(statistics.median(ordered))}/{ordered[int(0.95 * (len(ordered) - 1))]}/"
            f"{ordered[-1]}"
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "search":
        return _search(args)
    if args.command == "ask":
        return _ask(args)
    if args.command == "serve":
        return _serve(args)
    if args.command != "index":
        parser.print_help()
        return 0
    if not args.folder.is_dir():
        print(f"error: {args.folder} is not a folder", file=sys.stderr)
        return 2
    try:
        config = ChunkConfig(
            target_tokens=args.chunk_tokens,
            max_tokens=max(DEFAULT_CONFIG.max_tokens, args.chunk_tokens),
            overlap_tokens=DEFAULT_CONFIG.overlap_tokens,
            min_chars=args.min_chunk_chars,
        )
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    store = Store.open(args.db)
    embedder = (
        None
        if args.no_embed
        else CachedEmbedder(FastEmbedder(args.model, DEFAULT_MODEL_DIR), args.embedding_cache)
    )
    try:
        report = index_folder(args.folder, store, config, embedder)
        print(format_report(report, store.chunk_sizes()))
        if embedder is not None:
            print(f"embeddings: {embedder.misses} computed, {embedder.hits} from cache")
    finally:
        store.close()
        if embedder is not None:
            embedder.close()
    return 0


def _search(args: argparse.Namespace) -> int:
    if not args.db.is_file():
        print(
            f"error: no index at {args.db}; run `docs-index index <folder>` first", file=sys.stderr
        )
        return 2
    filters = Filters(
        args.path_prefix, frozenset(DocumentType(t) for t in args.type) if args.type else None
    )
    store = Store.open(args.db)
    try:
        hits = search(
            store, FastEmbedder(args.model, DEFAULT_MODEL_DIR), args.query, args.k, filters
        )
    except (ValueError, ModelMismatchError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    finally:
        store.close()
    print(format_hits(hits, args.full))
    return 0


def _serve(args: argparse.Namespace) -> int:
    # Imported here so the other commands do not pay for the MCP SDK.
    import threading

    from docs_index.mcp_server import (
        MissingTokenError,
        build_server,
        require_token,
        serve_http,
        serve_stdio,
    )
    from docs_index.service import DocsService

    settings = Settings()
    token = ""
    if args.http:
        try:
            token = require_token(
                settings.mcp_token.get_secret_value() if settings.mcp_token else None
            )
        except MissingTokenError as error:
            print(f"error: {error}", file=sys.stderr)
            return 2
    if not args.db.is_file():
        print(
            f"error: no index at {args.db}; run `docs-index index <folder>` first", file=sys.stderr
        )
        return 2
    if args.root is not None and not args.root.is_dir():
        print(f"error: {args.root} is not a folder", file=sys.stderr)
        return 2
    model, model_dir = args.model, DEFAULT_MODEL_DIR
    service = DocsService(args.db, lambda: FastEmbedder(model, model_dir), args.root)
    # stdout belongs to the protocol on stdio: log to stderr only.
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    threading.Thread(target=service.warm_up, daemon=True).start()
    server = build_server(service)
    if args.http:
        serve_http(server, token, args.host or settings.mcp_host, args.port or settings.mcp_port)
    else:
        serve_stdio(server)
    return 0


def _ask(args: argparse.Namespace) -> int:
    if not args.db.is_file():
        print(
            f"error: no index at {args.db}; run `docs-index index <folder>` first", file=sys.stderr
        )
        return 2
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    settings = Settings()
    threshold = settings.refusal_threshold if args.threshold is None else args.threshold
    cache = ResponseCache(LLM_CACHE) if args.cache else None
    store = Store.open(args.db)
    try:
        answer = answer_question(
            args.question,
            store,
            FastEmbedder(args.model, DEFAULT_MODEL_DIR),
            build_chain(settings, cache),
            threshold=threshold,
        )
    except (ValueError, ModelMismatchError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except AllProvidersFailed as error:
        print(f"error: {error}", file=sys.stderr)
        return 3
    finally:
        store.close()
        if cache is not None:
            cache.close()
    print(format_answer(answer))
    source = f"{answer.provider} ({answer.model})" if answer.provider else "no LLM call"
    note = f"reason: {answer.reason}, " if answer.reason else ""
    print(
        f"\n[{note}best retrieval score {answer.top_score:.3f}; answered by {source}"
        f"{', cached' if answer.cached else ''}]",
        file=sys.stderr,
    )
    return 0
