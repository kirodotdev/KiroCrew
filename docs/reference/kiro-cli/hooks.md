# Hooks

Source: https://kiro.dev/docs/hooks/, plus its `types` and `actions` subpages
(fetched 2026-09-06; the former `/docs/cli/hooks/` redirects there — hooks are
documented as one page across every surface).

> **Carries local additions.** Kiro Crew's fail-closed `PreToolUse` exit contract,
> its command-length limit, its `PostToolUse` `tool_response` keys and its notes
> on output size and caching have no upstream counterpart. A re-fetch must
> preserve them.

Execute custom commands, or inject an agent prompt, at specific points during
agent lifecycle and tool execution.

## Hook files

CLI 3.0 added standalone hook files at `.kiro/hooks/<id>.json`, activated when a
session starts. Any `.json` filename works and one file can define several hooks.
The embedded `hooks` field in an agent config still loads, and
`kiro-cli agent migrate` converts a 2.x config to the standalone form.

```json
{
  "version": "v1",
  "hooks": [
    {
      "name": "guard-writes",
      "trigger": "PreToolUse",
      "matcher": "fs_write",
      "action": { "type": "command", "command": "./guard.sh" }
    }
  ]
}
```

`action.type` is `command` (a shell command, receiving the event on STDIN) or
`agent` (a prompt injected into the conversation, which costs credits because it
starts an agent loop). `enabled: false` skips a hook without deleting it.

## Hook event

Hooks receive JSON via STDIN:

```json
{
  "hook_event_name": "preToolUse",
  "cwd": "/current/working/directory",
  "session_id": "abc123-def456-789",
  "tool_name": "read",
  "tool_input": { ... }
}
```

An MCP tool arrives under its namespaced name, such as `@postgres/query`.

## Hook output

- **Exit 0**: succeeded, STDOUT captured. For AgentSpawn/UserPromptSubmit the
  STDOUT is injected into context; for PreToolUse this is a delivered "allow".
- **Exit 2**: deny, on the gating events (PreToolUse and UserPromptSubmit here;
  upstream also lists the IDE's PreTaskExec), with STDERR returned to the LLM.
  On non-gating events an exit 2 is not a gate — its block marker is surfaced
  as injected context text rather than denying anything.
- **Any other exit** — including a timeout, a crash, or an unexecutable
  command:
  - **PreToolUse**, for a hook on Kiro Crew's own Hooks page: the tool call is
    **blocked** (fail closed). A gating hook that cannot deliver a verdict
    resolves to deny, so breaking, slowing, or deleting a deny hook cannot
    silently disable the policy it enforces. The block detail prefers
    `result.error`, then STDERR, then `exited with code N`.
  - **PreToolUse**, for an agent-spec hook that Kiro Crew runs itself (see
    below): kiro-cli's contract holds, so a crash, kill or timeout is a warning
    and the tool goes ahead. A spec hook that a policy (governance or the shell
    deny list) refused to run blocks the call, with the refusal as the reason.
  - **All other events**: warn-only — execution continues.

  Whatever the event, a hook run that ends in any exit other than 0 or 2 (a
  timeout or crash included) is logged once, as a WARNING
  `Hook <name> (<event>) failed: <detail>`, where the detail is `result.error`,
  else the tail of STDERR, else `exited with code N`; a Hooks-page Test run
  shows its result on the page instead. On a dashboard turn, a PreToolUse call
  the failure blocks also logs that block, at ERROR.

There is no per-hook advisory/fail-open opt-out for PreToolUse.

On Windows, kiro-cli's v2 engine runs a spec hook through PowerShell
`-Command`, which reports 1 for any program that fails, so an exit 2 there
would be a warning, not a deny. Kiro Crew writes each hook it puts in a spec
(from `agent.kiro_hooks` and `~/.kiro/hooks`) with a second line,
`$ok = $?; exit $(if ($ok) { 0 } elseif ($LASTEXITCODE) { $LASTEXITCODE } else { 1 })`, which exits 0 when the hook succeeded and otherwise hands PowerShell
the hook's own nonzero code, or 1 when it has none (a hook file that is
gone). A `.ps1` hook asks for a warning with `exit 1`. cmd.exe, which
kiro-cli v3 and Kiro Crew's own runner use, runs only the first line. A hook you
write into a spec by hand needs the same second line to deny under v2.

## Tool matching

Use `matcher` field. Supports canonical names and aliases:

- `"fs_write"` or `"write"` — match write tool
- `"fs_read"` or `"read"` — match read tool
- `"execute_bash"` or `"shell"` — match shell
- `"use_aws"` or `"aws"` — match the AWS CLI tool
- `"@git"` — all tools from git MCP server
- `"@git/status"` — specific MCP tool
- `"*"` — all tools
- `"@builtin"` — all built-in tools only

No matcher applies the hook to every tool.

## Hook types

### AgentSpawn
Runs when agent is activated, with no tool context. Exit 0 → STDOUT added to context.

### UserPromptSubmit
Runs when user submits prompt. Receives `prompt` field. Exit 0 → STDOUT added to context; exit 2 blocks the submission.

### PreToolUse
Runs before tool execution and gates the tool call: exit 0 allows, exit 2
denies. On a Kiro Crew Hooks-page hook, **any other exit** (timeout, crash,
unexecutable command) also blocks the tool — a hook that cannot deliver a
verdict fails closed; an agent-spec hook keeps kiro-cli's warn-and-continue
contract (see Hook output). Receives `tool_name`, `tool_input`.

### PostToolUse
Runs after tool execution. Receives `tool_name`, `tool_input`, `tool_response`.

Where Kiro Crew fires `PostToolUse` itself for a Hooks-page hook,
`tool_response.output` is the redacted tool output cut to its first 2,000
characters. Two keys beside it say whether it was cut: `truncated` (`true` when
the redacted output was longer) and `output_length` (the length of the redacted
text `output` was cut from). Kiro Crew holds a tool result it reads over ACP to
no more than about 8,000 characters, so a longer result reports that shortened
length.

A hook Kiro Crew runs in the harness's place, an agent spec's own or a
`~/.kiro/hooks` file, gets that redacted output uncut, as kiro-cli gives the
hooks it runs the whole result. A result the 8,000-character hold cut reaches it
as the redacted result up to 30,000 characters, the figure kiro-cli is reported
to hand such a hook of an MCP result; `output_length` is its length and
`truncated` is `true` only when that 30,000 bound cut it. A hook kiro-cli runs
itself gets kiro-cli's own payload.

### Stop
Runs when assistant finishes responding (end of each turn). No matcher. Useful
for post-processing. Upstream documents a block decision: a Stop hook that exits
0 and prints `{"decision": "block", "reason": "..."}` on STDOUT sends the reason
back as a new user message and the agent keeps going, which is how a script
gates a turn on tests or lint.

## Timeout

Default 30s (30,000ms). Configure with `timeout_ms`.

## Command length (Kiro Crew)

Where Crew runs an agent's spec hooks itself (KAS, goose, opencode, strands),
a hook's `command` has a length limit that depends on how the spec writes it:

| Spec form | Limit |
|---|---|
| Object form (`"hooks": {"preToolUse": [...]}`) | 20,480 characters |
| Hook documents (`"hooks": [{"trigger": ...}]`) | 4,096 characters |

Kiro Crew does not run a spec hook whose command is longer, and logs a warning.
A new dashboard chat session also gets one notice naming the hook's event and
matcher, the command's length and its limit.
On Windows a hook runs through cmd.exe, which does not start a command line
longer than 8,191 characters. The line also holds cmd.exe's own path and
` /c ""` (`C:\Windows\system32\cmd.exe /c ""` with the default `ComSpec`), so an
object-form command longer than 8,158 characters (counted in UTF-16 units)
never runs there. Kiro Crew logs a warning for such a hook and shows the same
notice, naming that limit.
To run longer logic, put it in a script file and call that script from the
hook, for example `"command": "~/.kiro/hooks/check.sh"`.

## Output size (Kiro Crew)

Where Kiro Crew runs an agent's spec hooks itself (KAS, goose, opencode and
strands, and claude and codex for every event but `preToolUse`), an object-form hook's
`max_output_size` cuts its STDOUT at that many UTF-8 bytes, after redaction,
and appends a truncation marker. Every hook's stream is capped at 64 KiB as
well, so a larger value, or none, leaves that cap.

## Caching

`cache_ttl_seconds`: 0 = no caching (default), >0 = cache successful results. AgentSpawn hooks never cached.

Where Kiro Crew runs an agent's spec hooks itself, `cache_ttl_seconds` is not
honoured: the hook runs on every event, and the log names it once.
