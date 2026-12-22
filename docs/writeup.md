# A RAG system whose citations you can check

*docs-index: hybrid search over a folder of documents, answers that quote their evidence, an MCP
server, and a public demo that costs $0. Code: https://github.com/syedanish591/docs-index. Live:
https://l6e5p523ebhqz3imhu7mkbbita0gcuzj.lambda-url.ap-south-1.on.aws/*

## The problem I wanted to fix

Most RAG demos show an answer and a list of sources. The list tells you which documents the
retriever looked at, not which sentence the answer rests on, and nothing stops the model from
citing a page it never read. I wanted three properties: every claim comes with the exact quote
behind it, the quote is *checked by code*, and when the documents do not answer the question the
system says so instead of improvising.

## What it does

It indexes a folder (Markdown, text, PDF, DOCX, XLSX) into one SQLite file: text, an FTS5 keyword
index and vectors. A watcher keeps it in sync. Search fuses keyword and vector results. An LLM
reads a few retrieved chunks, framed as quoted untrusted material, and replies with JSON: first the
quotes that bear on the question, then an answer written only from them, with a status of full,
partial or none. The code then checks each quote against the chunk it names, character for
character (whitespace aside). A quote that is not there is dropped, and an answer left with no
verified quote becomes "Not found in the documents." The model returns chunk ids; the code, not
the model, maps them to a file, page or heading. It is served over MCP (five read-only tools) and
as a small web page.

## What I measured, and what moved it

The evaluation is 51 questions on the FastAPI 0.168.0 documentation: 41 for development, 10 held
out. Every question quotes its source and is machine-verified against the corpus; 8 development
questions are unanswerable on purpose. These are the changes that mattered, with the numbers
from `eval/results.md`:

- **Hybrid beat vector-only.** Adding an FTS5 keyword index (Porter stemming) and reciprocal rank
  fusion moved "right section in the top 5" from 0.697 to 0.879. Version numbers and identifiers
  like `max_part_size` are exactly what embeddings blur.
- **Multi-document questions needed a changelog stream.** For questions like "which version added
  X, and how do I use it?", splitting the question did nothing. Searching the release notes on
  their own and keeping the whole question's best four hits first took "all expected files in
  the top 5" from 0.562 to 0.812. The words that identify a changelog are fitted to this
  corpus; they are a setting, not a discovery.
- **A cross-encoder reranker did not help.** It cost about 1.5 s a query (against 20 to 30 ms) and
  lowered hit rate on this set (0.879 against 0.939), so it is built and switched off.
- **Evidence-first answering cut false refusals from 20% to 6%.** Asking for the quotes before the
  answer, with a status field, meant the model refused far less (mean of three runs: 0.202 to
  0.061). The refusal threshold on the retrieval score only filters unrelated questions; the
  model's own "not found" does the rest.

Where it stands on the development set: right file in the top 5 for 94% of answerable questions
(held-out: 8 of 8), right section for 88%, 6% of answerable questions wrongly refused, 7 of 8
unanswerable ones correctly refused, 0 invalid citations in the 48 that appeared in answers (invalid means the cited file or page or section does not exist; the top-5 search results scored 205 of 205 on the same test).

## What does not work

I would rather you read this section than find it yourself.

- **A verified quote is not a supported claim.** The check proves the quote exists and was shown
  to the model. It cannot tell whether the quote supports the sentence. Question q45 ("does FastAPI
  have a built-in response-caching decorator?") is answered in every run: the model asserts a
  negative from its own knowledge and cites a release note that only supports a related claim. The
  citation is real; the claim is not supported. That is why correct refusal is 7 of 8.
- **Two-document questions find the right files (0.812) but the right sections only 0.438 of the
  time (7 of 16).** This is the weakest number in the project and the first thing I would fix.
- **Two safeguards have never been seen working.** On the development set the quote check dropped
  zero quotes and the escalation retry (ask a stronger model after a confident "none") never fired.
  Both are unit-tested with scripted replies; the evaluation did not give them a failure to catch.
- **Injection and fallback interact.** I wrote seven poisoned documents (Markdown, text, PDF, DOCX)
  and ran them against three models: 0 of 17 answered cases followed an attack. But the attack text
  made Groq's JSON mode fail on four of seven requests, against none on clean questions, so a
  poisoned document can push traffic to the next provider and spend its free quota.

The full list is in [docs/limitations.md](limitations.md).

## Putting it on the internet for $0

I first planned Cloud Run and changed to AWS Lambda because a public endpoint needs a bill that
cannot grow. The demo is an arm64 zip behind a function URL, with the index and the embedding model
baked in. Three things were not obvious:

- **Lambda's Python cannot load SQLite extensions,** so the sqlite-vec table is unusable there.
  sqlite-vec does an exact scan anyway, so the build exports the vectors to a numpy matrix and a test
  checks that it ranks like the real table.
- **The 250 MiB limit was tight.** The first package was 244 MiB; replacing Pillow (imported by
  fastembed only for image models) with a stub and dropping unused parts got it to 211 MiB. Measured
  on the deployed function: about 405 MB of memory, a cold start of about 3.8 s (model load), 3 ms
  for a prepared or cached answer, and 1 to 7 s for a new question, almost all of it the LLM provider.
- **Limits fail closed.** Six new answers per visitor per day and 100 for everyone, kept in DynamoDB
  provisioned at 5 units (inside the always-free allowance, so it throttles instead of billing);
  examples and cached questions are free; a traffic alarm trips a breaker that stops the function.
  Keys live in SSM Parameter Store, and GitHub deploys through an OIDC role that only `main` can
  assume. The first deploy failed because GitHub already issued the immutable form of the OIDC
  subject; the trust policy now uses it.

## How it was built

I built it milestone by milestone (parsing, search, answers, MCP, sync, hybrid search, security,
deployment), with Claude Code as a pair programmer, one pull request per milestone, and a rule that
every bug fix comes with a test. The numbers above are from the repository, not from memory.

## What I would do next

A second pass that asks whether a quote supports its sentence (q45 is the test); section-level
retrieval for multi-document questions; a larger evaluation with a second corpus and questions
written by someone else; and cases built so that the quote check and the escalation retry must fire.
