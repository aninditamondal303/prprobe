"""Schema of the sandbox report passed from the isolated execution job to the review job.

The report is produced next to untrusted code, so the review job treats it as untrusted data:
it is size-limited, strictly validated, and every string is later wrapped as untrusted.
"""

from __future__ import annotations

import json
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

MAX_REPORT_BYTES = 2_000_000
REPORT_VERSION = 1


class ResultStatus(StrEnum):
    CLEAN = "clean"  # ran, nothing reported
    FINDINGS = "findings"  # ran, reported issues
    FAILED = "failed"  # tests failed
    ERROR = "error"  # the tool itself could not run
    SKIPPED = "skipped"  # not applicable to this PR / disabled


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(default="", max_length=400)
    line: int | None = Field(default=None, ge=0)
    code: str = Field(default="", max_length=80)
    message: str = Field(default="", max_length=2_000)
    severity: str = Field(default="", max_length=20)


class ToolResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = Field(max_length=40)
    status: ResultStatus
    summary: str = Field(default="", max_length=2_000)
    items: list[Item] = Field(default_factory=list, max_length=300)
    output_excerpt: str = Field(default="", max_length=20_000)
    duration_ms: float = 0.0
    command: list[str] = Field(default_factory=list, max_length=60)


class SandboxReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = REPORT_VERSION
    head_sha: str = Field(default="", max_length=64)
    base_sha: str = Field(default="", max_length=64)
    results: dict[str, ToolResult] = Field(default_factory=dict)

    def to_json(self) -> str:
        return self.model_dump_json(indent=2)


def load_report(path: Path) -> SandboxReport:
    size = path.stat().st_size
    if size > MAX_REPORT_BYTES:
        raise ValueError(f"sandbox report too large ({size} bytes)")
    data: Any = json.loads(path.read_text(encoding="utf-8"))
    report = SandboxReport.model_validate(data)
    if report.version != REPORT_VERSION:
        raise ValueError(f"unsupported sandbox report version {report.version}")
    return report


def render_result(result: ToolResult, max_items: int = 60) -> str:
    lines = [f"tool={result.tool} status={result.status.value}"]
    if result.summary:
        lines.append(f"summary: {result.summary}")
    for it in result.items[:max_items]:
        loc = f"{it.path}:{it.line}" if it.line else it.path
        sev = f" [{it.severity}]" if it.severity else ""
        lines.append(f"- {loc} {it.code}{sev}: {it.message}")
    if len(result.items) > max_items:
        lines.append(f"... {len(result.items) - max_items} more items")
    if result.output_excerpt:
        lines.append("output excerpt:\n" + result.output_excerpt)
    return "\n".join(lines)
