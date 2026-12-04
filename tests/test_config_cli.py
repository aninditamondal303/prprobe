from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx
from pydantic import ValidationError

from prprobe import cli
from prprobe.config import load_config
from prprobe.github.client import API
from prprobe.llm.fake import FakeProvider, call
from tests.conftest import draft


def test_defaults() -> None:
    cfg = load_config(env={})
    assert cfg.provider == "gemini" and cfg.model == "gemini-3.5-flash-lite"
    assert cfg.severity_threshold.value == "medium" and cfg.min_confidence == 0.7
    assert not cfg.allow_style and cfg.budgets.max_comments == 8


def test_precedence_file_env_overrides(tmp_path: Path) -> None:
    f = tmp_path / ".prprobe.yml"
    f.write_text("model: from-file\nbudgets:\n  max_steps: 5\n  max_files: 9\n")
    cfg = load_config(
        f, env={"PRPROBE_MAX_STEPS": "7", "PRPROBE_ENABLED_TOOLS": "ruff, deps"}, overrides={"model": "from-cli"}
    )
    assert cfg.model == "from-cli" and cfg.budgets.max_steps == 7 and cfg.budgets.max_files == 9
    assert cfg.enabled_exec_tools == ["ruff", "deps"]


def test_invalid_config_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        load_config(env={"PRPROBE_ENABLED_TOOLS": "ruff,curl"})
    with pytest.raises(ValidationError):
        load_config(env={"PRPROBE_MAX_STEPS": "1000"})
    with pytest.raises(ValidationError):
        load_config(overrides={"unknown_key": 1}, env={})
    bad = tmp_path / "c.yml"
    bad.write_text("- a\n- b\n")
    with pytest.raises(ValueError):
        load_config(bad, env={})


def test_cli_sandbox_command(utils_repo, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    diff = tmp_path / "pr.diff"
    diff.write_text(utils_repo.diff_text)
    out = tmp_path / "report.json"
    rc = cli.main(
        [
            "sandbox",
            "--head",
            str(utils_repo.root),
            "--diff",
            str(diff),
            "--out",
            str(out),
            "--tools",
            "deps,openapi",
            "--head-sha",
            utils_repo.head,
        ]
    )
    assert rc == 0
    data = json.loads(out.read_text())
    assert data["head_sha"] == utils_repo.head and data["results"]["ruff"]["status"] == "skipped"


def _mock_github(fx, head_sha: str) -> None:  # type: ignore[no-untyped-def]
    base = f"{API}/repos/o/r/pulls/5"
    respx.get(base, headers={"accept": "application/vnd.github.v3.diff"}).mock(
        return_value=httpx.Response(200, text=fx.diff_text)
    )
    respx.get(base).mock(
        return_value=httpx.Response(
            200,
            json={
                "title": "t",
                "body": "b",
                "draft": False,
                "base": {"sha": fx.base, "repo": {"full_name": "o/r"}},
                "head": {"sha": head_sha, "repo": {"full_name": "o/r"}},
            },
        )
    )
    respx.get(f"{base}/commits").mock(return_value=httpx.Response(200, json=[{"commit": {"message": "m"}}]))
    respx.get(f"{base}/comments").mock(return_value=httpx.Response(200, json=[]))


@respx.mock
def test_cli_review_end_to_end_with_fake_provider(utils_repo, tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    _mock_github(utils_repo, utils_repo.head)
    review = respx.post(f"{API}/repos/o/r/pulls/5/reviews").mock(return_value=httpx.Response(200, json={}))
    fake = FakeProvider([call("submit_review", {"findings": [draft().model_dump(mode="json")]})])
    monkeypatch.setattr(cli, "make_provider", lambda _name: fake)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    out = tmp_path / "result.json"
    rc = cli.main(
        [
            "review",
            "--repo",
            "o/r",
            "--pr",
            "5",
            "--repo-dir",
            str(utils_repo.root),
            "--provider",
            "fake",
            "--output",
            str(out),
            "--publish",
            "--expected-head-sha",
            utils_repo.head,
        ]
    )
    assert rc == 0
    payload = json.loads(review.calls[0].request.content)
    assert payload["comments"][0]["line"] == 4
    assert json.loads(out.read_text())["accepted"][0]["path"] == "app/utils.py"
    assert "PRobe review" in summary.read_text()


@respx.mock
def test_cli_review_skips_when_head_moved(utils_repo, monkeypatch, capsys) -> None:  # type: ignore[no-untyped-def]
    _mock_github(utils_repo, "newer-sha")
    monkeypatch.setattr(cli, "make_provider", lambda _name: FakeProvider([]))
    rc = cli.main(
        [
            "review",
            "--repo",
            "o/r",
            "--pr",
            "5",
            "--repo-dir",
            str(utils_repo.root),
            "--provider",
            "fake",
            "--publish",
            "--expected-head-sha",
            utils_repo.head,
        ]
    )
    assert rc == 0 and "skipping" in capsys.readouterr().out


def test_cli_local(utils_repo, monkeypatch, capsys) -> None:  # type: ignore[no-untyped-def]
    fake = FakeProvider(
        [
            call("submit_review", {"findings": [draft().model_dump(mode="json")]}),
            call("submit_verdicts", {"verdicts": [{"index": 0, "verdict": "keep", "confidence": 0.9, "reason": "ok"}]}),
        ]
    )
    monkeypatch.setattr(cli, "make_provider", lambda _name: fake)
    rc = cli.main(
        [
            "local",
            "--repo-dir",
            str(utils_repo.root),
            "--base",
            utils_repo.base,
            "--head",
            utils_repo.head,
            "--provider",
            "fake",
        ]
    )
    assert rc == 0 and "app/utils.py:4" in capsys.readouterr().out


def test_cli_errors_are_redacted(capsys, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    secret = "ghp_" + "S" * 36

    def boom(_args: object) -> int:
        raise RuntimeError(f"failure with {secret}")

    parser = cli.build_parser()
    args = parser.parse_args(["local", "--base", "x"])
    monkeypatch.setattr(cli, "cmd_local", boom)
    monkeypatch.setattr(cli, "build_parser", lambda: _Parser(args, boom))
    assert cli.main([]) == 2
    assert secret not in capsys.readouterr().err


class _Parser:
    def __init__(self, args: object, fn: object) -> None:
        self.args, self.fn = args, fn

    def parse_args(self, _argv: object) -> object:
        self.args.func = self.fn  # type: ignore[attr-defined]
        return self.args


def test_cli_review_warns_when_key_missing(utils_repo, capsys, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    rc = cli.main(["review", "--repo", "o/r", "--pr", "5", "--repo-dir", str(utils_repo.root), "--provider", "gemini"])
    assert rc == 0 and "::warning" in capsys.readouterr().out
