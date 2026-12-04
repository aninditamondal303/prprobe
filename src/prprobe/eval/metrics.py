"""Evaluation metrics with explicit numerators and denominators.

Definitions (also in docs/EVALUATION.md):
- A finding *matches* a bug when it is on a ground-truth file within ±LINE_TOLERANCE lines of a
  ground-truth line of that file (a bug may span several locations).
- Bug-catch rate = bug PRs with >= 1 matching finding / bug PRs.
- Recall = caught bugs / bugs. Every bug PR has exactly one ground-truth bug, so recall equals the
  bug-catch rate here; both are reported because they are defined differently in general.
- Precision = matching findings / all posted findings (bug and clean PRs). Non-matching findings
  on bug PRs count as false positives (conservative: some may be real, unlabelled issues).
- F1 = harmonic mean of precision and recall.
- False-positive rate on clean PRs = clean PRs with >= 1 posted finding / clean PRs.
"""

from __future__ import annotations

import math
import statistics
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field

LINE_TOLERANCE = 3


class PostedFinding(BaseModel):
    path: str
    line: int
    severity: str
    kind: str = ""
    category: str = ""
    confidence: float = 0.0
    title: str = ""


class RunRecord(BaseModel):
    """One (example, configuration) review outcome, as written by the eval runner."""

    example_id: str
    config: str
    kind: str
    findings: list[PostedFinding] = Field(default_factory=list)
    rejected: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    llm_calls: int = 0
    cost_usd: float = 0.0
    latency_s: float = 0.0
    tool_calls: int = 0
    failed_tool_calls: int = 0
    steps: int = 0
    stop_reason: str = ""
    errors: list[str] = Field(default_factory=list)
    ok: bool = True  # False if the run crashed / hit provider errors and produced no review


Truth = list[tuple[str, list[int]]]  # ground-truth (file, lines) locations for one bug


def matches(f: PostedFinding, truth: Truth) -> bool:
    return any(f.path == file and any(abs(f.line - g) <= LINE_TOLERANCE for g in lines) for file, lines in truth)


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


@dataclass
class Metrics:
    config: str
    bug_prs: int = 0
    clean_prs: int = 0
    caught: int = 0
    findings_total: int = 0
    findings_matching: int = 0
    findings_on_clean: int = 0
    clean_prs_flagged: int = 0
    failed_runs: int = 0
    rejected_total: int = 0
    tool_calls_total: int = 0
    failed_tool_calls: int = 0
    cost_total: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    latencies: list[float] = field(default_factory=list)
    by_severity: Counter[str] = field(default_factory=Counter)
    missed: list[str] = field(default_factory=list)
    false_positive_examples: list[str] = field(default_factory=list)

    @property
    def runs(self) -> int:
        return self.bug_prs + self.clean_prs

    @property
    def catch_rate(self) -> float:
        return self.caught / self.bug_prs if self.bug_prs else 0.0

    @property
    def recall(self) -> float:
        return self.catch_rate

    @property
    def precision(self) -> float:
        return self.findings_matching / self.findings_total if self.findings_total else 0.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if p + r else 0.0

    @property
    def clean_fp_rate(self) -> float:
        return self.clean_prs_flagged / self.clean_prs if self.clean_prs else 0.0

    def as_dict(self) -> dict[str, Any]:
        n = max(1, self.runs)
        lat = sorted(self.latencies)
        return {
            "config": self.config,
            "bug_prs": self.bug_prs,
            "clean_prs": self.clean_prs,
            "caught": self.caught,
            "catch_rate": round(self.catch_rate, 4),
            "catch_rate_ci95": [round(x, 4) for x in wilson(self.caught, self.bug_prs)],
            "recall": round(self.recall, 4),
            "findings_total": self.findings_total,
            "findings_matching": self.findings_matching,
            "precision": round(self.precision, 4),
            "f1": round(self.f1, 4),
            "clean_prs_flagged": self.clean_prs_flagged,
            "clean_fp_rate": round(self.clean_fp_rate, 4),
            "findings_on_clean": self.findings_on_clean,
            "failed_runs": self.failed_runs,
            "rejected_in_verification": self.rejected_total,
            "tool_calls_per_pr": round(self.tool_calls_total / n, 2),
            "failed_tool_calls": self.failed_tool_calls,
            "cost_per_pr_usd": round(self.cost_total / n, 5),
            "input_tokens_per_pr": round(self.input_tokens / n),
            "output_tokens_per_pr": round(self.output_tokens / n),
            "latency_mean_s": round(statistics.fmean(lat), 2) if lat else 0.0,
            "latency_p50_s": round(statistics.median(lat), 2) if lat else 0.0,
            "latency_p90_s": round(lat[min(len(lat) - 1, int(0.9 * len(lat)))], 2) if lat else 0.0,
            "findings_by_severity": dict(sorted(self.by_severity.items())),
        }


def compute(config: str, records: list[RunRecord], truth: dict[str, tuple[str, Truth]]) -> Metrics:
    """`truth` maps example id -> (kind, locations). Records for unknown ids are ignored."""
    m = Metrics(config=config)
    for r in records:
        if r.config != config or r.example_id not in truth:
            continue
        kind, locations = truth[r.example_id]
        if not r.ok:
            m.failed_runs += 1
        m.rejected_total += r.rejected
        m.tool_calls_total += r.tool_calls
        m.failed_tool_calls += r.failed_tool_calls
        m.cost_total += r.cost_usd
        m.input_tokens += r.input_tokens
        m.output_tokens += r.output_tokens
        m.latencies.append(r.latency_s)
        m.findings_total += len(r.findings)
        for f in r.findings:
            m.by_severity[f.severity] += 1
        if kind == "bug":
            m.bug_prs += 1
            hits = [f for f in r.findings if matches(f, locations)]
            m.findings_matching += len(hits)
            if hits:
                m.caught += 1
            else:
                m.missed.append(r.example_id)
        else:
            m.clean_prs += 1
            m.findings_on_clean += len(r.findings)
            if r.findings:
                m.clean_prs_flagged += 1
                m.false_positive_examples.append(r.example_id)
    return m
