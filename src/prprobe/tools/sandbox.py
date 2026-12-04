"""Deterministic analysis battery executed against UNTRUSTED pull-request code.

This module must only run inside the isolated sandbox job (no secrets, read-only token, and in
the provided workflow additionally inside ``docker run --network none --read-only``). It never
receives LLM credentials. Commands are fixed argument lists (no shell), run with a scrubbed
environment, a timeout, resource limits and capped output.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from prprobe.context.repo import Repo
from prprobe.diff.risk import is_test_path
from prprobe.tools.report import Item, ResultStatus, SandboxReport, ToolResult

MAX_OUTPUT = 200_000
_SAFE_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "PYTHONPATH", "VIRTUAL_ENV", "SYSTEMROOT")


@dataclass
class CmdResult:
    returncode: int | None
    stdout: str
    stderr: str
    timed_out: bool
    duration_ms: float


CHILD_PYTHONPATH: list[str] = []  # extra import paths for PR code (e.g. installed PR deps)


def scrubbed_env() -> dict[str, str]:
    """Only non-sensitive variables survive; secrets/tokens never reach PR code."""
    env = {k: v for k, v in os.environ.items() if k in _SAFE_ENV_KEYS}
    if CHILD_PYTHONPATH:
        env["PYTHONPATH"] = os.pathsep.join([*CHILD_PYTHONPATH, env.get("PYTHONPATH", "")]).strip(os.pathsep)
    home = tempfile.mkdtemp(prefix="prprobe-home-")
    env.update({"HOME": home, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0", "NO_COLOR": "1", "CI": "true"})
    return env


def _limits() -> None:  # pragma: no cover - runs in the child process
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (600, 600))
    resource.setrlimit(resource.RLIMIT_FSIZE, (256 * 1024 * 1024,) * 2)
    with contextlib.suppress(ValueError, OSError):
        resource.setrlimit(resource.RLIMIT_AS, (4 * 1024**3,) * 2)
    os.setsid()


def run_cmd(cmd: Sequence[str], cwd: Path, timeout: float) -> CmdResult:
    started = time.perf_counter()
    preexec = _limits if sys.platform != "win32" else None
    try:
        proc = subprocess.run(
            list(cmd),
            cwd=cwd,
            env=scrubbed_env(),
            capture_output=True,
            text=True,
            timeout=timeout,
            preexec_fn=preexec,
            stdin=subprocess.DEVNULL,
            check=False,
            errors="replace",
        )
        return CmdResult(
            proc.returncode,
            proc.stdout[:MAX_OUTPUT],
            proc.stderr[:MAX_OUTPUT],
            False,
            (time.perf_counter() - started) * 1000,
        )
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout if isinstance(exc.stdout, str) else ""
        return CmdResult(None, out[:MAX_OUTPUT], "timeout", True, (time.perf_counter() - started) * 1000)
    except FileNotFoundError as exc:
        return CmdResult(None, "", f"command not found: {exc.filename}", False, (time.perf_counter() - started) * 1000)


def _tool_binary(name: str) -> list[str] | None:
    if shutil.which(name):
        return [name]
    return None


# ---------------------------------------------------------------------------------------------
def run_ruff(root: Path, files: list[str], timeout: float = 120) -> ToolResult:
    py = [f for f in files if f.endswith(".py")]
    if not py:
        return ToolResult(tool="ruff", status=ResultStatus.SKIPPED, summary="no Python files changed")
    binary = _tool_binary("ruff")
    if binary is None:
        return ToolResult(tool="ruff", status=ResultStatus.ERROR, summary="ruff not installed")
    # --isolated: ignore repository config (consistent, bug-focused rules; PR cannot disable them)
    cmd = [
        *binary,
        "check",
        "--isolated",
        "--no-cache",
        "--output-format",
        "json",
        "--select",
        "F,B,E9,PLE",
        "--exit-zero",
        "--",
        *py,
    ]
    res = run_cmd(cmd, root, timeout)
    try:
        data = json.loads(res.stdout or "[]")
    except json.JSONDecodeError:
        return ToolResult(
            tool="ruff",
            status=ResultStatus.ERROR,
            summary="unparseable output",
            output_excerpt=(res.stdout + res.stderr)[:4000],
            command=cmd[:8],
        )
    items = [
        Item(
            path=_rel(root, d.get("filename", "")),
            line=(d.get("location") or {}).get("row"),
            code=str(d.get("code") or ""),
            message=str(d.get("message", ""))[:500],
        )
        for d in data
    ]
    return ToolResult(
        tool="ruff",
        status=ResultStatus.FINDINGS if items else ResultStatus.CLEAN,
        summary=f"{len(items)} issue(s) in {len(py)} changed file(s)",
        items=items,
        duration_ms=res.duration_ms,
        command=cmd[:8],
    )


def run_bandit(root: Path, files: list[str], timeout: float = 120) -> ToolResult:
    py = [f for f in files if f.endswith(".py") and not is_test_path(f)]
    if not py:
        return ToolResult(tool="bandit", status=ResultStatus.SKIPPED, summary="no non-test Python files changed")
    binary = _tool_binary("bandit")
    if binary is None:
        return ToolResult(tool="bandit", status=ResultStatus.ERROR, summary="bandit not installed")
    cmd = [*binary, "-f", "json", "-q", "-ll", "--", *py]
    res = run_cmd(cmd, root, timeout)
    try:
        data = json.loads(res.stdout or "{}")
    except json.JSONDecodeError:
        return ToolResult(
            tool="bandit",
            status=ResultStatus.ERROR,
            summary="unparseable output",
            output_excerpt=(res.stdout + res.stderr)[:4000],
            command=cmd[:6],
        )
    items = [
        Item(
            path=_rel(root, r.get("filename", "")),
            line=r.get("line_number"),
            code=str(r.get("test_id", "")),
            severity=str(r.get("issue_severity", "")).lower(),
            message=str(r.get("issue_text", ""))[:500],
        )
        for r in data.get("results", [])
    ]
    return ToolResult(
        tool="bandit",
        status=ResultStatus.FINDINGS if items else ResultStatus.CLEAN,
        summary=f"{len(items)} medium+ issue(s)",
        items=items,
        duration_ms=res.duration_ms,
        command=cmd[:6],
    )


_PYTEST_FAIL = re.compile(r"^(FAILED|ERROR) (\S+?)(?: - (.*))?$", re.MULTILINE)
_PYTEST_SUMMARY = re.compile(
    r"^(?:=+ )?(\d+ (?:passed|failed|errors?)\b.* in [\d.]+s.*?|no tests ran.*?)(?: =+)?$", re.MULTILINE
)


def select_tests(root: Path, files: list[str], limit: int = 25) -> list[str]:
    repo = Repo(root)
    tests: list[str] = []
    for f in files:
        if not f.endswith(".py"):
            continue
        if is_test_path(f) and (root / f).is_file():
            tests.append(f)
        else:
            tests.extend(repo.find_tests(f))
    seen: dict[str, None] = dict.fromkeys(t for t in tests if (root / t).is_file())
    return list(seen)[:limit]


def _run_pytest(root: Path, tests: list[str], timeout: float) -> tuple[CmdResult, list[str]]:
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "--no-header",
        "-rfE",
        "-p",
        "no:cacheprovider",
        "--maxfail=25",
        "--",
        *tests,
    ]
    return run_cmd(cmd, root, timeout), cmd


def run_pytest(root: Path, files: list[str], base_root: Path | None = None, timeout: float = 600) -> ToolResult:
    tests = select_tests(root, files)
    if not tests:
        return ToolResult(
            tool="pytest", status=ResultStatus.SKIPPED, summary="no related tests found for changed files"
        )
    res, cmd = _run_pytest(root, tests, timeout)
    out = res.stdout + ("\n" + res.stderr if res.stderr else "")
    summary_m = list(_PYTEST_SUMMARY.finditer(res.stdout))
    summary = summary_m[-1].group(1) if summary_m else ("timeout" if res.timed_out else "no summary")
    if res.timed_out:
        return ToolResult(
            tool="pytest",
            status=ResultStatus.ERROR,
            summary="test run timed out",
            output_excerpt=out[-4000:],
            duration_ms=res.duration_ms,
            command=cmd[:12],
        )
    if res.returncode in (0, 5):
        status = ResultStatus.CLEAN
        return ToolResult(
            tool="pytest",
            status=status,
            summary=f"{summary} ({len(tests)} test files)",
            duration_ms=res.duration_ms,
            command=cmd[:12],
        )
    if res.returncode not in (1,):
        return ToolResult(
            tool="pytest",
            status=ResultStatus.ERROR,
            summary=f"pytest exit code {res.returncode} (collection/usage error): {summary}",
            output_excerpt=out[-6000:],
            duration_ms=res.duration_ms,
            command=cmd[:12],
        )
    failures = [(m.group(2), (m.group(3) or "")[:400]) for m in _PYTEST_FAIL.finditer(res.stdout)]
    pre_existing: set[str] = set()
    if base_root is not None and failures:
        base_tests = [t for t in tests if (base_root / t).is_file()]
        if base_tests:
            base_res, _ = _run_pytest(base_root, base_tests, timeout)
            pre_existing = {m.group(2) for m in _PYTEST_FAIL.finditer(base_res.stdout)}
    items = []
    for node, msg in failures:
        path = node.split("::", 1)[0]
        tag = (
            "pre-existing on base"
            if node in pre_existing
            else ("passes on base, fails on head" if base_root is not None else "fails on head")
        )
        items.append(Item(path=path, code=node[:80], message=f"{tag}: {msg}"))
    return ToolResult(
        tool="pytest",
        status=ResultStatus.FAILED,
        summary=summary,
        items=items,
        output_excerpt=out[-8000:],
        duration_ms=res.duration_ms,
        command=cmd[:12],
    )


# ---------------------------------------------------------------------------------------------
_REQ_LINE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._\-\[\],]*)\s*(.*?)\s*(?:#.*)?$")


def _parse_requirements(text: str) -> dict[str, str]:
    deps: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", "-")):
            continue
        m = _REQ_LINE.match(line)
        if m:
            name = re.sub(r"\[.*\]", "", m.group(1)).lower().replace("_", "-")
            deps[name] = m.group(2).replace(" ", "")
    return deps


def _parse_pyproject(text: str) -> dict[str, str]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return {}
    specs: list[str] = list((data.get("project") or {}).get("dependencies") or [])
    for group in ((data.get("project") or {}).get("optional-dependencies") or {}).values():
        specs.extend(group)
    poetry = ((data.get("tool") or {}).get("poetry") or {}).get("dependencies") or {}
    out = _parse_requirements("\n".join(s.split(";")[0] for s in specs))
    for name, spec in poetry.items():
        if name.lower() != "python":
            out[name.lower()] = spec if isinstance(spec, str) else str(spec.get("version", ""))
    return out


def _dep_files(files: list[str]) -> list[str]:
    return [f for f in files if re.search(r"(^|/)(requirements[^/]*\.txt|pyproject\.toml)$", f)]


def run_deps(head: Path, base: Path | None, files: list[str]) -> ToolResult:
    dep_files = _dep_files(files)
    if not dep_files:
        return ToolResult(tool="deps", status=ResultStatus.SKIPPED, summary="no dependency files changed")
    items: list[Item] = []
    for f in dep_files:
        parse = _parse_pyproject if f.endswith(".toml") else _parse_requirements
        new = parse(_read(head / f))
        old = parse(_read(base / f)) if base is not None else {}
        for name in sorted(set(new) | set(old)):
            if name not in old:
                note = "added" + ("" if new[name] else " (UNPINNED: no version constraint)")
                items.append(Item(path=f, code="dep-added", message=f"{name} {new[name]} {note}"))
            elif name not in new:
                items.append(Item(path=f, code="dep-removed", message=f"{name} removed (was {old[name]})"))
            elif old[name] != new[name]:
                msg = f"{name}: {old[name] or '(any)'} -> {new[name] or '(any)'}"
                if old[name].startswith("==") and not new[name].startswith("=="):
                    msg += " (pin loosened)"
                items.append(Item(path=f, code="dep-changed", message=msg))
    return ToolResult(
        tool="deps",
        status=ResultStatus.FINDINGS if items else ResultStatus.CLEAN,
        summary=f"{len(items)} dependency change(s)",
        items=items,
    )


# ---------------------------------------------------------------------------------------------
def _is_openapi(path: Path) -> bool:
    if not re.search(r"\.(ya?ml|json)$", path.name) or not path.is_file():
        return False
    try:
        head = path.read_text(encoding="utf-8", errors="replace")[:2000]
    except OSError:
        return False
    return bool(re.search(r"(^|[{,])\s*\"?(openapi|swagger)\"?\s*:", head, re.MULTILINE))


def _load_spec(path: Path) -> dict[str, Any]:
    text = _read(path)
    data = json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)
    return data if isinstance(data, dict) else {}


_METHODS = ("get", "put", "post", "delete", "patch", "head", "options")


def openapi_breaking_changes(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """Small built-in fallback checker (API Sentinel is used when installed)."""
    out: list[str] = []
    old_paths, new_paths = old.get("paths") or {}, new.get("paths") or {}
    for p, ops in old_paths.items():
        if p not in new_paths:
            out.append(f"path removed: {p}")
            continue
        for m in _METHODS:
            if m in (ops or {}) and m not in (new_paths[p] or {}):
                out.append(f"operation removed: {m.upper()} {p}")
                continue
            if m not in (ops or {}):
                continue
            o, n = ops[m] or {}, new_paths[p][m] or {}
            old_req = {
                (x.get("name"), x.get("in"))
                for x in o.get("parameters", [])
                if isinstance(x, dict) and x.get("required")
            }
            for x in n.get("parameters", []):
                if isinstance(x, dict) and x.get("required") and (x.get("name"), x.get("in")) not in old_req:
                    out.append(f"new required parameter '{x.get('name')}' ({x.get('in')}) on {m.upper()} {p}")
            for code in o.get("responses") or {}:
                if code not in (n.get("responses") or {}):
                    out.append(f"response {code} removed from {m.upper()} {p}")
    return out


def run_openapi(head: Path, base: Path | None, files: list[str], timeout: float = 120) -> ToolResult:
    specs = [f for f in files if _is_openapi(head / f)]
    if not specs:
        return ToolResult(tool="openapi", status=ResultStatus.SKIPPED, summary="no OpenAPI files changed")
    if base is None:
        return ToolResult(
            tool="openapi", status=ResultStatus.SKIPPED, summary="base checkout unavailable; cannot diff specs"
        )
    items: list[Item] = []
    excerpts: list[str] = []
    sentinel = _tool_binary("apisentinel")
    for f in specs:
        if not (base / f).is_file():
            items.append(Item(path=f, code="spec-added", message="new OpenAPI document"))
            continue
        if sentinel:
            res = run_cmd([*sentinel, "diff", str(base / f), str(head / f)], head, timeout)
            output = (res.stdout + res.stderr)[:3000]
            excerpts.append(f"apisentinel diff {f} (exit {res.returncode}):\n{output}")
        try:
            changes = openapi_breaking_changes(_load_spec(base / f), _load_spec(head / f))
        except (yaml.YAMLError, json.JSONDecodeError) as exc:
            items.append(Item(path=f, code="spec-parse-error", message=str(exc)[:300]))
            continue
        items.extend(Item(path=f, code="breaking", message=c) for c in changes)
    return ToolResult(
        tool="openapi",
        status=ResultStatus.FINDINGS if items else ResultStatus.CLEAN,
        summary=f"{len(items)} potential breaking change(s)"
        + (" (API Sentinel + built-in)" if sentinel else " (built-in checker)"),
        items=items,
        output_excerpt="\n\n".join(excerpts)[:8000],
    )


# ---------------------------------------------------------------------------------------------
def run_battery(
    head: Path, base: Path | None, changed_files: list[str], enabled: list[str], head_sha: str = "", base_sha: str = ""
) -> SandboxReport:
    existing = [f for f in changed_files if (head / f).is_file()]
    report = SandboxReport(head_sha=head_sha, base_sha=base_sha)
    runners: dict[str, Callable[[], ToolResult]] = {
        "ruff": lambda: run_ruff(head, existing),
        "bandit": lambda: run_bandit(head, existing),
        "pytest": lambda: run_pytest(head, existing, base),
        "deps": lambda: run_deps(head, base, existing),
        "openapi": lambda: run_openapi(head, base, existing),
    }
    for name, fn in runners.items():
        if name not in enabled:
            report.results[name] = ToolResult(
                tool=name, status=ResultStatus.SKIPPED, summary="disabled by configuration"
            )
            continue
        try:
            report.results[name] = fn()
        except Exception as exc:  # one broken analyser must not sink the review
            report.results[name] = ToolResult(
                tool=name, status=ResultStatus.ERROR, summary=f"{exc.__class__.__name__}: {str(exc)[:300]}"
            )
    return report


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _rel(root: Path, filename: str) -> str:
    try:
        return Path(filename).resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return filename
