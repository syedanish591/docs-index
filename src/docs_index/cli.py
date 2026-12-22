"""Command-line entry point."""

from __future__ import annotations

import argparse
import logging
import statistics
import sys
import threading
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from docs_index import __version__
from docs_index.answer import Answer, EscalationPolicy, answer_question
from docs_index.chunker import DEFAULT_CONFIG, ChunkConfig
from docs_index.embeddings import (
    DEFAULT_CACHE,
    DEFAULT_MODEL,
    DEFAULT_MODEL_DIR,
    CachedEmbedder,
    FastEmbedder,
    LazyEmbedder,
)
from docs_index.indexer import IndexReport, index_folder
from docs_index.llm import DEFAULT_CACHE as LLM_CACHE
from docs_index.llm import AllProvidersFailed, ResponseCache, build_chain
from docs_index.models import DocumentType
from docs_index.observability import configure_logging, register_secret
from docs_index.rerank import FastReranker
from docs_index.search import Filters, ModelMismatchError, SearchHit, search
from docs_index.settings import Settings
from docs_index.store import Store
from docs_index.sync import Syncer, SyncOptions

DEFAULT_DB = Path(".docs-index/index.db")
SYNC_DEFAULTS = SyncOptions()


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
    find = commands.add_parser("search", help="hybrid (keyword + semantic) search over an index")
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
    find.add_argument(
        "--mode",
        choices=["vector", "keyword", "hybrid"],
        default="hybrid",
        help="vector only, keyword only, or both fused (default)",
    )
    find.add_argument(
        "--no-rerank", action="store_true", help="skip the cross-encoder rescoring step"
    )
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
    watch = commands.add_parser(
        "watch", help="index a folder, then keep the index in step as files change"
    )
    watch.add_argument("folder", type=Path)
    watch.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"default: {DEFAULT_DB}")
    watch.add_argument("--model", default=DEFAULT_MODEL, help=f"default: {DEFAULT_MODEL}")
    watch.add_argument("--no-embed", action="store_true", help="index text only (no model)")
    watch.add_argument("--embedding-cache", type=Path, default=DEFAULT_CACHE)
    _add_sync_options(watch)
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
    serve.add_argument(
        "--watch",
        action="store_true",
        help="also keep the index in step with --root while serving (needs --root or an index)",
    )
    _add_sync_options(serve)
    serve.add_argument("--http", action="store_true", help="Streamable HTTP; needs MCP_TOKEN")
    serve.add_argument("--host", help="HTTP bind address (default 127.0.0.1, or MCP_HOST)")
    serve.add_argument("--port", type=int, help="HTTP port (default 8765, or MCP_PORT)")
    ui = commands.add_parser(
        "ui", help="local web app: connect folders, watch them index, ask questions"
    )
    ui.add_argument("--port", type=_port, default=8790, help="default: %(default)s")
    ui.add_argument("--no-browser", action="store_true", help="only print the link")
    ui.add_argument(
        "--data-dir", type=Path, help="where indexes and history live (default: app data)"
    )
    return parser


def _port(text: str) -> int:
    if not text.isdigit() or not 1 <= int(text) <= 65535:
        raise argparse.ArgumentTypeError(f"{text!r} is not a port between 1 and 65535")
    return int(text)


def _add_sync_options(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("folder sync")
    group.add_argument(
        "--scan-interval",
        type=float,
        default=SYNC_DEFAULTS.scan_interval,
        help="seconds between full reconciliation scans (default %(default)s)",
    )
    group.add_argument(
        "--poll",
        nargs="?",
        type=float,
        const=15.0,
        metavar="SECONDS",
        help="no file events: rescan every SECONDS (default 15); for network or cloud-synced "
        "folders",
    )
    group.add_argument(
        "--debounce",
        type=float,
        default=SYNC_DEFAULTS.debounce,
        help="seconds of quiet after a change before indexing it (default %(default)s)",
    )


def sync_options(args: argparse.Namespace) -> SyncOptions:
    poll = args.poll is not None
    return SyncOptions(
        debounce=args.debounce,
        scan_interval=args.poll if poll else args.scan_interval,
        poll=poll,
    )


def chunk_config_from_meta(meta: dict[str, str]) -> ChunkConfig:
    """The chunk settings the index was built with, so a watcher does not re-index everything."""
    try:
        return ChunkConfig(
            target_tokens=int(meta["chunk_target_tokens"]),
            max_tokens=int(meta["chunk_max_tokens"]),
            overlap_tokens=int(meta["chunk_overlap_tokens"]),
            min_chars=int(meta["chunk_min_chars"]),
        )
    except (KeyError, ValueError):
        return DEFAULT_CONFIG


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
    if report.renamed:
        lines[0] = lines[0].replace("  removed:", f"  renamed: {report.renamed}  removed:")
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
    if args.command == "watch":
        return _watch(args)
    if args.command == "ui":
        from docs_index.gui.launch import run  # imported here: the web stack loads only for `ui`

        return run(args.port, args.data_dir, not args.no_browser)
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


def _reranker(settings: Settings) -> FastReranker | None:
    """The configured cross-encoder, or None when reranking is switched off."""
    if not settings.rerank_enabled:
        return None
    return FastReranker(settings.rerank_model, DEFAULT_MODEL_DIR)


def _search(args: argparse.Namespace) -> int:
    if not args.db.is_file():
        print(
            f"error: no index at {args.db}; run `docs-index index <folder>` first", file=sys.stderr
        )
        return 2
    filters = Filters(
        args.path_prefix, frozenset(DocumentType(t) for t in args.type) if args.type else None
    )
    settings = Settings()
    options = replace(settings.search_options(), mode=args.mode)
    reranker = None if args.no_rerank else _reranker(settings)
    store = Store.open(args.db)
    try:
        hits = search(
            store,
            FastEmbedder(args.model, DEFAULT_MODEL_DIR),
            args.query,
            args.k,
            filters,
            reranker=reranker,
            options=options,
        )
    except (ValueError, ModelMismatchError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    finally:
        store.close()
    print(format_hits(hits, args.full))
    return 0


def _watch(args: argparse.Namespace) -> int:
    if not args.folder.is_dir():
        print(f"error: {args.folder} is not a folder", file=sys.stderr)
        return 2
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    store = Store.open(args.db)  # migrate before the worker thread opens its own connection
    config = chunk_config_from_meta(store.meta())
    store.close()
    name, cache = args.model, args.embedding_cache
    factory = (
        None
        if args.no_embed
        else lambda: CachedEmbedder(FastEmbedder(name, DEFAULT_MODEL_DIR), cache)
    )
    syncer = Syncer(args.folder, args.db, config, factory, sync_options(args))
    syncer.start()
    print(f"watching {args.folder.resolve()} (Ctrl-C to stop)", file=sys.stderr)
    try:
        _block_until_interrupted()
    except KeyboardInterrupt:
        pass
    finally:
        syncer.stop()
    return 0


def _block_until_interrupted() -> None:
    threading.Event().wait()


def _serve(args: argparse.Namespace) -> int:
    # Imported here so the other commands do not pay for the MCP SDK.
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
    if not args.db.is_file() and not (args.watch and args.root is not None):
        print(
            f"error: no index at {args.db}; run `docs-index index <folder>` first", file=sys.stderr
        )
        return 2
    if args.root is not None and not args.root.is_dir():
        print(f"error: {args.root} is not a folder", file=sys.stderr)
        return 2
    # stdout belongs to the protocol on stdio: log to stderr only.
    configure_logging(settings.log_format, getattr(logging, settings.log_level))
    register_secret(token)
    for key in (settings.gemini_api_key, settings.groq_api_key):
        register_secret(key.get_secret_value() if key else None)
    model, model_dir = args.model, DEFAULT_MODEL_DIR
    shared = LazyEmbedder(model, lambda: FastEmbedder(model, model_dir))
    syncer: Syncer | None = None
    if args.watch:
        store = Store.open(args.db)  # creates or migrates; the server only ever reads
        meta = store.meta()
        store.close()
        root = args.root or (Path(meta["root"]) if "root" in meta else None)
        if root is None or not root.is_dir():
            print("error: --watch needs --root (the folder to keep in sync)", file=sys.stderr)
            return 2
        cache = DEFAULT_CACHE
        syncer = Syncer(
            root,
            args.db,
            chunk_config_from_meta(meta),
            lambda: CachedEmbedder(shared, cache),
            sync_options(args),
        )
    rerank_model = settings.rerank_model
    service = DocsService(
        args.db,
        lambda: shared,
        args.root,
        live_status=syncer.status if syncer else None,
        reranker_factory=(
            (lambda: FastReranker(rerank_model, model_dir)) if settings.rerank_enabled else None
        ),
        search_options=settings.search_options(),
    )
    threading.Thread(target=service.warm_up, daemon=True).start()
    server = build_server(service)
    if syncer is not None:
        syncer.start()
    try:
        if args.http:
            serve_http(
                server,
                token,
                args.host or settings.mcp_host,
                args.port or settings.mcp_port,
                settings.http_limits(),
                service.healthy,
            )
        else:
            serve_stdio(server)
    finally:
        if syncer is not None:
            syncer.stop()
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
    strong = build_chain(settings, cache, strong=True) if settings.escalation_enabled else None
    if strong is not None and not strong.providers:
        strong = None
    escalation = EscalationPolicy(
        settings.escalation_min_similarity, settings.escalation_min_coverage
    )
    store = Store.open(args.db)
    try:
        answer = answer_question(
            args.question,
            store,
            FastEmbedder(args.model, DEFAULT_MODEL_DIR),
            build_chain(settings, cache),
            threshold=threshold,
            reranker=_reranker(settings),
            options=settings.search_options(),
            strong_llm=strong,
            escalation=escalation,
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
        f"\n[{note}status {answer.status}, best retrieval score {answer.top_score:.3f}; "
        f"answered by {source}, {answer.llm_calls} LLM call(s)"
        f"{', escalated' if answer.escalated else ''}{', cached' if answer.cached else ''}]",
        file=sys.stderr,
    )
    return 0
