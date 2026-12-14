"""The reranker wrappers, with the ONNX model replaced by a stub."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest

from docs_index.rerank import MAX_PASSAGE_CHARS, FastReranker, LazyReranker


class StubModel:
    last: StubModel | None = None

    def __init__(self, model_name: str, cache_dir: str) -> None:
        self.model_name, self.cache_dir = model_name, cache_dir
        self.seen: list[str] = []
        StubModel.last = self

    def rerank(self, query: str, passages: list[str]) -> list[float]:
        self.seen = passages
        return [float(len(p)) for p in passages]


@pytest.fixture
def stub(monkeypatch: pytest.MonkeyPatch) -> type[StubModel]:
    import fastembed.rerank.cross_encoder as module

    monkeypatch.setattr(module, "TextCrossEncoder", StubModel)
    return StubModel


def test_fast_reranker_scores_each_passage_and_cuts_long_ones(
    stub: type[StubModel], tmp_path: Path
) -> None:
    reranker = FastReranker("some/model", tmp_path)
    assert reranker.name == "some/model"
    scores = reranker.score("q", ["ab", "x" * (MAX_PASSAGE_CHARS + 500)])
    assert scores == [2.0, float(MAX_PASSAGE_CHARS)]
    assert reranker.score("q", []) == []
    assert stub.last is not None and stub.last.cache_dir == str(tmp_path)


def test_lazy_reranker_loads_once_on_first_use() -> None:
    loads: list[int] = []

    class Inner:
        name = "inner"

        def score(self, query: str, passages: Sequence[str]) -> list[float]:
            return [1.0] * len(passages)

    def factory() -> Inner:
        loads.append(1)
        return Inner()

    lazy = LazyReranker("inner", factory)
    assert lazy.name == "inner" and loads == []
    assert lazy.score("q", ["a", "b"]) == [1.0, 1.0]
    lazy.score("q", ["c"])
    assert loads == [1]
