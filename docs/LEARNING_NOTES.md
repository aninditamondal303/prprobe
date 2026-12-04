# Learning notes

Beginner-friendly but technically precise explanations of each component, written so you can
defend every design decision in an interview. Each section: problem → how it works → why this
choice → alternatives → trade-offs → failure modes → how it is tested.

---

## 1. The agent loop (`src/prprobe/agent/loop.py`)

**Problem.** A single "here is a diff, find bugs" prompt cannot look anything up. Real reviewers
open other files, check callers and run tests before commenting.

**How it works.** The loop sends the model a system prompt, the PR context and a list of tool
specifications. The model replies either with text or with one or more *tool calls* (a name plus
JSON arguments). We execute each call, append the result as a `tool` message, and call the model
again. The loop ends when the model calls `submit_review`, or when a budget (steps, tokens, cost,
time) runs out. On the last allowed step we only offer `submit_review`, so the model must finish.

**Why.** Native function calling gives structured arguments we can validate, instead of parsing
free text. Writing the loop ourselves (≈300 lines) keeps it auditable and lets us test every branch
with a scripted fake model.

**Alternatives.** LangChain/LlamaIndex agents (heavier, hide the loop), a single-shot prompt
(cheap, no evidence), a fixed pipeline with no model choice (cheaper, less adaptive).

**Trade-offs.** More LLM calls (cost, latency) in exchange for evidence. Budgets cap the downside.

**Failure modes.** Model never submits (two nudges, then salvage JSON from text or give up);
malformed arguments (returned as a tool error so the model can retry); provider errors (recorded,
review continues with other chunks); budget exhaustion (forced submit).

**Tests.** `tests/test_agent_loop.py` (17 tests) using `FakeProvider` scripts.

## 2. Provider adapters (`src/prprobe/llm/`)

**Problem.** Gemini and OpenAI-compatible APIs (Groq) use different wire formats for messages and
tool calls.

**How.** A neutral `Message`/`ToolCall`/`ToolSpec` model; each adapter translates to/from its wire
format. Gemini 3.x requires replaying the model's exact `parts` (including `thoughtSignature`) when
continuing a function-calling conversation, so assistant turns keep the raw provider payload.
`simplify_schema` inlines `$ref`s and drops schema keywords function-calling APIs reject.

**Why hand-written.** Two small adapters are easier to audit than a gateway library inside a CI job
that holds secrets (supply-chain surface).

**Failure modes.** 429/5xx → bounded retries with backoff and `Retry-After`; 4xx → immediate error;
the API key is sent in a header (never the URL) and never appears in errors.

**Tests.** `tests/test_llm_adapters.py` with `respx` HTTP mocks; `tests/test_live_providers.py` for real calls (manual workflow).

## 3. Tool registry (`src/prprobe/tools/registry.py`, `agent_tools.py`)

**Problem.** The model must only be able to do safe things, with validated arguments, bounded cost,
and a log of everything it did.

**How.** Each tool = name + description + Pydantic argument model (`extra="forbid"`) + handler +
group (context / exec / final). `execute()` rejects unknown tools, validates arguments, runs the
handler with a timeout, redacts secrets, truncates output, wraps it as untrusted text, detects
injection phrases, and returns a `ToolCallRecord` (tool, sanitised args, duration, summary, ok/error).

**Why.** Allowlisting + schema validation turns "the model asked for X" into "X is one of a few
safe, typed operations".

**Tests.** `tests/test_registry_and_tools.py`.

## 4. Repository context (`src/prprobe/context/repo.py`)

**Problem.** Give the agent surrounding code without letting it read secrets or escape the repo.

**How.** `resolve()` rejects absolute paths, `..`, NUL bytes, symlink escapes and a deny-list
(`.env*`, keys, `.netrc`, `.git/`...). Python symbols come from the standard `ast` module (parsing
never executes code). Callers and tests are found with bounded regex searches.

**Alternatives.** Embeddings/vector search (needs an index service; less precise for "who calls
X?"), tree-sitter (multi-language, extra dependency — future work), LSP servers (heavy).

**Tests.** `tests/test_repo_context.py` (traversal, symlink, deny-list, ReDoS, binary/large files).

## 5. Risk ranking and chunking (`src/prprobe/diff/risk.py`)

**Problem.** Large PRs exceed budgets; not all files deserve equal attention.

**How.** A deterministic score from path signals (auth, db, API, dependency, CI files) and content
signals in changed lines (auth, SQL, exec, crypto, concurrency, error handling, I/O), saturating
with size, down-weighted for docs/tests. Selected files are packed into token-bounded chunks at
hunk boundaries, keeping a module next to its tests.

**Why deterministic.** Cheap, explainable, reproducible across ablations. LLMs are used only where
reasoning adds value.

**Tests.** `tests/test_risk.py`.

## 6. Sandbox (`src/prprobe/tools/sandbox.py`, `docker/`, `action.yml`)

**Problem.** Running tests means executing attacker-controlled code.

**How.** Separate `pull_request` job without secrets; analysers run inside Docker with no network,
read-only root FS, dropped capabilities, no-new-privileges, PID/memory/CPU limits, non-root user.
Inside, every command is a fixed argv (no shell), with a scrubbed environment and rlimits. Pytest
runs related tests on head and, on failure, on base to separate regressions from pre-existing failures.

**Why two workflows.** `workflow_run` runs the default-branch workflow with secrets, so a PR can't
edit it, and PR code never shares a machine with the key.

**Tests.** `tests/test_sandbox.py` (env scrubbing, timeouts, real ruff/bandit/pytest, deps/OpenAPI
diffs, report validation) and the CI container smoke test (`scripts/sandbox_smoke.sh`) which also
proves the network is unreachable.

## 7. Verification (`src/prprobe/agent/verifier.py`) and self-critique

**Problem.** Models hallucinate line numbers, comment on unchanged code, and over-report.

**How.** Deterministic checks (path in diff, added line, anchor text match, thresholds, evidence-gated
"verified", duplicates, cap), then a second LLM pass that sees each finding with its code and keeps
or drops it. If the critic fails, only findings with confidence ≥ 0.85 survive.

**Why.** Deterministic checks cannot be talked out of their rules by prompt injection.

**Tests.** `tests/test_verifier.py`, critique tests in `tests/test_agent_loop.py`.

## 8. Publishing (`src/prprobe/review/`)

One `COMMENT` review with inline comments on `side: RIGHT` lines, a hidden fingerprint per finding
for cross-run de-duplication, a final guard that the line is an added line, and a one-by-one
fallback if GitHub rejects the batch (HTTP 422). Model text is sanitised.
**Tests.** `tests/test_github_publish.py`.

## 9. Benchmark and evaluation (`benchmark/`, `src/prprobe/eval/`)

**Problem.** "It finds bugs" is a claim; we need numbers with denominators.

**How.** SZZ-style mining: for each fix PR, `git blame` the lines it changed to find the PR that
introduced them; keep pairs where the blamed text is an added line of that PR. Then manual labelling
with a rubric (real observable defect, introduced by the PR, visible in its diff, reviewable without
hindsight). Clean PRs: never touched by later fix PRs and ≥ 18 months old. Seeded hash split into
dev/held-out. Location matching (±3 lines) for scoring; Wilson intervals for the catch rate.

**Pitfalls handled.** Leakage (agent never sees fix commits), duplicates (unique head commits),
SZZ noise (manual review), conservative precision (unmatched findings count as FPs).

**Tests.** `tests/test_eval_metrics.py`, `tests/test_eval_runner.py`.
