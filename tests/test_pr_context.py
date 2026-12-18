import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import pr_context as pc  # noqa: E402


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
