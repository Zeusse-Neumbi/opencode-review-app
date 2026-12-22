# Review policy

This file summarizes the rules enforced by `prompts/review-charter.md`, the agent prompts, `scripts/review_policy.py`, `scripts/validate_report.py`, and `scripts/post_review.py`. The same rules are provided to implementer agents in `directives/IMPLEMENTER.md`.

## Layered policy configuration

`config/review.defaults.json` (`schema_version: 2`) holds the kit defaults. Effective policy is a JSON object built from these layers (maps deep-merge; scalars and arrays replace lower layers):

1. Kit defaults (`config/review.defaults.json`).
2. Optional named profile baseline (selected locally via `local.profile`, environment `OPENCODE_REVIEW_PROFILE`, or `--profile`; default profile `quick`). Profiles live under `local.profiles` and/or top-level `profiles`; the two maps deep-merge and top-level profiles win on conflicts.
3. Local user config `$XDG_CONFIG_HOME/opencode/review/config.json` (default `~/.config/opencode/review/config.json`) — local preflight only; never loaded by trusted CI.
4. Repository config `.opencode/review/config.json` — loaded from the trusted base-branch tip in CI and from the working tree during local preflight.
5. Explicit overrides.

The profile is a baseline overlay, not a final layer: explicit user, repository, and CLI values always override profile defaults. Only `schema_version: 2` is accepted.

Invalid policy content (unsupported schema version, invalid limits/severities/rules/models/families/role constraints, unknown profile) raises `PolicyError` and fails validation instead of silently applying a partial policy. Limits are configurable per layer; 500 changed lines and 3 review rounds are defaults, not hardcoded constants.

Key sections:

| Section | Purpose / keys |
|---|---|
| `models`, `families`, `model_families`, `role_constraints`, `allowed_model_bases`, `require_thinking_variant` | Role→model/family mapping; explicit allowed model base→family map (`model_families`); `require_same_family`/`require_different_family` (exact two-role pairs), `require_distinct_families` (groups of two or more distinct roles), `critical_verifier_roles` (non-empty); allowed model base list; thinking-variant requirement. `allowed_model_bases` must be non-empty and every base must be mapped in `model_families`; roster validation derives each role's actual family from that map and rejects mismatched or fake family labels. |
| `limits` | `max_changed_lines` (default 500), `max_inline_comments`, `max_review_batches`, `max_review_rounds` (default 3), `model_output_tokens`. |
| `review` | `allowed_severities`, `blocking_severities`, `ignored_severities`, `category_order`; `rounds` (`count_by`: `content` default or legacy `head_sha`, `base_only_rebase_increments`, `delta_after_round` default 1); `dedupe` (`fingerprint_fields` limited to `path`, `category`, `title`, `symbol`; default `path`, `category`, `symbol`); `verification.min_verifiers` per severity. |
| `rules` | Built-in rules (`single_purpose`, `changed_line_limit`, `security_by_default`, `merge_risk`, `minor_findings`, `docs_accuracy`): `enabled`, `severity`, `category`, `guidance`, plus deterministic gate settings such as `merge_risk.blocking_levels`, `security_by_default.blocking_statuses`/`blocking_follow_up`, and `minor_findings.max_per_pr` (default 5; local `quick` profile 3), `require_material_impact`, `allowed_confidence`. These gate values are validated against the allowed levels, statuses, follow-ups, and confidence values. |
| `extra_rules` | Custom rule entries with `id`, `guidance`, and optional `severity`, `category`, `enabled`. |
| `instructions` | Optional `files` list and `merge_risk` text; CI also accepts repository-level `instruction_files`/`merge_risk_instructions`. |
| `labels` | `skip` labels and `rejected` label. |
| `size.exclude_globs` | Lockfile/generated/vendored exclusions for the changed-line count (`extra_exclude_globs` extends them). |
| `graph` | code-review-graph package and read-only MCP tool list (plus `enabled`). When `enabled` is `false`, CRG MCP tools, graph permissions, and graph prompt sections are omitted. |
| `local` | Local preflight: `profile` (default `quick`), `model_role` (default `reviewer`), `context_root` (default `""`, resolving to `$XDG_DATA_HOME/opencode-review/context`), `base_ref`, `allow_repo_scripts` (default `false`), and `profiles` overlays (merged with top-level `profiles`; top-level wins). |

## Golden rule

**The simplest, most reliable, cleanest, and most readable code possible for the most value — always.**

Prefer deleting complexity over moving it. Every new abstraction, flag, layer, or dependency must earn its existence. A refactor that leaves the reader holding the same number of concepts did not simplify anything.

## Review profile: focused, assertive, material

- Default allowed severities: **Critical, Major, Minor**; default blocking severities: **Critical, Major** (`review.allowed_severities` / `review.blocking_severities`). Trivial/Informational findings are ignored.
- **Minor findings are advisory and policy-limited:** only real, introduced, actionable findings with concrete maintenance/future-correctness cost (or a documented repository rule). No pure style/readability/naming preferences, speculative notes, or optional hardening. Each Minor requires `why`, `trigger`, `evidence`, and `suggestion`; allowed confidence is `high`/`medium` by default. `minor_findings.max_per_pr` defaults to 5 (local `quick` profile: 3). If `minor_findings.enabled` is false, Minor findings are dropped and the effective cap is 0. The validator drops low-confidence, non-material, or excess Minors and records `policy.minor_dropped`.
- **Major/Critical require concrete impact:** a Major needs a concrete failure/regression, baseline security gap, hard-rule violation, or material scope/blast-radius risk introduced or worsened by the PR. Conservative edge cases suggested by local tooling do not automatically become Major. Critical is reserved for security exposure, data loss, crash/outage, broken auth/data integrity, or a directly exploitable flaw introduced by the PR. Assertive does not mean speculative.
- Every finding must be evidence-backed (why, realistic trigger, evidence, fix) and self-audited; drop pre-existing or already-handled issues unless the PR worsens them.
- Categories: configured `review.category_order` (default: Security & Privacy, Stability & Availability, Data Integrity & Integration, Functional Correctness, Performance & Scalability, Maintainability, Simplicity & Scope).

## Hard PR rules

1. **Single purpose.** Mixed/out-of-scope changes are a configured rule finding (default Major `Simplicity & Scope`) and must be split.
2. **Changed-line cap (default 500).** Additions + deletions excluding lockfiles/generated/vendored files, computed by `pr_context.py` from git numstat — or by a trusted base-branch `size_policy` script when the repository defines one (e.g., MMO's `scripts/check_pr_size.sh` code-LOC rule). Exceeding the configured `limits.max_changed_lines` is a deterministic policy blocker at the configured `changed_line_limit` severity (default Major) regardless of model output. The PR-length answer is forced to `no` and must include a concrete split plan. The cap is configurable per policy layer; the rule can also be disabled via `rules.changed_line_limit.enabled`. A `--max-lines` CLI value can tighten the cap but never raise it above the policy maximum.
3. **No drive-by changes.** Unrelated refactors, formatting, or dependency bumps are not accepted.

## Mandatory questions answered on every PR

### 1. Blast radius — as low as possible

Rated `low / medium / high / critical` with changed components, direct dependents, affected flows, test coverage, sensitive surfaces, reversibility, and uncertainty. Every review answers **"Can the blast radius be lower for the same result?"** and gives a concrete reduction plan when yes/partially (keep internal behind existing interfaces, avoid public contract changes, adapters/feature flags, expand-contract migrations, split PR, remove unrelated changes). Code graph evidence is evidence, not truth; missing edges/callers are uncertainty.

### 2. Merge risk

Rated `minimal / low / moderate / high / critical` using CodeRabbit's Merge Risk semantics: risk introduced or worsened by this PR in correctness, data integrity, security, availability, runtime/deployment, permissions, and rollback difficulty, plus uncovered parts. Pre-existing debt and deliberate tradeoffs are not counted unless base-branch instructions add them.

Every review answers **"Does the merge risk need to be this high for the same result?"** with evidence and a lower-risk alternative unless the answer is `yes`.

### 3. PR length

**"Does this PR need to be this long for the same result?"** Uses the authoritative counted lines and breakdown (production/tests/docs/excluded). The configured changed-line cap (default 500) and single-purpose rule apply. Split plans: stack, vertical, horizontal, by file group.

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

All roles, models, families, constraints, and limits are policy-driven. Default roster:

- Orchestrator (`review-orchestrator`, DeepSeek family): agentic delegation only — plans batches, launches agents, routes verification, relays the lead reviewer's JSON.
- Batch reviewers (`reviewer-batch`, SubQ family): each batch; self-audit before reporting.
- Risk reviewer (`risk-reviewer`, SubQ family): whole-PR blast radius, merge risk, design questions, spec/intent, and PR-level `Simplicity & Scope` findings.
- Regular verifier (`verifier-primary`, Muse family): confirms/rejects/uncertain on all candidates.
- Critical second verifier (`verifier-critical`, DeepSeek family): additional independent confirmation for Critical findings and Major tie-break.
- Lead reviewer (`lead-reviewer`, Muse family): reconciles the risk reviewer's answers and verified findings, performs a final self-check, and outputs strict JSON. It may not invent new findings outside the verified list.

Verification and validation rules:

- Every candidate finding must come from a configured finder role (`reviewer`/`risk_reviewer`; default SubQ) and be confirmed by configured verifier roles from different families. `review.verification.min_verifiers` defaults to 2 for Critical and 1 for Major/Minor.
- Critical findings must be confirmed by all configured `role_constraints.critical_verifier_roles` (default `verifier` + `verifier_critical`, i.e. `verifier-primary` Muse + `verifier-critical` DeepSeek), each from a family distinct from the finder (and distinct from each other).
- Report validation requires actual verifier agent IDs (not arbitrary family strings), checks IDs/families against the configured roles, enforces minimum verifier counts, rejects same-family verifiers, and rejects unconfigured models/families. The configured verifier set is the primary `verifier` plus every role in `critical_verifier_roles`. Uncertain/rejected findings are dropped.
- Default role constraints: risk reviewer and reviewer share a family; orchestrator/lead/verifiers differ from the finder family; reviewer/verifier/critical-verifier span distinct families. These constraints are enforced from policy at render and validation time, not hardcoded.
- Prompts are rendered from the active policy (severity/category choices, roster text, rule severities, Minor policy/cap, line limit, rounds).

## Verdict and rejection loop

- **Blocking** when any finding has a configured blocking severity (default Critical/Major), the PR exceeds the configured changed-line cap, merge risk is in an enabled `merge_risk.blocking_levels` (default High/Critical), security-by-default status is in `security_by_default.blocking_statuses` (default `no`) or follow-up patch is in `blocking_follow_up` (default `required`), or another enabled deterministic rule triggers. Policy logic synthesizes explicit blocker findings/reasons when a verdict condition lacks a matching finding.
- **Rounds** are tracked in a hidden state comment on the sticky summary. Default `review.rounds.count_by = "content"`: the content ID is computed from a `unified=0` diff with `git patch-id --verbatim`, so whitespace changes produce a new ID while context shifts and base-only rebases with identical content keep the same ID (the full unified diff is still provided to reviewers in the context pack). State stores `reviewed_revisions` (plus `reviewed_heads`). Rounds are content-based and monotonic: same-head reruns keep the same round, and revisiting older content (for example after a force-push) does not reset or lower the round counter. Substantive content changes consume a new round. Existing state with only `reviewed_heads` migrates on read. Legacy per-head counting remains available with `count_by: "head_sha"`. `limits.max_review_rounds` defaults to 3.
- **Before the maximum** (default rounds 1–2): normal `COMMENT` review with inline comments for new findings (deduplicated by fingerprint) and an updated summary. Check run conclusion `neutral` when blocked.
- **At the maximum or later** while still blocked (default round 3+): **rejected** — `REQUEST_CHANGES` review (fallback `COMMENT` if the token cannot request changes) containing a short rejection report and the curated `implementer_prompt`; `opencode-review/rejected` label; check run `failure`. The summary comment also contains the rejection report and prompt.
- A later review that passes clears the rejected label and sets the check run to `success` (the bot does not auto-approve).
- **Delta context:** after `rounds.delta_after_round` (default 1; i.e., round 2+), `pr_context.py` adds `delta.patch` (diff from the previously reviewed head to the current head) when the previous head commit is available. Full diff is still used for policy, security, and hard-rule checks.
- **Dedupe:** findings support an optional `symbol`; fingerprints are computed from `review.dedupe.fingerprint_fields` (default `path`, `category`, `symbol`, falling back to the normalized title when `symbol` is absent; supported fields are `path`, `category`, `title`, `symbol`). Reworded findings for the same symbol dedupe, and when duplicates collide the most severe version (with its verification/confidence) wins. Deterministic policy blockers are deduplicated against model findings with matching titles. Already-posted findings are not re-posted inline; outdated bot threads whose fingerprint is absent from the current review are auto-resolved via GraphQL.
- **Posting:** blocking severities, category ordering, and the rendered review body/summary are policy-driven. The summary is re-rendered after inline posting, so an inline fallback note appears when GitHub rejects inline comments.

## Local preflight (optional)

- `scripts/install_local.py` installs a kit copy under `$XDG_DATA_HOME/opencode-review/kit` (default `~/.local/share/opencode-review/kit`), a global `/pre-review` command, a read-only `local-review` subagent (default model from `local.model_role` -> `reviewer`, SubQ Savant 1.4 Free), and seeds `$XDG_CONFIG_HOME/opencode/review/config.json` only if absent. It adds no git hooks, does not edit existing `opencode.jsonc`/plugins or API keys, and is idempotent. Ownership markers (`.opencode-review-kit-owned` in the kit dir, `.opencode-review-installed` in the data dir) protect unowned directories: install and uninstall refuse to overwrite or delete them without `--force`. `--uninstall` removes only the owned kit dir, `VERSION`, ownership markers, and marked command/agent files; it preserves `context/`, unrelated files, and the user config, and removes the data dir only if empty. `--purge` removes the whole data dir only when it is owned.
- `/pre-review` runs `local_review.py prepare` in the current repository. It applies the layered local policy (default profile `quick`, Minor cap 3), resolves the repository root even from a subdirectory, and snapshots the working tree with a temporary git index (`read-tree HEAD`, `add -A`, `write-tree`, `commit-tree`). The snapshot includes tracked, staged, and untracked non-ignored changes; only unreachable git objects are written and the real index/refs/worktree are untouched (snapshot errors fail closed). It writes a context pack under the XDG context root (`$XDG_DATA_HOME/opencode-review/context` by default, overridable with `OPENCODE_REVIEW_CONTEXT_ROOT`, `--context-root`, or `local.context_root`; history is pruned to the last 10 packs) containing `meta.json`, `policy.json`, `preflight.md`, `diff.patch`, `diffstat.txt`, and `review-instructions.md`, and makes no API calls or test/build/graph runs. Base resolution uses an explicit `--base`/`local.base_ref` (an invalid explicit ref fails closed, with no fallback) or auto-detects `origin/HEAD`, `origin/main`, then `main`.
- Repository-controlled `size_policy` shell scripts are disabled by default locally. They run only with an explicit opt-in from the raw user config (`local.allow_repo_scripts: true`), `OPENCODE_REVIEW_ALLOW_REPO_SCRIPTS=1`/`true`, or `--allow-repo-scripts`; repository config cannot opt in. When skipped, the generic count is shown but the limit check is marked not authoritative, no deterministic blocker is derived from the generic count, and a warning is emitted. When opted in, the script runs as in CI. The read-only subagent performs one quick SubQ pass and returns an advisory Markdown preflight report; the trusted remote workflow remains the formal gate.

## Tests and checks

The reviewer never runs tests, linters, typechecks, or builds. CI owns them. The summary comment states this explicitly.
