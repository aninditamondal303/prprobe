"""Publish verified findings to a pull request as a single review."""

from __future__ import annotations

from dataclasses import dataclass, field

from prprobe.diff.parser import ParsedDiff
from prprobe.github.client import GitHubClient, GitHubError
from prprobe.models import Finding, ReviewResult
from prprobe.review.render import existing_fingerprints, render_comment, render_summary


@dataclass
class PublishOutcome:
    posted: int = 0
    skipped_duplicates: int = 0
    skipped_invalid: int = 0
    review_url: str = ""
    errors: list[str] = field(default_factory=list)


def _comment(f: Finding) -> dict[str, object]:
    return {"path": f.path, "line": f.line, "side": "RIGHT", "body": render_comment(f)}


def publish(
    gh: GitHubClient,
    pr_number: int,
    head_sha: str,
    result: ReviewResult,
    diff: ParsedDiff,
    model: str,
    post_when_clean: bool = False,
) -> PublishOutcome:
    out = PublishOutcome()
    seen = existing_fingerprints(gh.get_review_comment_bodies(pr_number))
    to_post: list[Finding] = []
    for f in result.accepted:
        fd = diff.get(f.path)
        if fd is None or f.line not in fd.added_lines:  # final guard: only changed lines
            out.skipped_invalid += 1
            continue
        if f.fingerprint in seen:
            out.skipped_duplicates += 1
            continue
        to_post.append(f)

    if not to_post and not post_when_clean:
        return out  # stay silent

    comments = [_comment(f) for f in to_post]
    body = render_summary(result, len(comments), model)
    try:
        resp = gh.create_review(pr_number, head_sha, body, comments)
        out.posted = len(comments)
        out.review_url = str(resp.get("html_url", ""))
    except GitHubError as exc:
        if exc.status != 422 or not comments:
            raise
        # One bad comment makes GitHub reject the whole review; fall back to one-by-one.
        out.errors.append(f"batch review rejected ({exc.status}); posting comments individually")
        for c in comments:
            try:
                gh.create_review_comment(pr_number, head_sha, c)
                out.posted += 1
            except GitHubError as inner:
                out.skipped_invalid += 1
                out.errors.append(f"comment on {c['path']}:{c['line']} rejected: {inner.status}")
    return out
