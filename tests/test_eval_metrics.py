from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from prprobe.eval.dataset import Example, assign_split, load_dataset
from prprobe.eval.metrics import PostedFinding, RunRecord, compute, matches, wilson

TRUTH = {
    "o/r#1": ("bug", [("a.py", [10])]),
    "o/r#2": ("bug", [("b.py", [20, 21]), ("b2.py", [5])]),
    "o/r#3": ("clean", []),
    "o/r#4": ("clean", []),
}


def _rec(eid: str, *findings: tuple[str, int, str], **kw: object) -> RunRecord:
    return RunRecord(
        example_id=eid,
        config="full",
        kind=TRUTH[eid][0],
        findings=[PostedFinding(path=p, line=n, severity=s) for p, n, s in findings],
        **kw,
    )


def test_metrics_with_explicit_counts() -> None:
    records = [
        _rec("o/r#1", ("a.py", 12, "high"), ("a.py", 40, "medium"), cost_usd=0.01, latency_s=10, tool_calls=4),
        _rec("o/r#2", ("c.py", 20, "high"), cost_usd=0.02, latency_s=20, tool_calls=6, rejected=2),
        _rec("o/r#3", cost_usd=0.01, latency_s=5),
        _rec("o/r#4", ("x.py", 1, "low"), cost_usd=0.0, latency_s=5, ok=False),
    ]
    m = compute("full", records, TRUTH)
    d = m.as_dict()
    assert (m.bug_prs, m.clean_prs, m.caught) == (2, 2, 1)
    assert d["catch_rate"] == 0.5 and d["recall"] == 0.5
    assert (m.findings_total, m.findings_matching) == (4, 1) and d["precision"] == 0.25
    assert d["f1"] == pytest.approx(2 * 0.25 * 0.5 / 0.75, abs=1e-4)
    assert (m.clean_prs_flagged, d["clean_fp_rate"]) == (1, 0.5)
    assert d["cost_per_pr_usd"] == 0.01 and d["tool_calls_per_pr"] == 2.5
    assert d["failed_runs"] == 1 and d["rejected_in_verification"] == 2
    assert d["findings_by_severity"] == {"high": 2, "low": 1, "medium": 1}
    assert m.missed == ["o/r#2"] and m.false_positive_examples == ["o/r#4"]


def test_other_configs_and_unknown_ids_ignored() -> None:
    other = RunRecord(example_id="o/r#1", config="diff_only", kind="bug")
    unknown = RunRecord(example_id="z/z#9", config="full", kind="bug")
    m = compute("full", [other, unknown], TRUTH)
    assert m.runs == 0 and m.as_dict()["precision"] == 0.0


def test_match_tolerance() -> None:
    f = PostedFinding(path="a.py", line=13, severity="high")
    assert matches(f, [("a.py", [10])]) and not matches(f, [("a.py", [9])])
    assert not matches(f, [("b.py", [13])]) and not matches(f, [])
    assert matches(f, [("b.py", [1]), ("a.py", [16])])  # any location of a multi-location bug


def test_wilson_interval() -> None:
    lo, hi = wilson(5, 10)
    assert 0.23 < lo < 0.24 and 0.76 < hi < 0.77
    assert wilson(0, 0) == (0.0, 0.0)


def _example(**kw: object) -> dict[str, object]:
    base: dict[str, object] = {
        "id": "o/r#1",
        "repo": "o/r",
        "pr": 1,
        "url": "https://github.com/o/r/pull/1",
        "kind": "bug",
        "merge_style": "squash",
        "base": "a" * 40,
        "head": "b" * 40,
        "merge_commit": "b" * 40,
        "title": "t",
        "locations": [{"file": "a.py", "lines": [3]}],
        "fix_commit": "c" * 40,
        "split": "heldout",
    }
    base.update(kw)
    return base


def test_example_validation() -> None:
    assert Example.model_validate(_example()).scored
    assert not Example.model_validate(_example(label_confidence="low")).scored
    with pytest.raises(ValidationError):
        Example.model_validate(_example(locations=[]))
    with pytest.raises(ValidationError):
        Example.model_validate(_example(locations=[{"file": "a.py", "lines": []}]))
    with pytest.raises(ValidationError):
        Example.model_validate(_example(id="wrong"))
    Example.model_validate(_example(kind="clean", locations=[], fix_commit=None))
    with pytest.raises(ValidationError):
        Example.model_validate(_example(kind="clean"))


def test_load_dataset_rejects_duplicates(tmp_path: Path) -> None:
    p = tmp_path / "d.json"
    p.write_text(json.dumps({"examples": [_example(), _example()]}))
    with pytest.raises(ValueError, match="duplicate"):
        load_dataset(p)
    p.write_text(json.dumps({"examples": [_example(), _example(id="o/r#2", pr=2)]}))
    with pytest.raises(ValueError, match="same head"):
        load_dataset(p)


def test_split_is_deterministic() -> None:
    assert assign_split("o/r#1") == assign_split("o/r#1")
    splits = {assign_split(f"o/r#{i}") for i in range(50)}
    assert splits == {"dev", "heldout"}
