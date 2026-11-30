"""Deterministic risk scoring and context-aware chunking of large diffs.

No LLM is involved here: ranking files by risk is a cheap, explainable heuristic, and keeping it
deterministic makes the agent's input reproducible across runs and ablations.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from prprobe.diff.parser import FileDiff, FileStatus, Hunk, ParsedDiff, estimate_tokens, is_excluded

# (signal name, weight, regex applied to added/removed line text)
_CONTENT_SIGNALS: list[tuple[str, float, re.Pattern[str]]] = [
    (
        "auth",
        3.0,
        re.compile(
            r"(?i)\b(auth|login|logout|password|passwd|permission|is_admin|role|jwt|session|token|csrf|oauth|acl)\b"
        ),
    ),
    (
        "crypto",
        2.5,
        re.compile(r"(?i)\b(hashlib|bcrypt|hmac|encrypt|decrypt|cipher|random\.|secrets\.|ssl|tls|verify\s*=)"),
    ),
    (
        "sql",
        3.0,
        re.compile(
            r"(?i)(\bselect\b.+\bfrom\b|\binsert\s+into\b|\bupdate\b.+\bset\b|\bdelete\s+from\b|execute\(|cursor|\.raw\(|text\()"
        ),
    ),
    (
        "exec",
        3.0,
        re.compile(
            r"(?i)\b(subprocess|os\.system|eval\(|exec\(|pickle\.loads|yaml\.load\(|shell\s*=\s*True|__import__)"
        ),
    ),
    (
        "concurrency",
        2.5,
        re.compile(r"(?i)\b(thread|lock|mutex|async|await|asyncio|semaphore|atomic|concurrent|race)\b"),
    ),
    ("error_handling", 1.5, re.compile(r"(?i)(\bexcept\b|\btry\b|\braise\b|\bfinally\b|\bcatch\b|\bthrow\b)")),
    ("io_path", 2.0, re.compile(r"(?i)(open\(|os\.path|pathlib|shutil|tempfile|\.\./|send_file|upload)")),
    ("network", 1.5, re.compile(r"(?i)\b(requests\.|httpx|urllib|socket|fetch\(|timeout)\b")),
    ("boundaries", 1.0, re.compile(r"(\[\s*-?\d+\s*:|\brange\(|len\(|<=|>=|\+\s*1\b|-\s*1\b|//)")),
]

_PATH_SIGNALS: list[tuple[str, float, re.Pattern[str]]] = [
    ("path_security", 3.0, re.compile(r"(?i)(auth|security|permission|crypto|secret|login|session|middleware)")),
    ("path_db", 2.5, re.compile(r"(?i)(migration|models?\.py|schema|repository|dao|/db/|database|\.sql$)")),
    ("path_api", 2.0, re.compile(r"(?i)(openapi|swagger|routes?|views?|controllers?|api/|handlers?|endpoints?)")),
    (
        "path_deps",
        2.0,
        re.compile(r"(?i)(requirements.*\.txt$|pyproject\.toml$|setup\.(py|cfg)$|Pipfile|poetry\.lock|package\.json$)"),
    ),
    ("path_ci", 1.5, re.compile(r"(?i)(\.github/workflows/|Dockerfile|docker-compose)")),
]

_LOW_VALUE = re.compile(r"(?i)(\.md$|\.rst$|\.txt$|^docs/|CHANGELOG|LICENSE|\.ipynb$)")
_TEST_PATH = re.compile(r"(?i)(^|/)(tests?|testing)/|(^|/)test_[^/]+\.py$|_test\.py$|\.spec\.|\.test\.")
CODE_EXT = re.compile(r"\.(py|pyi|js|jsx|ts|tsx|java|go|rb|rs|kt|cs|php|c|cc|cpp|h|hpp|sql|ya?ml|json|toml)$")


@dataclass
class FileRisk:
    path: str
    score: float
    signals: list[str] = field(default_factory=list)


def is_test_path(path: str) -> bool:
    return bool(_TEST_PATH.search(path))


def score_file(fd: FileDiff) -> FileRisk:
    if fd.is_binary or fd.status == FileStatus.DELETED:
        return FileRisk(fd.path, 0.0, ["binary_or_deleted"])
    signals: list[str] = []
    score = 0.0
    for name, weight, pat in _PATH_SIGNALS:
        if pat.search(fd.path):
            score += weight
            signals.append(name)
    changed = [ln.text for h in fd.hunks for ln in h.lines if ln.kind in "+-"]
    blob = "\n".join(changed)
    for name, weight, pat in _CONTENT_SIGNALS:
        hits = len(pat.findall(blob))
        if hits:
            score += weight * min(3, hits) / 3 * 2  # saturating
            signals.append(name)
    size = fd.additions + fd.deletions
    score += min(3.0, size / 40)  # bigger changes carry more risk, saturating
    if _LOW_VALUE.search(fd.path):
        score *= 0.2
        signals.append("low_value_path")
    elif is_test_path(fd.path):
        score *= 0.5
        signals.append("test_file")
    elif not CODE_EXT.search(fd.path):
        score *= 0.5
        signals.append("non_code")
    return FileRisk(fd.path, round(score, 2), signals)


@dataclass
class Selection:
    files: list[FileDiff]
    risks: dict[str, FileRisk]
    skipped: list[tuple[str, str]]  # (path, reason)


def select_files(diff: ParsedDiff, max_files: int, max_diff_lines: int, exclude_globs: list[str]) -> Selection:
    risks: dict[str, FileRisk] = {}
    candidates: list[FileDiff] = []
    skipped: list[tuple[str, str]] = []
    for fd in diff.files:
        if is_excluded(fd.path, exclude_globs):
            skipped.append((fd.path, "excluded_by_config"))
            continue
        if fd.is_binary:
            skipped.append((fd.path, "binary"))
            continue
        if fd.status == FileStatus.DELETED:
            skipped.append((fd.path, "deleted"))
            continue
        risks[fd.path] = score_file(fd)
        candidates.append(fd)
    candidates.sort(key=lambda f: (-risks[f.path].score, f.path))

    chosen: list[FileDiff] = []
    budget = max_diff_lines
    for fd in candidates:
        size = fd.additions + fd.deletions
        if len(chosen) >= max_files:
            skipped.append((fd.path, "max_files"))
        elif size > budget and chosen:
            skipped.append((fd.path, "max_diff_lines"))
        else:
            chosen.append(fd)
            budget -= size
    return Selection(files=chosen, risks=risks, skipped=skipped)


@dataclass
class Chunk:
    """A group of (possibly partial) file diffs that fits one agent session's token budget."""

    files: list[FileDiff]

    def render(self) -> str:
        return "\n\n".join(f.render() for f in self.files)

    @property
    def tokens(self) -> int:
        return estimate_tokens(self.render())


def _split_file(fd: FileDiff, budget: int) -> list[FileDiff]:
    """Split one large file diff at hunk boundaries (never inside a hunk)."""
    parts: list[FileDiff] = []
    cur: list[Hunk] = []
    cur_tokens = 0
    for h in fd.hunks:
        t = estimate_tokens(h.render())
        if cur and cur_tokens + t > budget:
            parts.append(FileDiff(fd.path, fd.old_path, fd.status, fd.is_binary, cur))
            cur, cur_tokens = [], 0
        cur.append(h)
        cur_tokens += t
    if cur:
        parts.append(FileDiff(fd.path, fd.old_path, fd.status, fd.is_binary, cur))
    return parts


def _group_key(path: str) -> str:
    """Files in the same directory (and their tests) are kept together for cross-file analysis."""
    stem = path.rsplit("/", 1)[0] if "/" in path else ""
    return re.sub(r"(^|/)tests?(/|$)", r"\1", stem).strip("/")


def chunk_files(files: list[FileDiff], tokens_per_chunk: int) -> list[Chunk]:
    """Pack files into chunks, preserving risk order and keeping related files together."""
    pieces: list[FileDiff] = []
    for fd in files:
        if estimate_tokens(fd.render()) > tokens_per_chunk:
            pieces.extend(_split_file(fd, tokens_per_chunk))
        else:
            pieces.append(fd)

    # Stable grouping: first occurrence (highest risk) of a group decides its position.
    order: list[str] = []
    groups: dict[str, list[FileDiff]] = {}
    for p in pieces:
        key = _group_key(p.path)
        if key not in groups:
            order.append(key)
            groups[key] = []
        groups[key].append(p)

    chunks: list[Chunk] = []
    current: list[FileDiff] = []
    current_tokens = 0
    for key in order:
        for p in groups[key]:
            t = estimate_tokens(p.render())
            if current and current_tokens + t > tokens_per_chunk:
                chunks.append(Chunk(current))
                current, current_tokens = [], 0
            current.append(p)
            current_tokens += t
    if current:
        chunks.append(Chunk(current))
    return chunks
