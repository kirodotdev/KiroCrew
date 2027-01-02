# Task Runner

The task runner executes multi-step autonomous tasks from spec files. It's useful for complex workflows that need structured execution with progress tracking.

## Running a Task

### Via Chat

In a dashboard chat, ask naturally: "run the task in my-task/spec.md". The agent
starts it with the `task_run` tool.

### Via Dashboard

Open the **Task Runner** page (in the **Apps** section of the left rail, or press
**Alt+P** / **Option+P**) and use **New Task**. Describe the task in plain words
(**Compose**), paste or upload a spec (**From Spec**), or paste or upload a YAML
plan (**From YAML**). Then press **Run**, or **Plan** to review the steps before
they run. The page has no spec-path field; a spec path is accepted by
`kirocrew run`, the `task_run` tool, the `task run` keyword below and
`POST /api/taskrunner`.

### Switching it on and off

Task Runner starts off on a new install. After an upgrade it stays as it was. Turn it on with the **Show Task
Runner** switch in **Settings > Display > Sidebar** (or
`kirocrew config set taskrunner.enabled true`). Off, its row leaves the left rail
and Search Everywhere, and the gateway refuses new starts from the page, the agent
tool, the chat keyword and a saved plan workflow with a message that says where to
turn it on; `kirocrew run` on the host does not read the switch. Work already
under way carries on, and the page still opens from a link or **Alt+P** /
**Option+P**.

### Via Slack

```
task run <path-to-spec>
task run status
task run cancel
```

`project run` is an alias for `task run`. A bare `run <path>`, `run status` or
`run cancel` is not a command: it reaches the agent as an ordinary message.

### Via CLI

```bash
kirocrew run TASK.md
kirocrew run TASK.md --fresh
kirocrew run TASK.md --no-test
kirocrew run TASK.md --timeout 3600
```

When a run failed or you stopped it with Ctrl+C, the same command goes on after the
finished steps. After a completed run, after a change to the task file, or with `--fresh`,
it does every step.

### Via MCP Tool

The `task_run` MCP tool accepts a spec file path or inline content:

```
task_run(spec="path/to/spec.md")
task_run(spec="__inline__: Step 1: do X\nStep 2: do Y")
```

`spec` is required; `name` is optional and is otherwise derived from the spec.
`include_memory` (boolean) is optional too: left unset, `agent.subagent_memory`
decides whether the run's steps get your memory.

The chat gets no message when the run ends. The **Task Runner** page shows when and
how it ended.

## Where the Work Lands

A run is started for one folder. Files its steps write by a relative path go there, or, in
a git repository, to a separate checkout of the whole repository (see below).

- Started from the **Task Runner** page: the workspace folder you set there.
- Started from a chat, Slack, the `task_run` tool or `kirocrew run`: the folder in
  `taskrunner.workspace_dir`. When that is not set, a folder named after the spec
  file inside Kiro Crew's own work folder. It is **not** the folder the spec file is in.

To have such a run change a repository, set `taskrunner.workspace_dir` to it, or start
the run from the page.

In a git repository the steps work at the top of a separate checkout of the whole
repository, on a new branch, also when the run was started for a subfolder. Look for the
result on that branch, not in your own checkout. For example, in a run started for
`repo/packages/api`, a file written as `result.txt` is at the top of the branch, not in
`packages/api`. When that checkout cannot be made at the start (a repository with no
commit, for one), the steps work straight in the folder.

The agent's reply, `kirocrew run` and the notice of a completed run name the folder. That
notice also names the branch, if there is one.

## Spec File Format

A nonempty text or Markdown file is accepted. The runner sends its content to the task decomposer, which derives executable steps; Markdown headings and numbered steps are a useful convention, not a required schema.

```markdown
# Task: Implement Feature X

## Steps

1. Read the current implementation in `src/module.py`
2. Add the new function `process_data()`
3. Write tests in `test/test_module.py`
4. Run `pytest` and fix any failures
```

## Tool Approval

Approval depends on how the run was launched:

- **Dashboard / chat / Slack `task run`** (inside the gateway): tool calls that aren't allow/deny-listed **prompt** interactively. With `agent.tool_approval_timeout_secs` at its default, a call the step's own agent makes waits 30 seconds for the answer; then the step goes on with other work and the card stays open for up to 2 hours. With another positive value, or for a call Kiro Crew cannot name exactly (a sub-agent's call, a Claude shell call), the step waits on the card until you answer or its window ends. If you approve a card the step went past, the step is told and can make the same call again with the same arguments; if you reject it or nobody answers, the step is told not to make it. A step that has nothing else to do waits for your answer. The end of the step's attempt closes its open cards.
- **`kirocrew run TASK.md`** (standalone CLI): no interactive channel, so it's **deny-by-default** — a tool runs only if it matches `hooks.auto_approve_tools`; otherwise it's rejected and logged with `reason: headless_no_authorization`. (`TOOL_DENY` / `auto_deny_tools` always wins; the allowlist works with or without a handler.) A step with a call rejected this way did not do its work, so it fails on that attempt, with no retry or re-plan, and the run fails with it: `kirocrew run` exits 1 and its error says how many calls were refused.

During **step execution**, an allowlisted **shell** tool is additionally
verified before the grant is honoured: each program name in the command must
still resolve to the program it appears to name. A name that is shadowed on
`PATH`, resolves inside a tree the agent can write (the project checkout,
`.venv/bin`, `node_modules/.bin`), or has never been identified by a dashboard
approval is declined — interactively launched runs fall back to the prompt;
headless runs record the decline as `reason: name_grant` with the refusal
code, then reject the tool as `reason: headless_no_authorization` (the same
deny-by-default row as an unmatched tool). On Windows this verification cannot
model the shell's lookup at all, so headless shell auto-approve is declined
entirely there. This is deliberate: an unattended run is exactly where a
planted `~/.local/bin/head` would otherwise inherit the grant with nobody
watching. Programs the system directories carry (`/usr/bin/pytest` installed
system-wide) keep auto-approving; a project-local `.venv/bin/pytest` needs the
interactive prompt (or a dashboard-approved identity) instead.

To let `kirocrew run` use tools, allowlist them in `~/.kiro/crew/config.json`:

```json
{
  "hooks": {
    "auto_approve_tools": ["read", "Reading *", "Running: pytest *", "fs_write"]
  }
}
```

Patterns support `*` globs. A shell pattern is matched against the command that runs, with or without the `Running: ` prefix, one part at a time: each part of a chain or pipe needs a pattern (`pytest -x | tail -50` also needs `tail *`), a part that writes to a file needs a pattern that spells the write, and a command with a substitution (`$(...)`, backticks, `<(...)`), or holding `#`, `<<`, `$'` or `${` together with a `;`, `|`, `&` or line break inside quotes, runs only under `*`. Other patterns match the tool title, with or without the `Reading ` prefix, except an MCP tool call whose identity Kiro Crew verified: write it as `@server/tool` (or `Running: @server/tool`), since the `mcp__server__tool` spelling never approves it and the config load warns about it. Scope it to the tools the task needs — a blanket `*` re-opens the gap. Or run from the dashboard to approve interactively instead.

## Test Verification

A step that completes is not thereby verified. To verify each step, set the
command in `~/.kiro/crew/config.json`. The next run uses it, with no restart,
and a run already going keeps the command it started with:

```json
{
  "taskrunner": {
    "test_command": ["python", "-m", "pytest", "-q"],
    "require_verification": false
  }
}
```

The command is an argument list, run without a shell in the run's work
directory after every step; exit 0 verifies the step. On Windows a `.cmd` or
`.bat` program, such as `npm`, `pnpm` or `yarn`, starts through `cmd.exe`,
which reads its arguments as a terminal does. Each step reports one
verdict: `passed`, `failed`, `skipped` (tests turned off with `--no-test`, or
the command could not start) or `not_configured`, and the completion summary
counts only `passed` as verified. A failing run is retried like any other step
failure. Choose a command that exits non-zero when it finds no tests (pytest
does).

With `require_verification` set to `true`, a step passes only when its command
exited 0, and a run with no command to run (none configured, or `--no-test`)
fails before its first step.

## Progress Tracking

The Task Runner page lists each run with its state — running, completed,
failed, cancelled or planned — and its step progress.

A run moves through planning and running states, then finishes as completed, failed, cancelled, or paused. Paused, cancelled, and failed runs can be restarted from the saved plan. A new
start of the same task file from a chat, Slack or a schedule does every step again when the
last run completed or the file has changed. After a run that did not complete, it skips the
steps that run finished.

## Refining a Request

Before a run, **Refine into Spec** (on the Compose tab) turns a plain request into
a structured spec. It makes no tool calls and asks no questions: every tool
request it raises is refused and audited.

After a run completes, press **Chat** to continue from its results in an
ordinary chat.

## Choosing the Agent

The agent is chosen per run, not by the spec: use the **Agent** selector on the
Task Runner page, or the `agent` field of `POST /api/taskrunner`.

## Cancellation

Cancel a running task via:
- Dashboard: the **Cancel** button on the run
- Slack: `task run cancel`
- API: `POST /api/taskrunner/cancel`
