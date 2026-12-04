# Benchmark labelling rubric

Every example in `benchmark/dataset.json` was checked by hand against this rubric. Candidates
come from `benchmark/mine.py` (SZZ-style blame mining), and a mined candidate is **never**
accepted automatically: a later change to a line does not by itself mean the earlier line was a bug.

> **Who labelled:** the labels were produced by Claude (the AI assistant that built this project)
> by reading both diffs and the surrounding code, then recorded with a written justification.
> Anything with `label_confidence: low`, or flagged `needs_human_review: true`, is waiting for
> human review and is excluded from headline metrics until confirmed.

## Bug-introducing PR (`kind: bug`)

All of these must hold:

1. **Real defect.** The fixing PR fixes behaviour that users or tests could observe: a wrong
   result, a crash/exception, a security weakness, a hang or resource leak, or an API/contract
   break. Refactors, type-annotation-only fixes, lint fixes, doc fixes, test-only fixes and
   performance tuning without wrong behaviour are **rejected**.
2. **Introduced by this PR.** The faulty behaviour did not exist before the introducing PR's base
   commit and came from lines that PR added or changed. Lines that were only moved, or
   pre-existing bugs that the PR happened to touch, are rejected.
3. **Visible in the diff.** At least one ground-truth line is an ADDED line of the introducing
   PR's diff (new-file line numbers at the PR head). That is the line a reviewer would comment on.
4. **Explainable without hindsight.** A careful reviewer looking only at the introducing PR and
   the repository at that time could plausibly notice the problem. Bugs that depend only on later
   code or on a later upstream release are rejected (they are not reviewable at PR time).

Recorded fields: repository, PR number and URL, base/head/merge commits, fixing PR and commit,
bug category, file, ground-truth line(s), explanation, label confidence.

### Label confidence

| level | meaning |
|---|---|
| `high` | The fixing PR explicitly says it fixes a regression / bug from the introducing PR, **or** the causal link is unambiguous from the two diffs, and the failure scenario is concrete. |
| `medium` | The defect is real and introduced by the PR, but the fix also changed other things, or the exact line is one of several plausible ones. |
| `low` | Plausible but debatable (e.g. behaviour change that maintainers later reverted for compatibility). Flagged `needs_human_review` and excluded from headline metrics. |

## Clean PR (`kind: clean`)

A clean PR is used to measure false positives. All of these must hold:

1. Its added non-test Python lines were never later removed or modified by a PR whose title
   looks like a fix (checked mechanically by the miner).
2. It is at least 18 months old at mining time (time for bugs to surface).
3. It changes source code (not only docs/tests/CI) and is of reviewable size (≤ 600 changed lines).
4. Manual skim finds no obvious defect.

Clean labels mean "no *known* relevant bug", not "proven bug-free". Findings on clean PRs are
counted as false positives, which makes the reported precision conservative.

## Matching predictions to ground truth (used by the evaluator)

A finding **catches** a bug when it is on the ground-truth file and within ±3 lines of a
ground-truth line. Location matching is deterministic and reproducible but can over-credit a
finding that points at the right line for the wrong reason; this limitation is reported
alongside the results.

## Leakage and reproducibility rules

- The reviewer only sees what existed when the PR was open: the PR head and its base. The fixing
  commit, its message and later history are never shown to the agent.
- The commit message of the introducing PR is used as the PR description (the original PR body
  is not available offline); fix references are never included.
- Each PR appears at most once. Backport duplicates are removed.
- `split: dev` examples may be used to tune prompts. `split: heldout` examples are only used for
  the reported numbers. The split is fixed by a seeded hash of `repo#pr` and stored in the dataset.
