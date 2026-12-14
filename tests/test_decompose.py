"""Multi-part question detection, round-robin merging and the changelog-only stream."""

from __future__ import annotations

from pathlib import Path

import pytest

from docs_index.decompose import Plan, plan_question, split_question
from docs_index.indexer import index_folder
from docs_index.models import DocumentType
from docs_index.search import (
    Filters,
    SearchOptions,
    cap_per_document,
    fuse,
    interleave,
    retrieve,
)
from docs_index.store import Store
from tests.fake_embedder import FakeEmbedder
from tests.test_hybrid import keyword_ids
from tests.test_store import chunks_for, doc

# -- splitting -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "parts"),
    [
        (
            "Which version added concurrency limits, and how do I set one on a dependency?",
            ["Which version added concurrency limits?", "how do I set one on a dependency?"],
        ),
        (
            "Which release deprecated root_path, and what's the replacement?",
            ["Which release deprecated root_path?", "what's the replacement?"],
        ),
        (
            "How do I enable the cache? Which file holds the settings?",
            ["How do I enable the cache?", "Which file holds the settings?"],
        ),
        (
            "Is HTTPS required and which proxy renews certificates?",
            ["Is HTTPS required?", "which proxy renews certificates?"],
        ),
        (
            "Explain the retry policy, and why does it back off exponentially, "
            "and when was jitter added?",
            [
                "Explain the retry policy?",
                "why does it back off exponentially?",
                "when was jitter added?",
            ],
        ),
    ],
)
def test_multi_part_questions_are_split(question: str, parts: list[str]) -> None:
    assert split_question(question) == parts
    assert plan_question(question).multi_part


@pytest.mark.parametrize(
    "question",
    [
        "How do I use cookies and headers together?",  # an "and" inside one noun phrase
        "Which version added X?",
        "What are the default values for the form limits, and the file limits?",  # no new question
        "Set A, and then B, and then C, and then D, and then E?",
        "Do X, and why? Then Y? And Z? And W?",  # more than three parts
        "How do I start it, and how many?",  # a part with nothing to search for
        "",
    ],
)
def test_single_questions_take_the_unchanged_path(question: str) -> None:
    plan = plan_question(question)
    assert plan == Plan((" ".join(question.split()),)) and not plan.multi_part
    assert split_question(question) == [" ".join(question.split())]


def test_a_version_part_asks_for_a_changelog_search() -> None:
    plan = plan_question("Which version added concurrency limits, and how do I set one?")
    assert plan.changelog_queries == ("Which version added concurrency limits?",)
    plan = plan_question("Since which release can I pin it, and how?")
    assert plan == Plan(
        ("Since which release can I pin it?",), ("Since which release can I pin it?",)
    )
    # A tail that is only "from which version?" searches the changelog with the whole question.
    whole = "Can I pass a decorated function to Depends(), and from which version?"
    plan = plan_question(whole)
    assert plan.parts == ("Can I pass a decorated function to Depends()?",)
    assert plan.changelog_queries == (whole,) and plan.multi_part
    # No version wording, no changelog stream.
    assert plan_question("How do I log in, and what do I log out with?").changelog_queries == ()


# -- merging -------------------------------------------------------------------------------------


def test_interleave_takes_the_best_of_each_list_in_turn() -> None:
    assert interleave([["a", "b", "c"], ["x", "y"]]) == ["a", "x", "b", "y", "c"]
    assert interleave([["a", "b"], ["b", "c"]]) == ["a", "b", "c"]  # duplicates keep first place
    assert interleave([["a"]]) == ["a"] and interleave([]) == [] and interleave([[], []]) == []


def test_weights_scale_each_lists_contribution() -> None:
    plain = [item for item, _ in fuse([["k1", "shared"], ["v1", "shared"]])]
    assert plain[0] == "shared"
    heavy = fuse([["k1"], ["v1"]], weights=[1.0, 2.0])
    assert [item for item, _ in heavy] == ["v1", "k1"]
    assert dict(heavy)["v1"] == pytest.approx(2 / 61)
    assert fuse([["a"]], weights=None) == fuse([["a"]], weights=[1.0])


def test_cap_per_document_applies_to_each_part_ranking() -> None:
    files = {"1": "a", "2": "a", "3": "b"}
    assert cap_per_document(["1", "2", "3"], files, 1) == ["1", "3"]


# -- the path filter -----------------------------------------------------------------------------


def test_path_contains_keeps_documents_whose_path_has_any_word() -> None:
    store = Store.open(":memory:")
    for path in ("docs/release-notes.md", "docs/Changelog.md", "docs/guide.md"):
        store.save_document(doc(path, path), chunks_for(path, text="shared word"))
    found = store.keyword('"shared"', 10, Filters(path_contains=("release", "changelog")))
    assert sorted(m.chunk.document for m in found) == ["docs/Changelog.md", "docs/release-notes.md"]
    both = store.keyword(
        '"shared"', 10, Filters(path_prefix="docs/r", path_contains=("release", "changelog"))
    )
    assert [m.chunk.document for m in both] == ["docs/release-notes.md"]
    assert (
        keyword_ids(store, "shared")
        and store.keyword('"shared"', 10, Filters(path_contains=())) != []
    )


# -- retrieval -----------------------------------------------------------------------------------

PAGES = {
    "guide/limits.md": "# Limits\n\nSet a concurrency limit on a dependency: max_concurrency.\n",
    "guide/other.md": "# Other\n\nThe weather is mild and the soup is warm today.\n",
    "notes/release-notes.md": (
        "# Release Notes\n\n## 1.2.0\n\n### Features\n\n* Add concurrency limits.\n"
    ),
}


@pytest.fixture
def indexed(tmp_path: Path) -> tuple[Store, FakeEmbedder]:
    folder = tmp_path / "docs"
    for name, text in PAGES.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8")
    store, embedder = Store.open(":memory:"), FakeEmbedder()
    index_folder(folder, store, embedder=embedder)
    return store, embedder


MULTI = "Which version added concurrency limits, and how do I set one on a dependency?"


def test_a_single_question_ignores_the_decomposition_options(
    indexed: tuple[Store, FakeEmbedder],
) -> None:
    store, embedder = indexed
    query = "concurrency limit dependency"
    plain = retrieve(store, embedder, query, 3, options=SearchOptions(decompose=False))
    on = retrieve(store, embedder, query, 3, options=SearchOptions())
    assert [h.chunk_id for h in on.hits] == [h.chunk_id for h in plain.hits]
    assert on.best_similarity == plain.best_similarity


def test_a_multi_part_question_searches_each_part_and_the_changelog(
    indexed: tuple[Store, FakeEmbedder],
) -> None:
    store, embedder = indexed
    options = SearchOptions(per_document=None, whole_lead=0, keep_whole=False)
    found = retrieve(store, embedder, MULTI, 3, options=options)
    files = [h.file for h in found.hits]
    assert "notes/release-notes.md" in files and "guide/limits.md" in files
    # Without the changelog stream or decomposition the same question can still be searched.
    off = retrieve(store, embedder, MULTI, 3, options=SearchOptions(decompose=False))
    assert len(off.hits) == 3
    assert found.best_similarity > 0


def test_the_whole_questions_best_hits_come_first(indexed: tuple[Store, FakeEmbedder]) -> None:
    store, embedder = indexed
    whole = retrieve(store, embedder, MULTI, 5, options=SearchOptions(decompose=False))
    lead = retrieve(store, embedder, MULTI, 5, options=SearchOptions(whole_lead=2))
    assert [h.chunk_id for h in lead.hits[:2]] == [h.chunk_id for h in whole.hits[:2]]
    nothing = retrieve(store, embedder, MULTI, 5, options=SearchOptions(whole_lead=0))
    assert len(nothing.hits) == len({h.chunk_id for h in nothing.hits})


def test_vector_mode_has_no_changelog_stream_and_filters_still_apply(
    indexed: tuple[Store, FakeEmbedder],
) -> None:
    store, embedder = indexed
    vector = retrieve(store, embedder, MULTI, 5, options=SearchOptions(mode="vector"))
    assert all(h.keyword_rank is None for h in vector.hits)
    only_text = Filters(document_types=frozenset({DocumentType.PDF}))
    assert retrieve(store, embedder, MULTI, 5, only_text).hits == []
    scoped = retrieve(store, embedder, MULTI, 5, Filters(path_prefix="guide/"))
    assert all(h.file.startswith("guide/") for h in scoped.hits)


def test_weighted_rrf_can_favour_the_vector_list(indexed: tuple[Store, FakeEmbedder]) -> None:
    store, embedder = indexed
    query = "weather soup warm"
    plain = retrieve(store, embedder, query, 3, options=SearchOptions(decompose=False))
    heavy = retrieve(
        store, embedder, query, 3, options=SearchOptions(decompose=False, vector_weight=5.0)
    )
    vector = retrieve(
        store, embedder, query, 3, options=SearchOptions(mode="vector", per_document=None)
    )
    assert [h.chunk_id for h in heavy.hits][:1] == [h.chunk_id for h in vector.hits][:1]
    assert plain.hits


def _stream_filters(
    store: Store, embedder: FakeEmbedder, monkeypatch: pytest.MonkeyPatch, options: SearchOptions
) -> list[tuple[str, ...] | None]:
    seen: list[tuple[str, ...] | None] = []
    original = store.nearest

    def spy(vector, model, n, filters=None):  # type: ignore[no-untyped-def]
        seen.append(filters.path_contains if filters else None)
        return original(vector, model, n, filters)

    monkeypatch.setattr(store, "nearest", spy)
    retrieve(store, embedder, MULTI, 3, options=options)
    return seen


def test_changelog_paths_come_from_the_options(
    indexed: tuple[Store, FakeEmbedder], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, embedder = indexed
    custom = SearchOptions(changelog_paths=("news",))
    assert ("news",) in _stream_filters(store, embedder, monkeypatch, custom)
    default = _stream_filters(store, embedder, monkeypatch, SearchOptions())
    assert any(f and "release" in f for f in default)


def test_no_changelog_words_means_no_changelog_stream(
    indexed: tuple[Store, FakeEmbedder], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, embedder = indexed
    seen = _stream_filters(store, embedder, monkeypatch, SearchOptions(changelog_paths=()))
    assert not any(seen)


def test_settings_carry_the_defaults_and_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    from docs_index.search import CHANGELOG_WORDS, DEFAULT_WHOLE_LEAD
    from docs_index.settings import Settings

    options = Settings(_env_file=None).search_options()  # type: ignore[call-arg]
    assert options.changelog_paths == CHANGELOG_WORDS
    assert options.whole_lead == DEFAULT_WHOLE_LEAD
    monkeypatch.setenv("CHANGELOG_PATH_PATTERNS", '["news", " "]')
    monkeypatch.setenv("WHOLE_QUESTION_LEAD", "2")
    custom = Settings(_env_file=None).search_options()  # type: ignore[call-arg]
    assert custom.changelog_paths == ("news",)
    assert custom.whole_lead == 2
