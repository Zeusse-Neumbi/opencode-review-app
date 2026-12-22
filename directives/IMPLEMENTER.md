# Implementer directive — PR and code quality rules

These rules apply to every code change and pull request produced by an implementer agent (or human) in repositories using this review system. They are not optional stylistic preferences; the PR review enforces them.

## Golden rule

**The simplest, most reliable, cleanest, and most readable code possible for the most value — always.**

- Prefer deleting complexity over moving or hiding it.
- Every new abstraction, layer, flag, dependency, or configuration option must earn its existence. Don't generalize before the third real use case.
- If a refactor leaves the reader holding the same number of concepts, it didn't simplify anything. Choose the version where branches, modes, or layers disappear.
- Propose and implement the simplest design that fully meets the requirement.

## Pull request shape (hard rules)

1. **Single purpose.** One PR = one self-contained change with its related tests. Do not mix refactoring with feature work, or multiple unrelated fixes. Split unrelated changes into separate PRs.
2. **Never exceed the configured changed-line cap (500 lines by default; policy-configurable via `limits.max_changed_lines`)** (additions + deletions, excluding lockfiles/generated/vendored files). Aim for ~100–300 lines where practical. If the change exceeds the cap, split it before opening/updating the PR:
   - **Stack**: small change first, next based on it for sequential dependencies.
   - **Vertical**: small end-to-end slices.
   - **Horizontal**: shared types/helpers first, then consumers.
   - **By file group**: separate concerns that need different reviewers.
3. **No drive-by changes.** No unrelated formatting, renames, cleanups, dependency bumps, or "while I'm here" edits unless the PR's purpose requires them.
4. **Keep files healthy.** A small diff that pushes a file toward a runaway size should extract helpers/modules first. Decompose, then add.
5. **Write a standalone PR description**: what changed, why, how it was verified, linked issue/spec, and explicit answers to the design questions below.

## Design questions to answer in every PR

Before opening or updating a PR, answer these in the PR description:

- **Blast radius:** What components, callers, flows, data, APIs, or security surfaces can this change affect? **Can the blast radius be lower for the same result?** Keep it as low as possible: stay internal behind existing interfaces, avoid public contract breaks, use adapters/feature flags/expand-contract migrations, and split the PR where needed.
- **Merge risk:** What risk does this PR introduce or worsen (correctness, data integrity, security, availability, deployment, rollback)? What is the level (`minimal` / `low` / `moderate` / `high` / `critical`)? **Does the merge risk need to be this high for the same result?** If not, choose the lower-risk approach.
- **Length:** **Does this PR need to be this long for the same result?** If not, split or remove scope before requesting review.
- **Complexity:** **Does this PR need to be this complex for the same result?** If not, implement the simpler design.
- **Security by default:** Is security handled by default (authn/authz at the right boundary, input validation/encoding, parameterized queries, least privilege, secrets out of code/logs, safe defaults, no data exposure)? Will a follow-up patch be needed, and is it necessary for this PR to be safe now or merely optional hardening?
- **Golden rule:** Does this PR deliver the most value with the simplest, most reliable, cleanest, most readable code?

## Security by default

- Make the secure path the default; never rely on a follow-up fix for baseline security.
- Treat all external input (requests, files, env, third-party APIs, logs, model output) as untrusted; validate at boundaries.
- Enforce authn/authz at the correct boundary; use least privilege; fail closed.
- Never commit secrets; never log secrets or sensitive personal data.
- Review dependency changes individually with changelogs and lockfile diffs; prefer the standard library or existing utilities.

## Code quality and simplification

- Names must reveal intent; no vague `data`, `temp`, `result` without context.
- Prefer flat control flow, early returns, explicit types/invariants, and one obvious way to do things.
- When you flag or fix a structural problem, propose the concrete move: collapse duplicate branches, replace repeated conditionals with a typed model/dispatcher, separate orchestration from business logic, reuse the canonical helper, delete pass-through wrappers, extract a focused module.
- Test behavior, not implementation details. Add regression tests for bug fixes and edge cases. Tests are part of the same change.
- Handle error paths and edge cases explicitly. Don't swallow failures or paper over unclear invariants with silent fallbacks.
- Don't leave dead code, compatibility shims, or `// removed` comments behind.

## Review loop and CI

- Tests, linters, typechecks, and builds are owned by CI. Keep CI green; do not ask the AI reviewer to run them.
- The AI reviewer gives feedback in rounds. **Maximum three review rounds per PR by default** (`limits.max_review_rounds`, policy-configurable). Rounds count substantive content revisions: same-head reruns and base-only rebases/restacks with identical content do not consume a new round, and revisiting earlier content after a force-push does not reset the round counter.
  - Rounds 1–2: address blocking findings (Critical/Major by default) with focused commits; keep the PR within its scope and line limit.
  - At the configured maximum (default round 3), if the PR still fails, it is **rejected** with a short rejection report and a curated prompt. Do not keep nudging the same oversized/over-complex PR: follow the curated prompt, split the PR, or open a new focused PR.
- Minor findings are advisory and policy-capped (default 5 per PR; local `quick` profile 3; 0 when Minor findings are disabled) and limited to material, actionable introduced issues with concrete maintenance value. Do not churn on pure style/readability/naming preferences, speculative notes, or optional hardening; they are not reported or blocking.
- When you receive review comments, verify each claim against the code before acting; fix real issues, and when a finding is intentional, explain why in the PR with evidence. Do not silently dismiss blockers.
- Never game review metrics: no suppressing findings, weakening tests, or hiding file changes from the diff.

## Definition of done

- PR is single-purpose, within the configured changed-line limit (500 by default), minimal in blast radius, minimal in merge risk, secure by default, and follows the golden rule.
- All blocking review findings are resolved; CI is green; tests cover the change.
- PR description answers the design questions and explains verification.
