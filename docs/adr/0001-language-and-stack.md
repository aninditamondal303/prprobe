# ADR 0001 — Python, Pydantic, httpx; no agent framework

**Status:** accepted · 2026-11-30

## Context
The reviewer must run inside a GitHub Action, analyse Python code deeply, call LLM APIs with tool
calling, and be easy to audit for security.

## Decision
- **Python 3.12+**: the deep-analysis target is Python (ast, ruff, bandit, pytest), and the
  ML/AI hiring audience reads Python.
- **Pydantic v2** for every boundary: tool arguments (`extra="forbid"`), findings, config, sandbox report.
- **httpx** with small hand-written provider adapters (~150 lines each) instead of an agent
  framework or a multi-provider gateway library.
- **unidiff** for diff parsing, **PyYAML** for config. Four runtime dependencies, pinned exactly.

## Alternatives considered
- LangChain / LlamaIndex / provider SDKs: faster to start, but large dependency trees (supply-chain
  surface inside a CI job that holds secrets) and they hide the agent loop this project exists to show.
- LiteLLM-style gateway: convenient, but heavy and unnecessary for two providers.

## Consequences
+ The whole agent loop, tool registry and verification are readable in < 1,000 lines.
+ Provider wire formats are tested directly with recorded-shape mocks.
− New providers need an adapter (OpenAI-compatible ones are a config change).
