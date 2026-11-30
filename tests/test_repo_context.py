from __future__ import annotations

import os
from pathlib import Path

import pytest

from prprobe.context.repo import PathError, Repo


def test_read_lines_and_symbols(utils_repo) -> None:  # type: ignore[no-untyped-def]
    repo: Repo = utils_repo.repo
    lines = repo.read_lines("app/utils.py", 1, 2)
    assert lines[0] == (1, "def average(values):")
    names = {s.qualname for s in repo.symbols}
    assert {"average", "last_item", "get_user"} <= names
    sym = repo.enclosing_symbol("app/utils.py", 4)
    assert sym is not None and sym.name == "average"


def test_find_callers_excludes_definition(utils_repo) -> None:  # type: ignore[no-untyped-def]
    hits = utils_repo.repo.find_callers("average")
    paths = {p for p, _, _ in hits}
    assert "app/report.py" in paths
    assert all(not t.startswith("def average") for _, _, t in hits)


def test_find_tests(utils_repo) -> None:  # type: ignore[no-untyped-def]
    assert utils_repo.repo.find_tests("app/utils.py") == ["tests/test_utils.py"]


def test_search_literal_and_regex(utils_repo) -> None:  # type: ignore[no-untyped-def]
    repo = utils_repo.repo
    assert repo.search("SELECT * FROM users")[0][0] == "app/utils.py"
    assert repo.search(r"def \w+_item", regex=True)
    assert repo.search("average", glob="tests/*")[0][0] == "tests/test_utils.py"


@pytest.mark.parametrize("bad", ["../etc/passwd", "/etc/passwd", "app/../../x", "a\x00b", ""])
def test_path_traversal_rejected(utils_repo, bad: str) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(PathError):
        utils_repo.repo.resolve(bad)


def test_symlink_escape_rejected(utils_repo, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    secret = tmp_path / "outside_secret.txt"
    secret.write_text("TOP SECRET")
    os.symlink(secret, utils_repo.root / "link.txt")
    with pytest.raises(PathError, match="escapes"):
        utils_repo.repo.read_text("link.txt")
    assert "link.txt" not in Repo(utils_repo.root).files  # symlinks are never enumerated


@pytest.mark.parametrize("name", [".env", ".env.production", "deploy.pem", "id_rsa", ".npmrc"])
def test_sensitive_files_denied(utils_repo, name: str) -> None:  # type: ignore[no-untyped-def]
    (utils_repo.root / name).write_text("API_KEY=abc")
    with pytest.raises(PathError, match="denied"):
        utils_repo.repo.read_text(name)
    assert name not in Repo(utils_repo.root).files


def test_git_dir_not_readable(utils_repo) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(PathError):
        utils_repo.repo.read_text(".git/config")


def test_redos_pattern_rejected(utils_repo) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(ValueError, match="nested quantifiers"):
        utils_repo.repo.search(r"(a+)+$", regex=True)
    with pytest.raises(ValueError, match="invalid regex"):
        utils_repo.repo.search(r"([unclosed", regex=True)


def test_binary_and_large_files(utils_repo) -> None:  # type: ignore[no-untyped-def]
    (utils_repo.root / "blob.bin").write_bytes(b"\x00\x01\x02" * 10)
    with pytest.raises(PathError, match="binary"):
        utils_repo.repo.read_text("blob.bin")
    (utils_repo.root / "huge.txt").write_text("x" * 1_000_001)
    with pytest.raises(PathError, match="too large"):
        utils_repo.repo.read_text("huge.txt")


def test_callers_requires_identifier(utils_repo) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(ValueError):
        utils_repo.repo.find_callers("x); import os")


def test_syntax_error_files_are_skipped(utils_repo) -> None:  # type: ignore[no-untyped-def]
    (utils_repo.root / "broken.py").write_text("def (:\n")
    assert Repo(utils_repo.root).symbols_in("broken.py") == []
