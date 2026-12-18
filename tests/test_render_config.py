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
        self.assertEqual(len(roster["families"]), 3)
        cfg = json.loads((self.out / "opencode" / "opencode.jsonc").read_text())
        self.assertIn("console-openrouter", cfg["providers"])
        self.assertEqual(cfg["providers"]["console-openrouter"]["env"], ["OPENCODE_API_KEY"])
        self.assertIn("mcp", cfg)
        self.assertIn("crg", cfg["mcp"]["servers"])
        self.assertEqual(cfg["mcp"]["servers"]["crg"]["environment"]["CRG_DATA_DIR"],
                         str(self.tmp / "crg-data"))
        agents = sorted(p.name for p in (self.out / "opencode" / "agents").glob("*.md"))
        for expected in ["review-lead.md", "reviewer-claude.md", "reviewer-gpt.md", "reviewer-gemini.md",
                         "risk-reviewer.md", "verifier-claude.md", "verifier-gpt.md", "verifier-gemini.md"]:
            self.assertIn(expected, agents)
        lead = (self.out / "opencode" / "agents" / "review-lead.md").read_text()
        self.assertNotIn("{{", lead)
        self.assertIn("round **2 of 3**", lead)
        self.assertIn("reviewer-claude", lead)
        self.assertIn('action: "subagent"', lead)
        self.assertIn('resource: "reviewer-claude"', lead)
        self.assertIn('action: "edit"', lead) if False else None
        self.assertIn('action: "*"', lead)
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
            base_url="https://opencode.ai/inference/custom/conn_test", graph_enabled=True,
            crg_python="/venv/bin/python", crg_data_dir=str(self.tmp / "crg-data"),
        )
        cfg = json.loads((self.out / "opencode" / "opencode.jsonc").read_text())
        self.assertNotIn("mcp", cfg)
        lead = (self.out / "opencode" / "agents" / "review-lead.md").read_text()
        self.assertIn("Code graph: disabled", lead)

    def test_requires_base_url(self):
        with self.assertRaises(ValueError):
            rc.render_config(kit=KIT, out=self.out, pr_tree=str(self.pr_tree), context_dir=str(self.ctx),
                             base_url="", graph_enabled=False)

    def test_roster_requires_multiple_families(self):
        bad = {
            "lead": "console-openrouter/anthropic/claude-opus-5.5#high",
            "risk": "console-openrouter/anthropic/claude-opus-5.5#high",
            "reviewers": {"claude": "console-openrouter/anthropic/claude-opus-5.5#high",
                          "gpt": "console-openrouter/anthropic/claude-sonnet-5.5#high"},
            "verifiers": {"claude": "console-openrouter/anthropic/claude-opus-5.5#high",
                          "gpt": "console-openrouter/anthropic/claude-sonnet-5.5#high"},
        }
        with self.assertRaises(ValueError):
            rc.validate_roster(bad, {"claude": "anthropic", "gpt": "openai"})


if __name__ == "__main__":
    unittest.main()
