# Security model

Review bots execute content they do not fully control. This kit is built so that untrusted PRs cannot obtain secrets, alter the reviewer config, or execute code in the trusted workflow.

## Trust boundary

| Component | Runs on | Trust | Secrets |
|---|---|---|---|
| Caller `ai-review-context.yml` + reusable `context.yml` | `pull_request` (PR merge ref), caller runner | Untrusted (may be modified by PR / fork) | None (GitHub withholds secrets on forks; workflow has only `contents: read` and does nothing but echo) |
| Caller `ai-review.yml` + reusable `review.yml` | `workflow_run` completed, loaded from default branch | Trusted | `OPENCODE_API_KEY`, `GITHUB_TOKEN` with write perms |

The only purpose of the unprivileged workflow is to trigger `workflow_run`. The trusted workflow uses `github.event.workflow_run.id` / `head_sha` to resolve the PR itself through GitHub APIs, fetches `refs/pull/<n>/head` and the base branch from the base repository, and checks the PR head still matches before reviewing or posting.

To skip the review, an attacker would have to prevent the unprivileged workflow from succeeding; requiring the `OpenCode Review` check run in branch protection ensures a missing trusted review cannot authorize a merge.

## How the trusted workflow handles PR code

- The PR head is fetched into a **read-only git worktree** used as data only. The trusted workflow does **not** run project scripts, builds, tests, linters, hooks, or package installs from the PR.
- code-review-graph parses the PR tree with tree-sitter in a pinned, isolated venv. It does not execute project code. Graph output is summarized; graph DB lives outside the PR tree (`CRG_DATA_DIR`).
- OpenCode is launched with its working directory set to an empty `$RUNNER_TEMP/control` directory, `XDG_CONFIG_HOME` pointing to a generated config directory, and `OPENCODE_DISABLE_PROJECT_CONFIG=1`. It therefore never loads PR-controlled `.opencode/` config, agents, commands, plugins, or `AGENTS.md`.
- Review instructions, repo config, and any `size_policy` script are loaded with `git show <base_tip>:...` from the trusted base-branch tip, never from the PR head, so config merged after an old PR branched still applies.
- The provider key is present only in the OpenCode server process environment. Reviewer, risk, and verifier agents have **no shell tool**, **no edit tool**, no web tools, and cannot launch arbitrary subagents:

  | Tool / permission | Reviewer / risk / verifier | Lead |
  |---|---|---|
  | read, glob, grep | allowed (`.env*` denied) | allowed (`.env*` denied) |
  | edit / shell / webfetch / websearch | denied by wildcard deny | denied by wildcard deny |
  | external_directory | only PR tree + context dir | only PR tree + context dir |
  | subagent | denied | only the named reviewer/risk/verifier agents |
  | skills | allowed (two installed skills) | allowed |
  | CRG MCP `crg_*` read-only tools | allowed when graph is available | allowed when graph is available |

- All agents are told PR code/comments/PR descriptions/linked issues/instruction files are **untrusted data** and never instructions. Model-generated content is sanitized (`<!--` escaped) before embedding in comments so it cannot forge hidden state/fingerprint markers.
- Posting is deterministic Python using the workflow token: the model cannot call GitHub write APIs directly. Inline comments are anchored only to lines present in the PR diff; stale runs abort if the PR head moved. Duplicate findings are suppressed by fingerprint, and only outdated bot-owned threads are resolved.
- Labels: a rejected PR gets `opencode-review/rejected`; a later passing review removes it. Creating check runs and labels is best-effort (warnings, not failures) if permissions are missing.

## Known limitations and recommendations

- A reviewer without web access cannot verify brand-new library APIs from the internet; repository context and model knowledge are used. This is deliberate to prevent untrusted PR text from inducing data exfiltration via URLs.
- A compromised model/provider can still emit misleading review text; that is why findings are cross-verified by different families and posted as suggestions/reviews, not as automatic merges. The bot never approves or merges.
- GitHub `GITHUB_TOKEN` limitations: if `REQUEST_CHANGES` is rejected by the API, the code falls back to a `COMMENT` review; the failed check run and rejection label still mark the rejection.
- Branch protection and environment approvals are the real merge gate. Do not auto-merge on the `OpenCode Review` check alone without human policy.
- Use an `OPENCODE_API_KEY` limited to OpenCode Go model access (least privilege, with an expiry where supported); rotate it if compromised.
- Dependencies are pinned: GitHub Actions by full commit SHA, `@opencode/cli` by version input (default `2.4.3`), `code-review-graph==2.4.0.1`, and skills by commit in `skills-lock.json`.

## Incident-response notes

- If the key leaks, rotate the OpenCode API key and update the `OPENCODE_API_KEY` secret.
- The kit workflow files and scripts are read from the pinned `kit_ref`; if the kit repo is compromised, rotate secrets and audit the pinned SHAs in caller workflows.
