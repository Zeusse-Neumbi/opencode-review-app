# Setup guide

## 1. Prerequisites

- GitHub repository with Actions enabled. The kit repo is referenced by reusable workflow calls; product repos call it by pinned commit SHA.
- **OpenCode Go** access for the default model roster (all `#high` via `opencode-go`; no OpenRouter provider is used):

  | Role | Agent IDs | Default model (family) |
  |---|---|---|
  | Orchestrator / agentic delegation | `review-orchestrator` | `opencode-go/deepseek-v4.1-flash#high` (deepseek, DeepSeek V4.1 Flash 1214) |
  | Batch reviewer + risk reviewer | `reviewer-batch`, `risk-reviewer` | `opencode-go/subq-savant-1.4-free#high` (subq, SubQ Savant 1.4 Free) |
  | Regular verifier + lead reviewer | `verifier-primary`, `lead-reviewer` | `opencode-go/muse-ember-1.1#high` (muse, Muse Ember 1.1) |
  | Critical second verifier | `verifier-critical` | `opencode-go/deepseek-v4.1-flash#high` (deepseek, DeepSeek V4.1 Flash 1214) |

  The roster, families, role constraints, limits, rules, and Minor policy are config-driven by layered policy (`config/review.defaults.json` defaults plus a trusted base-branch repository overlay). Default `allowed_model_bases` permits only these three models; using other models requires updating the policy consistently and key access.
- An **OpenCode API key** (`oc_sk_...`) for the workspace with OpenCode Go access and sufficient credits/limits.
- Node.js/npm on `ubuntu-latest` (preinstalled) and Python 3.12 via `actions/setup-python`.

## 2. Pin the kit

Only `OPENCODE_API_KEY` (OpenCode Go access) is needed; there is no provider URL variable.

Push this repository and take the full 40-character SHA of the commit you want product repos to use. The reusable workflows are referenced at that SHA; bump it deliberately when updating the kit.

```bash
git add -A && git commit -m "Add OpenCode review kit"
git push
git rev-parse HEAD
```

## 3. Configure each product repository

Repository settings → Secrets and variables → Actions:

- **Secret** `OPENCODE_API_KEY`: OpenCode API key with OpenCode Go access.
- Default models are policy-driven (DeepSeek V4.1 Flash 1214, SubQ Savant 1.4 Free, Muse Ember 1.1; all `#high` via `opencode-go`). Do not swap models in a workflow; override `models`/`families`/`role_constraints`/`allowed_model_bases` together in trusted repository policy and ensure the key can access them.

Install the two caller workflows:

```bash
python3 scripts/install_caller.py --repo-dir /path/to/product-repo --kit-sha <full-40-char-sha>
git -C /path/to/product-repo add .github/workflows/ai-review-context.yml .github/workflows/ai-review.yml
git -C /path/to/product-repo commit -m "Add AI review workflows"
git -C /path/to/product-repo push
```

The two workflows must be merged/pushed to the **default branch** before `workflow_run` can trigger.

### How the two workflows work

- `ai-review-context.yml` (`name: AI Review Context`) runs on `pull_request` (`opened`, `synchronize`, `reopened`, `ready_for_review`; drafts skipped). It calls the unprivileged reusable `context.yml`, has no secrets, and read-only permissions. It only completes.
- `ai-review.yml` (`name: AI Review`) runs on `workflow_run` for "AI Review Context" and calls the trusted reusable `review.yml` at the pinned SHA. Because it runs from the default branch with secrets and write permissions, fork PRs cannot modify it.

If you rename the context workflow, update both `workflows: ["AI Review Context"]` in `ai-review.yml` and the reusable workflow's `name`.

## 4. Dry-run first

For the first validation on a test PR, change `dry_run: true` in `ai-review.yml` (or make a temporary copy). The trusted workflow still fetches the PR, runs the graph, renders config, validates models, and runs the multi-model review, but `post_review.py --dry-run` prints the summary instead of posting anything. Review the workflow logs and the job summary.

Once satisfied, set `dry_run: false`.

## 5. Branch protection (optional)

Add a ruleset/branch protection rule requiring the status check **`OpenCode Review`** if you want merges gated on the check run:

- `success` — review passed (no blocking findings and no policy blocker)
- `neutral` — blocked in a round before the configured maximum (default rounds 1–2; not a hard wall)
- `failure` — rejected at the configured maximum rounds (default 3, `limits.max_review_rounds`) or review infrastructure failed

The bot cannot auto-approve on most repositories; the check run + review comments are the gate. `REQUEST_CHANGES` is submitted on rejection; if GitHub rejects that event for the token, the workflow falls back to a `COMMENT` review, the `opencode-review/rejected` label, and the failed check run.

## 6. Per-repository customization

Create these files on the **base branch** (in CI they are loaded from the trusted base-branch tip, never from the PR head):

- `.opencode/review/instructions.md` — repository-specific review guidance/standards (max 15,000 chars per file).
- `.opencode/review/config.json` — repository policy overlay.

A missing file means no overlay. A present but malformed (invalid JSON) or non-object `config.json` on the base branch fails closed: the review aborts instead of silently reviewing with defaults the repository did not intend.

Policy is layered: maps deep-merge while scalars and arrays replace lower layers:

1. Kit defaults: `config/review.defaults.json` (`schema_version: 2`).
2. Optional named profile baseline (`local.profile`, `OPENCODE_REVIEW_PROFILE`, or `--profile`; default `quick`), defined under `local.profiles` and/or top-level `profiles` (merged; top-level wins).
3. Local user config: `$XDG_CONFIG_HOME/opencode/review/config.json` (default `~/.config/opencode/review/config.json`) — local preflight only; never loaded by trusted CI.
4. Repository config: `.opencode/review/config.json` — trusted base-branch tip in CI; working tree in local preflight.
5. Explicit overrides.

The profile is a baseline overlay: explicit user, repository, and CLI values take precedence over profile defaults.

Example repository overlay:

```json
{
  "limits": {"max_changed_lines": 500, "max_review_rounds": 3},
  "rules": {
    "minor_findings": {
      "max_per_pr": 5,
      "require_material_impact": true,
      "allowed_confidence": ["high", "medium"]
    },
    "merge_risk": {"blocking_levels": ["high", "critical"]},
    "security_by_default": {"blocking_statuses": ["no"], "blocking_follow_up": ["required"]}
  },
  "extra_rules": [
    {
      "id": "no-secrets",
      "severity": "critical",
      "category": "Security & Privacy",
      "guidance": "Never commit or log secrets."
    }
  ],
  "extra_exclude_globs": ["**/fixtures/**"],
  "instructions": {
    "files": [".opencode/review/instructions.md", ".opencode/review/merge-risk.md"],
    "merge_risk": "Database migrations and billing changes are high risk."
  }
}
```

Example local user override (`~/.config/opencode/review/config.json`):

```json
{
  "local": {"profile": "quick", "base_ref": "origin/main"},
  "rules": {"minor_findings": {"max_per_pr": 3}}
}
```

Key policy areas are documented in [REVIEW_POLICY.md](REVIEW_POLICY.md#layered-policy-configuration): `models`/`families`/`model_families`/`role_constraints`/`allowed_model_bases`, `limits`, `review` (severities, rounds, dedupe, verification), `rules` and `extra_rules`, `labels`, `size.exclude_globs`, `graph`, and local settings (`profile`, `profiles`, `model_role`, `context_root`, `base_ref`, `allow_repo_scripts`). `extra_exclude_globs` only extends generated/lockfile exclusions used for the changed-line count; the cap itself is `limits.max_changed_lines` (default 500), configurable per layer.

For repositories that already define their own changed-line policy, point the kit at the trusted base-branch script:

```json
{
  "size_policy": {
    "type": "repo_script",
    "path": "scripts/check_pr_size.sh"
  }
}
```

The script and config are loaded from the trusted base-branch tip (never the PR head) and run as `bash <script> <merge_base> <head_sha>`; the kit parses its `total changed code LOC = N` output (override with an optional `pattern` regex) and uses that total as the authoritative counted lines. If the script fails or produces no match, the kit falls back to the generic numstat count and records the fallback in `meta.json.size_policy`. In trusted CI this script runs normally. Locally it is disabled by default and runs only with an explicit user opt-in (see [section 8](#8-local-preflight-review-optional)).

To disable review for a PR, add the label `skip-ai-review` or `no-ai-review` (configurable in `config/review.defaults.json`). The skip list is read from the effective policy, so a repository overlay can add or remove skip labels. Drafts are skipped.

## 7. Local OpenCode alignment

The same rules are installed as coding directives for implementer agents:

- Kit copy: `directives/IMPLEMENTER.md`
- Local copy: `~/.config/opencode/instructions/IMPLEMENTER.md`, referenced from `~/.config/opencode/opencode.jsonc` via the `instructions` array.

The two skills are also installed globally under `~/.agents/skills/` with project copies in this repo. The review CI uses the kit's own pinned copies in `.agents/skills/`, copied into the trusted XDG config.

## 8. Local preflight review (optional)

Install the global local preflight tooling from a kit checkout:

```bash
python3 scripts/install_local.py
```

This copies the kit (`scripts`, `config`, `prompts`, `directives`, `.agents`) to `$XDG_DATA_HOME/opencode-review/kit` (default `~/.local/share/opencode-review/kit`, with a `VERSION` file), writes the global `/pre-review` command to `$XDG_CONFIG_HOME/opencode/commands/pre-review.md` and a read-only `local-review` subagent to `$XDG_CONFIG_HOME/opencode/agents/local-review.md` (config default `~/.config/opencode`), and seeds `$XDG_CONFIG_HOME/opencode/review/config.json` only if absent. The subagent's default model comes from `local.model_role` (default `reviewer` -> SubQ Savant 1.4 Free), and its permissions deny write/shell/web/subagent tools by default while allowing read/glob/grep (with `.env*` denied) and the preflight context directory. The installer adds no git hooks, does not edit existing `opencode.jsonc`/plugins or API keys, and is idempotent. Ownership markers (`.opencode-review-kit-owned` in the kit dir, `.opencode-review-installed` in the data dir) protect existing directories: it refuses to overwrite or delete a non-owned directory unless `--force` is passed. `--uninstall` removes only the owned kit dir, `VERSION`, the ownership markers, and the marked command/agent files, while preserving `context/`, unrelated files, and your user config (the data dir is removed only if empty). `--purge` removes the entire data dir only when it is owned.

Inside OpenCode in a git repository, `/pre-review` runs:

```bash
python3 scripts/local_review.py prepare
```

`prepare` applies the layered local policy (kit defaults, the baseline `quick` profile, user config, then working-tree repository config; explicit layers override the profile), resolves the repository root even when invoked from a subdirectory, and computes the diff from the merge-base against a snapshot of the working tree. The snapshot uses a temporary git index (`read-tree HEAD`, `add -A`, `write-tree`, `commit-tree`) and includes tracked, staged, and untracked non-ignored changes; it writes only unreachable git objects and leaves the real index, refs, and working tree untouched (snapshot errors fail closed). The context pack is written under `$XDG_DATA_HOME/opencode-review/context/<timestamp>-<sha>/` by default (honoring `OPENCODE_REVIEW_CONTEXT_ROOT`, `--context-root`, or `local.context_root`; older packs are pruned to the last 10) containing `preflight.md`, `meta.json`, `policy.json`, `diff.patch`, `diffstat.txt`, and `review-instructions.md`. It makes no API calls and runs no tests, linters, builds, or code graph.

An explicit `--base`/`local.base_ref` that cannot be resolved fails closed with no fallback; otherwise base detection tries `origin/HEAD`, `origin/main`, then `main`. `prepare` also accepts `--profile`, `--context-root`, `--user-config`, and `--allow-repo-scripts`.

Repository-controlled `size_policy` scripts do not run locally by default. They execute only with an explicit opt-in from the raw user config (`local.allow_repo_scripts: true`), `OPENCODE_REVIEW_ALLOW_REPO_SCRIPTS=1`/`true`, or `--allow-repo-scripts`; repository config cannot opt in. When skipped, the generic count is shown but the limit check is not authoritative, no deterministic changed-line blocker is derived from it, and a warning is emitted. When opted in, the script runs as in trusted CI. The read-only reviewer returns a concise Markdown preflight report. The `quick` profile is one cheap SubQ pass with Minor cap 3 and no graph — fast advisory pre-PR screening, while the trusted remote workflow remains the formal gate.

## 9. Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| `Review skipped: ... draft` | Draft PR; mark ready for review |
| `workflow_run` did not trigger | Caller workflows not on default branch or workflow name mismatch |
| `Set ... OPENCODE_API_KEY` | Missing secret or key lacks OpenCode Go access |
| `configured models are not available in CI` | Key/workspace does not include the OpenCode Go models |
| Graph status `unavailable` | code-review-graph build/detect failed; review still runs without graph evidence |
| Review report validation failed | Model output did not satisfy the schema, Minor policy, configured verifier IDs/families, or policy constraints; inspect the `Validate review report` step log and re-run |
| Invalid policy (`PolicyError`: schema/limits/rules/roster/family constraint error) | Fix the invalid layered policy, usually `.opencode/review/config.json` on the base branch (or `$XDG_CONFIG_HOME/opencode/review/config.json` locally); keep `schema_version: 2`, valid limits/severities/rules, and `models`/`families`/`model_families`/`role_constraints`/`allowed_model_bases` consistent |
| `unknown review profile '...'` | Local `local.profile`, `OPENCODE_REVIEW_PROFILE`, or `--profile` names a profile not defined in `local.profiles`/`profiles`; use `quick` or a configured profile name |
| Local preflight `/pre-review` missing or `Local preflight preparation failed` | Run `python3 scripts/install_local.py`; run inside a git repository. An explicit `--base`/`local.base_ref` must resolve (invalid explicit refs fail closed); otherwise `origin/HEAD`, `origin/main`, or `main` must exist. If install/uninstall refuses a non-owned directory or a non-kit command/agent file, re-run with `--force` (or move the file). |
| Local size policy script not executed | Repository `size_policy` scripts are disabled locally by default; opt in with `--allow-repo-scripts`, `OPENCODE_REVIEW_ALLOW_REPO_SCRIPTS=1`, or `local.allow_repo_scripts: true` in the user config only if you trust the repository |
| Inline comments missing | Findings could not be anchored to diff lines (or inline review rejected by GitHub); they remain in the summary table |

## 10. Updating the kit

1. Run tests. 2. Commit and push kit changes. 3. Update `{{KIT_SHA}}`/`kit_ref` in each product repo's caller workflows (rerun `install_caller.py --force`). 4. Optionally bump `opencode_version` and the pinned `code-review-graph` version in `config/review.defaults.json` and `review.yml`. 5. If you installed local preflight, re-run `python3 scripts/install_local.py` from the updated kit checkout.
