"""A deliberately naive file-level BM25 search, used as the baseline in eval/results.md.

It reads whole files (no chunking, no embeddings) and cites files only, never locations. It exists
so `make eval` produces real numbers before the project's own search is built, and to show how
much the real retriever improves on a keyword baseline. It is not part of the product.
"""

from __future__ import annotations

import math
import re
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


class FileBM25:
    def __init__(self, corpus: Path) -> None:
        self._names: list[str] = []
        self._counts: list[Counter[str]] = []
        for path in corpus_files(corpus):
            tokens = tokenise(full_text(path))
            self._names.append(path.relative_to(corpus).as_posix())
            self._counts.append(Counter(tokens))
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
        scored: list[tuple[float, str]] = []
        for name, counts, length in zip(self._names, self._counts, self._lengths, strict=True):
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
                scored.append((score, name))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return SearchResult(hits=[Hit(file=name, score=score) for score, name in scored[:k]])
