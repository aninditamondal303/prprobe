# ADR 0006 — Benchmark from git history (SZZ-style) with manual labels

**Status:** accepted · 2026-11-30

## Context
The review sandbox cannot use the GitHub REST API for arbitrary public repositories, but `git
clone` of public repositories works. PR numbers are recoverable from squash-merge titles
`(#123)` and merge commits `Merge pull request #123`.

## Decision
Mine candidates with `benchmark/mine.py` (blame the lines a fix PR changed back to the PR that
added them), then accept/reject each candidate by hand using `benchmark/LABELING_RUBRIC.md`.
Clean PRs are PRs whose added lines were never later modified by a fix-like PR and that are
≥ 18 months old. A seeded hash assigns `dev` / `heldout` splits.

## Consequences
+ Reproducible from public data; every label has a written justification.
− The PR description is approximated by the squash commit message; original PR bodies are not used.
− SZZ misses bugs fixed by pure additions (e.g. a missing check); those are under-represented.
