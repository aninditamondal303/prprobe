"""Assemble benchmark/dataset.json from mined candidates + manual labels.

  python benchmark/build_dataset.py --clones <dir with clones named after the repo>

Verifies every ground-truth line is an ADDED line of the introducing PR's diff (rubric rule 3)
and that no example shares a head commit with another (backport/duplicate check).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path

from labels import BUGS, CLEAN

from prprobe.diff.parser import parse_diff
from prprobe.eval.dataset import Example, assign_split

ROOT = Path(__file__).resolve().parent
_TRAILERS = re.compile(r"(?im)^(co-authored-by|signed-off-by|change-id|reviewed-by):.*$")


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True,
                          errors="replace").stdout


def description(repo: Path, cand: dict[str, object]) -> str:
    body = git(repo, "log", "-1", "--format=%B", str(cand["merge_commit"]))
    lines = body.strip().splitlines()[1:]  # drop subject (it is the title)
    text = _TRAILERS.sub("", "\n".join(lines)).strip()
    return text[:3000]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--clones", required=True)
    ap.add_argument("--out", default=str(ROOT / "dataset.json"))
    args = ap.parse_args()
    cands = json.loads((ROOT / "candidates.json").read_text())
    clones = Path(args.clones)
    examples: list[dict[str, object]] = []
    problems: list[str] = []

    def clone_of(repo: str) -> Path:
        return clones / repo.split("/")[1]

    for repo, pr, fix_pr, locations, category, conf, explanation, review in BUGS:
        match = [c for c in cands if c["repo"] == repo and c["pr"] == pr and c["fix_pr"] == fix_pr]
        if not match:
            problems.append(f"{repo}#{pr}: candidate not found")
            continue
        c = match[0]
        path = clone_of(repo)
        diff = parse_diff(git(path, "diff", "--no-color", f"{c['base']}...{c['head']}"))
        for file, lines in locations:
            fd = diff.get(file)
            bad = [n for n in lines if fd is None or n not in fd.added_lines]
            if bad:
                problems.append(f"{repo}#{pr}: {file} lines {bad} are not added lines of the PR")
        eid = f"{repo}#{pr}"
        examples.append(Example(
            id=eid, repo=repo, pr=pr, url=f"https://github.com/{repo}/pull/{pr}", kind="bug",
            merge_style=_style(c), base=c["base"], head=c["head"], merge_commit=c["merge_commit"],
            title=c["pr_title"], description=description(path, c),
            locations=[{"file": f, "lines": ls} for f, ls in locations], category=category,
            explanation=explanation, fix_pr=fix_pr, fix_commit=c["fix_commit"], label_confidence=conf,
            needs_human_review=review, split=assign_split(eid),
        ).model_dump(mode="json"))

    for repo, pr in CLEAN:
        match = [c for c in cands if c["repo"] == repo and c["pr"] == pr and c["kind"] == "clean"]
        if not match:
            problems.append(f"{repo}#{pr}: clean candidate not found")
            continue
        c = match[0]
        eid = f"{repo}#{pr}"
        examples.append(Example(
            id=eid, repo=repo, pr=pr, url=f"https://github.com/{repo}/pull/{pr}", kind="clean",
            merge_style=_style(c), base=c["base"], head=c["head"], merge_commit=c["merge_commit"],
            title=c["pr_title"], description=description(clone_of(repo), c), label_confidence="medium",
            split=assign_split(eid),
        ).model_dump(mode="json"))

    heads = [e["head"] for e in examples]
    if len(set(heads)) != len(heads):
        problems.append("duplicate head commits")
    if problems:
        raise SystemExit("dataset problems:\n" + "\n".join(problems))
    meta = {
        "version": 1,
        "description": "PRobe benchmark: historical bug-introducing and clean PRs from public Python repos.",
        "rubric": "benchmark/LABELING_RUBRIC.md",
        "counts": {
            "bug": sum(e["kind"] == "bug" for e in examples),
            "clean": sum(e["kind"] == "clean" for e in examples),
            "heldout": sum(e["split"] == "heldout" for e in examples),
            "dev": sum(e["split"] == "dev" for e in examples),
        },
    }
    Path(args.out).write_text(json.dumps({"meta": meta, "examples": examples}, indent=1) + "\n")
    print(json.dumps(meta["counts"]))


def _style(c: dict[str, object]) -> str:
    return "squash" if c["head"] == c["merge_commit"] else "merge"


if __name__ == "__main__":
    main()
