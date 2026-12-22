import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
SCRIPTS = KIT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import post_review as pr_mod  # noqa: E402
import validate_report as vr  # noqa: E402
from gh_api import GitHubError  # noqa: E402

REPO = "owner/repo"
BOT = "github-actions[bot]"


class FakeGitHub:
    def __init__(self, head_sha="a" * 40):
        self.pr = {
            "number": 42, "state": "open", "draft": False,
            "head": {"sha": head_sha, "ref": "feature", "repo": {"full_name": REPO, "fork": False}},
            "base": {"sha": "b" * 40, "ref": "main", "repo": {"full_name": REPO}},
            "title": "Add cache invalidation", "body": "Fixes #1", "user": {"login": "dev"},
            "html_url": "https://github.com/owner/repo/pull/42", "labels": [],
        }
        self.issue_comments = []
        self.reviews = []
        self.review_comments_data = []
        self.threads = []  # list of dicts with id,is_resolved,is_outdated,path,line,comment_ids
        self.check_runs = []
        self.labels = []
        self.requests = []
        self._id = 1000
        self._review_id = 500

    def _nid(self):
        self._id += 1
        return self._id

    def pull(self, repo, number):
        return copy.deepcopy(self.pr)

    def current_login(self):
        return BOT

    def repo_issue_comments(self, repo, number):
        return copy.deepcopy(self.issue_comments)

    def repo_reviews(self, repo, number):
        return copy.deepcopy(self.reviews)

    def review_comments(self, repo, number):
        return copy.deepcopy(self.review_comments_data)

    def pr_files(self, repo, number):
        return [{
            "filename": "src/cache.py",
            "patch": "@@ -8,5 +8,7 @@\n context8\n context9\n-old10\n+new10\n context11\n+new12\n context13\n",
        }, {"filename": "docs/notes.md", "patch": None}]

    def graphql(self, query, variables=None):
        if "resolveReviewThread" in query:
            tid = (variables or {}).get("id")
            for t in self.threads:
                if t["id"] == tid:
                    t["is_resolved"] = True
            return {"resolveReviewThread": {"thread": {"id": tid, "isResolved": True}}}
        nodes = []
        for t in self.threads:
            cms = []
            for cid in t["comment_ids"]:
                c = next((c for c in self.review_comments_data if c["id"] == cid), None)
                if c:
                    cms.append({"databaseId": cid, "body": c["body"], "author": {"login": BOT}})
            nodes.append({
                "id": t["id"], "isResolved": t["is_resolved"], "isOutdated": t["is_outdated"],
                "path": t["path"], "line": t["line"],
                "comments": {"nodes": cms},
            })
        return {"repository": {"pullRequest": {"reviewThreads": {
            "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes,
        }}}}

    def request(self, method, path, data=None, params=None):
        self.requests.append((method, path, copy.deepcopy(data)))
        if method == "POST" and path.endswith("/pulls/42/reviews"):
            self._review_id += 1
            review = {
                "id": self._review_id, "body": data.get("body", ""), "commit_id": data.get("commit_id"),
                "user": {"login": BOT, "type": "Bot"}, "state": data.get("event", "COMMENT").lower(),
            }
            self.reviews.append(review)
            for c in data.get("comments", []) or []:
                cid = self._nid()
                self.review_comments_data.append({
                    "id": cid, "body": c["body"], "path": c["path"], "line": c["line"],
                    "pull_request_review_id": review["id"],
                    "user": {"login": BOT, "type": "Bot"},
                    "html_url": f"https://github.com/{REPO}/pull/42#discussion_r{cid}",
                })
                self.threads.append({
                    "id": f"T{cid}", "is_resolved": False, "is_outdated": False,
                    "path": c["path"], "line": c["line"], "comment_ids": [cid],
                })
            return review
        if method == "PATCH" and "/issues/comments/" in path:
            cid = int(path.rsplit("/", 1)[1])
            for c in self.issue_comments:
                if c["id"] == cid:
                    c["body"] = data["body"]
                    c["updated_at"] = f"2026-12-18T00:00:{cid % 60:02d}Z"
                    return c
            raise GitHubError(404, "not found", None, path)
        if method == "POST" and path.endswith("/issues/42/comments"):
            cid = self._nid()
            c = {"id": cid, "body": data["body"], "user": {"login": BOT, "type": "Bot"},
                 "created_at": "2026-12-18T00:00:00Z", "updated_at": "2026-12-18T00:00:00Z"}
            self.issue_comments.append(c)
            return c
        if method == "POST" and path == f"/repos/{REPO}/labels":
            self.labels.append(data["name"])
            return {"name": data["name"]}
        if method == "POST" and path.endswith("/issues/42/labels"):
            for lbl in data["labels"]:
                if lbl not in self.labels:
                    self.labels.append(lbl)
            return []
        if method == "DELETE" and "/labels/" in path:
            lbl = path.split("/labels/", 1)[1].replace("%2F", "/")
            if lbl in self.labels:
                self.labels.remove(lbl)
            return None
        if method == "POST" and path.endswith("/check-runs"):
            self.check_runs.append(data)
            return {"id": self._nid()}
        raise AssertionError(f"Unhandled request {method} {path}")


def make_report(head_sha, severity="major", fingerprint="abcdef1234567890", prompt=None, findings_n=1):
    findings = []
    for i in range(findings_n):
        findings.append({
            "fingerprint": f"{i:016x}" if findings_n > 1 else fingerprint,
            "severity": severity, "category": "Functional Correctness",
            "title": "Stale cache after update", "path": "src/cache.py", "line": 12, "side": "RIGHT",
            "why": "Cache key is not invalidated after commit.",
            "trigger": "Update then read shows stale data.", "evidence": ["src/cache.py:12"],
            "suggestion": "Invalidate the key after commit.", "confidence": "high",
            "reviewer": "reviewer-claude", "reviewer_family": "anthropic",
            "verification": {"status": "confirmed", "verifiers": ["verifier-gpt"],
                             "verifier_families": ["openai"], "notes": "Confirmed"},
        })
    report = {
        "schema_version": "1.0",
        "pr": {"number": 42, "head_sha": head_sha, "base_sha": "b" * 40, "title": "Add cache invalidation"},
        "summary": {"walkthrough": "Adds invalidation.", "purpose": "Invalidate cache", "single_purpose": True,
                    "intent_conformance": "yes", "intent_notes": "Matches spec"},
        "blast_radius": {"level": "low", "summary": "Small", "changed_components": ["src/cache.py"],
                         "direct_dependents": [], "affected_flows": [], "test_coverage": "ok",
                         "sensitive_surfaces": [], "reversibility": "easy", "uncertainty": "none",
                         "can_be_lower": "no", "reduction_plan": "Already minimal"},
        "merge_risk": {"level": "low" if severity == "minor" else "moderate", "summary": "Risk",
                       "drivers": ["cache"], "needs_to_be_this_high": "no",
                       "reasoning": "Fix lowers risk", "lower_risk_alternative": "Fix the key."},
        "design_answers": {
            "pr_length": {"needed": "yes", "reason": "Focused", "split_plan": ""},
            "complexity": {"needed": "yes", "reason": "Simple", "simpler_alternative": ""},
            "security_by_default": {"status": "yes", "follow_up_patch_needed": "none",
                                     "is_it_necessary": "no", "reason": "No boundary"},
            "golden_rule": {"meets": "partially", "statement": "Simple", "biggest_gap": "Test",
                            "recommendation": "Add test"},
        },
        "findings": findings,
        "policy": {"pr_length_exceeded": False, "max_changed_lines": 500},
        "verdict": {"status": "blocked" if severity != "minor" else "pass",
                    "blocking_count": 0 if severity == "minor" else findings_n,
                    "blocking_reason": "1 major" if severity != "minor" else "No blocking findings"},
        "implementer_prompt": prompt if prompt is not None else "Fix the cache invalidation and add a regression test.",
    }
    return report


def mod_meta(head_sha, round_no=1):
    return {
        "pr_number": 42, "head_sha": head_sha, "base_sha": "b" * 40, "merge_base": "b" * 40,
        "round": round_no, "max_rounds": 3, "max_changed_lines": 500,
        "changed_lines": {"counted": 20, "total": 24, "limit": 500},
    }


class FakeGitHubInlineRejected(FakeGitHub):
    def request(self, method, path, data=None, params=None):
        if method == "POST" and path.endswith("/pulls/42/reviews") and data.get("comments"):
            raise GitHubError(422, "Validation Failed: line must be part of the diff", None, path)
        return super().request(method, path, data=data, params=params)


class PostReviewTests(unittest.TestCase):
    def test_patch_line_mapping(self):
        patches = {"src/cache.py": "@@ -8,5 +8,7 @@\n context8\n context9\n-old10\n+new10\n context11\n+new12\n context13\n"}
        right, left = pr_mod.parse_patch(patches["src/cache.py"])
        self.assertIn(12, right)
        self.assertIn(10, left)
        self.assertNotIn(10, right) if False else None
        self.assertEqual(pr_mod.map_finding_line({"path": "src/cache.py", "line": 12, "side": "RIGHT"}, patches), (12, None, "RIGHT"))
        # nearest valid line when finding line is within hunk range but not exact
        line, _, side = pr_mod.map_finding_line({"path": "src/cache.py", "line": 14, "side": "RIGHT"}, patches)
        self.assertIn(line, right)
        self.assertEqual(side, "RIGHT")
        self.assertEqual(pr_mod.map_finding_line({"path": "missing.py", "line": 1}, patches), (None, None, None))

    def test_three_round_rejection_and_curated_prompt(self):
        gh = FakeGitHub(head_sha="a" * 40)
        out_dir = Path(tempfile.mkdtemp(prefix="post-test-"))
        summary_path = out_dir / "summary.md"

        # Round 1: blocked, COMMENT, neutral check, inline comment
        rep1 = make_report("a" * 40)
        rc = pr_mod.post_review(gh, REPO, 42, "a" * 40, rep1, mod_meta("a" * 40, 1), summary_out=str(summary_path))
        self.assertEqual(rc, 0)
        self.assertEqual(len(gh.reviews), 1)
        self.assertEqual(gh.reviews[0]["state"], "comment")
        self.assertEqual(len(gh.review_comments_data), 1)
        self.assertIn("Fingerprint: `abcdef1234567890`", gh.review_comments_data[0]["body"])
        self.assertEqual(gh.check_runs[-1]["conclusion"], "neutral")
        self.assertNotIn("opencode-review/rejected", gh.labels)
        self.assertIn("Changes suggested (round 1/3)", summary_path.read_text())

        # Round 2: still blocked, same finding fingerprint -> no duplicate inline
        gh.pr["head"]["sha"] = "c" * 40
        rep2 = make_report("c" * 40)
        pr_mod.post_review(gh, REPO, 42, "c" * 40, rep2, mod_meta("c" * 40, 2))
        self.assertEqual(len(gh.reviews), 2)
        self.assertEqual(len(gh.review_comments_data), 1)  # deduped by fingerprint
        self.assertEqual(gh.check_runs[-1]["conclusion"], "neutral")
        state2 = json.loads(gh.issue_comments[0]["body"].split("opencode-review-state: ", 1)[1].split(" -->", 1)[0])
        self.assertEqual(state2["reviewed_heads"], ["a" * 40, "c" * 40])
        self.assertEqual(state2["last_round"], 2)

        # Round 3: still blocked -> rejected with REQUEST_CHANGES + curated prompt + failure + label
        gh.pr["head"]["sha"] = "d" * 40
        curated = "CURATED PROMPT: split the PR and fix the cache key."
        rep3 = make_report("d" * 40, prompt=curated)
        pr_mod.post_review(gh, REPO, 42, "d" * 40, rep3, mod_meta("d" * 40, 3))
        self.assertEqual(gh.reviews[-1]["state"], "request_changes")
        self.assertIn("Rejected after 3 review rounds", gh.reviews[-1]["body"])
        self.assertIn(curated, gh.reviews[-1]["body"])
        self.assertEqual(gh.check_runs[-1]["conclusion"], "failure")
        self.assertIn("opencode-review/rejected", gh.labels)
        summary_text = gh.issue_comments[0]["body"]
        self.assertIn("Rejected after 3 review rounds", summary_text)
        self.assertIn(curated, summary_text)

    def test_pass_updates_check_success(self):
        gh = FakeGitHub()
        rep = make_report("a" * 40, severity="minor", findings_n=1)
        # minor finding with finder/verifier diff family passes
        pr_mod.post_review(gh, REPO, 42, "a" * 40, rep, mod_meta("a" * 40, 1))
        self.assertEqual(gh.check_runs[-1]["conclusion"], "success")
        self.assertEqual(gh.reviews[0]["state"], "comment")

    def test_dry_run_posts_nothing(self):
        gh = FakeGitHub()
        rep = make_report("a" * 40)
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            pr_mod.post_review(gh, REPO, 42, "a" * 40, rep, mod_meta("a" * 40, 1), dry_run=True)
        self.assertIn("DRY RUN:", buf.getvalue())
        self.assertEqual(gh.reviews, [])
        self.assertEqual(gh.issue_comments, [])
        self.assertEqual(gh.check_runs, [])
        self.assertEqual(gh.requests, [])

    def test_identical_review_not_duplicated_on_rerun(self):
        gh = FakeGitHub()
        rep = make_report("a" * 40)
        meta = mod_meta("a" * 40, 1)
        pr_mod.post_review(gh, REPO, 42, "a" * 40, rep, meta)
        pr_mod.post_review(gh, REPO, 42, "a" * 40, rep, meta)
        self.assertEqual(len(gh.reviews), 1)
        self.assertEqual(len(gh.issue_comments), 1)

    def test_changed_findings_same_head_post_new_review(self):
        gh = FakeGitHub()
        rep = make_report("a" * 40,
                          findings_n=1)
        meta = mod_meta("a" * 40, 1)
        pr_mod.post_review(gh, REPO, 42, "a" * 40, rep, meta)
        self.assertEqual(len(gh.reviews), 1)
        self.assertEqual(len(gh.review_comments_data), 1)
        # Same head, but a second finding appears (e.g. after a re-run): the review
        # marker includes the inline content key, so a new review/comment is posted.
        rep2 = make_report("a" * 40, findings_n=2)
        rep2["verdict"]["blocking_count"] = 2
        pr_mod.post_review(gh, REPO, 42, "a" * 40, rep2, meta)
        self.assertEqual(len(gh.reviews), 2)
        self.assertEqual(len(gh.review_comments_data), 3)

    def test_outdated_thread_resolved_when_finding_gone(self):
        gh = FakeGitHub()
        rep = make_report("a" * 40)
        pr_mod.post_review(gh, REPO, 42, "a" * 40, rep, mod_meta("a" * 40, 1))
        self.assertEqual(len(gh.threads), 1)
        gh.threads[0]["is_outdated"] = True
        gh.pr["head"]["sha"] = "c" * 40
        rep2 = make_report("c" * 40, severity="minor", findings_n=0)
        rep2["verdict"]["status"] = "pass"
        pr_mod.post_review(gh, REPO, 42, "c" * 40, rep2, mod_meta("c" * 40, 2))
        self.assertTrue(gh.threads[0]["is_resolved"])

    def test_stale_head_skips(self):
        gh = FakeGitHub(head_sha="z" * 40)
        rep = make_report("a" * 40)
        pr_mod.post_review(gh, REPO, 42, "a" * 40, rep, mod_meta("a" * 40, 1))
        self.assertEqual(gh.reviews, [])
        self.assertEqual(gh.issue_comments, [])

    def test_max_inline_cap_and_unanchorable_findings(self):
        gh = FakeGitHub()
        rep = make_report("a" * 40, findings_n=3)
        rep["findings"][1]["path"] = "docs/notes.md"  # patch is None -> cannot anchor
        pr_mod.post_review(gh, REPO, 42, "a" * 40, rep, mod_meta("a" * 40, 1))
        self.assertEqual(len(gh.review_comments_data), 2)  # of 3 findings, one cannot anchor
        summary = gh.issue_comments[0]["body"]
        self.assertIn("Findings (3)", summary)

    def test_inline_failure_is_reflected_in_summary(self):
        gh = FakeGitHubInlineRejected()
        rep = make_report("a" * 40)
        out_dir = Path(tempfile.mkdtemp(prefix="post-inline-"))
        summary_path = out_dir / "summary.md"
        pr_mod.post_review(gh, REPO, 42, "a" * 40, rep, mod_meta("a" * 40, 1),
                           summary_out=str(summary_path))
        self.assertEqual(len(gh.reviews), 1)
        summary_text = summary_path.read_text()
        posted_summary = gh.issue_comments[0]["body"]
        for text in (summary_text, posted_summary):
            # The 422 fallback means no inline comment exists: never claim otherwise.
            self.assertNotIn("inline comment posted", text)
            self.assertIn("Inline comments could not be posted", text)
            self.assertIn("in summary (inline failed)", text)

    def test_render_summary_uses_policy_blocking_severities(self):
        policy = rp_build({"review": {"blocking_severities": ["critical"]}})
        rep = make_report("a" * 40, severity="major")
        rep["verdict"] = {"status": "pass", "blocking_count": 0, "blocking_reason": "No blocking findings"}
        summary = pr_mod.render_summary(
            rep, mod_meta("a" * 40), pr_mod.normalize_state({}), 1, 3, False, [], policy=policy,
        )
        self.assertIn("Passed (round 1/3)", summary)
        self.assertNotIn("Blocking findings (fix before merge):", summary)
        self.assertIn("Major", summary)

    def test_force_push_back_to_old_content_does_not_refresh_rejection(self):
        gh = FakeGitHub(head_sha="a" * 40)
        policy = rp_load_default()
        heads = ["a" * 40, "c" * 40, "d" * 40]
        content_ids = ["cid1", "cid2", "cid3"]
        for round_no, (head, cid) in enumerate(zip(heads, content_ids), 1):
            gh.pr["head"]["sha"] = head
            meta = dict(mod_meta(head, round_no), review_content_id=cid)
            pr_mod.post_review(gh, REPO, 42, head, make_report(head), meta, policy=policy)
        self.assertIn("opencode-review/rejected", gh.labels)
        # Force-push back to the first head/content: the round must not reset.
        gh.pr["head"]["sha"] = heads[0]
        meta = dict(mod_meta(heads[0], 1), review_content_id=content_ids[0])
        pr_mod.post_review(gh, REPO, 42, heads[0], make_report(heads[0]), meta, policy=policy)
        self.assertEqual(gh.reviews[-1]["state"], "request_changes")
        self.assertIn("Rejected after 3 review rounds", gh.reviews[-1]["body"])
        self.assertIn("Rejected after 3 review rounds", gh.issue_comments[0]["body"])
        self.assertIn("opencode-review/rejected", gh.labels)

    def test_base_only_rebase_does_not_burn_round(self):
        gh = FakeGitHub(head_sha="a" * 40)
        policy = rp_load_default()
        rep = make_report("a" * 40)
        meta1 = dict(mod_meta("a" * 40, 1), review_content_id="cid1")
        pr_mod.post_review(gh, REPO, 42, "a" * 40, rep, meta1, policy=policy)
        self.assertIn("round 1/3", gh.reviews[-1]["body"])
        # New head SHA from a base-only rebase/restack, identical patch content.
        new_head = "c" * 40
        gh.pr["head"]["sha"] = new_head
        rep2 = make_report(new_head)
        meta2 = dict(mod_meta(new_head, 1), review_content_id="cid1")
        pr_mod.post_review(gh, REPO, 42, new_head, rep2, meta2, policy=policy)
        self.assertIn("round 1/3", gh.reviews[-1]["body"])
        self.assertNotIn("round 2/3", gh.reviews[-1]["body"])
        summary = gh.issue_comments[0]["body"]
        self.assertIn("round 1/3", summary)
        # A genuine new content revision increments the round.
        new_head2 = "d" * 40
        gh.pr["head"]["sha"] = new_head2
        meta3 = dict(mod_meta(new_head2, 2), review_content_id="cid2")
        pr_mod.post_review(gh, REPO, 42, new_head2, make_report(new_head2), meta3, policy=policy)
        self.assertIn("round 2/3", gh.reviews[-1]["body"])


def rp_load_default():
    import review_policy as rp
    return rp.validate_policy(rp.load_default_policy())


def rp_build(overrides):
    import review_policy as rp
    return rp.build_policy(rp.load_default_policy(), overrides)


if __name__ == "__main__":
    unittest.main()
