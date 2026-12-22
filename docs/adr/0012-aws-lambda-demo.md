# ADR 0012: Public demo on AWS Lambda

Status: accepted (2026-12-16). Replaces the Cloud Run deployment decision in ADR 0001 and in
`CLAUDE.md`; the owner asked for it explicitly when starting milestone 9.

## Context

The project needs a public URL where a stranger can ask a question and see a cited, verified answer,
at no running cost and with no way for visitors to spend the owner's LLM quota or money. The index
is small (155 documents, 2,530 chunks, 6 MB without vectors, 4 MB of vectors) and read-only; the
embedding model is 66 MB; the app needs about a second of CPU to answer a question when the LLM is
the slow part.

## Options

| | AWS Lambda (zip) | Cloud Run | Streamlit Community Cloud | Lambda container image |
|---|---|---|---|---|
| Cost at demo traffic | $0 (always-free: 1M requests and 400,000 GB-seconds a month) | $0 inside the free tier, but the container image sits in Artifact Registry, which bills storage beyond 0.5 GB | $0 | $0 compute, but ECR's free 500 MB is a 12-month offer for new accounts, not always free |
| Hard ceiling on spend | **yes**: a breaker that sets reserved concurrency to 0 (and the account's 10-execution limit) | min/max instances only; no cap on total requests | n/a (sleeps when idle, no control) | same as zip |
| Keys | SSM Parameter Store (free, standard tier) | Secret Manager (free tier, then per version) | app secrets box | same as zip |
| Cold start | about 1 s measured here (see below) | 2 to 5 s | wakes from sleep: 30 s or more | slower than zip |
| Packaging limit | **250 MB unzipped**; ours is 211 MiB | none | repository size | 10 GB |
| Fit with this project | needs the vector search to work without a SQLite extension (below) | easiest: the code runs unchanged | forces Streamlit as the only UI, public code and secrets in its dashboard, no control of limits or headers | no benefit over zip for us |

Cloud Run was the original plan and would have run the code unchanged. Lambda wins on the one
requirement that matters for a public endpoint: a bill that cannot grow. Cloud Run bills by
request time, so an attacker's traffic is the owner's bill unless something stops it; on Lambda the
the account's concurrency limit caps parallelism and the traffic alarm trips a breaker that sets it
to 0 (calls are then rejected and not billed). Streamlit Community Cloud was rejected as the public
surface because it cannot set the security headers, the limits or the cache this demo is about; the
chat page runs locally too (`make app`).

A container image on Lambda was rejected because ECR's free tier is temporary and the zip fits.

## Decisions

**A zip, arm64, Python 3.12, built in the Lambda base image** (`scripts/build_lambda.sh`). Wheels are
installed by pip inside `public.ecr.aws/lambda/python:3.12-arm64` from the exact versions in
`uv.lock` (`uv export --only-group lambda`, a runtime-only dependency group: no PDF/DOCX parsers,
watcher or MCP SDK). Test folders, the `hf_xet` downloader and unused onnxruntime tools are removed,
and bytecode is compiled at build time because `/var/task` is read-only. The build fails if the
unzipped size passes 262,144,000 bytes minus a 30 MiB margin. Measured: 211 MiB unzipped (38 MiB of
headroom), 112 MiB zipped; of that the model is 63 MiB, onnxruntime 54 MiB, numpy and its BLAS 43
MiB. Getting there from 244 MiB: Pillow (22 MiB, imported by fastembed for image models only) is
replaced by a stub in `scripts/lambda_stubs/`, and protobuf, numpy's unused submodules and PyYAML's C
extension are left out; a real embedding and the handler were checked in the Lambda image. The zip goes
through S3 (a direct upload is limited to 50 MB), in a bucket that expires objects after 14 days.

**Vector search without sqlite-vec.** Lambda's Python is built without SQLite extension loading
(`enable_load_extension` is absent; checked in the runtime image). `vec0` is an exact scan, so the
build exports the vectors to a numpy matrix (`snapshot.py`) and the store answers nearest-neighbour
queries with one matrix-vector product: the same ranking (tested against `vec0` on the same data),
about 1 ms for 2,530 chunks. The index is opened with `immutable=1` on the read-only file system.
The full local stack keeps using sqlite-vec.

**Quota and cache in DynamoDB, provisioned at 5 read and 5 write units.** The brief said on-demand;
on-demand has no free tier, while 25 provisioned units of each are always free, so a table
provisioned below that can never bill for throughput and fails closed (throttled calls refuse the
question) instead of spending. Items are counters named `<kind>#<scope>#<UTC day>`, incremented with
a conditional write so two requests cannot take the last slot, and expire by TTL. Visitors are
HMAC-SHA256 of address and day under a secret salt: no address is stored, and the hash does not link
a visitor across days. Limits (defaults, environment-tunable): 60 questions and 6 *new* answers per
visitor per day, 2,000 and 100 for everyone. Answers are cached by normalised question and index
fingerprint for 14 days; prepared example answers are baked into the package and cost nothing. Any
storage error means refusal.

**Prepared examples are produced locally, committed, and checked against the index.**
`scripts/build_demo_assets.py --generate-examples` asks the real LLM chain the questions in
`demo/questions.txt` and writes `demo/examples.json` with the fingerprint of the index it used (a
hash of the chunk ids, which hash path and text). CI rebuilds the index from `corpus/` (it is
reproducible: same fingerprint as the local one) and the build fails if the fingerprints differ, so
a stale prepared answer cannot ship. The LLM keys therefore never need to be in GitHub.

**Keys in SSM Parameter Store, read once per container.** Three SecureString parameters (standard
tier) under `/docs-index-demo/`: the Gemini key, the Groq key and the visitor-hash salt. The
function role may read exactly those, through a permissions boundary. Values are registered with the
log scrubber. The app refuses to start with a table but no salt.

**No reserved concurrency (a deviation from the brief).** The account's limit is 10 and Lambda refuses to reserve any of it while the limit is 10 (the unreserved pool must stay at 10 or more). Parallelism is therefore capped by the account limit, not by 2; the cost breaker and the application limits carry the rest. Setting reserved concurrency to 0 (the breaker's action) is allowed. A quota increase was not requested.

**Cost breaker.** A CloudWatch alarm on invocations (3,000 in 5 minutes, ten a second sustained)
publishes to SNS; a 128 MB function subscribed to it sets the demo's reserved concurrency to 0 and
the owner gets an email. A flood is then stopped within minutes at a cost of a few thousand
requests. Without it, ten concurrent callers answering cheap rejections for a month could cost more
than the free tier covers. Restoring service is one CLI command (in the breaker's docstring).

**Deployment by OIDC, least privilege.** `infra/bootstrap.yaml`, applied once by the owner, creates
the deploy role. Its trust policy accepts only `repo:syedanish591@273637040/docs-index@1494252562:ref:refs/heads/main` (GitHub's
immutable subject: owner and repository ids, so a renamed or recreated repository cannot match; the first
deploy failed with the name-based form because this repository already issues immutable subjects), so
pull requests, forks and other branches cannot assume it. Its permissions name this stack's
resources only (`docs-index-demo*`); it can create IAM roles only with the permissions boundary
attached and only under that name prefix, and cannot read the SSM parameters, touch the OIDC
provider or edit the boundary. CI never holds a long-lived key.

**Logs.** 7-day retention, JSON, one event per request. Visitors' questions are logged as a short
hash and a length (`set_query_logging(False)`); chunk ids, files and scores are logged, document
text, prompts, keys and addresses are not (the redaction of ADR 0011 stays on).

## Consequences

- The build insists on 30 MiB of headroom under the 250 MiB limit; past that, a new dependency or a
  larger corpus needs a trade (e.g. downloading the model into `/tmp` at cold start, or a container
  image in ECR).
- Lambda's `Max Memory Used` and timings are measured on the deployed function, not estimated;
  numbers are in the README and PROGRESS.md.
- Function URLs have no throttling of their own and no web application firewall (AWS WAF is paid).
  The protections are application-level counters, the account concurrency limit and the breaker; the residual
  risk is in `docs/security.md`.
- Two deployments exist (local sqlite-vec and Lambda numpy); `tests/test_snapshot.py` keeps their
  results equal.
- Streamlit was dropped: the FastAPI chat page is the one UI, locally and on Lambda.
