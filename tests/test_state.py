import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import state  # noqa: E402


class StateTests(unittest.TestCase):
    def test_state_roundtrip(self):
        st = {"version": 1, "reviewed_heads": ["a"], "reviewed_revisions": ["r1"], "rejected": True}
        body = "x\n" + state.SUMMARY_MARKER + "\n" + state.embed_state(st) + "\ny"
        self.assertIsNotNone(state.extract_state(body))
        self.assertEqual(state.extract_state(body)["reviewed_heads"], ["a"])
        self.assertEqual(state.extract_state(body)["reviewed_revisions"], ["r1"])
        self.assertTrue(state.extract_state(body)["rejected"])

    def test_compute_round_head_mode(self):
        st = state.normalize_state(None)
        r, new, heads, revs = state.compute_round(st, "sha1")
        self.assertEqual((r, new, heads, revs), (1, True, ["sha1"], []))
        r, new, heads, revs = state.compute_round(st, "sha2")
        self.assertEqual((r, new, heads, revs), (1, True, ["sha2"], []))
        st2 = state.normalize_state({"reviewed_heads": ["sha1"]})
        r, new, heads, revs = state.compute_round(st2, "sha1")
        self.assertEqual((r, new, heads, revs), (1, False, ["sha1"], []))
        r, new, heads, revs = state.compute_round(st2, "sha2")
        self.assertEqual((r, new, heads, revs), (2, True, ["sha1", "sha2"], []))

    def test_compute_round_content_mode_dedupes_rebase_and_rerun(self):
        st = state.normalize_state(None)
        r, new, heads, revs = state.compute_round(st, "sha1", "cid1", count_by="content")
        self.assertEqual((r, new, heads, revs), (1, True, ["sha1"], ["cid1"]))
        # Same head re-run does not increment.
        st = state.normalize_state({"reviewed_heads": heads, "reviewed_revisions": revs})
        r, new, heads, revs = state.compute_round(st, "sha1", "cid1", count_by="content")
        self.assertEqual((r, new), (1, False))
        # Base-only rebase/restack: new head SHA, same patch content -> no new round.
        r, new, heads, revs = state.compute_round(st, "sha2", "cid1", count_by="content")
        self.assertEqual((r, new), (1, False))
        self.assertEqual(heads, ["sha1", "sha2"])
        self.assertEqual(revs, ["cid1"])
        # New content increments the round.
        st = state.normalize_state({"reviewed_heads": heads, "reviewed_revisions": revs})
        r, new, heads, revs = state.compute_round(st, "sha3", "cid2", count_by="content")
        self.assertEqual((r, new), (2, True))
        self.assertEqual(revs, ["cid1", "cid2"])

    def test_content_mode_rounds_never_regress(self):
        st = state.normalize_state({
            "reviewed_heads": ["h1", "h2", "h3"],
            "reviewed_revisions": ["c1", "c2", "c3"],
            "last_round": 3,
        })
        # Force-push back to the first content keeps round 3, not round 1.
        r, new, heads, revs = state.compute_round(st, "h1", "c1", count_by="content")
        self.assertEqual((r, new), (3, False))
        self.assertEqual(revs, ["c1", "c2", "c3"])
        # Same-head rerun keeps the current round.
        r, new, _, _ = state.compute_round(st, "h3", "c3", count_by="content")
        self.assertEqual((r, new), (3, False))
        # A base-only rebase/new head with already-seen content does not increment.
        st2 = state.normalize_state({
            "reviewed_heads": ["h1", "h2"],
            "reviewed_revisions": ["c1", "c2"],
            "last_round": 2,
        })
        r, new, heads, revs = state.compute_round(st2, "h2-rebased", "c2", count_by="content")
        self.assertEqual((r, new), (2, False))
        self.assertEqual(heads, ["h1", "h2", "h2-rebased"])
        self.assertEqual(revs, ["c1", "c2"])

    def test_base_only_rebase_increments_when_policy_enables_it(self):
        st = state.normalize_state({"reviewed_heads": ["sha1"], "reviewed_revisions": ["cid1"]})
        r, new, heads, revs = state.compute_round(
            st, "sha2", "cid1", count_by="content", base_only_rebase_increments=True,
        )
        self.assertEqual((r, new), (2, True))
        self.assertEqual(heads, ["sha1", "sha2"])
        self.assertEqual(revs, ["cid1", "sha2:cid1"])
        # Re-running the same rebased head keeps its incremented round.
        st = state.normalize_state({"reviewed_heads": heads, "reviewed_revisions": revs})
        r, new, heads, revs = state.compute_round(
            st, "sha2", "cid1", count_by="content", base_only_rebase_increments=True,
        )
        self.assertEqual((r, new), (2, False))
        self.assertEqual(revs, ["cid1", "sha2:cid1"])

    def test_content_mode_migrates_legacy_heads(self):
        st = state.normalize_state({"reviewed_heads": ["old1", "old2"], "reviewed_revisions": []})
        r, new, heads, revs = state.compute_round(st, "old2", "cid", count_by="content")
        self.assertEqual(r, 2)
        self.assertFalse(new)
        self.assertEqual(revs, ["old1", "cid"])

    def test_fingerprint_and_review_marker(self):
        body = "hello\n" + state.fingerprint_marker("abc123") + "\nbye"
        self.assertEqual(state.extract_fingerprint(body), "abc123")
        m = state.review_marker("deadbeef", "REQUEST_CHANGES", 3, "blocked")
        parsed = state.extract_review_marker("body\n" + m)
        self.assertEqual(parsed["head"], "deadbeef")
        self.assertEqual(parsed["event"], "REQUEST_CHANGES")
        self.assertEqual(parsed["round"], 3)


if __name__ == "__main__":
    unittest.main()
