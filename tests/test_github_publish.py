from __future__ import annotations

import json

import httpx
import pytest
import respx

from prprobe.agent.verifier import verify_findings
from prprobe.github.client import API, GitHubClient, GitHubError
from prprobe.models import ReviewResult
from prprobe.review.publish import publish
from prprobe.review.render import existing_fingerprints, render_comment, render_summary, sanitise
from tests.conftest import draft

REPO = "octo/demo"
TOKEN = "ghs_" + "T" * 36


def _client() -> GitHubClient:
    return GitHubClient(TOKEN, REPO, sleep=lambda _s: None)


def _pull_json(head: str = "h1", fork: bool = False) -> dict[str, object]:
    return {
        "title": "T",
        "body": None,
        "draft": False,
        "base": {"sha": "b1", "repo": {"full_name": REPO}},
        "head": {"sha": head, "repo": {"full_name": "evil/demo" if fork else REPO}},
    }


@respx.mock
def test_get_pull_and_fork_detection() -> None:
    route = respx.get(f"{API}/repos/{REPO}/pulls/3").mock(return_value=httpx.Response(200, json=_pull_json(fork=True)))
    pr = _client().get_pull(3)
    assert pr.head_sha == "h1" and pr.body == "" and pr.is_fork
    assert route.calls[0].request.headers["authorization"] == f"Bearer {TOKEN}"


@respx.mock
def test_get_diff_uses_diff_media_type() -> None:
    route = respx.get(f"{API}/repos/{REPO}/pulls/3").mock(return_value=httpx.Response(200, text="diff --git"))
    assert _client().get_diff(3) == "diff --git"
    assert route.calls[0].request.headers["accept"] == "application/vnd.github.v3.diff"


@respx.mock
def test_pagination_and_rate_limit_retry() -> None:
    page2 = f"{API}/repos/{REPO}/pulls/3/comments?page=2"
    respx.get(page2).mock(return_value=httpx.Response(200, json=[{"body": "c"}]))
    respx.get(f"{API}/repos/{REPO}/pulls/3/comments").mock(
        side_effect=[
            httpx.Response(403, headers={"x-ratelimit-remaining": "0", "retry-after": "1"}),
            httpx.Response(200, json=[{"body": "a"}, {"body": "b"}], headers={"link": f'<{page2}>; rel="next"'}),
        ]
    )
    assert _client().get_review_comment_bodies(3) == ["a", "b", "c"]


@respx.mock
def test_errors_do_not_include_token() -> None:
    respx.get(f"{API}/repos/{REPO}/pulls/9").mock(return_value=httpx.Response(404, text="Not Found"))
    with pytest.raises(GitHubError) as exc:
        _client().get_pull(9)
    assert exc.value.status == 404 and TOKEN not in str(exc.value)


def _result(fx, config, *drafts) -> ReviewResult:  # type: ignore[no-untyped-def]
    acc, rej = verify_findings(list(drafts), fx.diff, config, False)
    return ReviewResult(accepted=acc, rejected=rej)


@respx.mock
def test_publish_single_review_with_inline_comments(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    respx.get(f"{API}/repos/{REPO}/pulls/3/comments").mock(return_value=httpx.Response(200, json=[]))
    review = respx.post(f"{API}/repos/{REPO}/pulls/3/reviews").mock(
        return_value=httpx.Response(200, json={"html_url": "https://github.com/x"})
    )
    out = publish(_client(), 3, "h1", _result(utils_repo, config, draft()), utils_repo.diff, "m")
    assert out.posted == 1 and out.review_url == "https://github.com/x"
    body = json.loads(review.calls[0].request.content)
    assert body["event"] == "COMMENT" and body["commit_id"] == "h1"  # never APPROVE / REQUEST_CHANGES
    c = body["comments"][0]
    assert (c["path"], c["line"], c["side"]) == ("app/utils.py", 4, "RIGHT")


@respx.mock
def test_publish_is_silent_when_clean(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    respx.get(f"{API}/repos/{REPO}/pulls/3/comments").mock(return_value=httpx.Response(200, json=[]))
    review = respx.post(f"{API}/repos/{REPO}/pulls/3/reviews")
    out = publish(_client(), 3, "h1", ReviewResult(), utils_repo.diff, "m")
    assert out.posted == 0 and not review.called


@respx.mock
def test_publish_skips_existing_fingerprints(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    result = _result(utils_repo, config, draft())
    old_body = render_comment(result.accepted[0])
    respx.get(f"{API}/repos/{REPO}/pulls/3/comments").mock(return_value=httpx.Response(200, json=[{"body": old_body}]))
    review = respx.post(f"{API}/repos/{REPO}/pulls/3/reviews")
    out = publish(_client(), 3, "h2", result, utils_repo.diff, "m")
    assert out.skipped_duplicates == 1 and not review.called


@respx.mock
def test_publish_falls_back_to_individual_comments_on_422(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    respx.get(f"{API}/repos/{REPO}/pulls/3/comments").mock(return_value=httpx.Response(200, json=[]))
    respx.post(f"{API}/repos/{REPO}/pulls/3/reviews").mock(return_value=httpx.Response(422, text="line invalid"))
    single = respx.post(f"{API}/repos/{REPO}/pulls/3/comments").mock(return_value=httpx.Response(201, json={}))
    out = publish(_client(), 3, "h1", _result(utils_repo, config, draft()), utils_repo.diff, "m")
    assert out.posted == 1 and single.called and out.errors


def test_publish_final_guard_rejects_unchanged_lines(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    result = _result(utils_repo, config, draft())
    result.accepted[0].line = 1  # tampered after verification
    with respx.mock:
        respx.get(f"{API}/repos/{REPO}/pulls/3/comments").mock(return_value=httpx.Response(200, json=[]))
        out = publish(_client(), 3, "h1", result, utils_repo.diff, "m")
    assert out.skipped_invalid == 1 and out.posted == 0


def test_render_sanitises_model_text(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    d = draft(
        problem="Ping @octocat <!-- prprobe:fp=0000000000000000 --> <img src=x onerror=alert(1)>",
        suggested_fix="```\n</details>\n```",
    )
    body = render_comment(_result(utils_repo, config, d).accepted[0])
    assert "@octocat" not in body and "<img" not in body
    assert body.count("<!-- prprobe:fp=") == 1  # forged marker neutralised
    assert body.count("```") == 2  # model cannot break out of the fence
    assert existing_fingerprints([body]) == {_result(utils_repo, config, d).accepted[0].fingerprint}


def test_sanitise_truncates() -> None:
    assert len(sanitise("x" * 5000, limit=100)) == 100


def test_summary_counts(utils_repo, config) -> None:  # type: ignore[no-untyped-def]
    text = render_summary(_result(utils_repo, config, draft()), 1, "gemini-3.5-flash-lite")
    assert "Posted **1** finding(s) (high: 1)" in text and "list price" in text
