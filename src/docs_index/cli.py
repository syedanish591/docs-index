"""Command-line entry point."""

from __future__ import annotations

import argparse
import statistics
import sys
from collections.abc import Sequence
from pathlib import Path

from docs_index import __version__
from docs_index.chunker import DEFAULT_CONFIG, ChunkConfig
from docs_index.embeddings import (
    DEFAULT_CACHE,
    DEFAULT_MODEL,
    DEFAULT_MODEL_DIR,
    CachedEmbedder,
    FastEmbedder,
)
from docs_index.indexer import IndexReport, index_folder
from docs_index.models import DocumentType
from docs_index.search import Filters, ModelMismatchError, SearchHit, search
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
    return parser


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
