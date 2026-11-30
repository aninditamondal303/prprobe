from __future__ import annotations

from prprobe.diff.parser import parse_diff
from prprobe.diff.risk import chunk_files, is_test_path, score_file, select_files


def _file_diff(path: str, added: list[str]) -> str:
    body = "\n".join(f"+{line}" for line in added)
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -0,0 +1,{len(added)} @@\n{body}\n"


def test_security_sensitive_file_outranks_docs() -> None:
    diff = parse_diff(
        _file_diff("docs/guide.md", ["some words"] * 5)
        + _file_diff("app/auth/login.py", ["if user.password == token:", "    session['admin'] = True"])
    )
    sel = select_files(diff, max_files=10, max_diff_lines=1000, exclude_globs=[])
    assert sel.files[0].path == "app/auth/login.py"
    assert "auth" in sel.risks["app/auth/login.py"].signals
    assert "low_value_path" in sel.risks["docs/guide.md"].signals


def test_sql_and_exec_signals() -> None:
    fd = parse_diff(
        _file_diff("svc/q.py", ['cur.execute("SELECT * FROM t WHERE id=" + x)', "subprocess.run(cmd, shell=True)"])
    ).files[0]
    risk = score_file(fd)
    assert {"sql", "exec"} <= set(risk.signals)


def test_test_files_are_down_weighted() -> None:
    a = score_file(parse_diff(_file_diff("app/x.py", ["try:", "    pass", "except Exception:"])).files[0])
    b = score_file(parse_diff(_file_diff("tests/test_x.py", ["try:", "    pass", "except Exception:"])).files[0])
    assert b.score < a.score
    assert is_test_path("tests/test_x.py") and is_test_path("pkg/foo_test.py")
    assert not is_test_path("app/contest.py")


def test_max_files_and_exclusions() -> None:
    text = "".join(_file_diff(f"m{i}.py", ["x = 1"]) for i in range(5)) + _file_diff("yarn.lock", ["a"])
    sel = select_files(parse_diff(text), max_files=3, max_diff_lines=1000, exclude_globs=["*.lock"])
    assert len(sel.files) == 3
    reasons = dict(sel.skipped)
    assert reasons["yarn.lock"] == "excluded_by_config"
    assert sum(1 for r in reasons.values() if r == "max_files") == 2


def test_max_diff_lines_keeps_at_least_one_file() -> None:
    text = _file_diff("big.py", ["x = 1"] * 50) + _file_diff("small.py", ["y = 2"])
    sel = select_files(parse_diff(text), max_files=10, max_diff_lines=10, exclude_globs=[])
    assert len(sel.files) == 1


def test_chunking_respects_budget_and_hunk_boundaries() -> None:
    hunks = "".join(f"@@ -{i * 10 + 1},1 +{i * 10 + 1},1 @@\n-old{i}\n+" + ("x" * 400) + "\n" for i in range(10))
    text = "diff --git a/big.py b/big.py\n--- a/big.py\n+++ b/big.py\n" + hunks
    text += _file_diff("other.py", ["z = 1"])
    files = parse_diff(text).files
    chunks = chunk_files(files, tokens_per_chunk=300)
    assert len(chunks) > 1
    for c in chunks:
        assert c.tokens <= 300 + 150  # a single hunk may exceed slightly; never split mid-hunk
    total_hunks = sum(len(f.hunks) for c in chunks for f in c.files if f.path == "big.py")
    assert total_hunks == 10


def test_related_files_grouped_together() -> None:
    text = (
        _file_diff("svc/a.py", ["x = 1"])
        + _file_diff("other/b.py", ["x = 1"])
        + _file_diff("svc/tests/test_a.py", ["x = 1"])
    )
    chunks = chunk_files(parse_diff(text).files, tokens_per_chunk=10_000)
    paths = [f.path for f in chunks[0].files]
    assert paths.index("svc/tests/test_a.py") == paths.index("svc/a.py") + 1
