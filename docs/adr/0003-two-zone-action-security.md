# ADR 0003 — Two trust zones: `pull_request` sandbox job + `workflow_run` review job

**Status:** accepted · 2026-11-30

## Context
Running tests means executing untrusted PR code. The LLM key and a token that can comment must
never be reachable from that code, including for PRs from forks. A GitHub-hosted runner is a
fresh VM per job but is not a security boundary against code running in the same job.

## Decision
1. **Sandbox job** (`on: pull_request`, `permissions: contents: read`, no secrets): checks out the
   PR with `persist-credentials: false`, then runs analysers inside
   `docker run --network none --read-only --cap-drop ALL --security-opt no-new-privileges
   --pids-limit --memory` as a non-root user, with a scrubbed environment and per-process rlimits.
   Dependency installation (which needs network) is a separate container step that still has no secrets.
2. **Review job** (`on: workflow_run`, runs the workflow file from the default branch only):
   holds the LLM key and `pull-requests: write`. It never executes PR code: the PR head is checked
   out only as data for read-only tools, and the sandbox report is size-capped, schema-validated
   (`extra="forbid"`) and wrapped as untrusted text.
3. The PR number is resolved from the **trusted** `workflow_run.head_sha` via the API, not from the
   artifact; the review is skipped if the PR head moved.
4. Reviews are posted with `event: COMMENT` only (never approve / request changes).

## Alternatives considered
- `pull_request_target` with checkout of PR code: the classic "pwn request" pattern — rejected.
- One job running tests in Docker next to the secret: a container escape or a mis-mounted
  socket would expose the key — rejected.
- Letting the agent request arbitrary test runs at review time: needs a round trip to an
  untrusted zone; deferred (see "Future work").

## Consequences
+ Fork PRs are safe by construction; secrets never coexist with PR code.
− The agent cannot choose *which* commands execute; it chooses which sandbox results to inspect.
  The battery itself is selected deterministically from the changed files.
