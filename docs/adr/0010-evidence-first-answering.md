# ADR 0010: Evidence-first answers, quote verification and escalation

Status: accepted

Dev questions only (41: 33 answerable, 8 unanswerable; 16 of them multi-document). Numbers are means
of 3 fresh, uncached runs of `python -m eval.answers --runs 3`; the "before" column is the
milestone 7 answer flow rerun the same way on the same questions (`eval/results.md`).

## Decisions

**One call, evidence first.** The model returns one JSON object: `status` (`full`, `partial`,
`none`), `evidence` (a list of `{chunk_id, quote}`), `answer`, `missing` and `citations`. The prompt
tells it to copy exact quotes first and to write the answer using only those quotes, to say in
`missing` what a partial answer lacks, and to look for both halves of a two-part question. It has
three short examples (full, partial, none). It is still one request per question: no planner, no
second model call in the normal case.

**Quotes are verified in code.** Each quote must name a chunk the model was shown and appear
verbatim, after whitespace normalisation, in that chunk (as shown to the model or as stored), and be
at least 8 characters. Failing quotes are dropped and counted. An answer left with no verified
quote becomes `none` (reason `no_verified_evidence`); one with some keeps going. Citations can only
point at chunks that have a verified quote; if the model named none of them, the evidence chunks are
cited. The eval then re-checks every quote in every final answer against the stored chunk text,
independently of the code that made it. This replaces the old rule that a citation merely had to be
a chunk id the model was shown.

**Partial answers are answers.** A partial answer counts as found (so it is not a false refusal) and
its text ends with "Not covered by the documents: ...". The eval reports full and partial separately
and still scores key facts, so a partial answer that misses a fact costs coverage.

**Escalation: built, rarely triggered.** When the verified answer is `none` and retrieval looks
confident, the same prompt goes once to the stronger models (Gemini `gemini-3.5-flash`, then Groq
`openai/gpt-oss-120b`; no Ollama) and the retry is logged. "Confident" means best vector similarity
at least 0.80 and at least 0.4 of the question's searchable words present in the sources shown. They
come from `eval/tune_escalation.py` (retrieval only): the pair flagging no unanswerable dev question,
with 0.02 of margin above their best similarity (0.78), flags 14 of 33 answerable questions. A low
score refusal never escalates.

## Results (dev, mean of 3 fresh runs)

| | Before (M7 flow) | After |
|---|---|---|
| False refusal (answerable) | 0.202 (range 0.152 to 0.273) | 0.061 (2/33 in every run) |
| Correct refusal | 0.875 (7/8, q45 always answered) | 0.875 (7/8, q45 always answered) |
| Key-fact coverage | 0.677 | 0.722 (0.682 to 0.758) |
| Answers with every key fact | 0.616 | 0.626 |
| Citation validity / invalid citations | 1.000 / 0 | 1.000 / 0 |
| Unverified quotes left in final answers | not measured | 0 |
| LLM calls per question | 1.00 | 1.02 |
| LLM latency per question, median (last run; mean of the three medians) | 1.1 s | 1.6 s (3.4 s; Gemini was overloaded and timed out in some runs) |
| Partial answers on answerable questions | n/a | 5 to 7 of 33 |

The model never needed its quotes dropped in these runs (0 dropped), so the verification is a guard
that did not fire; its tests cover the cases. Escalation did not fire either: the two answerable
refusals (q22, q56) have similarity 0.68 and 0.74, under the 0.80 bar that keeps q45 (0.78) and the
other unanswerable questions out. So the false-refusal drop comes from the new prompt and the
better retrieval, not from the retry, and the retry is untested on real data. Lowering the bar
would let some unanswerable questions escalate.

## Consequences

- Prompt is about 500 tokens longer (Groq's free tier allows about 8,000 tokens a minute).
- Coverage went up a little while "every key fact" barely moved: the seven partial answers state
  what they miss, which is the intended behaviour, but they still miss facts.
- Not done: an LLM question splitter (the rules were enough for retrieval, ADR 0009), and a held-out
  re-run, which was not asked for: held-out questions were not used for any of these choices.
