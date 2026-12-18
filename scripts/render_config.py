#!/usr/bin/env python3
"""Render the trusted OpenCode config, agents, and skills for a review run.

Output layout (used as XDG_CONFIG_HOME):
  <out>/opencode/opencode.jsonc
  <out>/opencode/agents/*.md
  <out>/opencode/skills/*
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

MODEL_ENV_MAP = {
    "lead": "REVIEW_MODEL_LEAD",
    "risk": "REVIEW_MODEL_RISK",
    "reviewer_claude": "REVIEW_MODEL_REVIEWER_CLAUDE",
    "reviewer_gpt": "REVIEW_MODEL_REVIEWER_GPT",
    "reviewer_gemini": "REVIEW_MODEL_REVIEWER_GEMINI",
    "verifier_claude": "REVIEW_MODEL_VERIFIER_CLAUDE",
    "verifier_gpt": "REVIEW_MODEL_VERIFIER_GPT",
    "verifier_gemini": "REVIEW_MODEL_VERIFIER_GEMINI",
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


def load_model_roster(defaults: Dict[str, Any], overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    models = defaults["models"]
    roster: Dict[str, Any] = {
        "lead": os.environ.get(MODEL_ENV_MAP["lead"]) or models["lead"],
        "risk": os.environ.get(MODEL_ENV_MAP["risk"]) or models["risk"],
        "reviewers": {},
        "verifiers": {},
    }
    for key, default_model in models["reviewers"].items():
        env_key = f"REVIEW_MODEL_REVIEWER_{key.upper()}"
        roster["reviewers"][key] = os.environ.get(env_key) or default_model
    for key, default_model in models["verifiers"].items():
        env_key = f"REVIEW_MODEL_VERIFIER_{key.upper()}"
        roster["verifiers"][key] = os.environ.get(env_key) or default_model
    if overrides:
        for key in ("lead", "risk"):
            if overrides.get(key):
                roster[key] = overrides[key]
        for section in ("reviewers", "verifiers"):
            if isinstance(overrides.get(section), dict):
                for key, val in overrides[section].items():
                    if val:
                        roster[section][key] = val
    return roster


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
    if "kimi" in m or "moonshot" in m:
        return "moonshot"
    if "glm" in m or "z-ai" in m:
        return "zhipu"
    if "grok" in m or "x-ai" in m:
        return "xai"
    if families and key in families:
        return families[key]
    return key or "unknown"


def validate_roster(roster: Dict[str, Any], families: Dict[str, str]) -> None:
    reviewer_keys = sorted(roster["reviewers"].keys())
    verifier_keys = sorted(roster["verifiers"].keys())
    if len(reviewer_keys) < 2:
        raise ValueError("at least two reviewer models from different families are required")
    reviewer_families = {infer_family(roster["reviewers"][k], k, families) for k in reviewer_keys}
    verifier_families = {infer_family(roster["verifiers"][k], k, families) for k in verifier_keys}
    if len(reviewer_families) < 2:
        raise ValueError(f"reviewers must span at least two model families; got {sorted(reviewer_families)}")
    for fam in reviewer_families:
        if verifier_families - {fam} == set():
            raise ValueError(f"no verifier from a different family than reviewer family '{fam}'")
    # A reviewer needs a verifier from a different family; also require the
    # ensemble to have at least two distinct models for the verifiers.
    if len(set(roster["verifiers"].values())) < 2:
        raise ValueError("verifiers must use at least two distinct models")
    for role in ("lead", "risk"):
        if not roster.get(role):
            raise ValueError(f"missing model for {role}")


def render_config(kit: Path, out: Path, pr_tree: str, context_dir: str, base_url: str,
                  graph_enabled: bool = True, crg_python: Optional[str] = None,
                  crg_data_dir: Optional[str] = None, crg_tools: Optional[List[str]] = None,
                  models_override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    defaults = json.loads((kit / "config" / "review.defaults.json").read_text(encoding="utf-8"))
    families = dict(defaults.get("families") or {})
    roster = load_model_roster(defaults, models_override)
    validate_roster(roster, families)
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

    # Copy installed skills (trusted kit copies) into global config skills dir.
    src_skills = kit / ".agents" / "skills"
    if src_skills.is_dir():
        shutil.copytree(src_skills, skills_dir, dirs_exist_ok=True)

    # Provider + MCP config.
    if not base_url:
        raise ValueError("OpenCode Console provider URL is required (OPENCODE_CONSOLE_BASE_URL)")
    # Cap model output tokens so providers with a low credit ceiling (or
    # OpenRouter's preflight max_tokens check) do not reject every request.
    output_cap = int(limits.get("model_output_tokens") or 32000)
    catalog = defaults.get("model_catalog") or {}
    used_models: List[str] = [roster["lead"], roster["risk"]]
    used_models += list(roster["reviewers"].values()) + list(roster["verifiers"].values())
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
    provider_cfg: Dict[str, Any] = {
        "name": "OpenCode Console / OpenRouter",
        "env": ["OPENCODE_API_KEY"],
        "package": "@opencode/ai/providers/openrouter",
        "canonical": "openrouter",
        "settings": {"baseURL": base_url},
    }
    if model_overrides:
        provider_cfg["models"] = model_overrides
    config: Dict[str, Any] = {
        "$schema": "https://opencode.ai/config.json",
        "providers": {"console-openrouter": provider_cfg},
    }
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
    lead_t = (kit / "prompts" / "lead.md").read_text(encoding="utf-8")
    reviewer_t = (kit / "prompts" / "reviewer.md").read_text(encoding="utf-8")
    risk_t = (kit / "prompts" / "risk-reviewer.md").read_text(encoding="utf-8")
    verifier_t = (kit / "prompts" / "verifier.md").read_text(encoding="utf-8")

    subagent_ids: List[str] = []
    for key in sorted(roster["reviewers"].keys()):
        subagent_ids.append(f"reviewer-{key}")
    subagent_ids.append("risk-reviewer")
    for key in sorted(roster["verifiers"].keys()):
        subagent_ids.append(f"verifier-{key}")

    # Lead
    lead_vals = {
        "PR_NUMBER": pr_number, "HEAD_SHA": head_sha, "BASE_SHA": base_sha, "ROUND": round_no,
        "MAX_ROUNDS": max_rounds, "MAX_LINES": max_lines, "PR_TREE": pr_tree, "CONTEXT_DIR": context_dir,
        "MAX_BATCHES": max_batches, "GRAPH_ENABLED": "enabled" if graph_enabled else "disabled",
    }
    lead_body = charter + "\n\n" + substitute(lead_t, lead_vals)
    lead_fm = render_frontmatter(
        "Orchestrates multi-model, evidence-based PR review and outputs a validated JSON report",
        "primary", roster["lead"],
        base_permissions(pr_tree, context_dir, subagent_ids, graph_enabled),
    )
    (agents_dir / "review-lead.md").write_text(lead_fm + "\n" + lead_body, encoding="utf-8")

    # Reviewers (one agent per model family)
    for key in sorted(roster["reviewers"].keys()):
        agent_id = f"reviewer-{key}"
        fam = infer_family(roster["reviewers"][key], key, families)
        vals = {
            "AGENT_ID": agent_id, "FAMILY": fam, "PR_NUMBER": pr_number,
            "HEAD_SHA": head_sha, "PR_TREE": pr_tree, "CONTEXT_DIR": context_dir,
        }
        body = charter + "\n\n" + substitute(reviewer_t, vals)
        fm = render_frontmatter(f"Batch reviewer ({fam} family)", "subagent",
                                roster["reviewers"][key],
                                base_permissions(pr_tree, context_dir, None, graph_enabled))
        (agents_dir / f"{agent_id}.md").write_text(fm + "\n" + body, encoding="utf-8")

    # Risk reviewer
    risk_family = infer_family(roster["risk"], "", families)
    risk_vals = {
        "AGENT_ID": "risk-reviewer", "FAMILY": risk_family, "PR_NUMBER": pr_number,
        "HEAD_SHA": head_sha, "ROUND": round_no, "MAX_ROUNDS": max_rounds, "MAX_LINES": max_lines,
        "PR_TREE": pr_tree, "CONTEXT_DIR": context_dir,
    }
    risk_body = charter + "\n\n" + substitute(risk_t, risk_vals)
    risk_fm = render_frontmatter(f"Whole-PR risk, design, and intent reviewer ({risk_family} family)",
                                 "subagent", roster["risk"],
                                 base_permissions(pr_tree, context_dir, None, graph_enabled))
    (agents_dir / "risk-reviewer.md").write_text(risk_fm + "\n" + risk_body, encoding="utf-8")

    # Verifiers (one per family)
    for key in sorted(roster["verifiers"].keys()):
        agent_id = f"verifier-{key}"
        fam = infer_family(roster["verifiers"][key], key, families)
        vals = {
            "AGENT_ID": agent_id, "FAMILY": fam, "PR_TREE": pr_tree,
            "CONTEXT_DIR": context_dir,
        }
        # Verifiers only need the charter rules relevant to verification.
        body = charter + "\n\n" + substitute(verifier_t, vals)
        fm = render_frontmatter(f"Adversarial verifier ({fam} family)", "subagent",
                                roster["verifiers"][key],
                                base_permissions(pr_tree, context_dir, None, graph_enabled))
        (agents_dir / f"{agent_id}.md").write_text(fm + "\n" + body, encoding="utf-8")

    return {"roster": roster, "families": families, "round": round_no, "max_lines": max_lines,
            "max_rounds": max_rounds, "agents": ["review-lead"] + subagent_ids}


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
