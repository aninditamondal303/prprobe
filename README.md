# PRobe

**An evidence-first, tool-using AI pull request reviewer that stays silent when it has nothing useful to say.**

PRobe is a reusable GitHub Action. On every pull request it ranks the changed files by risk,
investigates them with explicit tools (symbol lookup, call sites, related tests, the base version,
sandboxed linters and security scanners), proposes findings, and then **verifies every finding
deterministically** against the real diff before posting. Untrusted PR code never runs next to
the LLM key.

[![CI](https://github.com/aninditamondal303/prprobe/actions/workflows/ci.yml/badge.svg)](https://github.com/aninditamondal303/prprobe/actions/workflows/ci.yml)
[![CodeQL](https://github.com/aninditamondal303/prprobe/actions/workflows/codeql.yml/badge.svg)](https://github.com/aninditamondal303/prprobe/actions/workflows/codeql.yml)

> **Status (2026-12-04):** core agent, sandbox, GitHub Action, security tests and the benchmark
> dataset are implemented; CI, CodeQL and the sandbox container test are green on GitHub
> (see [PROJECT_STATUS.md](PROJECT_STATUS.md)).
> Live-model benchmark and ablation numbers are **not yet measured**; they will be added here
> from real runs only.

---

## Why

AI reviewers are easy to build and hard to trust: most send a diff to a model and post whatever
comes back. That produces confident comments about unchanged lines, generic style advice, and bugs
that do not exist — so developers learn to ignore them. PRobe's design goal is the opposite trade-off:

- **Evidence over opinion** — the agent must point at an added line, quote it, and give a concrete
  failure scenario; tool output (failing tests, analyser hits) is required to call something a *verified* bug.
- **Precision over recall** — severity ≥ medium, confidence ≥ 0.7, no style comments, ≤ 8 comments,
  duplicates suppressed, and nothing posted if nothing survives.
- **Measured, not claimed** — a historical-bug benchmark with clean PRs and four ablations.
- **Safe on forks** — two trust zones; PR content is always treated as untrusted data.

## Key features

| | |
|---|---|
| Tool-calling agent | Explicit loop: plan → choose tools → observe → iterate → `submit_review`. Native function calling for Gemini and any OpenAI-compatible API (Groq). |
| Structured tool registry | Allowlisted tools with Pydantic argument schemas (`extra="forbid"`), timeouts, output caps, redaction, JSON-lines logs of every call. |
| Repository context | Path-confined reads, regex/literal search, Python symbol index (`ast`), call sites, related tests, enclosing function, base-version reads. |
| Sandboxed analysis | ruff (bug rules), bandit, pytest on related tests (head vs base), dependency diff, OpenAPI breaking-change diff (uses [API Sentinel](https://github.com/aninditamondal303/API-Sentinel) when installed). |
| Large PRs | Deterministic risk ranking, file/diff budgets, hunk-boundary chunking that keeps related files together, cross-file `get_file_diff`. |
| Verification | Added-line check, anchor matching with ±5-line relocation, thresholds, evidence-gated `verified_bug`, de-duplication, LLM self-critique with a fail-safe. |
| Budgets | Max steps, input/output tokens, list-price cost, wall-clock timeout, max files, max diff lines, max comments. |
| Observability | Token, cost, latency, tool-call, rejection and security-event telemetry in logs, the job summary and an uploaded result artifact. |

## Architecture

```mermaid
flowchart LR
  subgraph U["Untrusted zone · pull_request · no secrets · read-only token"]
    A[PR head checkout] --> B["Docker sandbox<br/>--network none · read-only · non-root"]
    B --> C["ruff · bandit · pytest(head vs base)<br/>deps diff · OpenAPI diff"]
    C --> D[(report.json artifact)]
  end
  subgraph T["Trusted zone · workflow_run (default-branch workflow) · LLM key · pull-requests: write"]
    E["resolve PR from trusted head SHA"] --> F["PR head + base checkout<br/>(read as data, never executed)"]
    D -. "validated, size-capped,<br/>wrapped as untrusted" .-> G
    F --> G["Agent loop<br/>risk ranking · chunking · tools"]
    G --> H["Deterministic verifier"] --> I["Self-critique"] --> J{"anything left?"}
    J -- yes --> K["One COMMENT review<br/>inline findings"]
    J -- no --> L["Stay silent<br/>(job summary only)"]
  end
```

### Agent execution workflow
1. Parse the diff; skip excluded/binary/deleted files; rank the rest by risk signals (auth, SQL, exec,
   crypto, concurrency, error handling, I/O, dependency and API files); apply file and line budgets.
2. Chunk the selected diff at hunk boundaries, keeping a module and its tests together.
3. For each chunk, start a session with the fixed system prompt and the untrusted, nonce-wrapped
   PR description, file list, sandbox status and diff.
4. The model calls tools; each call is validated, executed with limits, redacted, logged and fed
   back as an untrusted observation. Near the step/token/cost/time budget the agent may only submit.
5. `submit_review` returns schema-validated findings → deterministic verifier → self-critique →
   de-duplicated against existing PR comments → one review, or silence.

## Security architecture
See [docs/SECURITY_ARCHITECTURE.md](docs/SECURITY_ARCHITECTURE.md) for the full threat model. In short:

- PR code executes **only** in the secrets-free sandbox job, inside a network-less, read-only,
  capability-free container with resource limits and a scrubbed environment.
- The review job runs the default-branch workflow via `workflow_run`, never executes PR code, resolves
  the PR from the trusted event SHA, and validates the sandbox report as untrusted.
- The model has no shell, network, environment or write tools; file access is confined to the
  repository with a deny-list for secrets.
- PR text and tool output are wrapped in unforgeable nonce delimiters; injection attempts are logged.
- Posted text is sanitised (no HTML, no @-mentions, no fence breakouts, no forged markers);
  reviews are always `COMMENT`, never approve/request changes.
- Adversarial tests cover injection via code comments, strings, PR descriptions, commit messages,
  file names and tool output, plus attempts to read env/secrets, run commands, tamper with arguments,
  escape the repository and manipulate findings ([tests/test_adversarial.py](tests/test_adversarial.py)).

## Benchmark methodology
69 historical PRs from 19 public Python repositories (39 bug-introducing, 30 clean), mined from git
history with an SZZ-style blame miner and labelled by hand against a written rubric. Every
ground-truth line is mechanically checked to be an added line of the introducing PR; the agent only
sees what existed while the PR was open. Details: [docs/EVALUATION.md](docs/EVALUATION.md),
[benchmark/LABELING_RUBRIC.md](benchmark/LABELING_RUBRIC.md).

## Evaluation results
**Not yet measured.** The benchmark needs a real LLM key (repository secret) and runs in GitHub
Actions. This section will contain only numbers from real runs, each with its counts and denominators.

Offline sanity facts that *are* measured (no LLM involved):
- The static sandbox (ruff/bandit) reports an item within ±3 lines of a ground-truth line for
  **5 of 39** labelled bugs. Only some of those items describe the actual defect (e.g. the
  undefined `validated_attrs` in DRF #2215); others are unrelated nearby warnings. Linters alone
  are therefore a weak bug detector on this set, which is what the ablations are meant to quantify.
- The whole benchmark pipeline runs end-to-end with a scripted model on all 69 PRs × 4 configurations.

## Ablation results
**Not yet measured** (same reason). Planned configurations: diff only → + repository context →
+ sandbox tools → + self-critique ([ADR 0005](docs/adr/0005-ablation-design.md)).

## Cost and latency
Cost is computed at list price from provider-reported token counts (Gemini 3.5 Flash-Lite:
$0.30 / $2.50 per 1M input/output tokens, read 2026-11-30). Default per-review budget: $0.25.
Measured cost and latency per PR will be reported with the benchmark.

## Installation

1. Add an LLM key as a repository secret: `GEMINI_API_KEY` (or `GROQ_API_KEY`).
2. Copy the two workflows from [`examples/workflows/`](examples/workflows):
   - `prprobe-sandbox.yml` — runs on `pull_request`, **no secrets**.
   - `prprobe-review.yml` — runs on `workflow_run` with the key and `pull-requests: write`.
3. Optionally add `.prprobe.yml` on the default branch (see [examples/.prprobe.yml](examples/.prprobe.yml)).

```yaml
# .github/workflows/prprobe-review.yml (excerpt)
on:
  workflow_run:
    workflows: ["PRobe sandbox"]
    types: [completed]
permissions:
  contents: read
  pull-requests: write
  actions: read
jobs:
  review:
    if: github.event.workflow_run.event == 'pull_request'
    runs-on: ubuntu-latest
    steps:
      - uses: aninditamondal303/prprobe@v1   # pin to a commit SHA
        with:
          mode: review
          gemini-api-key: ${{ secrets.GEMINI_API_KEY }}
```

### Configuration options (Action inputs)
| input | default | meaning |
|---|---|---|
| `mode` | — | `sandbox` or `review` |
| `provider` / `model` | `gemini` / `gemini-3.5-flash-lite` | LLM provider and model (`groq` / `openai/gpt-oss-120b` also supported) |
| `max-steps` | 12 | tool-calling steps per diff chunk |
| `max-cost-usd` | 0.25 | hard list-price budget per review |
| `max-input-tokens` | 300000 | hard input-token budget per review |
| `max-files` | 25 | changed files analysed (highest risk first) |
| `max-comments` | 8 | comments posted |
| `severity-threshold` | `medium` | minimum severity posted |
| `min-confidence` | 0.7 | minimum confidence posted |
| `enabled-tools` | `ruff,bandit,pytest,deps,openapi` | sandbox analysers |
| `install-deps` | `true` | install the PR's Python deps inside the sandbox so tests can run |

`.prprobe.yml` (read from the **base** branch, so a PR cannot relax its own review) can also set
`exclude_globs`, `allow_style`, `temperature` and other fields of `ReviewConfig`. Action inputs
take precedence over the file.

### Local use
```bash
pip install -e ".[dev]"
export GEMINI_API_KEY=...
prprobe local --base origin/main --head HEAD          # review a local branch
prprobe sandbox --head . --diff pr.diff --out r.json  # analysers only (no LLM)
```

## Technology stack
Python 3.12 · Pydantic v2 · httpx · unidiff · PyYAML (4 runtime dependencies, pinned) · pytest ·
respx · ruff · mypy --strict · Docker · GitHub Actions · CodeQL · Dependabot.
Why no agent framework: [ADR 0001](docs/adr/0001-language-and-stack.md).

## Limitations
- Deep analysis is Python-first; other languages get diff-level review and read-only context.
- The agent chooses which sandbox results to inspect, but cannot request new executions at review
  time (that would need a round trip to the untrusted zone) — [ADR 0003](docs/adr/0003-two-zone-action-security.md).
- Benchmark PRs are reviewed without running their tests (historical environments are not rebuilt).
- Prompt injection can still lower recall; controls prevent unsafe actions and bogus comments, not misses.
- Free-tier quotas are small; benchmark runs are resumable and paced.

## What did not work and why
Recorded as it happens during development:
- **`simplify_schema` dropped a field named `title`.** Function-calling APIs reject the JSON-schema
  `title` keyword, and the first version stripped every key called `title` — including the
  finding's `title` *property*. A unit test caught it; the walker now distinguishes property
  names from schema keywords.
- **JSON OpenAPI files were not detected** because detection assumed YAML-style line starts.
- **pytest summaries were not parsed in the container**: `pytest -q` prints `1 failed in 0.12s`
  without the `====` banner the parser expected. The CI smoke test exposed it (PR #17).
- **GitHub Models** would have been the natural free LLM for an Action, but it was retired on 2026-07-30.

## Future improvements
- Agent-requested targeted test runs via a second sandbox round trip.
- Tree-sitter symbol indexes for TypeScript/Java/Go.
- Running benchmark PRs' tests in rebuilt environments; larger benchmark with human-confirmed labels.
- Optional GitHub App (webhooks, installation tokens, review history) after the Action is stable.

## Contributing
See [CONTRIBUTING.md](CONTRIBUTING.md). Security issues: see [SECURITY.md](SECURITY.md).

## License
MIT — see [LICENSE](LICENSE).
