"""Tests for eval.run (metrics), eval.baseline and eval.corpus, using stub search functions."""

from __future__ import annotations

from pathlib import Path

import pytest
from eval.baseline import FileBM25, tokenise
from eval.corpus import location_exists
from eval.questions import Question, load_questions
from eval.run import (
    ANSWERS_END,
    ANSWERS_START,
    K_HIT,
    citation_is_valid,
    evaluate,
    extract_answers_section,
    first_expected_rank,
    load_search,
    location_matches,
    main,
    render_markdown,
    render_table,
)
from eval.run_types import Hit, SearchFn, SearchResult

from tests.stub_search import nothing, oracle

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "corpus"
QUESTIONS = load_questions(ROOT / "eval" / "questions.jsonl")


def question(**overrides: object) -> Question:
    base: dict[str, object] = {
        "id": "t1",
        "question": "what?",
        "type": "lookup",
        "expected_files": ("fastapi/tutorial/cors.md",),
        "expected_location": ("CORS (Cross-Origin Resource Sharing)",),
        "key_facts": ("x",),
        "answerable": True,
        "multi_doc": False,
        "held_out": False,
        "paraphrase": False,
        "comment": "x",
    }
    base.update(overrides)
    return Question(**base)  # type: ignore[arg-type]


def fixed(*hits: Hit, abstained: bool = False) -> SearchFn:
    return lambda _query, _k: SearchResult(hits=list(hits), abstained=abstained)


def test_oracle_scores_perfectly() -> None:
    report = evaluate(QUESTIONS, oracle, CORPUS)
    assert report.questions == 50
    assert report.answerable == 40
    assert report.unanswerable == 10
    assert report.hit_rate == 1.0
    assert report.mrr == 1.0
    assert report.multi_doc == 10
    assert report.multi_doc_rate == 1.0
    assert report.citation_validity == 1.0
    assert report.correct_refusal_rate == 1.0
    assert report.false_refusal_rate == 0.0
    assert not report.missed
    assert not report.wrongly_answered


def test_returning_nothing_refuses_everything() -> None:
    report = evaluate(QUESTIONS, nothing, CORPUS)
    assert report.hit_rate == 0.0
    assert report.mrr == 0.0
    assert report.correct_refusal_rate == 1.0
    assert report.false_refusal_rate == 1.0
    assert report.citations == 0
    assert report.citation_validity == 0.0
    assert len(report.missed) == 40


def test_rank_drives_hit_rate_and_mrr() -> None:
    wrong = [Hit(file=f"fastapi/missing-{i}.md") for i in range(6)]
    target = Hit(file="fastapi/tutorial/cors.md", location="CORS (Cross-Origin Resource Sharing)")
    at_rank_3 = evaluate([question()], fixed(*wrong[:2], target), CORPUS)
    assert (at_rank_3.hit_rate, at_rank_3.mrr) == (1.0, pytest.approx(1 / 3))
    at_rank_7 = evaluate([question()], fixed(*wrong, target), CORPUS)
    assert at_rank_7.hit_rate == 0.0  # outside the top 5
    assert at_rank_7.mrr == pytest.approx(1 / 7)  # but inside the top 10
    assert at_rank_7.missed == ["t1"]


def test_hit_rate_is_split_by_question_wording() -> None:
    target = Hit(file="fastapi/tutorial/cors.md", location="CORS (Cross-Origin Resource Sharing)")
    wrong = Hit(file="fastapi/index.md")

    def search(query: str, k: int) -> SearchResult:
        return SearchResult(hits=[wrong if query == "plain words" else target])

    questions = [
        question(id="a", question="plain words", paraphrase=True),
        question(id="b", question="source words", paraphrase=False),
    ]
    report = evaluate(questions, search, CORPUS)
    assert report.by_style == {
        "direct (source wording)": (1, 1),
        "paraphrase (plain wording)": (0, 1),
    }
    assert "| Question wording | Hit rate @5 |" in render_markdown(report, CORPUS)


def test_first_expected_rank() -> None:
    result = SearchResult(hits=[Hit("a"), Hit("b"), Hit("c")])
    assert first_expected_rank(result, ["c"], 5) == 3
    assert first_expected_rank(result, ["c"], 2) is None
    assert first_expected_rank(result, ["z"], 5) is None


def test_multi_doc_needs_every_expected_file_in_top_5() -> None:
    both = ("fastapi/tutorial/cors.md", "fastapi/tutorial/testing.md")
    q = question(expected_files=both, expected_location=("a", "b"), multi_doc=True)
    one = evaluate([q], fixed(Hit(file=both[0])), CORPUS)
    assert one.hit_rate == 1.0
    assert one.multi_doc_rate == 0.0
    two = evaluate([q], fixed(Hit(file=both[0]), Hit(file=both[1])), CORPUS)
    assert two.multi_doc_rate == 1.0


def test_unanswerable_question_scoring() -> None:
    q = question(
        type="unanswerable",
        answerable=False,
        expected_files=(),
        expected_location=(),
        key_facts=(),
        comment="ABSENT: x",
    )
    refused = evaluate([q], fixed(abstained=True), CORPUS)
    assert refused.correct_refusal_rate == 1.0
    answered = evaluate([q], fixed(Hit(file="fastapi/index.md")), CORPUS)
    assert answered.correct_refusal_rate == 0.0
    assert answered.wrongly_answered == ["t1"]


def test_citation_validity_is_strict() -> None:
    cors = "fastapi/tutorial/cors.md"
    assert citation_is_valid(CORPUS, cors, "CORS (Cross-Origin Resource Sharing) > Origin")
    assert not citation_is_valid(CORPUS, cors, "")  # a file without a location is not a citation
    assert not citation_is_valid(CORPUS, cors, "No such heading")
    assert not citation_is_valid(CORPUS, "fastapi/nope.md", "Anything")
    assert citation_is_valid(CORPUS, "binary/server-workers.pdf", "page 3")
    assert not citation_is_valid(CORPUS, "binary/server-workers.pdf", "page 4")
    assert citation_is_valid(CORPUS, "binary/security-concepts.docx", "Security > OpenAPI > ¶50")
    assert not citation_is_valid(CORPUS, "binary/security-concepts.docx", "Security > ¶500")


def test_location_exists_forms() -> None:
    cors = CORPUS / "fastapi/tutorial/cors.md"
    assert location_exists(cors, "Origin")  # bare heading text
    assert location_exists(cors, "CORS (Cross-Origin Resource Sharing)")  # parent path
    assert not location_exists(cors, "Origins")
    assert not location_exists(CORPUS / "missing.md", "Origin")
    assert not location_exists(CORPUS / "binary/fastapi-cli.pdf", "slide 1")


def test_load_search() -> None:
    assert load_search("tests.stub_search:oracle") is oracle
    with pytest.raises(ValueError, match=r"package\.module:function"):
        load_search("no-colon")
    with pytest.raises(ValueError, match="not callable"):
        load_search("tests.stub_search:_QUESTIONS")


def test_main_excludes_held_out_by_default(tmp_path: Path) -> None:
    out = tmp_path / "results.md"
    assert main(["--search", "tests.stub_search:oracle", "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    assert "Dev questions (40: 32 answerable, 8 unanswerable)" in text
    assert "results-heldout.md" in text
    assert "Held-out questions (" not in text
    assert not (tmp_path / "results-heldout.md").exists()


def test_held_out_goes_to_its_own_file_and_is_never_overwritten(tmp_path: Path) -> None:
    out, held = tmp_path / "results.md", tmp_path / "results-heldout.md"
    held.write_text("# Held-out results\n\n## earlier run\n\nkeep me\n", encoding="utf-8")
    args = ["--search", "tests.stub_search:oracle", "--include-held-out", "--out", str(out)]
    assert main([*args, "--heldout-out", str(held)]) == 0
    assert main(["--search", "tests.stub_search:oracle", "--out", str(out)]) == 0  # a plain run
    assert "10 questions (8 answerable, 2 unanswerable)" in held.read_text(encoding="utf-8")
    assert "Held-out questions (" not in out.read_text(encoding="utf-8")
    assert main([*args, "--heldout-out", str(held)]) == 0  # a second held-out run
    text = held.read_text(encoding="utf-8")
    assert text.startswith("# Held-out results\n\n## ")
    assert text.count("10 questions (8 answerable") == 2
    assert "## earlier run\n\nkeep me" in text  # the first record survived both runs


def test_answers_section_survives_a_retrieval_run(tmp_path: Path) -> None:
    out = tmp_path / "results.md"
    out.write_text(f"x\n{ANSWERS_START}\n## Answers\nnumbers\n{ANSWERS_END}\n", encoding="utf-8")
    assert main(["--search", "tests.stub_search:oracle", "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    assert "## Answers\nnumbers" in text
    assert extract_answers_section(text) == "## Answers\nnumbers"
    assert extract_answers_section("nothing here") is None


def test_location_hit_is_stricter_than_file_hit() -> None:
    right = Hit("fastapi/tutorial/cors.md", "CORS (Cross-Origin Resource Sharing)")
    other = Hit("fastapi/tutorial/cors.md", "CORS (Cross-Origin Resource Sharing) > Origin")
    wrong = Hit("fastapi/tutorial/cors.md", "Something else")
    exact = evaluate([question()], fixed(right), CORPUS)
    assert (exact.hit_rate, exact.location_hit_rate) == (1.0, 1.0)
    nested = evaluate([question()], fixed(other), CORPUS)
    assert nested.location_hit_rate == 1.0  # a subsection of the expected section counts
    elsewhere = evaluate([question()], fixed(wrong), CORPUS)
    assert (elsewhere.hit_rate, elsewhere.location_hit_rate) == (1.0, 0.0)
    assert elsewhere.location_missed == ["t1"]
    assert "Location hit @5" in render_table(elsewhere)


def test_location_matches_per_format() -> None:
    md = "fastapi/a.md"
    assert location_matches(md, "A > B", "A > B")
    assert location_matches(md, "A > B > C", "A > B")
    assert not location_matches(md, "A", "A > B")  # a parent is less specific than expected
    assert not location_matches(md, "A > BC", "A > B")
    assert not location_matches(md, "", "A")
    assert location_matches("x.pdf", "page 2", "page 2")
    assert not location_matches("x.pdf", "page 3", "page 2")
    assert location_matches("x.docx", "Security > OpenAPI > ¶48", "Security > OpenAPI > ¶50")
    assert not location_matches("x.docx", "Security > Other > ¶50", "Security > OpenAPI > ¶50")


def test_multi_doc_location_needs_every_location() -> None:
    both = ("fastapi/tutorial/cors.md", "fastapi/tutorial/testing.md")
    q = question(expected_files=both, expected_location=("A", "B"), multi_doc=True)
    one = evaluate([q], fixed(Hit(both[0], "A"), Hit(both[1], "X")), CORPUS)
    assert (one.multi_doc_rate, one.multi_doc_location_rate, one.location_hit_rate) == (1, 0, 1)
    two = evaluate([q], fixed(Hit(both[0], "A"), Hit(both[1], "B")), CORPUS)
    assert two.multi_doc_location_rate == 1.0


def test_render_markdown_lists_misses() -> None:
    report = evaluate(QUESTIONS[:3], nothing, CORPUS, label="nothing")
    text = render_markdown(report, CORPUS)
    assert "Search under test: **nothing**" in text
    assert "Missed" in text


def test_baseline_ranks_and_abstains(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("# A\n\nuvicorn workers and processes\n", encoding="utf-8")
    (tmp_path / "b.md").write_text("# B\n\ncookies and headers\n", encoding="utf-8")
    search = FileBM25(tmp_path)
    ranked = search("how do I use cookies?", 5)
    assert [hit.file for hit in ranked.hits] == ["b.md"]
    assert not ranked.abstained
    nothing_found = search("zzzz qqqq", 5)
    assert nothing_found.abstained
    assert nothing_found.hits == []
    assert tokenise("Hello, World_1!") == ["hello", "world_1"]


def test_top_k_constant_matches_spec() -> None:
    assert K_HIT == 5


def test_chunk_baseline_reads_stored_chunks_and_cites_locations(tmp_path: Path) -> None:
    from eval.baseline import ChunkBM25

    from docs_index.indexer import index_folder
    from docs_index.store import Store

    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "a.md").write_text(
        "# Alpha\n\n## Wombats\n\nWombats produce cube shaped droppings.\n"
    )
    (folder / "b.md").write_text("# Beta\n\nCompletely unrelated text about ships.\n")
    (folder / "notes.txt").write_text("wombats in plain text")
    db = tmp_path / "i.db"
    store = Store.open(db)
    index_folder(folder, store)
    store.close()

    search = ChunkBM25(db)
    hits = search("cube shaped wombats", 5).hits
    assert hits[0].file == "a.md" and hits[0].location == "Alpha > Wombats"
    assert citation_is_valid(folder, hits[0].file, hits[0].location)
    assert any(h.file == "notes.txt" for h in hits)
    txt = next(h for h in hits if h.file == "notes.txt")
    assert not citation_is_valid(folder, txt.file, txt.location)  # eval does not read .txt
    assert search("zzzz", 5).abstained


def test_render_markdown_includes_the_comparison_table() -> None:
    report = evaluate([], nothing, CORPUS)
    text = render_markdown(report, CORPUS, "| a | b |")
    assert "Model and chunk-setting comparison" in text and "| a | b |" in text
    assert "comparison" not in render_markdown(report, CORPUS).lower().split("## notes")[0]


def test_semantic_adapter_and_compare_rendering(tmp_path: Path) -> None:
    from eval.compare import Row, render
    from eval.semantic import semantic_search

    from docs_index.indexer import index_folder
    from docs_index.store import Store
    from tests.fake_embedder import FakeEmbedder

    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "a.md").write_text("# Alpha\n\nrotate the signing keys\n", encoding="utf-8")
    embedder = FakeEmbedder()
    store = Store.open(tmp_path / "i.db")
    index_folder(folder, store, embedder=embedder)
    assert store.database_bytes() > 0
    store.close()
    result = semantic_search(tmp_path / "i.db", embedder)("signing keys", 3)
    assert [(h.file, h.location) for h in result.hits] == [("a.md", "Alpha")]
    row = Row("x", "org/model", 500, 200, 10, 1.0, 2.0, 3.0, 4.0, *([0.5] * 10))
    assert "| x | model | 500 / 200 | 10 |" in render([row])
