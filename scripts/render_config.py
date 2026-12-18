#!/usr/bin/env python3
"""Render the trusted OpenCode config, agents, and skills for a review run.

Model policy (strict, via the built-in OpenCode Go provider — no OpenRouter): only these
three models, all on the high thinking variant:
  - orchestration / agentic delegation : opencode-go/subq-savant-1.4-free#high
  - lead reviewer + verification       : opencode-go/deepseek-v4.1-flash#high (DeepSeek V4.1 Flash 1214)
  - other review agents                : opencode-go/muse-ember-1.1#high
    (critical second verifier uses the SubQ model)
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROLE_ENV_MAP = {
    "orchestrator": "REVIEW_MODEL_ORCHESTRATOR",
    "lead_reviewer": "REVIEW_MODEL_LEAD_REVIEWER",
    "reviewer": "REVIEW_MODEL_REVIEWER",
    "risk_reviewer": "REVIEW_MODEL_RISK_REVIEWER",
    "verifier": "REVIEW_MODEL_VERIFIER",
    "verifier_critical": "REVIEW_MODEL_VERIFIER_CRITICAL",
}
ROLE_ORDER = ("orchestrator", "lead_reviewer", "reviewer", "risk_reviewer", "verifier", "verifier_critical")
ALLOWED_MODEL_BASES = {
    "opencode-go/subq-savant-1.4-free",
    "opencode-go/deepseek-v4.1-flash",
    "opencode-go/muse-ember-1.1",
}


def yaml_scalar(value: str) -> str:
    return json.dumps(str(value), ensure_ascii=True)


def render_frontmatter(description: str, mode: str, model: str, permissions: List[Dict[str, str]]) -> str:
    lines = ["---", f"description: {yaml_scalar(description)}", f"mode: {mode}", f"model: {yaml_scalar(model)}"]
    lines.append("permissions:")
    for rule in permissions:
        lines.append(f"  - action: {yaml_scalar(rule['action'])}")
        lines.append(f"    resource: {yaml_scalar(rule['resource'])}")
        lines.append(f"    effect: {yaml_scalar(rule['effect'])}")
    lines.append("---")
    return "\n".join(lines) + "\n"


def base_permissions(pr_tree: str, context_dir: str, subagents: Optional[List[str]] = None,
                     graph_enabled: bool = True) -> List[Dict[str, str]]:
    rules: List[Dict[str, str]] = [
        {"action": "*", "resource": "*", "effect": "deny"},
        {"action": "read", "resource": "*", "effect": "allow"},
        {"action": "glob", "resource": "*", "effect": "allow"},
        {"action": "grep", "resource": "*", "effect": "allow"},
        {"action": "read", "resource": "*.env", "effect": "deny"},
        {"action": "read", "resource": ".env", "effect": "deny"},
        {"action": "read", "resource": ".env.*", "effect": "deny"},
        {"action": "read", "resource": "*.env.*", "effect": "deny"},
        {"action": "read", "resource": "*.env.example", "effect": "allow"},
        {"action": "read", "resource": "*.env.sample", "effect": "allow"},
        {"action": "external_directory", "resource": "*", "effect": "deny"},
        {"action": "external_directory", "resource": pr_tree, "effect": "allow"},
        {"action": "external_directory", "resource": pr_tree.rstrip("/") + "/*", "effect": "allow"},
        {"action": "external_directory", "resource": context_dir, "effect": "allow"},
        {"action": "external_directory", "resource": context_dir.rstrip("/") + "/*", "effect": "allow"},
        {"action": "skill", "resource": "*", "effect": "allow"},
    ]
    if graph_enabled:
        rules.append({"action": "crg_*", "resource": "*", "effect": "allow"})
    rules.append({"action": "subagent", "resource": "*", "effect": "deny"})
    for agent_id in subagents or []:
        rules.append({"action": "subagent", "resource": agent_id, "effect": "allow"})
    return rules


def substitute(template: str, values: Dict[str, Any]) -> str:
    out = template
    for key, val in values.items():
        out = out.replace("{{" + key + "}}", str(val))
    return out


def infer_family(model: str, key: str = "", families: Optional[Dict[str, str]] = None) -> str:
    """Infer a model family from the model id; fall back to configured key map."""
    m = (model or "").lower()
    if "claude" in m or "anthropic" in m:
        return "anthropic"
    if "gpt" in m or "/o3" in m or "/o4" in m or "openai/" in m:
        return "openai"
    if "gemini" in m or "google/" in m:
        return "google"
    if "deepseek" in m:
        return "deepseek"
    if "muse-ember" in m or "muse/" in m:
        return "muse"
    if "subq" in m or "savant" in m:
        return "subq"
    if families and key in families:
        return families[key]
    return key or "unknown"


def load_model_roster(defaults: Dict[str, Any], overrides: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    models = defaults["models"]
    roster: Dict[str, str] = {}
    for role in ROLE_ORDER:
        if role not in models:
            raise ValueError(f"defaults are missing model role '{role}'")
        roster[role] = os.environ.get(ROLE_ENV_MAP[role]) or models[role]
    if overrides:
        for role in ROLE_ORDER:
            if overrides.get(role):
                roster[role] = overrides[role]
    return roster


def validate_roster(roster: Dict[str, str], families: Dict[str, str]) -> None:
    for role in ROLE_ORDER:
        if not roster.get(role):
            raise ValueError(f"missing model for {role}")
    bases = {sel.split("#", 1)[0] for sel in roster.values()}
    if bases != ALLOWED_MODEL_BASES:
        raise ValueError(
            "only the three approved models may be used (SubQ Savant 1.4 Free, DeepSeek V4.1 Flash 1214, "
            f"Muse Ember 1.1); got {sorted(bases)}"
        )
    for role, sel in roster.items():
        if "#" not in sel:
            raise ValueError(f"model for {role} must select the thinking variant (e.g. #high); got {sel!r}")
    fam = {role: infer_family(roster[role], role, families) for role in ROLE_ORDER}
    finder = fam["reviewer"]
    if fam["risk_reviewer"] != finder:
        raise ValueError(
            f"risk reviewer must use the same family as batch reviewers ({finder}); got {fam['risk_reviewer']}"
        )
    if fam["orchestrator"] == finder:
        raise ValueError("orchestrator must use a different family from the batch/risk reviewers")
    if fam["lead_reviewer"] == finder:
        raise ValueError("lead reviewer must use a different family from the batch/risk reviewers")
    if fam["verifier"] == finder:
        raise ValueError("verifier must use a different family from the reviewer that proposed findings")
    if fam["verifier_critical"] == finder:
        raise ValueError("critical verifier must use a different family from the reviewer that proposed findings")
    if fam["verifier"] == fam["verifier_critical"]:
        raise ValueError("critical verifier must use a third, distinct family from the regular verifier")
    if len({fam["verifier"], fam["verifier_critical"], finder}) < 3:
        raise ValueError(
            f"reviewer/verifier/critical-verifier roles must span three distinct families; got {sorted(set(fam.values()))}"
        )


def render_config(kit: Path, out: Path, pr_tree: str, context_dir: str, base_url: str,
                  graph_enabled: bool = True, crg_python: Optional[str] = None,
                  crg_data_dir: Optional[str] = None, crg_tools: Optional[List[str]] = None,
                  models_override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    defaults = json.loads((kit / "config" / "review.defaults.json").read_text(encoding="utf-8"))
    families = dict(defaults.get("families") or {})
    roster = load_model_roster(defaults, models_override)
    validate_roster(roster, families)
    role_family = {role: infer_family(roster[role], role, families) for role in ROLE_ORDER}
    limits = defaults.get("limits") or {}
    max_lines = min(int(limits.get("max_changed_lines", 500)), 500)
    max_rounds = int(limits.get("max_review_rounds", 3))
    max_batches = int(limits.get("max_review_batches", 4))
    meta_path = Path(context_dir) / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    if meta and meta.get("skip"):
        raise ValueError(f"context is marked skip: {meta.get('skip_reason')}")
    if meta_path.exists():
        graph_enabled = bool(graph_enabled and meta.get("graph_status") == "ok")
    pr_number = int(meta.get("pr_number") or 0)
    head_sha = str(meta.get("head_sha") or "")
    base_sha = str(meta.get("base_sha") or "")
    round_no = int(meta.get("round") or 1)

    xdg = Path(out)
    config_dir = xdg / "opencode"
    agents_dir = config_dir / "agents"
    skills_dir = config_dir / "skills"
    agents_dir.mkdir(parents=True, exist_ok=True)
    skills_dir.mkdir(parents=True, exist_ok=True)

    src_skills = kit / ".agents" / "skills"
    if src_skills.is_dir():
        shutil.copytree(src_skills, skills_dir, dirs_exist_ok=True)

    config: Dict[str, Any] = {
        "$schema": "https://opencode.ai/config.json",
    }
    # All current models use the built-in OpenCode Go provider (OPENCODE_API_KEY).
    # Optionally allow a Console OpenRouter provider only if a role explicitly uses
    # a console-openrouter model (kept for compatibility; not used by the roster).
    output_cap = int(limits.get("model_output_tokens") or 32000)
    catalog = defaults.get("model_catalog") or {}
    used_models = list(roster.values())
    model_overrides: Dict[str, Any] = {}
    for selector in used_models:
        model_id = selector.split("#", 1)[0]
        if model_id.startswith("console-openrouter/"):
            slug = model_id.split("/", 1)[1]
        else:
            continue
        meta_limit = catalog.get(slug)
        if isinstance(meta_limit, dict) and meta_limit.get("context") and meta_limit.get("output"):
            model_overrides[slug] = {
                "limit": {
                    "context": int(meta_limit["context"]),
                    "output": min(int(meta_limit["output"]), output_cap),
                }
            }
    if any(sel.startswith("console-openrouter/") for sel in used_models):
        if not base_url:
            raise ValueError("OpenCode Console provider URL is required for console-openrouter models (OPENCODE_CONSOLE_BASE_URL)")
        provider_cfg: Dict[str, Any] = {
            "name": "OpenCode Console / OpenRouter",
            "env": ["OPENCODE_API_KEY"],
            "package": "@opencode/ai/providers/openrouter",
            "canonical": "openrouter",
            "settings": {"baseURL": base_url},
        }
        if model_overrides:
            provider_cfg["models"] = model_overrides
        config["providers"] = {"console-openrouter": provider_cfg}
    if graph_enabled and crg_python:
        tools = ",".join(crg_tools or (defaults.get("graph") or {}).get("mcp_tools") or [])
        server: Dict[str, Any] = {
            "type": "local",
            "command": [
                crg_python, "-m", "code_review_graph", "serve",
                "--repo", pr_tree,
                "--tools", tools,
            ],
        }
        if crg_data_dir:
            server["environment"] = {"CRG_DATA_DIR": crg_data_dir}
        config["mcp"] = {"servers": {"crg": server}}
    (config_dir / "opencode.jsonc").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")

    charter = (kit / "prompts" / "review-charter.md").read_text(encoding="utf-8")
    orchestrator_t = (kit / "prompts" / "lead.md").read_text(encoding="utf-8")
    lead_reviewer_t = (kit / "prompts" / "lead-reviewer.md").read_text(encoding="utf-8")
    reviewer_t = (kit / "prompts" / "reviewer.md").read_text(encoding="utf-8")
    risk_t = (kit / "prompts" / "risk-reviewer.md").read_text(encoding="utf-8")
    verifier_t = (kit / "prompts" / "verifier.md").read_text(encoding="utf-8")

    subagent_ids = ["reviewer-muse", "risk-reviewer", "verifier-deepseek", "verifier-subq", "lead-reviewer"]

    # 1) Review orchestrator (agentic delegation only)
    orch_vals = {
        "PR_NUMBER": pr_number, "HEAD_SHA": head_sha, "BASE_SHA": base_sha, "ROUND": round_no,
        "MAX_ROUNDS": max_rounds, "MAX_LINES": max_lines, "PR_TREE": pr_tree, "CONTEXT_DIR": context_dir,
        "MAX_BATCHES": max_batches, "GRAPH_ENABLED": "enabled" if graph_enabled else "disabled",
        "ORCHESTRATOR_FAMILY": role_family["orchestrator"],
    }
    orch_body = charter + "\n\n" + substitute(orchestrator_t, orch_vals)
    orch_fm = render_frontmatter(
        f"Review orchestrator / agentic delegation ({role_family['orchestrator']} family) — delegates work and relays the lead reviewer's JSON",
        "primary", roster["orchestrator"],
        base_permissions(pr_tree, context_dir, subagent_ids, graph_enabled),
    )
    (agents_dir / "review-orchestrator.md").write_text(orch_fm + "\n" + orch_body, encoding="utf-8")

    # 2) Batch reviewer (Muse)
    rev_vals = {
        "AGENT_ID": "reviewer-muse", "FAMILY": role_family["reviewer"], "PR_NUMBER": pr_number,
        "HEAD_SHA": head_sha, "PR_TREE": pr_tree, "CONTEXT_DIR": context_dir,
    }
    rev_body = charter + "\n\n" + substitute(reviewer_t, rev_vals)
    rev_fm = render_frontmatter(f"Batch reviewer ({role_family['reviewer']} family)", "subagent",
                                roster["reviewer"],
                                base_permissions(pr_tree, context_dir, None, graph_enabled))
    (agents_dir / "reviewer-muse.md").write_text(rev_fm + "\n" + rev_body, encoding="utf-8")

    # 3) Risk / design reviewer (Muse)
    risk_vals = {
        "AGENT_ID": "risk-reviewer", "FAMILY": role_family["risk_reviewer"], "PR_NUMBER": pr_number,
        "HEAD_SHA": head_sha, "ROUND": round_no, "MAX_ROUNDS": max_rounds, "MAX_LINES": max_lines,
        "PR_TREE": pr_tree, "CONTEXT_DIR": context_dir,
    }
    risk_body = charter + "\n\n" + substitute(risk_t, risk_vals)
    risk_fm = render_frontmatter(f"Whole-PR risk, design, and intent reviewer ({role_family['risk_reviewer']} family)",
                                 "subagent", roster["risk_reviewer"],
                                 base_permissions(pr_tree, context_dir, None, graph_enabled))
    (agents_dir / "risk-reviewer.md").write_text(risk_fm + "\n" + risk_body, encoding="utf-8")

    # 4) Verifiers (DeepSeek for all; SubQ as second verifier on Critical)
    for agent_id, role in (("verifier-deepseek", "verifier"), ("verifier-subq", "verifier_critical")):
        vals = {
            "AGENT_ID": agent_id, "FAMILY": role_family[role], "PR_TREE": pr_tree,
            "CONTEXT_DIR": context_dir,
        }
        body = charter + "\n\n" + substitute(verifier_t, vals)
        fm = render_frontmatter(f"Adversarial verifier ({role_family[role]} family)", "subagent",
                                roster[role],
                                base_permissions(pr_tree, context_dir, None, graph_enabled))
        (agents_dir / f"{agent_id}.md").write_text(fm + "\n" + body, encoding="utf-8")

    # 5) Lead reviewer (DeepSeek) — final reconciliation and JSON report
    lead_vals = {
        "AGENT_ID": "lead-reviewer", "FAMILY": role_family["lead_reviewer"], "PR_NUMBER": pr_number,
        "HEAD_SHA": head_sha, "BASE_SHA": base_sha, "ROUND": round_no, "MAX_ROUNDS": max_rounds,
        "MAX_LINES": max_lines, "PR_TREE": pr_tree, "CONTEXT_DIR": context_dir,
    }
    lead_body = charter + "\n\n" + substitute(lead_reviewer_t, lead_vals)
    lead_fm = render_frontmatter(f"Lead reviewer ({role_family['lead_reviewer']} family) — reconciles verified findings and writes the final JSON report",
                                 "subagent", roster["lead_reviewer"],
                                 base_permissions(pr_tree, context_dir, None, graph_enabled))
    (agents_dir / "lead-reviewer.md").write_text(lead_fm + "\n" + lead_body, encoding="utf-8")

    return {
        "roster": roster,
        "families": role_family,
        "round": round_no,
        "max_lines": max_lines,
        "max_rounds": max_rounds,
        "agents": ["review-orchestrator", *subagent_ids],
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Render trusted OpenCode config for a review run")
    ap.add_argument("--kit", required=True)
    ap.add_argument("--out", required=True, help="XDG_CONFIG_HOME root")
    ap.add_argument("--pr-tree", required=True)
    ap.add_argument("--context-dir", required=True)
    ap.add_argument("--base-url", default=os.environ.get("OPENCODE_CONSOLE_BASE_URL", ""))
    ap.add_argument("--crg-python", default=os.environ.get("CRG_PYTHON", ""))
    ap.add_argument("--crg-data-dir", default=os.environ.get("CRG_DATA_DIR", ""))
    ap.add_argument("--no-graph", action="store_true")
    ap.add_argument("--print-roster", action="store_true")
    args = ap.parse_args(argv)
    result = render_config(
        kit=Path(args.kit), out=Path(args.out), pr_tree=args.pr_tree, context_dir=args.context_dir,
        base_url=args.base_url, graph_enabled=not args.no_graph,
        crg_python=args.crg_python or None, crg_data_dir=args.crg_data_dir or None,
    )
    if args.print_roster:
        print(json.dumps(result, indent=2))
    else:
        print(f"Rendered OpenCode config at {args.out} with agents: {', '.join(result['agents'])}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"render_config failed: {exc}", file=sys.stderr)
        sys.exit(2)
