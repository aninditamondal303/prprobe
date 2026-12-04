from __future__ import annotations

import json
from pathlib import Path

from prprobe.config import ReviewConfig
from prprobe.eval.dataset import Example
from prprobe.eval.metrics import RunRecord, compute
from prprobe.eval.runner import ABLATIONS, build_reports, run
from prprobe.llm.base import LLMResponse, Message, ToolSpec
from prprobe.llm.fake import FakeProvider, call
from tests.conftest import BASE_UTILS, HEAD_UTILS, draft, make_git_repo


def _setup(tmp_path: Path) -> tuple[list[Example], Path]:
    clones = tmp_path / "clones"
    fx = make_git_repo(
        clones / "o__r", {"app/__init__.py": "", "app/utils.py": BASE_UTILS}, {"app/utils.py": HEAD_UTILS}
    )
    ex = Example(
        id="o/r#1",
        repo="o/r",
        pr=1,
        url="u",
        kind="bug",
        merge_style="squash",
        base=fx.base,
        head=fx.head,
        merge_commit=fx.head,
        title="Tweak average",
        locations=[{"file": "app/utils.py", "lines": [4]}],
        fix_commit="f" * 40,
        split="heldout",
    )
    return [ex], clones


def _provider_seen_tools() -> tuple[FakeProvider, list[list[str]]]:
    seen: list[list[str]] = []

    def respond(system: str, messages: list[Message], tools: list[ToolSpec]) -> LLMResponse:
        names = [t.name for t in tools]
        seen.append(names)
        if names == ["submit_verdicts"]:
            return call(
                "submit_verdicts", {"verdicts": [{"index": 0, "verdict": "keep", "confidence": 0.9, "reason": "real"}]}
            )
        return call("submit_review", {"findings": [draft().model_dump(mode="json")]})

    return FakeProvider(respond), seen


def test_runner_all_ablations_and_resume(tmp_path: Path) -> None:
    examples, clones = _setup(tmp_path)
    reports = tmp_path / "reports"
    build_reports(examples, clones, tmp_path / "wd", reports)
    assert len(list(reports.glob("*.json"))) == 1

    provider, seen = _provider_seen_tools()
    out = tmp_path / "runs.jsonl"
    n = run(
        examples,
        list(ABLATIONS),
        ReviewConfig(provider="fake"),
        lambda: provider,
        clones,
        tmp_path / "wd",
        reports,
        out,
        log=lambda _s: None,
    )
    assert n == 4
    # diff_only exposes only submit_review; tools/full add sandbox results; full adds a critic call
    assert seen[0] == ["submit_review"]
    assert "get_tool_results" not in seen[1] and "read_file" in seen[1]
    assert "get_tool_results" in seen[2]
    assert seen[-1] == ["submit_verdicts"]

    records = [RunRecord.model_validate_json(line) for line in out.read_text().splitlines()]
    truth = {"o/r#1": ("bug", examples[0].truth)}
    for cfg in ABLATIONS:
        m = compute(cfg, records, truth)
        assert m.caught == 1 and m.precision == 1.0

    # Resumable: a second run writes nothing new
    assert (
        run(
            examples,
            list(ABLATIONS),
            ReviewConfig(provider="fake"),
            lambda: provider,
            clones,
            tmp_path / "wd",
            reports,
            out,
            log=lambda _s: None,
        )
        == 0
    )
    assert all(json.loads(line)["ok"] for line in out.read_text().splitlines())
