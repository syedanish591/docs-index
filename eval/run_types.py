"""Types shared by the metrics runner and any search function it evaluates."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Hit:
    """One cited result. ``file`` is relative to corpus/; ``location`` as in eval.corpus."""

    file: str
    location: str = ""
    score: float = 0.0


@dataclass(frozen=True)
class SearchResult:
    hits: list[Hit] = field(default_factory=lambda: [])
    abstained: bool = False  # the system declined to answer (nothing relevant enough)


SearchFn = Callable[[str, int], SearchResult]
"""A search function takes (query, k) and returns up to k ranked hits."""
