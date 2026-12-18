#!/usr/bin/env python3
"""Extract, normalize, validate, and policy-enforce a review report.

The agent output is untrusted text; this module extracts the JSON object,
validates the contract, enforces deterministic rules (500-line limit,
cross-family verification, allowed severities), and fills the implementer
prompt when blocking findings exist.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

SEVERITIES = ("critical", "major", "minor")
BLOCKING = {"critical", "major"}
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
FAMILY_BY_PREFIX = {
    "reviewer-muse": "muse",
    "risk-reviewer": "muse",
    "verifier-deepseek": "deepseek",
    "verifier-subq": "subq",
    "lead-reviewer": "deepseek",
    "review-orchestrator": "subq",
}
REQUIRED_FINDER_FAMILY = "muse"
ALLOWED_VERIFIER_FAMILIES = {"deepseek", "subq"}
RISK_LEVELS = ("minimal", "low", "moderate", "high", "critical")
BLAST_LEVELS = ("low", "medium", "high", "critical")
YES_NO_PARTIAL = ("yes", "no", "partially")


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
    # fenced code blocks (prefer the last ```json or ``` block)
    blocks = re.findall(r"```(?:json)?\s*\n(.*?)```", text, flags=re.DOTALL | re.IGNORECASE)
    candidates.extend(reversed(blocks))
    for cand in candidates:
        try:
            value = json.loads(cand)
            if isinstance(value, dict) and "findings" in value:
                return value
        except json.JSONDecodeError:
            pass
    # scan for the largest balanced JSON object containing "findings"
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


def normalize_fingerprint(value: Any, path: str, category: str, title: str) -> str:
    if isinstance(value, str):
        v = value.strip().lower()
        if re.fullmatch(r"[a-f0-9]{8,40}", v):
            return v
    normalized_title = re.sub(r"\s+", " ", title.strip().lower())
    raw = f"{path}|{category}|{normalized_title}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def policy_fingerprint(reason: str) -> str:
    return hashlib.sha1(f"policy|{reason}".encode("utf-8")).hexdigest()[:16]


def _norm_enum(value: Any, allowed: Iterable[str], default: Optional[str] = None) -> Optional[str]:
    if isinstance(value, str):
        v = value.strip().lower()
        if v in allowed:
            return v
    return default


def _norm_category(value: Any) -> str:
    if isinstance(value, str):
        v = value.strip()
        if v in CATEGORIES.values():
            return v
        key = v.lower()
        if key in CATEGORIES:
            return CATEGORIES[key]
    return "Maintainability"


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


def _finding_family(f: Dict[str, Any]) -> Tuple[str, str]:
    reviewer = _as_text(f.get("reviewer"), "reviewer-unknown")
    family = _as_text(f.get("reviewer_family"))
    if not family:
        family = FAMILY_BY_PREFIX.get(reviewer, "")
    return reviewer, family


def normalize_finding(raw: Dict[str, Any], idx: int, default_reviewer: str = "") -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    sev_raw = _as_text(raw.get("severity")).lower()
    if sev_raw in DROP_SEVERITIES:
        return None
    sev = SEVERITY_ALIASES.get(sev_raw) or _norm_enum(sev_raw, SEVERITIES)
    if not sev:
        return None
    title = _as_text(raw.get("title")) or _as_text(raw.get("summary")) or f"Finding {idx}"
    path = _as_text(raw.get("path"))
    path = path.lstrip("./") if path not in ("", ".") else ""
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
    category = _norm_category(raw.get("category"))
    reviewer, family = _finding_family(raw)
    if not reviewer or reviewer == "reviewer-unknown":
        reviewer = default_reviewer or reviewer
    why = _as_text(raw.get("why")) or _as_text(raw.get("description"))
    trigger = _as_text(raw.get("trigger")) or _as_text(raw.get("scenario"))
    suggestion = _as_text(raw.get("suggestion")) or _as_text(raw.get("fix"))
    evidence = _as_list(raw.get("evidence"))
    if not evidence and _as_text(raw.get("evidence")):
        evidence = [_as_text(raw.get("evidence"))]
    fp = normalize_fingerprint(raw.get("fingerprint"), path, category, title)
    confirmation = raw.get("verification") if isinstance(raw.get("verification"), dict) else {}
    verifiers = _as_list(confirmation.get("verifiers"))
    verifier_families = _as_list(confirmation.get("verifier_families"))
    if verifiers and not verifier_families:
        for v in verifiers:
            fam = FAMILY_BY_PREFIX.get(v)
            if fam and fam not in verifier_families:
                verifier_families.append(fam)
    # Deduplicate while preserving order.
    verifiers = list(dict.fromkeys(verifiers))
    verifier_families = list(dict.fromkeys(verifier_families))
    finding: Dict[str, Any] = {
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
    return finding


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


def serialize_blocking_reasons(
    findings: List[Dict[str, Any]],
    merge_risk: Dict[str, Any],
    design: Dict[str, Any],
    pr_length_exceeded: bool,
    max_lines: int,
) -> Tuple[List[str], List[Dict[str, Any]]]:
    """Return (reasons, possibly augmented findings) ensuring blockers are explicit."""
    reasons: List[str] = []
    augmented = list(findings)

    def has_blocker(category: Optional[str] = None) -> bool:
        for f in augmented:
            if f["severity"] not in BLOCKING:
                continue
            if category is None or f["category"] == category:
                return True
        return False

    if pr_length_exceeded and not any("500" in f["title"] or "line limit" in f["title"].lower() for f in augmented):
        reasons.append(f"PR exceeds the {max_lines} changed-line limit")
        augmented.append({
            "id": len(augmented),
            "fingerprint": policy_fingerprint("pr-length"),
            "severity": "major",
            "category": "Simplicity & Scope",
            "title": f"PR exceeds the {max_lines} changed-line hard limit",
            "path": "",
            "line": None,
            "start_line": None,
            "side": "RIGHT",
            "why": f"The script counted more than {max_lines} changed lines (additions + deletions, excluding generated/lock/vendored files). A PR must be single-purpose and stay within the limit.",
            "trigger": "Any PR above the limit cannot be reviewed safely in one piece and must be split.",
            "evidence": [f"Changed-line count exceeds {max_lines}; see meta.json"],
            "suggestion": "Split into focused, stacked or vertical PRs that each stay under the limit and serve one purpose.",
            "confidence": "high",
            "reviewer": "policy",
            "reviewer_family": "policy",
            "verification": {"status": "confirmed", "verifiers": ["policy"], "verifier_families": ["policy"], "notes": "Deterministic policy check"},
            "source": "policy",
        })
    elif pr_length_exceeded:
        reasons.append(f"PR exceeds the {max_lines} changed-line limit")
    if merge_risk["level"] in ("high", "critical") and not has_blocker():
        reasons.append(f"Merge risk is {merge_risk['level']}")
        augmented.append({
            "id": len(augmented),
            "fingerprint": policy_fingerprint("merge-risk"),
            "severity": "major",
            "category": "Simplicity & Scope",
            "title": f"Merge risk is {merge_risk['level']}",
            "path": "",
            "line": None,
            "start_line": None,
            "side": "RIGHT",
            "why": merge_risk.get("summary") or f"Merge risk is rated {merge_risk['level']}.",
            "trigger": "Merging as-is may cause a serious failure.",
            "evidence": merge_risk.get("drivers") or ["See merge risk assessment"],
            "suggestion": merge_risk.get("lower_risk_alternative") or "Resolve the blocking findings or choose the lower-risk design.",
            "confidence": "high",
            "reviewer": "policy",
            "reviewer_family": "policy",
            "verification": {"status": "confirmed", "verifiers": ["policy"], "verifier_families": ["policy"], "notes": "Deterministic policy check"},
            "source": "policy",
        })
    sec = design["security_by_default"]
    if (sec["status"] == "no" or sec["follow_up_patch_needed"] == "required") and not has_blocker("Security & Privacy"):
        reasons.append("Security is not handled by default / a required follow-up patch is needed")
        augmented.append({
            "id": len(augmented),
            "fingerprint": policy_fingerprint("security-required"),
            "severity": "major",
            "category": "Security & Privacy",
            "title": "Required security baseline is missing",
            "path": "",
            "line": None,
            "start_line": None,
            "side": "RIGHT",
            "why": sec.get("reason") or "Security is not handled by default and a required follow-up patch is needed.",
            "trigger": "The PR can ship with a baseline security gap unless fixed before merge.",
            "evidence": ["See security-by-default assessment"],
            "suggestion": "Handle security by default in this PR rather than deferring a necessary patch.",
            "confidence": "high",
            "reviewer": "policy",
            "reviewer_family": "policy",
            "verification": {"status": "confirmed", "verifiers": ["policy"], "verifier_families": ["policy"], "notes": "Deterministic policy check"},
            "source": "policy",
        })
    return reasons, augmented


def fallback_implementer_prompt(report: Dict[str, Any], max_lines: int) -> str:
    blockers = [f for f in report["findings"] if f["severity"] in BLOCKING]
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


def validate_report(report: Dict[str, Any], meta: Dict[str, Any], max_lines: int = 500) -> Dict[str, Any]:
    if not isinstance(report, dict):
        raise ReportValidationError("report must be a JSON object")
    findings_raw = report.get("findings")
    if not isinstance(findings_raw, list):
        raise ReportValidationError("report.findings must be a list")

    findings: List[Dict[str, Any]] = []
    seen_fp: set[str] = set()
    for i, raw in enumerate(findings_raw):
        f = normalize_finding(raw, i)
        if not f:
            continue
        fp = f["fingerprint"]
        if fp in seen_fp:
            # merge evidence into the existing finding instead of duplicating
            for existing in findings:
                if existing["fingerprint"] == fp:
                    for ev in f["evidence"]:
                        if ev not in existing["evidence"]:
                            existing["evidence"].append(ev)
                    break
            continue
        seen_fp.add(fp)
        findings.append(f)

    # Cross-family verification enforcement for model findings.
    for f in findings:
        if f.get("source") == "policy":
            continue
        v = f["verification"]
        families = set(v.get("verifier_families") or [])
        finder = f.get("reviewer_family") or ""
        if v.get("status") != "confirmed":
            raise ReportValidationError(f"finding {f['fingerprint']} is not confirmed: {v.get('status')}")
        if not finder:
            finder = FAMILY_BY_PREFIX.get(f.get("reviewer") or "", "")
        if finder != REQUIRED_FINDER_FAMILY:
            raise ReportValidationError(
                f"finding {f['fingerprint']} must be proposed by a {REQUIRED_FINDER_FAMILY} reviewer; got family '{finder}'"
            )
        if not families:
            raise ReportValidationError(f"finding {f['fingerprint']} has no verifier family")
        if finder in families:
            raise ReportValidationError(
                f"finding {f['fingerprint']} verifier families must differ from finder family '{finder}'"
            )
        if not families.issubset(ALLOWED_VERIFIER_FAMILIES):
            raise ReportValidationError(
                f"finding {f['fingerprint']} uses unapproved verifier families {sorted(families - ALLOWED_VERIFIER_FAMILIES)}"
            )
        if f["severity"] == "critical" and len(families) < 2:
            raise ReportValidationError(
                f"critical finding {f['fingerprint']} requires confirmation from both DeepSeek and SubQ verifiers"
            )

    summary = normalize_summary(report.get("summary"))
    blast = validate_blast_radius(report.get("blast_radius"))
    merge = validate_merge_risk(report.get("merge_risk"))
    design = validate_design_answers(report.get("design_answers"))
    policy = report.get("policy") if isinstance(report.get("policy"), dict) else {}

    changed_lines = meta.get("changed_lines") or {}
    counted = int(changed_lines.get("counted", 0) or 0)
    configured_max = int(max_lines or 500)
    hard_max = min(configured_max, 500)  # never above 500
    pr_length_exceeded = counted > hard_max or bool(policy.get("pr_length_exceeded"))

    # Deterministic PR-length policy.
    if counted > hard_max or policy.get("pr_length_exceeded"):
        pr_length_exceeded = True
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
        findings, merge, design, pr_length_exceeded, hard_max
    )
    # Re-number ids after possible augmentation.
    for i, f in enumerate(findings):
        f["id"] = i

    blocking_findings = [f for f in findings if f["severity"] in BLOCKING]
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
        },
        "verdict": {
            "status": "blocked" if blocked else "pass",
            "blocking_count": len(blocking_findings),
            "blocking_reason": verdict_reason,
        },
        "implementer_prompt": implementer_prompt,
    }
    if blocked and not result["implementer_prompt"]:
        result["implementer_prompt"] = fallback_implementer_prompt(result, hard_max)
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
    ap.add_argument("--max-lines", type=int, default=500)
    args = ap.parse_args(argv)

    raw_path = Path(args.report)
    raw_text = raw_path.read_text(encoding="utf-8", errors="replace")
    try:
        raw_obj = json.loads(raw_text)
        if not (isinstance(raw_obj, dict) and "findings" in raw_obj):
            raw_obj = extract_json_object(raw_text)
    except json.JSONDecodeError:
        raw_obj = extract_json_object(raw_text)
    meta = json.loads(Path(args.meta).read_text(encoding="utf-8"))
    result = validate_report(raw_obj, meta, max_lines=args.max_lines)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Validated report: status={result['verdict']['status']} findings={len(result['findings'])} "
          f"blocking={result['verdict']['blocking_count']}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ReportValidationError as exc:
        print(f"Report validation failed: {exc}", file=sys.stderr)
        sys.exit(2)
