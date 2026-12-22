# OpenCode Review Kit

A self-hosted, multi-model, evidence-based GitHub PR review system built on OpenCode. It is designed as an independent validation layer that improves PRs: it reviews on every PR, comments directly on the PR, tracks review rounds (three by default, configurable by policy), and rejects a still-failing PR with a short report and a curated prompt for the implementer.

## What it does

- **PR-native comments:** a sticky summary comment (walkthrough, blast radius, merge risk, design answers, findings table) plus inline review comments on verified findings.
- **Focused assertive profile:** reports **Critical, Major, and material Minor** findings inline (no Trivial/Info noise). Minor findings are advisory, capped/filtered by policy, and limited to actionable issues with concrete maintenance value.
- **Review Charter:** every review answers the golden rule, blast radius, merge risk, PR length, complexity, security-by-default, and spec/intent questions.
- **Hard PR limits (policy-configurable):** a PR must be single-purpose and stay within the configured changed-line limit (**500 lines by default**, additions + deletions, excluding lockfiles/generated/vendored files, or a repository's trusted base-branch `size_policy` script such as MMO's `scripts/check_pr_size.sh`). In trusted CI the script computes the authoritative count; exceeding the configured limit is a blocker.
- **Review-round rejection loop:** review rounds are counted per substantive content revision by default (stable patch-id/content ID; same-head reruns and base-only rebases/restacks with identical content do not consume a round; legacy `head_sha` counting is configurable). Default maximum is 3 rounds. If the PR is still blocked at the maximum, a `REQUEST_CHANGES` review is submitted with a short rejection report and a curated implementer prompt; a label and failed check run mark it rejected. A later passing review can recover it.
- **Default multi-model, role-separated pipeline (config-driven policy):**
  - **DeepSeek V4.1 Flash 1214** (deepseek) — orchestrator / agentic delegation (`review-orchestrator`) and critical second verifier (`verifier-critical`);
  - **SubQ Savant 1.4 Free** (subq) — batch reviewer (`reviewer-batch`) and whole-PR risk/design/spec reviewer (`risk-reviewer`);
  - **Muse Ember 1.1** (muse) — regular verifier (`verifier-primary`) and lead reviewer (`lead-reviewer`).
  Every finding comes from SubQ finders, is verified by Muse, and Critical findings require both configured critical verifier roles (Muse `verifier-primary` + DeepSeek `verifier-critical`). All models, families, role constraints, limits, rules, and Minor caps live in the layered policy (`config/review.defaults.json`) and are validated rather than hardcoded. Default `allowed_model_bases` permits only these three models, all `#high`.
- **Optional local preflight (`/pre-review`):** a read-only, default-quick local SubQ pass over a generated context pack before opening a PR. `scripts/install_local.py` installs the global command/subagent; `scripts/local_review.py prepare` creates the pack without modifying repository files, running tests/builds/graph, or making API calls (a repository size script runs only with explicit opt-in). It is fast advisory screening, not the formal gate; the remote trusted workflow remains authoritative.
- **No test/linter reruns:** CI owns tests, linters, typechecks, and builds. The reviewer never executes them.
- **Fork-safe trusted CI:** an unprivileged `pull_request` workflow only triggers; the trusted `workflow_run` workflow runs from the default branch, fetches PR refs itself into a read-only worktree, launches OpenCode from an empty trusted directory with a trusted config, and never executes PR code or loads PR-controlled `.opencode` config/plugins. CI loads only kit defaults and the trusted base-branch repository policy; local user policy is never used in CI.
- **Blast-radius evidence:** code-review-graph (pinned, local-first) builds a tree-sitter graph on the trusted runner; risk-scored symbols, flows, test gaps, hubs/coupling, and impact are included in the context pack and exposed as read-only `crg_*` MCP tools.
- **Layered policy:** `config/review.defaults.json` (`schema_version: 2`) holds defaults; local preflight adds `$XDG_CONFIG_HOME/opencode/review/config.json` (default `~/.config/opencode/review/config.json`), the working-tree repo config, and a named baseline profile (`quick` default) that explicit layers override, while CI adds `.opencode/review/config.json` loaded from the trusted base-branch tip. Maps deep-merge; scalars and arrays replace. Repository review instructions are also loaded from the **base branch only** in CI (never from the PR). The two installed skills (`code-review-and-quality`, `code-review`) provide the five-axis checklist, structural remedies, change sizing, and Standards/Spec review baseline.

## Architecture

```
Product repo                                          This kit repo (pinned SHA)
  .github/workflows/ai-review-context.yml  ──▶  .github/workflows/context.yml (unprivileged trigger)
        (pull_request, no secrets, read-only)            │
                                                         ▼ workflow_run
  .github/workflows/ai-review.yml          ──▶  .github/workflows/review.yml (trusted, secrets, write)
        (workflow_run, default branch)                   │
                                                         ├─ pr_context.py: resolve PR, fetch refs, worktree,
                                                         │  diff, counted lines, content revision ID + delta,
                                                         │  trusted base-branch policy/config/instructions,
                                                         │  content-based round state, code-review-graph evidence
                                                         ├─ review_policy.py: layered policy merge + validation
                                                         ├─ render_config.py: policy-driven OpenCode config, agents, skills
                                                         ├─ validate_models.py: policy roster/family check in CI
                                                         ├─ opencode run --standalone --agent review-orchestrator
                                                         │    review-orchestrator (DeepSeek) delegates to:
                                                         │      reviewer-batch ×N + risk-reviewer (SubQ)
                                                         │      → verifier-primary (Muse); Critical also verifier-critical (DeepSeek)
                                                         │      → lead-reviewer (Muse) → JSON report
                                                         ├─ validate_report.py: schema + policy/Minor filter +
                                                         │  configured verifier/family checks + deterministic blockers
                                                         └─ post_review.py: summary comment + inline review +
                                                               check run + label + rejection/curated prompt

Local optional: install_local.py → /pre-review → local_review.py prepare → context pack
                (preflight.md, meta.json, policy.json, diff.patch, diffstat.txt, review-instructions.md)
                → read-only local-review subagent (SubQ default, quick profile) → Markdown preflight report
```

## Repository layout

| Path | Purpose |
|---|---|
| `.github/workflows/context.yml` | Reusable unprivileged trigger workflow |
| `.github/workflows/review.yml` | Reusable trusted review workflow |
| `caller/ai-review-context.yml`, `caller/ai-review.yml` | Thin caller templates for product repos |
| `scripts/pr_context.py` | Trusted PR context, size policy, layered policy, content revision/delta, base instructions, CRG evidence |
| `scripts/review_policy.py` | Layered policy loading/validation, roles/families/constraints, rule/minor/round helpers |
| `scripts/render_config.py` | Generates policy-driven trusted OpenCode config, agents, skills, MCP |
| `scripts/validate_models.py` | Verifies the configured model roster/family constraints in CI |
| `scripts/validate_report.py` | Extracts/normalizes/validates JSON; policy rules, Minor filter/cap, verifier IDs/families, deterministic blockers |
| `scripts/post_review.py` | GitHub summary + inline review + dedupe/resolve + content-based round rejection loop |
| `scripts/local_review.py` | Builds the read-only local preflight context pack (`prepare`) |
| `scripts/install_local.py` | Installs/updates/removes global `/pre-review` command, read-only agent, kit copy |
| `scripts/state.py`, `scripts/gh_api.py` | Review round/revision state, markers, GitHub REST/GraphQL helper |
| `prompts/review-charter.md` | Shared golden rule, blast radius, merge risk, design/security questions |
| `prompts/{lead,reviewer,risk-reviewer,verifier,lead-reviewer}.md` | Policy-templated role prompts |
| `directives/IMPLEMENTER.md` | Coding directives for implementer agents (same rules, pre-PR) |
| `config/review.defaults.json` | Default layered policy (schema v2): roster/families/constraints, limits, rules, Minor policy, labels, exclude globs, CRG, local profiles |
| `.agents/skills/` + `skills-lock.json` | Installed, pinned copies of the two approved skills |
| `tests/` | Unit + local git/code-review-graph integration tests |

## Default model roster (policy-driven)

The kit ships a default roster in `config/review.defaults.json` (all `#high`, provided by the built-in **OpenCode Go** provider using `OPENCODE_API_KEY`; no OpenRouter/Console provider URL is needed). Roles, models, families (via the explicit `model_families` map), constraints, and `allowed_model_bases` are config-driven and validated against the effective layered policy (kit defaults plus trusted base-branch repository overlay in CI).

| Role | Agent ID(s) | Default model (family) |
|---|---|---|
| Orchestrator / agentic delegation | `review-orchestrator` | `opencode-go/deepseek-v4.1-flash#high` (deepseek, DeepSeek V4.1 Flash 1214) |
| Batch reviewer + risk reviewer | `reviewer-batch`, `risk-reviewer` | `opencode-go/subq-savant-1.4-free#high` (subq, SubQ Savant 1.4 Free) |
| Regular verifier + lead reviewer | `verifier-primary`, `lead-reviewer` | `opencode-go/muse-ember-1.1#high` (muse, Muse Ember 1.1) |
| Critical second verifier | `verifier-critical` | `opencode-go/deepseek-v4.1-flash#high` (deepseek, DeepSeek V4.1 Flash 1214) |

Default constraints require the batch and risk reviewers to share a family, the finder/verifier/critical-verifier roles to span distinct families, and Critical findings to be confirmed by both configured critical verifier roles (`verifier-primary` + `verifier-critical`). Repository policy can override models/families/constraints, but `allowed_model_bases` must stay non-empty with every base mapped in `model_families`; validation fails closed on mismatches, fake family labels, or missing thinking variants.

## Quick start

1. Push this kit to a repository (the reusable workflow references `Zeusse-Neumbi/opencode-review-app`; update `caller/` and `review.yml` if you rename/fork it).
2. Obtain an **OpenCode API key** with access to the OpenCode Go models in the roster (default: SubQ Savant 1.4 Free, DeepSeek V4.1 Flash 1214, Muse Ember 1.1). No OpenRouter provider is needed.
3. In each product repository, add:
   - secret `OPENCODE_API_KEY` = your OpenCode API key
4. Install the two caller workflows with a pinned kit commit SHA:
   ```bash
   python3 scripts/install_caller.py --repo-dir /path/to/product-repo --kit-sha <full-40-char-sha>
   ```
   Commit them on the default branch. `workflow_run` only triggers after the caller workflows exist on the default branch.
5. Optional local preflight: from this kit checkout run `python3 scripts/install_local.py`, then use `/pre-review` inside OpenCode in a repository to run the quick read-only pre-PR check (`scripts/local_review.py prepare`). It installs only a kit copy under `$XDG_DATA_HOME/opencode-review/kit` (default `~/.local/share/opencode-review/kit`), the `/pre-review` command and read-only `local-review` agent under `$XDG_CONFIG_HOME/opencode`, and seeds the user review config only if absent; it adds no hooks, does not edit existing `opencode.jsonc`/plugins or API keys, and the remote review remains the formal gate.
6. Optionally require the `OpenCode Review` check run in branch protection (it is `success` on pass, `neutral` on rounds before the maximum when blocked, `failure` after rejection). The reviewer itself is not a hard wall before the final round.

See [docs/SETUP.md](docs/SETUP.md), [docs/REVIEW_POLICY.md](docs/REVIEW_POLICY.md), and [docs/SECURITY.md](docs/SECURITY.md).

## Tests

```bash
python3 -m unittest discover -s tests -v
```

Integration tests use a local git fixture; the code-review-graph integration test is skipped if `/tmp/opencode/crg-venv` is not present. To prepare it:

```bash
python3 -m venv /tmp/opencode/crg-venv
/tmp/opencode/crg-venv/bin/pip install code-review-graph==2.4.0.1
```

## Installed skills

Installed with `npx skills add` and pinned in `skills-lock.json`:

- `addyosmani/agent-skills@code-review-and-quality` (commit `57d90c8b288b6d87787e6451f24af6e095ef4488`, MIT)
- `mattpocock/skills@code-review` (commit `61703f8f71d668e40369940cc95e0d758d02e67b`, MIT)

Both were inspected before installation; neither ships executable scripts. The kit's review charter overrides generic skill advice where they differ (e.g., configured changed-line limit with 500-line default, material-only Minor policy, cross-family verification).
