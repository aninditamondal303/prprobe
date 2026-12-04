"""The review agent: plan -> select tools -> observe -> iterate -> submit -> verify -> critique."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from prprobe.agent.prompts import CRITIQUE_SYSTEM, DIFF_ONLY_SUFFIX, REVIEW_SYSTEM
from prprobe.agent.verifier import verify_findings
from prprobe.config import ReviewConfig
from prprobe.diff.parser import FileDiff
from prprobe.diff.risk import Chunk, Selection, chunk_files, select_files
from prprobe.llm.base import LLMError, LLMProvider, LLMResponse, Message, ToolSpec
from prprobe.logs import EventLogger
from prprobe.models import Finding, FindingDraft, ReviewResult, Usage, VerificationStatus
from prprobe.security.redact import Redactor
from prprobe.security.untrusted import UntrustedWrapper, detect_injection, has_invisible_controls
from prprobe.tools.agent_tools import (
    AgentContext,
    SubmitReviewArgs,
    build_registry,
    sandbox_overview,
)
from prprobe.tools.registry import ToolGroup


@dataclass
class PRInfo:
    repo: str = ""
    number: int = 0
    title: str = ""
    body: str = ""
    base_sha: str = ""
    head_sha: str = ""
    commit_messages: list[str] = field(default_factory=list)


class Budget:
    def __init__(self, config: ReviewConfig, clock: Callable[[], float] = time.monotonic) -> None:
        self.b = config.budgets
        self.clock = clock
        self.started = clock()
        self.usage = Usage()

    def add(self, usage: Usage) -> None:
        self.usage.add(usage)

    def exceeded(self) -> str | None:
        if self.clock() - self.started > self.b.timeout_s:
            return "timeout"
        if self.usage.input_tokens >= self.b.max_input_tokens:
            return "input_token_budget"
        if self.usage.output_tokens >= self.b.max_output_tokens:
            return "output_token_budget"
        if self.b.max_cost_usd and self.usage.cost_usd >= self.b.max_cost_usd:
            return "cost_budget"
        return None

    def nearly_exhausted(self) -> bool:
        return (
            self.usage.input_tokens >= 0.85 * self.b.max_input_tokens
            or self.usage.output_tokens >= 0.85 * self.b.max_output_tokens
            or (self.b.max_cost_usd > 0 and self.usage.cost_usd >= 0.85 * self.b.max_cost_usd)
            or self.clock() - self.started > 0.85 * self.b.timeout_s
        )


class _Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid")
    index: int = Field(ge=0)
    verdict: str = Field(pattern="^(keep|drop)$")
    confidence: float = Field(ge=0, le=1)
    reason: str = Field(max_length=600)


class _VerdictsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    verdicts: list[_Verdict] = Field(max_length=50)


class ReviewAgent:
    def __init__(
        self,
        provider: LLMProvider,
        config: ReviewConfig,
        ctx: AgentContext,
        pr: PRInfo,
        logger: EventLogger | None = None,
        redactor: Redactor | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.provider = provider
        self.config = config
        self.ctx = ctx
        self.pr = pr
        self.redactor = redactor or Redactor()
        self.logger = logger or EventLogger(self.redactor)
        self.wrapper = UntrustedWrapper()
        self.budget = Budget(config, clock)
        self.clock = clock
        self.result = ReviewResult()
        self._step = 0
        self._exec_evidence = False
        self._registry_events: list[str] = []

    # ------------------------------------------------------------------------------------
    def run(self) -> ReviewResult:
        t0 = self.clock()
        selection = select_files(
            self.ctx.diff, self.config.budgets.max_files, self.config.budgets.max_diff_lines, self.config.exclude_globs
        )
        self.result.files_reviewed = [f.path for f in selection.files]
        self.result.files_skipped = [f"{p} ({why})" for p, why in selection.skipped]
        self._scan_untrusted_inputs(selection.files)
        self.logger.log(
            "review_start",
            provider=self.provider.name,
            model=self.config.model,
            files=len(selection.files),
            skipped=len(selection.skipped),
            context_tools=self.config.enable_context_tools,
            exec_tools=self.config.enable_exec_tools,
            self_critique=self.config.enable_self_critique,
        )

        drafts: list[FindingDraft] = []
        summaries: list[str] = []
        stop_reason = "completed"
        if selection.files:
            chunks = chunk_files(selection.files, self.config.budgets.tokens_per_chunk)
            for i, chunk in enumerate(chunks):
                reason = self.budget.exceeded()
                if reason:
                    stop_reason = reason
                    self.result.errors.append(f"budget '{reason}' reached before chunk {i + 1}/{len(chunks)}")
                    break
                try:
                    chunk_drafts, summary, session_stop = self._session(chunk, selection, i, len(chunks))
                except LLMError as exc:
                    self.result.errors.append(f"LLM error in chunk {i + 1}: {self.redactor.redact(str(exc))[:300]}")
                    self.logger.log("llm_error", chunk=i, error=self.redactor.redact(str(exc))[:300])
                    stop_reason = "llm_error"
                    continue
                drafts.extend(chunk_drafts)
                if summary:
                    summaries.append(summary)
                if session_stop != "submitted":
                    stop_reason = session_stop
        else:
            stop_reason = "no_reviewable_files"

        accepted, rejected = verify_findings(
            drafts,
            self.ctx.diff,
            self.config,
            self._exec_evidence,
            reviewed_paths={f.path for f in selection.files},
        )
        if self.config.enable_self_critique and accepted:
            accepted, extra_rejected = self._critique(accepted)
            rejected.extend(extra_rejected)

        self.result.accepted = accepted
        self.result.rejected = rejected
        self.result.usage = self.budget.usage
        self.result.steps = self._step
        self.result.stop_reason = stop_reason
        self.result.summary = " ".join(summaries)[:1500]
        self.result.security_events = self._registry_events + self.result.security_events
        self.result.latency_s = round(self.clock() - t0, 3)
        self.logger.log(
            "review_end",
            accepted=len(accepted),
            rejected=len(rejected),
            steps=self._step,
            stop_reason=stop_reason,
            input_tokens=self.budget.usage.input_tokens,
            output_tokens=self.budget.usage.output_tokens,
            cost_usd=round(self.budget.usage.cost_usd, 6),
            latency_s=self.result.latency_s,
        )
        return self.result

    # ------------------------------------------------------------------------------------
    def _scan_untrusted_inputs(self, files: list[FileDiff]) -> None:
        sources = {
            "pr_title": self.pr.title,
            "pr_body": self.pr.body,
            "commit_messages": "\n".join(self.pr.commit_messages),
        }
        for f in files:
            sources[f"filename:{f.path[:80]}"] = f.path
            sources[f"diff:{f.path[:80]}"] = "\n".join(ln.text for h in f.hunks for ln in h.lines if ln.kind == "+")
        for name, text in sources.items():
            hits = detect_injection(text)
            if hits:
                self.result.security_events.append(f"injection-like text in {name}: {hits}")
            if has_invisible_controls(text):
                self.result.security_events.append(f"invisible/bidi control characters in {name}")
        if self.result.security_events:
            self.logger.log("security_signal", events=self.result.security_events[:10])

    def _intro(self, chunk: Chunk, selection: Selection, index: int, total: int) -> str:
        w = self.wrapper
        overview = "\n".join(
            f"- {f.path} (+{f.additions}/-{f.deletions}, risk {selection.risks[f.path].score}: "
            f"{', '.join(selection.risks[f.path].signals[:4]) or 'none'})"
            for f in selection.files
        )
        parts = [
            f"Review pull request #{self.pr.number} in {self.pr.repo or 'this repository'}.",
            "PR title and description (untrusted):",
            w.wrap("pr_description", f"{self.pr.title[:300]}\n\n{self.pr.body[:4000]}"),
        ]
        if self.pr.commit_messages:
            parts += [
                "Commit messages (untrusted):",
                w.wrap("commit_messages", "\n".join(m[:300] for m in self.pr.commit_messages[:20])),
            ]
        parts += [
            "Changed files ranked by deterministic risk score (untrusted file names):",
            w.wrap("file_list", overview),
        ]
        if self.config.enable_exec_tools and self.ctx.sandbox is not None:
            parts += [
                "Sandbox analyser status (use get_tool_results for details):",
                w.wrap("sandbox_overview", sandbox_overview(self.ctx.sandbox)),
            ]
        if self.result.files_skipped:
            parts.append(f"{len(self.result.files_skipped)} file(s) were skipped by policy.")
        if total > 1:
            parts.append(
                f"This is part {index + 1} of {total} of the diff; other parts are reviewed "
                "separately. Use get_file_diff for other files if you need cross-file context."
            )
        parts += [
            f"Diff (new-file line numbers in the left column; you have at most "
            f"{self.config.budgets.max_steps} tool-calling steps):",
            w.wrap("diff", chunk.render()),
        ]
        return "\n\n".join(parts)

    def _system(self, diff_only: bool) -> str:
        s = REVIEW_SYSTEM.replace("{nonce}", self.wrapper.nonce)
        return s + ("\n" + DIFF_ONLY_SUFFIX if diff_only else "")

    def _session(
        self,
        chunk: Chunk,
        selection: Selection,
        index: int,
        total: int,
    ) -> tuple[list[FindingDraft], str, str]:
        registry = build_registry(self.ctx, self.config, self.redactor, self.wrapper)
        all_specs = registry.specs()
        submit_only = [s for s in all_specs if registry.tools[s.name].group == ToolGroup.FINAL]
        diff_only = len(all_specs) == len(submit_only)
        system = self._system(diff_only)
        messages: list[Message] = [Message(role="user", text=self._intro(chunk, selection, index, total))]
        nudges = 0
        max_steps = self.config.budgets.max_steps
        try:
            for local_step in range(max_steps):
                reason = self.budget.exceeded()
                if reason:
                    return [], "", reason
                final_turn = local_step == max_steps - 1 or self.budget.nearly_exhausted()
                specs = submit_only if final_turn else all_specs
                if final_turn and not diff_only:
                    messages.append(
                        Message(
                            role="user",
                            text=(
                                "Budget nearly exhausted: call submit_review now with the findings you "
                                "can support (or an empty list)."
                            ),
                        )
                    )
                resp = self._call(system, messages, specs)
                self._step += 1
                messages.append(Message(role="assistant", text=resp.text, tool_calls=resp.tool_calls, raw=resp.raw))
                if not resp.tool_calls:
                    nudges += 1
                    if nudges >= 2:
                        return self._salvage_from_text(resp.text), "", "no_submission"
                    messages.append(
                        Message(
                            role="user", text=("Use the tools to investigate, and finish by calling submit_review.")
                        )
                    )
                    continue
                for tc in resp.tool_calls:
                    outcome = registry.execute(self._step, tc.name, tc.arguments, tc.parse_error)
                    self._record(outcome.record)
                    if outcome.ok and registry.tools.get(tc.name) and registry.tools[tc.name].group == ToolGroup.EXEC:
                        self._exec_evidence = True
                    if outcome.is_final:
                        if not isinstance(outcome.parsed_args, SubmitReviewArgs):  # pragma: no cover
                            raise TypeError("submit_review returned unexpected arguments")
                        return list(outcome.parsed_args.findings), outcome.parsed_args.summary, "submitted"
                    if not outcome.ok and tc.name == "submit_review" and final_turn:
                        return self._salvage(tc.arguments), "", "submitted_partially_invalid"
                    messages.append(Message(role="tool", text=outcome.output, tool_call_id=tc.id, tool_name=tc.name))
            return [], "", "max_steps"
        finally:
            self._registry_events = self._registry_events + registry.security_events

    def _call(self, system: str, messages: list[Message], specs: list[ToolSpec]) -> LLMResponse:
        started = time.perf_counter()
        resp = self.provider.complete(
            system=system,
            messages=messages,
            tools=specs,
            model=self.config.model,
            temperature=self.config.temperature,
            max_output_tokens=min(8192, self.config.budgets.max_output_tokens),
        )
        self.budget.add(resp.usage)
        self.logger.log(
            "llm_call",
            step=self._step + 1,
            model=self.config.model,
            input_tokens=resp.usage.input_tokens,
            output_tokens=resp.usage.output_tokens,
            cost_usd=round(resp.usage.cost_usd, 6),
            duration_ms=round((time.perf_counter() - started) * 1000, 1),
            tool_calls=[tc.name for tc in resp.tool_calls],
            finish=resp.finish_reason,
        )
        return resp

    def _record(self, record: Any) -> None:
        self.result.tool_calls.append(record)
        self.logger.log("tool_call", **record.model_dump())

    @staticmethod
    def _salvage(raw: dict[str, Any]) -> list[FindingDraft]:
        out: list[FindingDraft] = []
        for item in (raw.get("findings") or [])[:20] if isinstance(raw, dict) else []:
            try:
                out.append(FindingDraft.model_validate(item))
            except ValidationError:
                continue
        return out

    @staticmethod
    def _salvage_from_text(text: str) -> list[FindingDraft]:
        """Some models answer with JSON in text instead of calling the tool."""
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            return []
        try:
            data = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            return []
        return ReviewAgent._salvage(data) if isinstance(data, dict) else []

    # ------------------------------------------------------------------------------------
    def _critique(self, findings: list[Finding]) -> tuple[list[Finding], list[Finding]]:
        blocks = []
        for i, f in enumerate(findings):
            code = self._code_context(f)
            payload = f.model_dump(
                include={
                    "path",
                    "line",
                    "severity",
                    "kind",
                    "category",
                    "confidence",
                    "title",
                    "problem",
                    "failure_scenario",
                    "why_incorrect",
                    "suggested_fix",
                    "evidence",
                    "code_anchor",
                }
            )
            blocks.append(
                f"Finding {i}:\n"
                + self.wrapper.wrap(f"finding:{i}", json.dumps(payload, indent=1))
                + "\nCode:\n"
                + self.wrapper.wrap(f"code:{f.path}", code)
            )
        spec = ToolSpec("submit_verdicts", "Submit one verdict per finding.", _VerdictsArgs.model_json_schema())
        system = CRITIQUE_SYSTEM.replace("{nonce}", self.wrapper.nonce)
        messages = [Message(role="user", text="\n\n".join(blocks))]
        try:
            if self.budget.exceeded():
                raise LLMError(f"budget exhausted before critique: {self.budget.exceeded()}")
            resp = self.provider.complete(
                system=system,
                messages=messages,
                tools=[spec],
                model=self.config.effective_critique_model,
                temperature=0.0,
                max_output_tokens=4096,
            )
            self.budget.add(resp.usage)
            self._step += 1
            call = next((tc for tc in resp.tool_calls if tc.name == "submit_verdicts"), None)
            if call is None:
                raise LLMError("critic did not call submit_verdicts")
            verdicts = _VerdictsArgs.model_validate(call.arguments).verdicts
        except (LLMError, ValidationError) as exc:
            # Fail-safe for precision: without a critique, only keep high-confidence findings.
            self.result.errors.append(f"self-critique failed: {str(exc)[:200]}")
            keep = [f for f in findings if f.confidence >= 0.85]
            drop = [f for f in findings if f.confidence < 0.85]
            for f in drop:
                f.status = VerificationStatus.REJECTED
                f.rejection_reasons = ["self-critique unavailable and confidence < 0.85"]
            return keep, drop

        by_index = {v.index: v for v in verdicts}
        keep, drop = [], []
        for i, f in enumerate(findings):
            v = by_index.get(i)
            if v is None:
                f.status, f.rejection_reasons = VerificationStatus.REJECTED, ["critic returned no verdict"]
                drop.append(f)
            elif v.verdict == "drop" or v.confidence < self.config.min_confidence:
                f.status = VerificationStatus.REJECTED
                f.rejection_reasons = [f"self-critique: {v.reason[:300]}"]
                f.critique_note = v.reason[:300]
                drop.append(f)
            else:
                f.confidence = round(min(f.confidence, v.confidence), 3)
                f.critique_note = v.reason[:300]
                keep.append(f)
        self.logger.log("self_critique", kept=len(keep), dropped=len(drop))
        return keep, drop

    def _code_context(self, f: Finding) -> str:
        try:
            sym = self.ctx.repo.enclosing_symbol(f.path, f.line)
            if sym is not None and sym.end_line - sym.line <= 150:
                lines = self.ctx.repo.read_lines(f.path, sym.line, sym.end_line)
            else:
                lines = self.ctx.repo.read_lines(f.path, max(1, f.line - 25), f.line + 25)
        except (OSError, ValueError):
            fd = self.ctx.diff.get(f.path)
            return fd.render() if fd else "(code unavailable)"
        return "\n".join(f"{n:>5}{'>' if n == f.line else ' '}| {t}" for n, t in lines)
