import json
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import review_policy as rp  # noqa: E402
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
        "reviewer": "reviewer-batch",
        "reviewer_family": "subq",
        "verification": {"status": "confirmed", "verifiers": ["verifier-primary"],
                         "verifier_families": ["muse"], "notes": "Confirmed by reading caller"},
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

    def test_finder_must_be_configured_and_verifier_ids_required(self):
        pol = rp.load_default_policy()
        legacy = base_report(findings=[finding(reviewer="reviewer-muse", reviewer_family="muse")])
        with self.assertRaises(vr.ReportValidationError):
            vr.validate_report(legacy, make_meta(), policy=pol)
        no_ids = base_report(findings=[finding(
            verification={"status": "confirmed", "verifier_families": ["muse"], "notes": "no ids"}
        )])
        with self.assertRaises(vr.ReportValidationError):
            vr.validate_report(no_ids, make_meta(), policy=pol)
        wrong_family = base_report(findings=[finding(
            verification={"status": "confirmed", "verifiers": ["verifier-primary"],
                          "verifier_families": ["subq"], "notes": "same family as finder"}
        )])
        with self.assertRaises(vr.ReportValidationError):
            vr.validate_report(wrong_family, make_meta(), policy=pol)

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

    def test_pr_length_over_limit_adds_policy_blocker_and_respects_policy_limit(self):
        rep = base_report(findings=[])
        out = vr.validate_report(rep, make_meta(counted=612, total=700))
        self.assertTrue(out["policy"]["pr_length_exceeded"])
        self.assertEqual(out["design_answers"]["pr_length"]["needed"], "no")
        self.assertEqual(out["verdict"]["status"], "blocked")
        self.assertTrue(any(f.get("source") == "policy" for f in out["findings"]))
        self.assertTrue(out["implementer_prompt"])
        self.assertIn("500", out["implementer_prompt"])

        pol = rp.build_policy(rp.load_default_policy(), {"limits": {"max_changed_lines": 700}})
        out2 = vr.validate_report(rep, make_meta(counted=612, total=700), policy=pol)
        self.assertFalse(out2["policy"]["pr_length_exceeded"])
        self.assertEqual(out2["verdict"]["status"], "pass")

        pol_off = rp.build_policy(rp.load_default_policy(),
                                  {"rules": {"changed_line_limit": {"enabled": False}}})
        out3 = vr.validate_report(rep, make_meta(counted=900, total=950), policy=pol_off)
        self.assertFalse(out3["policy"]["pr_length_exceeded"])
        self.assertEqual(out3["verdict"]["status"], "pass")

    def test_explicit_max_lines_cannot_raise_policy_cap(self):
        rep = base_report(findings=[])
        out = vr.validate_report(rep, make_meta(counted=612, total=700), max_lines=9999)
        self.assertTrue(out["policy"]["pr_length_exceeded"])
        self.assertEqual(out["policy"]["max_changed_lines"], 500)
        self.assertEqual(out["verdict"]["status"], "blocked")
        # A lower explicit cap still tightens the limit.
        out2 = vr.validate_report(rep, make_meta(counted=350, total=400), max_lines=300)
        self.assertTrue(out2["policy"]["pr_length_exceeded"])
        self.assertEqual(out2["policy"]["max_changed_lines"], 300)

    def test_line_limit_blocker_is_not_duplicated(self):
        rep = base_report(findings=[finding(title="PR exceeds the 500 changed-line hard limit")])
        out = vr.validate_report(rep, make_meta(counted=612, total=700))
        limit_findings = [f for f in out["findings"] if "changed-line" in f["title"].lower()]
        self.assertEqual(len(limit_findings), 1)
        self.assertEqual(limit_findings[0]["source"], "model")
        self.assertFalse(any(f.get("source") == "policy" and "changed-line" in f["title"].lower()
                             for f in out["findings"]))
        # The length rule still forces the design answer and reason.
        self.assertTrue(out["policy"]["pr_length_exceeded"])
        self.assertEqual(out["design_answers"]["pr_length"]["needed"], "no")
        self.assertIn("500", out["design_answers"]["pr_length"]["reason"])
        self.assertTrue(out["design_answers"]["pr_length"]["split_plan"])

        # A model finding carrying the deterministic policy fingerprint also dedupes.
        policy_title = "PR exceeds the 500 changed-line limit"
        rep2 = base_report(findings=[finding(title="Oversized PR", fingerprint=vr.policy_fingerprint(policy_title))])
        out2 = vr.validate_report(rep2, make_meta(counted=612, total=700))
        self.assertFalse(any(f.get("source") == "policy" and "changed-line" in f["title"].lower()
                             for f in out2["findings"]))

    def test_unknown_verifier_id_is_rejected(self):
        rep = base_report(findings=[finding(
            verification={"status": "confirmed", "verifiers": ["verifier-unknown"],
                          "verifier_families": ["muse"], "notes": "bogus id"},
        )])
        with self.assertRaises(vr.ReportValidationError):
            vr.validate_report(rep, make_meta())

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

    def test_critical_requires_configured_critical_verifiers(self):
        rep = base_report(findings=[finding(
            fingerprint="eeeeeeeeeeeeeeee", severity="critical",
            verification={"status": "confirmed", "verifiers": ["verifier-primary"],
                          "verifier_families": ["muse"], "notes": "one verifier"},
        )])
        with self.assertRaises(vr.ReportValidationError):
            vr.validate_report(rep, make_meta())
        rep["findings"][0]["verification"] = {
            "status": "confirmed", "verifiers": ["verifier-primary", "verifier-critical"],
            "verifier_families": ["muse", "deepseek"], "notes": "two families",
        }
        out = vr.validate_report(rep, make_meta())
        self.assertEqual(out["verdict"]["status"], "blocked")

    def test_critical_verifier_requirements_follow_policy(self):
        pol = rp.build_policy(rp.load_default_policy(), {
            "role_constraints": {"critical_verifier_roles": ["verifier"]},
            "review": {"verification": {"min_verifiers": {"critical": 1, "major": 1, "minor": 1}}},
        })
        rep = base_report(findings=[finding(
            fingerprint="eeeeeeeeeeeeeeee", severity="critical",
            verification={"status": "confirmed", "verifiers": ["verifier-primary"],
                          "verifier_families": ["muse"], "notes": "single configured verifier"},
        )])
        out = vr.validate_report(rep, make_meta(), policy=pol)
        self.assertEqual(out["verdict"]["status"], "blocked")

    def test_minor_policy_caps_and_filters(self):
        minors = [
            finding(fingerprint=f"{i:016x}", severity="minor", title=f"Minor {i}",
                    confidence="high", why="real cost", trigger="future trigger",
                    evidence=["file:1"], suggestion="fix it")
            for i in range(7)
        ]
        minors.append(finding(fingerprint="f" * 16, severity="minor", title="Low confidence",
                              confidence="low", why="real cost", trigger="future trigger",
                              evidence=["file:1"], suggestion="fix it"))
        minors.append(finding(fingerprint="e" * 16, severity="minor", title="No evidence",
                              confidence="high", why="real cost", trigger="future trigger",
                              evidence=[], suggestion="fix it"))
        rep = base_report(findings=minors, merge_risk={
            "level": "low", "summary": "low", "drivers": [], "needs_to_be_this_high": "yes",
            "reasoning": "ok", "lower_risk_alternative": ""})
        out = vr.validate_report(rep, make_meta())
        self.assertEqual(out["verdict"]["status"], "pass")
        self.assertEqual(len(out["findings"]), 5)
        self.assertEqual(out["policy"]["minor_dropped"], 4)

        pol = rp.build_policy(rp.load_default_policy(), {"rules": {"minor_findings": {"max_per_pr": 2}}})
        out2 = vr.validate_report(rep, make_meta(), policy=pol)
        self.assertEqual(len(out2["findings"]), 2)

        pol_off = rp.build_policy(rp.load_default_policy(), {"rules": {"minor_findings": {"enabled": False}}})
        out3 = vr.validate_report(rep, make_meta(), policy=pol_off)
        self.assertEqual(out3["findings"], [])

    def test_rule_overrides_merge_severity_and_security(self):
        pol = rp.build_policy(rp.load_default_policy(), {
            "rules": {
                "merge_risk": {"blocking_levels": ["moderate"]},
                "security_by_default": {"severity": "critical", "blocking_statuses": ["partial"]},
            }
        })
        rep = base_report(findings=[], merge_risk={
            "level": "moderate", "summary": "Material risk", "drivers": ["x"],
            "needs_to_be_this_high": "no", "reasoning": "y", "lower_risk_alternative": "z"},
            design_answers={
                "pr_length": {"needed": "yes", "reason": "", "split_plan": ""},
                "complexity": {"needed": "yes", "reason": "", "simpler_alternative": ""},
                "security_by_default": {"status": "partial", "follow_up_patch_needed": "recommended",
                                         "is_it_necessary": "no", "reason": "gap"},
                "golden_rule": {"meets": "partially", "statement": "", "biggest_gap": "", "recommendation": ""},
            })
        out = vr.validate_report(rep, make_meta(), policy=pol)
        self.assertEqual(out["verdict"]["status"], "blocked")
        sevs = {(f["category"], f["severity"]) for f in out["findings"] if f["source"] == "policy"}
        self.assertIn(("Simplicity & Scope", "major"), sevs)
        self.assertIn(("Security & Privacy", "critical"), sevs)

    def test_path_normalization_preserves_hidden_and_relative_paths(self):
        pol = rp.load_default_policy()
        verification = {"status": "confirmed", "verifiers": ["verifier-primary"]}
        hidden = vr.normalize_finding(
            {"severity": "major", "path": ".github/workflows/review.yml", "title": "t",
             "reviewer": "reviewer-batch", "verification": verification}, 0, policy=pol)
        self.assertEqual(hidden["path"], ".github/workflows/review.yml")
        dotted = vr.normalize_finding(
            {"severity": "major", "path": "./src/a.py", "title": "t",
             "reviewer": "reviewer-batch", "verification": verification}, 0, policy=pol)
        self.assertEqual(dotted["path"], "src/a.py")
        parent = vr.normalize_finding(
            {"severity": "major", "path": "../evil.py", "title": "t",
             "reviewer": "reviewer-batch", "verification": verification}, 0, policy=pol)
        self.assertEqual(parent["path"], "../evil.py")

    def test_dedupe_keeps_the_most_severe_duplicate(self):
        rep = base_report(findings=[
            finding(fingerprint="", severity="minor", symbol="invalidate", confidence="high",
                    title="Minor wording", why="w", trigger="t", evidence=["a"], suggestion="s"),
            finding(fingerprint="", severity="critical", symbol="invalidate",
                    title="Critical wording",
                    verification={"status": "confirmed",
                                  "verifiers": ["verifier-primary", "verifier-critical"],
                                  "verifier_families": ["muse", "deepseek"], "notes": "two"}),
        ], merge_risk={"level": "low", "summary": "low", "drivers": [], "needs_to_be_this_high": "yes",
                       "reasoning": "ok", "lower_risk_alternative": ""})
        out = vr.validate_report(rep, make_meta())
        self.assertEqual(len(out["findings"]), 1)
        self.assertEqual(out["findings"][0]["severity"], "critical")
        self.assertEqual(out["verdict"]["status"], "blocked")

    def test_fingerprint_is_stable_and_symbol_dedupes_reworded_finding(self):
        a = vr.normalize_fingerprint(None, "src/a.py", "Maintainability", "  Unused   import ")
        b = vr.normalize_fingerprint(None, "src/a.py", "Maintainability", "unused import")
        self.assertEqual(a, b)
        self.assertEqual(len(a), 16)
        a2 = vr.normalize_fingerprint(None, "src/a.py", "Functional Correctness", "Stale cache", symbol="invalidate")
        b2 = vr.normalize_fingerprint(None, "src/a.py", "Functional Correctness", "Reworded title", symbol="invalidate")
        self.assertEqual(a2, b2)
        # Different symbols stay distinct.
        c2 = vr.normalize_fingerprint(None, "src/a.py", "Functional Correctness", "Other bug", symbol="other")
        self.assertNotEqual(a2, c2)
        rep = base_report(findings=[
            finding(severity="minor", title="First wording", symbol="invalidate", confidence="high",
                    fingerprint="", why="x", trigger="y", evidence=["a"], suggestion="z"),
            finding(severity="minor", title="Second wording", symbol="invalidate", confidence="high",
                    fingerprint="", why="x", trigger="y", evidence=["b"], suggestion="z"),
        ], merge_risk={"level": "low", "summary": "low", "drivers": [], "needs_to_be_this_high": "yes",
                       "reasoning": "ok", "lower_risk_alternative": ""})
        out = vr.validate_report(rep, make_meta())
        self.assertEqual(len(out["findings"]), 1)


if __name__ == "__main__":
    unittest.main()
