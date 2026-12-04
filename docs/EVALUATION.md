# Evaluation methodology

## Dataset
`benchmark/dataset.json` — 69 historical PRs from 19 public Python repositories:

| | bug | clean | total |
|---|---|---|---|
| Held-out split (reported numbers) | 30 | 25 | 55 |
| Dev split (prompt tuning allowed) | 9 | 5 | 14 |
| **Total** | **39** | **30** | **69** |

Bug labels: 21 high confidence, 18 medium; categories: 27 logic, 9 error handling,
2 dependency, 1 API contract.

Pipeline: `benchmark/mine.py` (SZZ-style mining over git history; 1,521 bug candidates and 745
clean candidates) → manual labelling with `benchmark/LABELING_RUBRIC.md` → `benchmark/build_dataset.py`,
which re-verifies that every ground-truth line is an **added** line of the introducing PR and that
no two examples share a head commit. Labels and justifications live in `benchmark/labels.py`.

All labels were
written by Claude and are open for human review; examples marked `needs_human_review` or `low`
confidence are excluded from headline numbers.

## What the reviewer sees
Exactly what existed while the PR was open: the PR head checkout, the base checkout, the PR diff, and
the squash/merge commit message as a stand-in for the PR description. Fix commits, later history
and labels are never available to the agent.

## Configurations (one change at a time)
| | context tools | sandbox tools | self-critique |
|---|---|---|---|
| `diff_only` | – | – | – |
| `context` | ✓ | – | – |
| `tools` | ✓ | ✓ | – |
| `full` | ✓ | ✓ | ✓ |

Same model, temperature (0.1), prompts, budgets, verifier and dataset in every configuration.

**Benchmark sandbox:** ruff, bandit, dependency diff and OpenAPI diff, precomputed once per PR
(`benchmark/sandbox_reports/`). **Tests are not executed for benchmark PRs**: reconstructing
historical environments for 19 projects is out of scope, so experiment 3 measures linters/static
analysis only. This limitation is reported with the results.

## Metrics
- **Match**: a finding on a ground-truth file within ±3 lines of a ground-truth line.
- **Bug-catch rate** = bug PRs with ≥ 1 matching finding / bug PRs (with a 95% Wilson interval).
- **Recall** = caught bugs / bugs (equal to the catch rate here: one labelled bug per PR).
- **Precision** = matching findings / all posted findings across bug and clean PRs. Unmatched
  findings on bug PRs count as false positives, so precision is conservative.
- **F1** = 2PR / (P + R).
- **False-positive rate on clean PRs** = clean PRs with ≥ 1 posted finding / clean PRs.
- **Cost per PR** = list-price cost (USD) of all LLM calls, even when the free tier was used.
- **Latency per PR**, **tool calls per PR**, **findings by severity**, **findings rejected during verification**.

Every percentage is reported next to its numerator and denominator. No significance claims are
made: with ~25–30 bug PRs in the held-out split, intervals are wide.

## Reproducing
```bash
pip install -e .
python benchmark/run_eval.py reports --split all            # static analyser reports (no LLM)
GEMINI_API_KEY=... python benchmark/run_eval.py review --split heldout
python benchmark/run_eval.py score --split heldout
```
Or run the **Benchmark** workflow (`workflow_dispatch`). Runs are resumable and stop cleanly on
HTTP 429 so free-tier quotas can be spread across days.
