#!/usr/bin/env python3
"""Layered review policy loading, merging, validation, and prompt helpers.

Policy layers (lowest to highest precedence):
  1. kit defaults: config/review.defaults.json
  2. optional named profile (baseline overlay applied on top of the kit defaults)
  3. local user config (local preflight only; never used by trusted CI)
  4. repository config (trusted base branch in CI; working tree locally)
  5. explicit overrides

The named profile is a baseline applied before the user/repo/explicit layers,
so those explicit layers always win over profile values. Maps are deep-merged;
scalars and arrays are replaced by the higher layer. All model roles, limits,
severities, minor policy, round counting, dedupe, and named rules live in the
policy rather than in script constants.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

KIT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_POLICY_PATH = KIT_ROOT / "config" / "review.defaults.json"

ROLE_ORDER = ("orchestrator", "lead_reviewer", "reviewer", "risk_reviewer", "verifier", "verifier_critical")
ROLE_ENV_MAP = {
    "orchestrator": "REVIEW_MODEL_ORCHESTRATOR",
    "lead_reviewer": "REVIEW_MODEL_LEAD_REVIEWER",
    "reviewer": "REVIEW_MODEL_REVIEWER",
    "risk_reviewer": "REVIEW_MODEL_RISK_REVIEWER",
    "verifier": "REVIEW_MODEL_VERIFIER",
    "verifier_critical": "REVIEW_MODEL_VERIFIER_CRITICAL",
}
ROLE_AGENT_IDS = {
    "orchestrator": "review-orchestrator",
    "lead_reviewer": "lead-reviewer",
    "reviewer": "reviewer-batch",
    "risk_reviewer": "risk-reviewer",
    "verifier": "verifier-primary",
    "verifier_critical": "verifier-critical",
}
AGENT_ROLE_BY_ID = {agent_id: role for role, agent_id in ROLE_AGENT_IDS.items()}

RISK_LEVELS = ("minimal", "low", "moderate", "high", "critical")
FINGERPRINT_FIELDS = ("path", "category", "title", "symbol")
CONFIDENCE_LEVELS = ("high", "medium", "low")
SECURITY_STATUSES = ("yes", "partial", "no")
SECURITY_FOLLOW_UP = ("none", "recommended", "required")

# Severity labels accepted in normalized reports. Aliases map provider wording
# to the canonical severities configured by policy.
SEVERITY_ALIASES = {
    "critical": "critical",
    "blocker": "critical",
    "blocking": "critical",
    "major": "major",
    "high": "major",
    "minor": "minor",
    "medium": "minor",
    "low": "minor",
}


class PolicyError(ValueError):
    """Raised when policy layers are malformed or violate a hard constraint."""


def load_json(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise PolicyError(f"policy file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise PolicyError(f"invalid JSON in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise PolicyError(f"policy file must contain a JSON object: {path}")
    return data


def deep_merge(base: Any, override: Any) -> Any:
    if isinstance(base, dict) and isinstance(override, dict):
        merged = copy.deepcopy(base)
        for key, value in override.items():
            if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
                merged[key] = deep_merge(merged[key], value)
            else:
                merged[key] = copy.deepcopy(value)
        return merged
    return copy.deepcopy(override)


def default_policy_path(kit_root: Optional[Path] = None) -> Path:
    root = Path(kit_root) if kit_root else KIT_ROOT
    return root / "config" / "review.defaults.json"


def load_default_policy(kit_root: Optional[Path] = None) -> Dict[str, Any]:
    return load_json(default_policy_path(kit_root))


def load_policy_file(path: Path) -> Dict[str, Any]:
    return load_json(path)


def _profiles_for(policy: Dict[str, Any]) -> Dict[str, Any]:
    """Merge kit ``local.profiles`` with top-level ``profiles``.

    Top-level profiles win on conflicts, so a repository-defined profile with
    the same name as a kit local profile extends/overrides it instead of being
    replaced by it.
    """
    local = policy.get("local")
    local_profiles = local.get("profiles") if isinstance(local, dict) else None
    profiles: Dict[str, Any] = copy.deepcopy(local_profiles) if isinstance(local_profiles, dict) else {}
    if isinstance(policy.get("profiles"), dict):
        profiles = deep_merge(profiles, policy["profiles"])
    return profiles


def _known_role(value: Any) -> bool:
    return isinstance(value, str) and value in ROLE_ORDER


def validate_model_config(policy: Dict[str, Any]) -> None:
    models = policy.get("models")
    families = policy.get("families")
    if not isinstance(models, dict):
        raise PolicyError("policy.models must be an object")
    if not isinstance(families, dict):
        raise PolicyError("policy.families must be an object")
    for role in ROLE_ORDER:
        model = models.get(role)
        family = families.get(role)
        if not isinstance(model, str) or not model.strip():
            raise PolicyError(f"policy.models.{role} must be a non-empty model selector")
        if not isinstance(family, str) or not family.strip():
            raise PolicyError(f"policy.families.{role} must be a non-empty family name")
        if policy.get("require_thinking_variant", True) and "#" not in model:
            raise PolicyError(f"model for {role} must select a thinking variant (e.g. #high); got {model!r}")
    allowed = policy.get("allowed_model_bases")
    if not isinstance(allowed, list) or not allowed or any(not isinstance(x, str) or not x.strip() for x in allowed):
        raise PolicyError("policy.allowed_model_bases must be a non-empty list of non-empty strings")
    model_families = policy.get("model_families")
    if not isinstance(model_families, dict) or not model_families:
        raise PolicyError("policy.model_families must be a non-empty object")
    for base, family in model_families.items():
        if not isinstance(base, str) or not base.strip():
            raise PolicyError("policy.model_families keys must be non-empty model bases")
        if not isinstance(family, str) or not family.strip():
            raise PolicyError(f"policy.model_families[{base!r}] must be a non-empty family name")
    for base in allowed:
        if base not in model_families:
            raise PolicyError(f"policy.model_families is missing a mapping for allowed base {base!r}")
    allowed_set = set(allowed)
    for role, selector in models.items():
        base = str(selector).split("#", 1)[0]
        if base not in allowed_set:
            raise PolicyError(
                f"model {selector!r} for role {role} is not in policy.allowed_model_bases"
            )
    constraints = policy.get("role_constraints") or {}
    if not isinstance(constraints, dict):
        raise PolicyError("policy.role_constraints must be an object")
    for key in ("require_same_family", "require_different_family"):
        pairs = constraints.get(key, [])
        if not isinstance(pairs, list):
            raise PolicyError(f"policy.role_constraints.{key} must be a list")
        for pair in pairs:
            if (not isinstance(pair, list) or len(pair) != 2 or len(set(pair)) != 2
                    or any(not _known_role(role) for role in pair)):
                raise PolicyError(
                    f"policy.role_constraints.{key} entries must be pairs of two distinct known roles: {pair!r}"
                )
    groups = constraints.get("require_distinct_families", [])
    if not isinstance(groups, list):
        raise PolicyError("policy.role_constraints.require_distinct_families must be a list")
    for group in groups:
        if (not isinstance(group, list) or len(group) < 2 or len(set(group)) != len(group)
                or any(not _known_role(role) for role in group)):
            raise PolicyError(
                "policy.role_constraints.require_distinct_families entries must be groups of "
                f"two or more unique known roles: {group!r}"
            )
    critical = constraints.get("critical_verifier_roles")
    if (not isinstance(critical, list) or not critical or len(set(critical)) != len(critical)
            or any(not _known_role(role) for role in critical)):
        raise PolicyError(
            "policy.role_constraints.critical_verifier_roles must be a non-empty list of unique known roles"
        )


def _validate_review_section(review: Dict[str, Any]) -> None:
    allowed = review.get("allowed_severities")
    blocking = review.get("blocking_severities")
    if not isinstance(allowed, list) or not allowed or any(not isinstance(s, str) for s in allowed):
        raise PolicyError("policy.review.allowed_severities must be a non-empty list of strings")
    if not isinstance(blocking, list) or any(s not in allowed for s in blocking):
        raise PolicyError("policy.review.blocking_severities must be a subset of allowed_severities")
    categories = review.get("category_order")
    if not isinstance(categories, list) or not categories:
        raise PolicyError("policy.review.category_order must be a non-empty list")

    rounds = review.get("rounds") or {}
    if not isinstance(rounds, dict):
        raise PolicyError("policy.review.rounds must be an object")
    if rounds.get("count_by", "content") not in ("content", "head_sha"):
        raise PolicyError("policy.review.rounds.count_by must be 'content' or 'head_sha'")
    rebase = rounds.get("base_only_rebase_increments", False)
    if not isinstance(rebase, bool):
        raise PolicyError("policy.review.rounds.base_only_rebase_increments must be boolean")
    delta_after = rounds.get("delta_after_round", 1)
    if not isinstance(delta_after, int) or isinstance(delta_after, bool) or delta_after < 0:
        raise PolicyError("policy.review.rounds.delta_after_round must be a non-negative integer")

    dedupe = review.get("dedupe") or {}
    if not isinstance(dedupe, dict):
        raise PolicyError("policy.review.dedupe must be an object")
    fields = dedupe.get("fingerprint_fields")
    if not isinstance(fields, list) or not fields or any(not isinstance(f, str) for f in fields):
        raise PolicyError("policy.review.dedupe.fingerprint_fields must be a non-empty list of strings")
    unknown_fields = sorted(set(fields) - set(FINGERPRINT_FIELDS))
    if unknown_fields:
        raise PolicyError(
            f"policy.review.dedupe.fingerprint_fields uses unsupported fields {unknown_fields}; "
            f"supported: {list(FINGERPRINT_FIELDS)}"
        )

    verification = review.get("verification") or {}
    if not isinstance(verification, dict):
        raise PolicyError("policy.review.verification must be an object")
    min_verifiers = verification.get("min_verifiers")
    if not isinstance(min_verifiers, dict):
        raise PolicyError("policy.review.verification.min_verifiers must be an object")
    for severity, count in min_verifiers.items():
        if severity not in allowed:
            raise PolicyError(
                f"policy.review.verification.min_verifiers key {severity!r} is not an allowed severity"
            )
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            raise PolicyError(
                f"policy.review.verification.min_verifiers.{severity} must be a positive integer"
            )


def _validate_rules_section(rules: Dict[str, Any]) -> None:
    merge_rule = rules.get("merge_risk")
    if isinstance(merge_rule, dict) and "blocking_levels" in merge_rule:
        levels = merge_rule["blocking_levels"]
        if (not isinstance(levels, list) or not levels
                or any(not isinstance(level, str) or level not in RISK_LEVELS for level in levels)):
            raise PolicyError(
                f"policy.rules.merge_risk.blocking_levels must be a non-empty subset of {list(RISK_LEVELS)}"
            )
    security_rule = rules.get("security_by_default")
    if isinstance(security_rule, dict):
        statuses = security_rule.get("blocking_statuses", ["no"])
        if not isinstance(statuses, list) or any(s not in SECURITY_STATUSES for s in statuses):
            raise PolicyError(
                "policy.rules.security_by_default.blocking_statuses must be a subset of "
                f"{list(SECURITY_STATUSES)}"
            )
        follow_up = security_rule.get("blocking_follow_up", ["required"])
        if not isinstance(follow_up, list) or any(f not in SECURITY_FOLLOW_UP for f in follow_up):
            raise PolicyError(
                "policy.rules.security_by_default.blocking_follow_up must be a subset of "
                f"{list(SECURITY_FOLLOW_UP)}"
            )
    minor_rule = rules.get("minor_findings")
    if isinstance(minor_rule, dict):
        max_per_pr = minor_rule.get("max_per_pr", 5)
        if not isinstance(max_per_pr, int) or isinstance(max_per_pr, bool) or max_per_pr < 0:
            raise PolicyError("policy.rules.minor_findings.max_per_pr must be a non-negative integer")
        confidence = minor_rule.get("allowed_confidence", ["high", "medium"])
        if (not isinstance(confidence, list) or not confidence
                or any(c not in CONFIDENCE_LEVELS for c in confidence)):
            raise PolicyError(
                f"policy.rules.minor_findings.allowed_confidence must be a non-empty subset of "
                f"{list(CONFIDENCE_LEVELS)}"
            )
        material = minor_rule.get("require_material_impact", True)
        if not isinstance(material, bool):
            raise PolicyError("policy.rules.minor_findings.require_material_impact must be boolean")


def validate_policy(policy: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(policy, dict):
        raise PolicyError("policy must be a JSON object")
    if policy.get("schema_version") != 2:
        raise PolicyError(
            f"unsupported policy schema_version: {policy.get('schema_version')!r} (expected 2)"
        )
    validate_model_config(policy)

    limits = policy.get("limits")
    if not isinstance(limits, dict):
        raise PolicyError("policy.limits must be an object")
    for key in ("max_changed_lines", "max_inline_comments", "max_review_batches",
                "max_review_rounds", "model_output_tokens"):
        value = limits.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise PolicyError(f"policy.limits.{key} must be a positive integer")
    if limits.get("max_inline_comments", 0) > 100:
        raise PolicyError("policy.limits.max_inline_comments must be <= 100")

    review = policy.get("review")
    if not isinstance(review, dict):
        raise PolicyError("policy.review must be an object")
    _validate_review_section(review)
    min_verifiers = ((review.get("verification") or {}).get("min_verifiers") or {})
    verifier_count = len(verifier_roles(policy))
    for severity, count in min_verifiers.items():
        if count > verifier_count:
            raise PolicyError(
                f"policy.review.verification.min_verifiers.{severity}={count} exceeds the "
                f"{verifier_count} configured verifier role(s)"
            )

    rules = policy.get("rules")
    if not isinstance(rules, dict):
        raise PolicyError("policy.rules must be an object")
    allowed = review["allowed_severities"]
    categories = review["category_order"]
    for rule_id, rule in rules.items():
        if not isinstance(rule, dict):
            raise PolicyError(f"policy.rules.{rule_id} must be an object")
        if "enabled" in rule and not isinstance(rule["enabled"], bool):
            raise PolicyError(f"policy.rules.{rule_id}.enabled must be boolean")
        if "severity" in rule and rule["severity"] not in allowed:
            raise PolicyError(f"policy.rules.{rule_id}.severity is not an allowed severity")
        if "category" in rule and rule["category"] not in categories:
            raise PolicyError(f"policy.rules.{rule_id}.category is not in category_order")
    _validate_rules_section(rules)

    extra_rules = policy.get("extra_rules", [])
    if not isinstance(extra_rules, list):
        raise PolicyError("policy.extra_rules must be a list")
    for extra in extra_rules:
        if not isinstance(extra, dict) or not extra.get("id") or not extra.get("guidance"):
            raise PolicyError("each extra rule needs string 'id' and 'guidance'")
        if "enabled" in extra and not isinstance(extra["enabled"], bool):
            raise PolicyError(f"extra rule {extra.get('id')!r} enabled must be boolean")
        if extra.get("severity", "minor") not in allowed:
            raise PolicyError(f"extra rule {extra.get('id')!r} uses an unknown severity")
        if extra.get("category", "Maintainability") not in categories:
            raise PolicyError(f"extra rule {extra.get('id')!r} uses an unknown category")

    graph = policy.get("graph")
    if graph is not None:
        if not isinstance(graph, dict):
            raise PolicyError("policy.graph must be an object")
        if "enabled" in graph and not isinstance(graph["enabled"], bool):
            raise PolicyError("policy.graph.enabled must be boolean")

    local = policy.get("local")
    if local is not None:
        if not isinstance(local, dict):
            raise PolicyError("policy.local must be an object")
        for key in ("profile", "model_role", "context_root", "base_ref"):
            if key in local and not isinstance(local[key], str):
                raise PolicyError(f"policy.local.{key} must be a string")
        if "allow_repo_scripts" in local and not isinstance(local["allow_repo_scripts"], bool):
            raise PolicyError("policy.local.allow_repo_scripts must be boolean")
    return policy


def build_policy(
    defaults: Dict[str, Any],
    *layers: Optional[Dict[str, Any]],
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    policy = copy.deepcopy(defaults)
    merged_layers: Dict[str, Any] = {}
    for layer in layers:
        if layer is None:
            continue
        if not isinstance(layer, dict):
            raise PolicyError("policy layer must be a JSON object")
        merged_layers = deep_merge(merged_layers, layer)
    if profile:
        profiles = _profiles_for(deep_merge(policy, merged_layers))
        if profile not in profiles:
            available = ", ".join(sorted(profiles)) or "none"
            raise PolicyError(f"unknown review profile {profile!r} (available: {available})")
        policy = deep_merge(policy, profiles[profile])
    policy = deep_merge(policy, merged_layers)
    if profile:
        policy["_profile"] = profile
    return validate_policy(policy)


def load_policy_layers(
    kit_root: Optional[Path] = None,
    user_config: Optional[Path] = None,
    repo_config: Optional[Path] = None,
    repo_override: Optional[Dict[str, Any]] = None,
    profile: Optional[str] = None,
    overrides: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    defaults = load_default_policy(kit_root)
    layers: List[Optional[Dict[str, Any]]] = []
    if user_config:
        user_path = Path(user_config)
        if user_path.exists():
            layers.append(load_policy_file(user_path))
    if repo_config:
        repo_path = Path(repo_config)
        if repo_path.exists():
            layers.append(load_policy_file(repo_path))
    if repo_override:
        layers.append(repo_override)
    if overrides:
        layers.append(overrides)
    return build_policy(defaults, *layers, profile=profile)


def load_context_policy(context_dir: Optional[Path] = None, kit_root: Optional[Path] = None) -> Dict[str, Any]:
    if context_dir:
        path = Path(context_dir) / "policy.json"
        if path.exists():
            return validate_policy(load_policy_file(path))
    return validate_policy(load_default_policy(kit_root))


def policy_for_meta(meta_path: Optional[Path] = None, kit_root: Optional[Path] = None) -> Dict[str, Any]:
    if meta_path is not None:
        context_dir = Path(meta_path).parent
        return load_context_policy(context_dir, kit_root=kit_root)
    return validate_policy(load_default_policy(kit_root))


def load_model_roster(policy: Dict[str, Any], overrides: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    models = policy.get("models") or {}
    roster: Dict[str, str] = {}
    for role in ROLE_ORDER:
        roster[role] = os.environ.get(ROLE_ENV_MAP[role]) or str(models.get(role) or "")
    if overrides:
        for role in ROLE_ORDER:
            if overrides.get(role):
                roster[role] = str(overrides[role])
    return roster


def infer_model_family(model: str, candidate_families: Iterable[str] = ()) -> str:
    """Infer a family when one configured family name appears in the selector.

    Kept as a display helper only; roster enforcement derives families from the
    explicit ``model_families`` mapping instead of substring inference.
    """
    m = (model or "").lower()
    for family in sorted({str(f) for f in candidate_families if f}, key=len, reverse=True):
        if family.lower() in m:
            return family
    return ""


def validate_roster(
    roster: Dict[str, str],
    families: Optional[Dict[str, str]] = None,
    policy: Optional[Dict[str, Any]] = None,
) -> None:
    effective = policy or validate_policy(load_default_policy())
    fam = dict(effective.get("families") or {})
    if families:
        fam.update(families)
    for role in ROLE_ORDER:
        if not roster.get(role):
            raise PolicyError(f"missing model for {role}")
    bases = {model_base(sel) for sel in roster.values() if sel}
    allowed = list(effective.get("allowed_model_bases") or [])
    if allowed:
        extra = sorted(bases - set(allowed))
        if extra:
            raise PolicyError(f"models are not in allowed_model_bases: {extra}")
    if effective.get("require_thinking_variant", True):
        for role, selector in roster.items():
            if "#" not in selector:
                raise PolicyError(f"model for {role} must select thinking variant (e.g. #high); got {selector!r}")
    model_families = effective.get("model_families") or {}
    for role, selector in roster.items():
        base = model_base(selector)
        actual = model_families.get(base)
        if not isinstance(actual, str) or not actual:
            raise PolicyError(
                f"model {selector!r} for role {role} has no policy.model_families mapping for base {base!r}"
            )
        declared = fam.get(role)
        if declared != actual:
            raise PolicyError(
                f"role {role} declares family {declared!r} but model {selector!r} belongs to family {actual!r}"
            )
    constraints = effective.get("role_constraints") or {}
    for pair in constraints.get("require_same_family", []):
        a, b = pair[0], pair[1]
        if fam.get(a) != fam.get(b):
            raise PolicyError(f"{a} and {b} must use the same family; got {fam.get(a)!r} vs {fam.get(b)!r}")
    for pair in constraints.get("require_different_family", []):
        a, b = pair[0], pair[1]
        if fam.get(a) == fam.get(b):
            raise PolicyError(f"{a} and {b} must use different families; both are {fam.get(a)!r}")
    for group in constraints.get("require_distinct_families", []):
        vals = [fam.get(role) for role in group]
        if len(set(vals)) != len(group):
            raise PolicyError(f"roles {group} must use distinct families; got {vals}")


def model_base(selector: str) -> str:
    return str(selector or "").split("#", 1)[0]


def role_family(policy: Dict[str, Any], role: str) -> str:
    return str((policy.get("families") or {}).get(role) or "")


def finder_roles(policy: Dict[str, Any]) -> List[str]:
    return [r for r in ("reviewer", "risk_reviewer") if r in ROLE_ORDER]


def finder_agent_ids(policy: Optional[Dict[str, Any]] = None) -> List[str]:
    return [ROLE_AGENT_IDS[r] for r in finder_roles(policy or {})]


def finder_families(policy: Dict[str, Any]) -> List[str]:
    return sorted({role_family(policy, r) for r in finder_roles(policy)})


def verifier_roles(policy: Dict[str, Any]) -> List[str]:
    """Verifier roles: the primary verifier plus configured critical verifiers."""
    roles = ["verifier", *critical_verifier_roles(policy)]
    return [role for role in dict.fromkeys(roles) if role in ROLE_ORDER]


def verifier_agent_ids(policy: Optional[Dict[str, Any]] = None) -> List[str]:
    roles = verifier_roles(policy or {})
    return [ROLE_AGENT_IDS[r] for r in roles]


def verifier_families(policy: Dict[str, Any]) -> List[str]:
    return [role_family(policy, r) for r in verifier_roles(policy)]


def critical_verifier_roles(policy: Dict[str, Any]) -> List[str]:
    roles = (policy.get("role_constraints") or {}).get("critical_verifier_roles")
    if isinstance(roles, list) and roles:
        return list(roles)
    return ["verifier", "verifier_critical"]


def role_label(policy: Dict[str, Any], role: str) -> str:
    return f"{ROLE_AGENT_IDS.get(role, role)} ({role_family(policy, role)} family, {(policy.get('models') or {}).get(role, '')})"


def model_summary_text(policy: Dict[str, Any]) -> str:
    return "\n".join(f"- {role}: `{(policy.get('models') or {}).get(role)}` ({role_family(policy, role)} family)"
                     for role in ROLE_ORDER)


def rule_enabled(policy: Dict[str, Any], name: str) -> bool:
    rule = (policy.get("rules") or {}).get(name) or {}
    return bool(rule.get("enabled", True))


def rule_config(policy: Dict[str, Any], name: str) -> Dict[str, Any]:
    return dict((policy.get("rules") or {}).get(name) or {})


def _normalize_rule_entries(policy: Dict[str, Any]) -> List[Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    for rule_id, rule in (policy.get("rules") or {}).items():
        if not isinstance(rule, dict) or not rule.get("enabled", True):
            continue
        entries.append({"id": rule_id, **rule})
    for extra in policy.get("extra_rules") or []:
        if isinstance(extra, dict) and extra.get("enabled", True):
            entries.append({"id": extra.get("id"), **extra})
    return entries


def minor_policy(policy: Dict[str, Any]) -> Dict[str, Any]:
    rule = rule_config(policy, "minor_findings")
    defaults = {
        "enabled": True,
        "severity": "minor",
        "max_per_pr": 5,
        "require_material_impact": True,
        "allowed_confidence": ["high", "medium"],
    }
    defaults.update(rule)
    return defaults


def minor_policy_text(policy: Dict[str, Any]) -> str:
    mp = minor_policy(policy)
    if not mp.get("enabled", True):
        return "Do not report Minor findings. Report only Critical and Major findings."
    cap = mp.get("max_per_pr", 5)
    confidence = ", ".join(mp.get("allowed_confidence") or ["high", "medium"])
    material = (
        "Only report Minor findings that are real, introduced by this PR, actionable, and have a concrete "
        "maintenance/correctness cost (a realistic future bug or confusion) or violate a documented repository rule. "
        "Do not report pure style/readability preferences, naming preferences, or optional hardening. "
        "If unsure a Minor is worth fixing, omit it."
        if mp.get("require_material_impact", True)
        else "Report only real, introduced, actionable Minor findings; omit speculative or preference-only comments."
    )
    return f"{material} Report at most {cap} Minor finding(s) total per PR; confidence must be one of: {confidence}."


def rules_text(policy: Dict[str, Any]) -> str:
    entries = _normalize_rule_entries(policy)
    if not entries:
        return "_No additional review rules are enabled._"
    lines = []
    for entry in entries:
        severity = str(entry.get("severity", "minor")).upper()
        category = entry.get("category", "Maintainability")
        guidance = str(entry.get("guidance") or entry.get("description") or "Follow repository policy.").strip()
        lines.append(f"- **{severity} · {category}** (`{entry.get('id')}`): {guidance}")
    return "\n".join(lines)


def severity_policy_text(policy: Dict[str, Any]) -> str:
    review = policy.get("review") or {}
    allowed = ", ".join(review.get("allowed_severities") or ["critical", "major", "minor"])
    blocking = ", ".join(review.get("blocking_severities") or ["critical", "major"])
    return (
        f"Allowed severities: {allowed}. Blocking severities: {blocking}. "
        "Use a blocking severity only for a concrete failure, regression, security issue, hard-rule violation, "
        "or material scope/blast-radius risk introduced or worsened by this PR. "
        "Minor findings are advisory and capped by policy. Never emit Trivial/Info findings.\n\n"
        + minor_policy_text(policy)
    )


def policy_prompt_text(policy: Dict[str, Any]) -> str:
    return (
        "### Active severity and Minor policy\n\n"
        + severity_policy_text(policy)
        + "\n\n### Active rules\n\n"
        + rules_text(policy)
    )


def limits(policy: Dict[str, Any]) -> Dict[str, Any]:
    return policy.get("limits") or {}


def max_changed_lines(policy: Dict[str, Any]) -> int:
    return int(limits(policy).get("max_changed_lines", 500))


def max_review_rounds(policy: Dict[str, Any]) -> int:
    return int(limits(policy).get("max_review_rounds", 3))


def max_review_batches(policy: Dict[str, Any]) -> int:
    return int(limits(policy).get("max_review_batches", 4))


def max_inline_comments(policy: Dict[str, Any]) -> int:
    return int(limits(policy).get("max_inline_comments", 40))


def rejected_label(policy: Dict[str, Any]) -> str:
    return str((policy.get("labels") or {}).get("rejected") or "opencode-review/rejected")


def skip_labels(policy: Dict[str, Any]) -> List[str]:
    labels = (policy.get("labels") or {}).get("skip")
    return list(labels) if isinstance(labels, list) else []
