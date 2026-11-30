# Competitive research (read 2026-11-30)

This is a summary of public material, not a hands-on benchmark of these products. PRobe does not
copy any proprietary implementation and makes no claims about these tools' accuracy.

| | CodeRabbit | Qodo (and open-source PR-Agent) | PRobe |
|---|---|---|---|
| Delivery | Hosted GitHub/GitLab/Bitbucket app, IDE and CLI | Hosted platform; PR-Agent is a self-hostable open-source agent (AGPL-3.0), now community-maintained | Reusable GitHub Action (self-hosted on your runners), MIT |
| Context | Describes a multi-stage pipeline with a "context engine", a code graph of symbol definitions, related PRs, and static analysers | `/review`, `/improve`, `/describe`, `/ask` commands; hosted tiers add static analysis for selected languages | Explicit tool calls over the PR head: symbol lookup, call sites, related tests, base version, sandboxed analyser results |
| Output | Summaries, walkthroughs, diagrams, inline comments, chat | Descriptions, review, code suggestions, chat | Only verified inline findings; silent when nothing survives verification |
| Evaluation | Marketing case studies | Not published as a reproducible benchmark | Public, reproducible historical-bug benchmark with ablations and failure analysis in this repo |

## What they do well
- **Breadth and polish**: summaries, diagrams, chat follow-ups, path-scoped instructions, IDE integration.
- **Context engineering at scale**: code graphs, related-PR retrieval and learned team preferences.
- **Zero setup** for hosted apps (no secrets to manage, no runner minutes).

## Limitations a user may care about
- Hosted reviewers process code on the vendor's infrastructure; self-hosting PR-Agent requires
  operating it and its licence is AGPL.
- Their internal precision/recall on historical bugs is not reproducible from public data.
- Review volume (summaries, many suggestions) can be noisy for teams that want only blocking issues.

## Where PRobe differs (and where it does not compete)
1. **Transparent agent**: every tool call is logged with arguments, duration and result summary;
   the loop, tools and verifier are small enough to audit.
2. **Measured, not claimed**: a historical-bug benchmark with clean PRs for false positives and four
   ablations (diff only → context → tools → self-critique), reported with raw counts.
3. **Security model for fork PRs**: untrusted code only runs in a secrets-free, network-less container;
   the LLM job never executes PR code and treats all PR content and tool output as untrusted.
4. **Precision-first and cost-aware**: deterministic line/anchor verification, confidence and severity
   thresholds, per-review token/cost budgets, and list-price cost reporting.

PRobe does **not** try to match their feature breadth (summaries, chat, IDE plugins, multi-language
deep analysis). Deep analysis is Python-first.

## Sources
- CodeRabbit architecture and context engineering: docs.coderabbit.ai/overview/architecture, coderabbit.ai/blog/the-art-and-science-of-context-engineering
- PR-Agent: github.com/The-PR-Agent/pr-agent, docs.qodo.ai/qodo-documentation/qodo-merge/pr-agent
