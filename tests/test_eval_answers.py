"""Tests for eval.facts, eval.answers and eval.tune_threshold (no network, no real model)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from eval import answers as eval_answers
from eval.answers import (
    AnswerReport,
    evaluate_answers,
    main,
    merge_into_results,
    render_answers,
    render_spread,
)
from eval.facts import content_words, coverage, fact_covered
from eval.questions import Question
from eval.run import ANSWERS_END, ANSWERS_START, extract_answers_section
from eval.tune_threshold import Scored, pick, render, sweep

from docs_index.answer import NOT_FOUND, Answer, Citation, Evidence
from docs_index.indexer import index_folder
from docs_index.llm import AllProvidersFailed, FallbackChain
from docs_index.store import Store
from tests.fake_embedder import FakeEmbedder
from tests.fake_llm import FakeLLM, reply_json
from tests.test_eval_runner import question

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "corpus"
CORS = "fastapi/tutorial/cors.md"
LOCATION = "CORS (Cross-Origin Resource Sharing) > Origin"


@pytest.mark.parametrize(
    ("fact", "answer", "expected"),
    [
        ("The default is 1 MiB", "The limit defaults to 1MiB per field", True),
        ("The default is 1 MiB", "The default is not 2 MiB", False),
        ("413 Content Too Large", "It returns HTTP 413 Content Too Large.", True),
        ("0.162.6", "Fixed in 0.162.6", True),
        ("0.162.6", "Fixed in 0.162.7", False),
        ("Argon2", "I recommend argon2.", True),
        ("Argon2", "bcrypt", False),
        ("max_concurrency", "set max concurrency to 5", True),
        ("[tool.fastapi]", "put it in pyproject.toml", False),
        ("apply their `extra` configuration", "it will apply the extra configuration", True),
        ("", "anything", False),
        ("the of", "the of", True),  # only stop words: falls back to the squashed text
    ],
)
def test_fact_matching(fact: str, answer: str, expected: bool) -> None:
    assert fact_covered(fact, answer) is expected


def test_long_facts_may_miss_a_quarter_of_their_words() -> None:
    fact = "support contextmanager and asynccontextmanager dependencies natively"
    assert len(content_words(fact)) == 5
    assert fact_covered(fact, "supports contextmanager asynccontextmanager dependencies")  # 4 of 5
    assert not fact_covered(fact, "supports contextmanager dependencies")  # 3 of 5


def test_negation_is_not_a_stop_word() -> None:
    assert "not" in content_words("is not supported")


def test_coverage_is_a_fraction_of_facts() -> None:
    assert coverage(["Argon2", "bcrypt"], "use argon2") == 0.5
    assert coverage([], "whatever") == 1.0


def cited(file: str = CORS, location: str = LOCATION) -> Answer:
    return Answer(
        "q", True, "The answer mentions CORSMiddleware.", (Citation("id1", file, location, "x"),),
        None, 0.8, "gemini", "g-1", 1.0, False,
    )  # fmt: skip


def refused(reason: str = "model_not_found") -> Answer:
    return Answer("q", False, NOT_FOUND, (), reason, 0.7, "groq", "q-1", 2.0, True)  # type: ignore[arg-type]


def unanswerable() -> Question:
    return question(
        id="u1", type="unanswerable", answerable=False, expected_files=(),
        expected_location=(), key_facts=(), comment="ABSENT: x",
    )  # fmt: skip


def test_metrics_for_good_answers_and_correct_refusals() -> None:
    questions = [
        question(
            key_facts=("CORSMiddleware",),
            expected_location=("CORS (Cross-Origin Resource Sharing)",),
        ),
        unanswerable(),
    ]
    lines: list[str] = []
    answers = iter([cited(), refused()])
    report = evaluate_answers(questions, lambda _q: next(answers), CORPUS, "x", lines.append)
    assert (report.answerable, report.unanswerable) == (1, 1)
    assert report.coverage == 1.0 and report.fully_covered == 1
    assert (report.citations, report.valid_citations, report.citation_validity) == (1, 1, 1.0)
    assert (report.cited_expected_file, report.cited_expected_location) == (1, 1)
    assert report.correct_refusal_rate == 1.0 and report.false_refusal_rate == 0.0
    assert report.refusal_reasons_unanswerable == {"model_not_found": 1}
    assert report.providers == {"gemini": 1, "groq": 1}
    assert report.cached == 1 and report.llm_calls == 2
    assert report.latencies == [1.0, 2.0]
    assert (
        len(lines) == 2 and "UNANSWERABLE" in lines[1] and "refused (model_not_found)" in lines[1]
    )


def test_metrics_catch_false_refusals_wrong_answers_and_invalid_citations() -> None:
    questions = [question(id="a"), question(id="b"), unanswerable()]
    answers = iter([refused("low_score"), cited(location="No such heading"), cited()])
    report = evaluate_answers(questions, lambda _q: next(answers), CORPUS)
    assert report.wrongly_refused == ["a"] and report.false_refusal_rate == 0.5
    assert report.refusal_reasons_answerable == {"low_score": 1}
    assert report.wrongly_answered == ["u1"] and report.correct_refusal_rate == 0.0
    assert report.invalid_citations == [f"b: {CORS} [No such heading]"]
    assert report.citation_validity == 0.5
    assert report.cited_expected_file == 1 and report.cited_expected_location == 0
    assert report.incomplete == ["b (0.00)"]  # the fact "x" is not in the answer text


def test_a_failing_provider_chain_is_reported_not_counted() -> None:
    def ask(_text: str) -> Answer:
        raise AllProvidersFailed(["gemini: down"])

    report = evaluate_answers([question()], ask, CORPUS)
    assert report.answerable == 0 and len(report.errors) == 1
    assert "gemini: down" in render_answers(report, 0.5)


def test_spread_reports_mean_min_max_and_unstable_questions() -> None:
    questions = [
        question(id="a", key_facts=("CORSMiddleware",)),
        question(id="b", key_facts=("CORSMiddleware",)),
    ]
    good = evaluate_answers(questions, lambda _q: cited(), CORPUS)
    answers = iter([refused("low_score"), cited()])
    worse = evaluate_answers(questions, lambda _q: next(answers), CORPUS)
    text = render_spread([good, worse])
    assert "over 2 fresh runs" in text
    assert "| False refusal | 0.250 | 0.000 | 0.500 | 0.500 |" in text
    assert "result changed between runs: a" in text
    assert "result changed between runs: none" in render_spread([good, good])


def test_render_answers_lists_every_metric_and_the_failures() -> None:
    answers = iter([refused("low_score"), cited()])
    report = evaluate_answers(
        [question(id="a"), unanswerable()], lambda _q: next(answers), CORPUS, "sys"
    )
    text = render_answers(report, 0.66)
    for needle in (
        "System under test: **sys**", "threshold 0.66", "Key-fact coverage", "Citation validity",
        "Correct refusal", "False refusal", "median / p95", "Answered by", "| low_score | 0 | 1 |",
        "Answered but should refuse: u1", "Refused but answerable: a",
    ):  # fmt: skip
        assert needle in text
    assert "(none)" in render_answers(AnswerReport("empty"), 0.5)


def test_merge_replaces_the_block_or_appends_one() -> None:
    fresh = merge_into_results("# Results\n", "## A\nnew")
    assert fresh.count(ANSWERS_START) == 1 and extract_answers_section(fresh) == "## A\nnew"
    again = merge_into_results(fresh, "## A\nnewer")
    assert again.count(ANSWERS_START) == 1 and extract_answers_section(again) == "## A\nnewer"
    assert again.startswith("# Results\n") and again.rstrip().endswith(ANSWERS_END)


def test_sweep_pick_and_render() -> None:
    def scored(score: float, answerable: bool) -> Scored:
        return Scored(question(id=f"{score}", answerable=answerable), score)

    data = [scored(0.9, True), scored(0.7, True), scored(0.6, False), scored(0.8, False)]
    rows = sweep(data, [0.5, 0.65, 0.75, 0.95])
    assert [(r.refused_unanswerable, r.refused_answerable) for r in rows] == [
        (0, 0), (1, 0), (1, 1), (2, 2),
    ]  # fmt: skip
    assert pick(rows, 0).threshold == 0.65 and pick(rows, 1).threshold == 0.75
    text = render(rows, pick(rows, 0), data)
    assert "0.65 **(chosen)**" in text and "answerable: 0.700" in text


def test_main_end_to_end_with_a_fake_model_and_provider(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "cors.md").write_text(
        "# CORS\n\nUse CORSMiddleware for another origin.\n", encoding="utf-8"
    )
    db = tmp_path / "i.db"
    store, embedder = Store.open(db), FakeEmbedder()
    index_folder(folder, store, embedder=embedder)
    from docs_index.search import search

    chunk_id = search(store, embedder, "CORSMiddleware origin", 1)[0].chunk_id
    store.close()
    base_row = {
        "type": "lookup", "expected_files": ["cors.md"], "expected_location": ["CORS"],
        "answerable": True, "multi_doc": False, "paraphrase": False,
    }  # fmt: skip
    rows = [
        {**base_row, "id": "a1", "question": "CORSMiddleware origin", "held_out": False,
         "key_facts": ["CORSMiddleware"], "comment": "Use CORSMiddleware"},
        {**base_row, "id": "h1", "question": "held out", "held_out": True,
         "key_facts": ["x"], "comment": "x"},
    ]  # fmt: skip
    questions = tmp_path / "q.jsonl"
    questions.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    llm = FakeLLM(
        reply_json(
            "full",
            "Use CORSMiddleware.",
            [chunk_id],
            [(chunk_id, "Use CORSMiddleware for another origin.")],
        )
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(eval_answers, "FastEmbedder", lambda *_: embedder)
    monkeypatch.setattr(
        eval_answers, "build_chain", lambda _s, cache=None, **_: FallbackChain([llm], cache)
    )
    out, held = tmp_path / "results.md", tmp_path / "held.md"
    base = [
        "--db",
        str(db),
        "--questions",
        str(questions),
        "--corpus",
        str(folder),
        "--cache",
        str(tmp_path / "c.db"),
    ]

    assert main([*base, "--out", str(out), "--threshold", "0.1"]) == 0
    text = out.read_text(encoding="utf-8")
    assert "Answer evaluation (dev questions: 1 answerable, 0 unanswerable)" in text
    assert "Key-fact coverage (answerable; a refusal scores 0) | 1.000" in text
    assert len(llm.calls) == 1
    assert main([*base, "--out", str(out), "--threshold", "0.1"]) == 0
    assert len(llm.calls) == 1  # the second run came from the cache
    assert "Replies served from the cache | 1/1" in out.read_text(encoding="utf-8")
    calls = len(llm.calls)
    assert main([*base, "--runs", "2", "--out", str(out), "--threshold", "0.1"]) == 0
    assert len(llm.calls) == calls + 2  # repeated runs never use the cache
    assert "Mean and spread over 2 fresh runs" in out.read_text(encoding="utf-8")
    with pytest.raises(SystemExit):
        main([*base, "--runs", "0"])
    assert main([*base, "--limit", "1", "--out", str(tmp_path / "limited.md")]) == 0
    assert not (tmp_path / "limited.md").exists()  # a limited run never writes results

    assert (
        main([*base, "--include-held-out", "--heldout-out", str(held), "--threshold", "0.1"]) == 0
    )
    assert "answer evaluation, held-out questions" in held.read_text(encoding="utf-8")
    assert "held out" not in out.read_text(encoding="utf-8")

    forged = FakeLLM(reply_json(True, "Use CORSMiddleware.", ["nope"]))
    monkeypatch.setattr(
        eval_answers, "build_chain", lambda _s, cache=None, **_: FallbackChain([forged])
    )
    assert main([*base, "--no-cache", "--out", str(out), "--threshold", "0.1"]) == 0  # all dropped
    monkeypatch.setattr(eval_answers, "build_chain", lambda _s, cache=None, **_: FallbackChain([]))
    assert main([*base, "--out", str(out)]) == 2
    assert "no LLM provider configured" in capsys.readouterr().err


def test_an_invalid_citation_makes_the_run_fail(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The validator should make this impossible; if it ever happens the nightly job must go red."""
    bad = Answer(
        "q", True, "Fact.", (Citation("i", "no/such.md", "Nope", "x"),), None, 0.9, "g", "m"
    )
    monkeypatch.setattr(
        eval_answers, "Store", type("S", (), {"open": staticmethod(lambda _p: _Closable())})
    )
    monkeypatch.setattr(eval_answers, "FastEmbedder", lambda *_: None)
    monkeypatch.setattr(eval_answers, "answer_question", lambda *_a, **_k: bad)
    monkeypatch.setattr(
        eval_answers, "build_chain", lambda _s, cache=None, **_: FallbackChain([FakeLLM("x")])
    )
    questions = tmp_path / "q.jsonl"
    questions.write_text(json.dumps(_row()) + "\n", encoding="utf-8")
    args = ["--questions", str(questions), "--corpus", str(tmp_path), "--no-cache", "--limit", "1"]
    assert main(args) == 3


class _Closable:
    def close(self) -> None:
        pass

    def chunks(self) -> list[object]:
        return []


def _row() -> dict[str, object]:
    return {
        "id": "a1", "question": "q", "type": "lookup", "expected_files": ["x.md"],
        "expected_location": ["X"], "key_facts": ["Fact"], "answerable": True,
        "multi_doc": False, "held_out": False, "paraphrase": False, "comment": "c",
    }  # fmt: skip


# -- evidence, calls and escalation metrics ------------------------------------------------------


def evidenced(quote: str, *, escalated: bool = False, calls: int = 1, dropped: int = 0) -> Answer:
    return Answer(
        "q", True, "The answer mentions CORSMiddleware.",
        (Citation("id1", CORS, LOCATION, "x"),), None, 0.8, "gemini", "g-1", 1.5, False, (),
        "partial", (Evidence("id1", CORS, LOCATION, quote),), "x", dropped, calls, escalated,
    )  # fmt: skip


def test_quotes_are_rechecked_against_the_stored_chunk_text() -> None:
    texts = {"id1": "Use  CORSMiddleware\nfor another origin."}
    answers = iter(
        [
            evidenced("Use CORSMiddleware for another origin.", escalated=True, calls=2, dropped=1),
            evidenced("A sentence the chunk never contained."),
        ]
    )
    report = evaluate_answers(
        [question(id="a"), question(id="b")], lambda _q: next(answers), CORPUS, "x",
        chunk_text=texts.get,
    )  # fmt: skip
    assert report.unverified_quotes == 1 and report.unverified[0].startswith("b:")
    assert (report.llm_calls_total, report.calls_per_question) == (3, 1.5)
    assert (report.escalations, report.escalation_rescues, report.dropped_quotes) == (1, 1, 1)
    assert (report.full_answers, report.partial_answers) == (0, 2)
    text = render_answers(report, 0.66)
    assert (
        "Quotes not found in their chunk: dropped by the check / left in final answers | 1 / 1"
        in text
    )
    assert "LLM calls per question | 1.50" in text
    assert "Answerable questions answered: full / partial | 0 / 2 of 2" in text
    assert "Escalations to the stronger models (answered afterwards, answerable) | 1 (1)" in text
    assert "Unverified quotes in final answers: b:" in text


def test_a_quote_with_no_chunk_text_to_check_counts_as_unverified() -> None:
    report = evaluate_answers([question()], lambda _q: evidenced("Use CORSMiddleware"), CORPUS)
    assert report.unverified_quotes == 1


def test_spread_reports_calls_quotes_and_latency() -> None:
    answers = [
        evaluate_answers([question()], lambda _q: evidenced("Use CORSMiddleware"), CORPUS)
        for _ in range(2)
    ]
    spread = render_spread(answers)
    for name in (
        "LLM calls per question",
        "Unverified quotes in final answers (count)",
        "Partial answers (answerable)",
        "Escalations",
        "LLM latency per question, median (s)",
    ):
        assert f"| {name} |" in spread


def test_escalation_tuning_picks_the_most_answerable_with_no_unanswerable_flagged() -> None:
    from eval.tune_escalation import Confidence, grid, pick
    from eval.tune_escalation import render as render_escalation

    rows = [
        Confidence(question(id="a1"), 0.85, 0.9),
        Confidence(question(id="a2"), 0.80, 0.5),
        Confidence(question(id="a3"), 0.70, 0.9),
        Confidence(unanswerable(), 0.78, 0.9),
    ]
    cells = grid(rows, [0.70, 0.79, 0.82], [0.0, 0.5, 0.95])
    best = pick(cells)
    assert (best.similarity, best.coverage) == (0.79, 0.5)  # a1 and a2; never the 0.78 one
    assert (best.answerable_flagged, best.unanswerable_flagged) == (2, 0)
    assert pick(cells, max_unanswerable=1).answerable_flagged == 3
    table = render_escalation(cells, best, rows)
    assert "**2/0**" in table and "a1 (0.85, 0.90)" in table and "u1 (0.78, 0.90)" in table
