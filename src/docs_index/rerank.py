"""Rerankers: score each (query, passage) pair together with a cross-encoder.

A cross-encoder reads the question and a passage at the same time, so it is slower than comparing
two stored vectors but ranks much better. It is run only on the few best candidates of the first
stage. ``Reranker`` is the interface; ``FastReranker`` runs an ONNX model through fastembed.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol

from docs_index.embeddings import DEFAULT_MODEL_DIR

DEFAULT_RERANK_MODEL = "Xenova/ms-marco-MiniLM-L-6-v2"
# The model reads at most this many characters of a passage (about 512 tokens); more is cut off.
MAX_PASSAGE_CHARS = 2000


class Reranker(Protocol):
    @property
    def name(self) -> str: ...

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        """One relevance score per passage, higher is better. Scores are not similarities."""
        ...


class FastReranker:
    """A fastembed cross-encoder (ONNX, CPU), downloaded on first use into ``cache_dir``."""

    def __init__(
        self, model: str = DEFAULT_RERANK_MODEL, cache_dir: Path = DEFAULT_MODEL_DIR
    ) -> None:
        from fastembed.rerank.cross_encoder import (  # pyright: ignore[reportMissingTypeStubs]
            TextCrossEncoder,
        )

        self._name = model
        self._model: Any = TextCrossEncoder(model_name=model, cache_dir=str(cache_dir))

    @property
    def name(self) -> str:
        return self._name

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        if not passages:
            return []
        cut = [text[:MAX_PASSAGE_CHARS] for text in passages]
        return [float(s) for s in self._model.rerank(query, cut)]


class LazyReranker:
    """Loads the real reranker on first use and shares it between threads."""

    def __init__(self, name: str, factory: Callable[[], Reranker]) -> None:
        self._name = name
        self._factory = factory
        self._inner: Reranker | None = None
        self._lock = threading.Lock()

    @property
    def name(self) -> str:
        return self._name

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        with self._lock:
            if self._inner is None:
                self._inner = self._factory()
            inner = self._inner
        return inner.score(query, passages)
