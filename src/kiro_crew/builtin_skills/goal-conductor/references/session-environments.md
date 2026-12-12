# Conducting from a session environment

Read this before you plan a round when your session's files and shell live in a
remote workspace (a Coder, Sprites or boxd session environment; your session's
start notice says so). Your engine and the Crew tools still run on the gateway
machine; only file and shell work happens in the workspace.

- **Each worker starts its own workspace on your profile.** `work_dispatch`
  and `session_create` bind each worker, and each worker's own workers, to your
  environment's profile, and each one's first turn starts a billed workspace of
  its own, kept by the provider's normal retention. Workers do not see your
  files or each other's: a seed names the repository to clone, and the work
  comes back as a pushed branch and a pull request. Each worker keeps
  `work_brief`, `work_report` and the tools its agent mounts, so its reports
  reach your ledger as a local worker's do. Dispatch only as many as the work
  needs: every one is a workspace someone pays for.
- **Write `pr_checks`, `pr_merged` or `human_approval` bars.** `accept_eval`
  runs on the gateway machine, so a `file` or `git_commit` bar reads that
  machine's disk, not the workspace: a file or commit the worker made there
  never passes. End the work in a pushed branch and a pull request instead.
- **Workers need the KAS backend.** Only KAS can run in a remote workspace, so
  a worker on another harness is refused at creation with
  `environment_needs_kas`. Leave `backend` unset (or `kas`); on that refusal,
  tell the person rather than retrying.
- **No `workflow_run` or `task_run` in a seed.** Both act on the gateway
  machine and are refused in a remote session. Leave the large-item
  `workflow_run` line (`references/dispatch.md`) out; the worker orders its
  own steps.
- **No shell fallback for the evaluator.** Your shell commands run in the
  workspace, where this skill's `scripts/` do not exist. Use the `accept_eval`
  tool; without it, ask the person to settle the bar.
- **Opening the pull request.** `git push` from the workspace goes through the
  gateway's git proxy, but `gh` works only if the workspace has it and a login.
  A worker that cannot open its PR reports `blocked` with its pushed branch;
  pass that to the person.
