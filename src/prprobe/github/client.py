"""Minimal GitHub REST client for the endpoints PRobe needs (least privilege).

Required token permissions: ``contents: read`` and ``pull-requests: write`` (write is only used
to create a review). The client never logs the token.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import httpx

API = "https://api.github.com"


class GitHubError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class PullRequest:
    number: int
    title: str
    body: str
    base_sha: str
    head_sha: str
    head_repo: str
    base_repo: str
    draft: bool

    @property
    def is_fork(self) -> bool:
        return self.head_repo != self.base_repo


class GitHubClient:
    def __init__(
        self, token: str, repo: str, client: httpx.Client | None = None, api: str = API, sleep: Any = time.sleep
    ) -> None:
        if "/" not in repo:
            raise ValueError("repo must be 'owner/name'")
        self.repo = repo
        self._api = api.rstrip("/")
        self._sleep = sleep
        headers = {
            "accept": "application/vnd.github+json",
            "x-github-api-version": "2022-11-28",
            "user-agent": "prprobe",
        }
        if token:
            headers["authorization"] = f"Bearer {token}"
        self._http = client or httpx.Client(timeout=30.0)
        self._headers = headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        accept: str | None = None,
        json: Any = None,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        headers = dict(self._headers)
        if accept:
            headers["accept"] = accept
        url = path if path.startswith("http") else f"{self._api}{path}"
        for attempt in range(4):
            resp = self._http.request(method, url, headers=headers, json=json, params=params)
            limited = resp.status_code == 429 or (
                resp.status_code == 403 and resp.headers.get("x-ratelimit-remaining") == "0"
            )
            if limited or resp.status_code >= 500:
                if attempt == 3:
                    break
                wait = float(resp.headers.get("retry-after") or 2 ** (attempt + 1))
                self._sleep(min(wait, 60.0))
                continue
            break
        if resp.status_code >= 400:
            raise GitHubError(f"{method} {path} -> HTTP {resp.status_code}: {resp.text[:300]}", resp.status_code)
        return resp

    def _paginate(self, path: str, limit: int = 1000) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        url: str | None = path
        params: dict[str, Any] | None = {"per_page": 100}
        while url and len(out) < limit:
            resp = self._request("GET", url, params=params)
            out.extend(resp.json())
            url = resp.links.get("next", {}).get("url")
            params = None
        return out[:limit]

    # ---- reads ---------------------------------------------------------------------------
    def get_pull(self, number: int) -> PullRequest:
        d = self._request("GET", f"/repos/{self.repo}/pulls/{number}").json()
        return PullRequest(
            number=number,
            title=d.get("title") or "",
            body=d.get("body") or "",
            base_sha=d["base"]["sha"],
            head_sha=d["head"]["sha"],
            head_repo=((d["head"].get("repo") or {}).get("full_name") or ""),
            base_repo=((d["base"].get("repo") or {}).get("full_name") or ""),
            draft=bool(d.get("draft")),
        )

    def find_open_pull_by_head_sha(self, head_sha: str) -> int | None:
        """Locate a PR from a trusted event field (workflow_run.head_sha), not from artifacts."""
        for pr in self._paginate(f"/repos/{self.repo}/pulls?state=open", limit=1000):
            if (pr.get("head") or {}).get("sha") == head_sha:
                return int(pr["number"])
        return None

    def get_diff(self, number: int) -> str:
        return self._request("GET", f"/repos/{self.repo}/pulls/{number}", accept="application/vnd.github.v3.diff").text

    def get_commit_messages(self, number: int) -> list[str]:
        commits = self._paginate(f"/repos/{self.repo}/pulls/{number}/commits", limit=250)
        return [(c.get("commit") or {}).get("message", "") for c in commits]

    def get_review_comment_bodies(self, number: int) -> list[str]:
        comments = self._paginate(f"/repos/{self.repo}/pulls/{number}/comments")
        return [c.get("body") or "" for c in comments]

    # ---- writes --------------------------------------------------------------------------
    def create_review(self, number: int, commit_id: str, body: str, comments: list[dict[str, Any]]) -> dict[str, Any]:
        payload = {"commit_id": commit_id, "body": body, "event": "COMMENT", "comments": comments}
        result: dict[str, Any] = self._request(
            "POST", f"/repos/{self.repo}/pulls/{number}/reviews", json=payload
        ).json()
        return result

    def create_review_comment(self, number: int, commit_id: str, comment: dict[str, Any]) -> None:
        payload = {"commit_id": commit_id, **comment}
        self._request("POST", f"/repos/{self.repo}/pulls/{number}/comments", json=payload)
