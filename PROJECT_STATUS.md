# Project status

_Last updated: 2026-11-30 (IST)_

## Summary
Core product (agent, tools, sandbox, verifier, GitHub Action, security tests) and the benchmark
dataset are built and pass offline tests. Nothing has been run against a live LLM yet.

## Phases
| # | Phase | State | Evidence |
|---|---|---|---|
| 1 | Agent core | ✅ done (offline) | `src/prprobe/agent/`, `llm/`; 17 loop tests, 13 adapter tests |
| 2 | Repository context retrieval | ✅ done | `context/repo.py`, `diff/risk.py`; 21 tests |
| 3 | Tool execution (sandbox) | ✅ done locally; container smoke test runs in CI | `tools/sandbox.py`, `docker/`; 16 tests |
| 4 | GitHub Action | ✅ written; ⏳ not yet run on GitHub | `action.yml`, `.github/workflows/prprobe-*.yml` |
| 5 | Security & adversarial testing | ✅ done (offline) | `tests/test_adversarial.py` (12), threat model doc |
| 6 | Benchmark construction | ✅ 69 PRs labelled (39 bug / 30 clean) | `benchmark/dataset.json`, rubric, labels |
| 7 | Evaluation framework | ✅ done; dry-run on all 69 PRs × 4 configs with a scripted model | `eval/`, `benchmark/run_eval.py` |
| 8 | Ablation experiments | ⛔ blocked — needs `GEMINI_API_KEY` secret | `.github/workflows/benchmark.yml` ready |
| 9 | CI, Docker, CodeQL, Dependabot | ✅ written; ⏳ not yet run on GitHub | `.github/` |
| 10 | Documentation & demo | 🟡 docs written; real screenshots/GIF need a live review | README, `docs/` |
| 11 | Optional GitHub App | ⏸ deferred until the Action is stable | — |
| 12 | Final quality audit | ⏳ pending | — |

## Actual test counts (local, Python 3.13, 2026-11-30)
- `pytest`: **153 passed, 4 skipped** (the 4 skipped are live-provider tests without API keys)
- Coverage: **94%** of `src/prprobe` (2,445 statements)
- `ruff check`, `ruff format --check`, `mypy --strict`: clean
- Not yet run: GitHub Actions CI, Docker sandbox smoke test (no Docker daemon in the build workspace)

## Benchmark progress
- Mined candidates: 1,521 bug, 745 clean (19 repos)
- Labelled: 39 bug (21 high / 18 medium confidence), 30 clean; split 55 held-out / 14 dev
- Static sandbox reports: 69/69 built
- LLM runs: **0** (blocked on API key)

## Known blockers (need the owner)
1. **Repository** `aninditamondal303/prprobe` does not exist yet — the build session cannot create
   repositories in the owner's account. Everything is committed locally and ready to push.
2. **Secrets**: `GEMINI_API_KEY` (and optionally `GROQ_API_KEY`) as Actions secrets.
3. (Later, optional) approval for ~$5–25 of paid Gemini usage if free-tier quotas make the
   4 × 55-PR ablation too slow.

## Decisions made (details in `docs/adr/`)
- Name **PRobe**; Python 3.12+, Pydantic, httpx; no agent framework (ADR 0001)
- Default model Gemini 3.5 Flash-Lite; Groq gpt-oss-120b as second provider (ADR 0002)
- Two trust zones: `pull_request` sandbox + `workflow_run` review (ADR 0003)
- Deterministic verification, precision-first defaults (ADR 0004)
- Ablations as config switches on one agent (ADR 0005)
- Benchmark mined from git history + manual labels (ADR 0006)
- MIT licence; no dashboard; GitHub App deferred

## Next actions
1. Push to GitHub as soon as the repo exists; open phase issues; land code through PRs with CI.
2. Fix anything CI surfaces (Docker smoke test, CodeQL).
3. Run live-provider tests, then dev-split benchmark, then held-out ablations; commit results.
4. Dogfood on a real PR; capture screenshots/GIF; fill README results from committed data.
5. Final audit, resume bullets, interview guide.
