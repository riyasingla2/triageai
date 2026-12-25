"""Produce redacted raw items from a git clone or the GitHub API."""
import os
import time
from collections.abc import Iterator

import httpx

from .gitrepo import GitRepo, closes
from .redact import redact

Item = tuple[str, str, dict]  # kind, source_key, payload


def git_items(repo: GitRepo) -> Iterator[Item]:
    if repo.is_shallow():
        raise ValueError("This clone is shallow, so its history is incomplete. Run: git fetch --unshallow")
    for c in repo.commits():
        entries = []
        if c["changelog"]:
            tree = repo.tree(c["sha"])
            # Symlinked entries are absent from tree(): they repeat another entry's text.
            wanted = {e["path"]: tree[e["path"]] for e in c["changelog"] if e["path"] in tree}
            texts = repo.blobs(list(dict.fromkeys(wanted.values())))
            merged: dict[int, list[str]] = {}
            for e in c["changelog"]:
                if e["path"] in wanted:
                    merged.setdefault(e["number"], []).append(texts[wanted[e["path"]]].strip())
            entries = [{"number": n, "text": redact("\n\n".join(t))} for n, t in merged.items()]
        lines = [line.strip() for line in c["message"].splitlines() if line.strip()] or ["(no message)"]
        subject = lines[0]
        if subject.startswith("Merge pull request") and len(lines) > 1:
            subject += " | " + lines[1]
        yield "fix", c["sha"], {
            "seq": c["seq"], "sha": c["sha"], "base_sha": c["base_sha"],
            "committed_at": c["committed_at"], "subject": redact(subject),
            "files": c["files"], "closes": closes(c["message"]), "changelog": entries,
        }


class GitHubClient:
    """Paginated reads that wait out rate limits and retry short failures."""

    def __init__(self, token: str | None = None, transport=None, sleep=time.sleep):
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._http = httpx.Client(
            base_url="https://api.github.com", headers=headers, timeout=30,
            transport=transport, follow_redirects=True,
        )
        self._sleep = sleep

    def _get(self, url: str, params: dict | None) -> httpx.Response:
        error = "no response"
        for attempt in range(6):
            try:
                r = self._http.get(url, params=params)
            except httpx.TransportError as exc:
                error = str(exc)
                self._sleep(2**attempt)
                continue
            limited = r.status_code == 429 or (
                r.status_code == 403
                and (r.headers.get("x-ratelimit-remaining") == "0" or "retry-after" in r.headers)
            )
            if limited:
                error = "rate limited"
                if "retry-after" in r.headers:
                    wait = float(r.headers["retry-after"])
                else:
                    wait = float(r.headers.get("x-ratelimit-reset", time.time() + 60)) - time.time() + 1
                self._sleep(max(1.0, wait))
            elif r.status_code >= 500:
                error = f"HTTP {r.status_code}"
                self._sleep(2**attempt)
            else:
                r.raise_for_status()
                return r
        raise RuntimeError(f"GitHub request failed after 6 attempts ({error}): {url}")

    def pages(self, path: str, params: dict) -> Iterator[dict]:
        url, query = path, params
        while url:
            r = self._get(url, query)
            yield from r.json()
            url, query = r.links.get("next", {}).get("url"), None


def github_items(slug: str, client: GitHubClient | None = None, limit: int | None = None) -> Iterator[Item]:
    """Closed issues and merged pull requests, newest first. `limit` applies to each kind."""
    client = client or GitHubClient(os.environ.get("GITHUB_TOKEN"))
    query = {"state": "closed", "per_page": 100, "sort": "created", "direction": "desc"}
    count = 0
    for i in client.pages(f"/repos/{slug}/issues", query):
        if limit is not None and count >= limit:
            break
        if "pull_request" in i:  # this endpoint returns pull requests too
            continue
        count += 1
        yield "issue", str(i["number"]), {
            "number": i["number"], "title": redact(i["title"]), "body": redact(i["body"]),
            "created_at": i["created_at"],
        }
    count = 0
    for p in client.pages(f"/repos/{slug}/pulls", query):
        if limit is not None and count >= limit:
            break
        if not p.get("merged_at") or not p.get("merge_commit_sha"):
            continue
        count += 1
        yield "pull", str(p["number"]), {
            "number": p["number"], "merge_sha": p["merge_commit_sha"],
            "closes": closes(f"{p['title']}\n{p['body'] or ''}"),
        }
