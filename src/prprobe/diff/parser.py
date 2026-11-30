"""Unified-diff parsing with the line bookkeeping needed for valid GitHub review comments."""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from enum import StrEnum

from unidiff.errors import UnidiffParseError
from unidiff.patch import PatchSet


class FileStatus(StrEnum):
    ADDED = "added"
    MODIFIED = "modified"
    DELETED = "deleted"
    RENAMED = "renamed"


@dataclass(frozen=True)
class DiffLine:
    kind: str  # "+", "-", " "
    text: str
    old_no: int | None
    new_no: int | None


@dataclass
class Hunk:
    old_start: int
    old_len: int
    new_start: int
    new_len: int
    header: str
    lines: list[DiffLine] = field(default_factory=list)

    def render(self) -> str:
        """Render with explicit new-file line numbers so the model can cite exact lines."""
        out = [f"@@ -{self.old_start},{self.old_len} +{self.new_start},{self.new_len} @@ {self.header}"]
        for ln in self.lines:
            num = f"{ln.new_no:>5}" if ln.new_no is not None else "     "
            out.append(f"{num} {ln.kind}{ln.text}")
        return "\n".join(out)


@dataclass
class FileDiff:
    path: str
    old_path: str | None
    status: FileStatus
    is_binary: bool
    hunks: list[Hunk] = field(default_factory=list)

    @property
    def added_lines(self) -> set[int]:
        return {ln.new_no for h in self.hunks for ln in h.lines if ln.kind == "+" and ln.new_no}

    @property
    def right_side_lines(self) -> set[int]:
        """All new-file lines visible in the diff (added + context) — GitHub-commentable."""
        return {ln.new_no for h in self.hunks for ln in h.lines if ln.kind in "+ " and ln.new_no}

    @property
    def additions(self) -> int:
        return sum(1 for h in self.hunks for ln in h.lines if ln.kind == "+")

    @property
    def deletions(self) -> int:
        return sum(1 for h in self.hunks for ln in h.lines if ln.kind == "-")

    def added_text(self, line: int) -> str | None:
        for h in self.hunks:
            for ln in h.lines:
                if ln.kind == "+" and ln.new_no == line:
                    return ln.text
        return None

    def render(self) -> str:
        head = f"--- {self.old_path or '/dev/null'}\n+++ {self.path} ({self.status.value})"
        return head + "\n" + "\n".join(h.render() for h in self.hunks)


@dataclass
class ParsedDiff:
    files: list[FileDiff]

    def get(self, path: str) -> FileDiff | None:
        for f in self.files:
            if f.path == path:
                return f
        return None

    @property
    def total_changed_lines(self) -> int:
        return sum(f.additions + f.deletions for f in self.files)


class DiffParseError(ValueError):
    pass


def _strip_prefix(p: str | None) -> str | None:
    if p is None or p == "/dev/null":
        return None
    for prefix in ("a/", "b/"):
        if p.startswith(prefix):
            return p[2:]
    return p


def parse_diff(diff_text: str) -> ParsedDiff:
    if not diff_text.strip():
        return ParsedDiff(files=[])
    try:
        patch = PatchSet(diff_text)
    except UnidiffParseError as exc:
        raise DiffParseError(str(exc)) from exc

    files: list[FileDiff] = []
    for pf in patch:
        target = _strip_prefix(pf.target_file)
        source = _strip_prefix(pf.source_file)
        if pf.is_added_file:
            status = FileStatus.ADDED
        elif pf.is_removed_file:
            status = FileStatus.DELETED
        elif pf.is_rename:
            status = FileStatus.RENAMED
        else:
            status = FileStatus.MODIFIED
        path = target or source or pf.path
        hunks: list[Hunk] = []
        for h in pf:
            hunk = Hunk(
                old_start=h.source_start,
                old_len=h.source_length,
                new_start=h.target_start,
                new_len=h.target_length,
                header=(h.section_header or "").strip(),
            )
            for line in h:
                if line.line_type not in ("+", "-", " "):
                    continue  # "\ No newline at end of file"
                hunk.lines.append(
                    DiffLine(
                        kind=line.line_type,
                        text=line.value.rstrip("\n").rstrip("\r"),
                        old_no=line.source_line_no,
                        new_no=line.target_line_no,
                    )
                )
            hunks.append(hunk)
        files.append(
            FileDiff(
                path=path,
                old_path=source if status != FileStatus.ADDED else None,
                status=status,
                is_binary=bool(pf.is_binary_file),
                hunks=hunks,
            )
        )
    return ParsedDiff(files=files)


def is_excluded(path: str, globs: list[str]) -> bool:
    return any(fnmatch.fnmatch(path, g) or fnmatch.fnmatch(path.rsplit("/", 1)[-1], g) for g in globs)


def estimate_tokens(text: str) -> int:
    """Cheap, provider-independent token estimate (~4 chars/token for code)."""
    return max(1, len(text) // 4)
