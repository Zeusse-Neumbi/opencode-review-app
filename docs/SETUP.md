# Setup guide

## 1. Prerequisites

- GitHub repository with Actions enabled. The kit repo is referenced by reusable workflow calls; product repos call it by pinned commit SHA.
- **OpenCode Console** workspace with the fixed three-model roster available: SubQ Savant 1.4 Free (`opencode` provider/free model), DeepSeek V4.1 Flash 1214 and Muse Ember 1.1 (via the Console-connected OpenRouter provider).
- An OpenCode Console **service account** API key (`oc_sk_...`) with `Models: Request` permission (Models only preset).
- The Console **provider connection URL** for your connected OpenRouter provider:
  - In OpenCode Console → Providers → open the connected provider; copy the Console API URL, e.g. `https://opencode.ai/inference/custom/conn_...`.
  - The key is billed to the service account/workspace; usage counts against workspace budgets.
- Node.js/npm on `ubuntu-latest` (preinstalled) and Python 3.12 via `actions/setup-python`.

## 2. Pin the kit

Push this repository and take the full 40-character SHA of the commit you want product repos to use. The reusable workflows are referenced at that SHA; bump it deliberately when updating the kit.

```bash
git add -A && git commit -m "Add OpenCode review kit"
git push
git rev-parse HEAD
```

## 3. Configure each product repository

Repository settings → Secrets and variables → Actions:

- **Secret** `OPENCODE_API_KEY`: Console service-account key (models request only).
- **Variable** `OPENCODE_CONSOLE_BASE_URL`: Console provider connection URL.
- Models are fixed by policy (SubQ Savant 1.4 Free, DeepSeek V4.1 Flash 1214, Muse Ember 1.1, all `#high`); do not override with other models.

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

- `success` — review passed (no Critical/Major findings and no policy blocker)
- `neutral` — rounds 1–2 have blocking findings (not a hard wall)
- `failure` — rejected after 3 review rounds (or review infrastructure failed)

The bot cannot auto-approve on most repositories; the check run + review comments are the gate. `REQUEST_CHANGES` is submitted on rejection; if GitHub rejects that event for the token, the workflow falls back to a `COMMENT` review, the `opencode-review/rejected` label, and the failed check run.

## 6. Per-repository customization

Create these files on the **base branch** (they are loaded from the merge base, never from the PR head):

- `.opencode/review/instructions.md` — repository-specific review guidance/standards (max 15,000 chars per file).
- `.opencode/review/config.json` — optional:
  ```json
  {
    "extra_exclude_globs": ["**/fixtures/**"],
    "instruction_files": [".opencode/review/instructions.md", ".opencode/review/merge-risk.md"],
    "merge_risk_instructions": "Database migrations and billing changes are high risk."
  }
  ```
  `extra_exclude_globs` only extends the generated/lockfile exclusions used for the 500-line count; the limit itself cannot be raised.

  For repositories that already define their own changed-line policy, point the kit at the trusted base-branch script:
  ```json
  {
    "size_policy": {
      "type": "repo_script",
      "path": "scripts/check_pr_size.sh"
    }
  }
  ```
  The script is loaded from the merge-base commit (never the PR head) and run as `bash <script> <merge_base> <head_sha>`; the kit parses its `total changed code LOC = N` output (override with an optional `pattern` regex) and uses that total as the authoritative counted lines. If the script fails or produces no match, the kit falls back to the generic numstat count and records the fallback in `meta.json.size_policy`.

To disable review for a PR, add the label `skip-ai-review` or `no-ai-review` (configurable in `config/review.defaults.json`). Drafts are skipped.

## 7. Local OpenCode alignment

The same rules are installed as coding directives for implementer agents:

- Kit copy: `directives/IMPLEMENTER.md`
- Local copy: `~/.config/opencode/instructions/IMPLEMENTER.md`, referenced from `~/.config/opencode/opencode.jsonc` via the `instructions` array.

The two skills are also installed globally under `~/.agents/skills/` with project copies in this repo. The review CI uses the kit's own pinned copies in `.agents/skills/`, copied into the trusted XDG config.

## 8. Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| `Review skipped: ... draft` | Draft PR; mark ready for review |
| `workflow_run` did not trigger | Caller workflows not on default branch or workflow name mismatch |
| `Set ... OPENCODE_CONSOLE_BASE_URL` | Missing repo/org variable |
| `Set ... OPENCODE_API_KEY` | Missing secret or service account lacks `Models: Request` |
| `configured models are not available in CI` | Provider URL/workspace does not enable the configured models, or override variables point at unknown IDs |
| Graph status `unavailable` | code-review-graph build/detect failed; review still runs without graph evidence |
| Review report validation failed | Model output did not satisfy the schema or cross-family verification; inspect the `Validate review report` step log and re-run |
| Inline comments missing | Findings could not be anchored to diff lines (or inline review rejected by GitHub); they remain in the summary table |

## 9. Updating the kit

1. Run tests. 2. Commit and push kit changes. 3. Update `{{KIT_SHA}}`/`kit_ref` in each product repo's caller workflows (rerun `install_caller.py --force`). 4. Optionally bump `opencode_version` and the pinned `code-review-graph` version in `config/review.defaults.json` and `review.yml`.
