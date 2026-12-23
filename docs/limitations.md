# Limitations

What this project does not do, or does not yet know. Each item says whether it is **measured**
(a number from the evaluation), **argued** (a design reason, not tested on real data) or a
**decision**. Numbers are from `eval/results.md` (41 development questions, 2026-12-14); the
security-specific ones are expanded in [security.md](security.md). The evaluation corpus is one
documentation set (FastAPI 0.168.0), so none of the numbers is evidence about other corpora.

## Answers

1. **Quote verification does not check that a quote supports the claim.** The code proves a quote
   appears verbatim in the chunk it names, and that the chunk was shown to the model. It cannot
   tell whether the quote means what the answer says it does. Measured example: **q45** ("does
   FastAPI include a built-in response caching decorator?", labelled unanswerable) is answered in
   every run. The model asserts a negative from outside knowledge and cites a release-note chunk
   that supports only the dependency-cache part. The citation is real and the quote is verbatim;
   the claim is not supported. This is why the correct-refusal rate is 7/8, not 8/8, and why a
   "verified" badge means "the quote exists", not "the answer is right". (ADR 0010, eval
   regression list.)
2. **The quote check and the escalation retry are unproven on real data.** On the 41 development
   questions, the check dropped **0** quotes and the escalation to the stronger models fired
   **0** times. Both are covered by unit tests with scripted replies, but the evaluation never
   gave either a real failure to catch, so their thresholds (escalation: similarity 0.80,
   coverage 0.4) are tuned on questions where they did nothing. Treat them as safeguards that
   have not yet been seen working.
3. **Key-fact coverage is 0.72 on answered questions, and 12 answers miss a key fact.** False
   refusals are 2 of 33 (q22, q56) and vary between runs (the model is not deterministic even at
   temperature 0). The fact matcher is lenient on plurals (ADR 0006).
4. **Partial answers are common** (7 of 33 answerable questions): the system says what it could
   not find, but a reader has to notice the "Not covered" line.

## Retrieval

5. **Multi-document questions find the right files but often not the right sections.** For the 16
   questions needing two documents, all expected files are in the top 5 for 0.812 (13/16), but all
   expected *locations* only for **0.438 (7/16)**. Query decomposition alone changed nothing; a
   changelog-only stream raised the file rate from 0.562 to 0.812. The changelog word list and the
   "whole question first" lead of 4 are fitted to this corpus (they are settings, ADR 0009
   addendum).
6. **Refusal cannot rest on the retrieval score.** FastAPI-adjacent questions score 0.72 to 0.78
   against 0.68 to 0.89 for answerable ones, so the threshold (0.66) only filters the clearly
   unrelated; the model's own "not found" does the rest (ADR 0006).
7. **Two answerable questions are not retrieved in the top 5** (q21, q22; both phrased in plain
   words that share little with the source), and the cross-encoder reranker was no better and
   far slower (about 1.5 s a query against 30 ms), so it is off (ADR 0009).
8. **One embedding model, 384 dimensions, fixed in the schema.** Another model size needs a
   migration and a full re-index. The 300-token chunk size was chosen on this corpus; the
   differences between settings were at most one question.

## Sync and storage

9. **An edit that keeps the same size and the same modification time is not detected.** A file
   whose size and mtime match the stored values (and that is more than 2 seconds old) is not opened
   at all, so a rewrite that preserves both, which needs a tool that resets timestamps, is missed.
   Hashing every file on every scan was the original behaviour and was dropped for cost: a repeated
   scan now takes 0.5 s and reads no file bytes. A forced full re-hash is one command away
   (change a setting, or delete the `scan_signature` meta row). File events are best effort; the
   10-minute scan is the safety net for missed ones (ADR 0008).
10. **The queue length in `index_status` is only known to the process that owns the watcher.**
11. **Failed files are retried on every scan**, and XLSX formula cells show their cached values,
    which are empty if the workbook was never opened in a spreadsheet program.
12. **DOCX has no page numbers**, so citations use heading path and paragraph number; PDF page
    breaks in the demo corpus come from the generator that made the fixtures.

## Security

13. **A model can still obey an injection in prose,** and **provider fallback changes behaviour
    under injection.** Injected text made Groq reject 4 of 7 requests in JSON mode (HTTP 400) where
    8 clean questions had 0 errors, so an attacker's document can push traffic to the next provider
    and spend its free quota. The answer still comes (from the next provider), but the cost lands
    on the weakest link. Not fixed: retrying without JSON mode would give up the format guarantee
    the quote check relies on. Live results: 0 attacks followed in 17 answered cases across three
    models, which is evidence, not a guarantee ([security.md](security.md)).
14. **Document text goes to the LLM provider** when a question is asked (Gemini or Groq). Use
    Ollama to keep everything local.
15. **Parsers run in-process.** The limits stop bombs; a bug in pypdf, python-docx or openpyxl
    triggered by a crafted file could do more.
16. **The rate limit of the MCP HTTP server is per process,** and it has one shared bearer token
    and no TLS of its own.

## The public demo

17. **Concurrency is capped by the account (10), not by a reserved 2.** A new AWS account cannot
    reserve any concurrency while its limit is 10 (ADR 0012). The traffic alarm and breaker are
    the cost control, and they need a manual reset.
18. **Quota is per address and global.** Someone with many addresses gets many shares until the
    global daily cap (100 live answers); a determined visitor can use up the whole day.
19. **The package is 211 MiB of 250.** The build insists on 30 MiB of headroom; a bigger corpus or
    another heavy dependency needs a different packaging (ADR 0012).
20. **Cold start is about 4 s** (model load) and a live answer takes 1 to 7 s, mostly the LLM
    provider.
21. **The demo is English-only,** over one corpus, and the model names change often (a provider
    retired `gemini-2.5-flash` for new users during development).

## Evaluation

22. **The dev set was used for tuning** (threshold, chunk size, search settings). The 10 held-out
    questions were scored once per milestone and not tuned against, but 10 questions cannot show a
    small effect. Retrieval held-out results were unchanged after the second pass (hit @5 8/8),
    answer results were not comparable because Gemini hit its quota (`eval/results-heldout.md`).
23. **Question wording is mine.** Every question quotes its source and is machine-verified
    against the corpus, and paraphrase questions are checked for word overlap, but all were written
    by the same author as the system.

## Follow-ups

24. **`docs-index index` peaks at about 1.64 GB of memory on long passages** (measured 2026-12-23
    with `/usr/bin/time -l` on `corpus/`, 228 s, empty embedding cache). The model's working memory
    grows with the batch (32 passages) and the passage length, so a folder with long pages needs far
    more memory than the same number of short ones. This is how v1.0.0 already behaved. The local
    app (`docs-index ui`) avoids it by embedding 8 at a time (`GUI_BATCH_SIZE`, peak 588 MB for the
    same folder, about 10% slower: [measurements](measurements-m11.md)); the CLI, the MCP server and
    the evaluation still use 32 so their vectors and numbers stay unchanged. Follow-up: make the
    batch size a setting for the CLI too, then re-run `make eval` to confirm it does not move the
    retrieval numbers before changing the default.
