"""Command-line entry points.

``prprobe sandbox``  — UNTRUSTED zone. Runs the analyser battery on PR code. No secrets.
``prprobe review``   — TRUSTED zone. Runs the agent (has the LLM key) and publishes a review.
                       Never executes PR code; the head checkout is only read as data.
``prprobe local``    — Review a local git range (for development and benchmarks).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

from prprobe.agent.loop import PRInfo, ReviewAgent
from prprobe.config import ReviewConfig, load_config
from prprobe.context.repo import Repo
from prprobe.diff.parser import parse_diff
from prprobe.github.client import GitHubClient
from prprobe.llm.base import LLMError
from prprobe.llm.factory import make_provider
from prprobe.logs import EventLogger
from prprobe.models import ReviewResult
from prprobe.review.publish import publish
from prprobe.review.render import render_comment, render_summary
from prprobe.security.redact import Redactor
from prprobe.tools import sandbox as sandbox_mod
from prprobe.tools.agent_tools import AgentContext
from prprobe.tools.report import SandboxReport, load_report
from prprobe.tools.sandbox import run_battery


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True, errors="replace").stdout


def _write_step_summary(text: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")


def _config(args: argparse.Namespace) -> ReviewConfig:
    overrides: dict[str, object] = {}
    for key in ("provider", "model"):
        val = getattr(args, key, None)
        if val:
            overrides[key] = val
    cfg_path = Path(args.config) if getattr(args, "config", None) else None
    return load_config(cfg_path, overrides=overrides)


# ---------------------------------------------------------------------------------------------
def cmd_sandbox(args: argparse.Namespace) -> int:
    head = Path(args.head).resolve()
    base = Path(args.base).resolve() if args.base else None
    diff = parse_diff(Path(args.diff).read_text(encoding="utf-8", errors="replace"))
    changed = [f.path for f in diff.files]
    enabled = [t.strip() for t in args.tools.split(",") if t.strip()]
    if args.child_pythonpath:
        sandbox_mod.CHILD_PYTHONPATH[:] = [p for p in args.child_pythonpath.split(os.pathsep) if p]
    report = run_battery(head, base, changed, enabled, head_sha=args.head_sha or "", base_sha=args.base_sha or "")
    Path(args.out).write_text(report.to_json(), encoding="utf-8")
    for name, res in report.results.items():
        print(f"{name}: {res.status.value} — {res.summary}")
    return 0


def cmd_resolve(args: argparse.Namespace) -> int:
    """Resolve PR number/base from the GitHub API using the event's head SHA (trusted)."""
    gh = GitHubClient(os.environ.get("GITHUB_TOKEN", ""), args.repo)
    number = gh.find_open_pull_by_head_sha(args.head_sha)
    outputs = {"skip": "true"}
    if number is not None:
        pr = gh.get_pull(number)
        if pr.head_sha == args.head_sha and not pr.draft:
            outputs = {
                "skip": "false",
                "number": str(number),
                "base_sha": pr.base_sha,
                "head_sha": pr.head_sha,
                "head_repo": pr.head_repo or args.repo,
            }
    out_path = os.environ.get("GITHUB_OUTPUT")
    lines = "\n".join(f"{k}={v}" for k, v in outputs.items())
    if out_path:
        with open(out_path, "a", encoding="utf-8") as fh:
            fh.write(lines + "\n")
    print(lines)
    return 0


def _print_result(result: ReviewResult) -> None:
    print(
        json.dumps(
            {
                "accepted": len(result.accepted),
                "rejected": len(result.rejected),
                "stop_reason": result.stop_reason,
                "steps": result.steps,
                "tool_calls": len(result.tool_calls),
                "usage": result.usage.model_dump(),
                "latency_s": result.latency_s,
                "errors": result.errors,
                "security_events": result.security_events,
            },
            indent=2,
        )
    )


def cmd_review(args: argparse.Namespace) -> int:
    redactor = Redactor()
    logger = EventLogger(redactor, run_id=uuid.uuid4().hex[:8])
    config = _config(args)
    try:
        provider = make_provider(config.provider)
    except LLMError as exc:
        # Not configured (e.g. secret missing, or a fork without access): warn, don't fail CI.
        print(f"::warning title=PRobe not configured::{exc}. Add the API key as a repository secret.")
        return 0
    token = os.environ.get("GITHUB_TOKEN", "")
    gh = GitHubClient(token, args.repo)
    pr = gh.get_pull(args.pr)
    if args.expected_head_sha and pr.head_sha != args.expected_head_sha:
        # The PR moved on (or the artifact names the wrong PR): never comment on stale code.
        logger.log("skip", reason="head_sha_mismatch", expected=args.expected_head_sha, actual=pr.head_sha)
        print("PR head changed since the sandbox run; skipping (a newer run will review it).")
        return 0
    diff_text = gh.get_diff(args.pr)
    diff = parse_diff(diff_text)
    repo_dir = Path(args.repo_dir)
    ctx_repo = Repo(repo_dir)
    base_repo = Repo(Path(args.base_dir)) if args.base_dir else None
    sandbox: SandboxReport | None = None
    if args.sandbox_report and Path(args.sandbox_report).is_file():
        try:
            sandbox = load_report(Path(args.sandbox_report))
            if sandbox.head_sha and sandbox.head_sha != pr.head_sha:
                logger.log("sandbox_report_ignored", reason="head_sha_mismatch")
                sandbox = None
        except (ValueError, OSError) as exc:
            logger.log("sandbox_report_invalid", error=str(exc)[:300])
            sandbox = None

    agent = ReviewAgent(
        provider,
        config,
        AgentContext(repo=ctx_repo, diff=diff, base_repo=base_repo, sandbox=sandbox),
        PRInfo(
            repo=args.repo,
            number=args.pr,
            title=pr.title,
            body=pr.body,
            base_sha=pr.base_sha,
            head_sha=pr.head_sha,
            commit_messages=gh.get_commit_messages(args.pr),
        ),
        logger=logger,
        redactor=redactor,
    )
    result = agent.run()
    if args.output:
        Path(args.output).write_text(result.model_dump_json(indent=2), encoding="utf-8")
    _print_result(result)

    posted = 0
    if args.publish:
        outcome = publish(gh, args.pr, pr.head_sha, result, diff, config.model, post_when_clean=args.post_when_clean)
        posted = outcome.posted
        logger.log(
            "publish",
            posted=outcome.posted,
            duplicates=outcome.skipped_duplicates,
            invalid=outcome.skipped_invalid,
            errors=outcome.errors,
            url=outcome.review_url,
        )
    _write_step_summary(render_summary(result, posted, config.model))
    return 0


def cmd_local(args: argparse.Namespace) -> int:
    redactor = Redactor()
    logger = EventLogger(redactor, run_id=uuid.uuid4().hex[:8])
    config = _config(args)
    repo_dir = Path(args.repo_dir).resolve()
    diff = parse_diff(_git(repo_dir, "diff", "--no-color", "--no-ext-diff", f"{args.base}...{args.head}"))
    sandbox = load_report(Path(args.sandbox_report)) if args.sandbox_report else None
    agent = ReviewAgent(
        make_provider(config.provider),
        config,
        AgentContext(repo=Repo(repo_dir), diff=diff, sandbox=sandbox),
        PRInfo(title=args.title or "", body=""),
        logger=logger,
        redactor=redactor,
    )
    result = agent.run()
    if args.output:
        Path(args.output).write_text(result.model_dump_json(indent=2), encoding="utf-8")
    for f in result.accepted:
        print(f"\n--- {f.path}:{f.line}\n{render_comment(f)}")
    _print_result(result)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="prprobe", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("sandbox", help="run analysers on untrusted PR code (no secrets)")
    s.add_argument("--head", required=True)
    s.add_argument("--base")
    s.add_argument("--diff", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--tools", default="ruff,bandit,pytest,deps,openapi")
    s.add_argument("--head-sha")
    s.add_argument("--base-sha")
    s.add_argument("--child-pythonpath", help="extra import paths for PR tests (installed PR deps)")
    s.set_defaults(func=cmd_sandbox)

    rs = sub.add_parser("resolve", help="find the PR for a trusted head SHA and emit step outputs")
    rs.add_argument("--repo", required=True)
    rs.add_argument("--head-sha", required=True)
    rs.set_defaults(func=cmd_resolve)

    r = sub.add_parser("review", help="run the agent and optionally publish a review")
    r.add_argument("--repo", required=True, help="owner/name")
    r.add_argument("--pr", required=True, type=int)
    r.add_argument("--repo-dir", required=True, help="checkout of the PR head (read as data only)")
    r.add_argument("--base-dir")
    r.add_argument("--sandbox-report")
    r.add_argument("--expected-head-sha")
    r.add_argument("--config")
    r.add_argument("--provider")
    r.add_argument("--model")
    r.add_argument("--output")
    r.add_argument("--publish", action="store_true")
    r.add_argument("--post-when-clean", action="store_true")
    r.set_defaults(func=cmd_review)

    lo = sub.add_parser("local", help="review a local git range")
    lo.add_argument("--repo-dir", default=".")
    lo.add_argument("--base", required=True)
    lo.add_argument("--head", default="HEAD")
    lo.add_argument("--title")
    lo.add_argument("--sandbox-report")
    lo.add_argument("--config")
    lo.add_argument("--provider")
    lo.add_argument("--model")
    lo.add_argument("--output")
    lo.set_defaults(func=cmd_local)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:
        # Never crash with a traceback that might include request details; redact and fail.
        print(f"prprobe: error: {Redactor().redact(str(exc))[:500]}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
