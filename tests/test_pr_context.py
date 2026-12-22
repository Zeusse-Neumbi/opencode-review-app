import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import pr_context as pc  # noqa: E402


def u0_diff(added, start=2, index="1111111..2222222"):
    """A unified=0 diff shape: hunk header plus changed lines, no context."""
    return (
        "diff --git a/app.py b/app.py\n"
        f"index {index} 100644\n"
        "--- a/app.py\n"
        "+++ b/app.py\n"
        f"@@ -{start - 1},0 +{start} @@\n"
        f"+{added}\n"
    )


class PrContextHelperTests(unittest.TestCase):
    def test_glob_matching(self):
        rx = [pc.glob_to_regex(p) for p in [
            "**/package-lock.json", "**/node_modules/**", "**/*.min.js", "**/__generated__/**", "*.lock",
        ]]
        self.assertTrue(pc.matches_any("package-lock.json", rx))
        self.assertTrue(pc.matches_any("sub/dir/package-lock.json", rx))
        self.assertTrue(pc.matches_any("node_modules/a/b.js", rx))
        self.assertTrue(pc.matches_any("deep/node_modules/a.js", rx))
        self.assertTrue(pc.matches_any("static/app.min.js", rx))
        self.assertTrue(pc.matches_any("src/__generated__/api.ts", rx))
        self.assertTrue(pc.matches_any("yarn.lock", rx))
        self.assertFalse(pc.matches_any("src/cache.py", rx))
        self.assertFalse(pc.matches_any("docs/node_modules.md", rx))
        hidden_rx = [pc.glob_to_regex(p) for p in [".github/**", "./src/**"]]
        self.assertTrue(pc.matches_any(".github/workflows/review.yml", hidden_rx))
        self.assertFalse(pc.matches_any("github/workflows/review.yml", hidden_rx))
        self.assertTrue(pc.matches_any("src/a.py", hidden_rx))

    def test_parse_numstat_normal_and_rename(self):
        raw = (b"10\t2\tsrc/a.py\0"
               b"0\t0\t\0src/old.py\0src/new.py\0"
               b"-\t-\tassets/logo.png\0"
               b"3\t4\t\0src/old2.py\0src/new2.py\0")
        rows = pc.parse_numstat_z(raw)
        self.assertEqual(rows[0], {"path": "src/a.py", "old_path": None, "additions": 10, "deletions": 2})
        self.assertEqual(rows[1]["path"], "src/new.py")
        self.assertEqual(rows[1]["old_path"], "src/old.py")
        self.assertEqual(rows[1]["additions"], 0)
        self.assertIsNone(rows[2]["additions"])
        self.assertEqual(rows[3]["path"], "src/new2.py")
        self.assertEqual(rows[3]["deletions"], 4)

    def test_parse_name_status(self):
        raw = b"M\0a.py\0D\0b.py\0R100\0old.py\0new.py\0A\0c.py\0"
        out = pc.parse_name_status_z(raw)
        self.assertEqual(out["a.py"]["status"], "M")
        self.assertEqual(out["b.py"]["status"], "D")
        self.assertEqual(out["new.py"]["status"], "R")
        self.assertEqual(out["new.py"]["old_path"], "old.py")
        self.assertEqual(out["c.py"]["status"], "A")

    def test_classify_and_language(self):
        self.assertEqual(pc.classify_path("tests/test_a.py"), "tests")
        self.assertEqual(pc.classify_path("src/a.test.ts"), "tests")
        self.assertEqual(pc.classify_path("docs/readme.md"), "docs")
        self.assertEqual(pc.classify_path("src/auth/service.py"), "production")
        self.assertEqual(pc.language_for("src/a.ts"), "TypeScript")
        self.assertEqual(pc.language_for("Dockerfile"), "Dockerfile")

    def test_extract_issue_refs(self):
        body = "Fixes #12, closes #13 and resolves #12. See #99 for context."
        self.assertEqual(pc.extract_issue_refs(body), [12, 13])

    def test_content_id_is_stable_across_rebase_line_shifts(self):
        a = pc.review_content_id_from_diff(u0_diff("b", start=2))
        b = pc.review_content_id_from_diff(u0_diff("b", start=11, index="3333333..4444444"))
        self.assertEqual(a, b)
        c = pc.review_content_id_from_diff(u0_diff("different", start=2))
        self.assertNotEqual(a, c)

    def test_content_id_ignores_surrounding_context(self):
        # With -U0 git emits no context lines, so surrounding code changes do
        # not alter the patch text or the content ID.
        u0 = u0_diff("    invalidate(k)", start=7)
        self.assertEqual(pc.review_content_id_from_diff(u0), pc.review_content_id_from_diff(u0))
        # The function is also robust when handed a diff with context lines.
        base = (
            "diff --git a/app.py b/app.py\nindex 1111111..2222222 100644\n"
            "--- a/app.py\n+++ b/app.py\n@@ -5,3 +5,4 @@\n def get(k):\n     return CACHE.get(k)\n"
            "+    invalidate(k)\n context\n"
        )
        context_changed = base.replace(" def get(k):", " def fetch(key):").replace(" context", " other context")
        self.assertEqual(pc.review_content_id_from_diff(base), pc.review_content_id_from_diff(context_changed))

    def test_content_id_changes_for_indentation_only(self):
        a = pc.review_content_id_from_diff(u0_diff("    invalidate(k)"))
        b = pc.review_content_id_from_diff(u0_diff("        invalidate(k)"))
        self.assertNotEqual(a, b)

    def test_content_id_fallback_ignores_context_and_hunk_headers(self):
        a = (
            "diff --git a/app.py b/app.py\nindex 1111111..2222222 100644\n"
            "--- a/app.py\n+++ b/app.py\n@@ -1,3 +1,4 @@\n ctx A\n+b\n ctx B\n"
        )
        b = (
            a.replace("ctx A", "ctx X").replace("ctx B", "ctx Y")
            .replace("@@ -1,3 +1,4 @@", "@@ -20,3 +20,4 @@")
        )
        with mock.patch.object(pc.subprocess, "run", side_effect=OSError("git unavailable")):
            self.assertEqual(pc.review_content_id_from_diff(a), pc.review_content_id_from_diff(b))

    def test_summarize_crg_is_concise_and_relative(self):
        report = {
            "summary": "Analyzed 2 changed files",
            "risk_score": 0.72,
            "changed_functions": [
                {"name": "refresh", "file_path": "/tmp/pr-tree/src/cache.py", "line_start": 10, "risk_score": 0.8},
            ],
            "removed_symbols": [],
            "affected_flows": [{"name": "update", "file_count": 3, "node_count": 5, "criticality": "high"}],
            "test_gaps": [{"name": "refresh", "file": "/tmp/pr-tree/src/cache.py", "line_start": 10, "coverage": "none"}],
            "details": {"impact": {"impacted_files": 3}},
        }
        md = pc.summarize_crg(report, Path("/tmp/pr-tree"))
        self.assertIn("0.72", md)
        self.assertIn("high", md)
        self.assertIn("src/cache.py", md)
        self.assertNotIn("/tmp/pr-tree", md)
        self.assertIn("Graph limits", md)


if __name__ == "__main__":
    unittest.main()
