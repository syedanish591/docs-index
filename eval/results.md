# Evaluation results

Search under test: **hybrid search (FTS5 keyword + BAAI/bge-small-en-v1.5, RRF, cap 3 per file)**
Corpus: `corpus/`, 156 documents (FastAPI 0.168.0 docs, see `corpus/SOURCES.md`).

## Dev questions (41: 33 answerable, 8 unanswerable)

| Metric | Value |
|---|---|
| Hit rate @5 (correct file) | 0.939 (31/33) |
| Location hit @5 (correct file and page/section) | 0.879 (29/33) |
| MRR @10 | 0.847 (over 33 answerable) |
| Multi-document, all files in top 5 | 0.812 (13/16) |
| Multi-document, all locations in top 5 | 0.438 (7/16) |
| Citation validity | 1.000 (205/205) |
| Correct refusal rate | 0.000 (0/8) |
| False refusal rate (answerable) | 0.000 (0/33) |

| Question type | Hit rate @5 |
|---|---|
| changes | 1.000 (14/14) |
| howto | 0.867 (13/15) |
| lookup | 1.000 (4/4) |

| Question wording | Hit rate @5 |
|---|---|
| direct (source wording) | 1.000 (22/22) |
| paraphrase (plain wording) | 0.818 (9/11) |

Missed (no expected file in top 5): q21, q22

Location missed (no hit at an expected page/section in top 5): q19, q21, q22, q31

Answered but should refuse: q42, q44, q45, q46, q48, q49, q50, q51

## Held-out questions

Never scored by this file. They are a final check, must not be used for tuning, and their results live in `eval/results-heldout.md` (append-only; written only with `--include-held-out`).

## Model and chunk-setting comparison (dev questions only)

Written by `python -m eval.compare`; every row is a fresh index and a cold embedding cache. Reasoning and the chosen defaults: ADR 0005.

| Setup | Model | Chunk tokens / min chars | Chunks | Hit@5 | MRR@10 | Direct hit@5 | Paraphrase hit@5 | Multi-doc | Index time | Query p50 / p95 | DB size |
|---|---|---|---|---|---|---|---|---|---|---|---|
| bge | bge-small-en-v1.5 | 500 / 200 | 2187 | 0.938 | 0.849 | 1.000 | 0.818 | 0.750 | 214 s | 14 / 16 ms | 8 MB |
| arctic-xs | snowflake-arctic-embed-xs | 500 / 200 | 2187 | 0.938 | 0.789 | 1.000 | 0.818 | 0.500 | 115 s | 13 / 15 ms | 8 MB |
| minilm | all-MiniLM-L6-v2 | 500 / 200 | 2187 | 0.875 | 0.751 | 0.905 | 0.818 | 0.250 | 55 s | 13 / 14 ms | 8 MB |
| bge-300 | bge-small-en-v1.5 | 300 / 200 | 2530 | 0.938 | 0.876 | 1.000 | 0.818 | 0.875 | 263 s | 16 / 20 ms | 8 MB |
| bge-800 | bge-small-en-v1.5 | 800 / 200 | 2074 | 0.969 | 0.850 | 1.000 | 0.909 | 0.750 | 238 s | 16 / 18 ms | 8 MB |
| bge-min0 | bge-small-en-v1.5 | 500 / 0 | 2215 | 0.938 | 0.870 | 1.000 | 0.818 | 0.750 | 256 s | 17 / 19 ms | 8 MB |

BM25 over the same chunks (keyword baseline):

| Setup | Chunks | Hit@5 | MRR@10 | Direct hit@5 | Paraphrase hit@5 | Multi-doc |
|---|---|---|---|---|---|---|
| bge | 2187 | 0.844 | 0.773 | 0.952 | 0.636 | 0.625 |
| arctic-xs | 2187 | 0.844 | 0.773 | 0.952 | 0.636 | 0.625 |
| minilm | 2187 | 0.844 | 0.773 | 0.952 | 0.636 | 0.625 |
| bge-300 | 2530 | 0.875 | 0.763 | 1.000 | 0.636 | 0.625 |
| bge-800 | 2074 | 0.844 | 0.780 | 0.952 | 0.636 | 0.625 |
| bge-min0 | 2215 | 0.844 | 0.773 | 0.952 | 0.636 | 0.750 |

## Retrieval ablation (dev questions only)

Written by `python -m eval.ablation`; reasoning and the chosen pipeline: ADR 0009.

<!-- ablation:start -->
#### Components (dev questions)

| Setup | Hit@5 | MRR@10 | Location hit@5 | Direct hit@5 | Paraphrase hit@5 | Multi-doc (files / locations) | q52 rank | Query p50 / p95 |
|---|---|---|---|---|---|---|---|---|
| vector only (milestone 3) | 0.909 (30/33) | 0.849 | 0.697 (23/33) | 0.955 | 0.818 | 0.625 / 0.312 | 32 | 17 / 19 ms |
| keyword only (FTS5 BM25) | 0.909 (30/33) | 0.793 | 0.818 (27/33) | 1.000 | 0.727 | 0.312 / 0.188 | 5 | 30 / 32 ms |
| hybrid (RRF) | 0.939 (31/33) | 0.842 | 0.879 (29/33) | 1.000 | 0.818 | 0.500 / 0.250 | 5 | 21 / 30 ms |
| hybrid + cap 3 per file | 0.939 (31/33) | 0.847 | 0.879 (29/33) | 1.000 | 0.818 | 0.562 / 0.312 | 5 | 20 / 30 ms |
| vector + rerank top 30 | 0.879 (29/33) | 0.843 | 0.758 (25/33) | 0.909 | 0.818 | 0.562 / 0.250 | 32 | 1464 / 1556 ms |
| hybrid + cap + rerank top 30 | 0.879 (29/33) | 0.820 | 0.758 (25/33) | 0.909 | 0.818 | 0.625 / 0.250 | 2 | 1511 / 1622 ms |
| hybrid + cap + rerank top 20 | 0.909 (30/33) | 0.839 | 0.758 (25/33) | 0.955 | 0.818 | 0.625 / 0.250 | 2 | 888 / 1106 ms |

#### Multi-part questions: weighted RRF and decomposition (cap 3, no reranker)

| Setup | Hit@5 | MRR@10 | Location hit@5 | Direct hit@5 | Paraphrase hit@5 | Multi-doc (files / locations) | q52 rank | Query p50 / p95 |
|---|---|---|---|---|---|---|---|---|
| hybrid + cap 3 (milestone 7) | 0.939 (31/33) | 0.847 | 0.879 (29/33) | 1.000 | 0.818 | 0.562 / 0.312 | 5 | 20 / 30 ms |
| weighted RRF, vector 1.5 | 0.909 (30/33) | 0.808 | 0.818 (27/33) | 0.955 | 0.818 | 0.688 / 0.375 | 7 | 20 / 25 ms |
| weighted RRF, vector 2 | 0.909 (30/33) | 0.795 | 0.788 (26/33) | 0.955 | 0.818 | 0.750 / 0.375 | 9 | 21 / 25 ms |
| weighted RRF, vector 3 | 0.909 (30/33) | 0.800 | 0.788 (26/33) | 0.955 | 0.818 | 0.688 / 0.375 | 9 | 20 / 24 ms |
| decomposition, parts only (round-robin) | 0.939 (31/33) | 0.802 | 0.848 (28/33) | 1.000 | 0.818 | 0.562 / 0.375 | 5 | 28 / 32 ms |
| decomposition + changelog stream | 0.939 (31/33) | 0.802 | 0.848 (28/33) | 1.000 | 0.818 | 0.812 / 0.438 | 5 | 29 / 45 ms |
| + whole question as a stream | 0.939 (31/33) | 0.847 | 0.848 (28/33) | 1.000 | 0.818 | 0.812 / 0.375 | 5 | 30 / 62 ms |
| + whole question's best 4 first (chosen) | 0.939 (31/33) | 0.847 | 0.879 (29/33) | 1.000 | 0.818 | 0.812 / 0.438 | 5 | 30 / 58 ms |
| chosen + weighted RRF, vector 1.5 | 0.909 (30/33) | 0.808 | 0.818 (27/33) | 0.955 | 0.818 | 0.812 / 0.438 | 7 | 20 / 57 ms |
| chosen + weighted RRF, vector 2 | 0.909 (30/33) | 0.795 | 0.788 (26/33) | 0.955 | 0.818 | 0.812 / 0.438 | 9 | 20 / 57 ms |

#### FTS5 tokenizer

| Setup | Hit@5 | MRR@10 | Location hit@5 | Direct hit@5 | Paraphrase hit@5 | Multi-doc (files / locations) | q52 rank | Query p50 / p95 |
|---|---|---|---|---|---|---|---|---|
| keyword only, unicode61 | 0.879 (29/33) | 0.761 | 0.788 (26/33) | 0.955 | 0.727 | 0.500 / 0.250 | 3 | 31 / 34 ms |
| keyword only, unicode61, keeps `.` and `_` in tokens | 0.848 (28/33) | 0.754 | 0.758 (25/33) | 0.955 | 0.636 | 0.375 / 0.125 | 4 | 31 / 34 ms |
| keyword only, porter + unicode61 | 0.909 (30/33) | 0.793 | 0.818 (27/33) | 1.000 | 0.727 | 0.312 / 0.188 | 5 | 32 / 35 ms |
| keyword only, porter + unicode61, keeps `.` and `_` | 0.848 (28/33) | 0.737 | 0.697 (23/33) | 0.955 | 0.636 | 0.375 / 0.250 | 7 | 31 / 34 ms |
| hybrid, unicode61 | 0.939 (31/33) | 0.781 | 0.848 (28/33) | 0.955 | 0.909 | 0.562 / 0.312 | 7 | 22 / 34 ms |
| hybrid, unicode61, keeps `.` and `_` in tokens | 0.939 (31/33) | 0.788 | 0.818 (27/33) | 0.955 | 0.909 | 0.375 / 0.125 | 7 | 22 / 34 ms |
| hybrid, porter + unicode61 | 0.939 (31/33) | 0.847 | 0.879 (29/33) | 1.000 | 0.818 | 0.562 / 0.312 | 5 | 22 / 33 ms |
| hybrid, porter + unicode61, keeps `.` and `_` | 0.909 (30/33) | 0.821 | 0.758 (25/33) | 0.955 | 0.818 | 0.625 / 0.188 | 7 | 23 / 35 ms |

#### Heading weight in BM25

| Setup | Hit@5 | MRR@10 | Location hit@5 | Direct hit@5 | Paraphrase hit@5 | Multi-doc (files / locations) | q52 rank | Query p50 / p95 |
|---|---|---|---|---|---|---|---|---|
| hybrid + cap, heading weight 1 (default) | 0.939 (31/33) | 0.847 | 0.879 (29/33) | 1.000 | 0.818 | 0.562 / 0.312 | 5 | 20 / 30 ms |
| hybrid + cap, heading weight 2 | 0.939 (31/33) | 0.847 | 0.879 (29/33) | 1.000 | 0.818 | 0.500 / 0.312 | 5 | 22 / 33 ms |

#### Per-file cap

| Setup | Hit@5 | MRR@10 | Location hit@5 | Direct hit@5 | Paraphrase hit@5 | Multi-doc (files / locations) | q52 rank | Query p50 / p95 |
|---|---|---|---|---|---|---|---|---|
| hybrid, no cap | 0.939 (31/33) | 0.842 | 0.879 (29/33) | 1.000 | 0.818 | 0.500 / 0.250 | 5 | 21 / 30 ms |
| hybrid, cap 4 | 0.939 (31/33) | 0.846 | 0.879 (29/33) | 1.000 | 0.818 | 0.500 / 0.250 | 5 | 22 / 33 ms |
| hybrid, cap 3 | 0.939 (31/33) | 0.847 | 0.879 (29/33) | 1.000 | 0.818 | 0.562 / 0.312 | 5 | 20 / 30 ms |
| hybrid, cap 2 | 0.970 (32/33) | 0.848 | 0.848 (28/33) | 1.000 | 0.909 | 0.688 / 0.375 | 5 | 22 / 34 ms |
| hybrid, cap 1 | 0.970 (32/33) | 0.855 | 0.727 (24/33) | 1.000 | 0.909 | 0.750 / 0.250 | 5 | 31 / 34 ms |

#### Rerank pool size

| Setup | Hit@5 | MRR@10 | Location hit@5 | Direct hit@5 | Paraphrase hit@5 | Multi-doc (files / locations) | q52 rank | Query p50 / p95 |
|---|---|---|---|---|---|---|---|---|
| hybrid + cap + rerank top 10 | 0.909 (30/33) | 0.844 | 0.758 (25/33) | 0.955 | 0.818 | 0.562 / 0.250 | 2 | 383 / 541 ms |
| hybrid + cap + rerank top 20 | 0.909 (30/33) | 0.839 | 0.758 (25/33) | 0.955 | 0.818 | 0.625 / 0.250 | 2 | 888 / 1106 ms |
| hybrid + cap + rerank top 30 | 0.879 (29/33) | 0.820 | 0.758 (25/33) | 0.909 | 0.818 | 0.625 / 0.250 | 2 | 1511 / 1622 ms |
| hybrid + cap + rerank top 50 | 0.879 (29/33) | 0.814 | 0.758 (25/33) | 0.909 | 0.818 | 0.625 / 0.250 | 2 | 2620 / 3595 ms |

#### Cross-encoder

| Setup | Hit@5 | MRR@10 | Location hit@5 | Direct hit@5 | Paraphrase hit@5 | Multi-doc (files / locations) | q52 rank | Query p50 / p95 |
|---|---|---|---|---|---|---|---|---|
| hybrid + cap + rerank top 30, ms-marco-MiniLM-L-6-v2 | 0.879 (29/33) | 0.820 | 0.758 (25/33) | 0.909 | 0.818 | 0.625 / 0.250 | 2 | 1511 / 1622 ms |
| hybrid + cap + rerank top 30, ms-marco-MiniLM-L-12-v2 | 0.909 (30/33) | 0.824 | 0.788 (26/33) | 0.955 | 0.818 | 0.500 / 0.188 | 2 | 3879 / 5070 ms |
<!-- ablation:end -->

## Notes

- Citation validity is strict: a citation needs a file that exists and a location (heading path, page or paragraph) that resolves inside it. A search that cites files only scores 0.
- The baseline is a BM25 keyword search with no embeddings and no abstention threshold. It shows the floor the real retriever has to beat. Since milestone 2 it ranks the stored chunks (heading path + text) and cites file + location; before that it ranked whole files and cited no location.
- Chunk hits are not de-duplicated by file: several chunks of one file can fill the top 5, which makes hit rate @5 and multi-document stricter than at file level.

### Earlier runs (dev questions)

| Commit | Search | Hit rate @5 | MRR @10 | Citation validity |
|---|---|---|---|---|
| 2cb95a2 (M1) | file-level BM25 | 0.781 (25/32) | 0.610 | 0.000 (0/200) |
| fa9e184 (M2, PR #4) | chunk-level BM25, 2146 chunks | 0.844 (27/32) | 0.763 | 1.000 (200/200) |
| M2 code includes | chunk-level BM25, 2187 chunks, code inlined | 0.844 (27/32) | 0.773 | 1.000 (200/200) |
| M3 (this run) | bge-small-en-v1.5, 300-token chunks, 2530 chunks | 0.938 (30/32) | 0.876 | 1.000 (200/200) |

### Eval changelog

Changes to `eval/questions.jsonl` after milestone 1. Scores before and after a change are
not comparable question for question.

| Date | Change | Reason |
|---|---|---|
| 2026-12-13 | q41 (email notifications) relabelled from unanswerable to answerable (howto, `fastapi/tutorial/background-tasks.md`, location `Background Tasks`, key fact `BackgroundTasks`) | The background-tasks page's opening example is sending an email notification after the response, so the corpus does answer it. The old ABSENT terms were too narrow. Found by reading the answers in M4 (ADR 0006). |
| 2026-12-13 | q51 added (Elasticsearch, unanswerable, ABSENT: elasticsearch; opensearch) | Keeps 10 unanswerable questions. Both terms grep to zero hits in `corpus/`; checked by `eval.verify_questions`. Total is now 51 (dev 41: 33 answerable, 8 unanswerable). |
| 2026-12-13 | q52 added ("How do I run code after returning a response?", howto, `fastapi/tutorial/background-tasks.md`, location `Background Tasks`, not a paraphrase); q04 (password hashing algorithm, an easy direct lookup) removed | q52 was added because semantic-only search ranked this page 4th or lower in a manual test through Claude Desktop, so it is a real case the dev set did not cover. q04 is replaced so the totals stay balanced (51 questions, 10 unanswerable, 10 multi-document, 10 held out; dev 41: 33 answerable, 8 unanswerable). Scores before and after are not comparable. |
| 2026-12-14 | q53 to q60 added (multi-document, each a release-notes entry plus the page that documents the feature); q07, q10, q13, q16, q17, q18, q20, q28 removed (single-document questions that ranked first with every search mode) | Dev multi- document questions go from 8 to 16 so a change of 1 question moves the rate by 0.06 instead of 0.125. Totals stay 51 (dev 41: 33 answerable, 8 unanswerable; 18 multi- document, 10 held-out). Scores before and after are not comparable; the ablation reruns every setup on the new set. |
| 2026-12-14 | q45 (built-in response caching decorator) kept as unanswerable; no label change | Re-read in the M7 follow-ups because every run answered it. The corpus never says whether FastAPI has a response-caching decorator (`cache` appears only for dependency caching and CI), so the label is right. The model answers "No ... only a per-request dependency cache" from general knowledge and cites the 0.28.0 release note, which supports only the dependency-cache half. That is an unsupported negative claim, a model fault, not a label fault: it is on the regression list below. |

### Known answer failures (regression list)

Questions the pipeline answers although the corpus cannot support the answer. Relabelling would hide them; they are tracked so a prompt change that fixes or worsens them is visible.

| Question | Failure | Since |
|---|---|---|
| q45 | Asserts a negative (no response-caching decorator) from outside knowledge and cites a release-note chunk that supports only the dependency-cache part | every run since M4 |

<!-- answers:start -->
## Answer evaluation (dev questions: 33 answerable, 8 unanswerable)

System under test: **gemini (gemini-3.5-flash-lite) -> groq (openai/gpt-oss-20b) -> ollama (phi3:mini), BAAI/bge-small-en-v1.5, no reranker; escalation to gemini (gemini-3.5-flash), groq (openai/gpt-oss-120b)**, refusal threshold 0.66 on the best retrieval score. Key facts are matched by normalised text (`eval/facts.py`), with no LLM judge. Latency is the LLM time only; a cached reply keeps the latency it was first measured with.

| Metric | Value |
|---|---|
| Key-fact coverage (answerable; a refusal scores 0) | 0.682 |
| Key-fact coverage, answered questions only | 0.726 |
| Answers with every key fact | 0.576 (19/33) |
| Answerable questions answered: full / partial | 24 / 7 of 33 |
| Citation validity | 1.000 (48/48) |
| Quotes not found in their chunk: dropped by the check / left in final answers | 0 / 0 |
| Answers citing an expected file | 1.000 (31/31) |
| Answers citing an expected page/section | 0.839 (26/31) |
| Correct refusal (unanswerable questions) | 0.875 (7/8) |
| False refusal (answerable questions) | 0.061 (2/33) |
| LLM latency per question, median / p95 | 1.6s / 4.0s |
| LLM calls per question | 1.05 |
| Escalations to the stronger models (answered afterwards, answerable) | 0 (0) |
| Answered by | gemini 38, groq 3 |
| Replies served from the cache | 0/41 |

| Refusal reasons | Unanswerable (correct) | Answerable (false) |
|---|---|---|
| model_not_found | 7 | 2 |

Answered but should refuse: q45

Refused but answerable: q22, q56

Answered but missing a key fact: q03 (0.00), q12 (0.50), q15 (0.00), q29 (0.00), q31 (0.00), q36 (0.50), q39 (0.50), q41 (0.00), q54 (0.50), q57 (0.50), q58 (0.50), q60 (0.50)

### Mean and spread over 3 fresh runs (no cache)

Temperature is 0, but providers are still not deterministic; the spread is the noise to expect between two runs of the same code.

| Metric | Mean | Min | Max | Spread (max - min) |
|---|---|---|---|---|
| Key-fact coverage | 0.722 | 0.682 | 0.758 | 0.076 |
| Answers with every key fact | 0.626 | 0.576 | 0.667 | 0.091 |
| Correct refusal | 0.875 | 0.875 | 0.875 | 0.000 |
| False refusal | 0.061 | 0.061 | 0.061 | 0.000 |
| Citation validity | 1.000 | 1.000 | 1.000 | 0.000 |
| Invalid citations (count) | 0.000 | 0.000 | 0.000 | 0.000 |
| Unverified quotes in final answers (count) | 0.000 | 0.000 | 0.000 | 0.000 |
| Partial answers (answerable) | 6.000 | 5.000 | 7.000 | 2.000 |
| LLM calls per question | 1.024 | 1.000 | 1.049 | 0.049 |
| Escalations | 0.000 | 0.000 | 0.000 | 0.000 |
| LLM latency per question, median (s) | 3.394 | 1.593 | 6.975 | 5.382 |

Questions whose result changed between runs: q03, q33, q41, q54, q58
<!-- answers:end -->
