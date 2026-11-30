from __future__ import annotations

from prprobe.agent.verifier import verify_findings
from prprobe.config import ReviewConfig
from prprobe.models import FindingKind
from tests.conftest import draft


def test_valid_finding_accepted(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    acc, rej = verify_findings([draft()], utils_repo.diff, config, used_exec_evidence=False)
    assert len(acc) == 1 and not rej


def test_unchanged_line_rejected(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    d = draft(line=8, code_anchor="return items[len(items) - 1]", title="Index error on empty list")
    acc, rej = verify_findings([d], utils_repo.diff, config, used_exec_evidence=False)
    assert not acc and "not an added/modified line" in rej[0].rejection_reasons[0]


def test_file_not_in_diff_rejected(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    acc, rej = verify_findings([draft(path="app/report.py")], utils_repo.diff, config, False)
    assert not acc and "not part of the diff" in rej[0].rejection_reasons[0]


def test_off_by_n_line_relocated_by_anchor(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    acc, _ = verify_findings([draft(line=6)], utils_repo.diff, config, False)
    assert acc and acc[0].line == 4


def test_anchor_mismatch_rejected(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    d = draft(code_anchor="totally different code that is nowhere")
    acc, rej = verify_findings([d], utils_repo.diff, config, False)
    assert not acc and "code_anchor" in rej[0].rejection_reasons[0]


def test_severity_and_confidence_thresholds(utils_repo) -> None:  # type: ignore[no-untyped-def]
    cfg = ReviewConfig(provider="fake", severity_threshold="high", min_confidence=0.8)
    acc, rej = verify_findings(
        [draft(severity="medium"), draft(confidence=0.5, title="Another bug here")], utils_repo.diff, cfg, False
    )
    assert not acc
    reasons = " ".join(r for f in rej for r in f.rejection_reasons)
    assert "below threshold" in reasons and "below minimum" in reasons


def test_style_disabled_by_default(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    acc, rej = verify_findings([draft(kind="style", category="style")], utils_repo.diff, config, False)
    assert not acc and "style findings are disabled" in rej[0].rejection_reasons


def test_verified_bug_downgraded_without_tool_evidence(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    acc, _ = verify_findings([draft(kind="verified_bug")], utils_repo.diff, config, used_exec_evidence=False)
    assert acc[0].kind == FindingKind.LIKELY_BUG
    acc2, _ = verify_findings([draft(kind="verified_bug")], utils_repo.diff, config, used_exec_evidence=True)
    assert acc2[0].kind == FindingKind.VERIFIED_BUG


def test_duplicates_removed_keeping_strongest(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    a = draft(confidence=0.8)
    b = draft(confidence=0.95, title="Division uses n-1")
    acc, rej = verify_findings([a, b], utils_repo.diff, config, False)
    assert len(acc) == 1 and acc[0].confidence == 0.95
    assert "duplicate" in rej[0].rejection_reasons[0]


def test_max_comments_cap(utils_repo) -> None:  # type: ignore[no-untyped-def]
    cfg = ReviewConfig(provider="fake", budgets={"max_comments": 1})
    sql = draft(
        line=12,
        category="security",
        severity="critical",
        title="SQL injection in get_user",
        code_anchor='return db.execute("SELECT * FROM users WHERE id = " + user_id)',
    )
    acc, rej = verify_findings([draft(), sql], utils_repo.diff, cfg, False)
    assert [f.line for f in acc] == [12]  # critical ranked first
    assert "max_comments" in rej[0].rejection_reasons[0]


def test_not_selected_path_rejected(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    acc, rej = verify_findings([draft()], utils_repo.diff, config, False, reviewed_paths={"README.md"})
    assert not acc and "not selected" in rej[0].rejection_reasons[0]


def test_fingerprint_stable_across_line_moves(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    a, _ = verify_findings([draft()], utils_repo.diff, config, False)
    b, _ = verify_findings([draft(line=5)], utils_repo.diff, config, False)
    assert a[0].fingerprint == b[0].fingerprint
