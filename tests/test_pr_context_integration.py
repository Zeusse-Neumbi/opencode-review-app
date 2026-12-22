import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import pr_context as pc  # noqa: E402

CRG_BIN = Path(os.environ.get("CRG_TEST_BIN", "/tmp/opencode/crg-venv/bin/code-review-graph"))


def git(cwd, *args, check=True, text=True):
    env = dict(os.environ)
    env.update({"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@t", "GIT_TERMINAL_PROMPT": "0"})
    return subprocess.run(["git", *args], cwd=str(cwd), check=check, text=text, capture_output=True, env=env)


class FakeGH:
    def __init__(self, pr):
        self.pr = pr

    def pull(self, repo, number):
        return self.pr

    def request(self, method, path, data=None, params=None):
        if "/issues/" in path:
            return {"title": "Add feature", "body": "Must invalidate cache. Fixes #1", "state": "open"}
        raise AssertionError(f"unexpected {method} {path}")


def make_pr_repo(tmp, config):
    """Create an origin + clone with main and a feature PR ref; return (ws, head, base)."""
    origin = tmp / "origin.git"
    subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True)
    work = tmp / "work"
    work.mkdir()
    git(work, "init", "-q", "-b", "main")
    (work / "app.py").write_text("a = 1\n")
    if config is not None:
        (work / ".opencode" / "review").mkdir(parents=True)
        (work / ".opencode" / "review" / "config.json").write_text(config)
    git(work, "add", ".")
    git(work, "commit", "-qm", "base")
    git(work, "remote", "add", "origin", str(origin))
    git(work, "push", "-q", "origin", "main")
    git(origin, "symbolic-ref", "HEAD", "refs/heads/main")
    base_sha = git(work, "rev-parse", "main").stdout.strip()
    git(work, "checkout", "-qb", "feature")
    (work / "app.py").write_text("a = 2\n")
    git(work, "add", ".")
    git(work, "commit", "-qm", "feature")
    head_sha = git(work, "rev-parse", "HEAD").stdout.strip()
    git(work, "push", "-q", "origin", "feature")
    git(work, "update-ref", "refs/pull/44/head", head_sha)
    git(work, "push", "-q", "origin", "refs/pull/44/head:refs/pull/44/head")
    ws = tmp / "workspace"
    subprocess.run(["git", "clone", "-q", str(origin), str(ws)], check=True)
    git(ws, "config", "user.email", "t@t")
    git(ws, "config", "user.name", "t")
    return ws, head_sha, base_sha


def pr_payload(head_sha, base_sha, labels=None):
    return {
        "number": 44, "state": "open", "draft": False, "title": "Policy test",
        "body": "", "html_url": "", "user": {"login": "dev"},
        "labels": [{"name": name} for name in (labels or [])],
        "head": {"sha": head_sha, "ref": "feature", "repo": {"full_name": "o/r", "fork": False}},
        "base": {"sha": base_sha, "ref": "main", "repo": {"full_name": "o/r"}},
    }


def context_args(tmp):
    return Namespace(
        repo="o/r", run_id="", pr_number=44, head_sha="", repo_dir=str(tmp / "workspace"),
        worktree=str(tmp / "pr-tree"), output=str(tmp / "context"),
        crg_bin="", crg_data_dir="", no_graph=True, github_output="",
    )


class PrContextIntegrationTests(unittest.TestCase):
    @unittest.skipUnless(CRG_BIN.exists(), "code-review-graph test venv not available")
    def test_build_context_end_to_end(self):
        tmp = Path(tempfile.mkdtemp(prefix="ctx-int-"))
        try:
            origin = tmp / "origin.git"
            subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True)
            work = tmp / "work"
            work.mkdir()
            git(work, "init", "-q", "-b", "main")
            (work / "src").mkdir()
            (work / "src" / "cache.py").write_text("CACHE = {}\n\ndef get(k):\n    return CACHE.get(k)\n")
            (work / "src" / "app.py").write_text("from cache import get\nprint(get('a'))\n")
            (work / "src" / "unused.py").write_text("VALUE = 1\n")
            git(work, "add", ".")
            git(work, "commit", "-qm", "base")
            git(work, "remote", "add", "origin", str(origin))
            git(work, "push", "-q", "origin", "main")
            git(origin, "symbolic-ref", "HEAD", "refs/heads/main")
            git(work, "checkout", "-qb", "feature")
            (work / "src" / "cache.py").write_text(
                "CACHE = {}\n\ndef get(k):\n    return CACHE.get(k)\n\ndef invalidate(k):\n    CACHE.pop(k, None)\n"
            )
            (work / "src" / "app.py").write_text("from cache import get, invalidate\ninvalidate('a')\nprint(get('a'))\n")
            (work / "package-lock.json").write_text(json.dumps({"lockfileVersion": 3, "packages": {"x" * 200: {}}}))
            (work / "tests").mkdir()
            (work / "tests" / "test_cache.py").write_text("from cache import invalidate\n")
            git(work, "add", ".")
            git(work, "commit", "-qm", "add invalidate")
            head_sha = git(work, "rev-parse", "HEAD").stdout.strip()
            base_sha = git(work, "rev-parse", "main").stdout.strip()
            git(work, "push", "-q", "origin", "feature")
            git(work, "update-ref", "refs/pull/42/head", head_sha)
            git(work, "push", "-q", "origin", "refs/pull/42/head:refs/pull/42/head")
            # Clean clone as the trusted base repository checkout.
            ws = tmp / "workspace"
            subprocess.run(["git", "clone", "-q", str(origin), str(ws)], check=True)
            git(ws, "config", "user.email", "t@t")
            git(ws, "config", "user.name", "t")
            pr = {
                "number": 42, "state": "open", "draft": False, "title": "Add cache invalidation",
                "body": "Invalidate cache after updates. Fixes #1", "html_url": "https://github.com/o/r/pull/42",
                "user": {"login": "dev"}, "labels": [],
                "head": {"sha": head_sha, "ref": "feature", "repo": {"full_name": "o/r", "fork": False}},
                "base": {"sha": base_sha, "ref": "main", "repo": {"full_name": "o/r"}},
            }
            fake = FakeGH(pr)
            args = Namespace(
                repo="o/r", run_id="", pr_number=42, head_sha="", repo_dir=str(ws),
                worktree=str(tmp / "pr-tree"), output=str(tmp / "context"),
                crg_bin=str(CRG_BIN), crg_data_dir=str(tmp / "crg-data"), no_graph=False,
                github_output="",
            )
            with mock.patch.object(pc, "GitHub", lambda: fake), \
                 mock.patch.object(pc, "build_existing_review_payload", lambda *a, **k: {
                     "round": 1, "is_new_head": True, "existing_findings": []}):
                rc = pc.build_context(args)
            self.assertEqual(rc, 0)
            meta = json.loads((tmp / "context" / "meta.json").read_text())
            self.assertEqual(meta["pr_number"], 42)
            self.assertEqual(meta["head_sha"], head_sha)
            self.assertEqual(meta["merge_base"], base_sha)
            self.assertEqual(meta["round"], 1)
            # package-lock excluded from the counted lines; source/tests counted.
            numstat = git(work, "diff", "--numstat", base_sha, head_sha).stdout.strip().splitlines()
            expected = 0
            for line in numstat:
                a, d, p = line.split("\t", 2)
                if p != "package-lock.json":
                    expected += int(a) + int(d)
            self.assertEqual(meta["changed_lines"]["counted"], expected)
            self.assertEqual(meta["changed_lines"]["counted_additions"] + meta["changed_lines"]["counted_deletions"], expected)
            self.assertGreater(meta["changed_lines"]["total"], meta["changed_lines"]["counted"])
            self.assertIn("package-lock.json", meta["excluded_files"])
            self.assertIn("src/cache.py", meta["counted_files"])
            self.assertEqual(sorted(meta["counted_files"]), ["src/app.py", "src/cache.py", "tests/test_cache.py"])
            self.assertEqual(meta["changed_lines"]["breakdown"]["tests"], 1)
            self.assertGreater(meta["changed_lines"]["breakdown"]["production"], 0)
            self.assertEqual(meta["graph_status"], "ok")
            diff = (tmp / "context" / "diff.patch").read_text()
            self.assertIn("def invalidate", diff)
            self.assertIn("package-lock.json", diff)
            crg_summary = (tmp / "context" / "crg-summary.md").read_text()
            self.assertIn("code-review-graph", crg_summary)
            self.assertNotIn(str(tmp / "pr-tree"), crg_summary)
            self.assertIn("Add feature", (tmp / "context" / "linked-issues.md").read_text())
            # PR tree is a git worktree at head; no PR code executed.
            self.assertTrue((tmp / "pr-tree" / "src" / "cache.py").exists())
            self.assertEqual(git(tmp / "pr-tree", "rev-parse", "HEAD").stdout.strip(), head_sha)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_repo_script_size_policy_overrides_generic_count(self):
        tmp = Path(tempfile.mkdtemp(prefix="ctx-policy-"))
        try:
            origin = tmp / "origin.git"
            subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True)
            work = tmp / "work"
            work.mkdir()
            git(work, "init", "-q", "-b", "main")
            (work / "app.py").write_text("a = 1\nb = 2\nc = 3\n")
            git(work, "add", ".")
            git(work, "commit", "-qm", "initial base")
            git(work, "remote", "add", "origin", str(origin))
            git(work, "push", "-q", "origin", "main")
            git(origin, "symbolic-ref", "HEAD", "refs/heads/main")
            # PR branch is created BEFORE the review config/script exist on main.
            git(work, "checkout", "-qb", "feature")
            (work / "app.py").write_text("a = 1\nb = 20\nc = 3\nd = 4\n")
            (work / "docs").mkdir()
            (work / "docs" / "notes.md").write_text("\n".join(f"doc line {i}" for i in range(40)) + "\n")
            (work / "data.csv").write_text("\n".join(f"row,{i}" for i in range(40)) + "\n")
            git(work, "add", ".")
            git(work, "commit", "-qm", "change")
            head_sha = git(work, "rev-parse", "HEAD").stdout.strip()
            git(work, "push", "-q", "origin", "feature")
            git(work, "update-ref", "refs/pull/43/head", head_sha)
            git(work, "push", "-q", "origin", "refs/pull/43/head:refs/pull/43/head")
            # Now merge review config + size script onto main AFTER the PR branched.
            git(work, "checkout", "-q", "main")
            (work / ".opencode" / "review").mkdir(parents=True)
            (work / ".opencode" / "review" / "config.json").write_text(json.dumps({
                "size_policy": {"type": "repo_script", "path": "scripts/check_pr_size.sh"},
            }))
            (work / "scripts").mkdir()
            (work / "scripts" / "check_pr_size.sh").write_text(
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                "total=$(git diff --numstat \"$1\" \"$2\" | awk -F'\\t' '$3 ~ /\\.py$/ {t += $1 + $2} END {print t+0}')\n"
                "echo \"check_pr_size: total changed code LOC = $total (limit 500)\"\n"
                "[ \"$total\" -le 500 ]\n"
            )
            git(work, "add", ".")
            git(work, "commit", "-qm", "add review size policy")
            base_sha = git(work, "rev-parse", "HEAD").stdout.strip()
            git(work, "push", "-q", "origin", "main")
            ws = tmp / "workspace"
            subprocess.run(["git", "clone", "-q", str(origin), str(ws)], check=True)
            git(ws, "config", "user.email", "t@t")
            git(ws, "config", "user.name", "t")
            pr = {
                "number": 43, "state": "open", "draft": False, "title": "Policy test",
                "body": "", "html_url": "", "user": {"login": "dev"}, "labels": [],
                "head": {"sha": head_sha, "ref": "feature", "repo": {"full_name": "o/r", "fork": False}},
                "base": {"sha": base_sha, "ref": "main", "repo": {"full_name": "o/r"}},
            }
            fake = FakeGH(pr)
            args = Namespace(
                repo="o/r", run_id="", pr_number=43, head_sha="", repo_dir=str(ws),
                worktree=str(tmp / "pr-tree"), output=str(tmp / "context"),
                crg_bin="", crg_data_dir="", no_graph=True, github_output="",
            )
            with mock.patch.object(pc, "GitHub", lambda: fake), \
                 mock.patch.object(pc, "build_existing_review_payload", lambda *a, **k: {
                     "round": 1, "is_new_head": True, "existing_findings": []}):
                rc = pc.build_context(args)
            self.assertEqual(rc, 0)
            meta = json.loads((tmp / "context" / "meta.json").read_text())
            # Generic count includes docs/data (>= 80 lines); policy counts only .py (+2/-1 = 3).
            self.assertGreater(meta["changed_lines"]["generic_counted"], 50)
            self.assertEqual(meta["changed_lines"]["counted"], 3)
            self.assertEqual(meta["changed_lines"]["counted_source"], "repo_script:scripts/check_pr_size.sh")
            self.assertTrue(meta["size_policy"]["ok"])
            self.assertEqual(meta["size_policy"]["counted"], 3)
            self.assertEqual(meta["size_policy"]["path"], "scripts/check_pr_size.sh")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_repo_config_skip_label_addition(self):
        tmp = Path(tempfile.mkdtemp(prefix="ctx-label-add-"))
        try:
            _ws, head_sha, base_sha = make_pr_repo(tmp, json.dumps({"labels": {"skip": ["custom-skip"]}}))
            fake = FakeGH(pr_payload(head_sha, base_sha, labels=["custom-skip"]))
            with mock.patch.object(pc, "GitHub", lambda: fake):
                rc = pc.build_context(context_args(tmp))
            self.assertEqual(rc, 0)
            meta = json.loads((tmp / "context" / "meta.json").read_text())
            self.assertTrue(meta["skip"])
            self.assertIn("custom-skip", meta["skip_reason"])
            self.assertEqual(set(meta), {
                "pr_number", "title", "url", "author", "head_sha", "base_sha",
                "base_ref", "head_ref", "head_repo", "skip", "skip_reason",
            })
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_repo_config_can_remove_default_skip_labels(self):
        tmp = Path(tempfile.mkdtemp(prefix="ctx-label-remove-"))
        try:
            ws, head_sha, base_sha = make_pr_repo(tmp, json.dumps({"labels": {"skip": []}}))
            fake = FakeGH(pr_payload(head_sha, base_sha, labels=["skip-ai-review"]))
            with mock.patch.object(pc, "GitHub", lambda: fake), \
                 mock.patch.object(pc, "build_existing_review_payload", lambda *a, **k: {
                     "round": 1, "is_new_head": True, "existing_findings": []}):
                rc = pc.build_context(context_args(tmp))
            self.assertEqual(rc, 0)
            meta = json.loads((tmp / "context" / "meta.json").read_text())
            self.assertFalse(meta["skip"])
            policy = json.loads((tmp / "context" / "policy.json").read_text())
            self.assertEqual(policy["labels"]["skip"], [])
            # The content ID comes from the -U0 diff, not the context pack diff.
            u0 = git(ws, "diff", "--no-ext-diff", "--no-color", "--unified=0", base_sha, head_sha).stdout
            self.assertEqual(meta["review_content_id"], pc.review_content_id_from_diff(u0))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_malformed_repo_config_fails_closed(self):
        for bad in ("{not json", json.dumps(["not", "an", "object"])):
            with self.subTest(config=bad):
                tmp = Path(tempfile.mkdtemp(prefix="ctx-bad-config-"))
                try:
                    _ws, head_sha, base_sha = make_pr_repo(tmp, bad)
                    fake = FakeGH(pr_payload(head_sha, base_sha))
                    with mock.patch.object(pc, "GitHub", lambda: fake):
                        with self.assertRaises(pc.rp.PolicyError):
                            pc.build_context(context_args(tmp))
                finally:
                    shutil.rmtree(tmp, ignore_errors=True)

    def test_graph_disabled_policy_does_not_run_crg(self):
        tmp = Path(tempfile.mkdtemp(prefix="ctx-graph-off-"))
        try:
            ws, head_sha, base_sha = make_pr_repo(tmp, json.dumps({"graph": {"enabled": False}}))
            fake = FakeGH(pr_payload(head_sha, base_sha))
            crg_bin = str(CRG_BIN) if CRG_BIN.exists() else str(Path(sys.executable))
            self.assertTrue(Path(crg_bin).exists())
            args = context_args(tmp)
            args.crg_bin = crg_bin
            args.no_graph = False
            crg_calls = []
            real_run = pc.run

            def spy(cmd, *a, **k):
                if cmd and cmd[0] == crg_bin:
                    crg_calls.append(list(cmd))
                return real_run(cmd, *a, **k)

            with mock.patch.object(pc, "GitHub", lambda: fake), \
                 mock.patch.object(pc, "run", spy), \
                 mock.patch.object(pc, "build_existing_review_payload", lambda *a, **k: {
                     "round": 1, "is_new_head": True, "existing_findings": []}):
                rc = pc.build_context(args)
            self.assertEqual(rc, 0)
            self.assertEqual(crg_calls, [])
            meta = json.loads((tmp / "context" / "meta.json").read_text())
            self.assertEqual(meta["graph_status"], "disabled")
            self.assertIn("disabled or unavailable", (tmp / "context" / "crg-summary.md").read_text())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_stale_head_skips(self):
        tmp = Path(tempfile.mkdtemp(prefix="ctx-skip-"))
        try:
            pr = {
                "number": 42, "state": "open", "draft": False, "title": "x", "body": "", "html_url": "",
                "user": {"login": "dev"}, "labels": [],
                "head": {"sha": "a" * 40, "ref": "feature", "repo": {"full_name": "o/r", "fork": False}},
                "base": {"sha": "b" * 40, "ref": "main", "repo": {"full_name": "o/r"}},
            }
            fake = FakeGH(pr)
            out = tmp / "context"
            args = Namespace(
                repo="o/r", run_id="", pr_number=42, head_sha="z" * 40, repo_dir=str(tmp),
                worktree=str(tmp / "pr-tree"), output=str(out), crg_bin="", crg_data_dir="",
                no_graph=True, github_output="",
            )
            with mock.patch.object(pc, "GitHub", lambda: fake):
                rc = pc.build_context(args)
            self.assertEqual(rc, 0)
            meta = json.loads((out / "meta.json").read_text())
            self.assertTrue(meta["skip"])
            self.assertEqual(meta["skip_reason"], "PR head moved (zzzzzzzzzz -> aaaaaaaaaa); stale run skipped")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
