from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from prprobe.config import ReviewConfig
from prprobe.context.repo import Repo
from prprobe.diff.parser import ParsedDiff, parse_diff
from prprobe.models import FindingDraft


def git(cwd: Path, *args: str) -> str:
    env = {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "HOME": str(cwd),
    }
    return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True).stdout


@dataclass
class GitFixture:
    root: Path
    base: str
    head: str
    diff_text: str

    @property
    def diff(self) -> ParsedDiff:
        return parse_diff(self.diff_text)

    @property
    def repo(self) -> Repo:
        return Repo(self.root)


def make_git_repo(tmp: Path, base_files: dict[str, str], head_files: dict[str, str | None]) -> GitFixture:
    tmp.mkdir(parents=True, exist_ok=True)
    git(tmp, "init", "-q", "-b", "main")
    for rel, content in base_files.items():
        p = tmp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    git(tmp, "add", "-A")
    git(tmp, "commit", "-q", "-m", "base")
    base = git(tmp, "rev-parse", "HEAD").strip()
    for rel, content in head_files.items():
        p = tmp / rel
        if content is None:
            p.unlink()
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
    git(tmp, "add", "-A")
    git(tmp, "commit", "-q", "--allow-empty", "-m", "head")
    head = git(tmp, "rev-parse", "HEAD").strip()
    diff = git(tmp, "diff", "--no-color", f"{base}...{head}")
    return GitFixture(tmp, base, head, diff)


BASE_UTILS = """\
def average(values):
    if not values:
        return 0.0
    return sum(values) / len(values)


def last_item(items):
    return items[len(items) - 1]
"""

HEAD_UTILS = """\
def average(values):
    if not values:
        return 0.0
    return sum(values) / (len(values) - 1)


def last_item(items):
    return items[len(items) - 1]


def get_user(db, user_id):
    return db.execute("SELECT * FROM users WHERE id = " + user_id)
"""

CALLER = """\
from app.utils import average


def report(scores):
    return {"mean": average(scores)}
"""

TEST_UTILS = """\
from app.utils import average


def test_average():
    assert average([2, 4]) == 3
"""


@pytest.fixture
def utils_repo(tmp_path: Path) -> GitFixture:
    return make_git_repo(
        tmp_path / "repo",
        {
            "app/__init__.py": "",
            "app/utils.py": BASE_UTILS,
            "app/report.py": CALLER,
            "tests/test_utils.py": TEST_UTILS,
            "README.md": "# demo\n",
        },
        {"app/utils.py": HEAD_UTILS, "README.md": "# demo\n\nmore docs\n"},
    )


@pytest.fixture
def config() -> ReviewConfig:
    return ReviewConfig(provider="fake", model="gemini-3.5-flash-lite")


def draft(**overrides: object) -> FindingDraft:
    data: dict[str, object] = {
        "path": "app/utils.py",
        "line": 4,
        "severity": "high",
        "kind": "likely_bug",
        "category": "logic",
        "confidence": 0.9,
        "title": "Off-by-one divisor in average",
        "problem": "The divisor subtracts one from the length of values.",
        "failure_scenario": "average([5]) divides by zero and raises ZeroDivisionError.",
        "why_incorrect": "The arithmetic mean divides by the number of elements, not n-1.",
        "suggested_fix": "return sum(values) / len(values)",
        "evidence": ["line 4: return sum(values) / (len(values) - 1)"],
        "code_anchor": "return sum(values) / (len(values) - 1)",
    }
    data.update(overrides)
    return FindingDraft.model_validate(data)
