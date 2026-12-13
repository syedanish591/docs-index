"""Measure how long a change takes to become visible to the MCP search tool.

Uses the real embedding model, the default watcher settings and a copy of 12 corpus pages, then
adds, edits, renames and deletes a page (N trials each) and times save -> visible through
``DocsService.search_documents`` (the code behind the MCP tool).

    uv run python scripts/measure_sync_latency.py [trials]
"""

from __future__ import annotations

import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path

from docs_index.chunker import DEFAULT_CONFIG
from docs_index.embeddings import (
    DEFAULT_CACHE,
    DEFAULT_MODEL,
    DEFAULT_MODEL_DIR,
    CachedEmbedder,
    FastEmbedder,
    LazyEmbedder,
)
from docs_index.service import DocsService
from docs_index.sync import Syncer, SyncOptions

ROOT = Path(__file__).resolve().parent.parent
PAGE = "# {title}\n\n{body}\n"


def until(probe, timeout: float = 60.0) -> float:  # type: ignore[no-untyped-def]
    start = time.perf_counter()
    while time.perf_counter() - start < timeout:
        if probe():
            return time.perf_counter() - start
        time.sleep(0.01)
    raise TimeoutError


def main() -> None:
    trials = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    work = Path(tempfile.mkdtemp(prefix="sync-latency-"))
    folder, db = work / "docs", work / "index.db"
    folder.mkdir()
    for page in sorted((ROOT / "corpus" / "fastapi" / "tutorial").glob("*.md"))[:12]:
        shutil.copy(page, folder / page.name)
    shared = LazyEmbedder(DEFAULT_MODEL, lambda: FastEmbedder(DEFAULT_MODEL, DEFAULT_MODEL_DIR))
    syncer = Syncer(
        folder, db, DEFAULT_CONFIG, lambda: CachedEmbedder(shared, DEFAULT_CACHE), SyncOptions()
    )
    started = time.perf_counter()
    syncer.start()
    syncer.wait_idle(300)
    pages = len(list(folder.glob("*.md")))
    print(f"initial scan of {pages} pages: {time.perf_counter() - started:.1f} s")
    service = DocsService(db, lambda: shared, folder, live_status=syncer.status)
    service.warm_up()

    def top(query: str, file: str, word: str = "") -> bool:
        return any(
            r.file == file and word in r.text for r in service.search_documents(query, 3).results
        )

    def listed(file: str) -> bool:
        return any(d.file == file for d in service.list_documents(limit=200).documents)

    results: dict[str, list[float]] = {"add": [], "edit": [], "rename": [], "delete": []}

    def run_trial(n: int) -> None:
        word = f"zyxwv{n}qrst"
        page = folder / f"probe-{n}.md"
        t0 = time.perf_counter()
        page.write_text(
            PAGE.format(title=f"Probe {n}", body=f"The {word} marker sentence about whales.")
        )
        until(lambda: top(f"{word} marker whales", page.name, word))
        results["add"].append(time.perf_counter() - t0)

        word2 = f"plmokn{n}ijb"
        t0 = time.perf_counter()
        page.write_text(
            PAGE.format(title=f"Probe {n}", body=f"Now the {word2} marker about dolphins.")
        )
        until(lambda: top(f"{word2} marker dolphins", page.name, word2))
        results["edit"].append(time.perf_counter() - t0)

        moved = folder / f"moved-{n}.md"
        t0 = time.perf_counter()
        page.rename(moved)
        until(lambda: top(f"{word2} marker dolphins", moved.name, word2) and not listed(page.name))
        results["rename"].append(time.perf_counter() - t0)

        t0 = time.perf_counter()
        moved.unlink()
        until(lambda: not listed(moved.name))
        results["delete"].append(time.perf_counter() - t0)

    for n in range(trials):
        run_trial(n)

    syncer.stop()
    print(f"\nsave -> visible through search_documents / list_documents, {trials} trials each:")
    for name, values in results.items():
        print(
            f"  {name:7} median {statistics.median(values):.2f} s   "
            f"min {min(values):.2f} s   max {max(values):.2f} s"
        )
    shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
