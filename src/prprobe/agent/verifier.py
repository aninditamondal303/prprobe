"""Deterministic finding verification.

This is the main precision and anti-manipulation control: whatever the model (or injected text)
claims, a finding is only published if it points at a real ADDED line of this PR, its quoted
anchor matches that line, it meets the severity/confidence policy, and it is not a duplicate.
"""

from __future__ import annotations

import re

from prprobe.config import ReviewConfig
from prprobe.diff.parser import ParsedDiff
from prprobe.models import Finding, FindingDraft, FindingKind, VerificationStatus

RELOCATE_WINDOW = 5


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def _anchor_matches(anchor: str, line_text: str) -> bool:
    a, t = _norm(anchor), _norm(line_text)
    if not a or not t:
        return False
    if a in t or (len(t) >= 8 and t in a):
        return True
    # Tolerate small quoting differences: majority of anchor tokens present in the line.
    tokens = [tok for tok in re.findall(r"[A-Za-z_][A-Za-z0-9_]*|\d+", a) if len(tok) > 1]
    if len(tokens) < 3:
        return False
    present = sum(1 for tok in tokens if tok in t)
    return present / len(tokens) >= 0.8


def _tokens(s: str) -> set[str]:
    return set(re.findall(r"[a-z0-9_]+", s.lower()))


def _similar(a: Finding, b: Finding) -> bool:
    if a.path != b.path or abs(a.line - b.line) > 2:
        return False
    if a.category == b.category:
        return True
    ta, tb = _tokens(a.title + " " + a.problem), _tokens(b.title + " " + b.problem)
    return bool(ta and tb) and len(ta & tb) / len(ta | tb) >= 0.5


def verify_findings(
    drafts: list[FindingDraft],
    diff: ParsedDiff,
    config: ReviewConfig,
    used_exec_evidence: bool,
    reviewed_paths: set[str] | None = None,
) -> tuple[list[Finding], list[Finding]]:
    accepted: list[Finding] = []
    rejected: list[Finding] = []

    for d in drafts:
        f = Finding.model_validate(d.model_dump())
        reasons: list[str] = []
        fd = diff.get(f.path)
        if fd is None:
            reasons.append("path is not part of the diff")
        elif reviewed_paths is not None and f.path not in reviewed_paths:
            reasons.append("path was not selected for review")
        else:
            added = fd.added_lines
            text = fd.added_text(f.line)
            if text is None or not _anchor_matches(f.code_anchor, text):
                # Models are often off by a few lines: relocate to a nearby added line whose text
                # matches the quoted anchor. Never relocate to an unchanged line.
                candidates = [
                    ln
                    for ln in sorted(added, key=lambda n: abs(n - f.line))
                    if abs(ln - f.line) <= RELOCATE_WINDOW and _anchor_matches(f.code_anchor, fd.added_text(ln) or "")
                ]
                if candidates:
                    f.line = candidates[0]
                elif text is None:
                    reasons.append(f"line {f.line} is not an added/modified line in {f.path}")
                else:
                    reasons.append("code_anchor does not match the cited changed line")

        if f.kind == FindingKind.STYLE and not config.allow_style:
            reasons.append("style findings are disabled")
        if f.kind == FindingKind.VERIFIED_BUG and not used_exec_evidence:
            f.kind = FindingKind.LIKELY_BUG  # cannot be tool-verified without tool evidence
        if f.severity.rank < config.severity_threshold.rank:
            reasons.append(f"severity {f.severity.value} below threshold {config.severity_threshold.value}")
        if f.confidence < config.min_confidence:
            reasons.append(f"confidence {f.confidence:.2f} below minimum {config.min_confidence:.2f}")

        if reasons:
            f.status = VerificationStatus.REJECTED
            f.rejection_reasons = reasons
            rejected.append(f)
        else:
            accepted.append(f)

    return dedupe_and_cap(accepted, rejected, config.budgets.max_comments)


def dedupe_and_cap(
    accepted: list[Finding],
    rejected: list[Finding],
    max_comments: int,
) -> tuple[list[Finding], list[Finding]]:
    ordered = sorted(accepted, key=lambda f: (-f.severity.rank, -f.confidence, f.path, f.line))
    kept: list[Finding] = []
    for f in ordered:
        if any(_similar(f, k) for k in kept):
            f.status = VerificationStatus.REJECTED
            f.rejection_reasons = ["duplicate of a higher-ranked finding"]
            rejected.append(f)
        elif len(kept) >= max_comments:
            f.status = VerificationStatus.REJECTED
            f.rejection_reasons = [f"exceeds max_comments={max_comments}"]
            rejected.append(f)
        else:
            kept.append(f)
    return kept, rejected
