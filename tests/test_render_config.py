import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

KIT = Path(__file__).resolve().parents[1]
SCRIPTS = KIT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import render_config as rc  # noqa: E402
import review_policy as rp  # noqa: E402
import validate_models as vm  # noqa: E402


class RenderConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rc-test-"))
        self.pr_tree = self.tmp / "pr-tree"
        self.ctx = self.tmp / "context"
        self.out = self.tmp / "xdg"
        self.pr_tree.mkdir()
        self.ctx.mkdir()
        (self.ctx / "meta.json").write_text(json.dumps({
            "pr_number": 7, "head_sha": "a" * 40, "base_sha": "b" * 40, "round": 2,
            "graph_status": "ok", "skip": False,
        }))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_render_all_agents_and_config(self):
        result = rc.render_config(
            kit=KIT, out=self.out, pr_tree=str(self.pr_tree), context_dir=str(self.ctx),
            base_url="https://opencode.ai/inference/custom/conn_test", graph_enabled=True,
            crg_python="/venv/bin/python", crg_data_dir=str(self.tmp / "crg-data"),
        )
        self.assertEqual(set(result["roster"].values()), {
            "opencode-go/subq-savant-1.4-free#high",
            "opencode-go/deepseek-v4.1-flash#high",
            "opencode-go/muse-ember-1.1#high",
        })
        self.assertEqual(result["families"], {
            "orchestrator": "deepseek", "lead_reviewer": "muse", "reviewer": "subq",
            "risk_reviewer": "subq", "verifier": "muse", "verifier_critical": "deepseek",
        })
        self.assertEqual(result["roster"]["orchestrator"], "opencode-go/deepseek-v4.1-flash#high")
        self.assertEqual(result["roster"]["lead_reviewer"], "opencode-go/muse-ember-1.1#high")
        self.assertEqual(result["roster"]["reviewer"], "opencode-go/subq-savant-1.4-free#high")
        cfg = json.loads((self.out / "opencode" / "opencode.jsonc").read_text())
        self.assertNotIn("providers", cfg)
        self.assertIn("mcp", cfg)
        self.assertIn("crg", cfg["mcp"]["servers"])
        self.assertEqual(cfg["mcp"]["servers"]["crg"]["environment"]["CRG_DATA_DIR"],
                         str(self.tmp / "crg-data"))
        agents = sorted(p.name for p in (self.out / "opencode" / "agents").glob("*.md"))
        for expected in ["review-orchestrator.md", "reviewer-batch.md", "risk-reviewer.md",
                         "verifier-primary.md", "verifier-critical.md", "lead-reviewer.md"]:
            self.assertIn(expected, agents)
        self.assertEqual(len(agents), 6)
        orch = (self.out / "opencode" / "agents" / "review-orchestrator.md").read_text()
        self.assertNotIn("{{", orch)
        self.assertIn('model: "opencode-go/deepseek-v4.1-flash#high"', orch)
        self.assertIn("round **2 of 3**", orch)
        self.assertIn("reviewer-batch", orch)
        for sub in ("reviewer-batch", "risk-reviewer", "verifier-primary", "verifier-critical", "lead-reviewer"):
            self.assertIn(f'resource: "{sub}"', orch)
        self.assertIn('action: "subagent"', orch)
        self.assertIn(str(self.pr_tree), orch)
        self.assertIn("Minor findings", orch)
        reviewer = (self.out / "opencode" / "agents" / "reviewer-batch.md").read_text()
        self.assertIn('model: "opencode-go/subq-savant-1.4-free#high"', reviewer)
        self.assertNotIn('resource: "reviewer-batch"', reviewer)
        lead = (self.out / "opencode" / "agents" / "lead-reviewer.md").read_text()
        self.assertIn('model: "opencode-go/muse-ember-1.1#high"', lead)
        self.assertIn(str(self.pr_tree), lead)
        self.assertTrue((self.out / "opencode" / "skills" / "code-review" / "SKILL.md").exists())
        self.assertTrue((self.out / "opencode" / "skills" / "code-review-and-quality" / "SKILL.md").exists())

    def test_graph_unavailable_disables_mcp(self):
        (self.ctx / "meta.json").write_text(json.dumps({
            "pr_number": 7, "head_sha": "a" * 40, "base_sha": "b" * 40, "round": 1,
            "graph_status": "unavailable: boom", "skip": False,
        }))
        rc.render_config(
            kit=KIT, out=self.out, pr_tree=str(self.pr_tree), context_dir=str(self.ctx),
            base_url="", graph_enabled=True,
            crg_python="/venv/bin/python", crg_data_dir=str(self.tmp / "crg-data"),
        )
        cfg = json.loads((self.out / "opencode" / "opencode.jsonc").read_text())
        self.assertNotIn("mcp", cfg)
        orch = (self.out / "opencode" / "agents" / "review-orchestrator.md").read_text()
        self.assertIn("Code graph: disabled", orch)

    def test_no_base_url_required_for_opencode_go(self):
        result = rc.render_config(kit=KIT, out=self.out, pr_tree=str(self.pr_tree), context_dir=str(self.ctx),
                                  base_url="", graph_enabled=False)
        self.assertEqual(result["roster"]["reviewer"], "opencode-go/subq-savant-1.4-free#high")

    def test_policy_drives_rules_and_minor_cap_in_rendered_prompts(self):
        policy = rp.load_default_policy()
        policy = rp.build_policy(policy, {"rules": {"minor_findings": {"max_per_pr": 2, "enabled": True}},
                                          "limits": {"max_changed_lines": 321}})
        (self.ctx / "policy.json").write_text(json.dumps(policy))
        rc.render_config(kit=KIT, out=self.out, pr_tree=str(self.pr_tree), context_dir=str(self.ctx),
                         base_url="", graph_enabled=False)
        reviewer = (self.out / "opencode" / "agents" / "reviewer-batch.md").read_text()
        self.assertIn("at most 2 Minor finding(s)", reviewer)
        self.assertIn("321", (self.out / "opencode" / "agents" / "review-orchestrator.md").read_text())

    def test_repo_override_replaces_rule_severity(self):
        policy = rp.load_default_policy()
        policy = rp.build_policy(policy, {
            "rules": {"docs_accuracy": {"enabled": False}},
            "extra_rules": [{"id": "no-secrets", "severity": "critical",
                             "category": "Security & Privacy", "guidance": "Never add secrets."}],
        })
        (self.ctx / "policy.json").write_text(json.dumps(policy))
        rc.render_config(kit=KIT, out=self.out, pr_tree=str(self.pr_tree), context_dir=str(self.ctx),
                         base_url="", graph_enabled=False)
        reviewer = (self.out / "opencode" / "agents" / "reviewer-batch.md").read_text()
        self.assertIn("no-secrets", reviewer)
        self.assertNotIn("docs_accuracy", reviewer)

    def test_roster_validation_uses_policy_models_and_families(self):
        policy = rp.load_default_policy()
        good = rp.load_model_roster(policy)
        fam = dict(policy["families"])
        rc.validate_roster(good, fam, policy)
        bad_model = dict(good, reviewer="opencode-go/claude-haiku-5-5#high")
        with self.assertRaises(ValueError):
            rc.validate_roster(bad_model, fam, policy)
        no_variant = dict(good, reviewer="opencode-go/subq-savant-1.4-free")
        with self.assertRaises(ValueError):
            rc.validate_roster(no_variant, fam, policy)
        mismatched_family = dict(fam, reviewer="muse")
        with self.assertRaises(ValueError):
            rc.validate_roster(good, mismatched_family, policy)

    def test_model_override_changes_roster_roles(self):
        policy = rp.load_default_policy()
        custom = dict(policy["models"], orchestrator="opencode-go/muse-ember-1.1#high")
        custom_families = dict(policy["families"], orchestrator="muse")
        merged = rp.build_policy(policy, {"models": custom, "families": custom_families,
                                          "role_constraints": {"require_different_family": []}})
        roster = rp.load_model_roster(merged)
        rc.validate_roster(roster, merged["families"], merged)
        self.assertEqual(roster["orchestrator"], "opencode-go/muse-ember-1.1#high")

    def test_disabled_minor_renders_zero_max_minor(self):
        policy = rp.build_policy(rp.load_default_policy(), {"rules": {"minor_findings": {"enabled": False}}})
        (self.ctx / "policy.json").write_text(json.dumps(policy))
        rc.render_config(kit=KIT, out=self.out, pr_tree=str(self.pr_tree), context_dir=str(self.ctx),
                         base_url="", graph_enabled=False)
        lead = (self.out / "opencode" / "agents" / "lead-reviewer.md").read_text()
        self.assertIn("At most 0 Minor finding(s)", lead)
        reviewer = (self.out / "opencode" / "agents" / "reviewer-batch.md").read_text()
        self.assertIn("Do not report Minor findings", reviewer)

    def test_graph_disabled_in_policy_removes_crg_permissions_and_mcp(self):
        policy = rp.build_policy(rp.load_default_policy(), {"graph": {"enabled": False}})
        (self.ctx / "policy.json").write_text(json.dumps(policy))
        rc.render_config(kit=KIT, out=self.out, pr_tree=str(self.pr_tree), context_dir=str(self.ctx),
                         base_url="", graph_enabled=True, crg_python="/venv/bin/python")
        cfg = json.loads((self.out / "opencode" / "opencode.jsonc").read_text())
        self.assertNotIn("mcp", cfg)
        orch = (self.out / "opencode" / "agents" / "review-orchestrator.md").read_text()
        self.assertIn("Code graph: disabled", orch)
        self.assertNotIn('action: "crg_*"', orch)

    def test_single_critical_verifier_routing_is_config_driven(self):
        policy = rp.build_policy(rp.load_default_policy(), {
            "role_constraints": {"critical_verifier_roles": ["verifier"]},
            "review": {"verification": {"min_verifiers": {"critical": 1, "major": 1, "minor": 1}}},
        })
        (self.ctx / "policy.json").write_text(json.dumps(policy))
        rc.render_config(kit=KIT, out=self.out, pr_tree=str(self.pr_tree), context_dir=str(self.ctx),
                         base_url="", graph_enabled=False)
        self.assertEqual(rp.verifier_roles(policy), ["verifier"])
        orch = (self.out / "opencode" / "agents" / "review-orchestrator.md").read_text()
        self.assertIn("Only `verifier-primary` is configured as a verifier", orch)
        self.assertNotIn("both `verifier-primary` and `verifier-critical`", orch)
        lead = (self.out / "opencode" / "agents" / "lead-reviewer.md").read_text()
        self.assertIn("1 configured critical verifier role(s)", lead)
        self.assertIn('"verifier_families": ["muse"]', lead)

    def test_lead_reviewer_example_is_valid_json_with_matching_families(self):
        rc.render_config(kit=KIT, out=self.out, pr_tree=str(self.pr_tree), context_dir=str(self.ctx),
                         base_url="", graph_enabled=False)
        lead = (self.out / "opencode" / "agents" / "lead-reviewer.md").read_text()
        example_text = lead.split("```json", 1)[1].split("```", 1)[0]
        example = json.loads(example_text)
        policy = rp.load_default_policy()
        verification = example["findings"][0]["verification"]
        expected = sorted({
            rp.role_family(policy, rp.AGENT_ROLE_BY_ID[vid]) for vid in verification["verifiers"]
        })
        self.assertEqual(sorted(verification["verifier_families"]), expected)
        self.assertIn('"verifier_families": ["muse"]', lead)
        # Critical guidance still surfaces every configured verifier family.
        self.assertIn('(["muse", "deepseek"])', lead)

    def test_rendered_agent_prompts_have_no_unresolved_placeholders(self):
        rc.render_config(kit=KIT, out=self.out, pr_tree=str(self.pr_tree), context_dir=str(self.ctx),
                         base_url="", graph_enabled=False)
        agents = list((self.out / "opencode" / "agents").glob("*.md"))
        self.assertEqual(len(agents), 6)
        for path in agents:
            self.assertNotIn("{{", path.read_text(), path.name)

    def test_validate_models_accepts_flat_and_wrapped_roster(self):
        policy = rp.load_default_policy()
        (self.out / "opencode").mkdir(parents=True)
        (self.out / "opencode" / "opencode.jsonc").write_text(json.dumps({"$schema": "https://opencode.ai/config.json"}))
        roster = rp.load_model_roster(policy)
        available = "\n".join(sorted({model.split("#", 1)[0] for model in roster.values()}))
        flat = self.tmp / "flat-roster.json"
        flat.write_text(json.dumps(roster))
        wrapped = self.tmp / "wrapped-roster.json"
        wrapped.write_text(json.dumps({"roster": roster, "families": policy["families"]}))
        fake_run = mock.Mock(returncode=0, stdout=available, stderr="")
        for roster_file in (flat, wrapped):
            with mock.patch.object(vm.subprocess, "run", return_value=fake_run):
                result = vm.validate_models(self.out, roster_path=str(roster_file))
            self.assertEqual(result["required"]["reviewer"], roster["reviewer"])


if __name__ == "__main__":
    unittest.main()
