"""Naive BM25 keyword baselines, used in eval/results.md. They are not part of the product.

* ``FileBM25``: whole files, no chunking, cites files only (the milestone 1 baseline).
* ``ChunkBM25``: the chunks stored by ``docs-index index`` (milestone 2), cites file + location.
  It reads the SQLite file with plain SQL, so it does not depend on the code that built it, and
  it indexes each chunk's heading path together with its text.

Both exist to show how much the real retriever improves on a keyword search.
"""

from __future__ import annotations

import math
import re
import sqlite3
from collections import Counter
from pathlib import Path

from eval.corpus import full_text
from eval.run_types import Hit, SearchResult
from eval.verify_questions import corpus_files

_TOKEN = re.compile(r"[a-z0-9_]+")
K1 = 1.5
B = 0.75


def tokenise(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


class _BM25:
    """BM25 over a list of (file, location, text) entries."""

    def __init__(self, entries: list[tuple[str, str, str]]) -> None:
        self._entries = [(file, location) for file, location, _ in entries]
        self._counts = [Counter(tokenise(text)) for _, _, text in entries]
        self._lengths = [sum(c.values()) for c in self._counts]
        self._average = sum(self._lengths) / max(len(self._lengths), 1)
        document_frequency: Counter[str] = Counter()
        for counts in self._counts:
            document_frequency.update(counts.keys())
        total = len(self._counts)
        self._idf = {
            term: math.log(1 + (total - df + 0.5) / (df + 0.5))
            for term, df in document_frequency.items()
        }

    def __call__(self, query: str, k: int) -> SearchResult:
        terms = set(tokenise(query)) & self._idf.keys()
        if not terms:
            return SearchResult(hits=[], abstained=True)
        scored: list[tuple[float, str, str]] = []
        for (file, location), counts, length in zip(
            self._entries, self._counts, self._lengths, strict=True
        ):
            score = 0.0
            for term in terms:
                frequency = counts.get(term, 0)
                if frequency:
                    norm = (
                        frequency
                        * (K1 + 1)
                        / (frequency + K1 * (1 - B + B * length / self._average))
                    )
                    score += self._idf[term] * norm
            if score > 0:
                scored.append((score, file, location))
        scored.sort(key=lambda item: (-item[0], item[1], item[2]))
        return SearchResult(
            hits=[
                Hit(file=file, location=location, score=score)
                for score, file, location in scored[:k]
            ]
        )


class FileBM25(_BM25):
    def __init__(self, corpus: Path) -> None:
        super().__init__(
            [
                (path.relative_to(corpus).as_posix(), "", full_text(path))
                for path in corpus_files(corpus)
            ]
        )


class ChunkBM25(_BM25):
    def __init__(self, db: Path) -> None:
        connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            rows = connection.execute(
                "SELECT d.path, c.citation, replace(c.heading_path, char(31), ' ') || ' ' || c.text"
                " FROM chunks c JOIN documents d ON d.id = c.document_id"
                " WHERE d.status = 'ready' ORDER BY d.path, c.ordinal"
            ).fetchall()
        finally:
            connection.close()
        super().__init__([(str(path), str(citation), str(text)) for path, citation, text in rows])
