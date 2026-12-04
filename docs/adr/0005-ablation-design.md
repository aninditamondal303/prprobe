# ADR 0005 — Ablations are configuration switches on the same agent

**Status:** accepted · 2026-11-30

| Experiment | enable_context_tools | enable_exec_tools | enable_self_critique |
|---|---|---|---|
| 1 Diff only | false | false | false |
| 2 + Context | true | false | false |
| 3 + Tools | true | true | false |
| 4 + Self-critique | true | true | true |

The same prompts, model, temperature, budgets, verifier and dataset are used in all four. In the
diff-only configuration the only tool is `submit_review`. Sandbox reports for benchmark PRs are
computed once and shared by experiments 3 and 4.
