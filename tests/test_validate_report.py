import json
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import validate_report as vr  # noqa: E402


def make_meta(counted=100, total=120):
    return {
        "pr_number": 42,
        "title": "Add cache invalidation",
        "head_sha": "a" * 40,
        "base_sha": "b" * 40,
        "merge_base": "b" * 40,
        "round": 1,
        "max_rounds": 3,
        "max_changed_lines": 500,
        "changed_lines": {"counted": counted, "total": total, "limit": 500},
    }


def finding(**overrides):
    base = {
        "fingerprint": "abcdef1234567890",
        "severity": "major",
        "category": "Functional Correctness",
        "title": "Stale cache after update",
        "path": "src/cache.py",
        "line": 12,
        "side": "RIGHT",
        "why": "The cache key is not invalidated after the DB transaction commits.",
        "trigger": "Update a project then read it; stale data is returned until TTL.",
        "evidence": ["src/cache.py:10-14", "tests/test_cache.py does not cover update"],
        "suggestion": "Invalidate the key after commit and add a regression test.",
        "confidence": "high",
        "reviewer": "reviewer-muse",
        "reviewer_family": "muse",
        "verification": {"status": "confirmed", "verifiers": ["verifier-deepseek"],
                         "verifier_families": ["deepseek"], "notes": "Confirmed by reading caller"},
    }
    base.update(overrides)
    return base


def base_report(findings=None, **overrides):
    report = {
        "schema_version": "1.0",
        "pr": {"number": 42, "head_sha": "a" * 40, "base_sha": "b" * 40, "title": "Add cache invalidation"},
        "summary": {"walkthrough": "Adds cache invalidation after update.", "purpose": "Invalidate cache after update",
                    "single_purpose": True, "intent_conformance": "yes", "intent_notes": "Matches issue."},
        "blast_radius": {"level": "medium", "summary": "Touches cache and DB update path.",
                         "changed_components": ["src/cache.py"], "direct_dependents": ["update_project"],
                         "affected_flows": ["project update"], "test_coverage": "Missing regression test",
                         "sensitive_surfaces": [], "reversibility": "easy", "uncertainty": "none",
                         "can_be_lower": "no", "reduction_plan": "Already minimal"},
        "merge_risk": {"level": "moderate", "summary": "Stale data risk.", "drivers": ["cache"],
                       "needs_to_be_this_high": "no", "reasoning": "Fixing invalidation lowers risk.",
                       "lower_risk_alternative": "Invalidate inside the same transaction boundary."},
        "design_answers": {
            "pr_length": {"needed": "yes", "reason": "Single purpose", "split_plan": ""},
            "complexity": {"needed": "yes", "reason": "Minimal", "simpler_alternative": ""},
            "security_by_default": {"status": "yes", "follow_up_patch_needed": "none",
                                     "is_it_necessary": "no", "reason": "No new trust boundary."},
            "golden_rule": {"meets": "partially", "statement": "Simple fix", "biggest_gap": "Regression test",
                            "recommendation": "Add test"},
        },
        "findings": [finding()] if findings is None else findings,
        "policy": {"pr_length_exceeded": False, "max_changed_lines": 500},
        "verdict": {"status": "blocked", "blocking_count": 1, "blocking_reason": "1 major"},
        "implementer_prompt": "Fix the cache invalidation and add a test.",
    }
    report.update(overrides)
    return report


class ValidateReportTests(unittest.TestCase):
    def test_extract_json_from_fenced_output(self):
        text = "Here is my report:\n```json\n{\"findings\": [], \"summary\": {\"walkthrough\": \"ok\"}}\n```\nThanks"
        obj = vr.extract_json_object(text)
        self.assertEqual(obj["findings"], [])

    def test_valid_report_and_fallback_prompt(self):
        rep = base_report()
        del rep["implementer_prompt"]
        out = vr.validate_report(rep, make_meta())
        self.assertEqual(out["verdict"]["status"], "blocked")
        self.assertEqual(out["verdict"]["blocking_count"], 1)
        self.assertTrue(out["implementer_prompt"])
        self.assertIn("cache", out["implementer_prompt"].lower())

    def test_cross_family_violation_rejected(self):
        rep = base_report(findings=[finding(
            verification={"status": "confirmed", "verifiers": ["verifier-muse"],
                          "verifier_families": ["muse"], "notes": "self"}
        )])
        with self.assertRaises(vr.ReportValidationError):
            vr.validate_report(rep, make_meta())
        rep = base_report(findings=[finding(reviewer="lead-reviewer", reviewer_family="deepseek",
            verification={"status": "confirmed", "verifiers": ["verifier-deepseek"],
                          "verifier_families": ["deepseek"], "notes": "lead-invented"})])
        with self.assertRaises(vr.ReportValidationError):
            vr.validate_report(rep, make_meta())

    def test_trivial_and_info_findings_are_dropped(self):
        rep = base_report(findings=[
            finding(fingerprint="aaaaaaaaaaaaaaaa", severity="major"),
            finding(fingerprint="bbbbbbbbbbbbbbbb", severity="trivial"),
            finding(fingerprint="cccccccccccccccc", severity="info"),
            finding(fingerprint="dddddddddddddddd", severity="minor", title="Naming could be clearer",
                    why="x", trigger="y", evidence=["z"], suggestion="rename"),
        ])
        out = vr.validate_report(rep, make_meta())
        sevs = sorted(f["severity"] for f in out["findings"])
        self.assertEqual(sevs, ["major", "minor"])

    def test_pr_length_over_500_adds_policy_blocker(self):
        rep = base_report(findings=[])
        out = vr.validate_report(rep, make_meta(counted=612, total=700))
        self.assertTrue(out["policy"]["pr_length_exceeded"])
        self.assertEqual(out["design_answers"]["pr_length"]["needed"], "no")
        self.assertEqual(out["verdict"]["status"], "blocked")
        self.assertTrue(any(f.get("source") == "policy" for f in out["findings"]))
        self.assertTrue(out["implementer_prompt"])
        self.assertIn("500", out["implementer_prompt"])

    def test_no_blockers_passes(self):
        rep = base_report(findings=[finding(
            fingerprint="dddddddddddddddd", severity="minor", title="Naming could be clearer",
            why="x", trigger="y", evidence=["z"], suggestion="rename")],
            merge_risk={"level": "low", "summary": "Minor", "drivers": [], "needs_to_be_this_high": "no",
                        "reasoning": "Fine", "lower_risk_alternative": "Rename"})
        out = vr.validate_report(rep, make_meta())
        self.assertEqual(out["verdict"]["status"], "pass")

    def test_high_merge_risk_without_finding_creates_blocker(self):
        rep = base_report(findings=[], merge_risk={
            "level": "high", "summary": "Likely outage", "drivers": ["deploy order"],
            "needs_to_be_this_high": "no", "reasoning": "Can stage safely",
            "lower_risk_alternative": "Expand-contract migration"})
        out = vr.validate_report(rep, make_meta())
        self.assertEqual(out["verdict"]["status"], "blocked")
        self.assertTrue(any("Merge risk" in f["title"] for f in out["findings"]))

    def test_critical_requires_two_non_finder_families(self):
        rep = base_report(findings=[finding(
            fingerprint="eeeeeeeeeeeeeeee", severity="critical",
            verification={"status": "confirmed", "verifiers": ["verifier-deepseek"],
                          "verifier_families": ["deepseek"], "notes": "one verifier"},
        )])
        with self.assertRaises(vr.ReportValidationError):
            vr.validate_report(rep, make_meta())
        rep["findings"][0]["verification"] = {
            "status": "confirmed", "verifiers": ["verifier-deepseek", "verifier-subq"],
            "verifier_families": ["deepseek", "subq"], "notes": "two families",
        }
        out = vr.validate_report(rep, make_meta())
        self.assertEqual(out["verdict"]["status"], "blocked")

    def test_fingerprint_is_stable(self):
        a = vr.normalize_fingerprint(None, "src/a.py", "Maintainability", "  Unused   import ")
        b = vr.normalize_fingerprint(None, "src/a.py", "Maintainability", "unused import")
        self.assertEqual(a, b)
        self.assertEqual(len(a), 16)


if __name__ == "__main__":
    unittest.main()
