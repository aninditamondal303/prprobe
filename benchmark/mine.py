"""Mine candidate bug-introducing and clean pull requests from local git clones.

This is an SZZ-style miner that works from git history alone (no GitHub API needed):

1. Index first-parent PR merges on the default branch: squash merges ("Title (#123)") and merge
   commits ("Merge pull request #123 from ..."). For each PR we know its base and head commits.
2. Bug-fix candidates are PRs whose title looks like a fix. For every line the fix deletes or
   modifies in non-test Python files we run ``git blame`` on the fix's base to find which earlier
   PR last touched that line.
3. A (fix PR, introducing PR) pair is kept only if the blamed line text is an ADDED line of the
   introducing PR's diff, so the ground-truth location is a line a reviewer actually saw.

Output is a list of *candidates* with signals; candidates are NOT labels. Every bug example in
the benchmark is manually checked against benchmark/LABELING_RUBRIC.md before inclusion.

Clean candidates are PRs whose added non-test Python lines were never later rewritten by a
fix-like PR and largely survive at the repository's HEAD.

Usage: python benchmark/mine.py --clones DIR --repos owner/name ... --out candidates.json
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

SQUASH = re.compile(r"^(?P<title>.*)\(#(?P<num>\d+)\)\s*$")
MERGE = re.compile(r"^Merge pull request #(?P<num>\d+) from ")
FIX_WORDS = re.compile(
    r"(?i)\b(fix(es|ed)?|bug|regression|regress|broken|incorrect|wrong|crash(es)?|"
    r"error when|fail(s|ing)? (to|when)|handle|off[- ]by[- ]one|typo in (code|condition))\b"
)
NON_FIX = re.compile(
    r"(?i)\b(docs?|documentation|typo|readme|changelog|ci|test(s)?|lint|mypy|"
    r"typing|type hint|bump|release|version|deps?|dependabot|pre-commit|format)\b"
)
TEST_PATH = re.compile(
    r"(?i)(^|/)(tests?|testing|docs?|examples?|benchmarks?|scripts?)/|(^|/)test_[^/]*\.py$|_test\.py$|conftest\.py$"
)


def git(repo: Path, *args: str, check: bool = True) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=check, errors="replace"
    ).stdout


@dataclass
class PR:
    number: int
    title: str
    merge_commit: str
    base: str
    head: str
    date: int
    kind: str  # squash | merge


@dataclass
class Candidate:
    repo: str
    kind: str  # bug | clean
    pr: int
    pr_title: str
    base: str
    head: str
    merge_commit: str
    date: int
    file: str = ""
    lines: list[int] = field(default_factory=list)
    line_texts: list[str] = field(default_factory=list)
    fix_pr: int | None = None
    fix_title: str = ""
    fix_commit: str = ""
    fix_base: str = ""
    signals: list[str] = field(default_factory=list)
    score: float = 0.0
    pr_changed_lines: int = 0


def index_prs(repo: Path) -> tuple[list[PR], dict[str, int]]:
    out = git(repo, "log", "--first-parent", "--format=%H%x00%P%x00%ct%x00%s", "HEAD")
    prs: list[PR] = []
    commit_to_pr: dict[str, int] = {}
    for line in out.splitlines():
        sha, parents, ts, subject = line.split("\x00", 3)
        ps = parents.split()
        m = SQUASH.match(subject)
        if m and len(ps) == 1:
            pr = PR(int(m["num"]), m["title"].strip(), sha, ps[0], sha, int(ts), "squash")
            prs.append(pr)
            commit_to_pr[sha] = pr.number
            continue
        m = MERGE.match(subject)
        if m and len(ps) == 2:
            base = git(repo, "merge-base", ps[0], ps[1], check=False).strip()
            if not base:
                continue
            body_title = git(repo, "log", "-1", "--format=%b", sha).strip().splitlines()
            title = body_title[0] if body_title else subject
            pr = PR(int(m["num"]), title, sha, base, ps[1], int(ts), "merge")
            prs.append(pr)
            for c in git(repo, "rev-list", f"{ps[0]}..{ps[1]}").split():
                commit_to_pr.setdefault(c, pr.number)
            commit_to_pr[sha] = pr.number
    return prs, commit_to_pr


_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def diff_lines(repo: Path, base: str, head: str, path: str | None = None) -> dict[str, dict[str, list]]:
    """Per file: removed (old line numbers+text) and added (new line numbers+text)."""
    args = ["diff", "--no-color", "--no-ext-diff", "-U0", f"{base}..{head}"]
    if path:
        args += ["--", path]
    out = git(repo, *args, check=False)
    files: dict[str, dict[str, list]] = {}
    cur: dict[str, list] | None = None
    old_no = new_no = 0
    for line in out.splitlines():
        if line.startswith("+++ "):
            name = line[4:]
            name = name[2:] if name.startswith("b/") else name
            cur = files.setdefault(name, {"removed": [], "added": []})
            continue
        if line.startswith("--- "):
            continue
        m = _HUNK.match(line)
        if m:
            old_no, new_no = int(m[1]), int(m[3])
            continue
        if cur is None:
            continue
        if line.startswith("-"):
            cur["removed"].append((old_no, line[1:]))
            old_no += 1
        elif line.startswith("+"):
            cur["added"].append((new_no, line[1:]))
            new_no += 1
    return files


def blame_lines(repo: Path, rev: str, path: str, lines: list[int]) -> list[tuple[int, str, str]]:
    """Return (line, commit, text) for each requested line at `rev`."""
    out: list[tuple[int, str, str]] = []
    for ln in lines:
        res = git(repo, "blame", "--porcelain", "-w", "-L", f"{ln},{ln}", rev, "--", path, check=False)
        if not res:
            continue
        sha = res.split(" ", 1)[0]
        text = next((r[1:] for r in res.splitlines() if r.startswith("\t")), "")
        out.append((ln, sha, text))
    return out


def norm(s: str) -> str:
    return " ".join(s.split())


def mine_repo(repo: Path, name: str, max_fix_lines: int = 30, max_years: float = 3.0) -> list[Candidate]:
    prs, commit_to_pr = index_prs(repo)
    by_number = {p.number: p for p in prs}
    cands: list[Candidate] = []
    for fix in prs:
        if not FIX_WORDS.search(fix.title) or (NON_FIX.search(fix.title) and "fix" not in fix.title.lower()):
            continue
        changes = diff_lines(repo, fix.base, fix.head)
        src = {f: c for f, c in changes.items() if f.endswith(".py") and not TEST_PATH.search(f)}
        removed = [
            (f, n, t) for f, c in src.items() for n, t in c["removed"] if t.strip() and not t.strip().startswith("#")
        ]
        if not removed or len(removed) > max_fix_lines or len(src) > 3:
            continue
        votes: Counter[int] = Counter()
        located: dict[int, list[tuple[str, str]]] = {}
        for f in {f for f, _, _ in removed}:
            nums = [n for ff, n, _ in removed if ff == f]
            for _ln, sha, text in blame_lines(repo, fix.base, f, nums):
                intro = commit_to_pr.get(sha)
                if intro is None or intro == fix.number:
                    continue
                votes[intro] += 1
                located.setdefault(intro, []).append((f, text))
        if not votes:
            continue
        intro_num, nvotes = votes.most_common(1)[0]
        intro = by_number.get(intro_num)
        if intro is None or intro.date >= fix.date or (fix.date - intro.date) > max_years * 365 * 86400:
            continue
        intro_changes = diff_lines(repo, intro.base, intro.head)
        pr_size = sum(len(c["added"]) + len(c["removed"]) for c in intro_changes.values())
        for f, texts in _group(located[intro_num]).items():
            added = intro_changes.get(f, {}).get("added", [])
            hits = [(n, t) for n, t in added if norm(t) in {norm(x) for x in texts} and norm(t)]
            if not hits:
                continue
            signals = []
            score = 1.0
            if re.search(r"(?i)regress", fix.title):
                signals.append("fix_title_mentions_regression")
                score += 2
            body = git(repo, "log", "-1", "--format=%B", fix.merge_commit)
            if re.search(rf"#{intro.number}\b", body + fix.title):
                signals.append("fix_references_intro_pr")
                score += 3
            if re.search(r"(?i)(introduced|caused|broke|since) (in|by)", body):
                signals.append("fix_says_introduced_by")
                score += 1
            if nvotes >= 2:
                signals.append(f"blame_votes={nvotes}")
                score += 0.5
            if pr_size > 800:
                signals.append("large_intro_pr")
                score -= 2
            if NON_FIX.search(intro.title):
                signals.append("intro_title_non_code")
                score -= 1
            cands.append(
                Candidate(
                    repo=name,
                    kind="bug",
                    pr=intro.number,
                    pr_title=intro.title,
                    base=intro.base,
                    head=intro.head,
                    merge_commit=intro.merge_commit,
                    date=intro.date,
                    file=f,
                    lines=[n for n, _ in hits][:10],
                    line_texts=[t for _, t in hits][:10],
                    fix_pr=fix.number,
                    fix_title=fix.title,
                    fix_commit=fix.merge_commit,
                    fix_base=fix.base,
                    signals=signals,
                    score=score,
                    pr_changed_lines=pr_size,
                )
            )
            break
    return cands


def _group(pairs: list[tuple[str, str]]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for f, t in pairs:
        out.setdefault(f, []).append(t)
    return out


def mine_clean(repo: Path, name: str, bug_prs: set[int], min_age_days: int = 540, limit: int = 40) -> list[Candidate]:
    """PRs whose added source lines mostly survive at HEAD and were never touched by a fix PR."""
    prs, _ = index_prs(repo)
    now = int(git(repo, "log", "-1", "--format=%ct", "HEAD").strip())
    fix_touched: set[tuple[str, str]] = set()
    for p in prs:
        if FIX_WORDS.search(p.title):
            for f, c in diff_lines(repo, p.base, p.head).items():
                for _, t in c["removed"]:
                    fix_touched.add((f, norm(t)))
    out: list[Candidate] = []
    for p in prs:
        if p.number in bug_prs or FIX_WORDS.search(p.title) or NON_FIX.search(p.title):
            continue
        if now - p.date < min_age_days * 86400:
            continue
        changes = diff_lines(repo, p.base, p.head)
        src = {f: c for f, c in changes.items() if f.endswith(".py") and not TEST_PATH.search(f)}
        added = [(f, n, t) for f, c in src.items() for n, t in c["added"] if t.strip()]
        size = sum(len(c["added"]) + len(c["removed"]) for c in changes.values())
        if not (8 <= len(added) <= 150) or size > 600 or not (1 <= len(src) <= 4):
            continue
        if any((f, norm(t)) in fix_touched for f, _, t in added):
            continue
        cand = Candidate(
            repo=name,
            kind="clean",
            pr=p.number,
            pr_title=p.title,
            base=p.base,
            head=p.head,
            merge_commit=p.merge_commit,
            date=p.date,
            file=added[0][0],
            signals=["never_touched_by_fix_pr"],
            pr_changed_lines=size,
        )
        out.append(cand)
        if len(out) >= limit:
            break
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--clones", required=True)
    ap.add_argument("--repos", nargs="+", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--clean", action="store_true")
    args = ap.parse_args()
    results: list[dict[str, object]] = []
    for full in args.repos:
        path = Path(args.clones) / full.split("/")[1]
        bugs = mine_repo(path, full)
        results += [asdict(c) for c in bugs]
        if args.clean:
            results += [asdict(c) for c in mine_clean(path, full, {c.pr for c in bugs})]
        print(f"{full}: {len(bugs)} bug candidates", flush=True)
    Path(args.out).write_text(json.dumps(results, indent=1))


if __name__ == "__main__":
    main()
