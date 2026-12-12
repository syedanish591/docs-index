"""Command-line entry point. Subcommands are added in later milestones."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from docs_index import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="docs-index", description=__doc__)
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    build_parser().parse_args(argv)
    return 0
