# OpenCode Review Kit

A self-hosted, multi-model, evidence-based GitHub PR review system built on OpenCode. It is designed as an independent validation layer that improves PRs: it reviews on every PR, comments directly on the PR, tracks three review rounds, and rejects a still-failing PR with a short report and a curated prompt for the implementer.

## What it does

- **PR-native comments:** a sticky summary comment (walkthrough, blast radius, merge risk, design answers, findings table) plus inline review comments on verified findings.
- **Focused assertive profile:** reports **Critical, Major, and Minor** findings inline (no Trivial/Info noise). Findings are still evidence-backed and cross-verified.
- **Review Charter:** every review answers the golden rule, blast radius, merge risk, PR length, complexity, security-by-default, and spec/intent questions.
- **Hard PR limits:** a PR must be single-purpose and **never exceed 500 changed lines** (additions + deletions, excluding lockfiles/generated/vendored files, or a repository's trusted base-branch `size_policy` script such as MMO's `scripts/check_pr_size.sh`). The script computes the authoritative count; exceeding it is a blocker.
- **Three-round rejection loop:** rounds are counted per reviewed head SHA. If the PR is still blocked on round 3, a `REQUEST_CHANGES` review is submitted with a short rejection report and a curated implementer prompt; a label and failed check run mark it rejected. A later passing review can recover it.
- **Multi-model, no single-family dependency:** reviewer batches rotate across Claude, GPT, and Gemini families. The risk reviewer and verifiers add further separation. Every final finding must be confirmed by a verifier from a **different family** than the finder; Critical findings need two different-family verifiers (or a majority tie-break). Each reviewer also self-audits; the lead does a final self-check.
- **No test/linter reruns:** CI owns tests, linters, typechecks, and builds. The reviewer never executes them.
- **Fork-safe trusted CI:** an unprivileged `pull_request` workflow only triggers; the trusted `workflow_run` workflow runs from the default branch, fetches PR refs itself into a read-only worktree, launches OpenCode from an empty trusted directory with a trusted config, and never executes PR code or loads PR-controlled `.opencode` config/plugins.
- **Blast-radius evidence:** code-review-graph (pinned, local-first) builds a tree-sitter graph on the trusted runner; risk-scored symbols, flows, test gaps, hubs/coupling, and impact are included in the context pack and exposed as read-only `crg_*` MCP tools.
- **Learning inputs:** repository review instructions and config are loaded from the **base branch only** (never from the PR). The two installed skills (`code-review-and-quality`, `code-review`) provide the five-axis checklist, structural remedies, change sizing, and Standards/Spec review baseline.

## Architecture

```
Product repo                                          This kit repo (pinned SHA)
  .github/workflows/ai-review-context.yml  ──▶  .github/workflows/context.yml (unprivileged trigger)
        (pull_request, no secrets, read-only)            │
                                                         ▼ workflow_run
  .github/workflows/ai-review.yml          ──▶  .github/workflows/review.yml (trusted, secrets, write)
        (workflow_run, default branch)                   │
                                                         ├─ pr_context.py: resolve PR, fetch refs, worktree,
                                                         │  diff, 500-line count, base instructions,
                                                         │  prior state, code-review-graph evidence
                                                         ├─ render_config.py: trusted OpenCode config + agents + skills
                                                         ├─ validate_models.py: multi-family roster available
                                                         ├─ opencode run --standalone --agent review-lead
                                                         │    review-lead → risk-reviewer + reviewer-{claude,gpt,gemini}
                                                         │                 → verifier-{claude,gpt,gemini} (cross-family)
                                                         │                 → JSON report
                                                         ├─ validate_report.py: schema + policy + cross-family checks
                                                         └─ post_review.py: summary comment + inline review +
                                                               check run + label + rejection/curated prompt
```

## Repository layout

| Path | Purpose |
|---|---|
| `.github/workflows/context.yml` | Reusable unprivileged trigger workflow |
| `.github/workflows/review.yml` | Reusable trusted review workflow |
| `caller/ai-review-context.yml`, `caller/ai-review.yml` | Thin caller templates for product repos |
| `scripts/pr_context.py` | Trusted PR context, size policy, base instructions, CRG evidence |
| `scripts/render_config.py` | Generates trusted OpenCode config, agents, skills, MCP |
| `scripts/validate_models.py` | Verifies the multi-family model roster in CI |
| `scripts/validate_report.py` | Extracts/normalizes/validates JSON; enforces 500-line and cross-family rules |
| `scripts/post_review.py` | GitHub summary + inline review + dedupe/resolve + rejection loop |
| `scripts/state.py`, `scripts/gh_api.py` | Review round state, markers, GitHub REST/GraphQL helper |
| `prompts/review-charter.md` | Shared golden rule, blast radius, merge risk, design/security questions |
| `prompts/{lead,reviewer,risk-reviewer,verifier}.md` | Role prompts |
| `directives/IMPLEMENTER.md` | Coding directives for implementer agents (same rules, pre-PR) |
| `config/review.defaults.json` | Limits, model roster, labels, exclude globs, CRG settings |
| `.agents/skills/` + `skills-lock.json` | Installed, pinned copies of the two approved skills |
| `tests/` | Unit + local git/code-review-graph integration tests |

## Model roster (defaults)

| Role | Default model |
|---|---|
| Lead | `console-openrouter/anthropic/claude-opus-5.5#high` |
| Reviewer (Claude) | `console-openrouter/anthropic/claude-opus-5.5#high` |
| Reviewer (GPT) | `console-openrouter/openai/gpt-5.6-sol#high` |
| Reviewer (Gemini) | `console-openrouter/google/gemini-4-neon#high` |
| Risk reviewer | `console-openrouter/google/gemini-4-neon#high` |
| Verifiers | Claude / GPT / Gemini high variants (different family than each finder) |

Override any model with repository variables: `REVIEW_MODEL_LEAD`, `REVIEW_MODEL_RISK`, `REVIEW_MODEL_REVIEWER_{CLAUDE,GPT,GEMINI}`, `REVIEW_MODEL_VERIFIER_{CLAUDE,GPT,GEMINI}`. The roster must still span at least two distinct families with cross-family verifier coverage; CI fails otherwise.

## Quick start

1. Push this kit to a repository (the reusable workflow references `Zeusse-Neumbi/opencode-review-app`; update `caller/` and `review.yml` if you rename/fork it).
2. In the OpenCode Console, create a **service account** key with `Models: Request` and copy the Console provider connection URL from the connected provider page (`https://opencode.ai/inference/custom/conn_...`).
3. In each product repository, add:
   - secret `OPENCODE_API_KEY` = Console service-account key
   - variable `OPENCODE_CONSOLE_BASE_URL` = Console provider connection URL
4. Install the two caller workflows with a pinned kit commit SHA:
   ```bash
   python3 scripts/install_caller.py --repo-dir /path/to/product-repo --kit-sha <full-40-char-sha>
   ```
   Commit them on the default branch. `workflow_run` only triggers after the caller workflows exist on the default branch.
5. Optionally require the `OpenCode Review` check run in branch protection (it is `success` on pass, `neutral` on rounds 1–2 blocked, `failure` after rejection). The reviewer itself is not a hard wall before round 3.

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

Both were inspected before installation; neither ships executable scripts. The kit's review charter overrides generic skill advice where they differ (e.g., stricter 500-line limit, Critical/Major/Minor-only focused assertive profile, cross-family verification).
