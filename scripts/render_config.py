#!/usr/bin/env python3
"""Render the trusted OpenCode config, agents, and skills for a review run.

All models, families, rules, limits, and Minor policy come from the layered
review policy (kit defaults + trusted repository overlay). No model names or
review thresholds are hardcoded here.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import review_policy as rp

ROLE_ENV_MAP = rp.ROLE_ENV_MAP
ROLE_ORDER = rp.ROLE_ORDER
PLACEHOLDER_RX = re.compile(r"\{\{[A-Z0-9_]+\}\}")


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


def substitute(template: str, values: Dict[str, Any], *, strict: bool = True) -> str:
    out = template
    for key, val in values.items():
        out = out.replace("{{" + key + "}}", str(val))
    if strict and PLACEHOLDER_RX.search(out):
        missing = sorted(set(PLACEHOLDER_RX.findall(out)))
        raise ValueError(f"unresolved prompt placeholders: {', '.join(missing)}")
    return out


def infer_family(model: str, key: str = "", families: Optional[Dict[str, str]] = None) -> str:
    """Infer a model family from configured family names in the model id."""
    inferred = rp.infer_model_family(model, set((families or {}).values()))
    if inferred:
        return inferred
    if families and key in families:
        return families[key]
    return key or "unknown"


def load_model_roster(policy: Dict[str, Any], overrides: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    return rp.load_model_roster(policy, overrides)


def validate_roster(
    roster: Dict[str, str],
    families: Optional[Dict[str, str]] = None,
    policy: Optional[Dict[str, Any]] = None,
) -> None:
    rp.validate_roster(roster, families=families, policy=policy)


def _unique(values: List[str]) -> List[str]:
    return list(dict.fromkeys(x for x in values if x))


def _fingerprint_rule(policy: Dict[str, Any]) -> str:
    dedupe = ((policy.get("review") or {}).get("dedupe") or {})
    fields = list(dedupe.get("fingerprint_fields") or ["path", "category", "symbol"])
    field_text = ", ".join(fields)
    fallback = " Otherwise use the normalized title in place of a missing symbol and compute a stable 16-char lowercase hex sha1 fingerprint from the configured fields joined by '|'."
    return (
        "Reuse existing fingerprints from `existing-review.json` when the same persisted finding still applies. "
        f"Otherwise compute the fingerprint from these configured fields: {field_text}.{fallback}"
    )


def _security_block_rule(policy: Dict[str, Any]) -> str:
    rule = rp.rule_config(policy, "security_by_default")
    if not rule.get("enabled", True):
        return "the security rule is disabled by policy"
    statuses = rule.get("blocking_statuses") or ["no"]
    follow_up = rule.get("blocking_follow_up") or ["required"]
    return (
        f"security_by_default.status in {statuses} or "
        f"security_by_default.follow_up_patch_needed in {follow_up}"
    )


def _join_and(items: List[str]) -> str:
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + f" and {items[-1]}"


def _extra_critical_verifier_ids(policy: Dict[str, Any]) -> List[str]:
    return [
        rp.ROLE_AGENT_IDS[role]
        for role in rp.critical_verifier_roles(policy)
        if role != "verifier" and role in rp.ROLE_AGENT_IDS
    ]


def _minor_verify_rule(policy: Dict[str, Any]) -> str:
    verification = ((policy.get("review") or {}).get("verification") or {})
    min_by_sev = verification.get("min_verifiers") or {}
    min_verifiers = int(min_by_sev.get("minor", 1))
    verifier = rp.ROLE_AGENT_IDS["verifier"]
    extra = _extra_critical_verifier_ids(policy)
    if min_verifiers == 1 or not extra:
        return f"keep only if `{verifier}` returns `confirmed`; otherwise drop it."
    return (
        f"keep only if `{verifier}` returns `confirmed`; if it returns `uncertain`, "
        f"keep only if `{extra[0]}` also returns `confirmed`. Otherwise drop it."
    )


def _verifier_subagents_text(policy: Dict[str, Any]) -> str:
    parts = [f"`{rp.ROLE_AGENT_IDS['verifier']}` ({rp.role_family(policy, 'verifier')} family)"]
    for role in rp.critical_verifier_roles(policy):
        if role == "verifier":
            continue
        parts.append(f"`{rp.ROLE_AGENT_IDS[role]}` ({rp.role_family(policy, role)} family)")
    return _join_and(parts)


def _critical_verifier_stage_text(policy: Dict[str, Any]) -> str:
    verifier = rp.ROLE_AGENT_IDS["verifier"]
    extra = _extra_critical_verifier_ids(policy)
    if not extra:
        return (
            f"Only `{verifier}` is configured as a verifier (no additional critical verifier role), "
            "so each candidate is verified once by it. Never send a candidate to a verifier from "
            "the same family as its finder."
        )
    return (
        "For every candidate whose severity is **critical**, also send it (same id) to the "
        f"additional configured critical verifier(s) {_join_and([f'`{x}`' for x in extra])} for an "
        f"independent verdict. If `{verifier}` returns `uncertain` for a **major** candidate, you may "
        f"send that candidate to `{extra[0]}` as a tie-breaker. Never send a candidate to a verifier "
        "from the same family as its finder."
    )


def _verifier_selection_text(policy: Dict[str, Any]) -> str:
    verifier = rp.ROLE_AGENT_IDS["verifier"]
    extra = _extra_critical_verifier_ids(policy)
    if not extra:
        return (
            f"- **critical**: keep only if `{verifier}` returns `confirmed`; any `rejected` or "
            "`uncertain` drops it.\n"
            f"- **major**: keep only if `{verifier}` returns `confirmed`; `rejected` or `uncertain` drops it."
        )
    all_verifiers = _join_and([f"`{x}`" for x in [verifier, *extra]])
    return (
        f"- **critical**: keep only if all configured critical verifiers ({all_verifiers}) return "
        "`confirmed`. Any `rejected` or `uncertain` drops it.\n"
        f"- **major**: keep only if `{verifier}` returns `confirmed`; if it returns `uncertain`, keep "
        f"only if `{extra[0]}` returns `confirmed` (record the confirming verifier in that case). "
        f"If `{verifier}` returns `rejected`, drop it."
    )


def _families_prose(families: List[str]) -> str:
    fams = _unique(families)
    if not fams:
        return "configured"
    if len(fams) == 1:
        return f"{fams[0]} family"
    return ", ".join(fams[:-1]) + f" and {fams[-1]} families"


def policy_values(policy: Dict[str, Any]) -> Dict[str, str]:
    allowed = list((policy.get("review") or {}).get("allowed_severities") or ["critical", "major", "minor"])
    blocking = list((policy.get("review") or {}).get("blocking_severities") or ["critical", "major"])
    categories = list((policy.get("review") or {}).get("category_order") or [])
    merge_rule = rp.rule_config(policy, "merge_risk")
    merge_levels = list(merge_rule.get("blocking_levels") or ["high", "critical"]) if merge_rule.get("enabled", True) else []
    critical_roles = rp.critical_verifier_roles(policy)
    critical_families = _unique([rp.role_family(policy, r) for r in critical_roles])
    finder_families = rp.finder_families(policy)
    verifier_families = _unique(rp.verifier_families(policy))
    minor_cfg = rp.minor_policy(policy)
    max_minor = str(minor_cfg.get("max_per_pr", 5)) if minor_cfg.get("enabled", True) else "0"
    return {
        "POLICY_TEXT": rp.policy_prompt_text(policy),
        "MODEL_ROSTER_TEXT": rp.model_summary_text(policy),
        "MAX_LINES": str(rp.max_changed_lines(policy)),
        "MAX_ROUNDS": str(rp.max_review_rounds(policy)),
        "MAX_BATCHES": str(rp.max_review_batches(policy)),
        "MAX_MINOR": max_minor,
        "MINOR_POLICY_TEXT": rp.minor_policy_text(policy),
        "ALLOWED_SEVERITIES": ", ".join(allowed),
        "SEVERITY_CHOICES": "|".join(allowed),
        "CATEGORY_CHOICES": "|".join(categories),
        "BLOCKING_SEVERITIES": ", ".join(blocking),
        "MERGE_RISK_BLOCKING_LEVELS": ", ".join(merge_levels) if merge_levels else "none",
        "SECURITY_BLOCK_RULE": _security_block_rule(policy),
        "FINGERPRINT_RULE": _fingerprint_rule(policy),
        "FINDER_FAMILY_LIST": ", ".join(finder_families),
        "VERIFIER_FAMILY_LIST": ", ".join(verifier_families),
        "VERIFIER_FAMILIES_JSON": json.dumps(verifier_families),
        "VERIFIER_FAMILIES_PROSE": _families_prose(verifier_families),
        "CRITICAL_VERIFIER_FAMILY_LIST": ", ".join(critical_families),
        "CRITICAL_VERIFIER_FAMILIES_JSON": json.dumps(critical_families),
        "CRITICAL_VERIFIER_COUNT": str(len(critical_roles)),
        "VERIFIER_SUBAGENTS_TEXT": _verifier_subagents_text(policy),
        "CRITICAL_VERIFIER_STAGE_TEXT": _critical_verifier_stage_text(policy),
        "VERIFIER_SELECTION_TEXT": _verifier_selection_text(policy),
        "MINOR_VERIFY_RULE": _minor_verify_rule(policy),
        "REVIEWER_AGENT_ID": rp.ROLE_AGENT_IDS["reviewer"],
        "RISK_AGENT_ID": rp.ROLE_AGENT_IDS["risk_reviewer"],
        "VERIFIER_AGENT_ID": rp.ROLE_AGENT_IDS["verifier"],
        "CRITICAL_VERIFIER_AGENT_ID": rp.ROLE_AGENT_IDS["verifier_critical"],
        "LEAD_AGENT_ID": rp.ROLE_AGENT_IDS["lead_reviewer"],
        "REVIEWER_FAMILY": rp.role_family(policy, "reviewer"),
        "RISK_FAMILY": rp.role_family(policy, "risk_reviewer"),
        "VERIFIER_FAMILY": rp.role_family(policy, "verifier"),
        "CRITICAL_VERIFIER_FAMILY": rp.role_family(policy, "verifier_critical"),
        "LEAD_FAMILY": rp.role_family(policy, "lead_reviewer"),
        "ORCHESTRATOR_FAMILY": rp.role_family(policy, "orchestrator"),
    }


def render_config(kit: Path, out: Path, pr_tree: str, context_dir: str, base_url: str,
                  graph_enabled: bool = True, crg_python: Optional[str] = None,
                  crg_data_dir: Optional[str] = None, crg_tools: Optional[List[str]] = None,
                  models_override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    kit = Path(kit)
    policy = rp.load_context_policy(Path(context_dir), kit_root=kit)
    roster = rp.load_model_roster(policy, models_override)
    rp.validate_roster(roster, policy=policy)
    role_family = {role: rp.role_family(policy, role) for role in ROLE_ORDER}
    max_lines = rp.max_changed_lines(policy)
    max_rounds = rp.max_review_rounds(policy)
    max_batches = rp.max_review_batches(policy)
    output_cap = int(rp.limits(policy).get("model_output_tokens") or 32000)

    meta_path = Path(context_dir) / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    if meta and meta.get("skip"):
        raise ValueError(f"context is marked skip: {meta.get('skip_reason')}")
    graph_cfg = policy.get("graph") or {}
    graph_enabled = bool(graph_enabled and graph_cfg.get("enabled", True))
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

    config: Dict[str, Any] = {"$schema": "https://opencode.ai/config.json"}
    catalog = policy.get("model_catalog") or {}
    used_models = list(roster.values())
    model_overrides: Dict[str, Any] = {}
    for selector in used_models:
        model_id = selector.split("#", 1)[0]
        if not model_id.startswith("console-openrouter/"):
            continue
        slug = model_id.split("/", 1)[1]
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
        tools = ",".join(crg_tools or graph_cfg.get("mcp_tools") or [])
        server: Dict[str, Any] = {
            "type": "local",
            "command": [crg_python, "-m", "code_review_graph", "serve", "--repo", pr_tree, "--tools", tools],
        }
        if crg_data_dir:
            server["environment"] = {"CRG_DATA_DIR": crg_data_dir}
        config["mcp"] = {"servers": {"crg": server}}
    (config_dir / "opencode.jsonc").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")

    base_values = policy_values(policy)
    values = {
        **base_values,
        "PR_NUMBER": str(pr_number),
        "HEAD_SHA": head_sha,
        "BASE_SHA": base_sha,
        "PR_TREE": pr_tree,
        "CONTEXT_DIR": context_dir,
        "ROUND": str(round_no),
        "GRAPH_ENABLED": "enabled" if graph_enabled else "disabled",
    }
    charter = (kit / "prompts" / "review-charter.md").read_text(encoding="utf-8")
    charter_rendered = substitute(charter, values)

    def read_prompt(name: str) -> str:
        return (kit / "prompts" / name).read_text(encoding="utf-8")

    def write_agent(role: str, prompt_file: str, values_extra: Dict[str, str], description: str,
                    *, subagents: Optional[List[str]] = None) -> None:
        agent_id = rp.ROLE_AGENT_IDS[role]
        agent_values = {
            **values,
            "AGENT_ID": agent_id,
            "FAMILY": role_family[role],
            **values_extra,
        }
        body = charter_rendered + "\n\n" + substitute(read_prompt(prompt_file), agent_values)
        fm = render_frontmatter(
            description, "primary" if role == "orchestrator" else "subagent", roster[role],
            base_permissions(pr_tree, context_dir, subagents, graph_enabled),
        )
        (agents_dir / f"{agent_id}.md").write_text(fm + "\n" + body, encoding="utf-8")

    subagent_ids = [rp.ROLE_AGENT_IDS[role] for role in ROLE_ORDER if role != "orchestrator"]
    write_agent(
        "orchestrator", "lead.md", {},
        f"Review orchestrator / agentic delegation ({role_family['orchestrator']} family) — delegates work and relays the lead reviewer's JSON",
        subagents=subagent_ids,
    )
    write_agent(
        "reviewer", "reviewer.md", {},
        f"Batch reviewer ({role_family['reviewer']} family)",
    )
    write_agent(
        "risk_reviewer", "risk-reviewer.md", {},
        f"Whole-PR risk, design, and intent reviewer ({role_family['risk_reviewer']} family)",
    )
    write_agent(
        "verifier", "verifier.md", {},
        f"Adversarial verifier ({role_family['verifier']} family)",
    )
    write_agent(
        "verifier_critical", "verifier.md", {},
        f"Critical second verifier ({role_family['verifier_critical']} family)",
    )
    write_agent(
        "lead_reviewer", "lead-reviewer.md", {},
        f"Lead reviewer ({role_family['lead_reviewer']} family) — reconciles verified findings and writes the final JSON report",
    )
    return {
        "roster": roster,
        "families": role_family,
        "round": round_no,
        "max_lines": max_lines,
        "max_rounds": max_rounds,
        "agents": [rp.ROLE_AGENT_IDS[role] for role in ROLE_ORDER],
        "policy": policy,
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
        print(json.dumps({"roster": result["roster"], "families": result["families"]}, indent=2))
    else:
        print(f"Rendered OpenCode config at {args.out} with agents: {', '.join(result['agents'])}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"render_config failed: {exc}", file=sys.stderr)
        sys.exit(2)
