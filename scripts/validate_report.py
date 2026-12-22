#!/usr/bin/env python3
"""Extract, normalize, validate, and policy-enforce a review report.

All severities, limits, rule severities/categories, verification roles,
Minor caps, and fingerprints are driven by the layered review policy. The
agent output is untrusted text; this module extracts JSON, enforces schema
and cross-family verification, filters/caps advisory minors, adds deterministic
policy blockers, and fills the implementer prompt when blocked.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import review_policy as rp

SEVERITIES = ("critical", "major", "minor")
SEVERITY_RANK = {"critical": 0, "major": 1, "minor": 2}
BLOCKING = {"critical", "major"}
DROP_SEVERITIES = {"trivial", "info", "informational", "nit", "nitpick"}
CATEGORIES = {
    "security": "Security & Privacy",
    "security & privacy": "Security & Privacy",
    "stability": "Stability & Availability",
    "stability & availability": "Stability & Availability",
    "data integrity": "Data Integrity & Integration",
    "data integrity & integration": "Data Integrity & Integration",
    "functional correctness": "Functional Correctness",
    "correctness": "Functional Correctness",
    "performance": "Performance & Scalability",
    "performance & scalability": "Performance & Scalability",
    "maintainability": "Maintainability",
    "maintainability & code quality": "Maintainability",
    "simplicity": "Simplicity & Scope",
    "simplicity & scope": "Simplicity & Scope",
    "scope": "Simplicity & Scope",
    "design": "Simplicity & Scope",
}
RISK_LEVELS = ("minimal", "low", "moderate", "high", "critical")
BLAST_LEVELS = ("low", "medium", "high", "critical")
YES_NO_PARTIAL = ("yes", "no", "partially")
_DEFAULT_POLICY = rp.validate_policy(rp.load_default_policy())


class ReportValidationError(ValueError):
    pass


def _compact(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def extract_json_object(text: str) -> Dict[str, Any]:
    """Extract a JSON object from raw model output (whole text or fenced block)."""
    if not text or not text.strip():
        raise ReportValidationError("empty model output")
    stripped = text.strip()
    candidates: List[str] = [stripped]
    blocks = re.findall(r"```(?:json)?\s*\n(.*?)```", text, flags=re.DOTALL | re.IGNORECASE)
    candidates.extend(reversed(blocks))
    for cand in candidates:
        try:
            value = json.loads(cand)
            if isinstance(value, dict) and "findings" in value:
                return value
        except json.JSONDecodeError:
            pass
    best: Optional[Dict[str, Any]] = None
    for match in re.finditer(r"\{", text):
        start = match.start()
        depth = 0
        in_str = False
        esc = False
        for idx in range(start, len(text)):
            ch = text[idx]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    chunk = text[start:idx + 1]
                    try:
                        value = json.loads(chunk)
                        if isinstance(value, dict) and "findings" in value:
                            if best is None or len(chunk) > len(_compact(best)):
                                best = value
                    except json.JSONDecodeError:
                        pass
                    break
    if best is not None:
        return best
    raise ReportValidationError("could not find a valid JSON review object with a 'findings' field")


def _fingerprint_fields(dedupe: Optional[Dict[str, Any]] = None) -> List[str]:
    cfg = dedupe if isinstance(dedupe, dict) else ((_DEFAULT_POLICY.get("review") or {}).get("dedupe") or {})
    fields = cfg.get("fingerprint_fields") or ["path", "category", "symbol"]
    return [str(f) for f in fields]


def normalize_fingerprint(
    value: Any,
    path: str,
    category: str,
    title: str,
    symbol: str = "",
    dedupe: Optional[Dict[str, Any]] = None,
) -> str:
    if isinstance(value, str):
        v = value.strip().lower()
        if re.fullmatch(r"[a-f0-9]{8,40}", v):
            return v
    normalized_title = re.sub(r"\s+", " ", title.strip().lower())
    normalized_symbol = re.sub(r"\s+", "", symbol.strip().lower())
    parts: List[str] = []
    for field in _fingerprint_fields(dedupe):
        if field == "path":
            parts.append(path.strip())
        elif field == "category":
            parts.append(category.strip())
        elif field == "title":
            parts.append(normalized_title)
        elif field == "symbol":
            parts.append(normalized_symbol or normalized_title)
        else:
            parts.append(str(field))
    raw = "|".join(parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def policy_fingerprint(reason: str) -> str:
    return hashlib.sha1(f"policy|{reason}".encode("utf-8")).hexdigest()[:16]


def _norm_enum(value: Any, allowed: Iterable[str], default: Optional[str] = None) -> Optional[str]:
    if isinstance(value, str):
        v = value.strip().lower()
        if v in allowed:
            return v
    return default


def _norm_category(value: Any, policy: Optional[Dict[str, Any]] = None) -> str:
    policy = policy or _DEFAULT_POLICY
    categories = list((policy.get("review") or {}).get("category_order") or [])
    if isinstance(value, str):
        v = value.strip()
        if v in categories:
            return v
        key = v.lower()
        mapped = CATEGORIES.get(key)
        if mapped in categories:
            return mapped
        for cat in categories:
            if cat.lower() == key:
                return cat
    return "Maintainability" if "Maintainability" in categories else (categories[0] if categories else "Maintainability")


def _as_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v) for v in value if v is not None]
    return [str(value)]


def _as_text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _family_for_verifier_id(agent_id: str, policy: Dict[str, Any]) -> str:
    role = rp.AGENT_ROLE_BY_ID.get(agent_id)
    if not role:
        return ""
    return rp.role_family(policy, role)


def _finding_family(f: Dict[str, Any], policy: Dict[str, Any]) -> Tuple[str, str]:
    reviewer = _as_text(f.get("reviewer"), "reviewer-unknown")
    family = _as_text(f.get("reviewer_family"))
    role = rp.AGENT_ROLE_BY_ID.get(reviewer)
    if role and not family:
        family = rp.role_family(policy, role)
    return reviewer, family


def normalize_finding(
    raw: Dict[str, Any],
    idx: int,
    default_reviewer: str = "",
    policy: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    policy = policy or _DEFAULT_POLICY
    if not isinstance(raw, dict):
        return None
    review_cfg = policy.get("review") or {}
    allowed = list(review_cfg.get("allowed_severities") or SEVERITIES)
    drop = set(review_cfg.get("ignored_severities") or DROP_SEVERITIES)
    sev_raw = _as_text(raw.get("severity")).lower()
    if sev_raw in drop:
        return None
    sev = rp.SEVERITY_ALIASES.get(sev_raw, sev_raw)
    if sev not in allowed:
        return None
    title = _as_text(raw.get("title")) or _as_text(raw.get("summary")) or f"Finding {idx}"
    path = _as_text(raw.get("path"))
    while path.startswith("./"):
        path = path[2:]
    if path == ".":
        path = ""
    symbol = _as_text(raw.get("symbol"))
    line_val = raw.get("line")
    line: Optional[int] = None
    if isinstance(line_val, (int, float)) and not isinstance(line_val, bool):
        line = int(line_val)
    elif isinstance(line_val, str) and line_val.strip().isdigit():
        line = int(line_val.strip())
    start_line_val = raw.get("start_line")
    start_line: Optional[int] = None
    if isinstance(start_line_val, (int, float)) and not isinstance(start_line_val, bool):
        start_line = int(start_line_val)
    side = _as_text(raw.get("side"), "RIGHT").upper()
    if side not in ("RIGHT", "LEFT"):
        side = "RIGHT"
    category = _norm_category(raw.get("category"), policy)
    reviewer, family = _finding_family(raw, policy)
    if not reviewer or reviewer == "reviewer-unknown":
        reviewer = default_reviewer or reviewer
    why = _as_text(raw.get("why")) or _as_text(raw.get("description"))
    trigger = _as_text(raw.get("trigger")) or _as_text(raw.get("scenario"))
    suggestion = _as_text(raw.get("suggestion")) or _as_text(raw.get("fix"))
    evidence = _as_list(raw.get("evidence"))
    if not evidence and _as_text(raw.get("evidence")):
        evidence = [_as_text(raw.get("evidence"))]
    dedupe = review_cfg.get("dedupe") or {}
    fp = normalize_fingerprint(raw.get("fingerprint"), path, category, title, symbol, dedupe)
    confirmation = raw.get("verification") if isinstance(raw.get("verification"), dict) else {}
    verifiers = list(dict.fromkeys(_as_list(confirmation.get("verifiers"))))
    verifier_families = list(dict.fromkeys(_as_list(confirmation.get("verifier_families"))))
    if verifiers and not verifier_families:
        for vid in verifiers:
            fam = _family_for_verifier_id(vid, policy)
            if fam and fam not in verifier_families:
                verifier_families.append(fam)
    verdict: Dict[str, Any] = {
        "id": idx,
        "fingerprint": fp,
        "severity": sev,
        "category": category,
        "title": title,
        "path": path,
        "line": line,
        "start_line": start_line,
        "side": side,
        "why": why,
        "trigger": trigger,
        "evidence": evidence,
        "suggestion": suggestion,
        "confidence": _as_text(raw.get("confidence"), "medium").lower(),
        "reviewer": reviewer,
        "reviewer_family": family,
        "verification": {
            "status": _as_text(confirmation.get("status"), "confirmed").lower(),
            "verifiers": verifiers,
            "verifier_families": verifier_families,
            "notes": _as_text(confirmation.get("notes")),
        },
        "source": _as_text(raw.get("source"), "model"),
    }
    if symbol:
        verdict["symbol"] = symbol
    return verdict


def validate_design_answers(answers: Any) -> Dict[str, Any]:
    a = answers if isinstance(answers, dict) else {}
    pr_length = a.get("pr_length") if isinstance(a.get("pr_length"), dict) else {}
    complexity = a.get("complexity") if isinstance(a.get("complexity"), dict) else {}
    sec = a.get("security_by_default") if isinstance(a.get("security_by_default"), dict) else {}
    golden = a.get("golden_rule") if isinstance(a.get("golden_rule"), dict) else {}
    return {
        "pr_length": {
            "needed": _norm_enum(pr_length.get("needed"), YES_NO_PARTIAL, "yes"),
            "reason": _as_text(pr_length.get("reason")),
            "split_plan": _as_text(pr_length.get("split_plan")),
        },
        "complexity": {
            "needed": _norm_enum(complexity.get("needed"), YES_NO_PARTIAL, "yes"),
            "reason": _as_text(complexity.get("reason")),
            "simpler_alternative": _as_text(complexity.get("simpler_alternative")),
        },
        "security_by_default": {
            "status": _norm_enum(sec.get("status"), ("yes", "partial", "no"), "partial"),
            "follow_up_patch_needed": _norm_enum(
                sec.get("follow_up_patch_needed"), ("none", "recommended", "required"), "none"
            ),
            "is_it_necessary": _norm_enum(sec.get("is_it_necessary"), YES_NO_PARTIAL, "no"),
            "reason": _as_text(sec.get("reason")),
        },
        "golden_rule": {
            "meets": _norm_enum(golden.get("meets"), YES_NO_PARTIAL, "partially"),
            "statement": _as_text(golden.get("statement")),
            "biggest_gap": _as_text(golden.get("biggest_gap")),
            "recommendation": _as_text(golden.get("recommendation")),
        },
    }


def validate_blast_radius(raw: Any) -> Dict[str, Any]:
    b = raw if isinstance(raw, dict) else {}
    return {
        "level": _norm_enum(b.get("level"), BLAST_LEVELS, "medium"),
        "summary": _as_text(b.get("summary")),
        "changed_components": _as_list(b.get("changed_components")),
        "direct_dependents": _as_list(b.get("direct_dependents")),
        "affected_flows": _as_list(b.get("affected_flows")),
        "test_coverage": _as_text(b.get("test_coverage")),
        "sensitive_surfaces": _as_list(b.get("sensitive_surfaces")),
        "reversibility": _norm_enum(b.get("reversibility"), ("easy", "moderate", "hard"), "moderate"),
        "uncertainty": _as_text(b.get("uncertainty")),
        "can_be_lower": _norm_enum(b.get("can_be_lower"), YES_NO_PARTIAL, "no"),
        "reduction_plan": _as_text(b.get("reduction_plan")),
    }


def validate_merge_risk(raw: Any) -> Dict[str, Any]:
    m = raw if isinstance(raw, dict) else {}
    return {
        "level": _norm_enum(m.get("level"), RISK_LEVELS, "moderate"),
        "summary": _as_text(m.get("summary")),
        "drivers": _as_list(m.get("drivers")),
        "needs_to_be_this_high": _norm_enum(m.get("needs_to_be_this_high"), YES_NO_PARTIAL, "yes"),
        "reasoning": _as_text(m.get("reasoning")),
        "lower_risk_alternative": _as_text(m.get("lower_risk_alternative")),
    }


def normalize_summary(raw: Any) -> Dict[str, Any]:
    s = raw if isinstance(raw, dict) else {}
    return {
        "walkthrough": _as_text(s.get("walkthrough")),
        "purpose": _as_text(s.get("purpose")),
        "single_purpose": bool(s.get("single_purpose", True)),
        "intent_conformance": _norm_enum(s.get("intent_conformance"), ("yes", "partial", "no", "unknown"), "unknown"),
        "intent_notes": _as_text(s.get("intent_notes")),
    }


def _policy_blocker(
    title: str,
    category: str,
    severity: str,
    why: str,
    trigger: str,
    evidence: List[str],
    suggestion: str,
) -> Dict[str, Any]:
    return {
        "id": 0,
        "fingerprint": policy_fingerprint(title),
        "severity": severity,
        "category": category,
        "title": title,
        "path": "",
        "line": None,
        "start_line": None,
        "side": "RIGHT",
        "why": why,
        "trigger": trigger,
        "evidence": evidence,
        "suggestion": suggestion,
        "confidence": "high",
        "reviewer": "policy",
        "reviewer_family": "policy",
        "verification": {
            "status": "confirmed", "verifiers": ["policy"],
            "verifier_families": ["policy"], "notes": "Deterministic policy check",
        },
        "source": "policy",
    }


def _has_line_limit_finding(findings: List[Dict[str, Any]], max_lines: int) -> bool:
    """True when a finding already reports the changed-line limit.

    Model findings may word the limit differently ("hard limit", "cap"), so match
    on the limit number plus limit wording, or on the deterministic policy
    fingerprint. This keeps the policy blocker from duplicating a model blocker.
    """
    policy_title = f"PR exceeds the {max_lines} changed-line limit"
    policy_fp = policy_fingerprint(policy_title)
    number_rx = re.compile(rf"\b{max_lines}\b")
    wording_rx = re.compile(r"(?:changed[-\s]?line|line)[-\s]*(?:hard[-\s]*)?(?:limit|cap)")
    for f in findings:
        if f.get("fingerprint") == policy_fp:
            return True
        title = str(f.get("title") or "").lower()
        if number_rx.search(title) and wording_rx.search(title):
            return True
    return False


def serialize_blocking_reasons(
    findings: List[Dict[str, Any]],
    merge_risk: Dict[str, Any],
    design: Dict[str, Any],
    pr_length_exceeded: bool,
    max_lines: int,
    policy: Optional[Dict[str, Any]] = None,
) -> Tuple[List[str], List[Dict[str, Any]]]:
    """Return (reasons, possibly augmented findings) ensuring blockers are explicit."""
    policy = policy or _DEFAULT_POLICY
    configured_blocking = (policy.get("review") or {}).get("blocking_severities")
    blocking = set(configured_blocking) if isinstance(configured_blocking, list) else set(BLOCKING)
    reasons: List[str] = []
    augmented = list(findings)

    def has_blocker(category: Optional[str] = None) -> bool:
        for f in augmented:
            if f["severity"] not in blocking:
                continue
            if category is None or f["category"] == category:
                return True
        return False

    limit_rule = rp.rule_config(policy, "changed_line_limit")
    if pr_length_exceeded:
        reasons.append(f"PR exceeds the {max_lines} changed-line limit")
        if not _has_line_limit_finding(augmented, max_lines):
            augmented.append(_policy_blocker(
                f"PR exceeds the {max_lines} changed-line limit",
                limit_rule.get("category", "Simplicity & Scope"),
                limit_rule.get("severity", "major"),
                f"The script counted more than {max_lines} changed lines (additions + deletions, excluding generated/lock/vendored files). A PR must be single-purpose and stay within the limit.",
                "Any PR above the limit cannot be reviewed safely in one piece and must be split.",
                [f"Changed-line count exceeds {max_lines}; see meta.json"],
                "Split into focused, stacked or vertical PRs that each stay under the limit and serve one purpose.",
            ))
    merge_rule = rp.rule_config(policy, "merge_risk")
    merge_levels = set(merge_rule.get("blocking_levels") or ["high", "critical"])
    if merge_rule.get("enabled", True) and merge_risk["level"] in merge_levels and not has_blocker():
        reasons.append(f"Merge risk is {merge_risk['level']}")
        augmented.append(_policy_blocker(
            f"Merge risk is {merge_risk['level']}",
            merge_rule.get("category", "Simplicity & Scope"),
            merge_rule.get("severity", "major"),
            merge_risk.get("summary") or f"Merge risk is rated {merge_risk['level']}.",
            "Merging as-is may cause a serious failure.",
            merge_risk.get("drivers") or ["See merge risk assessment"],
            merge_risk.get("lower_risk_alternative") or "Resolve the blocking findings or choose the lower-risk design.",
        ))
    sec_rule = rp.rule_config(policy, "security_by_default")
    sec = design["security_by_default"]
    sec_statuses = set(sec_rule.get("blocking_statuses") or ["no"])
    sec_follow = set(sec_rule.get("blocking_follow_up") or ["required"])
    if (sec_rule.get("enabled", True) and (sec["status"] in sec_statuses or sec["follow_up_patch_needed"] in sec_follow)
            and not has_blocker(sec_rule.get("category", "Security & Privacy"))):
        reasons.append("Security is not handled by default / a required follow-up patch is needed")
        augmented.append(_policy_blocker(
            "Required security baseline is missing",
            sec_rule.get("category", "Security & Privacy"),
            sec_rule.get("severity", "major"),
            sec.get("reason") or "Security is not handled by default and a required follow-up patch is needed.",
            "The PR can ship with a baseline security gap unless fixed before merge.",
            ["See security-by-default assessment"],
            "Handle security by default in this PR rather than deferring a necessary patch.",
        ))
    return reasons, augmented


def fallback_implementer_prompt(report: Dict[str, Any], max_lines: int,
                                blocking: Optional[set] = None) -> str:
    blocking = blocking or set(BLOCKING)
    blockers = [f for f in report["findings"] if f["severity"] in blocking]
    lines = [
        f"You are updating PR #{report['pr']['number']} ({report['pr'].get('title') or 'untitled'}).",
        f"Goal: {report['summary'].get('purpose') or report['summary'].get('walkthrough') or 'deliver the requested change'}.",
        "",
        "Hard constraints:",
        f"- One purpose per PR; keep it at or below {max_lines} changed lines (split if needed).",
        "- Golden rule: simplest, most reliable, cleanest, most readable code for the most value.",
        "- Minimize blast radius and merge risk; handle security by default (no necessary follow-up patch).",
        "- Do not ask the reviewer to run tests/linters; CI owns them. Keep CI green.",
        "",
        "Fix these blocking issues in order:",
    ]
    for i, f in enumerate(blockers[:10], 1):
        loc = f"{f['path']}:{f['line']}" if f.get("path") and f.get("line") else (f.get("path") or "PR-level")
        lines.append(f"{i}. [{f['severity'].upper()}][{f['category']}] {loc} — {f['title']}: {f.get('why', '')[:300]}")
        if f.get("suggestion"):
            lines.append(f"   Fix: {f['suggestion'][:300]}")
    split_plan = report["design_answers"]["pr_length"].get("split_plan")
    if split_plan:
        lines.extend(["", f"Split/simplify plan: {split_plan}"])
    simpler = report["design_answers"]["complexity"].get("simpler_alternative")
    if simpler:
        lines.extend(["", f"Simpler design: {simpler}"])
    lines.extend([
        "",
        "Do not: add unrelated changes, increase scope, hide changes from the diff, or weaken tests.",
        "Definition of done: all blocking findings fixed, PR single-purpose and within the line limit, CI green, and the design questions answered in the PR.",
    ])
    return "\n".join(lines)


def _validate_model_verification(
    finding: Dict[str, Any],
    policy: Dict[str, Any],
) -> None:
    review = policy.get("review") or {}
    finder_roles = rp.finder_roles(policy)
    finder_ids = {rp.ROLE_AGENT_IDS[r]: r for r in finder_roles}
    reviewer = finding.get("reviewer") or ""
    role = finder_ids.get(reviewer)
    if role is None:
        raise ReportValidationError(
            f"finding {finding['fingerprint']} must be proposed by a configured finder reviewer "
            f"({', '.join(sorted(finder_ids))}); got {reviewer!r}"
        )
    expected_family = rp.role_family(policy, role)
    if finding.get("reviewer_family") and finding["reviewer_family"] != expected_family:
        raise ReportValidationError(
            f"finding {finding['fingerprint']} reviewer_family {finding['reviewer_family']!r} "
            f"does not match configured family {expected_family!r} for {reviewer}"
        )
    finding["reviewer_family"] = expected_family
    v = finding["verification"]
    if v.get("status") != "confirmed":
        raise ReportValidationError(f"finding {finding['fingerprint']} is not confirmed: {v.get('status')}")
    verifier_roles = rp.verifier_roles(policy)
    allowed_vids = {rp.ROLE_AGENT_IDS[r]: r for r in verifier_roles}
    verifiers = list(v.get("verifiers") or [])
    if not verifiers:
        raise ReportValidationError(f"finding {finding['fingerprint']} has no verifier ids")
    unknown = sorted(set(verifiers) - set(allowed_vids))
    if unknown:
        raise ReportValidationError(
            f"finding {finding['fingerprint']} uses unknown verifier ids {unknown}; allowed: {sorted(allowed_vids)}"
        )
    expected_families = {rp.role_family(policy, allowed_vids[vid]) for vid in verifiers}
    if expected_family in expected_families:
        raise ReportValidationError(
            f"finding {finding['fingerprint']} verifier families must differ from finder family {expected_family!r}"
        )
    declared = set(v.get("verifier_families") or [])
    if declared and declared != expected_families:
        raise ReportValidationError(
            f"finding {finding['fingerprint']} verifier_families {sorted(declared)} do not match configured "
            f"role families {sorted(expected_families)}"
        )
    if not declared:
        v["verifier_families"] = sorted(expected_families)
    min_by_sev = ((review.get("verification") or {}).get("min_verifiers") or {})
    min_verifiers = int(min_by_sev.get(finding["severity"], 1))
    if len(set(verifiers)) < min_verifiers:
        raise ReportValidationError(
            f"finding {finding['fingerprint']} requires at least {min_verifiers} verifier(s); got {verifiers}"
        )
    if finding["severity"] == "critical":
        required_roles = rp.critical_verifier_roles(policy)
        required_ids = [rp.ROLE_AGENT_IDS[r] for r in required_roles]
        missing = [vid for vid in required_ids if vid not in verifiers]
        if missing:
            raise ReportValidationError(
                f"critical finding {finding['fingerprint']} requires confirmation from configured critical "
                f"verifier roles {required_roles} (missing {missing})"
            )
        families = {rp.role_family(policy, allowed_vids[vid]) for vid in verifiers}
        if len(families) < len(set(rp.critical_verifier_roles(policy))):
            raise ReportValidationError(
                f"critical finding {finding['fingerprint']} requires distinct non-finder verifier families; got {sorted(families)}"
            )


def _apply_minor_policy(findings: List[Dict[str, Any]], policy: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], int]:
    mp = rp.minor_policy(policy)
    minor_sev = mp.get("severity", "minor")
    if not mp.get("enabled", True):
        kept = [f for f in findings if f["severity"] != minor_sev]
        return kept, len(findings) - len(kept)
    allowed_conf = {c.lower() for c in (mp.get("allowed_confidence") or ["high", "medium"])}
    material = bool(mp.get("require_material_impact", True))
    kept: List[Dict[str, Any]] = []
    minors: List[Dict[str, Any]] = []
    dropped = 0
    for f in findings:
        if f["severity"] != minor_sev:
            kept.append(f)
            continue
        if f.get("confidence", "").lower() not in allowed_conf:
            dropped += 1
            continue
        if material and not (f.get("why") and f.get("trigger") and f.get("evidence") and f.get("suggestion")):
            dropped += 1
            continue
        minors.append(f)
    minor_cap = int(mp.get("max_per_pr", 5))
    if minor_cap >= 0 and len(minors) > minor_cap:
        rank = {"high": 0, "medium": 1, "low": 2}
        dropped += len(minors) - minor_cap
        minors = sorted(minors, key=lambda f: (rank.get(f.get("confidence", "medium"), 1),))[:minor_cap]
    # Restore stable original order after selecting top-confidence minors.
    order = {id(f): i for i, f in enumerate(findings)}
    kept.extend(sorted(minors, key=lambda f: order.get(id(f), 0)))
    kept.sort(key=lambda f: order.get(id(f), 0))
    return kept, dropped


def validate_report(
    report: Dict[str, Any],
    meta: Dict[str, Any],
    max_lines: Optional[int] = None,
    policy: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    policy = policy or _DEFAULT_POLICY
    if not isinstance(report, dict):
        raise ReportValidationError("report must be a JSON object")
    findings_raw = report.get("findings")
    if not isinstance(findings_raw, list):
        raise ReportValidationError("report.findings must be a list")

    findings: List[Dict[str, Any]] = []
    seen_fp: set[str] = set()
    for i, raw in enumerate(findings_raw):
        f = normalize_finding(raw, i, policy=policy)
        if not f:
            continue
        fp = f["fingerprint"]
        if fp in seen_fp:
            for existing in findings:
                if existing["fingerprint"] == fp:
                    for ev in f["evidence"]:
                        if ev not in existing["evidence"]:
                            existing["evidence"].append(ev)
                    # A deduped duplicate must never downgrade the finding: keep
                    # the most severe version and its verification/confidence.
                    if (SEVERITY_RANK.get(f["severity"], len(SEVERITY_RANK))
                            < SEVERITY_RANK.get(existing["severity"], len(SEVERITY_RANK))):
                        existing.update({
                            "severity": f["severity"],
                            "title": f["title"],
                            "why": f["why"],
                            "trigger": f["trigger"],
                            "suggestion": f["suggestion"],
                            "confidence": f["confidence"],
                            "reviewer": f["reviewer"],
                            "reviewer_family": f["reviewer_family"],
                            "verification": f["verification"],
                        })
                    break
            continue
        seen_fp.add(fp)
        findings.append(f)

    for f in findings:
        if f.get("source") == "policy":
            continue
        _validate_model_verification(f, policy)

    findings, minor_dropped = _apply_minor_policy(findings, policy)

    summary = normalize_summary(report.get("summary"))
    blast = validate_blast_radius(report.get("blast_radius"))
    merge = validate_merge_risk(report.get("merge_risk"))
    design = validate_design_answers(report.get("design_answers"))
    report_policy = report.get("policy") if isinstance(report.get("policy"), dict) else {}

    changed_lines = meta.get("changed_lines") or {}
    counted = int(changed_lines.get("counted", 0) or 0)
    policy_max = rp.max_changed_lines(policy)
    # An explicit --max-lines may tighten the policy cap but never raise it.
    hard_max = min(int(max_lines), policy_max) if max_lines is not None else policy_max
    limit_enabled = rp.rule_enabled(policy, "changed_line_limit")
    pr_length_exceeded = limit_enabled and (counted > hard_max or bool(report_policy.get("pr_length_exceeded")))

    if pr_length_exceeded:
        design["pr_length"]["needed"] = "no"
        if not design["pr_length"].get("split_plan"):
            design["pr_length"]["split_plan"] = (
                f"Split this PR into single-purpose stacked/vertical PRs so each has <= {hard_max} counted changed lines."
            )
        reason = design["pr_length"].get("reason") or ""
        marker = f"Exceeds the {hard_max}-line limit"
        if marker.lower() not in reason.lower():
            design["pr_length"]["reason"] = (reason + " " if reason else "") + f"{marker} ({counted} counted changed lines)."

    reasons, findings = serialize_blocking_reasons(
        findings, merge, design, pr_length_exceeded, hard_max, policy
    )
    for i, f in enumerate(findings):
        f["id"] = i

    configured_blocking = (policy.get("review") or {}).get("blocking_severities")
    blocking = set(configured_blocking) if isinstance(configured_blocking, list) else set(BLOCKING)
    blocking_findings = [f for f in findings if f["severity"] in blocking]
    blocked = bool(blocking_findings) or bool(reasons)
    verdict_reason_parts = []
    if blocking_findings:
        c = sum(1 for f in blocking_findings if f["severity"] == "critical")
        m = sum(1 for f in blocking_findings if f["severity"] == "major")
        verdict_reason_parts.append(f"{c} critical, {m} major finding(s)")
    for r in reasons:
        if r not in verdict_reason_parts:
            verdict_reason_parts.append(r)
    verdict_reason = "; ".join(verdict_reason_parts) if verdict_reason_parts else "No blocking findings"

    implementer_prompt = _as_text(report.get("implementer_prompt"))
    pr_obj = report.get("pr") if isinstance(report.get("pr"), dict) else {}
    pr_number = int(meta.get("pr_number") or pr_obj.get("number") or 0)
    head_sha = _as_text(meta.get("head_sha")) or _as_text(pr_obj.get("head_sha"))
    base_sha = _as_text(meta.get("base_sha")) or _as_text(pr_obj.get("base_sha"))
    title = _as_text(meta.get("title")) or _as_text(pr_obj.get("title"))

    result: Dict[str, Any] = {
        "schema_version": "1.0",
        "pr": {"number": pr_number, "head_sha": head_sha, "base_sha": base_sha, "title": title},
        "summary": summary,
        "blast_radius": blast,
        "merge_risk": merge,
        "design_answers": design,
        "findings": findings,
        "policy": {
            "pr_length_exceeded": pr_length_exceeded,
            "max_changed_lines": hard_max,
            "changed_lines": changed_lines,
            "minor_dropped": minor_dropped,
        },
        "verdict": {
            "status": "blocked" if blocked else "pass",
            "blocking_count": len(blocking_findings),
            "blocking_reason": verdict_reason,
        },
        "implementer_prompt": implementer_prompt,
    }
    if blocked and not result["implementer_prompt"]:
        result["implementer_prompt"] = fallback_implementer_prompt(result, hard_max, blocking)
    if pr_length_exceeded and result["implementer_prompt"] and str(hard_max) not in result["implementer_prompt"]:
        result["implementer_prompt"] += (
            f"\n\nHard limit: this PR exceeds the {hard_max} changed-line cap ({counted} counted); split it before re-review."
        )
    return result


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Validate and normalize a review report")
    ap.add_argument("--report", required=True, help="Raw model output text/JSON or JSON file")
    ap.add_argument("--meta", required=True, help="Context meta.json")
    ap.add_argument("--out", required=True, help="Where to write the normalized report JSON")
    ap.add_argument("--max-lines", type=int, default=None)
    args = ap.parse_args(argv)

    raw_path = Path(args.report)
    raw_text = raw_path.read_text(encoding="utf-8", errors="replace")
    try:
        raw_obj = json.loads(raw_text)
        if not (isinstance(raw_obj, dict) and "findings" in raw_obj):
            raw_obj = extract_json_object(raw_text)
    except json.JSONDecodeError:
        raw_obj = extract_json_object(raw_text)
    meta_path = Path(args.meta)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    policy = rp.policy_for_meta(meta_path)
    result = validate_report(raw_obj, meta, max_lines=args.max_lines, policy=policy)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Validated report: status={result['verdict']['status']} findings={len(result['findings'])} "
          f"blocking={result['verdict']['blocking_count']}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ReportValidationError, rp.PolicyError) as exc:
        print(f"Report validation failed: {exc}", file=sys.stderr)
        sys.exit(2)
