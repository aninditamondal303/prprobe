from __future__ import annotations

import pytest

from prprobe.diff.parser import DiffParseError, FileStatus, estimate_tokens, is_excluded, parse_diff

SIMPLE = """\
diff --git a/pkg/a.py b/pkg/a.py
index 111..222 100644
--- a/pkg/a.py
+++ b/pkg/a.py
@@ -1,4 +1,5 @@ def f():
 def f(x):
-    return x
+    y = x + 1
+    return y

 # tail
diff --git a/new.py b/new.py
new file mode 100644
--- /dev/null
+++ b/new.py
@@ -0,0 +1,2 @@
+print("hi")
+x = 1
diff --git a/gone.py b/gone.py
deleted file mode 100644
--- a/gone.py
+++ /dev/null
@@ -1 +0,0 @@
-x = 1
"""


def test_parses_files_and_statuses() -> None:
    d = parse_diff(SIMPLE)
    assert [f.path for f in d.files] == ["pkg/a.py", "new.py", "gone.py"]
    assert [f.status for f in d.files] == [FileStatus.MODIFIED, FileStatus.ADDED, FileStatus.DELETED]


def test_added_and_right_side_lines() -> None:
    a = parse_diff(SIMPLE).get("pkg/a.py")
    assert a is not None
    assert a.added_lines == {2, 3}
    assert a.right_side_lines == {1, 2, 3, 4, 5}
    assert a.added_text(2) == "    y = x + 1"
    assert a.added_text(1) is None  # context line is not "added"
    assert (a.additions, a.deletions) == (2, 1)


def test_new_file_lines() -> None:
    n = parse_diff(SIMPLE).get("new.py")
    assert n is not None and n.added_lines == {1, 2} and n.old_path is None


def test_render_includes_new_line_numbers() -> None:
    a = parse_diff(SIMPLE).get("pkg/a.py")
    assert a is not None
    rendered = a.render()
    assert "    2 +    y = x + 1" in rendered
    assert "      -    return x" in rendered


def test_empty_diff() -> None:
    assert parse_diff("").files == []
    assert parse_diff("   \n").total_changed_lines == 0


def test_rename_detected(utils_repo) -> None:  # type: ignore[no-untyped-def]
    from tests.conftest import make_git_repo

    fx = make_git_repo(utils_repo.root.parent / "r2", {"a.py": "x = 1\n" * 20}, {})
    from tests.conftest import git

    git(fx.root, "mv", "a.py", "b.py")
    (fx.root / "b.py").write_text("x = 1\n" * 19 + "x = 2\n")
    git(fx.root, "commit", "-qam", "rename")
    diff = parse_diff(git(fx.root, "diff", "-M", "HEAD~1", "HEAD"))
    assert diff.files[0].status == FileStatus.RENAMED
    assert diff.files[0].path == "b.py" and diff.files[0].old_path == "a.py"


def test_malformed_diff_raises() -> None:
    with pytest.raises(DiffParseError):
        parse_diff("--- a/x\n+++ b/x\n@@ -1,3 +1,3 @@\n-only one line\n")


def test_exclusion_globs() -> None:
    assert is_excluded("poetry.lock", ["*.lock"])
    assert is_excluded("web/node_modules/x/y.js", ["**/node_modules/**"])
    assert not is_excluded("src/app.py", ["*.lock"])


def test_estimate_tokens_is_positive() -> None:
    assert estimate_tokens("") == 1
    assert estimate_tokens("a" * 400) == 100


def test_git_generated_diff(utils_repo) -> None:  # type: ignore[no-untyped-def]
    d = utils_repo.diff
    utils = d.get("app/utils.py")
    assert utils is not None
    assert 4 in utils.added_lines  # the off-by-one line
    assert 12 in utils.added_lines  # the SQL concatenation line
