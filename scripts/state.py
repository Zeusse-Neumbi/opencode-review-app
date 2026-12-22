"""Review state, markers, and GitHub thread helpers shared by scripts."""

from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from gh_api import GitHub, GitHubError

SUMMARY_MARKER = "<!-- opencode-review:summary -->"
STATE_PREFIX = "<!-- opencode-review-state: "
FP_PREFIX = "<!-- opencode-review:fingerprint: "
FP_SUFFIX = " -->"
REVIEW_MARKER_PREFIX = "<!-- opencode-review:review "
REVIEW_MARKER_SUFFIX = " -->"

DEFAULT_STATE: Dict[str, Any] = {
    "version": 1,
    "reviewed_heads": [],
    "reviewed_revisions": [],
    "last_head": None,
    "last_content_id": None,
    "last_round": 0,
    "last_outcome": None,
    "rejected": False,
    "rejected_head": None,
    "open_fingerprints": [],
}


def _compact_json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=True, sort_keys=True)


def embed_state(state: Dict[str, Any]) -> str:
    return STATE_PREFIX + _compact_json(state) + " -->"


def extract_state(body: str) -> Optional[Dict[str, Any]]:
    if not body:
        return None
    start = body.find(STATE_PREFIX)
    if start < 0:
        return None
    start += len(STATE_PREFIX)
    end = body.find(" -->", start)
    if end < 0:
        return None
    try:
        value = json.loads(body[start:end])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def review_marker(head_sha: str, event: str, round_no: int, outcome: str, content: str = "") -> str:
    data: Dict[str, Any] = {"head": head_sha, "event": event, "round": round_no, "outcome": outcome}
    if content:
        data["content"] = content
    return REVIEW_MARKER_PREFIX + _compact_json(data) + REVIEW_MARKER_SUFFIX


def extract_review_marker(body: str) -> Optional[Dict[str, Any]]:
    if not body:
        return None
    start = body.find(REVIEW_MARKER_PREFIX)
    if start < 0:
        return None
    start += len(REVIEW_MARKER_PREFIX)
    end = body.find(REVIEW_MARKER_SUFFIX, start)
    if end < 0:
        return None
    try:
        value = json.loads(body[start:end])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def extract_fingerprint(body: str) -> Optional[str]:
    if not body:
        return None
    start = body.find(FP_PREFIX)
    if start < 0:
        return None
    start += len(FP_PREFIX)
    end = body.find(FP_SUFFIX, start)
    if end < 0:
        return None
    fp = body[start:end].strip()
    return fp or None


def fingerprint_marker(fp: str) -> str:
    return f"{FP_PREFIX}{fp}{FP_SUFFIX}"


def trusted_bot_user(comment: Dict[str, Any], self_login: Optional[str]) -> bool:
    user = comment.get("user") or {}
    login = user.get("login") or ""
    override = os.environ.get("REVIEW_BOT_LOGIN")
    if override:
        return login == override
    if self_login and login == self_login:
        return True
    if login == "github-actions[bot]":
        return True
    # Installation tokens cannot call /user. Be conservative: only trust an
    # explicit bot login override or the built-in actions bot when we cannot
    # identify ourselves.
    return False


def normalize_state(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    state = dict(DEFAULT_STATE)
    if isinstance(raw, dict):
        for key, default in DEFAULT_STATE.items():
            value = raw.get(key, default)
            if isinstance(default, list):
                state[key] = list(value) if isinstance(value, list) else []
            else:
                state[key] = value
    state["version"] = 1
    return state


def fetch_summary_comment(gh: GitHub, repo: str, pr: int,
                          comments: Optional[List[Dict[str, Any]]] = None
                          ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    comments = comments if comments is not None else gh.repo_issue_comments(repo, pr)
    self_login = gh.current_login()
    found: List[Dict[str, Any]] = []
    for c in comments:
        body = c.get("body") or ""
        if SUMMARY_MARKER not in body:
            continue
        if not trusted_bot_user(c, self_login):
            continue
        found.append(c)
    if not found:
        return None, None
    found.sort(key=lambda c: (c.get("updated_at") or c.get("created_at") or "", c.get("id") or 0))
    comment = found[-1]
    state = normalize_state(extract_state(comment.get("body") or ""))
    return comment, state


def compute_round(
    state: Dict[str, Any],
    head_sha: str,
    content_id: Optional[str] = None,
    count_by: str = "head_sha",
    base_only_rebase_increments: bool = False,
) -> Tuple[int, bool, List[str], List[str]]:
    """Return (round_no, is_new_revision, reviewed_heads, reviewed_revisions).

    content mode deduplicates identical patch content (e.g. a base-only
    rebase/restack) and does not burn a review round for a new head SHA with
    the same reviewed content. head_sha mode preserves legacy behavior.
    """
    heads = list(state.get("reviewed_heads") or [])
    revisions = list(state.get("reviewed_revisions") or [])
    if count_by != "content":
        if head_sha in heads:
            return heads.index(head_sha) + 1, False, heads, revisions
        heads.append(head_sha)
        return len(heads), True, heads, revisions

    legacy = not revisions and bool(heads)
    if legacy:
        # Migrate legacy state (no content IDs) by treating old heads as revisions.
        revisions = list(heads)
        if head_sha in heads and content_id and content_id not in revisions:
            revisions[heads.index(head_sha)] = content_id
    key = content_id or head_sha
    new_head = head_sha not in heads
    # Rounds never regress: a force-push back to earlier content must not reset
    # the round counter (that would refresh an already rejected PR).
    last_round = int(state.get("last_round") or 0)
    if base_only_rebase_increments:
        head_key = f"{head_sha}:{key}"
        if head_key in revisions:
            return max(len(revisions), revisions.index(head_key) + 1, last_round), False, heads, revisions
    if key in revisions:
        if new_head:
            heads.append(head_sha)
        if base_only_rebase_increments and new_head:
            revisions.append(f"{head_sha}:{key}")
            return len(revisions), True, heads, revisions
        return max(len(revisions), revisions.index(key) + 1, last_round), False, heads, revisions
    revisions.append(key)
    if new_head:
        heads.append(head_sha)
    return len(revisions), True, heads, revisions


def _graphql_threads(gh: GitHub, repo: str, pr: int) -> List[Dict[str, Any]]:
    owner, name = repo.split("/", 1)
    query = """
    query($owner: String!, $name: String!, $number: Int!, $cursor: String) {
      repository(owner: $owner, name: $name) {
        pullRequest(number: $number) {
          reviewThreads(first: 100, after: $cursor) {
            pageInfo { hasNextPage endCursor }
            nodes {
              id
              isResolved
              isOutdated
              path
              line
              comments(first: 100) {
                nodes {
                  databaseId
                  body
                  author { login }
                }
              }
            }
          }
        }
      }
    }
    """
    threads: List[Dict[str, Any]] = []
    cursor: Optional[str] = None
    for _ in range(30):
        data = gh.graphql(query, {"owner": owner, "name": name, "number": pr, "cursor": cursor})
        pull = ((data.get("repository") or {}).get("pullRequest") or {})
        conn = pull.get("reviewThreads") or {}
        for node in conn.get("nodes") or []:
            comments = [c for c in (((node.get("comments") or {}).get("nodes")) or []) if c]
            threads.append({
                "id": node.get("id"),
                "is_resolved": bool(node.get("isResolved")),
                "is_outdated": bool(node.get("isOutdated")),
                "path": node.get("path"),
                "line": node.get("line"),
                "comments": comments,
            })
        page = conn.get("pageInfo") or {}
        if not page.get("hasNextPage"):
            break
        cursor = page.get("endCursor")
        if not cursor:
            break
    return threads


def fetch_threads_safe(gh: GitHub, repo: str, pr: int) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    try:
        return _graphql_threads(gh, repo, pr), None
    except Exception as exc:  # noqa: BLE001 - degrade gracefully
        return [], f"{type(exc).__name__}: {exc}"


def collect_existing_findings(gh: GitHub, repo: str, pr: int,
                              review_comments: Optional[List[Dict[str, Any]]] = None
                              ) -> Dict[str, Any]:
    """Return existing bot review comments, threads, and fingerprints.

    A fingerprint is considered already-posted if it appeared in any trusted
    bot review comment, regardless of whether the thread was resolved.
    """
    review_comments = review_comments if review_comments is not None else gh.review_comments(repo, pr)
    self_login = gh.current_login()
    bot_comments: Dict[int, Dict[str, Any]] = {}
    by_fp: Dict[str, Dict[str, Any]] = {}
    for c in review_comments:
        if not trusted_bot_user(c, self_login):
            continue
        cid = c.get("id")
        if cid is not None:
            bot_comments[int(cid)] = c
        fp = extract_fingerprint(c.get("body") or "")
        if fp:
            by_fp[fp] = {
                "fingerprint": fp,
                "comment_id": cid,
                "review_id": c.get("pull_request_review_id"),
                "path": c.get("path"),
                "line": c.get("line") or c.get("original_line"),
                "html_url": c.get("html_url"),
                "state": "open",
                "thread_id": None,
                "is_outdated": False,
            }
    threads, thread_err = fetch_threads_safe(gh, repo, pr)
    thread_by_fp: Dict[str, Dict[str, Any]] = {}
    for t in threads:
        cids = [int(c["databaseId"]) for c in t.get("comments") or [] if c.get("databaseId") is not None]
        if not any(cid in bot_comments for cid in cids):
            continue
        fps: List[str] = []
        for c in t.get("comments") or []:
            cid = c.get("databaseId")
            body = c.get("body") or ""
            if cid in bot_comments:
                fp = extract_fingerprint(body)
                if fp:
                    fps.append(fp)
        if not fps:
            continue
        state = "resolved" if t.get("is_resolved") else ("outdated" if t.get("is_outdated") else "open")
        for fp in fps:
            thread_by_fp[fp] = {
                "thread_id": t.get("id"),
                "is_resolved": bool(t.get("is_resolved")),
                "is_outdated": bool(t.get("is_outdated")),
                "state": state,
                "path": t.get("path"),
                "line": t.get("line"),
            }
    for fp, info in by_fp.items():
        t = thread_by_fp.get(fp)
        if t:
            info.update(t)
    # Threads with fingerprints in comments that were not in review_comments
    # (e.g. pagination differences) are still recorded.
    for fp, t in thread_by_fp.items():
        if fp not in by_fp:
            by_fp[fp] = {
                "fingerprint": fp,
                "comment_id": None,
                "review_id": None,
                "path": t.get("path"),
                "line": t.get("line"),
                "html_url": None,
                **t,
            }
    return {
        "findings": by_fp,
        "threads": threads,
        "thread_error": thread_err,
        "bot_comment_ids": sorted(bot_comments.keys()),
    }


def build_existing_review_payload(
    gh: GitHub, repo: str, pr: int, head_sha: str,
    content_id: Optional[str] = None,
    policy: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    import review_policy as rp
    effective = policy or rp.validate_policy(rp.load_default_policy())
    rounds_cfg = (effective.get("review") or {}).get("rounds") or {}
    comments = gh.repo_issue_comments(repo, pr)
    summary_comment, state = fetch_summary_comment(gh, repo, pr, comments)
    round_no, is_new_revision, reviewed_heads_after, reviewed_revisions_after = compute_round(
        state, head_sha, content_id,
        count_by=str(rounds_cfg.get("count_by") or "content"),
        base_only_rebase_increments=bool(rounds_cfg.get("base_only_rebase_increments", False)),
    )
    existing = collect_existing_findings(gh, repo, pr)
    existing_findings = []
    for fp, info in sorted(existing["findings"].items()):
        existing_findings.append({
            "fingerprint": fp,
            "path": info.get("path"),
            "line": info.get("line"),
            "state": info.get("state"),
            "is_resolved": bool(info.get("is_resolved", info.get("state") == "resolved")),
            "is_outdated": bool(info.get("is_outdated", False)),
        })
    return {
        "state": state,
        "summary_comment_id": summary_comment.get("id") if summary_comment else None,
        "round": round_no,
        "is_new_head": is_new_revision,
        "is_new_revision": is_new_revision,
        "content_id": content_id,
        "reviewed_heads": state.get("reviewed_heads") or [],
        "reviewed_revisions": state.get("reviewed_revisions") or [],
        "reviewed_heads_after": reviewed_heads_after,
        "reviewed_revisions_after": reviewed_revisions_after,
        "existing_findings": existing_findings,
        "thread_error": existing.get("thread_error"),
        "max_rounds": rp.max_review_rounds(effective),
    }
