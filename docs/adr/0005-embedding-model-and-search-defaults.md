# ADR 0005: Embedding model, vector storage and chunk defaults

Status: accepted

## Decisions

**Interface.** `Embedder` (name, dim, `embed_documents`, `embed_query`) with a fastembed
implementation. Unit tests use a deterministic hashed bag-of-words fake; one test marked `slow`
uses the real model and CI caches the model download (`.docs-index/models`).

**What is embedded.** Heading path, a newline, then the chunk text. Queries get the model's
retrieval instruction prefix where the model defines one (bge, arctic). Not ablated: embedding the
text alone might score differently.

**Storage.** Migration 3 adds a sqlite-vec `vec0` table `chunk_vectors(chunk_id, model, embedding
FLOAT[384] cosine)`. The model name is a metadata column on every vector and search filters on it.
Vectors are written and deleted in the same transaction as their chunks (vec0 has no foreign keys,
so the store deletes them explicitly). The dimension is fixed in the schema: a model with another
size needs a new migration.

**Changing model.** The model name is part of each document's `inputs_sha256`, so a new model
re-indexes every document (and `search` refuses a model the index has no vectors for).

**Cache.** A separate SQLite file (`.docs-index/embedding-cache.db`) keyed by sha256 of the
embedded text plus model name. Re-indexing, and comparing chunk settings that share chunks, do not
re-embed. Embedding happens before the document transaction opens so the model never holds the
write lock.

**Filters.** `path_prefix` and `document_types`, applied before ranking so a filtered search still
returns k hits.

## Comparison (dev questions only, 32 answerable / 8 unanswerable)

Full table, with the BM25 baseline over the same chunks, is in `eval/results.md`. Stage 1 compared
three English models under 150 MB at the old settings (500 tokens, min 200 chars); stage 2 varied
chunk settings with the winner only (no full grid).

| Setup | Hit@5 | MRR@10 | Paraphrase hit@5 | Multi-doc |
|---|---|---|---|---|
| BM25 (500/200) | 0.844 | 0.773 | 0.636 | 0.625 |
| bge-small-en-v1.5 500/200 | 0.938 | 0.849 | 0.818 | 0.750 |
| snowflake-arctic-embed-xs 500/200 | 0.938 | 0.789 | 0.818 | 0.500 |
| all-MiniLM-L6-v2 500/200 | 0.875 | 0.751 | 0.818 | 0.250 |
| bge 300/200 | 0.938 | 0.876 | 0.818 | 0.875 |
| bge 800/200 | 0.969 | 0.850 | 0.909 | 0.750 |
| bge 500/0 | 0.938 | 0.870 | 0.818 | 0.750 |

## Choice and reasoning

- **Model: `BAAI/bge-small-en-v1.5`** (67 MB, 384 dims). Equal best hit@5, best MRR and multi-doc
  of the three. MiniLM truncates input at 256 tokens, which probably hurts it on 500-token chunks.
  Query latency is about 14 ms for all three, so speed does not separate them; index time does
  (bge is slowest) but indexing is a one-off, cached step.
- **Chunk target: 300 tokens.** Best MRR (0.876) and multi-doc (0.875) and the shortest chunks, which
  stay inside bge's 512-token window even when the 4-characters-per-token estimate undercounts
  code. 800 had the best hit@5 and paraphrase score, but chunks that long are truncated by the
  model, so it would be reading only part of what it cites.
- **Min chunk chars: 200 (unchanged).** 0 vs 200 differs by 0.006 MRR with identical hit@5 and
  multi-doc: no evidence to change it, and fewer tiny chunks is better for display.

## Held-out score (scored once, after the choice above)

10 questions (8 answerable, 2 unanswerable): hit@5 1.000 (8/8), MRR@10 0.854, multi-doc 0.500 (1/2),
citation validity 1.000 (50/50), correct refusal 0 (no abstention yet). Eight questions give a very
wide interval; read it as "no sign of overfitting to the dev set", not as an accuracy estimate. It
is not to be re-run for tuning; the table is kept in `eval/results.md` until the next held-out check.

## Caveats

- With 32 answerable questions one question is 0.031 of hit@5 and 0.125 of multi-doc (8
  questions). Differences between chunk settings are at most one question on hit@5 and are not
  significant; the chunk choice rests on MRR and on the truncation argument, not on a clear win.
- Index times (55 to 263 s) were measured on a laptop while other work ran, so compare them
  roughly. All rows used a cold cache.
- There is no abstention yet: correct refusal stays 0 until later milestones.
- Cosine scores are not calibrated, so there is no relevance threshold in this milestone.
