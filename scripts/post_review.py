#!/usr/bin/env python3
"""Post the validated review to GitHub: sticky summary, inline review, and
the three-round rejection loop.

Usage:
  post_review.py --report final-report.json --meta meta.json --repo owner/name
                 [--dry-run] [--summary-out summary.md]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from gh_api import GitHub, GitHubError
from state import (
    SUMMARY_MARKER,
    compute_round,
    embed_state,
    extract_fingerprint,
    extract_review_marker,
    fetch_summary_comment,
    fingerprint_marker,
    normalize_state,
    review_marker,
    trusted_bot_user,
    collect_existing_findings,
)
import review_policy as rp

SEVERITY_ORDER = {"critical": 0, "major": 1, "minor": 2}
SEVERITY_BADGE = {"critical": "🔴 Critical", "major": "🟠 Major", "minor": "🟡 Minor"}
SEVERITY_PLAIN = {"critical": "Critical", "major": "Major", "minor": "Minor"}
DEFAULT_BLOCKING = ("critical", "major")
_DEFAULT_REVIEW_POLICY = rp.validate_policy(rp.load_default_policy())


def severity_rank(policy: Optional[Dict[str, Any]] = None) -> Dict[str, int]:
    allowed = ((policy or _DEFAULT_REVIEW_POLICY).get("review") or {}).get("allowed_severities") or []
    rank = {str(s): i for i, s in enumerate(allowed)}
    for sev, fallback in SEVERITY_ORDER.items():
        rank.setdefault(sev, len(rank) + fallback)
    return rank


def blocking_severities(policy: Optional[Dict[str, Any]] = None) -> Set[str]:
    configured = ((policy or _DEFAULT_REVIEW_POLICY).get("review") or {}).get("blocking_severities")
    return set(configured) if isinstance(configured, list) else set(DEFAULT_BLOCKING)


def _severity_label_map(policy: Optional[Dict[str, Any]], key: str) -> Dict[str, str]:
    configured = ((policy or {}).get("review") or {}).get(key)
    return configured if isinstance(configured, dict) else {}


def severity_badge(severity: Any, policy: Optional[Dict[str, Any]] = None) -> str:
    sev = str(severity or "")
    configured = _severity_label_map(policy, "severity_badges")
    return str(configured.get(sev) or SEVERITY_BADGE.get(sev) or f"• {sev.title() or 'Finding'}")


def severity_plain(severity: Any, policy: Optional[Dict[str, Any]] = None) -> str:
    sev = str(severity or "")
    configured = _severity_label_map(policy, "severity_labels")
    return str(configured.get(sev) or SEVERITY_PLAIN.get(sev) or sev.title())


def esc(text: Any) -> str:
    """Escape untrusted text for markdown while preserving normal text."""
    s = "" if text is None else str(text)
    # Prevent untrusted content from forging our hidden HTML comment markers.
    return s.replace("<!--", "&lt;!--")


def code_span(text: Any) -> str:
    s = esc(text).replace("\n", " ").strip()
    if not s:
        return ""
    ticks = "`"
    if "`" in s:
        ticks = "``"
        s = " " + s + " "
    return f"{ticks}{s}{ticks}"


def loc_str(f: Dict[str, Any]) -> str:
    path = esc(f.get("path") or "")
    line = f.get("line")
    if path and line:
        return f"`{path}:{line}`"
    if path:
        return f"`{path}`"
    return "PR-level"


def sort_findings(findings: List[Dict[str, Any]],
                  policy: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    policy = policy or _DEFAULT_REVIEW_POLICY
    sev_order = severity_rank(policy)
    cat_order = {
        str(cat): i for i, cat in
        enumerate(((policy.get("review") or {}).get("category_order") or []))
    }
    return sorted(findings, key=lambda f: (sev_order.get(f.get("severity"), 99),
                                           cat_order.get(f.get("category"), 99),
                                           f.get("path") or "", f.get("line") or 0,
                                           f.get("title") or ""))


def parse_patch(patch: Optional[str]) -> Tuple[Set[int], Set[int]]:
    """Return (right_lines, left_lines) covered by a unified diff patch."""
    right: Set[int] = set()
    left: Set[int] = set()
    if not patch:
        return right, left
    old_line = new_line = 0
    in_hunk = False
    for line in patch.splitlines():
        m = re.match(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line)
        if m:
            old_line = int(m.group(1))
            new_line = int(m.group(3))
            in_hunk = True
            continue
        if not in_hunk:
            continue
        if line.startswith("\\"):
            continue
        if line.startswith("+"):
            right.add(new_line)
            new_line += 1
        elif line.startswith("-"):
            left.add(old_line)
            old_line += 1
        elif line.startswith(" "):
            right.add(new_line)
            left.add(old_line)
            new_line += 1
            old_line += 1
        elif line.startswith("@@"):
            continue
        else:
            # diff --git / metadata lines end the hunk
            in_hunk = False
    return right, left


def map_finding_line(finding: Dict[str, Any], patches: Dict[str, Optional[str]]) -> Tuple[Optional[int], Optional[int], Optional[str]]:
    """Return (line, start_line, side) valid for an inline PR comment, or (None, None, None)."""
    path = finding.get("path") or ""
    if not path or path not in patches:
        return None, None, None
    right, left = parse_patch(patches.get(path))
    side = (finding.get("side") or "RIGHT").upper()
    line = finding.get("line")
    start = finding.get("start_line")
    if side == "LEFT":
        valid = left
    else:
        valid = right
        side = "RIGHT"
    if not valid:
        return None, None, None
    if isinstance(line, int) and line in valid:
        if isinstance(start, int) and start in valid and start < line:
            return line, start, side
        return line, None, side
    # Anchor to the nearest valid line in the same hunk set (prefer closest).
    if isinstance(line, int) and valid:
        nearest = min(sorted(valid), key=lambda x: (abs(x - line), x))
        return nearest, None, side
    # No line provided: cannot anchor.
    return None, None, None


def render_inline_body(f: Dict[str, Any], policy: Optional[Dict[str, Any]] = None) -> str:
    badge = severity_badge(f.get("severity"), policy)
    cat = esc(f.get("category") or "Maintainability")
    title = esc(f.get("title") or "Finding")
    parts = [f"**{badge} · {cat}** — {title}", ""]
    if f.get("why"):
        parts += [esc(f["why"]), ""]
    if f.get("trigger"):
        parts.append(f"**Trigger:** {esc(f['trigger'])}")
    if f.get("evidence"):
        ev = "; ".join(esc(x) for x in f["evidence"][:4])
        parts.append(f"**Evidence:** {ev}")
    if f.get("suggestion"):
        parts.append(f"**Suggested fix:** {esc(f['suggestion'])}")
    v = f.get("verification") or {}
    verifiers = ", ".join(esc(x) for x in (v.get("verifiers") or []))
    if verifiers:
        parts.append(f"**Verified by:** {verifiers}" + (f" ({esc(f.get('reviewer') or 'reviewer')} proposed)" if f.get("reviewer") else ""))
    parts.append("")
    parts.append(f"<sub>Fingerprint: `{esc(f.get('fingerprint'))}`</sub>")
    parts.append(fingerprint_marker(str(f.get("fingerprint") or "")))
    return "\n".join(parts).strip()


def render_summary(report: Dict[str, Any], meta: Dict[str, Any], state: Dict[str, Any], round_no: int,
                   max_rounds: int, rejected: bool, new_inline: List[Dict[str, Any]],
                   inline_failed: bool = False, policy: Optional[Dict[str, Any]] = None) -> str:
    policy = policy or _DEFAULT_REVIEW_POLICY
    pr = report["pr"]
    summary = report["summary"]
    blast = report["blast_radius"]
    merge = report["merge_risk"]
    design = report["design_answers"]
    findings = sort_findings(report["findings"], policy)
    blocking_sev = blocking_severities(policy)
    verdict = report["verdict"]
    blocked = verdict.get("status") == "blocked"
    cl = meta.get("changed_lines") or report.get("policy", {}).get("changed_lines") or {}
    max_lines = int(report.get("policy", {}).get("max_changed_lines") or meta.get("max_changed_lines")
                    or rp.max_changed_lines(policy))

    if rejected:
        state_line = f"❌ Rejected after {max_rounds} review rounds"
    elif blocked:
        state_line = f"🟠 Changes suggested (round {round_no}/{max_rounds})"
    else:
        state_line = f"✅ Passed (round {round_no}/{max_rounds})"

    lines: List[str] = [SUMMARY_MARKER, embed_state(state), f"## OpenCode Review — {state_line}", ""]
    head = str(pr.get("head_sha") or meta.get("head_sha") or "")
    lines.append(f"Reviewed head `{esc(head[:12])}` · base `{esc(str(meta.get('merge_base') or pr.get('base_sha') or '')[:12])}` · "
                 f"**{esc(summary.get('intent_conformance'))}** spec conformance · "
                 f"**{'single purpose' if summary.get('single_purpose') else 'multiple purposes'}**")
    lines.append("")
    lines.append("> Linters, tests, builds, and typechecks are intentionally **not** run by this reviewer; CI owns them.")
    lines.append("")

    lines += ["### Summary", esc(summary.get("walkthrough") or "_No walkthrough provided._"), ""]
    if summary.get("intent_notes"):
        lines += [f"**Intent/spec:** {esc(summary['intent_notes'])}", ""]

    # Blast radius
    lines += [f"### Blast Radius: **{esc(str(blast.get('level', 'unknown')).title())}**", ""]
    if blast.get("summary"):
        lines.append(esc(blast["summary"]))
        lines.append("")
    lower = str(blast.get("can_be_lower") or "no")
    lines.append(f"- **Can the blast radius be lower for the same result?** **{esc(lower.title())}**")
    if blast.get("reduction_plan"):
        lines.append(f"  - {esc(blast['reduction_plan'])}")
    details = []
    if blast.get("changed_components"):
        details.append("- Changed components: " + ", ".join(esc(x) for x in blast["changed_components"][:12]))
    if blast.get("direct_dependents"):
        details.append("- Direct dependents: " + ", ".join(esc(x) for x in blast["direct_dependents"][:12]))
    if blast.get("affected_flows"):
        details.append("- Affected flows: " + ", ".join(esc(x) for x in blast["affected_flows"][:10]))
    if blast.get("test_coverage"):
        details.append(f"- Test coverage: {esc(blast['test_coverage'])}")
    if blast.get("sensitive_surfaces"):
        details.append("- Sensitive surfaces: " + ", ".join(esc(x) for x in blast["sensitive_surfaces"][:10]))
    if blast.get("reversibility"):
        details.append(f"- Reversibility: {esc(blast['reversibility'])}")
    if blast.get("uncertainty"):
        details.append(f"- Uncertainty: {esc(blast['uncertainty'])}")
    if details:
        lines += ["", "<details><summary>Blast-radius evidence</summary>", "", *details, "", "</details>"]
    lines.append("")

    # Merge risk
    lines += [f"### Merge Risk: **{esc(str(merge.get('level', 'unknown')).title())}**", ""]
    if merge.get("summary"):
        lines += [esc(merge["summary"]), ""]
    lines.append(f"- **Does the merge risk need to be this high for the same result?** **{esc(str(merge.get('needs_to_be_this_high') or 'yes').title())}**")
    if merge.get("reasoning"):
        lines.append(f"  - {esc(merge['reasoning'])}")
    if merge.get("lower_risk_alternative"):
        lines.append(f"- **Lower-risk alternative:** {esc(merge['lower_risk_alternative'])}")
    if merge.get("drivers"):
        lines += ["", "<details><summary>Risk drivers</summary>", "", *[f"- {esc(d)}" for d in merge["drivers"][:12]], "", "</details>"]
    lines.append("")

    # Design answers table
    lines += ["### Design Questions", "", "| Question | Answer | Details |", "|---|---|---|"]
    pl = design["pr_length"]
    length_answer = "Yes" if pl.get("needed") == "yes" else ("Partially" if pl.get("needed") == "partially" else "No")
    length_detail = f"{esc(cl.get('counted', '?'))} counted changed lines (limit {max_lines}; total diff {esc(cl.get('total', '?'))}). {esc(pl.get('reason') or '')}"
    if pl.get("split_plan"):
        length_detail += f" **Split:** {esc(pl['split_plan'])}"
    lines.append(f"| Need to be this long? | **{length_answer}** | {length_detail} |")
    cx = design["complexity"]
    cx_answer = "Yes" if cx.get("needed") == "yes" else ("Partially" if cx.get("needed") == "partially" else "No")
    cx_detail = esc(cx.get("reason") or "")
    if cx.get("simpler_alternative"):
        cx_detail += f" **Simpler:** {esc(cx['simpler_alternative'])}"
    lines.append(f"| Need to be this complex? | **{cx_answer}** | {cx_detail} |")
    sec = design["security_by_default"]
    lines.append(
        f"| Security by default? | **{esc(str(sec.get('status', 'unknown')).title())}** | "
        f"Follow-up patch: **{esc(str(sec.get('follow_up_patch_needed', 'unknown')))}**; necessary now: "
        f"**{esc(str(sec.get('is_it_necessary', 'unknown')))}**. {esc(sec.get('reason') or '')} |"
    )
    gr = design["golden_rule"]
    gr_detail = esc(gr.get("statement") or "") + (f" **Biggest gap:** {esc(gr['biggest_gap'])}" if gr.get("biggest_gap") else "") + (
        f" **Recommendation:** {esc(gr['recommendation'])}" if gr.get("recommendation") else "")
    lines.append(f"| Golden rule met? | **{esc(str(gr.get('meets', 'unknown')).title())}** | {gr_detail} |")
    lines.append("")

    # Findings table
    lines += [f"### Findings ({len(findings)})", ""]
    if not findings:
        lines += ["No findings at Critical/Major/Minor severity.", ""]
    else:
        lines += ["| # | Severity | Category | Location | Finding | Verification |", "|---|---|---|---|---|---|"]
        new_inline_fps = {x.get("fingerprint") for x in new_inline}
        for i, f in enumerate(findings, 1):
            ver = f.get("verification") or {}
            verifiers = ", ".join(esc(v) for v in (ver.get("verifiers") or []))
            inline_note = ""
            if f.get("fingerprint") in new_inline_fps:
                # GitHub rejected the inline comments: never claim they were posted.
                inline_note = " · in summary (inline failed)" if inline_failed else " · inline comment posted"
            elif f.get("path") and f.get("line"):
                inline_note = " · previously posted or in summary"
            lines.append(
                f"| {i} | {severity_badge(f.get('severity'), policy)} | {esc(f.get('category'))} | {loc_str(f)} | "
                f"{esc(f.get('title'))}{inline_note} | {esc(verifiers) or '—'} |"
            )
        lines.append("")
        if inline_failed:
            lines.append("> Inline comments could not be posted (GitHub rejected them); every finding is listed in this summary instead.")
            lines.append("")
        blocking = [f for f in findings if f.get("severity") in blocking_sev]
        if blocking:
            lines.append("**Blocking findings (fix before merge):**")
            for f in blocking:
                lines.append(f"- **{severity_plain(f.get('severity'), policy)}** {loc_str(f)} — {esc(f.get('title'))}")
            lines.append("")

    if blocked and not rejected:
        lines.append(f"Round {round_no} of {max_rounds}. Blocking findings must be fixed. "
                     f"If the PR is still blocked after round {max_rounds}, it is rejected with a curated implementer prompt.")
        lines.append("")
    if rejected:
        lines += ["### Rejection report", ""]
        lines.append(f"PR #{pr.get('number')} did not meet the bar after {max_rounds} review rounds: "
                     f"{esc(verdict.get('blocking_reason') or 'blocking findings remain')}.")
        blockers = [f for f in findings if f.get("severity") in blocking_sev]
        for f in blockers[:8]:
            lines.append(f"- **{severity_plain(f.get('severity'), policy)}** {loc_str(f)} — {esc(f.get('title'))}: {esc((f.get('why') or '')[:280])}")
        if len(blockers) > 8:
            lines.append(f"- _{len(blockers) - 8} more blocking findings in the table above._")
        lines.append("")
        prompt = report.get("implementer_prompt") or ""
        if prompt:
            lines += ["### Curated prompt for the implementer", "", "~~~~text", esc(prompt), "~~~~", ""]

    lines += [
        "---",
        f"<sub>OpenCode Review · round {round_no}/{max_rounds} · findings {len(findings)} · "
        "multi-model review with cross-family verification</sub>",
    ]
    return "\n".join(lines).strip() + "\n"


def review_body(report: Dict[str, Any], meta: Dict[str, Any], round_no: int, max_rounds: int,
                event: str, outcome: str, marker: str,
                policy: Optional[Dict[str, Any]] = None) -> str:
    policy = policy or _DEFAULT_REVIEW_POLICY
    pr = report["pr"]
    verdict = report["verdict"]
    findings = sort_findings(report["findings"], policy)
    blocking_sev = blocking_severities(policy)
    blockers = [f for f in findings if f.get("severity") in blocking_sev]
    if event == "REQUEST_CHANGES":
        parts = [f"## ❌ Rejected after {max_rounds} review rounds — PR #{pr.get('number')}", ""]
        parts.append(f"**Why:** {esc(verdict.get('blocking_reason') or 'blocking findings remain')}.")
        if blockers:
            parts.append("")
            parts.append("**Blocking issues:**")
            for f in blockers[:8]:
                parts.append(f"- **{severity_plain(f.get('severity'), policy)}** {loc_str(f)} — {esc(f.get('title'))}: {esc((f.get('why') or '')[:260])}")
            if len(blockers) > 8:
                parts.append(f"- _{len(blockers) - 8} more in the summary comment._")
        prompt = report.get("implementer_prompt") or ""
        if prompt:
            parts += ["", "### Curated prompt for the implementer", "", "~~~~text", esc(prompt), "~~~~"]
        parts += ["", "The full walkthrough, blast radius, merge risk, and design answers are in the summary comment.", "", marker]
        return "\n".join(parts).strip() + "\n"
    parts = [f"### OpenCode Review — round {round_no}/{max_rounds}: "
             f"{'Passed' if verdict.get('status') == 'pass' else 'Changes suggested'}", ""]
    parts.append(f"{esc(verdict.get('blocking_reason') or 'No blocking findings')} · {len(findings)} finding(s) "
                 f"({len(blockers)} blocking).")
    parts.append("Linters/tests/builds are left to CI. Full walkthrough, blast radius, merge risk, and design answers are in the summary comment.")
    parts.append("")
    parts.append(marker)
    return "\n".join(parts).strip() + "\n"


def resolve_thread(gh: GitHub, thread_id: str) -> bool:
    query = "mutation($id: ID!) { resolveReviewThread(input: {threadId: $id}) { thread { id isResolved } } }"
    try:
        gh.graphql(query, {"id": thread_id})
        return True
    except Exception:  # noqa: BLE001
        return False


def create_check_run(gh: GitHub, repo: str, head_sha: str, conclusion: str, title: str, summary: str) -> None:
    body = {
        "name": "OpenCode Review",
        "head_sha": head_sha,
        "status": "completed",
        "conclusion": conclusion,
        "output": {"title": title[:255], "summary": summary[:60000]},
    }
    try:
        gh.request("POST", f"/repos/{repo}/check-runs", body)
    except GitHubError as exc:
        print(f"Warning: could not create check run ({exc.status} {exc})", file=sys.stderr)


def add_label(gh: GitHub, repo: str, pr: int, label: str) -> None:
    try:
        gh.request("POST", f"/repos/{repo}/labels", {
            "name": label, "color": "d93f0b", "description": "Rejected by OpenCode Review after max rounds",
        })
    except GitHubError:
        pass
    try:
        gh.request("POST", f"/repos/{repo}/issues/{pr}/labels", {"labels": [label]})
    except GitHubError as exc:
        print(f"Warning: could not add label {label}: {exc}", file=sys.stderr)


def remove_label(gh: GitHub, repo: str, pr: int, label: str) -> None:
    try:
        quoted = urllib.parse.quote(label, safe="")
        gh.request("DELETE", f"/repos/{repo}/issues/{pr}/labels/{quoted}")
    except GitHubError:
        pass


def post_review(gh: GitHub, repo: str, pr: int, head_sha: str, report: Dict[str, Any], meta: Dict[str, Any],
                dry_run: bool = False, summary_out: Optional[str] = None,
                policy: Optional[Dict[str, Any]] = None) -> int:
    policy = policy or _DEFAULT_REVIEW_POLICY
    pr_obj = gh.pull(repo, pr)
    current_head = (pr_obj.get("head") or {}).get("sha")
    if pr_obj.get("state") != "open":
        print(f"SKIP: PR #{pr} is not open", file=sys.stderr)
        return 0
    if current_head != head_sha:
        print(f"SKIP: stale review; PR head is now {str(current_head)[:10]}, reviewed {head_sha[:10]}", file=sys.stderr)
        return 0
    max_rounds = rp.max_review_rounds(policy)
    if report.get("pr", {}).get("head_sha") and report["pr"]["head_sha"] != head_sha:
        raise RuntimeError("report head_sha does not match meta head_sha")

    comments = gh.repo_issue_comments(repo, pr)
    summary_comment, raw_state = fetch_summary_comment(gh, repo, pr, comments)
    state = normalize_state(raw_state)
    rounds_cfg = (policy.get("review") or {}).get("rounds") or {}
    round_no, is_new_head, reviewed_heads_after, reviewed_revisions_after = compute_round(
        state, head_sha, content_id=meta.get("review_content_id"),
        count_by=str(rounds_cfg.get("count_by") or "content"),
        base_only_rebase_increments=bool(rounds_cfg.get("base_only_rebase_increments", False)),
    )
    display_round = min(round_no, max_rounds)
    blocked = report["verdict"].get("status") == "blocked"
    reject = bool(blocked and round_no >= max_rounds)
    outcome = "blocked" if blocked else "pass"
    event = "REQUEST_CHANGES" if reject else "COMMENT"

    existing = collect_existing_findings(gh, repo, pr)
    existing_fps = set(existing["findings"].keys())
    current_fps = {str(f.get("fingerprint")) for f in report["findings"]}
    patches = {f.get("filename"): f.get("patch") for f in gh.pr_files(repo, pr) if isinstance(f, dict)}

    max_inline = rp.max_inline_comments(policy)
    new_inline: List[Dict[str, Any]] = []
    inline_payload: List[Dict[str, Any]] = []
    skipped_anchor: List[Dict[str, Any]] = []
    for f in sort_findings(report["findings"], policy):
        fp = str(f.get("fingerprint") or "")
        if fp in existing_fps:
            continue
        if not f.get("path") or not f.get("line"):
            continue
        if len(new_inline) >= max_inline:
            break
        line, start, side = map_finding_line(f, patches)
        if line is None:
            skipped_anchor.append(f)
            continue
        f = dict(f)
        f["_inline_line"] = line
        f["_inline_start"] = start
        f["_inline_side"] = side
        new_inline.append(f)
        comment: Dict[str, Any] = {
            "path": f["path"], "line": line, "side": side,
            "body": render_inline_body(f, policy),
        }
        if start:
            comment["start_line"] = start
            comment["start_side"] = side
        inline_payload.append(comment)

    # Next state
    new_state = dict(state)
    new_state["reviewed_heads"] = reviewed_heads_after
    new_state["reviewed_revisions"] = reviewed_revisions_after
    new_state["last_head"] = head_sha
    new_state["last_content_id"] = meta.get("review_content_id")
    new_state["last_round"] = round_no
    new_state["last_outcome"] = outcome
    new_state["rejected"] = bool(blocked and (reject or state.get("rejected")))
    new_state["rejected_head"] = head_sha if new_state["rejected"] else None
    new_state["open_fingerprints"] = sorted({str(f.get("fingerprint")) for f in report["findings"]})

    import hashlib
    inline_key = ",".join(sorted(str(f.get("fingerprint") or "") for f in new_inline))
    content_key = hashlib.sha1(inline_key.encode("utf-8")).hexdigest()[:12] if inline_key else "none"
    marker = review_marker(head_sha, event, display_round, outcome, content=content_key)
    body = review_body(report, meta, display_round, max_rounds, event, outcome, marker, policy=policy)

    posted_inline = 0
    inline_failed = False
    if not dry_run:
        # Check if an identical review marker already exists (workflow re-run).
        already_reviewed = False
        self_login = gh.current_login()
        for r in gh.repo_reviews(repo, pr):
            if not trusted_bot_user(r, self_login):
                continue
            m = extract_review_marker(r.get("body") or "")
            if m and m.get("head") == head_sha and m.get("event") == event and int(m.get("round", 0)) == display_round \
                    and m.get("outcome") == outcome:
                # If this run has new inline comments, only skip when an identical
                # inline-content review already exists. If it has none (e.g. workflow
                # re-run after findings were already posted), any existing review for
                # this head/round/outcome is sufficient.
                if not new_inline or m.get("content", "") == content_key:
                    already_reviewed = True
                    break

        if not already_reviewed:
            events_to_try = [event] + (["COMMENT"] if event == "REQUEST_CHANGES" else [])
            comments_to_try: Optional[List[Dict[str, Any]]] = list(inline_payload) if inline_payload else None
            posted = False
            for ev in events_to_try:
                payload: Dict[str, Any] = {"commit_id": head_sha, "event": ev, "body": body}
                if ev != event:
                    payload["body"] = body.replace("## ❌ Rejected", "## ❌ Rejected (comment fallback)")
                if comments_to_try:
                    payload["comments"] = comments_to_try
                try:
                    gh.request("POST", f"/repos/{repo}/pulls/{pr}/reviews", payload)
                    posted = True
                    posted_inline = len(comments_to_try or [])
                    break
                except GitHubError as exc:
                    if comments_to_try and exc.status == 422:
                        print(f"Warning: inline review rejected ({exc}); retrying without inline comments", file=sys.stderr)
                        comments_to_try = None
                        inline_failed = True
                        try:
                            body_only = {"commit_id": head_sha, "event": ev, "body": payload["body"]}
                            gh.request("POST", f"/repos/{repo}/pulls/{pr}/reviews", body_only)
                            posted = True
                            posted_inline = 0
                            break
                        except GitHubError as exc2:
                            print(f"Warning: body-only {ev} review failed ({exc2})", file=sys.stderr)
                            continue
                    print(f"Warning: {ev} review failed ({exc}); "
                          f"{'trying COMMENT fallback' if ev == 'REQUEST_CHANGES' else 'no review created'}", file=sys.stderr)
            if not posted:
                print("Warning: no PR review could be created; updating summary and check run only", file=sys.stderr)
        else:
            print("Identical review already posted for this head/round; updating summary only.")

    # Render after the inline attempt so an inline fallback is reflected in the
    # summary that is written and posted.
    summary_md = render_summary(report, meta, new_state, display_round, max_rounds, reject, new_inline,
                                inline_failed=inline_failed, policy=policy)
    if summary_out:
        Path(summary_out).write_text(summary_md, encoding="utf-8")

    if dry_run:
        print(f"DRY RUN: round={round_no}/{max_rounds} outcome={outcome} event={event} "
              f"new_inline={len(inline_payload)} existing_fps={len(existing_fps)} rejected={reject}")
        print("--- SUMMARY ---")
        print(summary_md)
        print("--- REVIEW BODY ---")
        print(body)
        if skipped_anchor:
            print("Un-anchorable findings:", [f.get("fingerprint") for f in skipped_anchor])
        return 0

    # Sticky summary comment: update in place or create.
    if summary_comment and summary_comment.get("id"):
        try:
            gh.request("PATCH", f"/repos/{repo}/issues/comments/{summary_comment['id']}", {"body": summary_md})
        except GitHubError as exc:
            print(f"Warning: summary update failed ({exc}); posting a new summary comment", file=sys.stderr)
            gh.request("POST", f"/repos/{repo}/issues/{pr}/comments", {"body": summary_md})
    else:
        gh.request("POST", f"/repos/{repo}/issues/{pr}/comments", {"body": summary_md})

    # Auto-resolve outdated bot threads whose finding is gone from this review.
    resolved = 0
    if existing.get("threads"):
        for t in existing["threads"]:
            if t.get("is_resolved") or not t.get("is_outdated"):
                continue
            t_fps = set()
            for c in t.get("comments") or []:
                cid = c.get("databaseId")
                if cid in set(existing.get("bot_comment_ids") or []):
                    fp = extract_fingerprint(c.get("body") or "")
                    if fp:
                        t_fps.add(fp)
            if t_fps and t_fps.isdisjoint(current_fps):
                if resolve_thread(gh, t["id"]):
                    resolved += 1

    # Labels & check run
    rejected_label = rp.rejected_label(policy)
    if reject:
        add_label(gh, repo, pr, rejected_label)
        create_check_run(gh, repo, head_sha, "failure", f"Rejected after {max_rounds} review rounds",
                         report["verdict"].get("blocking_reason") or "Blocking findings remain")
    else:
        if state.get("rejected"):
            remove_label(gh, repo, pr, rejected_label)
        conclusion = "success" if not blocked else "neutral"
        create_check_run(gh, repo, head_sha, conclusion,
                         "Passed" if not blocked else f"Changes suggested (round {round_no}/{max_rounds})",
                         report["verdict"].get("blocking_reason") or "No blocking findings")

    print(f"POSTED: round={display_round}/{max_rounds} outcome={outcome} event={event} new_inline={posted_inline} "
          f"resolved_threads={resolved} rejected={reject} skipped_anchor={len(skipped_anchor)}")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Post an OpenCode review to GitHub")
    ap.add_argument("--report", required=True)
    ap.add_argument("--meta", required=True)
    ap.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    ap.add_argument("--pr", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--summary-out", default="")
    args = ap.parse_args(argv)
    report = json.loads(Path(args.report).read_text(encoding="utf-8"))
    meta = json.loads(Path(args.meta).read_text(encoding="utf-8"))
    repo = args.repo
    pr = int(args.pr or meta.get("pr_number") or 0)
    head_sha = str(meta.get("head_sha") or report.get("pr", {}).get("head_sha") or "")
    if not repo or not pr or not head_sha:
        print("post_review: repo, pr, and head_sha are required", file=sys.stderr)
        return 2
    try:
        gh = GitHub()
        policy = rp.policy_for_meta(Path(args.meta))
        return post_review(
            gh, repo, pr, head_sha, report, meta, dry_run=args.dry_run,
            summary_out=args.summary_out or None, policy=policy,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"post_review failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
