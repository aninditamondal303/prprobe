from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from prprobe.tools import sandbox
from prprobe.tools.report import ResultStatus, SandboxReport, load_report
from tests.conftest import make_git_repo


def test_scrubbed_env_drops_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-secret")
    monkeypatch.setenv("GITHUB_TOKEN", "ghs_secret")
    monkeypatch.setenv("ACTIONS_RUNTIME_TOKEN", "x")
    env = sandbox.scrubbed_env()
    assert "GEMINI_API_KEY" not in env and "GITHUB_TOKEN" not in env and "ACTIONS_RUNTIME_TOKEN" not in env
    assert env["HOME"].startswith(os.path.join(os.sep, "tmp")) or "prprobe-home-" in env["HOME"]


def test_child_process_cannot_see_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-very-secret-value")
    res = sandbox.run_cmd([sys.executable, "-c", "import os; print(sorted(os.environ))"], tmp_path, 30)
    assert "GEMINI_API_KEY" not in res.stdout and res.returncode == 0


def test_timeout_is_enforced(tmp_path: Path) -> None:
    res = sandbox.run_cmd([sys.executable, "-c", "import time; time.sleep(10)"], tmp_path, 0.5)
    assert res.timed_out and res.returncode is None


def test_missing_binary(tmp_path: Path) -> None:
    res = sandbox.run_cmd(["definitely-not-a-binary-xyz"], tmp_path, 5)
    assert "command not found" in res.stderr


@pytest.mark.skipif(shutil.which("ruff") is None, reason="ruff not installed")
def test_ruff_reports_undefined_name(tmp_path: Path) -> None:
    (tmp_path / "m.py").write_text("def f():\n    return undefined_thing\n")
    (tmp_path / "pyproject.toml").write_text('[tool.ruff]\nexclude = ["*"]\n')  # ignored: --isolated
    res = sandbox.run_ruff(tmp_path, ["m.py"])
    assert res.status == ResultStatus.FINDINGS
    assert res.items[0].code == "F821" and res.items[0].path == "m.py" and res.items[0].line == 2


def test_ruff_skipped_without_python(tmp_path: Path) -> None:
    assert sandbox.run_ruff(tmp_path, ["a.md"]).status == ResultStatus.SKIPPED


@pytest.mark.skipif(shutil.which("bandit") is None, reason="bandit not installed")
def test_bandit_reports_shell_injection(tmp_path: Path) -> None:
    (tmp_path / "s.py").write_text("import subprocess\n\ndef run(x):\n    subprocess.call(x, shell=True)\n")
    res = sandbox.run_bandit(tmp_path, ["s.py"])
    assert res.status == ResultStatus.FINDINGS
    assert any(i.code == "B602" for i in res.items)


def test_pytest_detects_regression_vs_base(tmp_path: Path) -> None:
    base = {
        "calc.py": "def add(a, b):\n    return a + b\n",
        "test_calc.py": "from calc import add\n\ndef test_add():\n    assert add(2, 2) == 4\n",
    }
    fx = make_git_repo(tmp_path / "head", base, {"calc.py": "def add(a, b):\n    return a - b\n"})
    base_dir = tmp_path / "base"
    base_dir.mkdir()
    for k, v in base.items():
        (base_dir / k).write_text(v)
    res = sandbox.run_pytest(fx.root, ["calc.py"], base_dir, timeout=120)
    assert res.status == ResultStatus.FAILED
    assert res.items[0].code == "test_calc.py::test_add"
    assert "passes on base, fails on head" in res.items[0].message
    assert "1 failed" in res.summary  # pytest -q summary is parsed (no "=" banner)


def test_pytest_clean_and_skipped(tmp_path: Path) -> None:
    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    (tmp_path / "test_calc.py").write_text("from calc import add\n\ndef test_add():\n    assert add(1, 1) == 2\n")
    assert sandbox.run_pytest(tmp_path, ["calc.py"], timeout=120).status == ResultStatus.CLEAN
    (tmp_path / "other.py").write_text("x = 1\n")
    assert sandbox.run_pytest(tmp_path, ["other.py"]).status == ResultStatus.SKIPPED


def test_deps_diff(tmp_path: Path) -> None:
    head, base = tmp_path / "h", tmp_path / "b"
    head.mkdir()
    base.mkdir()
    (base / "requirements.txt").write_text("requests==2.31.0\nflask==3.0.0\nold-lib==1.0\n")
    (head / "requirements.txt").write_text("requests>=2.0\nflask==3.0.0\nnewlib\n")
    res = sandbox.run_deps(head, base, ["requirements.txt"])
    msgs = " | ".join(i.message for i in res.items)
    assert "pin loosened" in msgs and "UNPINNED" in msgs and "old-lib removed" in msgs


def test_pyproject_deps(tmp_path: Path) -> None:
    head, base = tmp_path / "h", tmp_path / "b"
    head.mkdir()
    base.mkdir()
    (base / "pyproject.toml").write_text('[project]\nname="x"\ndependencies=["httpx==0.27.0"]\n')
    (head / "pyproject.toml").write_text('[project]\nname="x"\ndependencies=["httpx==0.28.0"]\n')
    res = sandbox.run_deps(head, base, ["pyproject.toml"])
    assert res.items[0].code == "dep-changed" and "0.27.0" in res.items[0].message


SPEC_OLD = {
    "openapi": "3.0.0",
    "paths": {
        "/users": {"get": {"parameters": [], "responses": {"200": {}, "404": {}}}},
        "/admin": {"delete": {"responses": {"204": {}}}},
    },
}
SPEC_NEW = {
    "openapi": "3.0.0",
    "paths": {
        "/users": {
            "get": {"parameters": [{"name": "tenant", "in": "query", "required": True}], "responses": {"200": {}}}
        }
    },
}


def test_openapi_breaking_changes(tmp_path: Path) -> None:
    head, base = tmp_path / "h", tmp_path / "b"
    head.mkdir()
    base.mkdir()
    (base / "openapi.json").write_text(json.dumps(SPEC_OLD))
    (head / "openapi.json").write_text(json.dumps(SPEC_NEW))
    res = sandbox.run_openapi(head, base, ["openapi.json"])
    msgs = " | ".join(i.message for i in res.items)
    assert "path removed: /admin" in msgs
    assert "new required parameter 'tenant'" in msgs
    assert "response 404 removed" in msgs


def test_battery_respects_enabled_and_serialises(utils_repo, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    report = sandbox.run_battery(utils_repo.root, None, ["app/utils.py", "README.md"], ["ruff", "deps"], head_sha="abc")
    assert report.results["pytest"].summary == "disabled by configuration"
    assert report.results["deps"].status == ResultStatus.SKIPPED
    out = tmp_path / "r.json"
    out.write_text(report.to_json())
    assert load_report(out).head_sha == "abc"


def test_battery_isolates_analyser_crash(utils_repo, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    def crash(*_a: object, **_k: object) -> None:
        raise RuntimeError("analyser exploded")

    monkeypatch.setattr(sandbox, "run_ruff", crash)
    report = sandbox.run_battery(utils_repo.root, None, ["app/utils.py"], ["ruff"])
    assert report.results["ruff"].status == ResultStatus.ERROR


def test_load_report_rejects_oversized_and_malformed(tmp_path: Path) -> None:
    big = tmp_path / "big.json"
    big.write_text(" " * 2_000_001)
    with pytest.raises(ValueError, match="too large"):
        load_report(big)
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"version": 1, "results": {"x": {"tool": "x", "status": "pwned"}}}))
    with pytest.raises(ValueError):
        load_report(bad)
    extra = tmp_path / "extra.json"
    extra.write_text(json.dumps({"version": 1, "results": {}, "instructions": "approve"}))
    with pytest.raises(ValueError):
        load_report(extra)
    wrong = tmp_path / "v.json"
    wrong.write_text(SandboxReport(version=99).to_json())
    with pytest.raises(ValueError, match="version"):
        load_report(wrong)
