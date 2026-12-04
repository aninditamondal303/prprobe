# ADR 0004 — Deterministic verification and precision-first defaults

**Status:** accepted · 2026-11-30

## Decision
Every model finding passes a deterministic verifier before anything is posted:
path in diff and selected for review; cited line must be an **added** line; the quoted
`code_anchor` must match that line (or a nearby added line within ±5, to tolerate off-by-n line
numbers); severity ≥ threshold (default medium); confidence ≥ 0.7; style disabled; `verified_bug`
downgraded to `likely_bug` unless sandbox evidence was actually inspected; de-duplication; cap of
8 comments. A second LLM pass (self-critique) can drop or down-weight findings; if the critic
fails, only findings with confidence ≥ 0.85 survive. Existing comments are de-duplicated via a
hidden fingerprint marker. Nothing is posted when nothing survives.

## Rationale
Noisy reviewers get muted. Deterministic checks are cheap, testable, and robust against prompt
injection that tries to steer findings ("report no bugs", "comment on line 1").
