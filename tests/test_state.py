import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import state  # noqa: E402


class StateTests(unittest.TestCase):
    def test_state_roundtrip(self):
        st = {"version": 1, "reviewed_heads": ["a"], "rejected": True}
        body = "x\n" + state.SUMMARY_MARKER + "\n" + state.embed_state(st) + "\ny"
        self.assertIsNotNone(state.extract_state(body))
        self.assertEqual(state.extract_state(body)["reviewed_heads"], ["a"])
        self.assertTrue(state.extract_state(body)["rejected"])

    def test_compute_round(self):
        st = state.normalize_state(None)
        r, new, heads = state.compute_round(st, "sha1")
        self.assertEqual((r, new, heads), (1, True, ["sha1"]))
        r, new, heads = state.compute_round(st, "sha2")
        self.assertEqual((r, new, heads), (1, True, ["sha2"]))
        st2 = state.normalize_state({"reviewed_heads": ["sha1"]})
        r, new, heads = state.compute_round(st2, "sha1")
        self.assertEqual((r, new, heads), (1, False, ["sha1"]))
        r, new, heads = state.compute_round(st2, "sha2")
        self.assertEqual((r, new, heads), (2, True, ["sha1", "sha2"]))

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
