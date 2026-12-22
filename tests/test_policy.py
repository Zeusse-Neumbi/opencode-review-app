import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import review_policy as rp  # noqa: E402


class ReviewPolicyTests(unittest.TestCase):
    def test_default_roster_and_roles(self):
        pol = rp.load_default_policy()
        self.assertEqual(pol["models"]["orchestrator"], "opencode-go/deepseek-v4.1-flash#high")
        self.assertEqual(pol["models"]["lead_reviewer"], "opencode-go/muse-ember-1.1#high")
        self.assertEqual(pol["models"]["reviewer"], "opencode-go/subq-savant-1.4-free#high")
        self.assertEqual(rp.finder_families(pol), ["subq"])
        self.assertEqual(rp.verifier_families(pol), ["muse", "deepseek"])
        rp.validate_roster(rp.load_model_roster(pol), policy=pol)

    def test_layering_user_then_repo_then_profile_base(self):
        defaults = rp.load_default_policy()
        user = {"rules": {"minor_findings": {"max_per_pr": 4}},
                "limits": {"max_changed_lines": 420}}
        repo = {"rules": {"minor_findings": {"max_per_pr": 2}},
                "extra_rules": [{"id": "team-rule", "severity": "major",
                                 "category": "Functional Correctness", "guidance": "Do the team thing."}]}
        pol = rp.build_policy(defaults, user, repo, profile="quick")
        self.assertEqual(pol["limits"]["max_changed_lines"], 420)  # user survives, repo no override
        self.assertEqual(rp.minor_policy(pol)["max_per_pr"], 2)  # repo overrides profile quick (3)
        self.assertEqual(pol["extra_rules"][0]["id"], "team-rule")
        self.assertEqual(pol["_profile"], "quick")

    def test_lists_replace_and_scalars_override(self):
        defaults = rp.load_default_policy()
        pol = rp.build_policy(defaults, {"review": {"blocking_severities": ["critical"]}})
        self.assertEqual(pol["review"]["blocking_severities"], ["critical"])
        self.assertEqual(pol["review"]["allowed_severities"], ["critical", "major", "minor"])

    def test_invalid_policy_fails_closed(self):
        defaults = rp.load_default_policy()
        with self.assertRaises(rp.PolicyError):
            rp.build_policy(defaults, profile="missing-profile")
        with self.assertRaises(rp.PolicyError):
            rp.build_policy(defaults, {"limits": {"max_changed_lines": 0}})
        with self.assertRaises(rp.PolicyError):
            rp.build_policy(defaults, {"models": {"reviewer": "opencode-go/unknown#high"}})
        with self.assertRaises(rp.PolicyError):
            rp.build_policy(defaults, {"rules": {"minor_findings": {"severity": "bogus"}}})
        with self.assertRaises(rp.PolicyError):
            rp.validate_policy({"schema_version": 2})

    def test_load_layers_and_context_policy_file(self):
        with tempfile.TemporaryDirectory(prefix="policy-test-") as td:
            root = Path(td)
            user = root / "user.json"
            repo = root / "repo.json"
            user.write_text(json.dumps({"limits": {"max_changed_lines": 300}}))
            repo.write_text(json.dumps({"rules": {"minor_findings": {"max_per_pr": 1}}}))
            pol = rp.load_policy_layers(kit_root=SCRIPTS.parent, user_config=user,
                                        repo_config=repo, profile="quick")
            self.assertEqual(pol["limits"]["max_changed_lines"], 300)
            self.assertEqual(rp.minor_policy(pol)["max_per_pr"], 1)
            ctx = root / "ctx"
            ctx.mkdir()
            (ctx / "policy.json").write_text(json.dumps(pol))
            loaded = rp.policy_for_meta(ctx / "meta.json")
            self.assertEqual(loaded["limits"]["max_changed_lines"], 300)

    def test_role_constraints_are_config_driven(self):
        defaults = rp.load_default_policy()
        # Allow lead and reviewer to share a family by removing that constraint.
        constraints = dict(defaults["role_constraints"])
        constraints["require_different_family"] = [
            p for p in constraints["require_different_family"] if p != ["lead_reviewer", "reviewer"]
        ]
        pol = rp.build_policy(defaults, {
            "role_constraints": constraints,
            "models": dict(defaults["models"], lead_reviewer="opencode-go/subq-savant-1.4-free#high"),
            "families": dict(defaults["families"], lead_reviewer="subq"),
        })
        self.assertEqual(rp.role_family(pol, "lead_reviewer"), "subq")
        rp.validate_roster(rp.load_model_roster(pol), policy=pol)

    def test_empty_allowed_model_bases_is_rejected(self):
        defaults = rp.load_default_policy()
        with self.assertRaises(rp.PolicyError):
            rp.build_policy(defaults, {"allowed_model_bases": []})

    def test_model_families_must_cover_allowed_bases(self):
        defaults = rp.load_default_policy()
        # Raw policies exercise missing/empty mappings (deep merge cannot clear a map).
        for mapping in (
            {},
            {"opencode-go/subq-savant-1.4-free": "subq"},
        ):
            with self.assertRaises(rp.PolicyError, msg=str(mapping)):
                rp.validate_policy(dict(defaults, model_families=mapping))
        for mapping in (
            {"opencode-go/subq-savant-1.4-free": ""},
            {"opencode-go/subq-savant-1.4-free": 3},
        ):
            with self.assertRaises(rp.PolicyError, msg=str(mapping)):
                rp.build_policy(defaults, {"model_families": mapping})

    def test_malformed_role_constraints_are_rejected(self):
        defaults = rp.load_default_policy()
        bad_constraints = [
            {"require_same_family": [["reviewer"]]},
            {"require_same_family": [["reviewer", "reviewer"]]},
            {"require_different_family": [["reviewer", "unknown-role"]]},
            {"require_distinct_families": [["reviewer"]]},
            {"require_distinct_families": [["reviewer", "reviewer"]]},
            {"critical_verifier_roles": []},
            {"critical_verifier_roles": ["not-a-role"]},
        ]
        for constraints in bad_constraints:
            with self.assertRaises(rp.PolicyError, msg=str(constraints)):
                rp.build_policy(defaults, {"role_constraints": constraints})

    def test_invalid_gate_enums_and_types_are_rejected(self):
        defaults = rp.load_default_policy()
        bad_layers = [
            {"rules": {"merge_risk": {"blocking_levels": ["bogus"]}}},
            {"rules": {"merge_risk": {"blocking_levels": []}}},
            {"rules": {"security_by_default": {"blocking_statuses": ["maybe"]}}},
            {"rules": {"security_by_default": {"blocking_follow_up": ["maybe"]}}},
            {"rules": {"minor_findings": {"max_per_pr": -1}}},
            {"rules": {"minor_findings": {"max_per_pr": "5"}}},
            {"rules": {"minor_findings": {"allowed_confidence": []}}},
            {"rules": {"minor_findings": {"allowed_confidence": ["certain"]}}},
            {"rules": {"minor_findings": {"require_material_impact": "yes"}}},
            {"rules": {"minor_findings": {"enabled": "yes"}}},
            {"review": {"rounds": {"base_only_rebase_increments": "no"}}},
            {"review": {"rounds": {"delta_after_round": -1}}},
            {"review": {"rounds": {"count_by": "bogus"}}},
            {"review": {"verification": {"min_verifiers": {"critical": -1}}}},
            {"review": {"verification": {"min_verifiers": {"critical": 0}}}},
            {"review": {"verification": {"min_verifiers": {"bogus": 1}}}},
            {"local": {"allow_repo_scripts": "yes"}},
            {"local": {"profile": 3}},
        ]
        for layer in bad_layers:
            with self.assertRaises(rp.PolicyError, msg=str(layer)):
                rp.build_policy(defaults, layer)

    def test_schema_version_one_is_rejected(self):
        defaults = rp.load_default_policy()
        with self.assertRaises(rp.PolicyError):
            rp.validate_policy(dict(defaults, schema_version=1))
        with self.assertRaises(rp.PolicyError):
            rp.build_policy(defaults, {"schema_version": 1})

    def test_unknown_fingerprint_field_is_rejected(self):
        defaults = rp.load_default_policy()
        with self.assertRaises(rp.PolicyError):
            rp.build_policy(defaults, {"review": {"dedupe": {"fingerprint_fields": ["path", "line"]}}})

    def test_repo_profile_overrides_local_quick_profile(self):
        defaults = rp.load_default_policy()
        baseline = rp.build_policy(defaults, profile="quick")
        self.assertEqual(rp.minor_policy(baseline)["max_per_pr"], 3)
        repo = {"profiles": {"quick": {"rules": {"minor_findings": {"max_per_pr": 1}}}}}
        overridden = rp.build_policy(defaults, repo, profile="quick")
        self.assertEqual(rp.minor_policy(overridden)["max_per_pr"], 1)
        # Deep merge keeps the kit local quick value when the repo profile omits it.
        extended = rp.build_policy(
            defaults, {"profiles": {"quick": {"limits": {"max_changed_lines": 123}}}}, profile="quick"
        )
        self.assertEqual(extended["limits"]["max_changed_lines"], 123)
        self.assertEqual(rp.minor_policy(extended)["max_per_pr"], 3)

    def test_same_model_across_roles_with_fake_families_is_rejected(self):
        defaults = rp.load_default_policy()
        roster = {role: "opencode-go/subq-savant-1.4-free#high" for role in rp.ROLE_ORDER}
        with self.assertRaises(rp.PolicyError):
            rp.validate_roster(roster, families=dict(defaults["families"]), policy=defaults)

    def test_valid_custom_allowed_model_and_model_families(self):
        defaults = rp.load_default_policy()
        custom = "custom/only-model"
        roles = {role: "solo" for role in rp.ROLE_ORDER}
        pol = rp.build_policy(defaults, {
            "allowed_model_bases": [custom],
            "model_families": {custom: "solo"},
            "models": {role: f"{custom}#high" for role in rp.ROLE_ORDER},
            "families": roles,
            "role_constraints": {
                "require_same_family": [],
                "require_different_family": [],
                "require_distinct_families": [],
                "critical_verifier_roles": ["verifier"],
            },
            "review": {"verification": {"min_verifiers": {"critical": 1, "major": 1, "minor": 1}}},
        })
        rp.validate_roster(rp.load_model_roster(pol), policy=pol)

    def test_verifier_roles_follow_configured_critical_roles(self):
        defaults = rp.load_default_policy()
        self.assertEqual(rp.verifier_roles(defaults), ["verifier", "verifier_critical"])
        single = rp.build_policy(defaults, {
            "role_constraints": {"critical_verifier_roles": ["verifier"]},
            "review": {"verification": {"min_verifiers": {"critical": 1, "major": 1, "minor": 1}}},
        })
        self.assertEqual(rp.verifier_roles(single), ["verifier"])
        alt = rp.build_policy(defaults, {"role_constraints": {"critical_verifier_roles": ["verifier_critical"]}})
        self.assertEqual(rp.verifier_roles(alt), ["verifier", "verifier_critical"])

    def test_min_verifiers_must_be_feasible_for_configured_roles(self):
        defaults = rp.load_default_policy()
        with self.assertRaises(rp.PolicyError):
            rp.build_policy(defaults, {
                "role_constraints": {"critical_verifier_roles": ["verifier"]},
                "review": {"verification": {"min_verifiers": {"critical": 2}}},
            })
        pol = rp.build_policy(defaults, {
            "role_constraints": {"critical_verifier_roles": ["verifier_critical"]},
            "review": {"verification": {"min_verifiers": {"critical": 2}}},
        })
        self.assertEqual(rp.verifier_roles(pol), ["verifier", "verifier_critical"])


if __name__ == "__main__":
    unittest.main()
