import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
SCRIPTS = KIT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import render_config as rc  # noqa: E402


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
        roster = rc.render_config(
            kit=KIT, out=self.out, pr_tree=str(self.pr_tree), context_dir=str(self.ctx),
            base_url="https://opencode.ai/inference/custom/conn_test", graph_enabled=True,
            crg_python="/venv/bin/python", crg_data_dir=str(self.tmp / "crg-data"),
        )
        self.assertEqual(set(roster["roster"].values()), {
            "opencode-go/subq-savant-1.4-free#high",
            "opencode-go/deepseek-v4.1-flash#high",
            "opencode-go/muse-ember-1.1#high",
        })
        self.assertEqual(roster["families"], {
            "orchestrator": "subq", "lead_reviewer": "deepseek", "reviewer": "muse",
            "risk_reviewer": "muse", "verifier": "deepseek", "verifier_critical": "subq",
        })
        cfg = json.loads((self.out / "opencode" / "opencode.jsonc").read_text())
        self.assertNotIn("providers", cfg)  # built-in opencode-go provider, no OpenRouter config
        self.assertIn("mcp", cfg)
        self.assertIn("crg", cfg["mcp"]["servers"])
        self.assertEqual(cfg["mcp"]["servers"]["crg"]["environment"]["CRG_DATA_DIR"],
                         str(self.tmp / "crg-data"))
        agents = sorted(p.name for p in (self.out / "opencode" / "agents").glob("*.md"))
        for expected in ["review-orchestrator.md", "reviewer-muse.md", "risk-reviewer.md",
                         "verifier-deepseek.md", "verifier-subq.md", "lead-reviewer.md"]:
            self.assertIn(expected, agents)
        self.assertEqual(len(agents), 6)
        orch = (self.out / "opencode" / "agents" / "review-orchestrator.md").read_text()
        self.assertNotIn("{{", orch)
        self.assertIn('model: "opencode-go/subq-savant-1.4-free#high"', orch)
        self.assertIn("round **2 of 3**", orch)
        for sub in ("reviewer-muse", "risk-reviewer", "verifier-deepseek", "verifier-subq", "lead-reviewer"):
            self.assertIn(f'resource: "{sub}"', orch)
        self.assertIn('action: "subagent"', orch)
        self.assertIn('action: "*"', orch)
        self.assertIn(str(self.pr_tree), orch)
        reviewer = (self.out / "opencode" / "agents" / "reviewer-muse.md").read_text()
        self.assertIn('model: "opencode-go/muse-ember-1.1#high"', reviewer)
        self.assertNotIn('resource: "reviewer-muse"', reviewer)  # no subagents for subagents
        lead = (self.out / "opencode" / "agents" / "lead-reviewer.md").read_text()
        self.assertIn('model: "opencode-go/deepseek-v4.1-flash#high"', lead)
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
        roster = rc.render_config(kit=KIT, out=self.out, pr_tree=str(self.pr_tree), context_dir=str(self.ctx),
                                  base_url="", graph_enabled=False)
        self.assertEqual(roster["roster"]["reviewer"], "opencode-go/muse-ember-1.1#high")

    def test_roster_rejects_other_models_and_requires_thinking_variant(self):
        good = {
            "orchestrator": "opencode-go/subq-savant-1.4-free#high",
            "lead_reviewer": "opencode-go/deepseek-v4.1-flash#high",
            "reviewer": "opencode-go/muse-ember-1.1#high",
            "risk_reviewer": "opencode-go/muse-ember-1.1#high",
            "verifier": "opencode-go/deepseek-v4.1-flash#high",
            "verifier_critical": "opencode-go/subq-savant-1.4-free#high",
        }
        fam = {"orchestrator": "subq", "lead_reviewer": "deepseek", "reviewer": "muse",
               "risk_reviewer": "muse", "verifier": "deepseek", "verifier_critical": "subq"}
        rc.validate_roster(good, fam)
        bad_model = dict(good, reviewer="opencode-go/claude-haiku-5-5#high")
        with self.assertRaises(ValueError):
            rc.validate_roster(bad_model, fam)
        bad_provider = dict(good, reviewer="console-openrouter/meta/muse-ember-1.1#high")
        with self.assertRaises(ValueError):
            rc.validate_roster(bad_provider, fam)
        no_variant = dict(good, reviewer="opencode-go/muse-ember-1.1")
        with self.assertRaises(ValueError):
            rc.validate_roster(no_variant, fam)
        same_verifier = dict(good, verifier="opencode-go/muse-ember-1.1#high")
        with self.assertRaises(ValueError):
            rc.validate_roster(same_verifier, fam)


if __name__ == "__main__":
    unittest.main()
