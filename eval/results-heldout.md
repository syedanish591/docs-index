# Held-out results

## 2026-12-14: answer evaluation, held-out questions

System under test: **gemini (gemini-3.5-flash-lite) -> groq (openai/gpt-oss-20b) -> ollama (phi3:mini), BAAI/bge-small-en-v1.5, no reranker**, refusal threshold 0.66 on the best retrieval score. Key facts are matched by normalised text (`eval/facts.py`), with no LLM judge. Latency is the LLM time only; a cached reply keeps the latency it was first measured with.

| Metric | Value |
|---|---|
| Key-fact coverage (answerable; a refusal scores 0) | 0.750 |
| Key-fact coverage, answered questions only | 1.000 |
| Answers with every key fact | 0.750 (6/8) |
| Citation validity | 1.000 (10/10) |
| Answers citing an expected file | 1.000 (6/6) |
| Answers citing an expected page/section | 1.000 (6/6) |
| Correct refusal (unanswerable questions) | 1.000 (2/2) |
| False refusal (answerable questions) | 0.250 (2/8) |
| LLM latency, median / p95 | 1.0s / 1.3s |
| Answered by | gemini 10 |
| Replies served from the cache | 0/10 |

| Refusal reasons | Unanswerable (correct) | Answerable (false) |
|---|---|---|
| model_not_found | 2 | 2 |

Refused but answerable: q02, q40

## 2026-12-14: hybrid search (FTS5 keyword + BAAI/bge-small-en-v1.5, RRF, cap 3 per file)

10 questions (8 answerable, 2 unanswerable) over `corpus/`. Final check only; do not tune against these.

| Metric | Value |
|---|---|
| Hit rate @5 (correct file) | 1.000 (8/8) |
| Location hit @5 (correct file and page/section) | 0.750 (6/8) |
| MRR @10 | 0.750 (over 8 answerable) |
| Multi-document, all files in top 5 | 0.500 (1/2) |
| Multi-document, all locations in top 5 | 0.500 (1/2) |
| Citation validity | 1.000 (50/50) |
| Correct refusal rate | 0.000 (0/2) |
| False refusal rate (answerable) | 0.000 (0/8) |

| Question type | Hit rate @5 |
|---|---|
| changes | 1.000 (3/3) |
| howto | 1.000 (2/2) |
| lookup | 1.000 (3/3) |

| Question wording | Hit rate @5 |
|---|---|
| direct (source wording) | 1.000 (7/7) |
| paraphrase (plain wording) | 1.000 (1/1) |

Location missed (no hit at an expected page/section in top 5): q02, q24

Answered but should refuse: q43, q47

Final-check scores on the 10 held-out questions (8 answerable, 2 unanswerable). Never tune against
these. `python -m eval.run --include-held-out` adds a run at the top of this file; nothing else
writes here, so `make eval` cannot overwrite it.

## 2026-12-13: milestone 3, semantic search (recorded from PROGRESS.md)

`bge-small-en-v1.5`, 300-token chunks, no abstention. The full table was lost when a later
`make eval` rewrote `results.md`, which is why this file now exists; only the summary numbers
below were kept in PROGRESS.md. No location-level number was recorded at the time.

| Metric | Value |
|---|---|
| Hit rate @5 | 1.000 (8/8) |
| MRR @10 | 0.854 |
| Multi-document, all files in top 5 | 1/2 |
| Citation validity | 50/50 |
