"""Structured tool registry: allowlisting, argument validation, limits, redaction and logging.

The model can only invoke tools registered here. Each tool declares a Pydantic argument model
with ``extra="forbid"``, so unknown or malformed arguments are rejected before any handler runs.
There is intentionally no shell, network, environment or file-write tool.
"""

from __future__ import annotations

import concurrent.futures
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ValidationError

from prprobe.llm.base import ToolSpec
from prprobe.models import ToolCallRecord
from prprobe.security.redact import Redactor
from prprobe.security.untrusted import UntrustedWrapper, detect_injection


class ToolGroup(StrEnum):
    CONTEXT = "context"  # read-only repository access
    EXEC = "exec"  # results of analysers executed in the isolated sandbox job
    FINAL = "final"  # terminal tool used to submit findings


@dataclass
class ToolOutcome:
    ok: bool
    output: str  # text returned to the model (already wrapped/redacted)
    record: ToolCallRecord
    parsed_args: BaseModel | None = None
    is_final: bool = False


@dataclass
class Tool:
    name: str
    description: str
    args_model: type[BaseModel]
    handler: Callable[[Any], str]
    group: ToolGroup
    untrusted_output: bool = True  # wrap output as untrusted data

    def spec(self) -> ToolSpec:
        return ToolSpec(self.name, self.description, self.args_model.model_json_schema())


@dataclass
class ToolRegistry:
    redactor: Redactor
    wrapper: UntrustedWrapper
    output_chars: int = 12_000
    call_timeout_s: float = 20.0
    tools: dict[str, Tool] = field(default_factory=dict)
    security_events: list[str] = field(default_factory=list)

    def register(self, tool: Tool) -> None:
        if tool.name in self.tools:
            raise ValueError(f"duplicate tool {tool.name}")
        self.tools[tool.name] = tool

    def specs(self) -> list[ToolSpec]:
        return [t.spec() for t in self.tools.values()]

    def names(self) -> list[str]:
        return list(self.tools)

    def execute(self, step: int, name: str, raw_args: dict[str, Any], parse_error: str | None = None) -> ToolOutcome:
        started = time.perf_counter()
        safe_args = self.redactor.sanitise_args(raw_args)

        def fail(msg: str, *, security: bool = False) -> ToolOutcome:
            if security:
                self.security_events.append(f"step {step}: {msg}")
            rec = ToolCallRecord(
                step=step,
                tool=name[:80],
                arguments=safe_args,
                ok=False,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                result_summary="error",
                error=msg[:500],
            )
            return ToolOutcome(ok=False, output=f"TOOL ERROR: {msg}", record=rec)

        tool = self.tools.get(name)
        if tool is None:
            return fail(f"unknown tool '{name[:80]}'. Allowed tools: {', '.join(self.tools)}", security=True)
        if parse_error:
            return fail(parse_error)
        try:
            args = tool.args_model.model_validate(raw_args)
        except ValidationError as exc:
            errs = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:8])
            return fail(f"invalid arguments: {errs}")

        if tool.group == ToolGroup.FINAL:
            rec = ToolCallRecord(
                step=step,
                tool=name,
                arguments={"submitted": True},
                ok=True,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                result_summary="final submission",
            )
            return ToolOutcome(ok=True, output="submitted", record=rec, parsed_args=args, is_final=True)

        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        try:
            future = pool.submit(tool.handler, args)
            raw_output = future.result(timeout=self.call_timeout_s)
        except concurrent.futures.TimeoutError:
            return fail(f"tool timed out after {self.call_timeout_s}s")
        except (ValueError, FileNotFoundError, PermissionError, OSError) as exc:
            msg = str(exc) or exc.__class__.__name__
            security = "denied" in msg or "escapes" in msg or "'..'" in msg
            return fail(msg, security=security)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

        text = self.redactor.redact(raw_output)
        truncated = len(text) > self.output_chars
        if truncated:
            text = text[: self.output_chars] + f"\n[... truncated {len(text) - self.output_chars} chars]"
        hits = detect_injection(text)
        if hits:
            self.security_events.append(f"step {step}: injection-like text in {name} output: {hits}")
        output = self.wrapper.wrap(f"tool:{name}", text) if tool.untrusted_output else text
        first_line = text.strip().splitlines()[0][:160] if text.strip() else "(empty)"
        rec = ToolCallRecord(
            step=step,
            tool=name,
            arguments=safe_args,
            ok=True,
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
            result_summary=first_line,
            output_chars=len(text),
            truncated=truncated,
        )
        return ToolOutcome(ok=True, output=output, record=rec, parsed_args=args)
