# Review policy

This file summarizes the rules enforced by `prompts/review-charter.md`, the agent prompts, `scripts/validate_report.py`, and `scripts/post_review.py`. The same rules are provided to implementer agents in `directives/IMPLEMENTER.md`.

## Golden rule

**The simplest, most reliable, cleanest, and most readable code possible for the most value — always.**

Prefer deleting complexity over moving it. Every new abstraction, flag, layer, or dependency must earn its existence. A refactor that leaves the reader holding the same number of concepts did not simplify anything.

## Review profile: focused assertive

- Inline severities: **Critical, Major, Minor only**. Trivial/Informational comments are dropped.
- All real findings at those severities are reported, including readability/style/simplification issues at Minor; findings must be evidence-backed (why, realistic trigger, evidence, fix) and self-audited. Assertive does not mean speculative.
- Categories: Security & Privacy, Stability & Availability, Data Integrity & Integration, Functional Correctness, Performance & Scalability, Maintainability, Simplicity & Scope.

## Hard PR rules

1. **Single purpose.** Mixed/out-of-scope changes are a Major `Simplicity & Scope` finding and must be split.
2. **500 changed-line cap.** Additions + deletions excluding lockfiles/generated/vendored files, computed by `pr_context.py` from git numstat — or by a trusted base-branch `size_policy` script when the repository defines one (e.g., MMO's `scripts/check_pr_size.sh` code-LOC rule). Exceeding 500 counted lines is a deterministic Major policy blocker regardless of model output. The PR-length answer is forced to `no` and must include a concrete split plan.
3. **No drive-by changes.** Unrelated refactors, formatting, or dependency bumps are not accepted.

## Mandatory questions answered on every PR

### 1. Blast radius — as low as possible

Rated `low / medium / high / critical` with changed components, direct dependents, affected flows, test coverage, sensitive surfaces, reversibility, and uncertainty. Every review answers **"Can the blast radius be lower for the same result?"** and gives a concrete reduction plan when yes/partially (keep internal behind existing interfaces, avoid public contract changes, adapters/feature flags, expand-contract migrations, split PR, remove unrelated changes). Code graph evidence is evidence, not truth; missing edges/callers are uncertainty.

### 2. Merge risk

Rated `minimal / low / moderate / high / critical` using CodeRabbit's Merge Risk semantics: risk introduced or worsened by this PR in correctness, data integrity, security, availability, runtime/deployment, permissions, and rollback difficulty, plus uncovered parts. Pre-existing debt and deliberate tradeoffs are not counted unless base-branch instructions add them.

Every review answers **"Does the merge risk need to be this high for the same result?"** with evidence and a lower-risk alternative unless the answer is `yes`.

### 3. PR length

**"Does this PR need to be this long for the same result?"** Uses the authoritative counted lines and breakdown (production/tests/docs/excluded). The 500-line hard cap and single-purpose rule always apply. Split plans: stack, vertical, horizontal, by file group.

### 4. Complexity

**"Does this PR need to be this complex for the same result?"** Examines conceptual complexity, nesting, new abstractions/flags/indirection/dependencies, state, cleverness. Relocating complexity fails. If simpler is possible, the review must give the concrete simpler design.

### 5. Security by default

Always answers three parts:

1. Is security handled by default? `yes / partial / no` (authn/authz at the right boundary, input validation/encoding, parameterized queries, least privilege, secrets kept out of code/logs, safe defaults, dependency/config safety, data exposure, fail-closed errors).
2. Will a follow-up patch be needed? `none / recommended / required`.
3. Is that patch **necessary** (required for this PR to be safe/mergeable now) or optional defense-in-depth? Optional hardening should not block the PR; missing baseline security is Critical/Major.

### 6. Spec/intent

Checks PR title/description/linked issues for missing requirements, scope creep, and wrong implementation; cites spec text or marks `unknown`.

## Multi-model and self-checking

- Orchestrator (`review-orchestrator`, SubQ Savant 1.4 Free): agentic delegation only — plans batches, launches agents, routes verification, relays the lead reviewer's JSON.
- Batch reviewers (`reviewer-muse`, Muse Ember 1.1): each batch; self-audit before reporting.
- Risk reviewer (`risk-reviewer`, Muse Ember 1.1): whole-PR blast radius, merge risk, design questions, spec/intent, and PR-level `Simplicity & Scope` findings.
- Verification: every candidate finding comes from Muse and is sent to `verifier-deepseek` (DeepSeek V4.1 Flash 1214, different family). Major/Minor need DeepSeek confirmation (SubQ tie-break allowed when DeepSeek is uncertain on Major). Critical findings must be confirmed by **both** DeepSeek and `verifier-subq` (SubQ). Uncertain/rejected findings are dropped. Report validation rejects any other model/family configuration or missing cross-family confirmation.
- Lead reviewer (`lead-reviewer`, DeepSeek V4.1 Flash 1214): reconciles the risk reviewer's answers and verified findings, performs a final self-check, and outputs strict JSON. It may not invent new findings outside the verified list.

## Verdict and three-round rejection loop

- **Blocking** when any Critical/Major finding exists, the PR exceeds 500 counted lines, merge risk is High/Critical, or security-by-default is No / requires a follow-up patch. Policy scripts synthesize explicit blockers for merge-risk/security verdicts that lack a matching finding.
- **Rounds** are tracked in a hidden state comment on the sticky summary; each distinct reviewed head SHA increments the round. Re-running the same SHA does not.
- Rounds 1–2: normal `COMMENT` review with inline comments for new findings (deduplicated by fingerprint) and an updated summary. Check run conclusion `neutral` when blocked.
- Round 3 (or later) while still blocked: **rejected** — `REQUEST_CHANGES` review (fallback `COMMENT` if the token cannot request changes) containing a short rejection report and the curated `implementer_prompt`; `opencode-review/rejected` label; check run `failure`. The summary comment also contains the rejection report and prompt.
- A later review that passes clears the rejected label and sets the check run to `success` (the bot does not auto-approve).
- Dedupe: findings already posted are not re-posted inline; outdated bot threads whose fingerprint is absent from the current review are auto-resolved via GraphQL.

## Tests and checks

The reviewer never runs tests, linters, typechecks, or builds. CI owns them. The summary comment states this explicitly.
