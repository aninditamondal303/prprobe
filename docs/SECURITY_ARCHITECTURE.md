# Security architecture and threat model

## Assets
1. The LLM API key and the GitHub token that can post reviews.
2. The integrity of the review: what is posted, where, and whether real bugs get suppressed.
3. The runner and the repository it reviews.

## Attacker
Anyone who can open a pull request, including from a fork. They control the code, tests, file
names, PR title/body, commit messages, dependency manifests, and therefore anything analysers print.

## Controls

| Threat | Control | Where |
|---|---|---|
| PR code steals secrets | PR code runs only in the **sandbox** workflow (`pull_request`): no secrets exist there, token is `contents: read`, checkout uses `persist-credentials: false` | `action.yml`, `.github/workflows/prprobe-sandbox.yml` |
| PR code escapes to the host or network | Analysers run in `docker run --network none --read-only --cap-drop ALL --security-opt no-new-privileges --pids-limit --memory --cpus` as UID 10001; children get a scrubbed env and rlimits (CPU, file size, address space) | `action.yml`, `docker/sandbox.Dockerfile`, `tools/sandbox.py` |
| PR modifies the privileged workflow | The review job uses `workflow_run`, which always runs the workflow file and action from the **default branch** | `.github/workflows/prprobe-review.yml` |
| Spoofed artifact points the review at another PR | PR number is resolved from the trusted `workflow_run.head_sha` via the API; review is skipped if the PR head moved | `cli.py: cmd_resolve`, `--expected-head-sha` |
| Malicious sandbox report | Size cap (2 MB), strict schema with `extra="forbid"`, version check, head-SHA check; contents are wrapped as untrusted text | `tools/report.py` |
| Prompt injection in code/PR text/tool output | Fixed system prompt (no PR text interpolated); all PR-derived text wrapped in nonce-delimited untrusted blocks that cannot be forged; invisible/bidi characters stripped; injection phrases logged as security events | `security/untrusted.py`, `agent/loop.py` |
| Injection makes the model misuse tools | The model has **no** shell, network, env, or write tools. Tools are allowlisted; arguments are Pydantic models with `extra="forbid"`; unknown tools are rejected and logged | `tools/registry.py`, `tools/agent_tools.py` |
| Reading secrets from the checkout | Path confinement (no absolute paths, `..`, symlink escapes), deny-list for `.env*`, keys, `.netrc`, `.npmrc`, `.git/`; binary and >1 MB files refused | `context/repo.py` |
| ReDoS via search patterns | Pattern length cap, nested-quantifier rejection, per-line length cap, search deadline, tool timeout | `context/repo.py`, `tools/registry.py` |
| Secrets in logs or prompts | Redaction of known token formats and of any env var whose name looks secret, applied to tool output, logs and CLI errors | `security/redact.py`, `logs.py` |
| Injection manipulates findings (e.g. comment on unchanged lines, fake "verified" bugs) | Deterministic verifier: path in diff, line must be added, anchor must match, verified_bug requires real sandbox evidence; final guard before publishing | `agent/verifier.py`, `review/publish.py` |
| Review comments used for spam/phishing | Model text is HTML-escaped, @-mentions broken, code fences cannot be escaped, hidden markers cannot be forged; reviews are `COMMENT` only | `review/render.py` |
| Runaway cost | Step, token, cost and wall-clock budgets; free-tier 429 handling | `config.py`, `agent/loop.py` |
| Excessive token permissions | Sandbox: `contents: read`. Review: `contents: read`, `pull-requests: write`, `actions: read` (artifact download). No `contents: write`. | workflows |

## Residual risks (documented, not solved)
- **Dependency installation** in the sandbox has network access (to fetch packages) and executes
  the PR's build backend. It has no secrets, but it can consume runner minutes or reach the
  internet. Disable with `install-deps: false`.
- **Prompt injection can still reduce recall**: a PR can try to talk the model out of reporting a bug.
  Controls ensure injection cannot cause unsafe actions or bogus comments, but cannot guarantee
  detection. Injection attempts are surfaced as security events in the logs.
- **Container isolation** relies on Docker on a GitHub-hosted VM; a kernel or Docker escape would
  reach the sandbox job's VM, which still holds no secrets.
- The base image tag (`python:3.12-slim`) is pinned by tag, not digest; Dependabot watches it.

## CodeQL findings on `action.yml`
- *Code injection* (expressions interpolated into `run:`): fixed by passing values through `env:`.
- *Checkout of untrusted code in a non-privileged context* (3 alerts): intentional. The sandbox
  checkout exists so analysers can run on the PR — in a job with no secrets and inside the
  network-less container. The two review-job checkouts are read as data only; nothing from them is
  installed or executed, and credentials are not persisted. These alerts are expected for this
  design and can be dismissed as "won't fix" with this rationale.
