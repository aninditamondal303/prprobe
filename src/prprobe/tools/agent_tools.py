"""The tools exposed to the review agent.

Context tools read the PR-head checkout (never execute it). The exec-results tool exposes the
output of analysers that already ran in the isolated sandbox job. ``submit_review`` is the only
way for the agent to produce findings, and its arguments are schema-validated.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from prprobe.config import ReviewConfig
from prprobe.context.repo import Repo
from prprobe.diff.parser import ParsedDiff
from prprobe.models import FindingDraft
from prprobe.security.redact import Redactor
from prprobe.security.untrusted import UntrustedWrapper
from prprobe.tools.registry import Tool, ToolGroup, ToolRegistry
from prprobe.tools.report import ResultStatus, SandboxReport, render_result

MAX_READ_LINES = 200


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReadFileArgs(_Args):
    path: str = Field(description="Repository-relative path of a file in the PR head.")
    start_line: int = Field(default=1, ge=1)
    end_line: int = Field(default=120, ge=1, description=f"Inclusive; at most {MAX_READ_LINES} lines per call.")


class SearchArgs(_Args):
    pattern: str = Field(min_length=1, max_length=200)
    regex: bool = Field(default=False, description="Treat pattern as a Python regular expression.")
    glob: str | None = Field(default=None, max_length=100, description="Optional fnmatch filter, e.g. 'src/*.py'.")


class SymbolArgs(_Args):
    name: str = Field(min_length=1, max_length=120, description="Function, method or class name.")


class EnclosingArgs(_Args):
    path: str
    line: int = Field(ge=1)


class FindTestsArgs(_Args):
    path: str
    symbol: str | None = Field(default=None, max_length=120)


class FileDiffArgs(_Args):
    path: str


class BaseReadArgs(_Args):
    path: str
    start_line: int = Field(default=1, ge=1)
    end_line: int = Field(default=120, ge=1)


class ToolResultArgs(_Args):
    tool: Literal["ruff", "bandit", "pytest", "deps", "openapi"]


class SubmitReviewArgs(_Args):
    findings: list[FindingDraft] = Field(
        default_factory=list,
        max_length=20,
        description="Findings on CHANGED lines only. Empty list if nothing is worth reporting.",
    )
    summary: str = Field(default="", max_length=1500, description="One or two sentences on what was checked.")


@dataclass
class AgentContext:
    repo: Repo
    diff: ParsedDiff
    base_repo: Repo | None = None
    sandbox: SandboxReport | None = None


def _numbered(lines: list[tuple[int, str]]) -> str:
    return "\n".join(f"{n:>5} | {t}" for n, t in lines)


def build_registry(
    ctx: AgentContext, config: ReviewConfig, redactor: Redactor, wrapper: UntrustedWrapper
) -> ToolRegistry:
    reg = ToolRegistry(redactor=redactor, wrapper=wrapper, output_chars=config.budgets.tool_output_chars)
    repo = ctx.repo

    if config.enable_context_tools:

        def read_file(a: ReadFileArgs) -> str:
            end = min(a.end_line, a.start_line + MAX_READ_LINES - 1)
            lines = repo.read_lines(a.path, a.start_line, end)
            if not lines:
                return f"{a.path}: no lines in range {a.start_line}-{end}"
            return f"{a.path} lines {lines[0][0]}-{lines[-1][0]}:\n" + _numbered(lines)

        def search_code(a: SearchArgs) -> str:
            hits = repo.search(a.pattern, regex=a.regex, glob=a.glob)
            if not hits:
                return "no matches"
            return "\n".join(f"{p}:{n}: {t}" for p, n, t in hits)

        def find_symbol(a: SymbolArgs) -> str:
            syms = repo.find_symbol(a.name)
            if not syms:
                return f"no Python definition named {a.name!r} found"
            return "\n".join(f"{s.kind} {s.qualname} at {s.path}:{s.line}-{s.end_line}" for s in syms)

        def find_callers(a: SymbolArgs) -> str:
            hits = repo.find_callers(a.name)
            return "\n".join(f"{p}:{n}: {t}" for p, n, t in hits) if hits else "no call sites found"

        def enclosing(a: EnclosingArgs) -> str:
            sym = repo.enclosing_symbol(a.path, a.line)
            if sym is None:
                lines = repo.read_lines(a.path, max(1, a.line - 15), a.line + 15)
                return "no enclosing Python function; surrounding lines:\n" + _numbered(lines)
            end = min(sym.end_line, sym.line + MAX_READ_LINES - 1)
            return f"{sym.kind} {sym.qualname} ({a.path}:{sym.line}-{sym.end_line}):\n" + _numbered(
                repo.read_lines(a.path, sym.line, end)
            )

        def find_tests(a: FindTestsArgs) -> str:
            tests = repo.find_tests(a.path, a.symbol)
            return "\n".join(tests) if tests else "no related tests found"

        def get_file_diff(a: FileDiffArgs) -> str:
            fd = ctx.diff.get(a.path)
            return fd.render() if fd else f"{a.path} is not part of this pull request"

        reg.register(
            Tool(
                "read_file",
                "Read numbered lines from a file in the PR head (max 200 lines).",
                ReadFileArgs,
                read_file,
                ToolGroup.CONTEXT,
            )
        )
        reg.register(
            Tool(
                "search_code",
                "Search the repository for a literal string or regex; returns path:line: text.",
                SearchArgs,
                search_code,
                ToolGroup.CONTEXT,
            )
        )
        reg.register(
            Tool(
                "find_symbol",
                "Locate Python definitions (function/class/method) by name.",
                SymbolArgs,
                find_symbol,
                ToolGroup.CONTEXT,
            )
        )
        reg.register(
            Tool(
                "find_callers",
                "Find call sites of a function or method by name.",
                SymbolArgs,
                find_callers,
                ToolGroup.CONTEXT,
            )
        )
        reg.register(
            Tool(
                "get_enclosing_function",
                "Return the full source of the Python function/class enclosing a line.",
                EnclosingArgs,
                enclosing,
                ToolGroup.CONTEXT,
            )
        )
        reg.register(
            Tool(
                "find_tests",
                "List test files related to a source file (and optional symbol).",
                FindTestsArgs,
                find_tests,
                ToolGroup.CONTEXT,
            )
        )
        reg.register(
            Tool(
                "get_file_diff",
                "Return the full diff of one changed file in this PR.",
                FileDiffArgs,
                get_file_diff,
                ToolGroup.CONTEXT,
            )
        )
        if ctx.base_repo is not None:
            base = ctx.base_repo

            def read_base(a: BaseReadArgs) -> str:
                end = min(a.end_line, a.start_line + MAX_READ_LINES - 1)
                lines = base.read_lines(a.path, a.start_line, end)
                return (f"BASE {a.path} lines {a.start_line}-{end}:\n" + _numbered(lines)) if lines else "no lines"

            reg.register(
                Tool(
                    "read_base_file",
                    "Read numbered lines of a file as it was BEFORE this PR.",
                    BaseReadArgs,
                    read_base,
                    ToolGroup.CONTEXT,
                )
            )

    if config.enable_exec_tools and ctx.sandbox is not None:
        sandbox = ctx.sandbox

        def tool_results(a: ToolResultArgs) -> str:
            res = sandbox.results.get(a.tool)
            if res is None:
                return f"{a.tool} did not run"
            return render_result(res)

        reg.register(
            Tool(
                "get_tool_results",
                "Get results of an analyser that ran on the PR in the isolated sandbox "
                "(ruff, bandit, pytest on related tests, deps diff, openapi diff).",
                ToolResultArgs,
                tool_results,
                ToolGroup.EXEC,
            )
        )

    reg.register(
        Tool(
            "submit_review",
            "Submit the final list of findings. Call exactly once, at the end.",
            SubmitReviewArgs,
            lambda a: "submitted",
            ToolGroup.FINAL,
            untrusted_output=False,
        )
    )
    return reg


def sandbox_overview(report: SandboxReport | None) -> str:
    if report is None:
        return "No sandbox results are available for this run."
    rows = []
    for name, res in report.results.items():
        flag = "" if res.status in (ResultStatus.SKIPPED, ResultStatus.CLEAN) else "  <- inspect"
        rows.append(f"- {name}: {res.status.value} — {res.summary[:150]}{flag}")
    return "\n".join(rows)
