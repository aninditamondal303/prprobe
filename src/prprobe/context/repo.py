"""Read-only, path-confined access to the checked-out repository (PR head).

This module never executes repository code. It reads files as bytes, parses Python with the
standard-library ``ast`` module (parsing does not execute code), and searches text with
compiled regular expressions under size and time limits.
"""

from __future__ import annotations

import ast
import fnmatch
import os
import re
import time
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path, PurePosixPath

MAX_FILE_BYTES = 1_000_000
_SKIP_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".mypy_cache",
    ".tox",
    "dist",
    "build",
    ".pytest_cache",
    ".ruff_cache",
    ".prprobe-cache",
}
# Files the agent may never read even if they are inside the repository.
_DENY_GLOBS = (
    "*.pem",
    "*.key",
    "id_rsa*",
    "*.p12",
    "*.pfx",
    ".env",
    ".env.*",
    "*.kdbx",
    ".netrc",
    ".npmrc",
    ".pypirc",
    "credentials*.json",
    ".git/*",
)


_NESTED_QUANTIFIER = re.compile(r"\([^)]*[+*}][^)]*\)\s*[+*{]")


class PathError(ValueError):
    pass


@dataclass(frozen=True)
class Symbol:
    name: str
    qualname: str
    kind: str  # function | class | method
    path: str
    line: int
    end_line: int


class Repo:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        if not self.root.is_dir():
            raise PathError(f"repository root does not exist: {root}")

    # ---- path safety -------------------------------------------------------------------
    def resolve(self, rel: str) -> Path:
        """Resolve a repository-relative path, rejecting anything that escapes the root."""
        if not rel or "\x00" in rel or len(rel) > 400:
            raise PathError("invalid path")
        posix = PurePosixPath(rel.replace("\\", "/"))
        if posix.is_absolute() or any(part == ".." for part in posix.parts):
            raise PathError("path must be relative to the repository and must not contain '..'")
        name = posix.name
        if any(fnmatch.fnmatch(name, g) or fnmatch.fnmatch(str(posix), g) for g in _DENY_GLOBS):
            raise PathError("access to this file is denied by policy")
        full = (self.root / posix).resolve()  # resolves symlinks
        if full != self.root and self.root not in full.parents:
            raise PathError("path escapes the repository (symlink or traversal)")
        return full

    def read_text(self, rel: str) -> str:
        full = self.resolve(rel)
        if not full.is_file():
            raise FileNotFoundError(rel)
        if full.stat().st_size > MAX_FILE_BYTES:
            raise PathError("file too large to read")
        data = full.read_bytes()
        if b"\x00" in data[:4096]:
            raise PathError("binary file")
        return data.decode("utf-8", errors="replace")

    def read_lines(self, rel: str, start: int, end: int) -> list[tuple[int, str]]:
        lines = self.read_text(rel).splitlines()
        start = max(1, start)
        end = min(len(lines), end)
        return [(i, lines[i - 1]) for i in range(start, end + 1)]

    # ---- enumeration -------------------------------------------------------------------
    @cached_property
    def files(self) -> list[str]:
        out: list[str] = []
        for dirpath, dirnames, filenames in os.walk(self.root, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
            for fn in sorted(filenames):
                full = Path(dirpath) / fn
                if full.is_symlink():
                    continue
                rel = full.relative_to(self.root).as_posix()
                if any(fnmatch.fnmatch(fn, g) for g in _DENY_GLOBS):
                    continue
                out.append(rel)
        return out

    @cached_property
    def python_files(self) -> list[str]:
        return [f for f in self.files if f.endswith(".py")]

    # ---- search ------------------------------------------------------------------------
    def search(
        self,
        pattern: str,
        *,
        regex: bool = False,
        glob: str | None = None,
        max_results: int = 40,
        time_limit_s: float = 5.0,
    ) -> list[tuple[str, int, str]]:
        if not pattern or len(pattern) > 200:
            raise ValueError("pattern must be 1..200 characters")
        if regex and _NESTED_QUANTIFIER.search(pattern):
            raise ValueError("regex rejected: nested quantifiers can cause catastrophic backtracking")
        try:
            compiled = re.compile(pattern if regex else re.escape(pattern))
        except re.error as exc:
            raise ValueError(f"invalid regex: {exc}") from exc
        deadline = time.monotonic() + time_limit_s
        results: list[tuple[str, int, str]] = []
        for rel in self.files:
            if glob and not fnmatch.fnmatch(rel, glob):
                continue
            if time.monotonic() > deadline:
                break
            try:
                text = self.read_text(rel)
            except (PathError, OSError):
                continue
            for i, line in enumerate(text.splitlines(), 1):
                if compiled.search(line[:2000]):
                    results.append((rel, i, line.strip()[:240]))
                    if len(results) >= max_results:
                        return results
        return results

    # ---- python symbols ----------------------------------------------------------------
    @cached_property
    def symbols(self) -> list[Symbol]:
        out: list[Symbol] = []
        for rel in self.python_files:
            out.extend(self.symbols_in(rel))
        return out

    def symbols_in(self, rel: str) -> list[Symbol]:
        try:
            tree = ast.parse(self.read_text(rel))
        except (SyntaxError, ValueError, PathError, OSError):
            return []
        out: list[Symbol] = []

        def visit(node: ast.AST, prefix: str, in_class: bool) -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                    q = f"{prefix}{child.name}"
                    out.append(
                        Symbol(
                            child.name,
                            q,
                            "method" if in_class else "function",
                            rel,
                            child.lineno,
                            child.end_lineno or child.lineno,
                        )
                    )
                    visit(child, q + ".", False)
                elif isinstance(child, ast.ClassDef):
                    q = f"{prefix}{child.name}"
                    out.append(Symbol(child.name, q, "class", rel, child.lineno, child.end_lineno or child.lineno))
                    visit(child, q + ".", True)

        visit(tree, "", False)
        return out

    def find_symbol(self, name: str) -> list[Symbol]:
        short = name.rsplit(".", 1)[-1]
        return [s for s in self.symbols if s.name == short or s.qualname == name][:20]

    def enclosing_symbol(self, rel: str, line: int) -> Symbol | None:
        best: Symbol | None = None
        for s in self.symbols_in(rel):
            if s.line <= line <= s.end_line and (best is None or s.line >= best.line):
                best = s
        return best

    def find_callers(self, name: str, max_results: int = 30) -> list[tuple[str, int, str]]:
        short = name.rsplit(".", 1)[-1]
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", short):
            raise ValueError("symbol name must be an identifier")
        pat = rf"(?<![A-Za-z0-9_])(?:\.|\b){short}\s*\("
        hits = self.search(pat, regex=True, max_results=max_results * 2)
        defn = re.compile(rf"^\s*(async\s+)?def\s+{short}\b")
        return [h for h in hits if not defn.match(h[2])][:max_results]

    def find_tests(self, rel: str, symbol: str | None = None, max_results: int = 15) -> list[str]:
        """Heuristic: tests named after the module, or tests mentioning the symbol/module."""
        stem = PurePosixPath(rel).stem
        tests = [f for f in self.python_files if re.search(r"(^|/)(tests?/|test_)|_test\.py$", f)]
        named = [t for t in tests if PurePosixPath(t).stem in (f"test_{stem}", f"{stem}_test")]
        needles = [stem] + ([symbol] if symbol else [])
        mentioning: list[str] = []
        for t in tests:
            if t in named:
                continue
            try:
                text = self.read_text(t)
            except (PathError, OSError):
                continue
            if any(re.search(rf"\b{re.escape(n)}\b", text) for n in needles):
                mentioning.append(t)
        return (named + mentioning)[:max_results]
