# Evaluation results

Search under test: **semantic search, BAAI/bge-small-en-v1.5**
Corpus: `corpus/`, 156 documents (FastAPI 0.168.0 docs, see `corpus/SOURCES.md`).

## Dev questions (41: 33 answerable, 8 unanswerable)

| Metric | Value |
|---|---|
| Hit rate @5 (correct file) | 0.909 (30/33) |
| Location hit @5 (correct file and page/section) | 0.727 (24/33) |
| MRR @10 | 0.849 (over 33 answerable) |
| Multi-document, all files in top 5 | 0.875 (7/8) |
| Multi-document, all locations in top 5 | 0.375 (3/8) |
| Citation validity | 1.000 (205/205) |
| Correct refusal rate | 0.000 (0/8) |
| False refusal rate (answerable) | 0.000 (0/33) |

| Question type | Hit rate @5 |
|---|---|
| changes | 1.000 (11/11) |
| howto | 0.875 (14/16) |
| lookup | 0.833 (5/6) |

| Question wording | Hit rate @5 |
|---|---|
| direct (source wording) | 0.955 (21/22) |
| paraphrase (plain wording) | 0.818 (9/11) |

Missed (no expected file in top 5): q09, q21, q52

Location missed (no hit at an expected page/section in top 5): q09, q19, q21, q25, q29, q30, q31, q32, q52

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

<!-- answers:start -->
## Answer evaluation (dev questions: 33 answerable, 8 unanswerable)

System under test: **gemini (gemini-3.5-flash-lite) -> groq (openai/gpt-oss-20b) -> ollama (phi3:mini), BAAI/bge-small-en-v1.5**, refusal threshold 0.66 on the best retrieval score. Key facts are matched by normalised text (`eval/facts.py`), with no LLM judge. Latency is the LLM time only; a cached reply keeps the latency it was first measured with.

| Metric | Value |
|---|---|
| Key-fact coverage (answerable; a refusal scores 0) | 0.758 |
| Key-fact coverage, answered questions only | 0.862 |
| Answers with every key fact | 0.697 (23/33) |
| Citation validity | 1.000 (42/42) |
| Answers citing an expected file | 0.966 (28/29) |
| Answers citing an expected page/section | 0.828 (24/29) |
| Correct refusal (unanswerable questions) | 1.000 (8/8) |
| False refusal (answerable questions) | 0.121 (4/33) |
| LLM latency, median / p95 | 0.8s / 1.2s |
| Answered by | gemini 41 |
| Replies served from the cache | 41/41 |

| Refusal reasons | Unanswerable (correct) | Answerable (false) |
|---|---|---|
| model_not_found | 8 | 4 |

Refused but answerable: q21, q25, q29, q30

Answered but missing a key fact: q31 (0.00), q32 (0.50), q33 (0.50), q37 (0.50), q39 (0.50), q52 (0.00)
<!-- answers:end -->
