"""Command-line entry point."""

from __future__ import annotations

import argparse
import statistics
import sys
from collections.abc import Sequence
from pathlib import Path

from docs_index import __version__
from docs_index.indexer import IndexReport, index_folder
from docs_index.store import Store

DEFAULT_DB = Path(".docs-index/index.db")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="docs-index", description=__doc__)
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command")
    index = commands.add_parser("index", help="index a folder of documents into a SQLite file")
    index.add_argument("folder", type=Path)
    index.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"default: {DEFAULT_DB}")
    return parser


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
    if args.command != "index":
        parser.print_help()
        return 0
    if not args.folder.is_dir():
        print(f"error: {args.folder} is not a folder", file=sys.stderr)
        return 2
    store = Store.open(args.db)
    try:
        report = index_folder(args.folder, store)
        print(format_report(report, store.chunk_sizes()))
    finally:
        store.close()
    return 0
