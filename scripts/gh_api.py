"""Minimal GitHub REST/GraphQL client using only the Python standard library.

Used by the trusted CI review scripts. The token is read from GITHUB_TOKEN or
GH_TOKEN; callers should never log it.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Iterable, List, Optional

API_BASE = "https://api.github.com"
GRAPHQL_BASE = "https://api.github.com/graphql"


class GitHubError(RuntimeError):
    def __init__(self, status: int, message: str, body: Any = None, path: str = ""):
        self.status = status
        self.body = body
        self.path = path
        super().__init__(f"GitHub API {status} {path}: {message}")


class GitHub:
    def __init__(self, token: Optional[str] = None, api_base: str = API_BASE,
                 graphql_url: str = GRAPHQL_BASE, timeout: int = 45):
        token = token or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if not token:
            raise RuntimeError("GITHUB_TOKEN (or GH_TOKEN) is required")
        self.token = token
        self.api_base = api_base.rstrip("/")
        self.graphql_url = graphql_url
        self.timeout = timeout
        self._login: Optional[str] = None

    # -- low-level ---------------------------------------------------------
    def request(self, method: str, path: str, data: Any = None,
                params: Optional[Dict[str, Any]] = None,
                accept: str = "application/vnd.github+json",
                raw: bool = False) -> Any:
        if path.startswith("http://") or path.startswith("https://"):
            url = path
        else:
            url = self.api_base + (path if path.startswith("/") else "/" + path)
        if params:
            clean = {k: v for k, v in params.items() if v is not None}
            if clean:
                sep = "&" if "?" in url else "?"
                url += sep + urllib.parse.urlencode(clean, doseq=True)
        body = None
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": accept,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "opencode-review-kit",
        }
        if data is not None:
            body = json.dumps(data).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=body, headers=headers, method=method.upper())
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    payload = resp.read()
                    if raw:
                        return payload
                    if not payload:
                        return None
                    ctype = resp.headers.get("Content-Type", "")
                    if "json" in ctype:
                        return json.loads(payload.decode("utf-8"))
                    text = payload.decode("utf-8", errors="replace")
                    try:
                        return json.loads(text)
                    except json.JSONDecodeError:
                        return text
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
                parsed: Any = err_body
                try:
                    parsed = json.loads(err_body) if err_body else None
                except json.JSONDecodeError:
                    pass
                msg = ""
                if isinstance(parsed, dict):
                    msg = parsed.get("message") or ""
                if exc.code in (403, 429) and attempt < 2 and "rate limit" in msg.lower():
                    time.sleep(2 ** attempt)
                    continue
                if exc.code >= 500 and attempt < 2:
                    time.sleep(1 + attempt)
                    continue
                raise GitHubError(exc.code, msg or err_body[:300], parsed, path) from None
            except urllib.error.URLError as exc:
                if attempt < 2:
                    time.sleep(1 + attempt)
                    continue
                raise GitHubError(0, f"network error: {exc.reason}", None, path) from None
        raise GitHubError(0, "request failed after retries", None, path)

    def graphql(self, query: str, variables: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        payload = self.request("POST", self.graphql_url, {"query": query, "variables": variables or {}})
        if isinstance(payload, dict) and payload.get("errors"):
            raise GitHubError(200, f"GraphQL errors: {payload['errors']}", payload, "graphql")
        return payload.get("data", {}) if isinstance(payload, dict) else {}

    def paginate(self, path: str, params: Optional[Dict[str, Any]] = None,
                 max_pages: int = 50) -> List[Any]:
        params = dict(params or {})
        params.setdefault("per_page", 100)
        results: List[Any] = []
        for page in range(1, max_pages + 1):
            batch = self.request("GET", path, params={**params, "page": page})
            if not isinstance(batch, list):
                raise GitHubError(200, f"expected list from {path}", batch, path)
            results.extend(batch)
            if len(batch) < int(params["per_page"]):
                break
        return results

    # -- convenience -------------------------------------------------------
    def current_login(self) -> Optional[str]:
        if self._login is not None:
            return self._login
        try:
            data = self.request("GET", "/user")
            self._login = data.get("login") if isinstance(data, dict) else None
        except GitHubError:
            self._login = None
        return self._login

    def repo_issue_comments(self, repo: str, number: int) -> List[Dict[str, Any]]:
        return self.paginate(f"/repos/{repo}/issues/{number}/comments")

    def repo_reviews(self, repo: str, number: int) -> List[Dict[str, Any]]:
        return self.paginate(f"/repos/{repo}/pulls/{number}/reviews")

    def review_comments(self, repo: str, number: int) -> List[Dict[str, Any]]:
        return self.paginate(f"/repos/{repo}/pulls/{number}/comments")

    def pr_files(self, repo: str, number: int) -> List[Dict[str, Any]]:
        return self.paginate(f"/repos/{repo}/pulls/{number}/files")

    def pull(self, repo: str, number: int) -> Dict[str, Any]:
        return self.request("GET", f"/repos/{repo}/pulls/{number}")
