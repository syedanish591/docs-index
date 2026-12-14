# ADR 0009: Hybrid retrieval, per-file cap, and why there is no reranker by default

Status: accepted

All numbers are from the 33 answerable dev questions (`eval/results.md`, section "Retrieval
ablation"; `python -m eval.ablation`). Held-out questions were not used for any choice here.

## Decisions

**Keyword index in SQLite FTS5, same file, same transaction.** Migration 5 creates `chunk_fts
(heading, body)` keyed by each chunk's rowid and backfills it from the stored chunks. `save_document`
inserts into it and `_delete_chunks` removes from it inside the transaction that writes the chunks,
so the two cannot drift (tests cover replace, delete, failed save, rename and the backfill). No
triggers: the migration runner splits on `;` and the Python path is explicit.

**Tokenizer: `porter unicode61`.** I checked how identifiers and versions tokenize. The default
tokenizer splits `max_part_size` and `0.162.6` at `_` and `.`, but every query term is sent as a
quoted FTS5 phrase (`keyword.match_expression`), and a phrase is tokenized the same way as the text,
so `"0.162.6"` becomes the phrase `0 162 6` and matches `0.162.6` but not `0.162.7`
(`test_a_version_does_not_match_a_different_version`). The variant that keeps `.` and `_` inside tokens was
worse on every row (hybrid location hit 0.727 against 0.879 with Porter), because a question that says
"3.10." or "get_items()" then has to match the exact token. Porter stemming helped over plain
unicode61 (hybrid MRR 0.847 against 0.811, location hit 0.879 against 0.848). A camelCase splitter was
tried early on a keyword-only run and did not move hit@5, so it is not in the product.

**Query building.** Terms are the question's words (letters, digits, `_`, joined by `.` or `-`),
lower-cased, minus a short stopword list, capped at 32, OR-ed. No term can inject FTS5 syntax.

**Fusion: reciprocal rank fusion, k = 60, 50 candidates from each list.** Only ranks are combined,
so BM25 and cosine never have to share a scale. Hybrid beat both single signals on hit@5 (0.939
against 0.909 each) and by far on location hit (0.879 against 0.727 vector, 0.818 keyword).
q52 ("How do I run code after returning a response?") ranked 32nd with vector search and ranks 5th
with keyword and with hybrid search. Multi-document questions got worse (all files in the top 5:
0.500 against 0.875 for vector), a cost I accept and list in the open issues.

**Per-file cap of 3, applied to the fused list.** Near-neutral on the dev set (MRR 0.847 against
0.842, same hits). Cap 2 lifts hit@5 to 0.970 but drops location hit to 0.848 and cap 1 to 0.788,
so 3 stays. It mostly protects the 6-chunk LLM context from one long page; `answer.select_context`
keeps its own cap.

**BM25 heading weight: 1.** Weights 1 and 2 scored identically, so the simpler value stays.

**Cross-encoder reranker: implemented, off by default (`RERANK_ENABLED=true` turns it on).**
`Xenova/ms-marco-MiniLM-L-6-v2` (fastembed, 80 MB download, not a Python dependency) on the top 30 fused
results moved q52 from 5th to 2nd but lowered hit@5 (0.879) and location hit (0.758), and cost about
1.7 s a query on this 8 GB Mac (p50; hybrid alone is about 21 ms). A top-10 pool cost 0.4 s and a top-20 pool
about 1 s with no gain either; MiniLM-L-12 recovered location hit to 0.788 at 3.8 s. It does not earn its
latency on this corpus, so it is not in the default pipeline. The code stays because the interface is small,
it is tested, and a different corpus or model may justify it.

**Refusal stays on the best vector similarity.** RRF scores are orderings, not similarities. The
decision uses `Retrieval.best_similarity`, the highest cosine among the vector candidates, which is
what threshold 0.66 was tuned on. Re-tuned on the dev set with the new pipeline
(`eval/tune_threshold.py`): the best 0.66 again, since the highest threshold that refuses no answerable
question is unchanged. Every hit also carries its own cosine `score`, computed for chunks found only by keyword.

## Addendum: multi-part questions (milestone 7, second pass)

The dev set now has 16 multi-document questions (8 added, 8 easy single-document ones removed; see the
eval changelog), and on it plain hybrid search found every expected file in the top 5 for only
0.562 (9/16). The misses are almost all a release-notes entry ranking 5th to 19th behind the pages
about the same topic.

- **Rule-based decomposition** (`decompose.py`). A question is split where an "and" or a second
  question mark is followed by a new question phrase ("..., and how do I ...?"). At most three parts,
  each with at least two searchable words, otherwise the question is left alone and takes the
  unchanged path (tested: single questions give identical results). Each part is searched with the
  normal hybrid pipeline and the rankings are interleaved round-robin before the per-file cap. The rules
  engage on 14 of the 16 dev multi-document questions; the other two (q31, q32) ask two things in
  one clause ("both the CLI and the editor") and would need an LLM split. It was not built: the files-in-top-5 rate
  passed the target without it.
- **Alone it does nothing** (0.562 to 0.562): the part about the topic is ranked by the topic pages.
  What helped was a **changelog stream**: when a part asks "which version/release ...", the same
  hybrid search also runs over documents whose path contains release, changelog, changes, history or
  whats-new, and its best 3 chunks join the merge. That alone gives 0.812. It is a heuristic about
  file names.
- **The whole question as well.** Decomposed single-document questions lost ground (MRR 0.847 to
  0.802, q12 fell out of the top 5): "how many does the example use?" alone is a noisy query. The
  whole question's own best 4 hits now come first and the interleaved parts fill the rest. The 4 was
  picked on the dev set (0 to 3 left q12 out; with 4 location hit is 29/33 again) and is the most
  fitted number in the pipeline.
- **Weighted RRF** (vector counts more than keyword), kept as the `RRF_VECTOR_WEIGHT` setting and
  off by default (1.0). Weight 1.5 to 3 lowered hit@5 from 0.939 to 0.909, MRR and location hit, and
  moved q52 from 5th to 7th to 9th; 2.0 reached 0.750 multi-document alone, and nothing on top of
  the chosen setup. It is a fallback if keyword matching misleads on another corpus.

Final dev numbers (all components, reranker off): hit@5 0.939, MRR 0.847, location hit 0.879, multi-document
files 0.812 (13/16), multi-document locations 0.438, q52 rank 5, query p50 30 ms and p95 58 ms
(plain hybrid 20 / 30 ms; the extra streams cost a few embeddings of short strings).

## Consequences

- Index size grows by about 2 MB (the FTS table duplicates chunk text); indexing time is unchanged.
- An index must be at schema v5; `docs-index index` upgrades older ones, the read-only server refuses them.
- Query latency p50 about 21 ms (was 14 ms), dominated by the embedding of the question.
- Answers: the release-notes false refusals of milestone 4 (q25, q29, q30) were caused by retrieval, not the
  model: their sections ranked 12th to 19th with vector search and now rank 2nd to 4th. Total false
  refusals did not fall (5/33 over two fresh runs, against 4/33 cached and 5/33 fresh in M4):
  q21 and q19 are still not retrieved by any mode, q22 got worse with hybrid (rank 3 to 11), and q36 and
  q41 are refused by the model although the right chunk is first in its context.
- Not done: query-time tuning of the pool sizes beyond the table. The multi-document drop against
  vector-only search (on the 8 old questions) is addressed by the addendum.
