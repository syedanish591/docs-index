"""A deterministic embedder for unit tests: hashed bag of words, no model download."""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Sequence

from docs_index.store import VECTOR_DIM

_WORD = re.compile(r"[a-z0-9]+")


class FakeEmbedder:
    """Texts that share words get similar vectors. Counts calls so tests can check caching."""

    def __init__(self, name: str = "fake-model") -> None:
        self._name = name
        self.document_texts: list[str] = []

    @property
    def name(self) -> str:
        return self._name

    @property
    def dim(self) -> int:
        return VECTOR_DIM

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * VECTOR_DIM
        for word in _WORD.findall(text.lower()):
            digest = hashlib.sha256(word.encode()).digest()
            vector[int.from_bytes(digest[:4], "big") % VECTOR_DIM] += 1.0
        norm = math.sqrt(sum(x * x for x in vector)) or 1.0
        return [x / norm for x in vector]

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        self.document_texts += list(texts)
        return [self._vector(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text)
