# Contributing

1. Open an issue describing the bug or change.
2. Branch from `main` (`feat/...`, `fix/...`), keep commits small and focused.
3. Run the checks locally:
   ```bash
   pip install -e ".[dev,sandbox]"
   ruff check src tests && ruff format --check src tests
   mypy
   pytest -o addopts="" -q
   ```
4. Open a PR linking the issue. CI (lint, types, tests on 3.12/3.13, sandbox container smoke test,
   CodeQL) must be green before merge. PRobe reviews its own PRs.

Ground rules
- No new runtime dependency without an ADR in `docs/adr/`.
- Anything that touches PR content must treat it as untrusted (see `docs/SECURITY_ARCHITECTURE.md`).
- Never commit secrets; `.env` is git-ignored.
- Benchmark numbers in docs must come from committed result files.
