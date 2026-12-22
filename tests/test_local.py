import contextlib
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

KIT = Path(__file__).resolve().parents[1]
SCRIPTS = KIT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import install_local  # noqa: E402
import local_review  # noqa: E402
import review_policy as rp  # noqa: E402


def git(cwd, *args):
    env = dict(os.environ)
    env.update({"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@t", "GIT_TERMINAL_PROMPT": "0"})
    return subprocess.run(["git", *args], cwd=str(cwd), check=True, text=True,
                          capture_output=True, env=env)


class LocalReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="local-review-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "src").mkdir()
        (self.repo / "src" / "app.py").write_text("a = 1\nb = 2\n")
        (self.repo / ".opencode" / "review").mkdir(parents=True)
        (self.repo / ".opencode" / "review" / "instructions.md").write_text(
            "Repo rule: keep changes focused.\n")
        (self.repo / ".opencode" / "review" / "config.json").write_text(json.dumps({
            "limits": {"max_changed_lines": 3},
            "rules": {"minor_findings": {"max_per_pr": 2}},
            "instruction_files": [".opencode/review/instructions.md"],
        }))
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "base")
        git(self.repo, "checkout", "-qb", "feature")
        (self.repo / "src" / "app.py").write_text("a = 1\nb = 20\nc = 3\nd = 4\ne = 5\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "feature change")
        self.ctx = self.tmp / "context"
        self.missing_user = self.tmp / "missing-user.json"

    def build(self, **kwargs):
        params = {"base": "main", "context_root": str(self.ctx),
                  "user_config": str(self.missing_user)}
        params.update(kwargs)
        return local_review.build_context(str(self.repo), **params)

    # --- policy layering and instructions ---------------------------------
    def test_prepare_context_and_policy_layers(self):
        user_cfg = self.tmp / "user.json"
        user_cfg.write_text(json.dumps({"rules": {"minor_findings": {"max_per_pr": 1}}}))
        before_status = git(self.repo, "status", "--porcelain").stdout
        result = self.build(user_config=str(user_cfg))
        self.assertEqual(git(self.repo, "status", "--porcelain").stdout, before_status)
        ctx = Path(result["context_dir"])
        for name in ("preflight.md", "meta.json", "policy.json", "diff.patch", "diffstat.txt",
                     "review-instructions.md"):
            self.assertTrue((ctx / name).exists(), name)
        meta = json.loads((ctx / "meta.json").read_text())
        policy = json.loads((ctx / "policy.json").read_text())
        self.assertEqual(meta["changed_lines"]["counted"], 5)
        self.assertEqual(meta["changed_lines"]["counted_source"], "generic_numstat")
        self.assertFalse(meta["limit_check_skipped"])
        self.assertTrue(meta["snapshot_includes_untracked"])
        self.assertTrue(meta["deterministic_blockers"])
        self.assertEqual(meta["untracked_files"], [])
        self.assertEqual(policy["rules"]["minor_findings"]["max_per_pr"], 2)  # repo overrides user
        self.assertEqual(policy["local"]["profile"], "quick")
        self.assertIn("Repo rule: keep changes focused",
                      (ctx / "review-instructions.md").read_text())
        preflight = (ctx / "preflight.md").read_text()
        self.assertIn("BLOCKED", preflight)
        self.assertIn("at most 2 Minor finding(s)", preflight)
        self.assertIn("5 / 3", preflight)

    def test_repo_instruction_files_legacy_key_is_honored(self):
        custom = self.repo / ".opencode" / "review" / "custom-instructions.md"
        custom.write_text("Custom repo rule: never log secrets.\n")
        cfg_path = self.repo / ".opencode" / "review" / "config.json"
        cfg = json.loads(cfg_path.read_text())
        cfg["instruction_files"] = [".opencode/review/custom-instructions.md"]
        cfg_path.write_text(json.dumps(cfg))
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "custom instructions")
        result = self.build()
        rendered = (Path(result["context_dir"]) / "review-instructions.md").read_text()
        self.assertIn("Custom repo rule: never log secrets.", rendered)
        self.assertNotIn("Repo rule: keep changes focused.", rendered)

    def test_repo_instruction_policy_keys_and_merge_risk(self):
        custom = self.repo / ".opencode" / "review" / "policy-instructions.md"
        custom.write_text("Policy rule: validate untrusted input.\n")
        cfg_path = self.repo / ".opencode" / "review" / "config.json"
        cfg = json.loads(cfg_path.read_text())
        cfg.pop("instruction_files", None)
        cfg["instructions"] = {
            "files": [".opencode/review/policy-instructions.md"],
            "merge_risk": "Merge risk note from policy.",
        }
        cfg_path.write_text(json.dumps(cfg))
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "policy instructions")
        rendered = (Path(self.build()["context_dir"]) / "review-instructions.md").read_text()
        self.assertIn("Policy rule: validate untrusted input.", rendered)
        self.assertIn("Merge risk note from policy.", rendered)

        cfg = json.loads(cfg_path.read_text())
        del cfg["instructions"]["merge_risk"]
        cfg["merge_risk_instructions"] = "Legacy merge risk note."
        cfg_path.write_text(json.dumps(cfg))
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "legacy merge risk")
        rendered = (Path(self.build()["context_dir"]) / "review-instructions.md").read_text()
        self.assertIn("Legacy merge risk note.", rendered)

    # --- snapshot / diff inclusion ---------------------------------------
    def test_untracked_files_are_included_in_diff_and_count(self):
        (self.repo / "src" / "new.py").write_text("x = 1\ny = 2\nz = 3\n")
        before_status = git(self.repo, "status", "--porcelain").stdout
        result = self.build()
        meta = result["meta"]
        self.assertTrue(meta["working_tree_included"])
        self.assertIn("src/new.py", meta["untracked_files"])
        self.assertIn("src/new.py", meta["counted_files"])
        self.assertEqual(meta["changed_lines"]["counted"], 8)  # 5 committed + 3 untracked
        diff = (Path(result["context_dir"]) / "diff.patch").read_text()
        self.assertIn("src/new.py", diff)
        self.assertIn("z = 3", diff)
        self.assertFalse(any("not included" in w for w in meta["warnings"]))
        after_status = git(self.repo, "status", "--porcelain").stdout
        self.assertEqual(after_status, before_status)
        self.assertIn("?? src/new.py", after_status)

    def test_untracked_only_change_is_counted(self):
        (self.repo / "src" / "only.py").write_text("one\ntwo\nthree\nfour\n")
        before_status = git(self.repo, "status", "--porcelain").stdout
        result = self.build(base="HEAD")
        meta = result["meta"]
        self.assertEqual(meta["changed_lines"]["counted"], 4)
        self.assertEqual([f["path"] for f in meta["files"]], ["src/only.py"])
        self.assertIn("src/only.py", (Path(result["context_dir"]) / "diff.patch").read_text())
        self.assertEqual(git(self.repo, "status", "--porcelain").stdout, before_status)

    def test_staged_and_unstaged_tracked_changes_included(self):
        app = self.repo / "src" / "app.py"
        app.write_text("a = 1\nb = 20\nc = 3\nd = 4\ne = 5\nstaged = 6\n")
        git(self.repo, "add", "src/app.py")
        app.write_text(app.read_text() + "unstaged = 7\n")
        before_status = git(self.repo, "status", "--porcelain").stdout
        result = self.build()
        diff = (Path(result["context_dir"]) / "diff.patch").read_text()
        self.assertIn("staged = 6", diff)
        self.assertIn("unstaged = 7", diff)
        self.assertEqual(result["meta"]["changed_lines"]["counted"], 7)
        self.assertEqual(git(self.repo, "status", "--porcelain").stdout, before_status)

    def test_subdirectory_invocation_uses_repo_root(self):
        result = local_review.build_context(
            str(self.repo / "src"), base="main", context_root=str(self.ctx),
            user_config=str(self.missing_user),
        )
        self.assertEqual(result["meta"]["repo"], str(self.repo.resolve()))
        policy = json.loads((Path(result["context_dir"]) / "policy.json").read_text())
        self.assertEqual(policy["rules"]["minor_findings"]["max_per_pr"], 2)

    # --- base resolution --------------------------------------------------
    def test_explicit_invalid_base_raises(self):
        with self.assertRaises(local_review.PreflightError):
            self.build(base="does-not-exist")
        user_cfg = self.tmp / "bad-base.json"
        user_cfg.write_text(json.dumps({"local": {"base_ref": "also-missing"}}))
        with self.assertRaises(local_review.PreflightError):
            self.build(base=None, user_config=str(user_cfg))

    def test_auto_detects_base_when_not_explicit(self):
        result = self.build(base=None)
        self.assertEqual(result["meta"]["base_ref"], "main")

    # --- repository size policy opt-in -----------------------------------
    def _make_size_repo(self):
        marker = self.tmp / "size-policy-ran"
        repo = self.tmp / "repo-size"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        (repo / "scripts").mkdir()
        (repo / "scripts" / "check_pr_size.sh").write_text(
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            f"echo ran > {shlex.quote(str(marker))}\n"
            "echo \"check_pr_size: total changed code LOC = 2 (limit 500)\"\n"
        )
        (repo / ".opencode" / "review").mkdir(parents=True)
        (repo / ".opencode" / "review" / "config.json").write_text(json.dumps({
            "size_policy": {"type": "repo_script", "path": "scripts/check_pr_size.sh"},
            "limits": {"max_changed_lines": 10},
            "local": {"allow_repo_scripts": True},  # must never enable execution
        }))
        (repo / "app.py").write_text("a = 1\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "base")
        git(repo, "checkout", "-qb", "feature")
        (repo / "app.py").write_text("a = 1\nb = 2\nc = 3\nd = 4\ne = 5\n")
        (repo / "notes.md").write_text("line\n" * 20)
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "feature")
        return repo, marker

    def _size_build(self, repo, marker, *, user_config=None, allow_repo_scripts=False):
        if marker.exists():
            marker.unlink()
        return local_review.build_context(
            str(repo), base="main", context_root=str(self.tmp / "ctx-size"),
            user_config=str(user_config or self.missing_user),
            allow_repo_scripts=allow_repo_scripts,
        )

    def test_repo_size_script_is_skipped_by_default(self):
        repo, marker = self._make_size_repo()
        result = self._size_build(repo, marker)
        meta = result["meta"]
        self.assertFalse(marker.exists())
        self.assertTrue(meta["limit_check_skipped"])
        self.assertTrue(meta["size_policy"]["skipped"])
        self.assertEqual(meta["changed_lines"]["counted_source"], "generic_numstat_repo_script_skipped")
        self.assertGreater(meta["changed_lines"]["counted"], meta["max_changed_lines"])
        self.assertFalse(any("Changed-line limit" in b for b in meta["deterministic_blockers"]))
        self.assertTrue(any("NOT executed" in w or "not executed" in w for w in meta["warnings"]))
        preflight = (Path(result["context_dir"]) / "preflight.md").read_text()
        self.assertIn("SKIPPED", preflight)
        self.assertIn("NOT authoritative", preflight)

    def test_repo_size_script_runs_only_with_explicit_opt_in(self):
        repo, marker = self._make_size_repo()
        # CLI flag.
        meta = self._size_build(repo, marker, allow_repo_scripts=True)["meta"]
        self.assertTrue(marker.exists())
        self.assertTrue(meta["size_policy"]["ok"])
        self.assertFalse(meta["limit_check_skipped"])
        self.assertTrue(str(meta["changed_lines"]["counted_source"]).startswith("repo_script:"))
        self.assertEqual(meta["changed_lines"]["counted"], 2)
        # User config opt-in.
        user_cfg = self.tmp / "user-allow.json"
        user_cfg.write_text(json.dumps({"local": {"allow_repo_scripts": True}}))
        meta = self._size_build(repo, marker, user_config=user_cfg)["meta"]
        self.assertTrue(marker.exists())
        self.assertTrue(meta["size_policy"]["ok"])
        # Repo config cannot opt in (raw user config is missing).
        meta = self._size_build(repo, marker)["meta"]
        self.assertFalse(marker.exists())
        self.assertTrue(meta["limit_check_skipped"])
        # Environment opt-in.
        with mock.patch.dict(os.environ, {"OPENCODE_REVIEW_ALLOW_REPO_SCRIPTS": "1"}):
            meta = self._size_build(repo, marker)["meta"]
        self.assertTrue(marker.exists())
        self.assertTrue(meta["size_policy"]["ok"])

    # --- XDG paths -------------------------------------------------------
    def test_xdg_paths_and_context_root_resolution(self):
        xdg_cfg = self.tmp / "xdg-config"
        xdg_data = self.tmp / "xdg-data"
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(xdg_cfg),
                                         "XDG_DATA_HOME": str(xdg_data)}, clear=False):
            os.environ.pop("OPENCODE_REVIEW_CONTEXT_ROOT", None)
            self.assertEqual(local_review.default_user_config_path(),
                             xdg_cfg / "opencode" / "review" / "config.json")
            expected_ctx = xdg_data / "opencode-review" / "context"
            self.assertEqual(local_review.default_context_root(), expected_ctx)
            self.assertEqual(local_review.resolve_context_root(""), expected_ctx)
            self.assertEqual(
                local_review.resolve_context_root("~/.local/share/opencode-review/context"),
                expected_ctx,
            )
            result = self.build(base="main", context_root=None)
            self.assertEqual(Path(result["context_dir"]).parent, expected_ctx)
            override = self.tmp / "env-context"
            with mock.patch.dict(os.environ, {"OPENCODE_REVIEW_CONTEXT_ROOT": str(override)}):
                result = self.build(base="main", context_root=None)
            self.assertEqual(Path(result["context_dir"]).parent, override)

    def test_user_config_invalid_json_fails_closed_and_never_opts_in(self):
        bad = self.tmp / "bad-user.json"
        bad.write_text("{not json")
        self.assertFalse(local_review.user_config_allows_repo_scripts(bad))
        with self.assertRaises(rp.PolicyError):
            self.build(user_config=str(bad))

    # --- installer / uninstaller ----------------------------------------
    def test_install_and_uninstall_are_safe_and_idempotent(self):
        data_dir = self.tmp / "data"
        config_dir = self.tmp / "config"
        result = install_local.install(KIT, data_dir, config_dir)
        command = Path(result["command"])
        agent = Path(result["agent"])
        self.assertTrue(command.exists())
        self.assertTrue(agent.exists())
        self.assertTrue((data_dir / "kit" / install_local.KIT_OWNED_MARKER).exists())
        self.assertTrue((data_dir / install_local.DATA_OWNED_MARKER).exists())
        self.assertIn("opencode-review-local:installed", command.read_text())
        self.assertIn("local-review", command.read_text())
        agent_text = agent.read_text()
        self.assertIn("opencode-go/subq-savant-1.4-free#high", agent_text)
        self.assertIn('action: "read"', agent_text)
        self.assertIn('action: "external_directory"', agent_text)
        self.assertIn('action: "external_directory"\n    resource: "*"\n    effect: deny', agent_text)
        self.assertNotIn('action: "shell"', agent_text)
        user_cfg = Path(result["user_config"])
        self.assertTrue(user_cfg.exists())
        # User edits are preserved on reinstall.
        user_cfg.write_text('{"local": {"profile": "quick", "note": "mine"}, "rules": {}}\n')
        install_local.install(KIT, data_dir, config_dir)
        self.assertIn('"note": "mine"', user_cfg.read_text())
        self.assertTrue((data_dir / "kit" / "scripts" / "local_review.py").exists())
        # Uninstall removes only installed files, preserving user policy.
        stats = git(self.repo, "status", "--porcelain").stdout
        out = install_local.uninstall(data_dir, config_dir)
        self.assertFalse(command.exists())
        self.assertFalse(agent.exists())
        self.assertFalse(data_dir.exists())
        self.assertTrue(user_cfg.exists())
        self.assertEqual(git(self.repo, "status", "--porcelain").stdout, stats)
        self.assertTrue(out["removed"])

    def test_uninstall_preserves_context_and_unrelated_files(self):
        data_dir = self.tmp / "data"
        config_dir = self.tmp / "config"
        install_local.install(KIT, data_dir, config_dir)
        (data_dir / "context").mkdir()
        (data_dir / "context" / "pack.json").write_text("{}")
        (data_dir / "unrelated.txt").write_text("keep me")
        install_local.uninstall(data_dir, config_dir)
        self.assertFalse((data_dir / "kit").exists())
        self.assertFalse((data_dir / "VERSION").exists())
        self.assertFalse((data_dir / install_local.DATA_OWNED_MARKER).exists())
        self.assertEqual((data_dir / "context" / "pack.json").read_text(), "{}")
        self.assertEqual((data_dir / "unrelated.txt").read_text(), "keep me")
        self.assertTrue(data_dir.exists())

    def test_uninstall_refuses_non_kit_kit_dir(self):
        data_dir = self.tmp / "data"
        config_dir = self.tmp / "config"
        (data_dir / "kit").mkdir(parents=True)
        (data_dir / "kit" / "custom.txt").write_text("mine")
        with self.assertRaises(RuntimeError):
            install_local.uninstall(data_dir, config_dir)
        self.assertEqual((data_dir / "kit" / "custom.txt").read_text(), "mine")
        install_local.uninstall(data_dir, config_dir, force=True)
        self.assertFalse(data_dir.exists())

    def test_purge_requires_kit_ownership(self):
        data_dir = self.tmp / "data"
        config_dir = self.tmp / "config"
        install_local.install(KIT, data_dir, config_dir)
        (data_dir / "context").mkdir()
        (data_dir / "context" / "keep.json").write_text("{}")
        install_local.uninstall(data_dir, config_dir, purge=True)
        self.assertFalse(data_dir.exists())
        # A non-kit data dir is never purged, even with --force.
        (data_dir / "kit").mkdir(parents=True)
        (data_dir / "kit" / "custom.txt").write_text("mine")
        with self.assertRaises(RuntimeError):
            install_local.uninstall(data_dir, config_dir, purge=True, force=True)
        self.assertTrue((data_dir / "kit" / "custom.txt").exists())

    def test_install_refuses_non_kit_kit_dir_without_force(self):
        data_dir = self.tmp / "data"
        config_dir = self.tmp / "config"
        (data_dir / "kit").mkdir(parents=True)
        (data_dir / "kit" / "custom.txt").write_text("mine")
        with self.assertRaises(RuntimeError):
            install_local.install(KIT, data_dir, config_dir)
        self.assertEqual((data_dir / "kit" / "custom.txt").read_text(), "mine")
        install_local.install(KIT, data_dir, config_dir, force=True)
        self.assertFalse((data_dir / "kit" / "custom.txt").exists())
        self.assertTrue((data_dir / "kit" / install_local.KIT_OWNED_MARKER).exists())

    def test_install_refuses_non_kit_file_without_force(self):
        data_dir = self.tmp / "data"
        config_dir = self.tmp / "config"
        agent = config_dir / "agents" / "local-review.md"
        agent.parent.mkdir(parents=True)
        agent.write_text("custom user agent\n")
        with self.assertRaises(RuntimeError):
            install_local.install(KIT, data_dir, config_dir)
        self.assertEqual(agent.read_text(), "custom user agent\n")

    def test_install_uses_profile_context_root(self):
        data_dir = self.tmp / "data"
        config_dir = self.tmp / "config"
        override = self.tmp / "custom-context"
        user_cfg = config_dir / "review" / "config.json"
        user_cfg.parent.mkdir(parents=True)
        user_cfg.write_text(json.dumps({
            "local": {"profiles": {"quick": {"local": {"context_root": str(override)}}}},
        }))
        result = install_local.install(KIT, data_dir, config_dir)
        self.assertEqual(result["context_root"], str(override))
        self.assertIn(str(override), Path(result["agent"]).read_text())

    def test_install_empty_context_root_uses_xdg_default(self):
        data_dir = self.tmp / "data"
        config_dir = self.tmp / "config"
        user_cfg = config_dir / "review" / "config.json"
        user_cfg.parent.mkdir(parents=True)
        user_cfg.write_text(json.dumps({"local": {"context_root": ""}}))
        xdg_data = self.tmp / "xdg-data"
        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(xdg_data)}, clear=False):
            result = install_local.install(KIT, data_dir, config_dir)
        expected = xdg_data / "opencode-review" / "context"
        self.assertEqual(result["context_root"], str(expected))
        self.assertIn(str(expected), Path(result["agent"]).read_text())

    def test_cli_defaults_use_xdg_dirs(self):
        xdg_cfg = self.tmp / "xdg-config"
        xdg_data = self.tmp / "xdg-data"
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(xdg_cfg),
                                         "XDG_DATA_HOME": str(xdg_data)}, clear=False):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(install_local.main([]), 0)
            self.assertTrue((xdg_data / "opencode-review" / "kit").exists())
            self.assertTrue((xdg_cfg / "opencode" / "commands" / "pre-review.md").exists())
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(install_local.main(["--uninstall"]), 0)
            self.assertFalse((xdg_data / "opencode-review").exists())


if __name__ == "__main__":
    unittest.main()
