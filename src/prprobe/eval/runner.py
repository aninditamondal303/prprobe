"""Benchmark runner: review historical PRs under each ablation configuration.

Historical repositories are cloned and checked out with ``git worktree``; their code is only
read as data (no install, no execution), so this can run in a job that holds an LLM key.
Static analysers (ruff, bandit) for experiments 3-4 are precomputed by ``build_reports`` and
stored as sandbox reports; they analyse files without executing them.
"""

from __future__ import annotations

import io
import json
import subprocess
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from prprobe.agent.loop import PRInfo, ReviewAgent
from prprobe.config import ReviewConfig
from prprobe.context.repo import Repo
from prprobe.diff.parser import parse_diff
from prprobe.eval.dataset import Example
from prprobe.eval.metrics import PostedFinding, RunRecord
from prprobe.llm.base import LLMError, LLMProvider
from prprobe.logs import EventLogger
from prprobe.security.redact import Redactor
from prprobe.tools.agent_tools import AgentContext
from prprobe.tools.report import SandboxReport, load_report
from prprobe.tools.sandbox import run_battery

ABLATIONS: dict[str, dict[str, bool]] = {
    "diff_only": {"enable_context_tools": False, "enable_exec_tools": False, "enable_self_critique": False},
    "context": {"enable_context_tools": True, "enable_exec_tools": False, "enable_self_critique": False},
    "tools": {"enable_context_tools": True, "enable_exec_tools": True, "enable_self_critique": False},
    "full": {"enable_context_tools": True, "enable_exec_tools": True, "enable_self_critique": True},
}
BENCH_TOOLS = ["ruff", "bandit", "deps", "openapi"]  # static only: no PR code is executed


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True, errors="replace").stdout


def ensure_clone(clones: Path, repo: str) -> Path:
    path = clones / repo.replace("/", "__")
    if not (path / ".git").exists():
        clones.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "-q", f"https://github.com/{repo}.git", str(path)], check=True)
    return path


def worktree(clone: Path, workdir: Path, sha: str) -> Path:
    dest = workdir / f"{clone.name}-{sha[:12]}"
    if not dest.exists():
        workdir.mkdir(parents=True, exist_ok=True)
        _git(clone, "worktree", "add", "-f", "--detach", str(dest), sha)
    return dest


def example_diff(clone: Path, ex: Example) -> str:
    return _git(clone, "diff", "--no-color", "--no-ext-diff", "--no-textconv", f"{ex.base}...{ex.head}")


def build_reports(examples: Iterable[Example], clones: Path, workdir: Path, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for ex in examples:
        target = out_dir / f"{ex.id.replace('/', '__').replace('#', '__')}.json"
        if target.exists():
            continue
        clone = ensure_clone(clones, ex.repo)
        head = worktree(clone, workdir, ex.head)
        base = worktree(clone, workdir, ex.base)
        changed = [f.path for f in parse_diff(example_diff(clone, ex)).files]
        report = run_battery(head, base, changed, BENCH_TOOLS, head_sha=ex.head, base_sha=ex.base)
        target.write_text(report.to_json(), encoding="utf-8")


def report_path(reports: Path, ex: Example) -> Path:
    return reports / f"{ex.id.replace('/', '__').replace('#', '__')}.json"


def review_example(
    ex: Example,
    config_name: str,
    base_config: ReviewConfig,
    provider: LLMProvider,
    clones: Path,
    workdir: Path,
    reports: Path | None,
) -> RunRecord:
    cfg = base_config.model_copy(update=ABLATIONS[config_name])
    clone = ensure_clone(clones, ex.repo)
    head = worktree(clone, workdir, ex.head)
    base = worktree(clone, workdir, ex.base)
    diff = parse_diff(example_diff(clone, ex))
    sandbox: SandboxReport | None = None
    if cfg.enable_exec_tools and reports is not None and report_path(reports, ex).exists():
        sandbox = load_report(report_path(reports, ex))
    agent = ReviewAgent(
        provider,
        cfg,
        AgentContext(repo=Repo(head), diff=diff, base_repo=Repo(base), sandbox=sandbox),
        PRInfo(repo=ex.repo, number=ex.pr, title=ex.title, body=ex.description, base_sha=ex.base, head_sha=ex.head),
        logger=EventLogger(Redactor(), stream=io.StringIO()),
    )
    result = agent.run()
    provider_failed = result.stop_reason == "llm_error" and result.usage.llm_calls == 0
    return RunRecord(
        example_id=ex.id,
        config=config_name,
        kind=ex.kind,
        findings=[
            PostedFinding(
                path=f.path,
                line=f.line,
                severity=f.severity.value,
                kind=f.kind.value,
                category=f.category.value,
                confidence=f.confidence,
                title=f.title,
            )
            for f in result.accepted
        ],
        rejected=len(result.rejected),
        input_tokens=result.usage.input_tokens,
        output_tokens=result.usage.output_tokens,
        llm_calls=result.usage.llm_calls,
        cost_usd=round(result.usage.cost_usd, 6),
        latency_s=result.latency_s,
        tool_calls=len(result.tool_calls),
        failed_tool_calls=sum(1 for t in result.tool_calls if not t.ok),
        steps=result.steps,
        stop_reason=result.stop_reason,
        errors=result.errors[:5],
        ok=not provider_failed,
    )


def run(
    examples: list[Example],
    configs: list[str],
    base_config: ReviewConfig,
    provider_factory: Callable[[], LLMProvider],
    clones: Path,
    workdir: Path,
    reports: Path | None,
    out: Path,
    pause_s: float = 0.0,
    log: Callable[[str], Any] = print,
) -> int:
    """Append one JSON line per (example, config); skips pairs already present (resumable)."""
    done: set[tuple[str, str]] = set()
    if out.exists():
        for line in out.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rec = json.loads(line)
                if rec.get("ok", True):
                    done.add((rec["example_id"], rec["config"]))
    provider = provider_factory()
    written = 0
    for cfg_name in configs:
        for ex in examples:
            if (ex.id, cfg_name) in done:
                continue
            try:
                rec = review_example(ex, cfg_name, base_config, provider, clones, workdir, reports)
            except LLMError as exc:  # pragma: no cover - provider outage
                log(f"provider error on {ex.id}/{cfg_name}: {str(exc)[:200]}; stopping (resumable)")
                return written
            with out.open("a", encoding="utf-8") as fh:
                fh.write(rec.model_dump_json() + "\n")
            written += 1
            log(
                f"{cfg_name:9s} {ex.id:45s} findings={len(rec.findings)} calls={rec.llm_calls} "
                f"cost=${rec.cost_usd:.4f} {rec.latency_s:.1f}s {rec.stop_reason}"
            )
            if rec.stop_reason == "llm_error" and any("429" in e for e in rec.errors):
                log("rate limited (HTTP 429); stopping so the run can be resumed later")
                return written
            if pause_s:
                time.sleep(pause_s)
    return written
