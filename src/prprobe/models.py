"""Core data models shared across the agent, verifier, publisher and evaluator."""

from __future__ import annotations

import hashlib
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Severity(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"

    @property
    def rank(self) -> int:
        return _SEVERITY_RANK[self]


_SEVERITY_RANK = {Severity.LOW: 1, Severity.MEDIUM: 2, Severity.HIGH: 3, Severity.CRITICAL: 4}


class FindingKind(StrEnum):
    """How strongly a finding is supported."""

    VERIFIED_BUG = "verified_bug"  # confirmed by tool output (failing test, analyzer hit)
    LIKELY_BUG = "likely_bug"  # strong reasoning over the code, not tool-confirmed
    POTENTIAL_RISK = "potential_risk"  # plausible hazard that depends on usage
    STYLE = "style"  # never posted unless explicitly enabled


class Category(StrEnum):
    LOGIC = "logic"
    SECURITY = "security"
    CONCURRENCY = "concurrency"
    ERROR_HANDLING = "error_handling"
    RESOURCE = "resource"
    API_CONTRACT = "api_contract"
    DATA = "data"
    DEPENDENCY = "dependency"
    PERFORMANCE = "performance"
    TESTING = "testing"
    STYLE = "style"


Confidence = Annotated[float, Field(ge=0.0, le=1.0)]


class FindingDraft(BaseModel):
    """A finding exactly as the model proposes it (schema enforced via the submit tool)."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=400)
    line: int = Field(ge=1, description="Line number in the NEW version of the file.")
    severity: Severity
    kind: FindingKind
    category: Category
    confidence: Confidence
    title: str = Field(min_length=3, max_length=140)
    problem: str = Field(min_length=10, max_length=1200)
    failure_scenario: str = Field(min_length=10, max_length=1200)
    why_incorrect: str = Field(min_length=10, max_length=1200)
    suggested_fix: str = Field(min_length=3, max_length=1500)
    evidence: list[str] = Field(
        min_length=1,
        max_length=6,
        description="Concrete supporting facts: quoted code, tool output lines, call sites.",
    )
    code_anchor: str = Field(
        min_length=1,
        max_length=300,
        description="A verbatim fragment of the flagged changed line, used to anchor the comment.",
    )

    @field_validator("path")
    @classmethod
    def _normalise_path(cls, v: str) -> str:
        v = v.strip()
        while v.startswith("./"):
            v = v.removeprefix("./")
        return v


class VerificationStatus(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class Finding(FindingDraft):
    """A finding after deterministic (and optionally LLM) verification."""

    model_config = ConfigDict(extra="forbid")

    status: VerificationStatus = VerificationStatus.ACCEPTED
    rejection_reasons: list[str] = Field(default_factory=list)
    critique_note: str | None = None

    @property
    def fingerprint(self) -> str:
        """Stable identity used for de-duplication across re-runs of the same PR."""
        key = f"{self.path}|{self.category}|{_norm(self.code_anchor)}|{_norm(self.title)[:60]}"
        return hashlib.sha256(key.encode()).hexdigest()[:16]


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


class ToolCallRecord(BaseModel):
    """One logged tool invocation (arguments already sanitised)."""

    step: int
    tool: str
    arguments: dict[str, object]
    ok: bool
    duration_ms: float
    result_summary: str
    error: str | None = None
    output_chars: int = 0
    truncated: bool = False


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    llm_calls: int = 0
    cost_usd: float = 0.0
    unpriced_calls: int = 0  # calls to models with no known list price (cost not counted)

    def add(self, other: Usage) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.llm_calls += other.llm_calls
        self.cost_usd += other.cost_usd
        self.unpriced_calls += other.unpriced_calls


class ReviewResult(BaseModel):
    """Everything produced by one review run; serialised for logs and evaluation."""

    accepted: list[Finding] = Field(default_factory=list)
    rejected: list[Finding] = Field(default_factory=list)
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)
    latency_s: float = 0.0
    steps: int = 0
    stop_reason: str = ""
    files_reviewed: list[str] = Field(default_factory=list)
    files_skipped: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    security_events: list[str] = Field(default_factory=list)
    summary: str = ""
