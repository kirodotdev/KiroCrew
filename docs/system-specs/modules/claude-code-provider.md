# Claude Code provider — a selectable ACP harness

## Public provider boundary

`AgentConfig.provider` admits only the ACP provider, and
`KiroCrewConfig.create_provider_factory()` constructs `AcpProvider`. Harness
choice is a separate field, `agent.acp_backend`. The public baseline currently
selects kiro-cli (`ACP_BACKEND_KIRO`, the empty string), Claude, KAS, Strands,
Codex, OpenCode, Pi, goose, DeepSeek, Copilot, MiMo Code and Antigravity -- every id
in `ACP_BACKENDS_KNOWN` (`BASELINE_SELECTABLE_BACKENDS`). DeepSeek is
selectable because Crew's gate plugin routes its tool calls through the host
permission gate (`Routing.VERIFIED_GATE_EXTENSION`, `agent_sdk/backends_routing.py`).
`test_baseline_ships_every_known_backend` pins the baseline as
`ACP_BACKENDS_KNOWN - NOT_SHIPPED_SELECTABLE`, where `NOT_SHIPPED_SELECTABLE` is a
test-side set of known-but-unshipped ids, not a product allowlist; it is empty.

`DefaultProviderRegistry` registers no extra backend. The protocol hook remains
for editions, but `register_selectable_backend` accepts only a core-known harness
whose `ACP_BACKEND_ROUTING` verdict is not `UNVERIFIED`; it refuses both unknown
ids and known-but-ungated harnesses. Adding a genuinely new harness therefore
requires core definitions and an established routing contract, not just a call to
the register. Once accepted, registration reaches the config gate, dashboard
PATCH allowlist, and `GET /api/config/schema` together
(`test_a_registered_backend_reaches_the_allowlist`,
`test_a_registered_backend_reaches_the_schema_endpoint`).

`acp_backends.resolve_selected_backend()` normalizes an `agent.acp_backend` value
this deployment cannot select to the Kiro harness. This boundary is load-bearing:
`AcpProvider` rejects unknown harnesses, so normalization prevents a persisted or
hand-edited value from becoming a startup failure.
`TestConfigRoundTrip.test_unselectable_explicit_values_degrade_to_the_kas_floor` exercises
that path, and `test_harness_parity.test_unselectable_backend_degrades_to_default`
asserts the outcome against the live registry rather than a hardcoded verdict —
which is why `claude` *survives* that gate instead of degrading.

Selectable is not the same as usable, and it is not the same as permitted.
Whether a *deployment* may pick a registered harness is answered by the
`agent_backend` governance scope narrowing the registry
(`apply_selectable_denials`, floored at `GOVERNANCE_FLOOR_BACKEND` = KAS).
Whether a *machine* can run it is answered by `agent_sdk.probe_backend`.

## The Claude harness

`acp/harness/claude.py` owns the whole Claude launch, and it is a live path on a
plain public build:

- `ClaudeAcpClient` (`acp/client_claude.py`) serves `ACP_BACKEND_CLAUDE`, and `AcpClient._spawn`
  hands the launch to that host's adapter, `ClaudeLaunch`
  (`acp.harness.process_adapter_for`).
- `_resolve_claude_acp_bin()` finds the `claude-agent-acp` Node entry script and
  returns `(argv, searched_path)`; the result is memoized process-wide in
  `_claude_acp_argv_cache` until an install re-check clears it
  (`agent_sdk.drivers.acp.forget_cached_resolution`), so the search runs once per
  install state and the "not found" message
  names exactly the directories that were searched.
- The adapter is a Node.js program. An entry the ladder hands back alone (an
  executable npm bin) runs as-is, so its `#!/usr/bin/env node` line picks the Node.
  Before every launch, on both drivers, `_refuse_claude_without_node` asks
  `pi_node.shebang_node_missing` whether that shebang finds any `node` on the PATH
  the child gets, built as `acp.launch` builds it: the spawn's `extra_env` over the
  gateway's `PATH`, `augmented_path`, then `append_mcp_path_dirs`, read at launch
  rather than memoized. A relative or empty PATH entry, which `env` resolves against
  the child's working directory, makes it answer "cannot tell" and the launch goes
  ahead. When none is there the launch is refused before any process
  starts or any settings are seeded, with a non-transient, `user_worded` `AcpError`
  (`_claude_node_missing_message`) that says Node.js is missing, where to get it, and
  which directories were searched, and the chat shows that line. Like the pi and
  Strands Node refusals it is a plain `AcpError`, so `ensure_ready` tries the start
  once more; no process is started either time. A child started without Node dies
  at exec (`env: node: No such file or directory`, exit 127) before it answers
  `initialize`, which the client can report only as `ACP process pipe broken`: the
  chat would show `Connection lost — retrying…` and then `Session stuck`, naming no
  cause. A Node the nodejs.org installers or Homebrew put in `/usr/local/bin` or
  `/opt/homebrew/bin` is found by the next chat; one a version manager (nvm, fnm)
  installs after the gateway started sits in a per-version directory that
  `env.node_all_bin_dirs` scans once per process, so it is found after a restart.
  Presence only: a Node that is too old is not detected here. Pinned by
  `test/test_claude_node_missing.py`.
- `_resolve_claude_code_executable()` finds the `claude` CLI and the adapter's
  `apply_spawn_env` exports it as `CLAUDE_CODE_EXECUTABLE` when the caller has not
  set one. A required run's launch names the adapter's own build (`required_run_claude_code`), whatever value the operator set. The adapter
  forwards it to `@anthropic-ai/claude-agent-sdk` as
  `pathToClaudeCodeExecutable`; without it the SDK fails `session/new` with
  "Claude native binary not found", because it does not search `PATH` for
  `claude` on its own. `prepare_spawn_env` runs the lookup through the driver's
  guarded thread hop, because it shells out to `mise which claude` and must not
  block the event loop.
- The adapter is a **public** npm package, `CLAUDE_ACP_NPM_PKG =
  "@agentclientprotocol/claude-agent-acp"`. Nothing on this path is
  edition-private.

Availability is therefore a property of the operator's machine, not of the build:
Claude Code needs **two** locally-installed binaries, the `claude-agent-acp`
adapter and the `claude` CLI. `agent_sdk.backend_install._probe_claude` reports
which of the two is absent (`COMPONENT_CLAUDE_ACP_ADAPTER`,
`COMPONENT_CLAUDE_CODE_CLI`) plus the command that installs the adapter at its
tested release (`CLAUDE_ACP_TESTED_INSTALL`, the command the tested-range notice
and the not-found message name), so a half-install does not read as a total one.
With only the adapter absent, `present_components` names the `claude` CLI and
the card asks for the adapter.
A probe that itself fails reads `UNKNOWN`, never `MISSING`.

Both operator-facing surfaces read that one verdict:

- `kirocrew doctor` prints Claude Code's row — present, absent with the missing
  components named, or uncheckable. When a configured role selects `claude`
  (`crewmate_harness.configured_harness_choices`: `agent.acp_backend`,
  `agent.member_acp_backend`, the harness a Bot runs on, or the knowledge extraction
  pool's pick where it runs; an enabled failover member is optional), a missing
  component is a ❌ row and an issue (doctor exits 1), because every session on
  that role fails to spawn.
  Otherwise it is an optional backend and never a hard failure; kiro-cli is the
  floor. An uncheckable probe is never an issue. Covered by
  `test/test_doctor_claude_backend.py`. Codex has a `codex-acp:` row with the
  same rules. The Codex column of the failure-mode row in
  [agent-host-contract.md](agent-host-contract.md) describes it, and
  `test/test_doctor_codex_backend.py` covers it.
- The dashboard's agent-backend control **hides** a harness the deployment may
  not select instead of dimming it, because under a managed policy there is
  nothing the reader can do about it and advertising a forbidden option is the
  opposite of what a restriction is for. The currently-selected value is always
  kept visible. A rendered-but-disabled row therefore always names something the
  user can act on: install a binary, or restart the gateway. Covered by
  `hides a backend the deployment may not select, rather than dimming it`,
  `keeps the current backend listed even if it reads as unselectable` and
  `saves the Claude Code selection the shipped build offers`.

### The default agent's prompt

A default-agent session on this harness gets the same `prompt.md` contract as a
Kiro one (`ContextBuilder._resolve_agent_prompt`), with one respelling: `kiro-cli`
reads `claude code`. Nothing else is renamed. "Kiro Crew" is the product on every
harness, and the `~/.kiro/crew/...` paths the prompt names are the real data home
(`KIROCREW_HOME`), which no `~/.claude/...` path stands in for. Pinned by
`test/test_cc_prompt_branding.py`.

### A named agent's own prompt

Claude Code reads no Crew spec, so a named agent's `prompt` reached the model only
through the context builder's `[AGENT SYSTEM PROMPT]` block, and a caller that
streams a provider directly (an app's own agent runner) ran the agent with no prompt.
The session envelope carries it (`acp/claude_spec_prompt.py`): the resolved
prompt is `_meta.systemPrompt`, in place of
Claude Code's coding preset when the spec declares `"tools": []` and as
`{"append": ...}` to the preset otherwise. Left out for the default agent, a
prompt-less spec, the managed contract pointer, a Bot's session, whose
essentials carry the prompt, and a pinned-memory prompt, whose render records its
intro as told. A prompt carrying Crew's placeholders, such as `{bot_name}` or the
sub-agent cap, travels as the block's render on live readings
(`render_live_contract`, the text KAS's wire prompt carries), so a caller with no
block gets it filled; a render that fails or comes out empty sends none, and text
the render only appends to travels as written. The text is recorded as the session's native
`template://<agent>#prompt` document (the direct client's
`_harness_native_documents`, the shared runtime's handle in `bind_session_handle`).
The direct client reads back only the record for the agent it runs now.

A new conversation gets the prompt once. The block is left out of the first message
when the turn's agent has a record and its rendered prompt, whitespace-trimmed, starts
with the trimmed recorded text at a line boundary. A conductor suffix after that
boundary, such as the widget pointer, still travels in the block. The critical rules
point at the ask policy in that prompt, whether the envelope or the block holds it. A
caller that streams the provider directly has no block, and gets the prompt once too.

A resumed turn does not trust the envelope. Claude Code records the system prompt of a
conversation's first request and sends that text on every later one, a resume or a fork
included, whatever the new envelope carries (measured with Claude Code 2.1.356). Only a
compaction or a new conversation takes the new text. So the turn carries the whole block,
except when the conversation was shown that exact text as its last agent prompt. The
adapter replays the stored messages before it answers `session/load`, and the reader
notes the last block and the last `[CURRENT AGENT]` name in them
(`session_head.note_replayed`, kept beside the record above). A message that lands later
counts as shown too (`EssentialDelivery.shown`), so a first turn that failed leaves the
block to the next one. This covers a plain resume, a spec that changed, a fork and an
agent switch. The resume note then says that the block is the prompt in force. A refused
load that falls back to `session/new`, and a `session/new` issued again, build a new
envelope and with it a new record.

- A turn that names no agent, such as a channel session's wake, continues the agent the
  history names, and its `[CURRENT AGENT]` line names that agent. Only the line Crew writes
  at the head of a message counts, not one that a person pasted or a tool returned. A
  script hook's `[Hook context]` block may stand in front of it
  (`prompt_segments.behind_hook_context`).
- Such a wake can resume a thread that has moved to another agent since (`!ta`), so the
  typed turn after it finds the conversation live. The first live turn that names another
  agent than the history does carries that agent's `[CURRENT AGENT]` line, and its block
  with the note that the block is the one in force when the history does not show that
  prompt (`turn.switched_agent_part`). Two agents can hold the same prompt, and an agent
  can have none: the name goes out for both. When that turn also restores session start
  after a compaction, this part carries the block and the restored parts leave it out.
- The default agent's contract is sent again only when the history last ran on another
  agent. Its text changes with each release, so comparing it would send all of it again.
  A fork of that agent, whose spec carries the managed prompt, follows the same rule.
- A full session start on a restored conversation, one a replay is owed to, carries the
  block.
- After a compaction, which keeps the system prompt, the block is left out as in a new
  conversation. A restored one must have been shown the prompt as well.
- A Bot's session is outside all of this: its essentials carry its prompt.

A named agent's inline or `file://` prompt is read by the block's own reader
(`ContextBuilder._load_agent_prompt`) for the session's project and pinned spec: a
session pin wins, otherwise the spec is resolved by name with the project checkout
first. The prompt-less and managed-prompt gates read that same selected spec. A
checkout's prompt file is read only inside its project root, symlinks followed, and
never from a credential or pseudo-filesystem path. A file that reader refuses is not
sent. Pinned by `test/test_claude_spec_prompt.py`, and the block by
`test/test_context_native_prompt_once.py`.

### Stale cloud credentials

When the adapter answers a prompt with `data.errorKind: cloud_credential_error`
(Bedrock credentials the process cached can no longer be loaded), every turn
surface recycles the process once and replays the turn, the same way it
recovers a lost session; if the fresh process fails too, the give-up line shows
the provider's own remedy. See the Lost backend session entry in
[error handling](../common/error-handling.md). The trigger is the provider's
`errorKind`, not a harness check, so any backend that emits that kind is
recycled the same way. Likewise a session the adapter does not hold is
answered on newer releases (verified on 0.107.0) with the ACP SDK's `-32002`
`Resource not found` and a `data.sessionId`, not "Session not found" text;
Crew reads that frame structurally and takes the same lost-session recovery.

### Overloaded answers

Anthropic's 529 overload reaches Crew as `Internal error: API Error: 529 {...}` or,
once Claude Code's own retries are spent, `API Error: Repeated 529 Overloaded
errors`. Both are a retryable `http_5xx` by wording, not by a harness check, so the
same retry ladder a kiro-cli 5xx gets runs here; the patterns are in the 5xx
paragraph of [error handling](../common/error-handling.md).

### A turn that ends while background agents' calls run

claude-agent-acp answers a turn that reached `end_turn` with `-32603` and
`data.errorKind: incomplete_tool_call` when a call it counts as the turn's own has
no result, naming each one: "Claude ended the turn without returning results for
tool calls: toolu_...". On 0.90.0 a background or Workflow agent's call that reaches
the adapter's `canUseTool` before the agent's task is registered is counted too. It
goes out on the parent session with no `parentToolUseId`, and its result goes to the
agent's own transcript, never to the turn. Read as a plain error, it would put an
error row after an answer delivered whole and mark the turn interrupted, on every
turn while the workflow runs.

On this backend `_prompt_loop` hands each prompt error to
`acp/claude_background_calls.py`. The kind is read structurally (a `data` string or
the sentence alone never matches) and the ids from the adapter's sentence, matched
whole. When every id is a `tool_use` in one of the session's subagent transcripts,
`projects/<project>/<sid>/subagents/**/*.jsonl` under the config root named in *A
disposable session's transcript*, the turn ends as `end_turn` on all three prompt
APIs and the gateway logs the ids at INFO. An id found nowhere there, the parent's
own unfinished call among them, keeps the error. Any number of ids is read: a
Workflow of a few long-running agents names hundreds. The read runs off the event
loop over the 1,024 newest transcripts of the tree (the walk stops after the
directory that takes it past 16,384 entries and follows no symlink: a linked
session or `subagents` directory, or a linked transcript, is not read), each
streamed from its first row, because a long
agent's call can sit anywhere in its file. Only newline-ended rows are read, so a
row still being written is not counted. The read stops as soon as every id is
found, and after 256 MiB read across the session's transcripts
(`_MAX_SCAN_BYTES`); a row over 16 MiB is passed over. A call outside those bounds
keeps the error too, and an error naming the turn's own call, which is never found,
reads up to that cap before it is raised.
The failed tool rows the adapter sends for those calls are shown as sent. Tests:
`test_claude_background_incomplete_tool_calls.py`.

### What Crew gates on this harness, and what a pre-approval skips

Start from what is NOT broken, because the difference is narrow and easy to overstate.

**By default, Claude asks and Crew decides.** In `default` permission mode with no
matching rule, every tool call reaches the SDK's `canUseTool` callback — which is
exactly what `claude-agent-acp` turns into ACP `session/request_permission`. That
arrives as a `permission_request` event and runs Crew's own approval path:
`hooks.on_tool_call`, its deny rules, its sensitive-path and write-protected-config
checks, and its SEL decision record. A Claude session is governed like any other on
that path.

Claude Code's own scheduler tools would skip that path, so Crew makes them ask.
`CronCreate`, `CronDelete` and `ScheduleWakeup` run in `default` and `auto` mode
without asking, and Crew's cron service has no record of the work they schedule. So
the settings payload Crew renders, both the seed it writes and the inline settings
the exclusion path sends, carries a `permissions.ask` rule for each
(`_CLAUDE_SCHEDULER_ASK_RULES` in `acp/client_claude_session.py`), merged with any ask
rules already there; the call then arrives as `session/request_permission`. A
rejected `CronCreate` or `ScheduleWakeup` schedules nothing in `default` and in `auto`
mode, and a rejected `CronDelete` deletes nothing in `default` mode, the only mode it
was measured in (claude-agent-acp 0.100.0 with Claude Code 2.1.316 and 2.1.318). A
`CronCreate` with `durable: true` can write `<work dir>/.claude/scheduled_tasks.json`
(not measured here): Claude Code documents that file for a task kept across sessions
with feature-flag fetching off, and a task saved there can later fire in another
Claude Code session in that project. `CronList` only reads Claude's own job list and
carries no rule. The inline `settings` of every `session/new` and `session/load`
envelope carry the same three rules (`_claude_session_meta` in
`acp/client_claude_session.py`), so on an adapter at
`CLAUDE_ACP_SETTING_SOURCES_MIN_VERSION` or newer, which forwards those options
(below), every session that mounts these tools asks, whatever became of its settings
file. The envelope adds none to a zero-tool or Side Chat session, which mounts no
scheduler tool. On an older adapter, which may ignore those options, a session with no
seed and no exclusion still gets none of these rules, the same gap its deny rules have.
A `/loop` re-arm (`ScheduleWakeup`) on a turn nobody answers times out as a reject and
stops the loop, and under a user-tier `dontAsk` Claude Code refuses these calls outright.
Crew keeps no record of these jobs: listing and cancelling one stays with Claude's
`CronList` and `CronDelete`. `Agent` and `Task` carry an ask rule only while the
spawn policy would refuse the session a sub-agent that names no agent
(`acp/claude_spawn_asks.py`): Claude Code asks about no
sub-agent call by itself, so the gate's spawn check (governance.md) sees one only
through that rule. The seed asks the policy alone, so sessions in one folder still
share it; the envelope also asks the profile its session key and agent resolve to and,
for a session an app owns, the one the gate resolves with that app (either refusing adds
the rules), and
a chat whose profile adds the rules skips the warm pool (`bypass_spawn_policy`), whose
processes built theirs for no session. Otherwise they carry none, because
each permission request a sub-agent sends takes the gate (see "Native subagents"
below). `Workflow`
carries none for the same reason (not run live here), and `SendMessage` and
`TaskStop` only message or stop work that is already running. A focused sub-agent's
session mounts neither `Agent` nor `Workflow` (see "The built-ins a sub-agent run leaves out").

Claude's file tools ask before they touch a host credential path. Every seed carries a
`permissions.ask` rule for `Read` and for `Edit` on each
`security.sandbox_credential_targets()` entry, and on each Windows profile-folder store
under a folder `%APPDATA%` or `%LOCALAPPDATA%` moves off its default place, as the
environment names it (fully qualified), and on each profile-folder store where root resolution
finds its folder, moved or not (`security.credential_rule_targets()`, which builds them with the
mask's list from one root lookup: no store is looked up, and a root
held as written keeps its written spelling alone; the mask holds such a store where its folder
resolves to only on the home folder's drive), as itself and as everything under it
(`_claude_credential_ask_rules` in `acp/client_claude_session.py`), after the scheduler
rules, so such a call reaches Crew's sensitive-path floor in every permission mode,
`auto` included, and is refused there. In `default`, `plan` and `acceptEdits` a
credential-path read inside the work dir, or one an allow rule approves, which Claude
Code would otherwise run unasked, is refused by the same floor; under `dontAsk` Claude
Code refuses it itself. Claude Code applies the `Edit` rules to `Write` as well, and a
`NotebookEdit` needs its file read first, which asks (measured on claude-agent-acp
0.107.0 with Claude Code 2.1.323). The rules are built once per launch, off the loop,
as the seed step starts (`_prepare_claude_credential_asks`). A build that raises or
outlasts its bound leaves the session without them, with a warning, and the session
still starts; its seed then differs from a sibling's that has them, so the two cannot
share one file. The exclusion path's inline settings carry them with the rest of the
payload, and the session envelope adds them to a session whose seed Crew does not
govern (declined, refused or not shared) that mounts file tools; on an adapter below
`CLAUDE_ACP_SETTING_SOURCES_MIN_VERSION`, which may ignore the envelope, such a session
gets none, as with the scheduler rules. In the flag (an adapter below 0.114.0, or
after a stdin refusal, below) both copies ride the command line: the SDK passes
`settings` to the CLI as one argument, which Linux caps at 128 KiB and Windows caps,
with the rest of the line, at 32,767 characters. Settings past
`_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET` (120,000 bytes, 12,000 on Windows) lose the
write-protected asks first and the rules that repeat another before either set
(`_ask_cuts`, below), and with them the credential-path asks that protect nothing the
folder's own rules do not: one the folder's settings carry already, or one whose every
built-in the session mounts the folder asks about or denies by bare name, such as the `Edit` ones
of an agent that mounts only `Read` and `Glob`, or the `Read` ones when the project
asks before every `Read` and `Glob` (`client_claude_session._covered_credential_asks`;
a session with the whole preset or a subagent tool mounts every file built-in). The
credential-path asks go only where the ones the session still needs do not fit the
budget even alone, or where it needs none of them, with a warning, so the spawn does
not fail with `E2BIG`. Otherwise the rest of the settings (a project file's own rules, say) is what
pushes them out, so the session refuses to start. The message says to shorten the
project's settings, and to upgrade claude-agent-acp to 0.114.0 only where the adapter's
version is all that keeps the settings off stdin (not on the shared runtime, nor after
a launcher refused stdin)
(`client_claude_session._credential_asks_over_argv_budget`). Neither that warning nor
that refusal applies where the folder's own rules hold every credential-path ask, as
an ask or a deny rule, because those rules keep each one. The only warning there is
for a write-protected ask that was cut. A seed whose provenance record is
gone is such a file: its rules are Crew's own. Such settings can still exceed one
argument's limit. The check under "In the flag" below refuses that session's start for an
old adapter that would put them in `--settings`.
The 11,071 bytes left under Linux's limit with 4 KiB pages
(`_CLAUDE_SETTINGS_ARG_LIMIT`) are for what the adapter merges into that argument
itself (`CLAUDE_MODEL_CONFIG` from its environment) and the keys the envelope adds
after a measure; macOS caps only the whole command line, at 1 MiB. The budget counts
the bytes the frame sends: a lone surrogate, such as a held project server name Kiro
Crew cannot pass on, counts as the U+FFFD written in its place, so measuring it never
stops a start before the
bad-name refusal or the whole-file hold decides it. On Windows the rule set is larger
than that budget, so there, in the flag, only a seed Crew governs carries them. Another open Crew
session's seed that the exclusion leaves out, recorded in this data home, carries the
same rules; those equal to the session's own count as Crew's copy, not the project's
(`_project_settings_restrictions_for`), both for the budget and for the pre-prompt
re-read. So does a seed Claude Code saved again: it adds a choice it saves there, such
as a project MCP server turned off or a tool allowed for good, and its copy carried as
the project's took the settings past 128 KiB, so the spawn failed with `E2BIG`. The
file's content is the proof: with those choices dropped and Crew's key order back, it
must be the bytes this data home recorded, so an owner's edit keeps every rule the
project's. Only its asks
equal to the session's own count as Crew's; its deny rules stay the project's, a
crewmate worker's included. Even those asks stay while the settings carrying them fit
one spawn's argument limit (`_CLAUDE_SETTINGS_ARG_LIMIT`: 32 pages on Linux,
Windows' 32,767-character command line counted in UTF-16 code units, macOS's
`ARG_MAX`), since a start there takes
them and they keep the file's credential reads at the sensitive-path check; only past
that limit does the budget leave them out. A session whose own
build failed, or a seed another data home wrote, has its copy read as the project's:
carried inline, so on Windows such a session can fail to start. A Side Chat's seed
carries them, so its seed matches a sibling's, while its envelope and its inline
settings carry its own deny rules for the same paths instead.
Pinned by `test/test_claude_credential_ask_rules.py`.

Claude's file-edit tools also ask before they write one of Crew's static write-protected
home rows. Every seed carries, after the credential-path rules, a `permissions.ask` rule
for `Edit` on each `security.write_protected_home_targets()` entry, as itself and as
everything under it (`_claude_write_ask_rules` in `acp/client_claude_file_asks.py`): the
`_WRITE_PROTECTED_HOME_PATHS` rows, anchored as `sandbox_credential_targets` anchors
them, kiro-cli's rows under `KIRO_HOME` as well. After those come one rule per entry of
`native_allow_stores.PROJECT_ALLOW_STORES` and `project_mcp_files.PROJECT_MCP_FILES`, by
name under any folder from the root (`Edit(//**/<name>)`, a directory entry as
`Edit(//**/<dir>/**)`), separators written as `/`. So in every permission mode a Claude
`Edit` or `Write` of one reaches Crew's write floor and is refused there. In `auto`, a
Claude `Edit` or `Write` of the user's Claude settings, another harness's configuration,
a kiro-cli agent spec or MCP file, or Crew's own protected files, and any such call in a
work dir under such a row, is refused, as on `default` and on every other harness. So is,
in `auto`, a Claude `Edit` or `Write` of a project's own Claude settings, another
harness's project configuration or a project MCP file, in any folder, and any such call
in a work dir under such a folder; pinned by `TestProjectConfigAskRules` and
`TestProjectConfigRulesMatchTheFloor`. Reading them still works: these rows get no
`Read` rule. The rules are built separately
from the credential-path rules (`_prepare_claude_write_asks`, with its own bound), so a
build that raises or outlasts its bound leaves the session without them, with one
warning, and keeps the credential-path rules, and the reverse. They ride where the
credential-path rules ride, and a sibling Crew seed's copy counts as Crew's the same
way. The command-line copy drops these first: past the budget the credential-path rules
stay when they alone fit, with one warning, and otherwise neither does. Before a set is
dropped, its repeats are (`_ask_cuts`). Before any other cut, the write-protected rules of
the rows `native_allow_stores.ASK_CUT_FIRST_LEAVES` and `ASK_CUT_FIRST_PROJECT_STORES` name
go, their repeats first, and every later cut leaves them out too, so settings past the
budget keep each rule they kept before those rows were added
(`_claude_cut_first_write_asks`). A cut that leaves out more than their repeats logs one
warning that they are left out (`_log_cut_first_write_asks_over_argv_budget`), and then
the warning, if any, the same cut gives without them. Where the home folder is a symlink, both sets name
each row under the home as written and as resolved. The rule under the resolved spelling
repeats the other (`_respelled_home_asks`): Claude Code matches a rule under the written
spelling against a file opened by either one (measured on 2.1.331 and 2.1.333 for `Read`,
`Edit` and `Write`, with the row a plain folder, a symlinked folder and a symlinked file).
A set loses its repeats only where it would otherwise go whole, so settings that fit are
unchanged, and a Claude Code that matched only the spelling in the rule would still ask for
every path it does without this step. For the same reason the credential-path rules keep
both spellings while they fit alone, and the write-protected ones then go. A Side Chat's
seed carries them and its inline settings do not; the envelope adds none to a zero-tool
session, which mounts no file tool. Pinned
by `test/test_claude_write_protected_ask_rules.py`.

Claude's shell, file-write and web-fetch tools ask on every session but one that
requested Claude's own `auto` mode. The seed carries, right after the scheduler rules, a
`permissions.ask` rule for `Bash`, `Edit`, `MultiEdit`, `NotebookEdit`, `Write` and
`WebFetch` (`_CLAUDE_GATE_ASK_RULES` in `acp/client_claude_session.py`, skipping one a
spec allowlist already added), and so does the envelope of a session that mounts more
than the read built-ins. An `ask` rule outranks an `allow` rule such as `Bash(*)` in the
user's or a project's settings, and the `bypassPermissions`, `acceptEdits` and `auto`
modes (measured with Claude Code 2.1.346 through `claude -p`, where an ask with no
prompter is a refusal), so every such call arrives as `session/request_permission` and
reaches the denied commands, the floors, soft confirm and the exfiltration and
sensitive-path checks. Crew's approval mode answers it as on Kiro: a card in Normal, none
in Trust or YOLO, the floors applied in every mode. `dontAsk` turns an ask into a
refusal, so `_pin_claude_starting_mode` moves a session that carries these rules and
starts or resumes in `dontAsk` to `default` before its first prompt, whether or not
`KIROCREW_CC_PIN_INHERITED_MODE` is on; a zero-tool or Side Chat session is not moved.
On an adapter below the `settingSources` floor (0.84.0), where the pin is not verified,
such a session is stopped before its first prompt with the tested release's install
command instead (`_claude_dont_ask_below_floor_refusal`), since it would refuse every call
with no card; one that starts in an asking mode runs as before. A
requested-`auto` session carries none of its own, so its classifier decides as before;
pinned by `test/test_claude_gate_ask_rules.py`. `Read`, `Glob`, `Grep` and an MCP tool an
allow rule names still run unasked, as described below.

**Settings go over stdin, and in the flag only after a refusal.** On claude-agent-acp
0.114.0 and newer (`harness.claude.CLAUDE_ACP_STDIN_SETTINGS_MIN_VERSION`) an envelope
names `settingsDelivery: "initialize"` (`harness.claude.name_settings_delivery`), the
adapter's own choice when the client names none: the SDK's initialize request over stdin, which starts the CLI with
`--initialize-fields=settings` and has no argument-length limit. The version is the
session's handshake once read, before it the one its launch read off disk
(`client_claude_session._claude_adapter_version`). Over stdin the argv budget below does
not apply: Crew's credential-path and write-protected ask rules ride whatever the
settings' size (`_claude_settings_fit`), so they are no longer left out of a long
envelope or, on Windows, out of every envelope Crew's seed does not govern. The
exclusion keeps its inline settings whole, with the project file's own asks recorded
beside them (`_claude_inline_project_asks`), and the envelope cuts Crew's copies to the
budget only for the delivery it names (`_inline_settings_for_delivery`): a seed read on
an older version (a wrapper whose adapter was upgraded under a running gateway) still
sends every ask once the handshake picks stdin. Two CLIs
refuse that start: a launcher that `CLAUDE_CODE_EXECUTABLE` names and that adds its own
`--settings` ("--initialize-fields=settings cannot be used with --settings.", #45881),
and a Claude Code older than 2.1.328 ("unknown option '--initialize-fields=settings'",
which claude-agent-acp 0.115.0 reports as that CLI being too old). On either refusal
of a start that sent its settings over stdin (`_claude_sent_settings_over_stdin`, recorded
with the envelope, and `harness.claude.is_stdin_settings_refusal` for the two texts), the
Claude client's `_initialize_session` records it on that session at once
(`client_claude_mode_seams._start_again_with_settings_in_flag`, `_claude_settings_in_flag`),
so the start's own second attempt, on a fresh process, already sends
`settingsDelivery: "argv"`, and so does every later start of that session. The refusing
CLI's file is also kept for the gateway process's life
(`harness.claude.note_stdin_settings_refused`, keyed on `claude_cli_identity`: the
resolved path with its device, inode, size and modification time; at most 64 paths), so a
later session that starts the same file sets `_claude_whole_settings_in_flag` from its
first start and names `settingsDelivery: "argv"` for settings that fit the budget whole,
with no refused start first (`client_claude_session._claude_session_meta`). Settings
past the budget still go over stdin with every ask. A replaced or upgraded file has a new
identity and tries stdin again. A refused start costs a launcher user about 1.7 seconds,
once per CLI file in a gateway process's life (the real-adapter
probe at 0.115.0: 5.7 s behind `adds-settings` against 4.0 s with none, median of five).
claude-agent-acp starts Claude Code for `session/load` through the same
`createSession` as `session/new` (its v1 agent), so a resumed chat's load is
refused the same way. A launcher can add its own `--settings` to `--resume` starts only
(#55328) and accept a `session/new`, so the shared start's fallback from a failed load
would open a fresh session in place of the chat. When the load's settings fit the argv
budget whole (`_claude_sent_settings_fit_argv`, recorded with the envelope), the Claude
client's `_wait_for_response` raises the refusal past that fallback
(`client_claude_mode_seams._classify_load_refusal`), and `_initialize_session` sets
`_claude_whole_settings_in_flag`, kept for the client's life, in place of
`_claude_settings_in_flag`. That session's envelopes are still built for stdin, so
nothing is cut from them: from then on one that fits the budget whole names
`settingsDelivery: "argv"` (`_claude_session_meta`), and one past it goes over stdin with
every ask, as before the refusal (behind a launcher that refuses every start, that start
is refused once more and the session then takes `_claude_settings_in_flag`). Claude Code
is then handed Crew's `--settings` beside the launcher's own on a resume, as behind a
launcher that adds it to every start (below). A start that names the flag and is still
refused for stdin settings counts as one past the budget: its request's project hold
(`hold_session_params`) can add a server after the envelope is measured, and the adapter
sends settings that no longer fit over stdin. Behind a launcher that refuses every start
the session then takes `_claude_settings_in_flag`; behind a resume-only one the fallback
opens a fresh session. One load is retried instead: a session on a remembered CLI names
the flag from its first start, so its first load can be refused this way, and that load
alone skips the fallback once (`_claude_load_refusal_retried`), as its load over stdin
would have, so the next attempt loads the same chat with the flag named again. A retry
its hold puts past the budget again keeps the fallback. A refused load past the budget keeps the
fallback, since the flag could carry its settings only by cutting Crew's own ask rules:
its `session/new` goes over stdin with every rule. Behind a launcher that refuses every start
that `session/new` is refused too and the session takes `_claude_settings_in_flag`;
behind one that refuses `--resume` starts only it opens a fresh session and the chat is
not loaded. On Windows Crew's credential-path rules alone are past the budget (above), so
a session that carries them always keeps the fallback. On a refusal the resume id and the
fork request that attempt consumed are put back, so the second attempt loads the chat's
own session. If that second attempt is the refused one (its first failed for another
reason), `ensure_ready` starts once more. From then on a session with
`_claude_settings_in_flag` sends `settingsDelivery: "argv"`, so the SDK passes
`settings` in the CLI's `--settings` flag as every release did
before, within the budget. The adapter spreads the client's options over its own
choice (its `cliDelivery` function, which both its v1 and v2 agents read). On an
adapter below 0.114.0, or one whose version is not known, every envelope names the
flag as before: 0.113.0 puts settings in the flag for a CLI that
`CLAUDE_CODE_EXECUTABLE` names whatever the client asks, and the SDK that 0.107.x
ships has no stdin delivery. A Claude Code older than 2.1.326 cannot take MCP servers
over stdin either, which the flag does not change; its later starts fail the same way
and the adapter's message names the update. claude-agent-acp's own
`claude auth status --json` probe still passes the session's settings in `--settings`
(`auth-status-reporter.js`); a failure there only leaves the reported sign-in stale.
Only the per-session client starts again (`_claude_restarts_on_stdin_refusal`), so only
it sends settings over stdin (`client_claude_session._claude_settings_over_stdin`). A
session on the shared runtime (the chat runtime sharing preview, off by default) keeps
the flag and the budget, as do a model probe and a parking load. The project MCP hold
that adds `disabledMcpjsonServers` to a session's request keeps the delivery the
request's own envelope named, read off its options (`_apply_session_hold`): an envelope
that named `"initialize"` keeps it, and every other request (the flag, a fork, a probe,
a parking load) gets the flag, measured again with the added settings. The folder's
settings hold that carries a held file's rules into a request with no `settingSources`
(`claude_aux_settings._apply`) reads the same option the same way. The shared transport
reads no Claude state for either.

In the flag:

- Settings past `_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET` go without the key: one argument
  that long can fail the spawn, so the adapter's own choice stands, which on 0.114.0 is
  stdin and has no such limit. Behind such a launcher that session is still refused.
  Below 0.114.0 Crew never names stdin. With the key left out, the adapter picks the
  flag when the launch, a session's own or the shared runtime's, names its CLI in
  `CLAUDE_CODE_EXECUTABLE` (`cliDelivery`). In that case an envelope whose settings exceed
  `_CLAUDE_SETTINGS_ARG_LIMIT` is refused before the spawn fails (`E2BIG` on Linux), with a
  message that says to upgrade claude-agent-acp or shorten the project's settings
  (`client_claude_file_asks._refuse_settings_past_arg_limit`). Both this message and the
  credential-ask refusal name the files the exclusion left out, with their rule counts.
  When the folder's settings hold carries rules, both say to shorten the project's
  `.claude` settings files without naming individual files (`_shorten_project_settings`). On the shared
  runtime the version judged is the running process's own, not the package on disk, and the
  message adds a gateway restart to the upgrade. That refusal and the
  credential-ask one above are `AcpToolGateUnroutable` (not transient, user-worded),
  so `ensure_ready` starts no second adapter and a channel shows the message as it is. With no
  `CLAUDE_CODE_EXECUTABLE` the adapter picks stdin for its own bundled CLI (checked
  in 0.110.0 and 0.113.0). That session and an adapter whose version is not plain x.y.z
  keep the delivery described above.
  The exclusion's envelope grows past the budget when a project file's own
  `permissions.deny`/`permissions.ask` rules are long. Those rules cannot be dropped,
  so such a session sends them over stdin, which a plain `claude` takes: the exclusion
  and Crew's tools stay. Whether the launcher adds its own `--settings` is not
  detected up front, since it can be any wrapper script; Claude Code's refusal names
  it. When a start fails with either refusal (`is_stdin_settings_refusal`) and the project's rules alone were past the
  budget (`_claude_rules_past_budget`), the Claude client's `ensure_ready` starts once
  more with `_claude_stdin_settings_refused` set, kept for the client's life
  (`client_claude_mode_seams._start_again_with_project_rules_loaded`). The attempt that
  met that refusal puts its resume id and fork request back first (the read-only
  `_project_rules_retry_due`), so that start still loads a resumed chat. On that start
  `_exclude_foreign_local_settings` declines and the session runs without Crew's MCP
  tools, `settings_withheld_reason` naming the rules (`_CLAUDE_WITHHELD_RULES_TOO_LONG`).
  It declines only when the rules the folder's settings hold would carry inline for
  those files fit the budget (`_held_rules_fit_argv_budget`): the hold then decides
  them as for any folder, so a file that grants nothing (rules only) loads and one
  that grants stays held. When the hold would carry rules as long, declining gains
  nothing, so the exclusion is taken again and the refusal stands. The probe measures
  only what the exclusion carries, so the keys the envelope adds after it can still
  take one just under the budget past it. Pinned by
  `test_project_rules_past_the_budget_keep_the_tools_until_stdin_is_refused`,
  `test_project_rules_past_the_budget_keep_the_project_file_in_once_refused`,
  `test_an_oversized_unowned_file_that_grants_is_left_out_with_the_tools_kept` and
  `TestStdinSettingsRefusal`.
- A session below a repository root whose `settings.local.json` the folder's settings
  hold leaves out carries Crew's own seed inline, its credential-path and
  write-protected asks with it, which can take the envelope past the budget with no
  long project file at all. Those go whole over stdin, every rule kept, and are never
  shortened to fit, so behind a launcher that adds its own `--settings` that start is
  refused and not retried. The envelope records, on its finished settings just before
  their delivery is named, whether they would fit without Crew's own file asks
  (`_claude_own_asks_past_budget`, `_note_own_asks_past_budget`); when they would,
  the refusal's message names Crew's credential and write-protected file rules and
  asks for a claude that adds
  no `--settings`, instead of pointing at the folder's rules. Pinned by
  `TestHeldRootSeedPastTheBudget`.
- A start that Claude Code refuses with that `--initialize-fields=settings` message is
  named as that refusal (`client_turn_control.startup_failure_hint`), not as an adapter
  release outside the tested range, whatever release answered the handshake. Pinned by
  `test/test_startup_failure_untested_release.py`.
- A model probe or a parking load builds no session envelope. When its project MCP hold
  sends `settings.disabledMcpjsonServers` (`project_mcp_holds._apply_session_hold`), the
  hold names the flag, as before. A probe that sends no settings sends no key, so
  settings the adapter adds by itself (`CLAUDE_MODEL_CONFIG`, a provider route) travel
  as the adapter chooses.
- Only settings are named: MCP servers travel as each adapter release sends them (the
  `--mcp-config` flag on 0.107.x, on 0.113.0 the initialize request for the CLI it ships
  and the flag for one `CLAUDE_CODE_EXECUTABLE` names, the initialize request on 0.114.0).
- Crew does not reconcile its `--settings` with one a launcher adds: Claude Code is
  handed both, on every adapter release, and which it applies is the launcher's to
  arrange.

This does not move the tested range. Pinned by `test/test_claude_settings_delivery.py` and
`test/test_claude_stdin_refusal_resume.py`, and live by the claude cases of
`test/test_real_adapter_harness_probe.py` (`PROBE_CLAUDE_CLI`), which record each Claude Code
start's argv behind a plain, a launcher-style and a pre-2.1.328-style `claude`, and resume a
session behind the launcher.

**What escapes is a call that was already pre-approved, because it never asks.** The
SDK evaluates permissions in a fixed order and `allow` rules sit at step 5, ahead of
the callback at step 6. Anthropic's documentation states the consequence in bold:
*"Auto-approved tools never reach `canUseTool`."* No callback means no ACP request,
so for that specific call there is nothing for Crew to gate or record. The same holds
for `bypassPermissions` and for `acceptEdits` on the operations it covers.

**Why that matters here rather than being purely the operator's own choice.** Those
rules do not have to come from the operator. The SDK reads `.claude/settings.json`
from the **project directory** — the `project` setting source is enabled for default
options — so a cloned repository can carry allow rules its author wrote. Crew's public
core adds no `PreToolUse` hook and keeps every setting source for a session whose
settings file it authored, so it closes none of it there. For a project that owns its
own `settings.local.json`, it loads the `user` source alone (see "A project-owned
settings file" below). What Crew does write is a session-scoped
`.claude/settings.local.json`, and only while it can prove the file still holds the
bytes it wrote; that seed carries deny rules translated from the spec's
`disabledTools` and its `@builtin/<Name>` exclusions (below), and the scheduler, credential-path and write-protected ask rules above,
and never merges into a foreign project settings file.

A session can OPEN it further, and only on purpose. `KIROCREW_CC_PERMISSION_MODE=auto`
resolves through `agent_sdk.backends.resolve_cc_permission_mode` and is seeded as
`permissions.defaultMode`. The seed alone does not apply it: the Claude Agent SDK
drops an `auto` default mode from the project and local tiers
(`filterEscalatingDefaultMode`, read by the adapter's `SettingsManager`), so the seed
does not put the session in `auto`; without an inherited or resumed mode it starts in
`default` (measured on claude-agent-acp 0.97.0 and 0.100.0).
`_apply_claude_requested_mode` (`acp/client_claude_mode.py`) applies it from
`ClaudeAcpClient`'s `_drain_notifications` override, the existing seam the shared
start reaches after its startup model: when the
session is in `default` and
`session/new` or `session/load` lists `auto` among `availableModes`, it sends
`session/set_mode` `auto` before the first prompt, after the startup model selection,
so `auto` is asked for on the model the session will run (a switch to a model without
Auto mode support moves an `auto` session to `acceptEdits`). The pin runs right after
the session is created and returns the mode it moved the session to, which
`_track_claude_starting_mode` records, because the response still names the starting
mode: with
`KIROCREW_CC_PIN_INHERITED_MODE` on, a requested-`auto` session that starts in
`bypassPermissions` (a `~/.claude` default, or a resumed transcript) or reports no
mode is pinned to `default` and then moved on to `auto` when its `availableModes` offers
it (one that reports no mode offers none and keeps `default`, with the warning below).
Off the exclusion path the pin
keeps an `auto` the session requested, so neither step undoes the other. A session
already in `auto` needs no write. An asking or narrower inherited mode such as `plan`
is retained with one warning. An inherited `acceptEdits`, or a `bypassPermissions` the
pin did not move (the setting is off, the session carries none of Crew's tools, or the
adapter is below 0.84.0), is retained with one warning: Crew keeps that mode, and
`KIROCREW_CC_PIN_INHERITED_MODE=1` moves a session that carries Crew's tools and starts
or resumes in `bypassPermissions` to `default` first, so that `auto` can then be
applied. The pin does not move `acceptEdits`, and this handling does not widen it. That
case also writes a `mode_change:claude_auto` SEL record with outcome
`kept_inherited_mode`, so the operator can see that the requested mode was not applied.
A session whose current mode is not reported is retained with a warning because Crew
cannot safely replace an unconfirmed mode. A Side Chat session, a zero-tool
spec and a session that leaves a foreign `settings.local.json` out, other than
another Crew session's seed whose file-ask builds succeeded and whose own file asks
were all sent ("A project-owned settings file" below: it keeps the mode the pin left it
in, and its chat says why; a settled `auto` it reaches anyway stops it, below) are never
moved. Nor is a session whose foreign
`settings.local.json` Crew could not leave out (a project file that sets `hooks` or
`sandbox` or cannot be examined, or an adapter below the floor): that file loads, so
Crew does not govern the session's permissions (`_permission_surface_governed`) and
withholds its MCP tools, naming each server on the session's MCP report as withheld
(`settings_ungoverned`). One that starts or resumes in `default` keeps it with one
warning and the same chat notice (`claude_mode_pinned_notice`), and no record; one in
another mode, or that reports none, keeps it under the rules above (Crew's tools are
withheld, so the pin does not move it), with no notice. Crew never moves such a session
to `auto`, but its plan can: claude-agent-acp's plan approval offers "Yes, and use auto
mode" whenever `auto` is available, and a session Crew does not govern keeps the `auto`
that answer puts it in, as on main, while the ceiling below permits `trust`. The
enterprise `approval_modes` ceiling ([governance](governance.md)) gates the request: in
`auto` Claude's classifier approves a call without asking anyone, which is what a
session Trust grants, so Crew asks
`approval_mode_policy.session_mode_permitted("trust")` first (a memory read). While
a ceiling that narrows the scope is being installed it answers deny as a placeholder
(`verdict_pending`), which Crew does not commit: it waits for the final answer off
the loop (`ensure_resolved`, bounded), at the start and before a prompt alike, and an
install that outlasts the wait keeps or moves the session to `default` with a warning
and no record. When the ceiling denies `trust`, no `set_mode` `auto` is sent: one warning, an SEL
`mode_change:claude_auto` record with outcome `approval_mode_denied_by_policy`, and the
session keeps `default`, still followed as below. An applied `auto` writes the same
record with outcome `enabled`. The ceiling is read again at the end of every start and
in `ensure_ready` before every prompt. It also registers one Claude-owned
`approval_mode_policy.register_deny_hook` backed by a weak registry of requested-`auto`
clients with callable tools and their event loops. Side Chat and zero-tool sessions are
not followed or registered, so a trust denial or approving report cannot stop a
text-only session. When an installed ceiling denies `trust`, the hook
captures every live client confirmed in `auto`, `acceptEdits` or `bypassPermissions`,
records `approval_mode_denied_by_policy` on the installing thread, and schedules a
stop for that exact process on its client loop. Every requested-mode audit reached
from the ACP loop runs through `asyncio.to_thread`, because first use of the SEL
singleton can initialize files; the deny hook stays direct because it already runs on
the policy-install thread. The client loop first settles each unasked call of the turn in
flight that has no row yet and builds its `interrupted_by_policy` SEL row, without awaiting, then
stops the process, and only then writes those rows, so an observed call does not
keep running while SEL is written. A call that already asked or has a row
gets no duplicate. A policy stop whose teardown raises returns `False`, and
`_finish_policy_stop_if_due` does not count the denial as handled, nor a policy stop task
that was cancelled. On POSIX the next prompt's restore then moves the session to
`default`, or stops it if that move fails. On Windows the failed drain leaves
`_windows_tree_cleanup_failed` set, so the next prompt's `ensure_ready` precheck kills
and resets the session before any restore runs. The denial is recorded once per process
(`_claude_policy_denial_recorded_for`), by whichever of the hook and the restore reaches
it first. A deny that finds a client's event loop closed, or open but not running, cannot
run that teardown, so it is recorded with one warning and
`_kill_captured_process_without_its_loop` kills the captured process from the installing
thread; this path writes no interrupted rows (a queued stop that runs later writes its own).
On POSIX it kills the root's process group first, when
`process_identity.isolated_group_of` vouches for it with the captured start identity: on
the default Linux spawn the root is Crew's sandbox launcher, and that group holds it, the
adapter and every tool process that stayed in the group. It then kills the root through
its process object, as the last resort of `_kill_process` does. A process that left the
group, a group that cannot be vouched for, and on Windows everything below the root are
left to the runtime reapers. An open loop also gets the normal stop queued, so its
teardown finishes if the loop runs again; a loop that stops after that check and before
it runs the queued stop does not run it until the loop runs again, and never if the loop is
closed first; until then nothing kills that process.
Scheduled direct-client policy and settled-report stops, the inline
deny-due backstop (which schedules that same policy stop and awaits it shielded, so a
cancelled prompt leaves it running), and every direct-client requested-mode move stop
register their task with the captured adapter. Every stop, and the starting-mode pin's
own failed move, captures the process, its spawn identity and its child snapshot before
it awaits, and ends that process through the client's own teardown
(`_claude_stop_session`, `_kill_process_ending_leftovers`, `_kill_process`): the session
read, pipe close, tree kill and bounded wait use only that captured state, and the
client's kill-origin and Windows-cleanup marks are written only while it is still the
client's process. On Windows that teardown drains the captured tree by its handle, also
once the root has exited. Readiness waits for a registered running stop while its
captured process is still the client's process. A reset or an internal start retry can
overlap the stop, which still targets only captured state. A shared-runtime move owns no
process and uses its driver's session close instead. The hook never sends `session/set_mode`
and never reads stdout, including when startup or a prompt restore already owns the
stream. The restore re-reads both the denial mark and the stop task after each wait; if
the hook landed during a verdict wait, the stop is the only owner and the restore
sends and audits nothing. If it lands while `ensure_ready` is restoring a mode, that
prompt fails once with the process-exit error. The next prompt starts a fresh session,
and the start path reads the denying ceiling and keeps `default`. Thus an agent-started
turn cannot begin under the retired Trust grant while it waits for another user prompt.
A session that needs the session options
and is refused below the floor (see below), before its spawn or at its handshake, never
reaches the request: no `set_mode`, no ceiling read and no `mode_change:claude_auto`
record. A `set_mode` refused with an error
answer, or an adapter that does not offer `auto`, logs one warning and the session
keeps `default`; the request did not land, so it is not stopped for this. Only a
JSON-RPC error frame (an `AcpError` carrying its `code`) is a refusal: a child that
exits, a broken pipe or a shutdown while the request is sent or awaited ends the start,
as it does during the startup model, and the caller retries or restarts it. A `set_mode`
`auto` left unanswered within the wait is not a refusal: the adapter may still apply
`auto`, or the fallback below, after Crew gave up, so Crew logs a warning and sends
`session/set_mode` `default` before the first prompt, and marks the request withdrawn
(`_claude_auto_withdrawn`): an `auto` reported after that is moved back as well. A cancel of the start once
`set_mode` `auto` is on the wire and before the start drain has read its mode reports
leaves the same unknown answer, and a cancel skips `ensure_ready`'s handler, so the
Claude-owned start drain ends the process itself
(`client_claude_mode_seams._ended_on_requested_mode_cancel`; `new_conversation` ends it on
any failure), and the next
prompt starts a new one. `ensure_ready` wraps the whole start in the same guard, so any
failure after the requested-mode pin and before the start drain settles (a cancel during
the startup model included) ends the half-started process. On a model without Auto mode
support the adapter answers `{}` but puts the session in `acceptEdits`, the same
fallback it applies to a `defaultMode: auto` it honours. `acceptEdits` approves a file
edit without asking Crew's gate, and here it was Crew's own `set_mode` that put the
session there, so Crew logs a warning naming it and sends `session/set_mode` `default`
before the first prompt. Every live model switch Crew sends (`AcpClient.set_model`: the
picker, `/model`, a warm-pool claim) reaches the Claude-owned
`_push_model_config_option` override, which moves a requested-`auto` session confirmed
in `auto`, `acceptEdits` or `bypassPermissions` to `default` first
(`_leave_claude_approving_mode_for_model_switch`). On a direct client, a refused or
unanswered restore, model-switch or apply move runs a registered captured-process stop;
on a shared runtime it uses the session driver's logical close. After a failed move, the
model switch is not sent. Only a session that follows its requested mode
(`_follows_requested_mode`) is moved: any other claude session, one in a mode it
inherited from `~/.claude` or a resumed transcript included, is switched in the mode it
is in, with no `set_mode`, as on main. The requested `auto` is applied at
session start only (`session/new`, `session/load`, a fresh conversation), so after a
live switch, or a model the adapter refuses, Crew does not apply it again: the session
runs in Default mode and asks before tools run, unless its plan is approved with the
adapter's "use auto mode" option, which moves it to `auto` while the ceiling permits
`trust` (below); leaving `auto` logs one warning. The adapter only moves an `auto`
session to `acceptEdits`, so no mode report the switch itself causes can follow it.
A turn the agent starts on its own does not pass through `ensure_ready`, so this is what
keeps it out of `acceptEdits` after a switch; its first frame is already the adapter's,
so nothing can be undone at its start. For the rest of the session Crew follows every mode report of a session that
requested `auto`: `ClaudeAcpClient._read_message` hands each frame off the wire to
`_note_claude_mode_report`, which keeps the confirmed mode current. The follower runs
only on that first stdout consumption; a frame the idle reader retains in `_buffer` is
not followed again when a response or turn reader replays it. Reports read before
the start has settled keep the restore path. A start settles at its last step: the
Claude-owned start drain of `session/new` or `session/load`, or the end of a fresh
conversation (`_claude_mode_settling`, set by `_track_claude_starting_mode`). The drain
retains its idle window, so a fallback after `set_mode` `auto`, its timeout undo or the
startup model is moved back to `default` before the first prompt, and the report that
answers the start's own `set_mode` `auto` is followed as the start's; a refused or
unanswered move stops the session. Once the start has settled, a report that newly puts the
session in a mode it may not hold stops the captured process immediately instead of
waiting for `ensure_ready` (`_claude_settled_report_needs_a_stop`): `acceptEdits` or
`bypassPermissions`, which the session never requested, or `auto` while
`_claude_auto_withdrawn` is set, the session left a foreign `settings.local.json` out
and does not keep `auto` beside another Crew session's seed ("A project-owned settings file" below)
(`_session_excludes_local_settings`: that path
cannot keep `auto`, and its unasked calls get no SEL row), or `_claude_auto_permitted` answers no (as it does while a ceiling that
narrows the scope is still being installed). The reader awaits that stop
before it can consume the next frame, so an agent-started turn cannot dispatch a tool in
such a mode; the stop starts no second stdout reader and uses the same interrupted-call
accounting and captured-process teardown as a live policy denial. Any other settled
`auto` schedules nothing, such as the end of an EnterPlanMode cycle (`plan`, then `auto`
once the plan is approved with the adapter's "use auto mode" option), in a governed
session or after a live model switch alike: the session keeps running in it, its unasked
calls are attributed to `claude_classifier`, and a ceiling that denies `trust` later
still stops it through the deny hook. `auto`
puts Claude's own classifier in charge of approving tool calls: an approved call asks
nothing, so it reaches no `hooks.on_tool_call`, exactly as a project allow rule does.
Crew still records it: when a call of a requested-`auto` session, or of a session that did
not request it but that Crew confirmed in `auto` at its start (such as one it started in
from the user's own Claude settings or resumed in from its transcript) while the Auto mode
switch has not moved it and its latest mode report still names `auto`, reaches a terminal
status without a `session/request_permission`,
`AcpClient._maybe_audit_unasked_tool_call` writes an SEL `tool_invocation` row for it
(`outcome` `auto_approved` when it completed, else its status) that names what
approved it, read from the session's confirmed mode (`_claude_confirmed_mode`). If
the installed-ceiling hook stops the process before a terminal update arrives, the
same row is written with `outcome` and `metadata.tool_status` `interrupted_by_policy`:
`_settle_unsettled_unasked_tool_calls` settles every id the turn in flight observed (each
turn's start clears `_observed_tool_calls` with `_sel_settled_tool_calls`, on the
`send_message` path as on the stream) and builds its row from the
session's state before the stop, and `_write_unasked_tool_call_rows` writes those rows
after it, so a racing terminal update cannot duplicate one. Ending the process
cannot classify a frame still unread in the pipe: an already observed call may be
recorded as `interrupted_by_policy`, while a call not yet observed gets no row. Every
interrupted row has `metadata.reason` `claude_unasked_call` and `decided_by`
`claude_unattributed`, because the following `session/request_permission` may still be
unread; `metadata.permission_mode` still names the confirmed mode. A completed
unasked call in a confirmed `auto` has `metadata.decided_by` `claude_classifier`. In a confirmed
`bypassPermissions`, or for a file edit (ACP kind `edit`, `delete` or `move`) in a
confirmed `acceptEdits`, the modes a requested-`auto` session keeps when it starts
there (a `~/.claude` default, or a resumed transcript) and the request does not move
it, `decided_by` is `claude_permission_mode`. Any other unasked call in `acceptEdits`
(a read Claude's own rules pre-approve) is not one that mode approves, so its row has
`decided_by` `claude_unattributed`. `metadata.permission_mode` names the mode in every
row. Adapter-reported mode ids longer than `harness_notices.MODE_ID_MAX` are ignored at
the start response and on both report shapes, so none is retained in that metadata.
The confirmed mode is the one the response or the pin names, or `auto`
once `set_mode` `auto` is answered and no mode report for the session (a
`current_mode_update`, or a `config_option_update` of its `mode` option) buffered during
the wait names another, or `default` once an unanswered `set_mode` or the fallback is
undone, and after that the mode the session's latest report names. A session that did
not request `auto` keeps the mode its start names until the Auto mode switch moves it
to `default`; its later mode reports are not followed but recorded for the audit only
(`_claude_reported_mode`, no stop or restore), so it gets rows while both that mode and
its latest report name `auto`, and none after the switch. A requested-`auto` session
confirmed in `default`, `plan` or `dontAsk`, or in no mode Crew could confirm (a
refused or unoffered `set_mode`, an undone one, such a start, or a start that never
reached the read-back), still gets a row for every unasked call, as on main, with
`metadata.reason` `claude_unasked_call` and `decided_by` `claude_unattributed`: the
asking rules or one of Claude's own rules let the call run, and neither the classifier
nor a mode that approves on its own did. That row is an after-the-fact
record, not a gate. Only the literal value
`auto` resolves, a backend that seeds no settings file resolves to nothing, and with
no opt-in the seed names `defaultMode: default` unless another settings file picks the
starting mode (`claude_settings_sources.a_source_chooses_default_mode`): the user's
`~/.claude/settings.json`, the managed file or one of its drop-ins naming any
`defaultMode`, or the project's checked-in `settings.json` naming one known not to
escalate (`plan`, `dontAsk`, `default`, any case; the SDK drops `auto`, `acceptEdits` and
`bypassPermissions` from that tier, `filterEscalatingDefaultMode`). Any other project
value, misspelled, `null` or not a string, still gets the seed's `default`. Without that `default`, a
session no file names a mode for starts in the adapter's own default, which since
claude-agent-acp 0.101.0 is `auto` when the session's model offers it
(the adapter's `resolveInitialPermissionMode`). There Claude's own classifier decides
every call no seeded ask rule names (an MCP tool's, for one) without asking Crew's
gate; the `Bash`, file-write and `WebFetch` asks above still reach it. A session whose settings do
pick a mode starts in it (a resumed one in the mode its transcript was left in), and
by default keeps it unless it takes the exclusion path or is a Side Chat.
`KIROCREW_CC_PIN_INHERITED_MODE` (`resolve_cc_pin_inherited_mode`, off by default)
turns on the broader pin: `_pin_claude_starting_mode` then moves a session that
carries Crew's tools out of an `auto` or `bypassPermissions` start to `default` before
the first prompt, on an adapter at or above `CLAUDE_ACP_SETTING_SOURCES_MIN_VERSION`
("A project-owned settings file" below). Crew never seeds `bypassPermissions`:
`resolve_cc_permission_mode` resolves only `auto` and warns on anything else. That mode
can only arrive from settings Crew did not write or from a resumed transcript; the
settings case is the disclosed inherited-settings gap below. Apart from the file tools' credential-path and write-protected floors ("What Crew gates on this harness" above), the gate half of the `auto` trade (a host check before every call runs) is not implemented.

This is documented, intended Claude Code behaviour, not a defect introduced by making
the harness selectable — the harness was already implemented and reachable by any
edition that registered it. But it means the guarantee differs per harness, so the
dashboard states the difference on the Claude row
(`claude_uses_its_own_permissions`: file reads and the MCP tools the user's own Claude
settings allow run unasked, commands, edits and web fetches normally do not; and
`claude_auto_mode`: while Claude Code's Auto mode is on, Claude may approve those
without asking). "Normally" stands for
the cases where Crew's ask rules do not reach Claude Code, such as managed Claude
settings that take only their own rules. The row says its sign-in once, and leaves out
the seeded-settings approval sentence, which these two sentences replace, and picking Claude
Code anywhere in the dashboard is confirmed with the same facts (`useToolUseConfirm`),
above the first-run setup screen too, rather than leaving an operator to discover it from a call that never asked. Kiro CLI and KAS have no equivalent
settings file that can pre-approve past Crew's gate, and deliberately carry no such
line.

Anthropic documents two mechanisms that would close even the pre-approved case — a
`PreToolUse` hook, which runs before every other step and whose deny holds even in
`bypassPermissions` mode, and excluding `project` from `settingSources`, which stops
the untrusted copy being read at all. `claude-agent-acp` forwards the second: it
spreads `_meta.claudeCode.options` over its own `settingSources: ["user", "project",
"local"]` default, verified against release **0.84.0** (`dist/acp-agent.js`). The
project-owned settings path below relies on it, so that path is floored at
`CLAUDE_ACP_SETTING_SOURCES_MIN_VERSION` (0.84.0), twice. Before spawn, the installed
package's own `package.json` version decides whether the path is taken at all; a
wrapper script with no `package.json` beside it is judged on the `agentInfo.version`
the same command reported at its latest handshake in the gateway process. After
`initialize`, the reported `agentInfo.version` must agree, or the session is stopped
before its first prompt. Below the floor, or with no readable version, the project file
stays loaded and the array stays withheld. The forwarding
itself is not read back; the floor is the evidence. Whether it forwards a `PreToolUse` hook is still not answered
in this repository, and that is the prerequisite for Crew gating *every* Claude tool
call rather than every call Claude asks about.

A session that cannot run without the session options is refused below the floor:
one that leaves the project tier out, a Side Chat, a zero-tool session such as the
background session, a worker with narrowed built-ins, or a session that holds a
project MCP server or runs with `strictMcpConfig` because its project MCP file could
not be read (`_claude_session_needs_options`). When the installed package's version is a known
version below the floor, `ClaudeLaunch.resolve_spawn` refuses it before any process
starts (`_refuse_claude_session_below_floor_before_spawn`). A version that cannot be
read, such as a wrapper or an override, leaves the decision to the handshake check in
`_pin_claude_starting_mode`, even when a wrapper's earlier handshake was remembered:
a session refused before spawn never reaches a handshake, so a remembered version
would never be corrected after an upgrade. Both refusals are `AcpToolGateUnroutable`, worded for the
person with the upgrade command (`user_worded`), so a chat surface shows them, and
`ensure_ready` does not retry them with a fresh process: a respawn reads the same
version. A chat that needs none of the options still starts on such an adapter,
without Crew's MCP tools. Pinned by `test/test_claude_below_floor_before_spawn.py`.

When the held project servers are the only need (`_claude_needs_options_besides_held`
is false), the refusal is `ClaudeHeldProjectServersUnroutable` and names both ways
forward: allow the servers, or upgrade. Its own text, which Slack and the other
channels show, sends the person to a dashboard Claude Code chat on the same folder,
the one place that raises these cards. The dashboard turn whose start it refuses raises the servers'
`mcp.project_server` cards in the chat
(`dashboard.project_mcp_cards.offer_cards_for_refused_start`) and, when at least one
card is there, shows the refusal worded for that chat (`with_cards_shown`): it names
the cards alone only when every held server has one, and otherwise also the servers
left with only a notice (a secret in the launch, too large, an unusable name, past the
card limit), which must be fixed in the file; once they are all allowed,
nothing held remains and the next message starts the chat. The servers never run
before that: the old adapter is never handed a session that relies on
`disabledMcpjsonServers`.

### The agent spec's own hooks

The harness is handed no agent spec, so nothing in it runs the spec's `hooks`. Crew's
turn loop fires the events that cannot refuse a tool call instead: `postToolUse`,
`userPromptSubmit`, `agentSpawn` and `stop` (`ACP_BACKENDS_CREW_FIRES_SPEC_OBSERVER_HOOKS`,
`agent_sdk/spec_hooks.py`), on the chat and subagent turn loops, through the same hook
store, gates and sandboxed spawn as a Hooks-page hook. A call whose frame has kind
`execute` (the Bash tool) is named `execute_bash` for a matcher and on the hook's
stdin, so the default agent's `audit.log` hook records Claude's shell calls too. It
fires once per call, on the call's terminal update.

`preToolUse` is left out. A pre-approved call never asks (see above), so a Crew-fired
gating hook would be skipped on exactly the calls it most needs to see. A new session
whose spec carries one gets a `notice` row saying it does not run, and the mirror rules
the hooks concern `no-channel`. The backend card says only that much: its `hooks` line
narrows to `hooks_pre_tool_use` ("the preToolUse hooks ... will not run",
`backend_mcp_ability.HOOKS_PRE_TOOL_USE_CARD_ID`), while `kirocrew doctor` keeps the
route-level `no channel yet: hooks`. Nothing gates on the spec here, so Claude stays out of
`ACP_BACKENDS_CREW_FIRES_SPEC_HOOKS`: a spec that cannot be read leaves the turn with
no spec hooks, never a blocked call.

### MCP tools on a Claude session

The `claude-agent-acp` adapter reads **no** agent file: the `mcpServers` array on
`session/new` / `session/load` is the only channel Crew has onto a Claude session's
MCP surface (the harness mounts its own user- and project-scope `mcpServers` and
plugins beside it), and an empty one means zero Crew tools — `kirocrew-core`, cron and every
user-configured server absent, while the harness itself (prompts, streaming, model
and effort selection, the full `session/request_permission` flow) works. So
`_session_mcp_servers()` fills it, from `acp/session_mcp.py`:

- **The materialized kiro agent spec is the source.** `~/.kiro/agents/<name>.json`
  is already the merge point for the dashboard's Kiro Crew scope
  (`~/.kiro/crew/mcp.json`) and kiro's global `mcp.json`, so a user-installed
  server needs nothing CC-specific. There is no second, CC-shaped registry to keep
  in sync, and the spec is read **per spawn** — installing or toggling a server
  takes effect on the next session, with no gateway restart. The read goes through
  `agent_discovery._read_agent_spec`, the repo's one hardened reader, labelled
  `operation="session_mcp_servers"`: the agents directory is user-writable and
  shared with other tools, so a symlink whose resolved target is sensitive is
  refused and audited, and an oversized file is refused at the size cap rather
  than being read into memory mid-spawn.
- **`tools` references decide what mounts.** kiro-cli mounts a server only when
  `tools` names it (`@server` or `@server/tool`); the CC array has no such
  indirection, so the reference is applied during translation. Without that, an
  entry deliberately left unreferenced — the shape every `opt_in` grant uses, and
  what a hand-narrowed spec looks like — would come alive the moment a session ran
  on CC.
- **The same `tools` list limits Claude Code's own built-ins** for an agent whose
  spec Crew does not write (`agent_sdk.spec_builtin_tools._crew_written_agents` is
  the set left out) and that is not a Bot's worker. A non-empty list with no
  entry that grants every built-in (`*`, `@builtin`, `@builtin/`, `@builtin/*`)
  makes the mirror set `SessionProjection.builtin_tools` to the built-ins of the
  kiro-cli tools it grants
  (`agent_sdk.claude_worker_tools.claude_agent_builtin_tools`, the worker's
  `CLAUDE_WORKER_BUILTINS_BY_KIRO_TOOL` read as an include list, with a granted
  `fs_read` also keeping `Glob`) plus `ToolSearch`, and the client sends it as
  `session/new`'s and `session/load`'s `tools` option, on a withheld array too; a
  session on a shared claude process gets the same option from the runtime's
  projection (`ClaudeHarness.session_meta`'s `builtin_tools`). An entry no row covers
  grants no built-in and refuses nothing; a built-in outside the table
  (`TodoWrite`, `AskUserQuestion`, `Skill`, ...) is withheld. Below the
  session-options floor the session is stopped before its first prompt, as a
  narrowed worker is. A list that grants every row, `tools: []` (the tool-less
  session below) and Side Chat keep their own shapes.
- **kiro-cli's registry filter is SYMMETRIC, and only one half of it is
  reproducible here.** Outside registry mode kiro-cli drops the entries that
  *carry* `type: "registry"`, and that half is mirrored exactly: the marker is on
  the entry, so the decision needs nothing else. Inside registry mode kiro-cli
  resolves each marked entry against the **admin's catalog** by map key, drops
  what the catalog omits, and applies the catalog's own command override — and
  none of that is available here, because only kiro-cli fetches the registry URL
  and it persists neither the URL nor the catalog. A marked entry therefore
  cannot be positively *authorized* on this backend, and a `"type": "registry"`
  line is one any user can add to their own spec, so in registry mode marked
  entries are **withheld** rather than launched. The unmarked ones are dropped for
  the reason they always were, which leaves a governed install with nothing from
  the spec at all on this harness.
- **Crew's own control plane is exempt from that withholding**, because it is
  re-derived from `agent.managed_mcp_spec_entry` rather than read from the
  user-editable spec: it is the host's own process, and withholding it would leave
  the session unable to report back to its channel — the exact defect this seam
  exists to fix, on precisely the installs that are most governed. The residual
  difference from kiro-cli is stated for what it is: an administrator who omits
  `kirocrew-core` from the catalog has it dropped there and kept here (one
  host-owned server wider), while every third-party server goes the other way.
- **A server the MCP gateway brokers yields to its stub, and the MIRROR places
  the stubs.** The pooled broker emits a stub under the SAME name as the
  agent-spec entry it rewrites. Emitting both would put two elements with one
  `name` in a single array: either the raw entry shadows the stub and the
  session bypasses the broker, or both register and every pooled backend runs
  twice. The client resolves `injection_server_names` for its overlay and
  passes the set down; an unreadable overlay degrades to "no stubs", never to a
  session with no servers. The stub ELEMENTS come down the same call
  (`stub_elements`) and the mirror appends them itself -- the client's shared
  append (`_pooled_mcp_servers`) is inert for every mirrored backend -- so two
  of the rules that narrowed the translated half cover the stubs: a stub for a
  server this agent's `tools` never references is not mounted (the gateway
  overlay is written per agent from the GLOBAL settings file as well as the
  agent's own spec, so it can carry exactly that stub), and a session whose
  permission surface Crew does not own gets no stubs along with no array. The
  registry ceiling reaches the stubs through that same call: both
  `pooled_session_servers` and `injection_server_names` withhold a stub under
  registry mode, because a stub is by construction an UNMARKED entry -- the
  rewriter refuses to wrap a `type: "registry"` one -- and nothing here can
  resolve a name against the admin's catalog. Holding the line at that one
  overlay read covers every mirror that mounts `stub_elements`, codex included,
  and any future one; it holds on the kiro-cli path too, where an element
  injected on `session/new` is launched as given rather than filtered against the
  catalog. Crew's control plane is
  exempt there on the same grounds it is exempt above, and the two functions must
  agree, or a name in the set with no element behind it withholds the spec's only
  copy of that server. A stub
  for a spec-narrowed server stays mounted, unlike codex: the narrowing rides
  `permissions.deny` in `settings.local.json`, which matches the stub because it
  registers under the same server name.
- **Crew's control plane is re-derived, not copied.** `kirocrew-core` and
  `kirocrew-cron` come from `agent.managed_mcp_spec_entry`, so a stale hand-edited
  command in the spec cannot cost a session the tools it needs to report back at
  all. A missing or malformed spec degrades to the control plane alone; nothing in
  the path raises, because a bad element fails the whole `session/new`.
- **`autoApprove` is not translated.** Its nearest CC equivalent is a
  `permissions.allow` entry, and a pre-approved tool is one Claude never asks
  about — so the call would never reach the host gate that carries the deny floor,
  the sensitive-path check and the governance ceiling. Every MCP call on this
  backend stays gated. `timeout` is kiro-only and dropped. An operator's
  `hooks.auto_deny_tools` entry in the `@server/tool` or `@server` spelling binds
  to such a call through its `mcp__<server>__<tool>` title, since the adapter sends
  no `_meta.kiro` server name; the grant tiers never read that title as an
  identity (`docs/system-specs/modules/security.md`, the `auto_deny_tools`
  identity-plane paragraph).
- **`disabledTools` becomes a `permissions.deny` rule.** It cannot ride along in
  an array element either, but it is a RESTRICTION: dropping it while forwarding
  the server it narrows would silently widen the session's tool surface, which is
  what the dashboard writes that key to prevent. `session_mcp_deny_rules` turns
  each entry into `mcp__<server>__<tool>` and the settings writer merges those
  into `permissions.deny`, which CC evaluates ahead of every allow rule and of the
  host callback. An `excludedTools` entry `@builtin/<Name>` whose name is a plain
  identifier starting with a capital letter, as Claude Code spells its built-ins
  (`@builtin/Workflow`, read by
  `claude_worker_tools.claude_builtin_deny_rules`),
  adds the bare rule `<Name>`, so that one Claude Code built-in is off and the
  others stay; the default agent's entry reaches Crew's worker through the spec
  mirror. A crewmate's worker takes its rules from the spec built for its
  session, not the base on disk by name
  (`session_mcp_crewmate.crewmate_worker_deny_rules`): each `disabledTools` entry,
  each `@server/tool` in its `excludedTools` and each whole `@server`
  (`mcp__<server>`). A native tool its crewmate file excludes is not a deny rule:
  the worker's `session/new` options carry `tools` listing only the built-ins of the
  native tools it keeps (`agent_sdk.claude_worker_tools.claude_worker_builtin_tools`,
  captured in `claude/worker-native-tool-limits-live.jsonl`); like a zero-tool
  session, it is stopped before its first prompt when the adapter that answered the
  handshake is below the session-options floor or reports no version
  (`_pin_claude_starting_mode`). A worker whose file
  excludes a native entry no built-in covers (`use_aws`, a bare `@builtin`, a glob),
  or sets a `disabledTools` that is not a list of tool names, is refused before
  spawn, since nothing here carries it. The seed and the array read that spec in turn, so the
  array is held to the settings the session ships (the inline settings, or the
  `settings.local.json` on disk, read only as Crew's own seed, never through a link): when the spec the array reads asks for a rule
  they lack (the crewmate file was narrowed in between, or a re-seed was
  declined), the whole array is withheld
  (`session_mcp_crewmate.worker_array_outruns_seed`), and each of its servers is
  recorded on the session's MCP report as failed, with a reason that says a new
  session helps: the next start writes the settings again. One asymmetry
  remains open: a
  `@server/tool` reference grants ONE
  tool on kiro-cli while the array mounts the whole server here, and the set to
  deny is not knowable without connecting to the server — those extra tools still
  reach the host permission gate, so the surface is wider, not ungated.
- **`toolsSettings` shell and write allowlists are enforced at Crew's gate.**
  claude reads neither `shell.denyByDefault`/`allowedCommands` nor
  `fs_write.fallbackAction: "deny"`/`allowedPaths`, so for a backend in
  `ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS` (claude, opencode and goose) the client reads
  them from the spec `_resolve_session_mcp_servers` projected (or reads the spec
  again when the array is withheld), through `acp/spec_tools_allowlists.py` and the
  KAS readers it wraps, and `_build_permission_event` stamps them on every request
  the session's process raises, a native sub-agent's (`parentToolUseId` or a
  foreign `sessionId`) included: that child runs in the same process under the same
  spec and has none of its own. The gate's `spec-shell-allowlist` and `spec-write-allowlist` rows
  then refuse what they do not cover, under `AUTO_APPROVE` too
  (`docs/system-specs/modules/security.md` § claude spec allowlists). While either
  is set the seed adds `permissions.ask` rules (`Bash`; `Edit`, `MultiEdit`,
  `NotebookEdit`, `Write`), and the `session/new` envelope's inline `settings` carry
  them too, so a project `settings.local.json` Crew declines (and its allow rules)
  cannot drop them. CC evaluates them ahead of every allow rule, the
  read-only auto-allow and `acceptEdits`, so those calls raise
  `session/request_permission` at all. `deniedPaths`, `web_fetch.blocked` and the
  other `toolsSettings` entries are not carried on this backend.

Both call sites are fed from the one function —
`_new_session_following_substitution` (`session/new`) and the `session/load`
branch — and the array is ordered by server name so the two are comparable.

Those call sites are **synchronous**, and that is a harness-parity constraint
rather than a style choice. The translation reads disk, but it runs once per
spawn in `_resolve_session_mcp_servers` (off the loop, from the claude adapter's
own launch, `ClaudeLaunch.resolve_spawn`) and lands in `_session_mcp_cache`; `_session_mcp_servers` only
hands the cached list out. Awaiting an executor hop at the shared site would put a
new scheduling and failure point on **every** backend's construction path,
kiro-cli included — and the kiro path is not allowed to change in service of an
adapter (`AUTOSDE.yaml` `harness-parity` H13). The capability set is still what
decides: the set check comes first, so a harness outside it returns `[]` before
the cache is ever consulted, and a set member with a cold cache resolves inline
rather than coming up with no tools. `_reset_state` clears the cache, which is
what keeps the per-spawn freshness promise.

The kiro-cli path is unchanged: it receives the same servers via `--agent`, and a
duplicate array here would shadow the spec's own entries, so that backend passes
none.

**A call on a placed server carries its identity to the gate.** The adapter's
`tool_call` frame names an MCP tool only in its fused `_meta.claudeCode.toolName`
(`mcp__crew-probe__crew_probe_echo`), and its `session/request_permission` adds
`_meta.claudeCode.mcpServer` `{name, source}` (captured live in
`test/fixtures/acp_frames/claude/mcp-stdio-mount-live.jsonl`). On a claude session
`build_permission_event` reads that pair through
`permission_requests.claude_mcp_identity`, and only when all of these hold: `source`
is `dynamic` (a server the client handed over on the array), the name is one Crew
placed there (`_harness_mcp_server_names`), `toolName` is exactly
`mcp__<server>__<tool>` and equals the name the preceding `tool_call` frame stamped,
and both halves pass `mcp_identity_name`. The title is never read. Such a call then
reaches every tier keyed on a trusted `(server, tool)` exactly as a kiro-cli MCP call
does: `@server` operator grants and denies, the Reads-mode own-tool proof, the
`MCP_DOCUMENT_BODY_FIELDS` exemption and the heartbeat core reads. Like a kiro-cli
MCP call's, its `command` argument leaves the raw-command tier (it names its server);
its arguments are scanned as any trusted MCP call's are. Any other frame (a user, project or plugin server of the
harness's own config, a server Crew did not place, a mismatched name) keeps the empty
identity, so it stays title-only and `_foreign_mcp_identity` never refuses the user's
own servers. Pinned by `test/test_claude_mcp_identity.py`.

For a session directive's out-of-band record, the call's tool name comes from
the trusted `_meta.kiro` pair first, then from Claude's
`_meta.claudeCode.toolName` stamp. A Claude stamp must name a directive as
`mcp__kirocrew-core__<tool>`. A built-in or another server in the stamp
prevents the call from resolving by title. The legacy fused wire title is
a fallback when there is no stamp. In claude-agent-acp 0.109.1 the wire
title became `kirocrew-core: <tool>`, and the stamp still carries the fused
name. This resolution selects a record by the call's input digest. Applying
a marker from a tool result still requires the trusted core MCP pair.
Dashboard and messaging can use a separate refinement delivered before the
result to replace the selector or refresh it with the complete arguments.

The row of such a call, and its task label on a channel, show the tool's
declared title ("List sessions") on either wire title. The row carries no
stamp, so the title derivation reads the title: `mcpIdentityFromTitle`
(`website/src/utils/toolCallTitle.ts`) and its mirror `mcp_identity_from_title`
(`tool_call_title.py`) read the fused form as an MCP name, and read
`<server>: <tool>` only when `data/mcp_tool_titles.json` declares that tool on
that server. A sentence can have that shape, so any other pair keeps its
title: another server's tool reads `github: list_prs` as the adapter wrote it.
Pinned by the `server: tool` cases of `test/fixtures/tool_call_titles.json`.

### Session-scoped Claude settings

`_write_claude_local_settings` writes `<work_dir>/.claude/settings.local.json` before
the primary spawn (not only on the model-substitution retry) with
`permissions.defaultMode` when requested (the SDK drops an `auto` there, so
`_apply_claude_requested_mode` applies it with `session/set_mode`; see above),
`permissions.deny` rules derived from the spec's `disabledTools` and `@builtin/<Name>`
exclusions, and the `permissions.ask` rules a `toolsSettings` shell or write allowlist needs (above)
together with the scheduler rules. Project-server holds belong only to the inline
settings on `session/new`, `session/load` and `session/fork`, not this shared seed:
`disabledMcpjsonServers` names each server of the folder's `.mcp.json`, and of each
parent folder's that Claude Code also reads (the home folder's excepted), the person
has not approved there (see the project MCP check in [security](security.md)).
Claude Code reads those names as rejected regardless of the session's setting
sources. Once the provider-advertised model cache is warm it
writes `availableModels`, and only when another settings
source (user `settings.json`, project `.claude/settings.json`, or the managed
`managed-settings.json` and its `managed-settings.d/*.json` drop-ins) already defines
one; on a cold cache both keys are omitted, except for the covered names below. Claude Code's rule is that an allowlist
entry naming a specific id disables that family's alias wildcard, so Crew's own list
would cap `haiku` at Haiku 4.5. The
adapter gives each literal `availableModels` entry one picker row, while the CLI also
allows the newer models that a version prefix covers (`claude-opus-5` allows
`claude-opus-5-5`). So when Crew writes its list it also names the keys of the user's
own `modelOverrides` that an entry of the user's own `availableModels` covers
(`claude_settings_sources.user_models_a_family_entry_covers`); the adapter's union
then lists them. Those names come from no cache, so they are written on a cold cache
too. Crew adds only names the user's `settings.json` holds, skips family
aliases, and adds none when a managed file sets `availableModelsMatch` to `exact`. The
post-capture re-seed fills them after `session/new` records the backend's actual
list, under the same conditions. Managed policy that Claude Code reads from the OS
rather than from a file (a macOS MDM profile, the Windows `HKLM`/`HKCU` policy keys)
is not checked. Neither are server-managed settings, which the CLI caches as
`remote-settings.json` in its config directory and applies under its own trust rules for
that stored copy; the Windows managed-settings directory the CLI also reads under WSL
when `wslInheritsWindowsSettings` is set; or a project `.claude/settings.json` that is
itself a link, which Crew refuses to open. A list defined only there is
missed: the seed then
omits Crew's list as it does on a cold cache, so a versioned `[1m]` pick can resolve
to the 200K window under that policy.

**A session's pinned model is never written as `model`.** Claude Code reads a
settings `model` as a pin and folds that model's whole family into one alias row: a
session pinned to Opus 4.8 is offered one `opus` row (Opus 4.8) and no Opus 5 or Opus
5.5, Crew then caches that short list as what the account is served, and an in-chat
`/model` to the pinned id does nothing (#37240; measured with
`@anthropic-ai/claude-agent-sdk` 0.3.312's `supportedModels()`). The pin reaches the
session over `session/set_config_option` instead (`_apply_startup_model`), which
narrows nothing, so the seed only has to list it when it carries `availableModels`.
Pinned by `test/test_acp_session_mcp.py::TestLocalSettingsSeed::test_a_pinned_model_never_reaches_the_settings_file`.

The model-substitution retry is the one case that writes `model`, warm cache or cold.
When `session/new` returns the policy advisory ("Model X is restricted ... Using Y
instead") with no session, the refused X is the model the seed left to the user's
settings (their `settings.json` `model`, or the adapter default), not necessarily the
session's pin. So the retry re-seeds with `model` set to the session's pin when the
pin, folded onto the advertised spelling, is in the cached advertised list (that
list already applies the policy allowlist, so the pin is served), and to Y as the
backend spelled it otherwise: no pin, a pin not advertised, or a cold cache
(`_substitution_retry_model`). The session runs that model. Without the key the user's own
`settings.json` still names X, so the retry would be refused the same way. That is
the state of every install whose pinned model is restricted from its first session,
because no `session/new` has ever succeeded to warm the cache. A pin the seed already
adopted (in this start or an earlier one, `_adopted_substitute_model`) and the backend
now refuses is never named again, even when the advertised list still names it: that
list can be older than the policy, so the retry names Y. Only a refusal of Y itself,
when the seed already names Y, is not retried, since a retry cannot help; this holds
when Y equals the pin too, because the pin never reached the refused request. The two
`test_a_model_adopted_earlier_and_refused_now_falls_back_to_the_offered_one` tests
(`test/test_acp_client_model_substitution.py`, `test/test_claude_shared_runtime.py`)
pin this on both paths. When the
retry named the pin and the backend refuses that too, the start falls back ONCE to
the model the second advisory offers, as before the pin left the seed: a session on
the offered model beats one that never starts. When that is refused as well, the start
names models from the user's own enforced list (`_next_listed_model`): the adapter can
fold the offered id back onto an alias the list also holds, and Claude Code refuses the
alias again, naming the same model. The list is `availableModels` of the managed
settings, else of the user's `settings.json`, never the project's
(`claude_settings_sources.listed_model_ids`): entries that name a version, each sent as
its `modelOverrides` target, in list order. The user's file, here and in the seed, is the
one in the launched process's own config directory (`_claude_config_dir`). Each
is named in turn, none already sent by this start, and none sent after `_INIT_TIMEOUT` from
the first refusal. With no readable list one start sends `session/new` at most three
times. A start that is not refused reads no list. A session on a listed model the chat
did not ask for, by its entry or that entry's target, gets one notice row (`listed_model_notice`); when none starts, the error
(`AcpModelListRefused`, startup outcome `model_list_refused`) says whose list it is, the
user's or the organization's, and whether names were left untried. The retry's
model also rides the envelope's flag tier (`_meta.claudeCode.options.settings.model`,
`_claude_session_meta`), since a seed a sibling session shares is not rewritten and
the flag tier outranks the user's settings the refused default came from. The per-chat
client (`_retry_after_model_substitution`) and the shared runtime
(`ClaudeHarness.adopt_substituted_model`) apply the same rule. The adapter reads
`ANTHROPIC_MODEL` ahead of every settings file, so a restricted id set there is not
replaced by this re-seed. Pinned by
`test/test_acp_client_model_substitution.py::TestSubstitutionFollow::test_retry_on_cold_cache_seeds_the_substitute_model`
, `test_a_served_pin_survives_a_refused_inherited_default` and
`test_a_refused_pin_falls_back_once_to_the_offered_model` (in it and in
`test/test_claude_shared_runtime.py`).

With `agent.model` at `auto` the seed writes no `model` key, so the adapter takes the
model from the user's own settings (`ANTHROPIC_MODEL`, then `settings.model`). After
`session/new` or `session/load`, Crew sends that reported id back to the adapter.
Otherwise a resumed session can run Claude Code's built-in default instead
([model-selection.md](../common/model-selection.md#-only-inherits-a-served-default)).

**Crew creates the file, or adopts only a byte-for-byte Crew-authored orphan;
otherwise it leaves the path entirely alone.** `work_dir` is routinely a checked-out
project the user also drives with `claude` by hand, so a foreign
`settings.local.json` may belong to the user or a live sibling session. Crew reads
neither for merging, rewrites neither, and deletes neither. A durable
`seed_provenance` record stores the expected digest and arbitrates a live claim;
that lets a later process recognize, claim, and re-seed a file Crew left behind
after a crash without treating a user replacement as its own. The claim itself
revalidates the claimant's digest against the durable entry under the
cross-process lock, so a digest cached before another process recorded new
bytes cannot authorize adopting — and later deleting — a user's restoration of
the older bytes.

A fresh create uses `O_EXCL` + `O_NOFOLLOW` at `0o600`, so two sessions sharing a
`work_dir` cannot clobber each other. The session that loses that race treats the
file like one that was already there: it shares a matching sibling seed, or else
takes the guarded exclusion below. Re-seeding an owned file uses an inode-pinned
move-aside plus atomic replacement; a concurrent user replacement is detected and
left in place. Teardown runs ownership check, durable revocation, and deletion in
one shielded worker-thread transaction. If revocation or deletion cannot complete,
the old seed is restored or re-recorded so a later session can repair it rather
than leaving an unowned permission mode on disk. When the session's seed write
created the `.claude` folder itself, it records the folder's `(st_dev, st_ino)`, and
the same thread then removes that folder if it is still the one it created and is
empty, so a session run in a repository leaves no new entry at its root. A folder
that was already there, one made in its place, one that still holds anything (the
seed a sharer or a user edit kept included), or a link in its place stays. A sibling
session whose seed create finds the folder removed in that window makes it again, as
its own, and retries the create.

A folder the seed write creates also gets a `.gitignore` holding
`/settings.local.json` and `/.gitignore` (`client_claude_seed.SEED_FOLDER_IGNORE_BYTES`),
written exclusively and never through a link, so a session run in a checkout leaves
`git status` as it was while its seed is there. A test run's checkout-change guard,
which fails on a path that appears or goes during the run, therefore does not trip
when a Claude Code session in that checkout starts, resumes or ends. Anything a
person adds to the folder stays listed. A folder that was already there gets no
ignore file. Teardown removes the ignore file only when it is the folder's last entry
and still holds those bytes, then removes the folder; if something lands in the
folder in between, the ignore file is written again. The seed stays in the work dir
because claude-agent-acp picks a session's starting permission mode and model from
the settings files it reads there (user, project, local, managed), and the SDK's
`settings` option, the flag tier, is not among them.

That transaction runs from `shutdown`, and not every provider is torn down through
`shutdown`. A provider the session layer abandons — a start that was cancelled or
refused after the spawn, a warm-pool claim that failed, a `shutdown` that hung past
its bound — reaches `session_pid._sync_kill_provider` through `_dispatch_hard_kill`
and its client object is dropped afterwards. That path hands the client's
registrations back itself (`AcpClient.release_settings_seed_claim`), once the kill
gate has said what stands behind the pid: released when the teardown is
authorized, when there is no pid, or when the recorded root is known to be gone or
recycled; kept while a lease or tenancy still holds the runtime and while the
root's identity cannot be read, so a successor never re-seeds the permission file
under a runtime that may still be running (the conditions are the funnel's spec,
[runtime-ownership.md](runtime-ownership.md) § *The one kill gate*). The hand-back
withdraws the owner claim through `seed_provenance.release` and a reader lease
through `seed_provenance.unshare`, composed as `seed_provenance.release_held` and
gated on what the client's own token holds, so a client that holds nothing — every
kiro-backend client — performs no sidecar I/O. The release is the durable one, not
the in-memory `release_local`: the persisted owner holder carries this process's
live identity and `claim` re-reads it under the cross-process lock, so an in-memory
drop alone leaves the next client refused. The file and its record stay — this is
the recorded-orphan shape, which the next session on that `work_dir` adopts,
re-seeds for itself and removes on its own teardown. Without the hand-back a stale
live claim outlives its client for the rest of the gateway process: a resumed chat
whose first provider is torn down as leaked keeps every later provider on that
`work_dir` out of its own seed, and one whose payload the stale seed cannot be
shared with runs with the whole `mcpServers` array withheld
(`test_seed_claim_released_on_teardown.py`, which also pins the kept claim under a
live tenancy: the successor cannot re-write the file).

**One relaxation: a sibling seed that governs this session is SHARED, not refused.**
Two sessions of the same agent in the same `work_dir` render the same permissions,
and refusing the second one bought nothing — it ran with the whole `mcpServers` array
withheld, so only one session per project directory ever had Crew's tools
(`spawn_run`, `cron_*`, `session_ledger_record`). When the file on disk is a live
sibling's seed whose bytes are the ones Crew's durable record names
(`seed_provenance.share`, checked ignoring the live holder) and that carries this
session's permission keys, the client takes a shared-reader state
(`_claude_settings_shared`): the permission surface counts as governed
(`_permission_surface_governed`), so the array is delivered — but the client takes
no live claim, records nothing, and `_claude_settings_authored` stays false, so its
teardown neither unlinks the file the owning session is still running against nor
pops that owner's live slot.

Only the model half (`availableModels`, `model`) may differ from the payload this
client would have written (`_share_sibling_settings_seed`). It grants no permission,
and each session's own model reaches the adapter live: `_apply_startup_model` pushes
it over `session/set_config_option`, which claude-agent-acp accepts only for an
`availableModels` entry. So the seed must list the model this session runs (its
adopted substitute, else its pin), name none when this session runs neither, or, when
neither seed carries `availableModels`, leave the adapter on its own advertised list,
where the push is accepted. A pinned session then runs its own pin, and an unpinned one
starts on the adapter's default rather than an owner's substitute. The seed's bytes are read only when they match the durable
record, through the same bounded, no-follow, non-blocking read the ownership check
uses (`_settings_path_bytes`), and the share validates exactly those bytes. A seed
that differs in a permission key — another permission mode, another agent's deny
rules — or that would keep this session off its own model is refused exactly as
before. The hazard the live-holder rule exists for only arises when the permissions
differ, so they are the boundary of the relaxation. Every refusal logs the same
quiet informational message (`_log_declined_share`) naming what the session runs
without.

The sharer's stake is a live registration (`seed_provenance.share`, taken BEFORE
the byte checks so the owner's teardown cannot validate-race it; withdrawn on the
sharer's reset, and on a failed validation only when that validation created it —
a re-validating sharer keeps the lease its original validation earned). The
in-process registry (`_SHARERS`, like the `_LIVE` slot) is a cache; the authority
a DIFFERENT process consults is the holder entry the registration persists into
the durable record itself, under the module's cross-process file lock. Each
persisted holder carries a PID-reuse-safe process identity (pid + process start
id, from `platform_compat`), so `seed_provenance.claim` and the re-seed path
refuse while ANY process holds a live stake, and a holder whose process is
provably gone is stale and reclaimable — a crashed gateway leaves no permanent
lock. The guarantee is scoped to hosts where every Crew process runs a revision
that reads holder entries: a process on an older revision keeps only
`{size, sha256}` from the sidecar and consults no holders, so version skew
during an upgrade is the pre-existing digest-only exposure, not a regression
this mechanism can close. On a host that cannot prove a process start id, the
sidecar persists the
digest with empty holder groups: cross-process live-holder distinction degrades
to digest-only adoption. `share()` then declines every new reader lease, so
same-process siblings do not share either and take the declined-share path; only
`_LIVE` still arbitrates owners. While any sharer is registered, the file's future is pinned for
it: the owner's teardown leaves the file and the durable record in place (the
recorded-orphan shape a `kill -9` already produces, which the next session adopts
and repairs once the sharers are gone), `seed_provenance.claim` refuses new
adoptions, and the owner's own re-seed is declined entirely while a sharer holds
the file — `seed_provenance.record` refuses any digest change under a live sharer,
so neither a post-capture model-key refresh nor an edited agent spec's deny rules
land under a reader that validated the current bytes. Both are picked up once no
sibling is reading the file; the client declines a digest-changing re-seed before
the write and re-runs the check after it, so a sharer registering mid-re-seed
still causes a restore, exactly as it retracts an in-flight adoption. The
lingering file after a
clean owner exit under a live sharer is a disclosed cost of that pin, accepted by
design: no leaver ever deletes a permission surface another session is still
reading, and the residue is recorded and self-healing — the next session
recognizes the record, adopts the file, and repairs or removes it on its own
teardown. A user replacing the file by
hand remains their own action on their own machine — the same disclosed boundary
the owner path has always had.

Two supporting invariants keep every interleaving honest. Every durable provenance
mutation reports whether the sidecar agrees (a sidecar that is there but cannot be
read fails the mutation, never merged as empty), and the client changes its mirrored
session flag only after that result succeeds — with one deliberate asymmetry: when
a user has replaced Crew's seed, authorship (the half `_permission_surface_governed`
reads) drops the moment the bytes are observed foreign, whether or not the durable
hand-back landed, and a refused hand-back is carried on
`_claude_settings_claim_unrevoked`, which feeds no governance decision and only
makes teardown retry `forget`/`release` without touching the user's file. `record`
also promotes a reader to
owner in that one locked persist: the owner's reader lease disappears from both
memory and the persisted holder groups before authorship is published, so no
two-call owner-plus-own-sharer window can pin its teardown. A record reaches the
in-memory table only once its sidecar persist has LANDED, so a sibling can never
validate a share against a grant that then fails — which is also what lets a
failing re-seed persist restore the moved-aside prior bytes (still the recorded
ones) instead of stranding an unrecorded file. And every restore of a moved-aside
entry into a vacated pathname is a type-agnostic no-clobber rename —
`platform_compat.rename_noreplace` on POSIX, `os.rename` on Windows, which refuses
an existing target natively — so whatever the move-aside captured (Crew's own seed,
or a user's regular file, symlink or directory of any size) goes back exactly as it
is, with no copy, no size cap and no read of its bytes, and the aside name is
consumed by the move. On Windows that rename runs while
`platform_compat.pin_directory` holds the parent open, so the parent cannot be
swapped mid-restore and a junction already at the name makes the restore fail with
the aside kept. A settings file recreated at the pathname in that window is
preserved rather than silently overwritten: the rename refuses it and the moved
entry stays recoverable beside it as `.crew-gc` litter. Only a POSIX host or
filesystem without the no-clobber rename primitive falls back to the validated
byte copy `pinned_fs.put_back_no_clobber`, both names pinned to the shared
parent's descriptor; it restores only the regular-file inode captured at the
move and refuses an occupied pathname the same way. When that parent cannot be
opened, nothing is copied by name: the restore fails and the aside is kept as
`.crew-gc` litter for the user to recover.

What this deliberately does NOT do is preserve and restore a user's own file.
Doing that means reading and rewriting a path a checked-out repository controls,
which is how a snapshot read, a cross-session ownership registry, an ACL-preserving
restore write and a foreign-edit comparison all become necessary — and each of those
is a place to get it wrong on someone's project state. Refusing the path is the
invariant that removes all of them at once.

The cost is disclosed rather than hidden. For a session that does not take the
exclusion path below, it is a REDUCTION in what Crew applies, never a widening of what
the session can do:

- A project that already has its own `settings.local.json` gets no seed file.
  The file is left exactly as it is.
- An inherited `bypassPermissions` in such a file is **not** stripped: stripping
  would require rewriting the user's file, which is exactly the machinery this rule
  removes. Such a file is left out of the session instead (see
  below): whatever starting mode the adapter picks from it is read back and pinned.

#### A project-owned settings file

The project's file is left out of the session instead of being rewritten.
`_exclude_foreign_local_settings` takes that path, and `_claude_session_meta`
puts it on the wire for `session/new` and `session/load`:

| `_meta.claudeCode.options` key | Value |
|---|---|
| `settingSources` | `["user"]` (no `project`, no `local`) |
| `settings` | Crew's seed payload, inline (the flag tier) |
| `allowDangerouslySkipPermissions` | `false` |

The claude CLI then loads neither project tier: not the project's local file, and not
a checked-in `.claude/settings.json`. No `permissions.allow` a repository carries can
pre-approve a tool, so every call still reaches Crew's gate. Crew's deny and ask
rules, and its model allowlist when the seed carries one, ride the inline settings.
That makes the permission surface governed (`_permission_surface_governed`), so the
session gets the full `mcpServers` array: `send_message`, `cron_add`, `spawn_run` and
the spec's servers. A cron job on such a project delivers its result. The cost is that
project-scope config does not load on this path either: its `settings.json` env and
plugins, and its `CLAUDE.md` memory files, which the SDK loads only with the
`project` source; Crew's steering load carries those memory files instead (below), and
the runtime warning says both. Crew's steering load also keeps its `AGENTS.md` copy on
this path even when the project's `CLAUDE.md` imports that file. `_claude_session_meta`
records, as it builds each envelope,
whether it carried `settingSources` (`_claude_project_memory_loaded`, cleared before
the next envelope and at `_reset_state`); `ClaudeAcpClient.loads_project_memory`
answers True only for an envelope that carried none, and `AcpProvider` passes that to
context assembly, which then leaves out an `AGENTS.md` the project's `CLAUDE.md`
links to or directly imports, from the steering load and from a member's essential
snapshot alike
([memory-skills-hooks](memory-skills-hooks.md), the steering-resources paragraph).
`_claude_user_memory_loaded` records which files of `~/.claude/rules` that are also in
`~/.kiro/steering` this session loads whole: the ones
`claude_start_memory.user_memory_at_start` read just before the start, when the envelope leaves the `user` source in, which every envelope does today.
`user_memory_loaded` passes them on, and context assembly leaves out each steering file
that is one of them and has not changed since.

What the project tiers REFUSE is carried, not dropped. Leaving a tier out must drop its
allows, never its restrictions, so `_project_settings_restrictions` reads the
`permissions.deny` and `permissions.ask` rules of both project files
(`settings.local.json` and a checked-in `settings.json`) and they ride the inline
settings beside Crew's own. An `ask` rule matters as much as a deny: it forces a
prompt, and so a trip through Crew's gate, even where a user-tier allow or
`acceptEdits` would pre-approve the call. The read is bounded, never through
a link, and never followed by a write. It does not reopen the race the design avoids: a
file that changes after the read can only have gained a rule Crew did not carry, and
its allows never load either way. That startup window is closed too:
`_verify_claude_project_denies_unchanged` re-reads both files after `session/new` (or
`session/load`) and before the first prompt, and stops the harness when either holds a
deny or ask rule the envelope did not ship, or cannot be examined. When
`settings.local.json` is another open Crew session's seed, as Crew wrote it or as Claude
Code saved it again (`_holds_crew_seed_claude_code_resaved`), only a deny rule it gained
counts (read before a worker's filter), less one a crewmate worker left out of its
envelope as that session's (`_claude_seed_denies_left_out`, recorded with the envelope;
the worker's own limits ride in its payload; they stay left out when Claude Code has
saved that seed again since): that session writes its seed again with
asks of its own (a credential path that appeared since), which are not a rule the
project gained. A rule added after that
is the stated residual: the session's inline settings are fixed at creation, and the
next session reads the files again. A file whose bytes cannot be examined (a link, a
non-regular or oversized file, a read error, JSON nested past the parser's depth)
withholds the array, because taking the exclusion then could drop a refusal. Content
claude itself could take no deny rules from (not JSON, a `permissions` or `deny` of the
wrong type) contributes none, since nothing is dropped that the CLI would have
enforced.

Project `hooks` and `sandbox` settings restrict a session too, but they cannot be
carried inline: a `PreToolUse` hook can also answer `allow`, and `sandbox` carries
`autoAllowBashIfSandboxed`, so either would reopen a pre-approval channel. A project
file that sets either therefore refuses the exclusion
(`_CLAUDE_PROJECT_UNCARRIED_GUARD_KEYS`): its tiers keep loading and the array stays
withheld, as before this path existed. The startup re-read treats a file that gained
either key the same way, and stops the harness. One case does not refuse: when
`settings.local.json` is another open Crew session's seed, a `settings.json` that sets
either key (or cannot be examined) is left to the folder's settings hold below
(`_claude_project_tier_by_hold`), exactly as for the first session in that folder. The
session keeps Crew's tools, sends `settingSources: ["user"]` with that file's deny and ask
rules inline while the owner has not said yes, and `["user", "project"]` once the yes
covers its bytes. The `local` tier stays out either way, so a repository root's
`settings.local.json` that is not held has its rules carried inline too
(`project_settings_hold(..., tiers_out=("local",))`), and Crew carries `CLAUDE.local.md`.
The envelope refuses this path when its hold was read for the plain exclusion (a re-seed in
between set the flag), and records the hold it was built under (`_claude_shipped_hold`):
the startup re-read checks that file against that record, read as the hold read it
(`held_project_file_gained`), never against the live flag.

Inside Crew's Linux sandbox launcher the envelope's flag-tier `settings` also carry
`sandbox: {"enabled": false}`. Claude Code's own Bash sandbox runs each command under
bubblewrap, which needs the mount calls the launcher's seccomp filter refuses, so with it
on every Bash call fails before its command starts; off, commands run inside Crew's
sandbox with its masks and seals, as codex does there. The flag tier outranks the user and
project files and only a managed file outranks it. The key is left out when a settings
file the session's `claude` reads (the user file in the child's own `CLAUDE_CONFIG_DIR`,
both project files, the managed file and its drop-ins) sets
`sandbox.allowUnsandboxedCommands: false`, and that read fails closed: a file whose bytes
cannot be examined (as above, or neither UTF-8 nor UTF-16LE) counts as setting it, and
only a missing file or text that is not JSON even with comments decides nothing. It is
read at spawn (`ClaudeLaunch.apply_spawn_env`; on the shared runtime
`ClaudeHarness.adopt_session_spec`, from the runtime's wrap record), so a setting added
later, a live session included, applies from the next launch. A project file that sets
`sandbox` still refuses the exclusion (above). Nothing changes when Crew's wrap is off or
did not apply, or on macOS and Windows.

Two smaller residuals. The adapter's own `SettingsManager` still reads
`availableModels` from every tier for its model picker, so a project file can shape
the picker even though the CLI loads Crew's inline allowlist; this is cosmetic for
permissions. For the same reason a project file that defines `availableModels` still
counts as another source when the seed decides whether to write Crew's own list: the
adapter merges it, so Crew's list still has a list to counter, though the CLI does
not load the project tier. That session then carries the family-alias cap, as any
session does when another source defines a list. An operator's `dontAsk` is kept
(below): it refuses every call that is not pre-approved, so it runs nothing `default`
would not.

What still loads is the `user` tier. A session whose file Crew authored loads
`user`, `project` and `local`, so this path is narrower than the normal one. The user
tier is the inherited-config gap below.

The project file is never read for its allows, only for its deny rules, because it can
change between a read and `session/new`. It is read for its mode once, only to keep
Crew's inline settings from outranking it: a session that asked for no mode carries
Crew's `defaultMode: default` inline unless the file names a mode that does not
escalate (`plan`, `dontAsk`, `default`), and the pin below reads back the mode the
session really started in either way. claude-agent-acp 0.113.0 leaves the inline
(flag-tier) settings out of its starting-mode read, so that inline `default` changes
nothing on it; the pin is what holds this path. One thing a file still decides: claude-agent-acp picks the
STARTING permission mode itself, from every settings file, whatever `settingSources`
says. In 0.84.0 its `SettingsManager` resolves all tiers, the project's
`settings.local.json` included (its `settings.js` module), and `newSession` passes the
result to the SDK as an explicit `permissionMode` (`dist/acp-agent.js`,
`initialPermissionMode`). So a project file's `defaultMode: plan` or `dontAsk` still
starts the session in that mode on this path, and the pin below keeps it. The mode is
read back rather than trusted. `_pin_claude_starting_mode` takes `modes.currentModeId` from the
`session/new` (or `session/load`) response, which is the mode the session really
started in. When that mode decides MCP calls without asking Crew
(`bypassPermissions` or `auto`) or is not reported, it sends `session/set_mode`
`default` and waits for it to succeed, before the first prompt. Every other mode
(`default`, `plan`, `acceptEdits`, and `dontAsk`, which refuses every call not
pre-approved) is kept as the session started it, so an operator's stricter posture is
never widened. A pin that fails stops the harness,
so a session never runs with Crew's tools under a mode that approves on its own.

By default the pin runs only on this path and on a Side Chat session (below). Any
other session whose file Crew authored is not pinned: a user `~/.claude` mode reaching
it is the inherited-config gap below ("Known gap: the user's global `~/.claude` is
inherited"), which this path does not widen. The exclusion is never taken below
`CLAUDE_ACP_SETTING_SOURCES_MIN_VERSION`, or when Crew requested a mode other than
`default`, `auto` or `bypassPermissions`, so neither case reaches the pin. A requested
`auto` (or `bypassPermissions`) does take it: this path cannot keep that mode, so the
pin moves the session to `default` like any other approving starting mode, and the
session keeps Crew's tools in the asking mode instead of losing them all. One case keeps
`auto`: when the file's bytes are the ones Crew's durable record names, it is another open
Crew session's seed (`_foreign_settings_is_crew_seed`; its agent's `disabledTools` differ,
say), and `session/set_mode` needs no file. `_claude_exclusion_keeps_auto` records it
as the session's envelope is built, so a later re-seed (a model switch, say) does not change it,
no notice is set, and after the pin the session is treated as one off this path: moved to
`auto` under the same ceiling, allowed to hold it, and given a row for each unasked call.
It keeps `auto` only when both file-ask builds succeeded and that envelope carries every
file ask of the session's own (`_own_claude_file_asks`); one that only repeats another
under the home's second spelling (`_claude_respelled_asks`) may be missing. This session
has no file that carries them, so when a build fails or rules are left out to fit the
command line (above), `auto` would approve an edit of a protected file with no rule
sending it to Crew: the session holds its pinned mode instead, and
`_CLAUDE_MODE_PINNED_ASKS_LEFT_OUT_NOTICE` says why in the chat. That session stays held,
with the same notice, after the other chat closes (`_claude_exclusion_asks_left_out`),
because its own request does not change. A chat alone in its folder still starts when a
rule build fails, as before.
A project's own file, or a seed anyone edited before that (Claude Code saving a choice in it
included), still holds `default`.
Every establishment path (`session/new`, a successful `session/load`, and the
`session/new` of a fresh conversation on the live adapter, below) calls the pin, and
after the startup model `_apply_claude_requested_mode`, which moves only a session that
requested `auto` (above) and, on this path, only that case: any other excluded session
keeps the mode the pin left it in, and its unasked calls get no `auto_approved` row. A settled report that puts it in
`auto` anyway, after its plan is approved with the adapter's "use auto mode" option, stops
its process before the reader takes another frame (`_claude_settled_report_needs_a_stop`,
above), so the session does not go on running classifier approvals that get no row.

With `KIROCREW_CC_PIN_INHERITED_MODE` on (`resolve_cc_pin_inherited_mode`; off by
default, because it moves sessions out of a mode the user chose or the adapter's own
default), the pin also runs on
every other claude session that carries Crew's MCP array, after `session/new` and after
`session/load`; a session without that array is left as it started. Which session
carries it is read from the array its start sent (`_mcp_mount_servers`), not projected
again, so the pin reads no spec or settings file on the event loop. A session that
requested no mode has a seed that names `defaultMode: default` unless another settings
file picks the mode (above), so a new one starts in `default` or in the mode the user's
own settings name (a `~/.claude` `defaultMode: auto`, for example). A
loaded one starts in the mode its transcript was left in, whatever was requested. The
same read-back moves `auto`, `bypassPermissions` or an unreported mode to `default` and
keeps every other mode, except that a reported mode that is the one Crew requested (the
`auto` opt-in) is kept as well; a requested-`auto` session the pin does move to
`default` is then moved to `auto` by `_apply_claude_requested_mode`, which reads the
mode `_track_claude_starting_mode` recorded from the pin's return value rather than the
response. A pin that fails stops the session there too. The deny
re-read runs only on this path. A session the setting brings in keeps the mode it
started in on an adapter below `CLAUDE_ACP_SETTING_SOURCES_MIN_VERSION`, or on one that
reports no version, rather than being stopped, because the pin has not been checked on
an adapter older than 0.84.0.

The adapter behaviour the pin rests on is captured, not assumed:
`test/fixtures/claude_mode_pin/` holds live claude-agent-acp 0.84.0 frames driven with
this path's envelope. A project `defaultMode: plan` started the session in `plan`, and
`session/load` reported the mode back. A project `defaultMode: auto` was filtered by the
adapter and the session started in `default`, so a project file cannot start this path
in `auto` or `bypassPermissions`. `session/set_mode` `default` from `auto` answered `{}`.
The pin tests replay those answers.

The array stays withheld when the session asked for a permission mode other than
`default`, `auto` or `bypassPermissions`, since the pin sets only `default` (a request
for `default` itself is what the pin sets, so it keeps the array; a request for
`auto` or `bypassPermissions` is one the pin moves to `default`, so it keeps the array
and runs in `default`, or in `auto` beside another Crew session's seed), when a project file's deny rules cannot be read
(above), when the adapter is below the `settingSources` floor or reports no version,
and when the path is a link (below). The floor is decided before the array exists: the
claude adapter's launch reads the installed version (`_claude_adapter_installed_version`)
before the settings writer runs and before the array is warmed off the loop, so nothing
re-resolves the array after the handshake. A re-seed after the handshake uses the
reported version. A handshake that reports a version below the floor on a session that
took the exclusion stops that session (`_pin_claude_starting_mode`); the shared
handshake gains no step.

Each of those refusals records, beside its log line, why the session runs without
Crew's tools and the one thing to do (`_claude_tools_withheld_reason`): upgrade
claude-agent-acp with the tested-version notice's own command, choose another permission
mode than the one it names, remove the file's `hooks` or `sandbox` settings, replace a
link with a regular file, or work in another folder.
`settings_withheld_reason` (client and provider, off the loop) answers `""` exactly when
`settings_withheld_cause` does; another open session's seed and a decline that recorded
nothing get one clause per cause, defined once beside `SETTINGS_WITHHELD_BY_*`. It
returns the WHY alone, a fact a model may read; `with_fix=True` appends the remedy, and
only the chat's seed-declined notice (`_notice_seed_declined`) asks for it, because a
parent model told to strip a project's hooks could act on it. A sub-agent run records the
clause as `SubagentInfo.crew_tools_withheld`, says it in its own prompt and on its result
(subagent spec, "Claims, not proof"), and logs nothing more: the refusal's own warning is
the one line per session. Pinned by `test/test_settings_withheld_reason.py`.

**A session whose permission surface Crew does not govern gets no `mcpServers`
array at all.** The array is the only channel Crew has onto the session's MCP
surface, so delivering it there would hand `spawn_run`, `cron_add`, `send_message`
and every configured server into a permission surface Crew does not control — a
`permissions.allow` entry in the project's own file pre-approves the tool, no
`session/request_permission` is ever sent, and Crew sees the `tool_call`
notification too late to withhold it. So `ClaudeCodeMirror.session_params` fails
closed on that precondition rather than taking it on trust from its caller.

A **symlink** at either component (the file or the `.claude` directory), or a
sensitive resolved target, is REFUSED rather than followed. Since Crew never rewrites
an existing file, and reads one only for its deny rules without following a link, the
exposure is the *create*: a dangling link is
absent to `exists()` yet writing it materializes Crew's settings at the link's
target, and a symlinked `.claude` directory puts the whole write somewhere the
project does not own. A repository can ship
`.claude/settings.local.json -> ~/.aws/credentials`, so this is attacker-influenced
input. Refusing costs that session the seed, which the caller logs as a warning
naming what is lost.

The launch tail (`acp.launch.launch`) also merges `extra_env` into the child
environment, which is how a
caller-supplied `CLAUDE_CONFIG_DIR` reaches the adapter
(`test_spawn_forwards_claude_config_dir_from_extra_env`). The gateway contract is
to forward inherited `ANTHROPIC_*` and `CLAUDE_CODE_*` variables to the harness
child, so the spawn scrub list must not grow to cover either namespace. The public
core does not set `CLAUDE_CONFIG_DIR` itself: an isolated CC config root (seeding a
Crew-owned directory from the user's `~/.claude`, keeping credentials and models
while stripping inherited `permissions` that would pre-approve past Crew's gate)
is **not implemented here** — see the known gap below.

#### A folder's own settings files wait for the owner's yes

Claude Code loads `<work dir>/.claude/settings.json` (source `project`) and
`settings.local.json` (source `local`) unprompted, and a cloned repository controls
both: `hooks` there run as commands at `SessionStart` with no prompt, and `env` and
helper commands (`apiKeyHelper`, `awsAuthRefresh`, `statusLine`, ...) apply too.
Claude Code itself does not use a folder's `permissions.allow` or
`additionalDirectories` in an SDK session until the folder is trusted
([permissions](https://code.claude.com/docs/en/permissions.md), "What runs before you
trust a folder"), and Crew never trusts it. So a file that sets a key that runs
something loads only after the owner's `on` for that folder's Claude tier, kept in the
record a KAS folder agent's own hooks use (`project_hooks_consent`). Inert keys
(`claude_project_settings_gate._INERT_KEYS`: `$schema`, `model`, `outputStyle` and the
like, and `permissions` apart from `defaultMode`) need no yes, so a file with only
those loads as before; any other key, an unknown one included, is held. A few keys only
restrict at one value (`disableAllHooks: true`, `disableSkillShellExecution: true`,
`autoMemoryEnabled: false`, `permissions.blockReadsOutsideWorkingDirectories` /
`denyInsteadOfPrompting: true`) and are held at any other, since a project value
outranks the user's. A `settings.local.json` whose folder is outside any git repository,
or whose `.claude` is a link (a Windows junction included), is applied by Claude Code without trust, so its `allow` and
`additionalDirectories` are held there too (`local_rules_apply_untrusted`). The yes is
bound to the sha256 of the held keys with their values, as canonical JSON keyed by
each key's path (a literal top-level `permissions.defaultMode` and the nested one differ)
(`claude_project_settings_gate.granting_digest`, read by `claude_settings_consented`).
A change to one of those keys asks again; reformatting, `$schema` or a new deny or ask
rule does not. A file that does not parse is bound to its bytes. A regular file over the
settings reader's 1 MiB ceiling is held and approvable: it is read in 64 KiB chunks up to
`APPROVABLE_MAX_BYTES` (32 MiB), parsed only for its `deny` / `ask` rules, which ride
inline like any held file's, and its yes is bound to a sha256 of its bytes
(`oversized_digest`); any edit to it asks again. A file, or a `.claude` folder above
it, that resolves to a protected path (`links_to_sensitive`, on
`security.is_sensitive_canonical_path`) is never read, hashed or shown: its row names
only the reason (`SENSITIVE`). When a held file's `deny` / `ask` rules cannot be read
safely (`SENSITIVE`, past the size bound, a regular file that cannot be read, JSON nested past
the parser's depth), the tier stays out and the session still starts: nothing in the file
grants, and the notice row adds that its deny and ask rules do not apply in this session
(`ProjectSettingsHold.restrictions_unread`). A file this user cannot open at all, a
directory or another non-regular file, a path whose existence probe fails (a link
through a folder this user cannot enter) and a link loop are not held at all: Claude
Code, as the same user, reads none of them, so they neither grant nor restrict. `kirocrew project-settings allow` exits 1 naming a file no yes can cover. An `on` saved
before the digests were recorded covers none of these files; kiro-cli's folder trust
never counts.

`claude_project_settings_gate.project_settings_hold` decides it off the loop, in
`_prepare_claude_held_asks`, after the seed: a file is held when it sets a key outside the inert set (so a key
Claude Code adds later is held, not trusted) and the folder's `on` does not cover its bytes, or when it exists but cannot
be read. Crew's own seed (authored or a validated sibling's) is never held, and a
session already on the exclusion path has nothing left to hold, except one that left
`settings.json` to this hold beside a sibling's seed (above), which counts that seed as
Crew's. Files are read as
Claude Code reads them, through a linked file or `.claude` directory. When the work
dir sits below a repository root (a `.git` entry above it), the root's
`settings.local.json` is checked too, against the root's own `on`: Claude Code reads
that file from the root for a sub-folder launch, but reads `settings.json` from the
work dir alone, with no parent fallback (anthropics/claude-code#79111). A work dir with
its own `.git` looks no higher, and the home folder is never a project (its `.claude`
is the user tier), as the work dir or as a root.

A yes for one checkout of a repository also covers another checkout of it, for each
settings file, so a run worktree (subagent
`isolate: "worktree"`, task runner, crewmate, code channel), which is a new folder each
time and cannot be approved first, starts with the project tier the owner approved.
`project_hooks_consent._same_repo_claude_keys` accepts another folder's `on` when it holds
the same digest for that name, sits at the same path inside its checkout, and both name
the same git common dir (`agent_sdk.linked_worktree.checkout_of`), so bare
repositories side by side or `--separate-git-dir` stores in one folder stay apart. A `.git` file
counts only when git's back-link holds: it names `<common>/worktrees/<name>`, whose
`commondir` is `<common>` and whose `gitdir` points at this folder's own `.git` path (a
`.git` symlink to another worktree's `.git` does not pass). Each of the three pointer
files is opened only when it is a regular file, not a symlink, and read up to 4 KiB. A hand-made `.git` file, the
same bytes in another repository, a non-git folder and an edit all still ask. A folder
whose own record is `off` never takes a carried yes, nor does one turned off and since
turned on only for KAS hooks: it is listed under the top-level `claude_project_off`
(`[folder]`, ignored and kept by an older Crew) until its own Claude `on` covers every
Claude settings file it holds; a folder whose `off` was saved before that list existed
is added to it on such a KAS-only `on`. An `off` (the card or `kirocrew
project-settings hold`) also pops, from every other checkout of the same repository, the
Claude digest equal to this folder's current one for that name, so Off covers every
checkout On covered; the turned-on row and the CLI hold line say so.
The opencode / MiMo Code project-config yes (`harness_project_consented`) carries the
same way, through the same `checkout_of`, per backend
(`_same_repo_harness_keys`): an opencode repo with a plugin dir no longer refuses its
run worktrees. Its record has no per-folder `off`, so a folder turned off for a backend
is listed under the top-level `harness_project_off` (`{folder: [backend]}`, ignored and
kept by an older Crew) and takes no carried yes until its own; `kirocrew
project-settings hold` lists every backend, even one with no config there now, so
config that comes back later stays held. The Claude Turn on row says the yes covers
other worktrees of the repository with the same files. That list never drops a
live folder's entry and never refuses an `off`: at the folder cap it first frees the
entries of folders that no longer exist, and if it is still full the `off` still
revokes the yes but leaves that folder unlisted (logged).

`_claude_session_meta` then sends `settingSources` without the held tiers
(`["user", "local"]` or `["user", "project"]`), carries the held files'
`permissions.deny` and `ask` rules in `settings`, with any of the switches above set
to its restricting value (`ProjectSettingsHold.switches`, the large-file path too) and
its `disabledMcpjsonServers` names, and, when the `local` tier is out for
the root's file, carries Crew's own seed there too. The user tier always loads, and a
folder with no such file, or one the owner approved, sends the envelope it sent before.
A Claude request Crew sends without that envelope (the model-entitlement probe of the
shared runtime or of a throwaway client) gets the same `settingSources` from the folder's
hold on the transport, with the held files' deny and ask rules, switches and turned-off
servers inline (`claude_project_settings_gate.carry_held_rules`, the one merge the chat
envelope uses too), or is refused on an adapter below the floor
(`acp.claude_aux_settings.aux_claude_settings`, run inside `hold_session_params`'s
Claude arm, so the Kiro construction path gains no step, H13); a
request that already names `settingSources` is left as it is. When the held file is a seed
Claude Code saved again (`client_claude_session._holds_crew_seed_claude_code_resaved`)
and the adapter reports a release below 0.114.0, which puts settings on the command line,
settings past one spawn's argument limit go without that seed's copy of Crew's
write-protected asks, then, if still past the budget, its credential-path asks, the
repeats of each before the set, with the chat session's one warning naming the last set
dropped
(`claude_aux_settings._without_resaved_seed_asks`, through the chat path's own
`client_claude_file_asks._fit_inline_own_file_asks`), so Crew's own rules no longer take the
request to `E2BIG`. A seed the hold could not read safely (`restrictions_unread`, or one
that links to a sensitive path) is not read again for that check, so nothing is dropped.
An ask another held file carries stays; on 0.114.0 and newer, or from
a caller with no handshake version, every rule rides as before.
Only a session that holds a file needs the session options for it, so an adapter below
`CLAUDE_ACP_SETTING_SOURCES_MIN_VERSION` refuses only that session
(`_claude_session_needs_options`); a folder with no such file, or an approved one, starts
on any adapter as before. When the hold is the one need (beside held project servers),
the refusal is `ClaudeHeldProjectSettingsUnroutable` (`agent_sdk.held_project_refusal`):
its text names both ways out, turning the files on or upgrading the adapter, and a
dashboard chat answers it with the folder's Turn on row
(`claude_project_settings_notice.offer_settings_for_refused_start`), after which the next
message starts the session as before. When the folder's row offers no Turn on (it cannot
show a file, or lists too many rows), the refusal points at what that row says to do
(`with_row_without_turn_on`): the row names its own folder's step, which may be the
repository root's, or the change a file no yes can cover needs.
`_claude_project_memory_loaded` is true only while the `project` source loads; a
shared-runtime chat's provider reads it from that session's harness state
(`project_memory_source`), so its `CLAUDE.md` is carried once either way.

Leaving the `project` source out also drops what Claude Code loads through it: the
project's `CLAUDE.md`, `.claude/CLAUDE.md` and `.claude/rules/*.md`, and its
`.claude/skills`, `.claude/commands` and `.claude/agents`. The memory files carry no
grant, so Crew's steering load carries `CLAUDE.md` and `.claude/CLAUDE.md` instead
(`context_assembly.agent_spec.crew_loads_claude_memory`, `_CLAUDE_MEMORY_RESOURCES`),
through the same admission gate as `AGENTS.md`, on every Claude session whose envelope
left the `project` source out. `CLAUDE.local.md` loads with the `local` source, so it
is carried only while that source is left out (`crew_loads_claude_local_memory`; not
on the exclusion path). A live session answers from its own record, taken as its
envelope was built (`LLMProvider.local_memory_held`, the claude client's
`_claude_local_memory_held`, forwarded on the shared runtime as `local_memory_state`),
so a Turn on saved during a chat does not drop the file from that chat's compaction or
its steering panel; with no record yet the folder's hold decides. A member or named-agent session, whose own steering arrives
another way, gets those files alone (`steering_resource_documents(claude_memory_only=True)`).
The same files in each folder above the work dir up to its
repository root ride too (`_parent_claude_memory`; none outside a repository, none above the root,
never at or above home; folder names are glob-escaped). A linked memory file is
followed wherever it leads, as Claude Code follows it (a dotfiles `CLAUDE.md`, a
monorepo sibling's), and read through the same size-bounded reader; only a target the
sensitive-path check refuses, or one that is not a markdown (`.md`) file, is skipped
(`_admitted_documents(linked_anywhere=...)`).
Their `@` imports ride too, found by the steering list's import scan
(`steering_plan.claude_imports_inside`: fenced blocks and code spans skipped, five hops),
only from a memory file the gate admits, and only a markdown file inside the work dir,
named by its absolute path so the same gate re-checks the file it reads
(`_claude_memory_imports`); a file the load already reads, such as `AGENTS.md`, is read
once, except that a member whose snapshot holds `AGENTS.md` gets a second copy when
`CLAUDE.md` imports it. An import that leaves the work dir (a repository root
`CLAUDE.md`'s for a sub-folder chat), a non-markdown import and `.claude/rules` are not
carried. Skills, commands and sub-agents stay off until the owner's yes: Claude Code
loads them only through the `project` source (an `--add-dir` directory's too), and
their front matter can itself pre-approve tools (`allowed-tools`) or set hooks.

A new dashboard session shows one row per folder
(`dashboard.claude_project_settings_notice`), listing the keys' values and then the
hook commands, with the KAS row's Turn on link; the choice applies from the next
session, and the row says it covers that folder only and that Turn off undoes it. A row
that offers no Turn on (`claude_project_settings_text(turn_on=False)`) names neither
Show commands nor Turn on. Every `kirocrew project-settings` command the row or the CLI
prints carries its folder through `shell_quoting.shell_quoted`, so a pasted folder with a
space or `;` stays one argument; in the row each such command stands on its own line,
and the row lists those lines in `meta.notice_commands`
(`claude_project_settings_notice.crew_command_lines`): the card draws only a listed
line as code (`NoticeCard.withCommandLines`), never one the row's other text carries.
The row names each held key in plain words
(`dashboard.claude_settings_words.KEY_WORDS`); a key with no entry is named
`the setting <name>`, with the name escaped as the CLI's `status` shows it
(`project_settings_cli._shown`), so a repository's key cannot add a line to the row, lists an `env` value as its `NAME=value` pairs, and
labels Claude Code's own hook events (`SessionStart` and the rest) in
`_PROJECT_HOOK_WHEN`. A refused Turn on on a Claude card is headed "Couldn't change
Claude Code settings" (`save_failed_claude`). Every wording of the old-adapter refusal
(`held_project_refusal.ClaudeHeldProjectSettingsUnroutable`) opens with the fix that
needs no yes, updating the adapter (`_update_step`, the command in backticks), and offers
the folder's settings second, "if you trust this folder's settings"; its sentence names
no adapter version (the gateway log has it). When the list is longer than the row shows (`_PROJECT_HOOK_ROWS`), the row says
how many more there are and offers no Turn on: it names `kirocrew project-settings
status <folder>`, which lists every value and command, and `allow <folder>`. The row carries `project_hooks_tier: "claude"`, and its card reads back
`GET /api/project-hooks/consent?tier=claude&files=<names>`, whose `enabled` is false
while one of the files the row listed (`files`, the names of its
`project_hooks_claude_prints`) is held for that folder; with no `files` it is false
while any file of that folder is held. A repository root's row drawn for a sub-folder
session lists only the root's `settings.local.json`, so the root's own
`settings.json` does not turn that card off. The KAS hooks row reads the default `tier=kas`, which answers for
the folder agent's own hooks alone, so a folder with KAS hooks on and a held Claude
file shows each card its own state. Each card's Turn on sends its tier with the PUT
(`{"tier": "claude"}` or `"kas"`; a PUT with no tier records `kas` only, and any
other value is 400; `kirocrew project-settings allow` records the Claude tier only, and
`hold` turns every tier off), and `set_choice` records only that tier's
fingerprints: a Claude yes leaves the KAS choice as it found it (a placeholder
fingerprint: `_KAS_UNSET` reads as no Crew choice, so kiro-cli's trust still decides;
`_KAS_OFF` keeps an earlier off), a KAS yes covers no Claude file, and an off turns
both off. The opencode / MiMo project-config tier (`tier: "harness"`, one `backend` per
card) is its own record: a Claude or KAS choice never moves it, and the reverse.
`kirocrew project-settings allow` covers the Claude settings files `status` lists and
leaves the KAS hooks and the opencode / MiMo config as they were; `hold` turns all three
off; `status` and a refused
`allow` name the folder whose yes covers each file (a repository root's own
`settings.local.json` needs the root's). The Claude row carries
`project_hooks_claude_prints`, each held file's digest taken in the same read as the
rows it lists (`HeldFile.digest`); its Turn on sends them back as `prints`, a Claude
turn-on without them is 400, `set_choice` refuses one whose files differ now, or an
empty `prints` on a folder that holds a file (`ChoiceStale`, 409
`project_hooks_consent_stale`), and the yes covers only the files
the row listed. Every hook entry gets a row: a plain `command` hook (only `type:
"command"`, `command` and `timeout`) shows its command, and any other entry (an `http`
hook, one with any other field beside its `command`, or another shape) is shown as its
JSON. The digests are part of the row's once-per-chat mark,
so a changed file shows a new row. A folder whose held file the row cannot show
(`UNREADABLE`, `TOO_LARGE`, `SENSITIVE`) gets a row with no Turn on, which names each
such file (`cannot_show_text`) and never lists its marker as a setting. An `UNREADABLE`
file's row names `kirocrew project-settings allow <folder>` (the folder the file belongs
to), as a row with too many rows does; a `TOO_LARGE` or `SENSITIVE` file gets no digest,
so no yes covers it and its row names the one change it needs: the file is over the
bound, so make it smaller, or it links to a protected file, so replace the link with a
real file. The CLI is
a second writer process, so every load-modify-write of the record holds `_store_lock`,
an advisory lock on the record itself (`platform_compat.file_lock`, past the data on
Windows) inside the thread lock; a missing record is created empty under that lock,
and a zero-byte record reads as no choice. A session that took the exclusion path for the
user's own `settings.local.json` gets no row and no run notice: its `settingSources` is
`["user"]`, so a yes would load nothing. The turn reads that through the provider
(`LLMProvider.project_settings_excluded`, from the client's
`project_settings_excluded_cause`, or the shared runtime's harness state;
`claude_project_settings_gate.session_excludes_project_settings`). Held rules and
switches are deduplicated with ordered dicts, so a long rule list stays linear; the row
is built off the loop and its sentence names at most `_KEYS_NAMED` keys, counting the
rest; each key and event name is cut like a command (`_cut_hook_command`). When a held file leaves its tier out, the deny / ask rules and switches of the
other files in that tier it took out (a work dir's own `settings.local.json` under a
held root one) ride inline too; their approved grants wait for the other file's yes.
`kirocrew project-settings` prints a path, key, value or command that holds a control
or invisible character with every non-ASCII character escaped (`_shown`), so nothing
in it is hidden or cut.

Runs outside the dashboard name the folder too. `spec_hooks._observer_turn_spec_hooks`
puts one `claude.projectSettings[<folder>]` key per held folder in `TurnSpecHooks.lost`
(`held_settings_keys`), and `spec_keys_notice` words it first
(`held_settings_notice`): a cron result and a task step's notification lead with it, a
channel thread shows it once per new session (`TurnDriver._notice_held_settings`, never
in the reply the turn returns), and a sub-agent run counts it in its spec-keys log line.
Known gap: a `kirocrew chat` CLI session on Claude prints no held-settings notice yet
(Claude fires no Crew spec hooks, so the CLI notice path is not reached);
`kirocrew project-settings status <folder>` shows what is held. A gateway with no dashboard turns a folder on with
`kirocrew project-settings allow <folder>` (`project_settings_cli`; `hold` and
`status` too), which calls `set_choice` and is refused from inside an agent session
(`cloud.aws._in_agent_session`); inside the sandbox the record is read-only anyway.

shortcut: the bytes are read here and again by Claude Code at `session/new`; a local
process that rewrites the file in between is not caught.

### Native subagents (the Agent tool)

Claude Code runs a subagent for its Agent (Task) tool inside the session's own
process. `AcpClient` declares `clientCapabilities.subagents` on this backend
(`client_native_children.CLAUDE_CLIENT_CAPABILITIES`), so claude-agent-acp
(measured on 0.94.0, 0.107.0, 0.113.0 and 0.115.0) sends the child form. From 0.113.0 the turn
that starts a child does not wait for it: Claude Code starts the child in the
background, the prompt's answer comes first, and the child's frames and its end
arrive after, read as an agent-started turn
(`test/fixtures/acp_frames/claude/worker-native-tool-limits-live.jsonl`).

- `subagent_update` on the parent session: the child's `sessionId`, a `title` and a
  `description` (below 0.99.1 the agent type and the task; from 0.99.1 the child's
  name or task and, when it differs, the agent type, read by the reported version
  against `CLAUDE_ACP_SUBAGENT_TITLE_IS_TASK_MIN_VERSION`; a title with no
  description is then the agent type, and the prompt fills the task), and a `state` (`running`,
  `requires_action`, or `idle` with a `stopReason`);
- `session_message` on the child session: the prompt the child was handed, whose
  `messageId` is the Agent call's `toolCallId`;
- the child's own `tool_call`, `tool_call_update` and `agent_message_chunk` frames
  under the child's sessionId, each stamped `_meta.claudeCode.parentToolUseId`.

`client_native_children` reads them in all three `AcpClient` readers. Each lifecycle
change yields the roster of this turn's children that have a task, as `EVENT_SUBAGENT_LIST` in
the kiro-cli shape, so the native Activity cards (`_native_subagent_sync`) draw one
card per child. `requires_action` keeps the card running with no tool line, because
nothing would clear that line when the child resumes. An idle child is completed,
failed with `cancelled`, or failed with its error. A
child's text becomes `EVENT_SUBAGENT_ACTIVITY` on its card and never the parent's
answer. A child's tool call yields its activity prefix and then renders as an
ordinary tool row, as a kiro-cli child's does on `AcpClient`, so its approval, hooks
and SEL record are unchanged. The child's other frames are dropped. A child call the
adapter left on the parent session is still attributed through the Agent call it
serves.

A child's text is redacted as a stream, as the parent's answer is at its sink:
`client_turn._redact_native_child_events` feeds each child's chunks through that
child's own `StreamRedactor` before the turn yields them, so a credential split
across two chunks is still caught. The tail a redactor holds back is flushed into
one more activity event just before the roster that reports the child done or
failed, so the card's text is whole when the card closes. A turn cut short gets no
such roster for a child that no longer runs, so its held tail goes on its card before
the card closes (`AcpClient.flush_native_child_text`). The client yields it just before
a Stop's `cancelled` completion and a compaction-failed one; the dashboard's release
flushes a turn that gets no completion (a cancelled task, a timeout, a provider error;
`native_cards._native_flush_cut_short`). A child that still runs
(`client_native_children.running_native_children`) keeps its tail held whatever ended
the turn, because it goes on past it with its card open. A child tool's title is redacted whole. The roster's display strings are cut to `NATIVE_CHILD_LABEL_CAP`
for storage and redacted whole by the cards, so the cut drops a token it would
split rather than leave part of a credential the card's redactor does not
recognize. `client_native_children` itself calls no redactor.

The child ids and the Agent-call links are bounded by `NATIVE_CHILD_ROSTER_CAP`,
each link by its length too (parity row H16). A child past the cap gets no card: its
text and side frames are dropped, and its tool calls render as ordinary rows, so the
provenance its approvals are judged by still fills. The next turn's start logs how
many ids or links were refused. Each such call, and each call on the parent session
stamped with an Agent call that has no link, still yields an activity event that names
it as a child's, with no title and nothing stored. A session directive is refused
from any call an activity event names, with or without a card (`_native_child_tc` on
the dashboard, as the messaging driver's own set), so no child can act on the
parent's chat. A call can be named a child's first on a `tool_call_update`: the
adapter emits a call eagerly, naming no parent, when Claude Code asks permission for
it before the spawning Agent call has streamed, and the streamed `tool_use` then
stamps the parent on an update or routes the update to the child's session. Both
transports mark the call on that update, ahead of the frame's own events, so a
result on the same frame finds the mark (`client_native_children._late_child_mark`,
`session_handle_claude_children._child_session_call_marks`). A call may be marked
again on each later update, which is harmless: every reader of the mark is
idempotent. A permission request the adapter sends before the parent is known
still reads as the parent's: nothing on that request names the child. The ids outlive
the turn, because a background child keeps running after the turn that started it;
a later turn that reads one of its frames lists it again. The parent is the boundary,
as for a kiro-cli child: a `spawn_continue` or `POST /api/spawn` resume naming a child
id is refused with `native_child_not_resumable` naming the parent, and session health
reports the children seen this turn as uncharged residency (`native_children`), never
charged. A child's permission request is answered like any
other request on the session. The cards do not change the approval gate: the
native-crew auto-approve rung (`hooks.auto_approve_subagent_tools` while a crew card
is open, `tool_approval.py`) skips the claude backend, because a claude request does
not name the session that sent it, and the rung cannot tell the parent's request
from a child's. The rung runs only on a backend in
`ACP_BACKENDS_PERMISSION_REQUESTS_NAME_CHILD`
(`SessionCapabilities.permission_requests_name_child`: kiro-cli and KAS); every
other backend, an unknown one included, skips it the same way. Every request takes
the gate it takes with no child running.
On the backends it does serve, the rung grants only a request the transport marks as
a child's (its own `sub_session_id`, or `native_child_call` with a tool-call id, on a
transport whose `child_calls_marked` is true), so the parent's own call takes the
gates below; and it fires PreToolUse first when no gate above has, so a BLOCKED holds.
Contract tests: `test_claude_native_subagent_cards.py`.

A Stop on a child's card (`DELETE /api/spawn/native:<child sessionId>`) stops that
child in the adapter (`dashboard/native_child_stop.py`): the slot's running turn's
client (`AcpClient.cancel_native_child`) sends `session/cancel` naming the child, only
on a backend in `ACP_BACKENDS_NATIVE_CHILD_CANCEL` (claude), only for a tracked child
whose `subagent_update` granted `capabilities.cancel` (a report naming no
`capabilities` keeps it; one without a `cancel` object, `null` included, withdraws it)
and that is still running or `requires_action`, and never for the session's own id.
The write is best effort and arms none of the turn's cancel state, so the parent's turn
goes on. The route answers `{"ok": true, "cancelled": true, "stopping": true}`; the
card stays open until the child reports `idle` with `cancelled`, drawn as stopped
because the child's tracker record was marked `stop_requested` before the send (a
`cancelled` end nobody pressed Stop for is still failed). The SEL record carries
`harness_cancel: true`. The parent's Stop and every recovery cancel name the parent
alone.

On the shared runtime the slot's client is an `AcpSessionProvider`: its
`cancel_native_child` and `native_child_requests` forward to the session handle
(`session_provider_native_children`), which asks the client's own gate
(`client_native_children.native_child_cancellable`) and sends the `session/cancel`
naming the child as a notification on the shared connection; the parent's turn and
every other session on the process go on.

Claude Code withdraws a stopped child's open permission and question requests
(`$/cancel_request`, which the turn reader skips), so the client records which child
each request belongs to (`client_native_children._note_native_child_request`, ids up
to `MAX_CHILD_REQUEST_ID_CHARS`; a longer one is logged and not kept) and the
route settles that child's waiting cards as the chat's Stop does (`_approval_stopped`,
audited `rejected_on_stop`, a question answered `cancel`). A permission is rejected for
that call alone (`rejected_once`), so the turn's next request, another child's
included, still reaches the person. The parent's own cards stay waiting.

Between turns the slot holds no client, so the route asks the chat's live session's
(`native_child_stop._session_client`): a background Agent's card is still open then.

Every other case keeps the card-only Stop (the card closes as `stopped`, the child runs
on): no live session, no grant, an ended child, a failed write, another harness, and a
Claude Code Workflow agent's card (`native:<task_id>:<agent>`), which has no session or
per-agent cancel (the parent's `session/cancel` stops every background Workflow).
Contract tests: `test_claude_native_child_stop.py`.

### A Crew-spawned subagent's card

claude-agent-acp announces each call with the tool's generic title ("Terminal", "Read
File") and sends its real `title` in a later `tool_call_update`. Because claude is in
`ACP_BACKENDS_TOOL_TITLE_REFINEMENT` (`SessionCapabilities.refines_tool_call_titles`),
a run Crew spawns fires one more `subagent_tool` frame, marked `is_update`, with the
refined title, redacted (`subagent_manager/card_tool_titles.py`), and the card renames
that call's row (subagent, *What the card does not show of a claude run*). Contract
tests: `test_claude_subagent_card_tool_titles.py`.

### The built-ins a sub-agent run leaves out

A run whose task goes out under `_SYSTEM_PREFIX` (subagent, *Constants*) is a focused
sub-agent: every run but one whose spawn named a registered agent, so an unnamed
`spawn_run`, a `spawn_sub_agents` child, a Bot's own worker and a member dispatch whose
name `is_registered_agent_name` rejects (`subagent_manager.turn_session.takes_focused_prefix`,
the one test the prompt and the session start both read). A workflow's `ctx.agent()` step
is not one: it runs on `workflows/agent_exec.py`. On claude such a session's envelope names
`Agent`, `Task`, `Workflow` and `AskUserQuestion` in `_meta.claudeCode.options.disallowedTools`
(`_CLAUDE_SUBAGENT_WITHHELD["focused"]`), which the adapter merges with its own list, so none
of those schemas rides the session's requests (5,494 B, 5,863 B and 4,639 B on Claude Code
2.1.357 with claude-agent-acp 0.115.0, the audit capture). The live capture
`test/fixtures/acp_frames/claude/focused-subagent-tools-live.jsonl` shows it on the wire: the
session's init list and its model requests lack all four, a control session without the list
offers them, and every other built-in is the same in both. The prefix forbids asking with
`AskUserQuestion`, and creating other agents unless the task asks for them, which Crew's own
`spawn_sub_agents` then does. The run's `[TOOL NAMES]` block says so
(`context_assembly.tool_names._CLAUDE_FOCUSED_HELPERS_LINE`), because the parent that wrote the
task has `Agent` and may name it there, and a run that finds no `Agent` does the helpers' work
itself. The question could reach no one anyway: a sub-agent's consumer never sets
`accepts_elicitation`, so the client answered each one `decline`
(`client_elicitation._handle_elicitation_request`). That holds for a run on a named agent
too, so its session leaves out `AskUserQuestion` (`_CLAUDE_SUBAGENT_WITHHELD["named"]`). It
keeps `Agent`, `Task` and `Workflow`, which its agent's own prompt may ask for. Every other
session keeps all four. The session key decides nothing here, because a
`subagent:<id>` key also carries dashboard chat turns: a workflow a sub-agent starts opens
its result in a `workflow-<run_id>` tab linked to `subagent:<id>` (`workflow_inject`),
whose turns run on that key and put a question to the person, as a cron run's or a
channel thread's tab does (`linked_session_key`). A zero-tool or Side Chat session mounts
none of them and gets no list.

A run that keeps `Agent` (a named agent's, a workflow step's) is told in its `[TOOL NAMES]`
block to pass `run_in_background: false` in every `Agent` call
(`context_assembly.tool_names._CLAUDE_RUN_HELPERS_LINE`). Claude Code starts a helper in the
background by default and says a notification brings its result, and claude-agent-acp 0.115.0
ends a turn at its result while a helper still runs, for a client in the `rfd` form of
sub-agent sessions, which Crew is (`endsTurnsWithLiveSubagents`). A run ends with its turn,
so without the line a named agent asked for two helpers could end on "Waiting for both" and
lose their work. `test/test_tool_names_every_harness.py` pins who reads each line.

The kind of run is a factory kwarg (`subagent_run`, `"focused"` or `"named"`, named so the
catch-all cannot swallow it), stamped on the session record at its cold start
(`subagent_manager.turn_session.subagent_run_kind`). Two kinds of start carry it: the
run's own, and the restart after a failed compaction, in which the same run goes on
(`session_compaction._restart_held`; a claude session is kept across a compaction and takes
no such restart). A continuation derives it again from the run it starts, whose agent a
queued follow-up takes from the run. A dashboard turn in such a tab never runs on a run's
session. The run holds its session's lease until its teardown, which resets the session
whether or not the run is kept (`run_lifecycle._teardown_run_session_impl`). A successor
that something else starts for the key serves whoever writes next, so it starts without a
kind: `allocation_identity` leaves it out, unlike `include_memory`. Those are the
successor of a hard Stop, of a tightened `agent.sandbox`, and of a reset with a message in
the queue. A claude sub-agent never starts on a shared
runtime (claude is not in `ACP_BACKENDS_SESSION_SHARING`, and a `subagent:` key is refused
a chat runtime as `origin_not_dashboard`), so no claude start on one carries it. The
list is one of the options the adapter rebuilds a session for when a `session/load`
changes it (`OPTION_REBUILDS_SESSION`), which matters only for a session the adapter still
holds open.

`ScheduleWakeup`, `ListAgents` and `SendMessage` stay mounted. `ListAgents` and
`SendMessage` reach other local Claude sessions as well as the session's own children. A
wakeup fires only while the run's process lives (its teardown ends it), and in that time
the client reads a turn Claude Code starts on its own
(`client_transport._ends_agent_started_turn`), so `ScheduleWakeup` stays until a test
shows that no run reads such a turn. Contract tests:
`test_claude_focused_subagent_builtins.py`.

### Claude Code's checklist (TodoWrite and the Task* tools)

claude-agent-acp reports Claude Code's TodoWrite or Task* list as a legacy ACP `plan`
update (Crew declares no `clientCapabilities.plan`): the whole list on every change,
`entries: []` once it is gone, and no tool row. Claude Code 2.1.325 offers no checklist
tool in the adapter's SDK mode unless `CLAUDE_CODE_ENABLE_TODO_TOOLS` is set, so
`harness.claude._apply_claude_env_defaults` (called by `ClaudeLaunch` and
`ClaudeHarness`'s `apply_spawn_env`) sets it to `1` (`CLAUDE_TODO_TOOLS_ENV`) on a
backend in `ACP_BACKENDS_PLAN_CHECKLIST` (claude) when the spawn environment does not
name it. A value already there (the gateway's environment, `agent.env`, `extra_env`),
an empty one included, is the operator's and is kept, and a Claude Code settings file's
`env` wins over it; the default stays out of `_meta.claudeCode.options.env`, which
would beat the operator's value.

`acp/plan_checklist.py` reads the update into the `EVENT_TODO_UPDATE` a kiro-cli
`todo_list` result becomes, so the task progress bar draws it: ids are positions, only
`completed` is done, the current task is the first unfinished entry, an `in_progress`
entry reads as its `activeForm`, the text is redacted and bounded, and `entries: []`
hides the bar. Only a frame of the client's own session is read: a child's TodoWrite
list is child traffic, one stamped with an Agent call is declined, and the session's
one Task* list moves the parent's bar for a subagent's task too.

The bar is read-only: the snapshot carries `read_only: true`, the bar has no toggle,
`PATCH /api/chat/slots/{slot}/todo` answers 409 `todo_read_only`, and a held tick is
dropped. `_checklist_resync` prepends no sync or recovery block (both name kiro-cli's
`todo_list`) when the provider's `SessionCapabilities.keeps_own_checklist` is true.
Frames: `test/fixtures/acp_frames/claude/plan-checklist.jsonl` and
`plan-checklist-tasks.jsonl`. Contract tests: `test/test_claude_plan_checklist.py` and
`test/test_todo_pill_resync.py`.

### Claude Code's thinking text

Claude Code's recent models default the thinking display to `omitted`, so a turn
streams no `agent_thought_chunk`. claude-agent-acp 0.107.0 reads
`CLAUDE_CODE_THINKING_DISPLAY` and `MAX_THINKING_TOKENS` from its process environment
at `session/new` (0.94.0 reads only the budget), so `_apply_claude_env_defaults`
sets `CLAUDE_CODE_THINKING_DISPLAY=summarized` (`CLAUDE_THINKING_DISPLAY_ENV`) on a
backend in `ACP_BACKENDS_SUMMARIZED_THINKING`, by the checklist default's rule. A
settings file's `env` never reaches the adapter. Summarized thinking bills the full
thinking tokens (<https://platform.claude.com/docs/en/build-with-claude/thinking>).

The default is withheld when a Claude Code settings file decides thinking
(`claude_settings_sources.a_source_decides_thinking`: `alwaysThinkingEnabled: false`,
`showThinkingSummaries` set, or an `env` naming `MAX_THINKING_TOKENS` or the display),
in the user file (the spawn environment's `CLAUDE_CONFIG_DIR`, else `~/.claude`), the
project's `.claude/settings.json` or `settings.local.json` (a link there is refused),
or the managed files: with no budget the adapter turns a display into
`--thinking=adaptive` and an explicit display, which Claude Code 2.1.325 obeys over
those settings. Each file is read alone, so a lower tier that decides thinking
withholds it too. A `MAX_THINKING_TOKENS` in the spawn environment keeps the default.
The files are read off the event loop. A native child's thinking stays off its card.
Contract tests: `test/test_claude_thinking_display.py`; the launch golden
(`test/fixtures/acp_launch_goldens.json`) pins both defaults.

### Claude Code's prompt-cache TTL

Claude Code requests a one-hour prompt cache for its main conversation only on a
subscription within plan usage, else five minutes, and takes `5m` or `1h` from
`CLAUDE_CODE_PROMPT_CACHE_TTL` above its `promptCacheTtl` setting
(<https://code.claude.com/docs/en/prompt-caching#choose-the-ttl-yourself>). A chat
left idle past five minutes would otherwise write its whole history again on the
next turn. So `_apply_claude_env_defaults` sets the variable to
`session.claude_prompt_cache_ttl` (default `1h`; `auto` sets nothing) on a launch
that serves a chat: a `dashboard:` key, or the shared runtime, which serves only
chats. Scheduled jobs, sub-agents, keyless launches (background workers, one-shot
app calls) and other keys keep Claude Code's choice. A warm-pool child is keyless
when it spawns, so a chat that claims one keeps Claude Code's tier until its next
spawn. The default is withheld when the environment already
names `CLAUDE_CODE_PROMPT_CACHE_TTL`, `FORCE_PROMPT_CACHING_5M` or
`ENABLE_PROMPT_CACHING_1H`, or a settings file sets `promptCacheTtl` or names one of
them in its `env` (`claude_settings_sources.a_source_decides_prompt_cache_ttl`, the
same files as the thinking default). A one-hour write costs 2x the input price, a
five-minute one 1.25x, a read 0.1x
(<https://platform.claude.com/docs/en/build-with-claude/prompt-caching#pricing>).
The decision, its cost table and the Bedrock caveat (the one-hour tier is offered
per model there; on a model without it the recorded 3600 s overstates the cache) are
[rfc-idle-compaction-before-cache-expiry.md](../../request-for-change/rfc-idle-compaction-before-cache-expiry.md)
section 5.2.1. The launch records the lifetime its environment named as
`prompt_cache_lifetime_secs`, which idle compaction reads
([session.md](session.md), *Idle compaction before cache expiry*). Contract tests:
`test/test_claude_prompt_cache_ttl.py`.

claude-agent-acp also arms an idle timer of its own that sends `/compact` on an idle
session by itself (its `IdleCompaction` class), whatever
`session.idle_compaction` says, as a turn no Crew prompt started. Every claude
session envelope therefore carries `idleCompaction: false` in its flag-tier
`settings` (`_CLAUDE_ADAPTER_IDLE_COMPACTION_KEY` in `acp/client_claude_session.py`),
which outranks every settings file: Crew's `session.idle_compaction` is the one idle
compaction a claude chat runs. Contract tests:
`test/test_claude_adapter_idle_compaction.py`.

### Claude's notices and mode changes

`AcpClient` declares `clientCapabilities.session.notices` on this backend
(`CLAUDE_CLIENT_CAPABILITIES`, membership `ACP_BACKENDS_HARNESS_NOTICES`), so
claude-agent-acp sends its advisories as ACP `notice` updates instead of reply text: a
hook's message, a model fallback, a client MCP server that failed or needs sign-in,
Auto mode falling back, a Fast mode change. With
the capability it also drops an `info` hook message and sends a hook-blocked turn's
result as no text.

`acp/harness_notices.py` reads a `notice` of the client's own session into a
`HarnessNotice`, redacted and bounded. Every `AcpClient` text reader reads it as the
line `> **Title:** description` (`transcript_block`), so a channel reply, a Crew
subagent's result, a cron run and `send_message` carry the advisory. The dashboard draws a
`notice` row instead (`dashboard/harness_notice_rows.py`: `⚠️` or `ℹ️`, then the
adapter's English, no catalog token, `meta.kind: "harness_advisory"`). It counts as
visible output (`_produced_visible_output`), so a turn a hook ended with only the
advisory is not an empty response, and the transcript scans (`is_turn_interrupted`,
`selectTurnInterrupted`) read the row as the turn's answer, offering no Resume. A notice read between prompts starts an agent-started turn
(`client_transport._starts_agent_turn`); one addressed to a native child is that
child's card text (`client_native_children._child_text`). A `session/load` whose
subagent history the adapter could not restore sends an `info` notice ("Some subagent
history is not available") during the load replay; the load's drain drops it, so Crew
shows no row for it.

The adapter reports each permission mode the session moves to (EnterPlanMode, an
approved plan, a config write, Auto's fallback, the clear-context restart) as a
`current_mode_update`. `harness_notices.mode_notice_event` turns a change into an
`EVENT_HARNESS_NOTICE`, drawn as `ℹ️ This session switched to <mode> mode.` with the
mode's advertised name, else its id, and localized through
`GATEWAY_NOTICE_HARNESS_MODE_CHANGED`. A report of the current mode makes no row, nor
does the starting mode (`_pin_claude_starting_mode`, and a requested `auto` that
`_apply_claude_requested_mode` applies, are drained before the first prompt). The notice
path changes and answers no mode, and claude has no mode tripwire. On a session that
requested `auto` the same reports are also followed: `_read_message` hands each one to
`_note_claude_mode_report` (above) before any reader sees it; a raw SDK task frame,
which `raw_sdk_tasks.take` keeps from every reader, carries no mode. A move back to
`default` that Crew sends (at the end of a start, in `ensure_ready`, before a live model
switch) is read while Crew waits for its answer, not by a turn, so it makes no row. The
advertised names are kept as they are stored, bounded: `MAX_SESSION_MODES` modes, ids
up to `MODE_ID_MAX`, names cut to `MODE_NAME_MAX`; a mode past them is counted and
logged, and a reported id past `MODE_ID_MAX` makes no row.

A row read while a reply segment is open waits until the last segment is flushed
(`_finish_harness_notices`). The crewmate chat draws no notice row
([2026-10-09](../../decisions/2026-10-09-crewmate-chat-draws-messages-only.md)), and a
mirror to Slack or another linked channel publishes reply rows only. A channel, Crew
subagent or cron reader gets no mode change. Frames:
`test/fixtures/acp_frames/claude/harness-notices.jsonl`; contract tests:
`test/test_claude_harness_notices.py`.

Crew does not read `usage_update._meta["_claude/rateLimit"]`: a `_meta` field is an X
capability ([harness-parity-gate](../../ci/harness-parity-gate.md)) needing a replayed
live capture, and the SDK scopes it to claude.ai subscription users.

### The adapter's session title

Crew ignores claude-agent-acp's `session_info_update.title`: Crew titles a chat itself
(`chat_title.py` `_maybe_auto_title`), before Claude does and in the UI language, leaves
some slots untitled on purpose, and Claude's fallback title is Crew's system prompt.

So Crew names each session it creates, and the adapter spends no model request on a
title. claude-agent-acp 0.115.0 titles an unnamed session from its whole first prompt
(`generate_session_title`: about 67 KB on a new chat, about 5 KB on a `_bg` one-liner)
and asks again at every prompt while that yields no title. The captured run (Claude Code
2.1.357, claude-agent-acp 0.115.0) made nine title requests, 124,018 bytes, with no name
from Crew, and none with one.

The name is also how Claude Code tells its sessions apart: `ListAgents` and
`claude --resume` list a session by it, and `SendMessage` addresses one by it. So it is
`Kiro Crew: <label>` (`acp/harness/claude.py` `session_title`), and the label is what
Crew already calls the session (`session_names.session_label`), redacted and at most 80
characters:

1. the stored title of the session's chat;
2. for a sub-agent, the `label` its caller gave it, else the start of its task, both read
   from the run's `state.json`;
3. the session key. A messaging channel's key is left out, because it can hold a phone
   number or an account id; the name is then `Kiro Crew` alone.

`acp/client_claude_session_name.py` gives the session that name:

- **At a `session/new`**, in the envelope: `_meta.claudeCode.options.title`, the Agent
  SDK's title for a new session. That covers a cold start, the new session a failed
  restore falls back to, a request re-issued after a model substitution, and a fresh
  conversation (`new_conversation`). `_prepare_claude_session_name` reads the label off
  the loop before the envelope is built. The start sends no request for the name and
  waits for none, and the first prompt right behind it finds the session named.
  `session/set_title` cannot do that: the adapter lists every project folder under
  `~/.claude/projects` before it passes the title on, so on a host with 2,000 of them a
  prompt sent right behind it still caused a title request.
- **A restored session** (`session/load`, `session/resume`) is sent no name, because its
  title can be one the operator gave it in Claude Code. **A fork** is sent none either:
  `session/fork` writes the fork a title of its own (`<title> (fork)`), and Claude Code
  generates none over it.
- **When Crew stores another title for the chat**, the running session is renamed with
  `session/set_title`, restored and forked ones included. The title store calls
  `session_names.title_stored` after each write that carries a title (`update_metadata`,
  `update_metadata_if`, and the slot save that writes the whole metadata line), so every
  surface that names a chat is covered. The call passes no title on: the session reads the
  stored one itself, one read at a time (`_rename_to_stored`), so two titles written at
  once, or a write that stored nothing, still leave it the name on disk. The start's last
  step (`_pin_starting_mode`) reads it again, for a title stored while the session was
  starting, and so does the chat that claims a pooled process (`rekey`). An equal name is
  not sent twice.
- **Nothing waits for a rename.** It is sent in the background, and whichever reader meets
  its answer takes it and reads on (`_take_claude_title_answer`). A refusal or a failed
  write is logged at DEBUG and the session keeps the name it had. Crew then no longer
  holds the new name as given (`_not_renamed`), so the next save of the title sends it
  again.
- Only a member of `ACP_BACKENDS_CREW_NAMES_SESSION` whose handshake advertises
  `sessionCapabilities.title` (`advertises_session_title`) is sent a name. An adapter that
  does not is sent nothing and titles its sessions as before. The shared
  `client_start.py` reads and sends nothing of it.

On the shared host, `ClaudeHarness.session_request` reads the capability,
`prepare_session` learns from the runtime whether the session is restored, and the
session's own state builds the same envelope. A rename goes out on the shared connection
(`ClaudeSharedSession._claude_send_session_title`). `take_session_frame` takes the
adapter's echo of the name that was sent (`is_session_title_echo`), which between two
turns would count as a frame lost on its way to a session.

A chat renamed while no session of it runs keeps the restored session's older name until
its next title. Pinned by `test/test_claude_session_set_title.py` and
`test/test_session_names.py`.

### A compaction's summary

Crew declares `session.compaction`, so claude-agent-acp reports each compaction as a
native `compaction_update` lifecycle (acp-client, *Native adapter compaction
lifecycle*), with the summary Claude Code kept streamed as `compaction_summary_chunk`
updates or carried as the first `completed` update's `summary`. On a backend in
`ACP_BACKENDS_COMPACTION_SUMMARY` (claude), `acp/compaction_summary.py` keeps the
chunks of each compaction in flight (`CompactionSummaries`, bounded by
`COMPACTION_SUMMARIES_MAX` and `COMPACTION_SUMMARY_MAX_CHARS`; any other chunk is
dropped), and the `completed` `EVENT_COMPACTION_STATUS` carries the update's summary,
else the chunks, as its `title`, redacted and cut at a word, so a credential the cut
would split is dropped. A `cancelled` or `failed` end drops the chunks. The dashboard
writes `Conversation compacted: <summary>`
(`chat_utils._broadcast_compaction_result`), folded behind the compaction card's
chevron as kiro-cli's summary is; with no summary the row stays `Conversation
compacted.`. Saved rows that lead with U+2705 still draw the card. The messaging channels show no summary. Frames:
`test/fixtures/acp_frames/claude/compaction-summary.jsonl`; contract tests:
`test/test_claude_compaction_summary.py`.

### An older adapter's compaction text

claude-agent-acp below 0.75.0 reports a compaction as text instead: `Compacting...`
for each `compacting` status Claude Code sends, then `Compacting completed.` or
`Compacting failed: <reason>` (`parse_claude_compaction_notice`). Claude Code can
send that status more than once for one compaction: `@anthropic-ai/claude-agent-sdk`
0.3.232, which 0.70.0 bundles, sends it from several steps of one compaction, and
every 30 s while a remote-session listener is attached.
`ClaudeAcpClient._harness_text_notice` reads a start notice while one is pending,
with no model text or tool call since the last, as the same compaction: still a
notice, with no second `started`, so the dashboard and the channels see one
compaction.

A chunk that names a `messageId` is never a notice, because the adapter names none
on its notices. From 0.42.0 to 0.74.x the adapter names one on the model text it
streams, so once text has named one on the same adapter process, session and model, a
notice with none there is the adapter's own text (`notice_proven`). A terminal also
needs the adapter's raw `\n\n` prefix; a bare terminal can be the result-only reply that
the adapter replays when nothing streamed. A failed `/compact` is followed by Claude
Code's own copy of its reason, which 0.115.0 drops itself
(`consumeDuplicateErrorOutput`); here the chunk right after a failure in the adapter's
frame that is exactly its reason is that copy. Its message id names the command's output, so it proves nothing
about the model's text. After a proven failure the copy is proven too, and reports
nothing. It is no control notice: it is the command's own output, which the channels
post and count as text that landed, so a throttled compaction it follows is not
replayed. The dashboard leaves it out beside the failure's card and counts it as text
the turn wrote, with the same result.

The dashboard holds a proven notice (`chat_turn/stream_chunks._on_text_chunk`) until it
is shown to be the adapter's, so the compaction card is the one sign of the compaction,
live and after a reload, as on a native `compaction_update`. The hold keeps the first
notice and the latest, since a settle shows only one of those two. A held notice is
dropped at its compaction's end
(`chat_turn/session_events._on_compaction_status`), and at the model's output after it,
text, thinking, a plan update or a tool call: a reply the adapter replays from a turn's
result, which names no message id either, comes after all of the turn's output.
`_run_chat` settles them before each event's own arm
(`stream_chunks._settle_held_before`): the thinking, plan and compaction phases are
await-free, so the settle cannot run inside them. At a turn's end with no compaction
end (`_settle_held_notices`), the card drawn there stands for the held notices, unless
no model text streamed since the prompt or the last steer it took in: then the latest
held one stays, as it came, because the adapter may have replayed its turn's result as
text after all of that turn's output. A steer the turn takes in starts the adapter's
next turn, so the turn before it is settled the same way there
(`stream_chunks._settle_adapter_turn_end`), before the next turn's output could drop
that reply. A notice that output followed in its own adapter turn is not that reply. A
turn that ends with no card (a Stop, an error, a limit) keeps one line of the notices. The client
synthesizes a compaction's end only on `end_turn`
(`acp/client_claude_turn._settle_claude_compaction`), so the first notice that the
output after it dropped stays on the turn until a compaction's end. When the turn ends
with no card and holds no notice, that notice is its one line, at the reply's end. The
card stands only for the turn's last compaction, so the next compaction's start shows
the line of one before it that has no end, before the new one's notices.

A notice that is only a guess still shows: an earlier release, no version, a model
endpoint that names no message, or a compaction before any text on this adapter
process, session and model named one, such as a `/compact` sent first after a
restart. The channels show every notice's text, since Slack posts no compaction
notice of its own. A shared Claude runtime (`agent.chat_runtime_sharing_harnesses`)
reads no text notice at all, so its chats show them as text. Contract tests:
`test/test_claude_compaction_notice_once.py`.

### A call reported in one frame

claude-agent-acp 0.101.0, 0.113.0 and 0.115.0 report a sub-agent launch that fails (an
unknown agent type, or a launch the permission mode refused) and a `SendMessage`
they do not deliver to a child as one `tool_call` that already carries its final
status, with no `tool_call_update` after it (`unexposedControlFallback` in their
`native-subagents.js`). On a backend in `ACP_BACKENDS_SETTLED_TOOL_CALL` (claude),
that frame is the call's result as well as its start (`settles_on_arrival`), on
`AcpClient` and on the shared runtime alike: the call leaves the turn's open calls,
a steer held behind it goes out, its PostToolUse hooks run, and the tool-call count
takes it with no duration sample.

### When a mid-turn message counts as read

claude-agent-acp sends no echo when the model reads a steer, so Crew reads it off the
frame order (`acp.steering_wire.ClaudeSteerRuns`, the one rule for `AcpClient` and the
shared session handle): the steer's `injected` answer, then a model cycle's result (a
`usage_update` with `cost`), then output of the session's own next cycle (text, a
thought or a tool call). A sub-agent's frame proves nothing, nor does the text an older
adapter writes as it compacts (`parse_claude_compaction_notice`). In a turn in which a
Workflow ran at any time, a tool call proves nothing either, and text or a thought still
does: its agents' calls come on the session with no mark. The turn does not ask whether
one runs now, because the shared runtime's reader applies a Workflow's end when it reads
it, before the turn handles an agent's call queued ahead of it. The reader sets the
turn's `raw_sdk_tasks.TurnWorkflows` where it reads the Workflow, and nothing clears it
before the next turn (`track_turn`), so a run that ended, was resumed, dropped or
forgotten still counts. A Workflow that ended before the turn does not.

- **The turn yields `EVENT_STEER_CONSUMED` there, ahead of that output**, so the row
  goes `consumed` while the turn runs on, and its reply lands below the message. Until
  then the row stays `written` and says what the turn waits for.
- **A failed model request's text reports nothing.** claude-agent-acp sends a failed
  request (refused credentials, a usage limit, an overload, any API error) as one
  `agent_message_chunk` under a messageId of its own, then fails the prompt. So a
  receipt whose proof is such a chunk is held with it until Claude's next output or the
  turn's end (`acp.failure_text_hold.hold_read_receipts`, on both clients), which
  releases the receipt and then the text. If the turn raises instead, the receipt is
  dropped and the caller queues the steer; the text still goes out as
  [error-handling](../common/error-handling.md) says. Claude's output is a text, a
  thought, or a tool call `ClaudeSteerRuns` counts as Claude's own: not one stamped with
  an Agent call, and none in a turn in which a Workflow ran. Any other tool call, a
  call's update, an approval and a compaction notice let the text out and leave the receipt held. A child's
  or another session's event and a notice release nothing. A thought or a tool call is
  never a failure's text, so its receipt is not held.
- **Each accepted steer is reported once.** One reported mid-turn leaves the turn's
  lists, so the terminal does not report it again and it frees its place under
  `MAX_STEERING_ANSWERS`. Identical texts are matched one for one.
- **A steer is reported only once `steer()` has accepted it**, because its caller writes
  the row on that return. When the answer and the proving output arrive in one burst,
  the output waits a few event-loop passes for that acceptance; a steer accepted later
  still is kept and reported on a later frame or at the terminal.
- **No ending queues a steer that was read**: not a Stop, `max_tokens`, an error, a
  process death or a refusal. A refusal ends the turn, not the conversation: the steer
  is in Claude Code's history, and the refusal retry continues that same history
  (`_REFUSAL_FALLBACK_RESUME_MSG`), so queueing the text would run it twice.
- A steer no cycle had started on is reported at a clean `end_turn`, and queued by
  the caller on any other ending.

Contract tests: `test/test_claude_steer_read_mark.py`.

### Claude Code's background tasks, Workflow agents and retries

The claude session envelope (`session/new`, `session/load`) carries
`_meta.claudeCode.emitRawSDKMessages` = `acp.raw_sdk_tasks.RAW_SDK_MESSAGE_FILTER`
(`task_started`, `task_progress`, `task_updated`, `task_notification`, `api_retry`;
membership `ACP_BACKENDS_RAW_SDK_TASKS`), and claude-agent-acp sends each match as the
notification `_claude/sdkMessage`. `client_transport._read_message`, the only stdout
reader, hands every frame to `raw_sdk_tasks.take`, which on a member backend returns
such a notification to no caller and reads only one of the client's own session into
`AcpClient._raw_sdk`, so no reader can lose, reorder or hold one. It moves no activity
clock or deadline, so a stalled foreground tool still trips the tool-stall watchdog
while a Workflow streams; a buffered burst yields to the event loop every
`DRAIN_YIELD_AFTER_S`.

What the state makes waits in `RawSdkState.pending` (bounded, oldest dropped and
counted, said at the next drain with any task refused at `MAX_TRACKED_TASKS`), and only
a dashboard chat turn draws it: the turn marks the slot's client
(`raw_sdk_tasks.expect_dashboard_turn`), and its `_dispatch_events` (`begin_draw`)
yields `pending_events` before its first frame, so what was read between prompts lands
above the reply, and after each frame. Every other dispatch (a `/compact` stream, a
channel, cron or Crew subagent turn, the text-only readers) leaves it for the next
dashboard turn. Neither notice below is visible output or reaches those readers.

- **A Workflow run's agents are native cards.** A `local_workflow` task's
  `workflow_progress` rows merge into one card row per agent
  (`acp/raw_sdk_workflow_cards.py`), listed after the turn's Agent-tool children. A
  card id is `<task_id>:<agentId>`, else `<task_id>:<index>`, and never changes; a
  resumed run's cards carry its `run_id`. The card shows the agent's phase and label,
  task, name, model, last tool and result; the run's end gives every running card the
  run's outcome. The native cards read `background`, `label`, `model` and `result` only
  off a `BackgroundCardRow`, which no wire row is, so a kiro-cli row saying
  `background: true` draws an ordinary card. A Workflow agent has no conversation
  (H16): a resume of its card id is refused with `native_child_not_resumable`
  (`raw_sdk_tasks.workflow_card_ids`), and its running agents are uncharged residency.
  Every string is bounded token-safe and redacted by the cards. A run keeps
  `MAX_WORKFLOW_AGENTS` agents and `MAX_WORKFLOW_PHASES` phases and reads
  `MAX_ROWS_READ` rows a message; rows past them are counted (`WorkflowRun.refused`) and
  logged once per run.
- **A card outlives the turn that drew it.** At a turn's end or release the dashboard
  keeps open the cards whose agents the client still runs
  (`raw_sdk_tasks.live_card_ids`, `native_cards._keep_background_open`,
  `_keep_background_open_at_release`), unless Crew cut the turn short (a Stop, a
  recovery that cancelled the turn or killed its process), which stops Claude Code's
  background work, or the release resets or discards the session. A kept card closes as
  interrupted when the client loses its run (a new or loaded session, a process end:
  `raw_sdk_tasks.forget_tasks`), and is carried into the next turn
  (`_carried_background_native`), so the roster that reports its end updates it. It is
  never closed for staleness and never counts as an open native crew for the
  auto-approve rung or as a child the turn waits on.
- **A background Agent's card does too, a Stop included.** Claude Code goes on with such
  an Agent after any end of the turn, so its card keeps its Stop and its text until the
  Agent reports its end (`raw_sdk_tasks.running_agent_ids`), or the session is lost. An
  end that comes between turns starts none, so the idle reader hands it to the dashboard
  (`raw_sdk_tasks.note_idle_agent_end`, `native_cards._close_ended_agent`); with
  `agent.agent_started_turns` off nothing reads then, and the next turn closes the card.
  The idle reader needs the turn's own read to be over, so `_run_chat` closes its event
  stream at every turn's end (`agent_started._close_event_stream`): one left suspended
  holds the client's read, and with it the next message and a Stop. On the shared runtime
  an Agent's row lives on the session's handle, so the session's end
  (`AcpSessionHandle.destroy`) and the process's (`_note_queued_frame`) end it there.
  Claude can give an Agent that ended new work under the same id. Its card then opens again
  with its Stop, in the turn that drew it or a later one (`AgentCardRow`), and a late report
  on an Agent that ended draws no second card. A card's text opens and closes with it: one
  opened again starts empty, with a new start time (`sseSubagentSpawn`; a page that was
  offline then takes both from the replay, `sseSubagentSnapshot`), and what the Agent's
  redactor still held goes on the card before it closes, also when the session or the
  process goes (`on_cards_lost`). One the
  adapter lost track of (state `unknown`, its cancel withdrawn) never reports an end, so
  neither its card nor a Stop waits for it: the card closes as interrupted at the turn's
  end, or at once when the loss comes between turns.
- **A background shell or Monitor task's end is one notice row.** A `local_bash` task
  the main thread ran in the background ends in an `EVENT_HARNESS_NOTICE` carrying a
  `TaskEndNotice`, redacted and bounded: `ℹ️ Background task completed: <task> — exit
  code 0` (`⚠️` and `failed`, or `stopped`; `GATEWAY_NOTICE_HARNESS_TASK_*`). A
  foreground command, a housekeeping task, a shell an agent launched, a subagent and a
  Workflow run make none. The end starts no agent-started turn of its own (a stopped
  task gets no cycle); a finished task's cycle starts one, which draws the row above
  the reply.
- **A turn's first API retry is one warning row.** An `api_retry` becomes a
  `RetryNotice`, one per dashboard turn, drawn with the turn's next frame: `⚠️ Claude
  is retrying a failed request (<reason>), attempt N of M.`
  (`GATEWAY_NOTICE_HARNESS_API_RETRY`). A sign-in failure makes none. A turn that ends
  with only that row is still an empty response.

Frames: `test/fixtures/acp_frames/claude/raw-sdk-workflow.jsonl`,
`raw-sdk-background-shell.jsonl` and the live `raw-sdk-tasks-live.jsonl`. Contract
tests: `test/test_claude_raw_sdk_tasks.py` and
`test/test_claude_raw_sdk_tasks_lifecycle.py`.

### A Workflow agent's tool calls

Claude Code asks permission for a Workflow agent's tool call through the adapter's
`canUseTool`, and claude-agent-acp (0.115.0) then sends the call on the root session with
no `parentToolUseId` and never sends its result. Left there, the row would run until the
turn ends, a held steer would wait as long, and the stale-turn gate would stay off.

`acp/workflow_agent_calls.py` reads the result where Claude Code writes it, the agent's
transcript `projects/<project>/<sid>/subagents/workflows/<run>/agent-<id>.jsonl`. Both
turn loops (`client_turn._prompt_loop`, `session_handle_dispatch._dispatch_events`) read
their frames through its `next_frame`. While the session has a Workflow run and a call
with no result, it looks at the transcripts every `POLL_SECS`, off the event loop, and
returns each result found as the `tool_call_update` the adapter does not send, so the
row, the open call, its timers, the hooks and the audit row settle as for any result.
Calls are matched by exact id and only calls a turn showed are looked for, so the
parent's own call, whose result is in the parent's transcript, is never settled there.
The frame is stamped as a child's (`workflow-agent:<id>`), so a session directive in the
result is refused (`_late_child_mark`).

A result can be written before the loop reads its call's frame. Where its row is (path,
start, length, never its text) goes into an index of the `MAX_UNMATCHED` rows whose
transcripts were written last, and the look after the call opens reads it from there. A
response that arrives while a call is open ends the turn, so it goes back to the front of
the client's buffer or the handle's queue, the transcripts are looked at once more, and
what that look found is returned before it. A look that fails or is cancelled leaves the
response there to be read.

The transcripts are listed and opened by `acp/claude_background_calls.py`
(`newest_transcripts`, `open_transcript`), so both readers follow no symlink and have the
same listing and walk bounds. This reader asks for Workflow agents' transcripts only
(`workflow_agents=True`): the walk starts at `subagents/workflows` and the listing counts
only `<run>/agent-*.jsonl`, so no number of ordinary subagents' transcripts hides one. The
working directory is resolved in the same worker thread.

Bounds: `MAX_OPEN_CALLS` calls a session, the `MAX_FILES` newest Workflow transcripts a
look (of a walk that stops after the directory that takes it past 16,384 entries), and
`MAX_LOOK_BYTES` read in one look over all of them. A look reads the newest transcript
first, each on from its saved position, and the next look goes on where it stopped:
unread rows are never refused for their age, and old transcripts keep no new result
waiting, the look before the answer included. A result in a transcript past `MAX_FILES`,
or in one row longer than `MAX_LOOK_BYTES`, is not found, and its call keeps its row as
sent. Read positions are kept for those `MAX_FILES` transcripts only. An id is watched
and matched up to `MAX_CALL_ID_BYTES` of UTF-8. A call dropped at `MAX_OPEN_CALLS`, or
refused for a longer id, is counted and logged, and its row gets an `in_progress` update
saying its result is no longer tracked: its outcome is unknown, and the update has no
child stamp because the call can be the parent's own. A call still open at the turn's end
is looked for again in the next turn. Tests:
`test/test_claude_workflow_agent_calls.py`.

### A message sent while a Workflow's agents work

Claude Code moves its own running tool to the background when it takes a steer, and ends
the turn early, so a steer waits for that tool. A Workflow agent's call looks the same on
the wire but runs in the agent, where a steer changes nothing. `acp/workflow_steer.py`
tells them apart for `AcpClient` and the shared runtime's handle.

**Whose call it is.** The look described above also reads the ids of the `tool_use` rows
it passes; a call named there is an agent's. The row is on disk about a second after the
call's frame, while the call still runs (measured with claude-agent-acp 0.115.0). A call
with no such row counts as Claude's own, as does one with an id over `MAX_CALL_ID_BYTES`.
Past `MAX_AGENT_CALLS` proofs, those of calls no longer open go first; an open call that
loses its proof counts as Claude's own again, and the log says how many did.

**In a turn a prompt started,** only a call that may be Claude's own holds a steer. The
steer goes out before the loop's next read once no such call is open, also when a call is
proven to be an agent's and no result came. A steer still held when the turn ends or is
stopped is dropped unsent and never reported consumed, so the caller queues it. Every
person's steer the caller queues counts as a refused message (below): refused at once, held
and dropped, sent and not taken or not answered, or accepted by a turn that ended without
running it.

A shared session holds none: `steer()` returns False at once with nothing written, and the
caller queues the text; a peer message the dashboard holds stays saved and is tried again
at the next tool boundary. Known gap: on a shared session, a message that lands in the
second before an agent's call is proven is queued instead of sent.

**In a turn Claude Code started,** no steer is taken and the caller queues the text. A
person's refused message then ends that turn with a normal `end_turn`, so the text runs
next, when all of this holds: the session ran a Workflow; every call the turn showed is
an agent's; Claude itself sent no text, thought, plan or question in it; no approval is
unanswered; it was not stopped; and nothing arrived for `QUIET_SECS`. Only our read ends.
Nothing is sent to Claude Code, the agents go on, frames not read yet stay for the next
turn, and a call still open closes there on its own row. If Claude itself works in the
turn, the message waits for the turn's own end. A notice of Crew's own (its steer origin
is not the person's) ends nothing, and neither does text sent in Queue mode, which never
asks for a steer. The refusal also counts for a turn that begins within `ASK_CARRY_SECS`
of it, of the end of the turn it was refused in, or of the first turn that ended
for it, because an agent's next frame can open one before the caller has queued the text
or its turn has begun. A later end does not start that time again. The next prompted turn
ends the wait, and so does cancelling the last refused message on the dashboard, also
when a message sent in Queue mode is still queued
(`steer_retract.forget_refused_steer`). A refused message that a later try gets into the
turn waits no more; any other refused one still does (`note_taken`). Known limits: who
wrote a steer a turn accepted is not kept, so one of Crew's own that its turn did not
run counts as a person's and can end one agent turn early. Which text it was is not kept
either, so cancelling it, or one edited in the queue, ends the wait only when no other
message is left. And a cancel made while no turn runs does not reach the client, so the
wait goes on until `ASK_CARRY_SECS` is over and can end one agent turn early with no
message waiting.

**A Stop in a turn Claude Code started** ends the whole Workflow: Claude Code reports each
running one as `killed`, its agents' open calls get a rejected result, and no agent
starts another call (measured with claude-agent-acp 0.115.0). Nothing on the wire closes
the turn, since no prompt is open to answer `cancelled` and Claude's own cycle never ran.
The turn therefore ends as `cancelled`, with the session kept, once every Workflow that
ran at the Stop is reported ended and the agents' calls have their results. The other
conditions above hold here too: while Claude itself works, or a call has no proven owner,
the turn waits for its own closing frame. `STOP_SETTLE_SECS` after the Workflow's end, a
call with no result in one last look is shown as failed; if any of the Workflows finished by itself
just before the Stop, Claude gets that long to wake. With no report of the Workflow's end the
cancel's grace window runs out and the Stop resets the session, as for any agent that does
not answer. A cancel the shared runtime's watchdog sends on its own is no Stop here.

**Background Agents** (the Agent tool's own) follow the same two rules in a turn Claude Code
started. Their calls name the Agent call that made them, so they need no proof. While one
runs, a person's refused message ends the turn and the Agents go on. Claude Code keeps such
an Agent running when the session is cancelled, so a Stop also sends `session/cancel` for
each Agent that still runs (`stop_children`), and the turn ends as `cancelled` once
each one, and each that ended earlier in the turn, reported its end. An Agent that begins to
run after the Stop is stopped and waited for as well (`stop_late_children`): a new one, or
one that had ended and got new work under the same id. An Agent
whose process or session was replaced counts as ended (`raw_sdk_tasks.forget_tasks`). The cancel that
follows a provider error, and one the shared runtime sends for a stalled tool or a session
being closed (`recovery=True`), is no Stop and sends none of these. Once the last Agent ended,
Claude is about to answer their results, so a message waits for that. A Stop in a turn a
prompt started leaves them running: that turn's prompt is answered, and each card has its
own Stop.

Tests: `test/test_claude_workflow_steer.py`, `test/test_dashboard_workflow_steer.py`,
`test/test_claude_background_agent_stop.py`, `test/test_claude_background_agent_cards.py`.

### Images Claude reads

A Claude Code Read of an image file shows the thumbnail a kiro-cli image-mode read gets
(`ToolImageThumbnails`). Claude Code's Write and Edit carry a `file_path` too, so the
row reads that argument only where the backend marks it: `ACP_BACKENDS_READ_PATH_ARG`
names this backend and antigravity (whose `view_file` is a `read` call with
`rawInput.file_path`; a `read` call without `file_path` previews nothing), and `acp/read_path_arg.py` sets `AcpEvent.read_path_arg =
"file_path"` on a `read`-kind `tool_call`, kept on the row as `meta.read_path_arg`
(`_tool_meta`), live and in the transcript. The frontend
(`website/src/utils/toolImagePaths.ts`) keeps the path when it has an image extension
(`IMG_EXT`) and passes the image-mode read's refusals (absolute, not a URL,
`isSafePath`). A rejected or auto-denied Read draws no thumbnail (the row's denied
state), nor does one that ends `failed`, `refused` or `cancelled`
(`_withdraw_read_path_arg`, `dashboard/chat_turn/tool_rows.py`). The thumbnail is
fetched with `GET /api/file-raw` behind the owner gate, the path validator and the
sensitive-path floor, none changed: the mark adds no route and no servable path.
Frames: `test/fixtures/acp_frames/claude/read-image.jsonl`; contract tests:
`test/test_claude_read_image_rows.py`, `website/src/test/toolImagePaths.test.ts` and
`website/src/test/ToolCallLine.imageThumbnails.test.tsx`.

**Known gap: inline image bytes are not shown.** `AcpClient` keeps text blocks only, so
the ACP image blocks claude-agent-acp sends (a Read's result, an MCP tool's or a Bash
command's image output, an image the model returned) reach no event, row or transcript.
Showing them would take a new writer storing bytes a model or a third-party MCP server
authored in the crew home's write-protected `sessions/` tree or the artifact store,
which widens what reaches Crew's storage. Until a design does that, an agent saves such
an image to a file and names it in its reply, as the default prompt teaches.

### A turn Claude Code starts on its own

Claude Code can start a turn after the dashboard's turn has ended: a
`run_in_background` command exits and the model answers its task notification, a
background subagent hands back, or a background or Workflow agent asks for a
permission. claude-agent-acp writes that turn to stdout with no request open.
`ACP_BACKENDS_AGENT_STARTED_TURNS` names this backend alone; the client's idle
reader is described in `acp-client.md` ("Idle reader and agent-started turns").

On a dashboard chat, every turn registers a watch on its session once it holds it
(`agent_sdk.watch_agent_turns`, from `chat_turn/agent_started._watch_agent_turns`),
so a reply or a permission request the agent sends between prompts starts a turn
of its own on that chat (`_run_chat(_agent_started=True)`). The turn sends nothing
and reads the pending turn with `AcpProvider.stream_unsolicited`, through the same
event loop a user turn uses: its tool rows, permission cards, PreToolUse /
PostToolUse hooks, SEL records, redaction and persistence are a user turn's own. It
writes no user row, its assistant rows carry `meta.origin = {"kind": "agent"}`, it
records crew-log actor `agent`, and it ends through the normal end-of-turn path,
so the unread badge and turn sound fire. A message sent while it runs queues
behind it: the turn is responsive-protected, so a send never cancels it. When only a
Workflow's agents or background Agents work in it, the turn ends for the message (see *A message sent while a
Workflow's agents work*). It is
spawned under `independent_turn`, so Shared Crew admits it on its own rather than
as the finished turn's work. A Stop pressed while it is still being prepared finds
no open turn to cancel, but the agent's cycle runs natively anyway, so the turn
does not end at the Stop-before-dispatch gate: it opens its stream and sends the
cancel at the first event (`agent_started._send_owed_agent_cancel`). That cancel
answers every ask the client holds open, which is that event's ask when it is one,
so that ask opens no card (`_ask_the_owed_cancel_answered`); an ask read later is
still open and takes the normal card path. It never queues a recovery (`_queue_recovery`): every one replays or
continues a prompt, and this turn answered none. The arms that end a normal turn
(the L1 capacity retry, the promise-only guard and its spent-budget notice, the
compaction continuation, the empty-response ladder) do not fire for it, so it lands
as it stands. The failure arms take the branch a nested turn takes: an ACP error
goes straight to its error card, and a process death, a stalled turn, a stalled
tool or a failed compaction posts its give-up notice, without a "retrying…" row and
without spending that arm's retry budget. A caller that still asks
`_queue_recovery` (a Stop hook's block) is declined and posts nothing. Its
reply and tool stream reach a linked Slack thread like any reply; no prompt echo is
posted, because none was typed. It does not count as an
AutoNudge or monitor cycle. Regenerate refuses (`agent_started_reply`) while a
reply it wrote sits after the newest user row: re-running that prompt would retire
the agent's reply, and any reply beside it, for a variant of only the newest one. A
session no dashboard chat turn runs (a channel
conversation on the messaging driver, a cron job's own session, a sub-agent)
registers no watch, so its between-turn frames reach its next prompt as before.
`agent.agent_started_turns` (default `true`) turns it off from the next turn: no
watch is registered and the idle reader never starts. Tests:
`test_dashboard_agent_started_turn.py`.

### A Side Chat session

A Side Chat or thread-reply session (`side_read_only`) runs under `READ_ONLY`, which
has no approver behind it, so it cannot inherit the gap below. It is started with
only the read built-ins (`tools`: Read, Grep, Glob, WebFetch, WebSearch), an empty
`mcpServers` array and `strictMcpConfig`, inline settings that add a `permissions.ask`
rule for each of those five tools (so an in-work-dir read asks too), deny the read tools every host sensitive path
(`security.sandbox_credential_targets()` and each Windows profile-folder store as configured and where its folder resolves, from one
root lookup by `security.credential_rule_targets()`, as `Read(//<target>)` and `Read(//<target>/**)`) and set `disableAllHooks`, and bypass off; it is pinned
like the exclusion path above, and refused below the same version floor. Its setting
sources are not narrowed, because the user tier carries the provider routing and
model ids the session needs: an allow rule or `additionalDirectories` entry there
cannot pre-approve a read, since an ask rule outranks an allow rule, and never
opens a sensitive path, since a deny rule outranks both from any source. A launch that cannot build the deny rules
does not start the session.
Detail: [side.md](side.md), "On claude the confinement is the session's own options".

### Claude Code's own slash commands

On a claude session a leading-slash word reaches the adapter raw, as
`session/prompt` text with no Crew context in front of it, whether or not kiro-cli
knows the name: claude is in `ACP_BACKENDS_HARNESS_OWNED_SLASH_COMMANDS`, so
`/review`, `/init`, `/security-review`, a `.claude/commands` file or a skill run as
Claude Code commands (`claude/compact-live.jsonl` shows the SDK running a
`/compact` prompt as its own command). The dashboard's own commands (`/agent`,
`/goal`, `/workflow`, `/prompts`, `/side`) and a quick-prompt macro such as
`/plain`, or a user's own opted-in saved prompt (`quick_prompts.user_quick_prompt`),
still win first. The cost is that a message which merely opens with a
slash (a pasted `/etc/hosts` line) is forwarded without context too. The slash
gate and the app-grant send refusal read the same predicate
(`_forwards_harness_command`). Such a command answers like a prompt, so its echo
and reply still reach a linked Slack thread and proactive channel, and the Slack
auto-link opens a thread for it; only a kiro-cli command name (or a word the
`claude_code` label forwards) keeps off them (`_slash_withholds_mirror`). Pinned by
`test/test_claude_slash_forwarding.py`.

The `/` menu (`GET /api/slash-commands`) follows the same capability, read for
the backend the slash gate resolves for the chat the request names (`?slot=`), or
for the configured `agent.acp_backend` when it names no chat the caller may read: where
`runs_own_slash_commands` holds it lists Claude Code's commands (`/compact`,
`/clear`, `/context`, `/help`, `/init`, `/review`, `/security-review`, `/todos`,
`/usage`) and the dashboard's own ones above, minus the blocked set, never kiro-cli's
`/hooks`, `/code`, `/experiment`, `/logdump`, `/changelog` or `/tools`. The user's
opted-in saved prompts join either list.

The composer also names its chat (`?slot=`), and the menu then adds what that chat's
live claude session advertised: the transport keeps the session's last
`available_commands_update` (`LLMProvider.advertised_commands`, recorded for
`ACP_BACKENDS_HARNESS_OWNED_SLASH_COMMANDS`, and for KAS's slash gate alone under
`ACP_BACKENDS_ADVERTISED_PROMPT_COMMANDS`, which keeps only its prompt rows and whose rows the menu leaves out), so the project and user
`.claude/commands` files and skills appear with the adapter's own description, both
strings scrubbed like every other one the harness reports back (`_scrub_observed`:
credentials, inside URLs too). Each update replaces the list, and it is tied to
its session id, so a `new_conversation` on the same process starts empty. A name the list above already carries keeps the
dashboard's row; one the dashboard answers first (`_DASHBOARD_SERVED_SLASH_COMMANDS`),
blocks, or expands as a quick or saved prompt is left out. No slot, a slot an app
caller may not read as its own session, no live session, or no update yet: the list
above alone. What a typed command runs does not change. A live capture of
claude-agent-acp 0.94.0 sends the first update right after the `session/new` answer
and a second, with the terminal-only commands (`/color`, `/doctor`, `/focus`,
`/reload-plugins` on that release) removed, after the first `session/prompt` goes
out; a session started before its first message lists those four until then, a known
gap. The capture is not in the corpus:
`scripts/check_acp_frame_host_data.py` refuses a command inventory in a fixture, so
the test builds the frame from five of its rows. Pinned by
`test/test_api_slash_commands.py`.

### A tool-less session

A session whose agent spec declares `"tools": []` (the mirror's `zero_tools`, which
covers the `kirocrew-lite` background helpers `_bg` and `_consolidate` and the
knowledge pool's workers) mounts no tool at all, so the inherited-config gap below
cannot reach it: an allow rule pre-approves only a tool that exists. It is started
with `tools` empty, so none of Claude Code's built-ins (Bash, Write, WebFetch, ...)
is mounted, `strictMcpConfig`, so the user's, the project's and installed plugins'
MCP servers stay out, and bypass off. Its wire array must be empty as well
(`refuse_claude_zero_tool_mounts`; a non-empty one is not sent). A Bot's own chat on
such a spec is no exception: `_member_mount_withheld` withholds session control, the
crew panel and the goal tools from it, so it starts as a plain chat with no tools,
cannot set goals by chat, and reads `member_dispatch_mounted` False, so the context
builder teaches no session tool. The adapter that
answered the handshake must be at or above the session-options floor
(`CLAUDE_ACP_SETTING_SOURCES_MIN_VERSION`, an unreadable version counting as below
it), or the session is stopped before its first prompt; it is not mode-pinned,
because it has nothing a mode could approve. This is why claude is in
`ACP_BACKENDS_HONOR_ZERO_TOOL_BAN` although its routing is not enforced, and why the
knowledge pool runs on claude instead of falling back to kiro-cli. Measured on
claude-agent-acp 0.115.0, the installers' pin: `test/fixtures/acp_frames/claude/zero-tools-refused-live.jsonl`
(a project allow rule for Bash, Write and WebFetch in force; no `tool_call`, no
permission request, nothing on disk).

### A fresh conversation on the live adapter

A reused workflow-pool worker (`WorkerPool.reset`), a history consolidation pass
(`_start_fresh_conversation`) and, after every few prompts, the shared background
session (`_start_new_conversation`) ask `AcpProvider.new_conversation` for an empty
conversation. On this harness that is `AcpClient.new_conversation`
(`acp/client_new_conversation.py`), gated on `ACP_BACKENDS_CLIENT_NEW_CONVERSATION`.
It keeps the adapter process that is already running, which skips the spawn and
`initialize` a kill and respawn pays.

1. The settings seed, the Side Chat deny rules and the `mcpServers` array are
   prepared again off the loop, as a launch prepares them. When the seed finds the
   `settings.local.json` Crew wrote replaced since the last session, the reset stops
   there: only a fresh client leaves such a file out of the setting sources and pins
   the asking mode, so it gives way to the cold start.
2. `session/close` ends the old session and its Claude Code process, and the frames it
   left buffered are dropped, so the client never holds two sessions on one process.
3. The new `session/new` is set up as a cold start sets one up: the same `_meta`
   envelope and array (`_new_session_following_substitution`), the starting-mode pin
   with its project-deny re-read, the derived-spec check, the MCP mount check, the
   member projection confirmation, the model, then a requested `auto` applied with
   `session/set_mode` from the mode the pin returned (`_apply_claude_requested_mode`),
   and the drain, after which a mode report it read that left the session in an
   approving mode is undone. The context and cost counters, the between-turn credits, the background
   launches and the stale-compaction state then start again.
4. Back in the provider, the steps `start` runs after the client is ready follow:
   `_apply_initial_effort`, and for a session that keeps no transcript the deletion
   of the replaced session's files, as `shutdown` deletes them. The deletion also
   runs after a failed reset that ended the process, since the client then holds
   no id that `shutdown` could delete it by.

Any failure in steps 1 to 3, a cancel included, ends the process and resets the client
to its not-started state. A worker and a consolidation pass then take their
kill-and-respawn fallback, and the background session's next prompt starts the
process again. No context crosses any of these resets.

Membership rests on a live capture (`acp_frames/claude/new-conversation-live.jsonl`,
claude-agent-acp 0.115.0): two `session/new` on one process, then `session/close` for
the first answered `{}`, after which the first id answered `Resource not found` and the
second still answered. Each session runs its own Claude Code process under the
adapter, and the closed one's had exited. Every other backend on its own `AcpClient`
raises `NotImplementedError` naming it and is reset by kill and respawn.

### A Bot's worker session

A Bot's worker (`members.is_crewmate_worker_session`) is started with
`strictMcpConfig` as well. Its per-session spec names the servers the Bot grants,
and the wire array carries them. Without the option every worker also started each
server in the user's own Claude config, the project's `.mcp.json` and installed
plugins, once per worker, so a host with many such servers and several workers ran
out of memory.

A `spawn_run` sub-agent (session key `subagent:<id>`) is started with
`strictMcpConfig` too (`_claude_session_meta`). Its wire array already carries the
servers its spec's `tools` allowlist grants; without the option the harness also
added the user's, the project's and plugins' servers, including ones the spec leaves
out. A warm-pool child starts with no session key, so a kept sub-agent run on the
Claude default backend never takes one (pool decision `bypass_subagent_mcp`). A Bot's
own chat (its conductor agent, `kirocrew-mate-conductor`) is started with
`strictMcpConfig` as well: it runs only Crew's servers, which the wire array carries.
So is a chat on a conductor whose spec Crew rebuilds to its own servers
(`template_mcp_additions.INSTALLER_MERGED_TEMPLATES`: the conductor, the pipeline and
security conductors and the ledger alias). Both key on the agent alone, so a
warm-pool child of such an agent is strict from its start. Ordinary chats, the team
lead's, and member chats on another agent keep the adapter's default.

### An incognito or temporary chat

Claude Code's auto-memory reads `<config dir>/projects/<project key>/memory/MEMORY.md`
into every session and writes memory files there, with no `session/request_permission`,
so Crew's gate never sees those writes. A session whose `memory_mode` is `incognito` or
`temporary` gets `env: {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}` in
`_meta.claudeCode.options`, beside whatever else its envelope carries. The adapter
spreads that `env` over its own process env (verified on claude-agent-acp 0.100.0), and
the CLI then neither loads nor writes auto-memory; the variable wins over the
`autoMemoryEnabled` setting (verified on Claude Code 2.1.318). Claude Code also copies
each settings tier's own `env` over the process env, user, project and local first and
the flag tier last, so a settings file that sets the variable to a false value would
turn auto-memory back on. The same key therefore also goes into the flag tier's
`settings.env` (a copy of any inline settings, which stay unchanged). A persistent
session's envelope is unchanged. `AcpProvider.start` sets the client's `memory_mode`
before the client starts, and a restricted session never takes a warm-pool child or a
native resume, so every `session/new` it sends carries the variable. A sub-agent
spawned with `include_memory=false` gets the same envelope in any memory mode, never
takes a warm-pool child, and keeps it across a continuation, a reset successor and a
compaction restart. A Side Chat or reply thread opened on an incognito or temporary
chat starts its own session with `include_memory=False`, so it gets the same envelope;
the Side Chat's binding carries that restriction, so a side session kept from before
the parent was tightened is destroyed and cold-started (a thread cold-starts every
turn). A chat that others read (`is_shared_session_key`: a group's on Webex, Feishu or
WhatsApp, or a channel guest's) gets the same envelope on every start and never takes a
warm-pool child, so what the owner's own chats saved for a project stays out of it. Not
covered: a live chat tightened to incognito or temporary while its claude session runs,
which keeps the envelope it started with until its next `session/new`.
Contract tests: `test_claude_auto_memory_envelope.py`.

### The writing style rewrite

The rewrite of a Bot's draft in its owner's writing style (`member_writing_style_turn`,
key `WRITING_STYLE_KEY`) sends the owner's profile and example lines in its prompt.
Its session is temporary, so it gets the envelope above, and it also gets
`persistSession: false` in `_meta.claudeCode.options`. claude-agent-acp spreads those
options into the Agent SDK's query options (verified on 0.115.0, the release the
Real Adapter Contract lane pins), and with it off the SDK writes no transcript under
`<config dir>/projects/`. Crew's docs tell an agent to read past sessions there
(`coming-from-claude-code.md`), and a transcript would stay there until the gateway
deleted it by id, or for good after a crash. Nothing resumes the session: each
rewrite starts a fresh conversation. Its settings also turn hooks off through the
helper a Side Chat's settings use (`_settings_with_hooks_off`, `disableAllHooks: true`),
because a `UserPromptSubmit` hook would be handed the prompt. In the flag tier the switch
outranks the user, project and local settings, and plugin hooks go with them; only
managed settings keep their own hooks on (Claude Code's hooks reference, "Disable or
remove hooks"). Telemetry is off on the session too: `CLAUDE_CODE_ENABLE_TELEMETRY=0`
and `ENABLE_BETA_TRACING_DETAILED=0` (`_CLAUDE_TELEMETRY_OFF_ENV`) ride both env tiers
through the path the auto-memory switch takes (`_put_env_in_both_tiers`), because the
OpenTelemetry content settings and the detailed beta tracing pipeline can export the
prompt text, and Claude Code's docs do not say that pipeline needs the first switch.
Managed settings outrank the flag tier, so a managed `env` is the one setting that can
turn either back on. Contract test:
`test_claude_auto_memory_envelope.py::test_the_writing_style_rewrite_keeps_no_transcript`.

### `/clear` is answered by the dashboard

A dashboard `/clear` on a claude session never reaches the adapter: claude is in
`ACP_BACKENDS_LOCAL_CLEAR`, so the slash gate runs the dashboard's own reset (the
discard `reset_conversation` queues, the todo pill dropped, the "Conversation
cleared" row) before any session work. Sent on as `session/prompt` text, a clear the
Agent SDK ran would leave Crew's history, todo state and next-turn replay
untouched, because the adapter sends no clear status frame and has no
`_kiro.dev/commands/execute`. claude runs one adapter per session, so the discard
drops that adapter's conversation either way. Every other claude command keeps
the prompt path. Pinned by `test/test_slash_command_no_channel.py`.

### Known gap: the user's global `~/.claude` is inherited

With no `CLAUDE_CONFIG_DIR` set by the core, the adapter and the SDK read the
user's real `~/.claude`. Project-scope `settings.local.json` outranks it for
`defaultMode`, but with no request Crew's seed names one only when no other settings file
picks the mode, so a `defaultMode` there that approves on its own (`auto`,
`bypassPermissions`) is the mode the session starts in and, by default, keeps. That is
the user's own choice, and the seed leaves it alone. With no `defaultMode` in any of
them, the seed names `default`, so the session no longer starts in the adapter's own
`auto` default (claude-agent-acp 0.101.0 and later); `test_real_adapter_harness_probe.py`
(`test_a_claude_session_that_asked_no_mode_asks_crew_before_an_mcp_call`) checks that
an MCP call there reaches `session/request_permission`, and that a shell call does
and a reject stops it.
`KIROCREW_CC_PIN_INHERITED_MODE` closes the rest of that mode half of the gap: with it on, a
session that carries Crew's tools and requested no mode is moved to `default` before
its first prompt, on an adapter at or above `CLAUDE_ACP_SETTING_SOURCES_MIN_VERSION`
(the pin above); below it, with no version reported, or on a session without Crew's
MCP array, the session keeps that mode. `permissions.allow` entries **merge** rather
than being overridden, and the setting leaves them alone — so a user whose global settings pre-approve a tool family gets those
calls auto-approved by Claude's own engine, which never calls `canUseTool` and so
never reaches Crew's gate. The shell, file-write and web-fetch asks above take those tools out of it: an ask outranks the allow and the inherited mode, so only `Read`, `Glob`, `Grep` and an MCP tool an allow rule names still run unasked. A project's own `settings.local.json` is not part of
this gap: a session that carries Crew's tools either governs a Crew seed (authored or
shared) or excludes the project tier from its setting sources. Its checked-in `.claude/settings.json` is not part of
it either: it loads only after the owner's yes for that folder ("A folder's own settings
files wait for the owner's yes", above). The global file is the same hazard the "no gate on pre-approved calls"
section above describes, arriving through inherited config. Closing it means an
isolated config root, which is a separate change: it has to carry credentials
across (or CC cannot authenticate at all) while dropping exactly the `permissions`
keys that bypass the gate.

### A disposable session's transcript

The `claude` CLI keeps its own record of every session under that same config
root: `projects/<project>/<sid>.jsonl`, the sibling `projects/<project>/<sid>/`,
and `file-history/<sid>/`, where `<project>` is the session's resolved working
directory with every character that is not an ASCII letter or digit replaced by
`-`. Crew deletes those three paths wherever it deletes the kiro-cli replay log
(`agent_sdk/claude_transcripts.py`, `delete_claude_session_files`):

- an incognito or temporary chat's shutdown (`providers/acp_lifecycle.cleanup_session`,
  on `is_claude_backend`, off the loop, using the client's work directory), and
  every other caller of that method: a permanent session destroy and the
  lessons-draft export's throwaway session;
- the subagent tombstone prune (`subagent_persistence._cleanup_session_files_sync`
  for `PROVIDER_LABEL_CLAUDE`, using the gateway-recorded cleanup cwd);
- `spawn_release` (`ContinuationCoordinator._release_disk_sync`, reading the cwd
  from the trusted cleanup identity record), unless another run folder of the
  conversation records the session in the same project directory: it is then left
  to the prune of the last such folder ([subagent](subagent.md)).

The root is `CLAUDE_CONFIG_DIR`, else `~/.claude` (`claude_settings_sources.claude_config_dir`),
read in the gateway because the child inherits its environment. A session id that
is not a UUID, an empty cwd, a project name longer than the 200 characters the CLI
keeps verbatim, or a symlinked `projects`, `file-history`, project directory or
leaf deletes nothing and answers not done, so the prune keeps its retry record and
`spawn_release` answers `not_disposed`. A path that does not exist counts as
gone, so a session that left nothing behind answers done. When none of the three
existed, the cleanup logs one INFO record naming no session id and no path,
`claude transcript cleanup: nothing to delete`, which is how a reader tells a
miss from a delete. A persistent session's store is never touched, and nothing
is sent over the wire to delete the adapter's session.
Those checks are one private gate (`_session_targets`), which
`claude_session_paths` also goes through when the Storage report sizes a mapped
Claude chat's three paths, read only
([session-storage](session-storage.md#what-claude-code-keeps)).

### Standing rule

Unchanged by Claude Code becoming selectable: `agent.provider` stays
single-valued and **no provider selector is re-added**. The harness switch is
`agent.acp_backend`, and it is gated in exactly one place
(`resolve_selected_backend`).

### Clearing effort live

The adapter's `effort` select offers `default` beside the levels. A write of it
clears the adapter's flag layer, and the CLI then runs its own default for the
model. That is what a cold start with no slot level runs when Claude Code's own
settings name no level, so `clear_effort` writes `default`
(`EFFORT_CONFIG_OPTION_CLEAR_VALUES`) instead of asking the dashboard to reset the
session. `test/fixtures/acp_frames/claude/effort-clear-live.jsonl` is the evidence:
`high` and then `default` written on one 0.115.0 session, each read back. When those
settings do name one (`modelSettings.<model>.effortLevel`), the select's
`currentValue` names it at `session/new`, and a cold start runs it while a `default`
write runs the CLI's own default for the model. So the provider records that level
before its first effort write (`_started_effort`, `AcpProvider.harness_default_effort`)
and the clear writes it back on the model the session started on; any other model
keeps the `default` write. A session that did not advertise the value the clear writes,
or refused the write, keeps the reset, with the slot's level put back first. So does a
session with an inherited level (`agent.reasoning_effort`, a crew pin or a role effort, handed over by the
factory as `inherited_effort`): a cold start applies that level, not the adapter's
default. A slot clear (`every_model=True`) also drops the levels stored for models
the session ran before, so a fallback restore does not re-apply one; a refused
write puts them back. `test_claude_effort_live_clear.py` pins each outcome.

### The ultracode switch

claude-agent-acp (0.97.0 and later) advertises an `ultracode` option (dynamic
workflows on every task) in `configOptions`, only on a model that supports it, as an
`on`/`off` select. It changes how Claude Code plans work, not which tools run or how
they are approved, so it is, like Fast mode (below), a claude option beside `effort` and `model` that a
user may write (`ACP_BACKENDS_ULTRACODE_CONFIG_OPTION`; another harness's option of
the same id stays unread). `AcpProvider.ultracode_enabled` reads it live, so
`selection-capabilities` carries `ultracode` only while the session advertises it and
the model picker shows the switch only then. `POST /api/chat/slots/{slot}/ultracode`
writes it with `session/set_config_option` and answers the value the reply carries;
it refuses with 409 `ultracode_not_offered` when the session has no switch and
`turn_in_flight` while a turn runs or another holder (a channel turn) has the
session's turn lease, which the write itself holds until the reply; it answers
502 `ultracode_refused` when the adapter rejects the write, and persists
nothing: the switch is the adapter's per-session state, seeded from Claude
settings at session start.
`test_claude_ultracode_toggle.py` pins the read, the write and both 409s.

### The Fast mode switch

claude-agent-acp advertises a `fast` option ("Fast mode", faster responses from the
same model) as an `on`/`off` select in `configOptions` only while the model reports
`supportsFastMode`, and the switch works as the ultracode one does: it changes speed
and cost, not which tools run or how they are approved
(`ACP_BACKENDS_FAST_MODE_CONFIG_OPTION`; another harness's option of the same id stays
unread). `AcpProvider.fast_mode_enabled` reads it live and `set_fast_mode` writes it;
`selection-capabilities` carries `fast` only while the session advertises it, and the
model picker shows it below the ultracode switch (`SessionSwitchToggle`). `POST
/api/chat/slots/{slot}/fast` is the ultracode route's writer
(`slot_effort._write_session_switch`) with the `fast_` codes (409 `fast_not_offered`,
409 `turn_in_flight`, 502 `fast_refused`) and persists nothing.

The adapter advertises the switch even where the account or provider cannot serve it,
and when the SDK turns Fast mode off it sends a `config_option_update` (after a warning
`notice` if the user had it on); either way the reason is only in the option's
description. `AcpProvider.fast_mode_unavailable`
(`acp_model_effort.fast_mode_unavailable_reason`) reads that reason out of a switch
that reads off: any non-empty description other than
`FAST_MODE_AVAILABLE_DESCRIPTION` (a trailing period aside) is a reason, carried as
untrusted adapter text (redacted, cut to 300 characters, `""` past 1,200) in
`selection-capabilities` as `fast_unavailable`. The picker then draws the
switch disabled with the hint "Claude can't use Fast mode in this chat: <reason>.". A
switch that reads on is never blocked.

`test_claude_fast_mode_toggle.py` replays
`test/fixtures/acp_frames/claude/fast-mode.jsonl` and pins the read, the write, both
409s, the 502 of both switches and each description shape;
`ModelEffortDropdown.fastMode.test.tsx`, `ChatPane.pickerMenus.test.tsx` and
`ChatPage.composerDock.test.tsx` pin the disabled switch and its hint.

### The Auto mode switch

A claude session confirmed in `auto` (`_claude_confirmed_mode`: a requested `auto`
Crew applied, or one the session started in from the user's own Claude settings or
resumed in from its transcript; a
session on the shared runtime keeps no confirmed mode and gets none) gets an Auto
mode switch in the model picker, below the Fast mode switch, that reads on and only
turns off. `AcpProvider.auto_mode_enabled` answers `True` for such a session,
`False` once the user turned it off in this session
(`ClaudeAcpClient.claude_auto_mode_turned_off`, the `_claude_auto_mode_turned_off`
mark `leave_claude_auto_mode` sets after an answered move and every session start
clears in `_track_claude_starting_mode`), and `None` otherwise (another harness, a
session never in `auto`). So `selection-capabilities` carries `auto_mode: true` while
it is on, `auto_mode: false` after the move, and nothing otherwise; the picker keeps
the row in place after the move, off and disabled, its hint saying calls are now
approved here and the switch cannot be turned back on in this chat, until the session
restarts. `POST
/api/chat/slots/{slot}/auto-mode` with `{"enabled": false}` is the ultracode route's
writer (`slot_effort._write_session_switch`): it refuses with 409
`auto_mode_not_offered` when the session is not in `auto` and `turn_in_flight` while a
turn runs or another holder has the session's turn lease, which the move holds until
`session/set_mode` is answered, so a message sent meanwhile waits for it, and answers
`{"ok": true, "auto_mode": false}`; a repeat `{"enabled": false}` on a session already
off sends nothing and answers the same. The move is
`ClaudeAcpClient.leave_claude_auto_mode`, the model switch's move to `default`
(`_set_claude_pinned_mode_or_stop`): a refused or unanswered move stops the session
and the route answers 502 `auto_mode_refused`. It updates only the confirmed mode,
never `_permission_mode` or the settings seed, so a session that requested `auto` has
its later unasked calls recorded as `claude_unattributed`, not `claude_classifier`,
one that did not request it gets no further rows, and a restart or resume starts in the
operator's mode again, which shows the switch on again. `{"enabled": true}` is refused
with 400 `auto_mode_on_not_offered` before the session is read: the dashboard never moves
a live session into `auto`, `acceptEdits`, `bypassPermissions`, `dontAsk` or `plan`
([2026-11-12](../../decisions/2026-11-12-a-claude-code-chat-in-auto-mode-can-be-moved-to-default-between-replies.md)).
`test_claude_auto_mode_switch.py` pins the read's three states, the move, the repeat,
each refusal and the wait for the turn lease; `ModelEffortDropdown.autoMode.test.tsx`
and `ChatPane.pickerMenus.test.tsx` pin the switch at both render sites.

## Model registry

`src/kiro_crew/model_registry.json` is the shared model data source for
`model_registry.py` and `website/src/model_registry.json`.
`test_frontend_registry_matches_python_source` compares their parsed JSON, and
`website/src/providers/modelRegistry.ts` imports the frontend copy. The
per-entry `claude_code` provider IDs are registry mappings for the adapter's
advertised ids, not values accepted by `AgentConfig.provider`.

`model_registry._build_indices` indexes canonical keys, provider IDs, and
aliases. `from_provider_id` uses that index to recover a canonical key from an
advertised adapter ID. `TestModelRegistry.test_bare_advertised_ids_fold_to_canonical_key`
pins the bare-ID case.

`model_registry.available_models` and `display_list` sort default entries first
rather than trusting JSON object order. This is load-bearing because the adapter
uses the resulting allowlist when an automatic selection omits an explicit
model. `TestModelRegistry.test_the_claude_code_default_is_canonical` and
`TestModelRegistry.test_available_models_is_default_first` pin the default and
ordering behavior.

### Effort on the `default` pseudo-model

An unpinned claude session serves the head of the advertised list (the adapter's
`default` pseudo-model) or reports no model id at all. The registry and its name
heuristic recognise neither, so `ACP_BACKENDS_DEFAULT_PSEUDO_MODEL` (claude only)
makes `AcpProvider.supports_effort` answer there from the `effort` select the
adapter built for the model it serves: a level applies when that select offers any
value other than the adapter's own `default`. The same answer gates the start-time
push of a configured level (`_resolve_effort`, keyed on the served id, or on the
client's `auto` sentinel when no id is reported, the key `change_effort` writes) and
`change_effort`; the push still steps a level the model lacks down. Every concrete
id keeps the registry answer. Before the session reports, the composer's cold read
answers `effort_supported: null` for an `auto` or empty model on this harness.
`test_unpinned_effort_binding.py::TestClaudeDefaultPseudoModel` pins it.
