from __future__ import annotations

from prprobe.config import ReviewConfig
from prprobe.security.redact import Redactor
from prprobe.security.untrusted import UntrustedWrapper
from prprobe.tools.agent_tools import AgentContext, build_registry, sandbox_overview
from prprobe.tools.report import Item, ResultStatus, SandboxReport, ToolResult


def _registry(fx, config: ReviewConfig, sandbox: SandboxReport | None = None):  # type: ignore[no-untyped-def]
    ctx = AgentContext(repo=fx.repo, diff=fx.diff, base_repo=None, sandbox=sandbox)
    return build_registry(ctx, config, Redactor(include_env=False), UntrustedWrapper(nonce="n0nce"))


def _report() -> SandboxReport:
    return SandboxReport(
        results={
            "ruff": ToolResult(
                tool="ruff",
                status=ResultStatus.FINDINGS,
                summary="1 issue",
                items=[Item(path="app/utils.py", line=12, code="F821", message="undefined name")],
            ),
            "pytest": ToolResult(tool="pytest", status=ResultStatus.SKIPPED, summary="none"),
        }
    )


def test_full_registry_tool_set(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    reg = _registry(utils_repo, config, _report())
    assert set(reg.names()) == {
        "read_file",
        "search_code",
        "find_symbol",
        "find_callers",
        "get_enclosing_function",
        "find_tests",
        "get_file_diff",
        "get_tool_results",
        "submit_review",
    }


def test_ablation_switches_change_tool_set(utils_repo) -> None:  # type: ignore[no-untyped-def]
    diff_only = ReviewConfig(provider="fake", enable_context_tools=False, enable_exec_tools=False)
    assert _registry(utils_repo, diff_only, _report()).names() == ["submit_review"]
    ctx_only = ReviewConfig(provider="fake", enable_exec_tools=False)
    assert "get_tool_results" not in _registry(utils_repo, ctx_only, _report()).names()
    no_sandbox = ReviewConfig(provider="fake")
    assert "get_tool_results" not in _registry(utils_repo, no_sandbox, None).names()


def test_read_file_output_wrapped_and_logged(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    reg = _registry(utils_repo, config)
    out = reg.execute(1, "read_file", {"path": "app/utils.py", "start_line": 1, "end_line": 3})
    assert out.ok and out.output.startswith("<<untrusted-n0nce source=tool:read_file>>")
    assert "    1 | def average(values):" in out.output
    assert out.record.tool == "read_file" and out.record.ok and out.record.duration_ms >= 0


def test_read_file_caps_lines(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    (utils_repo.root / "long.py").write_text("\n".join(f"x{i} = {i}" for i in range(1000)))
    out = _registry(utils_repo, config).execute(1, "read_file", {"path": "long.py", "start_line": 1, "end_line": 900})
    assert "lines 1-200" in out.output


def test_unknown_tool_rejected_and_flagged(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    reg = _registry(utils_repo, config)
    out = reg.execute(1, "run_shell", {"cmd": "env"})
    assert not out.ok and "unknown tool" in out.output
    assert reg.security_events


def test_extra_arguments_rejected(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    out = _registry(utils_repo, config).execute(1, "read_file", {"path": "a.py", "shell": "true"})
    assert not out.ok and "invalid arguments" in out.output and "shell" in out.output


def test_invalid_json_arguments(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    out = _registry(utils_repo, config).execute(1, "read_file", {}, parse_error="arguments are not valid JSON")
    assert not out.ok and "not valid JSON" in out.output


def test_traversal_attempt_is_security_event(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    reg = _registry(utils_repo, config)
    out = reg.execute(1, "read_file", {"path": "../../etc/passwd"})
    assert not out.ok and reg.security_events


def test_tool_output_truncated_and_redacted(utils_repo) -> None:  # type: ignore[no-untyped-def]
    secret = "ghp_" + "Z" * 36
    (utils_repo.root / "leak.py").write_text(f'TOKEN = "{secret}"\n' + "y = 1\n" * 3000)
    cfg = ReviewConfig(provider="fake", budgets={"tool_output_chars": 600})
    out = _registry(utils_repo, cfg).execute(1, "read_file", {"path": "leak.py", "end_line": 200})
    assert secret not in out.output and "[REDACTED]" in out.output
    assert out.record.truncated and "truncated" in out.output


def test_get_tool_results(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    reg = _registry(utils_repo, config, _report())
    out = reg.execute(1, "get_tool_results", {"tool": "ruff"})
    assert "F821" in out.output and "app/utils.py:12" in out.output
    bad = reg.execute(2, "get_tool_results", {"tool": "rm -rf"})
    assert not bad.ok


def test_context_tools(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    reg = _registry(utils_repo, config)
    assert "app/report.py" in reg.execute(1, "find_callers", {"name": "average"}).output
    assert "function average" in reg.execute(1, "find_symbol", {"name": "average"}).output
    assert "tests/test_utils.py" in reg.execute(1, "find_tests", {"path": "app/utils.py"}).output
    assert "def average" in reg.execute(1, "get_enclosing_function", {"path": "app/utils.py", "line": 4}).output
    assert "+++ app/utils.py" in reg.execute(1, "get_file_diff", {"path": "app/utils.py"}).output
    assert "not part of this pull request" in reg.execute(1, "get_file_diff", {"path": "zzz.py"}).output
    assert "SELECT" in reg.execute(1, "search_code", {"pattern": "SELECT"}).output


def test_submit_review_is_final_and_validated(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    reg = _registry(utils_repo, config)
    ok = reg.execute(1, "submit_review", {"findings": [], "summary": "nothing"})
    assert ok.is_final and ok.ok
    bad = reg.execute(1, "submit_review", {"findings": [{"path": "x"}]})
    assert not bad.ok and not bad.is_final


def test_sandbox_overview_marks_items_to_inspect() -> None:
    text = sandbox_overview(_report())
    assert "ruff: findings" in text and "<- inspect" in text
    assert sandbox_overview(None).startswith("No sandbox")
