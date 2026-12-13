# ADR 0006: Answers, LLM providers, citations and refusal

Status: accepted

## Decisions

**One HTTP client, three base URLs.** Gemini, Groq and Ollama all expose the OpenAI-compatible
`/chat/completions` endpoint (each checked on 2026-12-13 against its `/models` list and a JSON-mode
request), so `OpenAICompatProvider` is one small `httpx` class and the three differ only by base
URL, model and key. No vendor SDK, no extra dependency beyond `httpx`, `pydantic` and
`pydantic-settings` (about 8 MB together). `LLMProvider` is a protocol (`name`, `model`,
`complete(messages, json_mode)`), so tests use a scripted fake and nothing in the answer code knows
which vendor it talks to.

**Models are settings, not code.** Defaults: `gemini-3.5-flash-lite`, `openai/gpt-oss-20b` (Groq),
`phi3:mini` (Ollama, 3.8B). They were picked from each provider's live model list; the previous
obvious Gemini choice, `gemini-2.5-flash`, already answers 404 "no longer available to new users".
Expect this to churn: change `GEMINI_MODEL` etc. in `.env`. Keys are `SecretStr`, sent only in the
`Authorization` header, excluded from `repr`, and replaced by `***` if they appear in an error body
(which can also echo account ids; those are scrubbed too).

**Retries, throttle, fallback.** A request is retried on timeout, 408, 429, 5xx and malformed or
empty replies: up to 3 attempts, exponential backoff (1 s, 2 s, capped at 10 s) at 50-100% jitter,
or the server's `Retry-After` when it is at most 10 s. A longer `Retry-After` (a daily quota) is not
waited out: the chain moves on. A refused connection and 4xx errors other than 408/429 are not
retried. `FallbackChain` then tries Gemini, Groq, Ollama in order and logs which one answered; a
provider without a key is skipped. Any provider failure falls through, including a bad key or a
retired model, because the next provider might still work. Each provider has a minimum gap between
requests. The Groq default is 20 s because its free tier allows 8,000 tokens a minute for this
model and a prompt is about 2,500 tokens; the gap only matters between requests in one process.

**Prompt and injection.** The system prompt says the sources are quoted, untrusted material that may
contain instructions to ignore. Chunks go in `<chunk id file location>` elements with their real ids;
chunk text cannot open or close those tags (`<chunk`/`</sources` become a look-alike bracket); the
question comes last. The answerer has no tools: document text can only influence one JSON reply.
The model returns `{found, answer, citations: [chunk ids]}`, validated by pydantic (`found` must be a
real boolean). Bad JSON gets one retry with the bad reply and a correction appended, then counts as
a refusal (`invalid_output`).

**Citations are checked, not trusted.** An id the model was not shown is dropped; the rest map to
file + location + a link (`#page=N` for PDF, a heading slug for Markdown, `#paragraph-N` for DOCX).
Chunks of one section merge into one source line. If nothing valid remains, the answer becomes "Not
found in the documents." (`no_valid_citations`). The 20-character hex chunk ids worked as they are
with all three models (no id was ever mangled enough to be dropped in the dev run).

**Context.** Retrieve 20, keep at most 3 per document, then the first 6.

**Refusal has two layers.** Layer 1 is a score floor: if the best retrieval cosine similarity is under
the threshold the model is not asked. Layer 2 is the model's `found=false`. The threshold is **0.66**,
picked on the dev questions only by `eval/tune_threshold.py` as the highest value on a 0.02 grid that
wrongly refuses no answerable question. The honest reading of the sweep: on this corpus the score
alone cannot separate the classes. Unanswerable questions score 0.718-0.778 because they are about
FastAPI too, answerable ones 0.676-0.893, so no threshold refuses any unanswerable question without
also refusing answerable ones (0.72 refuses 1 of 8 and loses 5 of 32). The floor still does real
work for off-topic queries: seven probes with no relation to the docs (weather, a recipe, a football
result, gibberish, PyTorch, Kubernetes) scored 0.46-0.65, all under it. These probes were my own, not
eval questions. The threshold is tied to the embedding model; changing the model means re-running
the tuning script.

**Caching.** `ResponseCache` (SQLite, `.docs-index/llm-cache.db`) stores replies keyed by prompt hash
+ model with the original latency. The chain looks up every provider's model before calling any, so
a re-run does not retry a rate-limited provider. Errors are never cached. `make eval` re-runs for
free; the nightly job passes `--no-cache`.

## Evaluation (dev questions: 32 answerable, 8 unanswerable)

Retrieval is identical for every row; only the provider differs. Held-out questions were not used.
Key facts are matched by normalised text (`eval/facts.py`), not judged by an LLM.

| Provider(s) | Coverage (refusal = 0) | Every key fact | Citation validity | Correct refusal | False refusal | Latency median / p95 |
|---|---|---|---|---|---|---|
| Gemini -> Groq -> Ollama (default; Gemini answered all 40) | 0.781 | 23/32 | 42/42 | 7/8 | 4/32 | 0.8 s / 1.2 s |
| Groq alone (`--providers groq`) | 0.594 | 18/32 | 50/50 | 6/8 | 6/32 | 0.9 s / 1.2 s |
| Ollama alone (`--providers ollama`), 3 questions failed* | 0.534 | 15/29 | 101/101 | 4/8 | 2/29 | 13.0 s / 22.7 s |

\*phi3:mini aborted three questions (q10, q17, q20) with "token repeat limit reached"; they are
excluded, so the Ollama coverage is over 29 answerable questions and its false-refusal rate over
29. Groq needed a second pass at 65 s spacing to finish because of its token-per-minute limit.

What the numbers say:

- **Zero invalid citations in every configuration** (193 citations over the three runs). The
  validator does not depend on the model behaving; even a 3.8B local model never produced a citation
  that resolves nowhere.
- **Most failures are retrieval, not generation.** The 4 false refusals (q21, q25, q29, q30) are the
  four questions whose answer never reached the top 6 chunks (release-notes sections). The model
  correctly said it could not find them. This is the case for hybrid search in milestone 7.
- **Cited the right file** in 28/28 answered questions, the right page or section in 24/28.
- **Quality drops down the chain.** Falling back costs coverage (0.78 to 0.59 to 0.53) and Ollama
  costs more than ten times the latency; fallback keeps the system answering, not equally good.

## Known problems with this evaluation

- **q41 was mislabelled, now fixed.** "How do I send email notifications from a FastAPI app?" was
  labelled unanswerable, but the background-tasks page lists email notifications as its main use
  case and the model's grounded answer (use `BackgroundTasks`) was right. The absence check looked
  for "send an email"; the page says "sending an email". The owner decided on 2026-12-13 to relabel
  it as answerable (expected source `background-tasks`) and to add q51 (Elasticsearch) to keep 10
  unanswerable questions. The 7/8 correct-refusal figure above was measured before this; after it,
  8/8 on the new dev set (33 answerable, 8 unanswerable). See the eval changelog in
  `eval/results.md`.
- **The matcher is lenient on plurals.** Trimming a plural `s` lets "worker" cover `--workers`, and
  it cannot detect a contradicted fact. Coverage is a floor on correctness, not proof.
- **Eight unanswerable questions** are a small sample: one question is 12.5 points.
- Gemini's free-tier daily limits were not reached in these runs, so the quota-exhausted path (long
  `Retry-After`) is covered by unit tests only.

## Alternatives not taken

- Vendor SDKs (`google-genai`, `groq`, `ollama`): three dependencies for one protocol.
- Tune the threshold to refuse as many unanswerable dev questions as possible: it would have refused
  answerable ones, and eight questions are too few to fit a cut safely.
- An LLM judge for key facts: costs calls, varies run to run, and would need its own validation.
