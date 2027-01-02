# Agent Spec Field Reference

The fields Kiro Crew reads or writes on an agent spec, what each one does, and
how that answer changes per backend.

Not a closed list, and deliberately not claimed as one: kiro-cli owns the schema,
Kiro Crew adds fields as features land, and an app or an edition can write one
this page has never seen. To check a field missing here, grep the spelling under
`src/kiro_crew/`; a field kiro-cli accepts but Kiro Crew ignores has no entry
below because there is nothing Crew-side to describe.

To check a spec before a session reads it, run `kirocrew agent validate [path]`.
It needs no gateway or kiro-cli and prints one line per problem
(`<file>: <field>: <message>`), exiting 1 when there is any: an unlisted top-level
field, a field of the wrong shape, a malformed `tools` or `allowedTools` entry, and
a JSON spec that sets both `includeMcpJson` and `useLegacyMcpJson`, which kiro-cli
drops. Whether an `@server` ref names a server a session can reach depends on the backend,
so `kirocrew doctor` checks that per backend instead. `path` is a spec file or a
directory of specs; with no
path it checks the user-level agents directory. `--allow-unknown-fields` skips the
unlisted-field check for a kiro-cli newer than this release's table, and
`--print-schema` prints the JSON Schema built from that same table
(`src/kiro_crew/agent_spec_schema.py`, `FIELDS`), which a spec can name in its
`$schema` field.

**How to read every statement here.** Each one is what the cited symbol does on
`main` today, not a guarantee across versions, backends or spec types. Where a
sentence says "never" or "only", a single named reader backs it and that reader is
cited; where behaviour varies by backend the per-surface table is the answer, and
where it varies by harness [How the other backends consume a
spec](#how-the-other-backends-consume-a-spec) is. This page is a pointer into the
code, not a contract the code is held to — if the two disagree, the code is right
and this page is stale.

This is the field table [Agents & Configuration](agents.md) and the
[agent host contract](../../../docs/system-specs/modules/agent-host-contract.md)
do not have. Read `agents.md` first for how to create, switch and map skills onto
an agent; read the host contract for how each ACP harness differs as a whole.
This page only answers "what does this key do".

Citations name a file and a symbol rather than a line number: line numbers rot on
the next refactor and the repository's own docs lint rejects them.

## The two forms

One spec, two serializations. `src/kiro_crew/agent_spec_format.py` is the single
parser for both, so every scan sees the same dict shape.

| | JSON | Markdown |
|---|---|---|
| Path | `~/.kiro/agents/<name>.json` | `~/.kiro/agents/<name>.md` |
| Fields | the JSON object | YAML frontmatter, JSON-shaped only |
| Prompt | the `prompt` field | the body; frontmatter `prompt` only when the body is empty |
| Twin resolution | wins | dropped, with a gateway warning |

`parse_markdown_spec` normalizes the frontmatter to the JSON shape: a
comma-separated `tools: read, write` becomes `["read", "write"]`, and a value
with no JSON form (`!!binary`, a YAML alias, a non-string key, `.inf`) makes the
file unreadable as a spec. The rest of this page uses the JSON spelling; a
frontmatter key of the same name behaves identically.

## Who reads a spec

This is the axis every per-field answer hangs off, and it is two-dimensional.
`agent.provider` picks the seam; `agent.acp_backend` picks the harness the ACP
seam spawned (`src/kiro_crew/agent_sdk/provider_identity.py`,
`src/kiro_crew/agent_sdk/backend_identity.py`).

| Surface | Config | How the spec reaches it | Consequence |
|---|---|---|---|
| kiro-cli | the removed Kiro CLI harness; a stored `acp_backend="kiro"` now reads as KAS | no session reaches it. Its code (kiro-cli opens the file itself, named by `--agent <name>` on the spawn argv, `src/kiro_crew/acp/client_start.py`, `_spawn`) remains until it is deleted | the kiro-cli notes below describe that harness, which no chat runs |
| KAS | `provider=acp`, `acp_backend="kas"` (also the default when absent or `""`, and what a stored `"kiro"` reads as) | Crew parses it and projects it onto `_meta.kiro.customAgents` (`src/kiro_crew/acp/kas_agents.py`, `to_client_custom_agent`) | only fields with a wire slot survive |
| Claude Code seam | `provider=claude_code` | not at all — nothing reads the spec | Crew injects the spec's effect into context itself (the `is_cc` branches) |
| claude-agent-acp harness | `acp_backend="claude"` | not as a spec file — Crew projects field by field | `providers/mirrors/claude_code.py` is the per-field ruling; [How the other backends consume a spec](#how-the-other-backends-consume-a-spec) is the table |

These rows are different surfaces, not different backends.
`src/kiro_crew/agent_sdk/backends.py` names twelve (`""`, `kas`, `claude`, `codex`,
`opencode`, `pi`, `goose`, `deepseek`, `copilot`, `strands`, `antigravity`, `mimocode`),
and only `kas` reads the markdown form (`ACP_BACKENDS_MARKDOWN_AGENT_SPECS`).
[How the other backends consume a spec](#how-the-other-backends-consume-a-spec)
below is what happens to the other nine.

These two are separate rows because they are separate axes, and only one is
dormant. `provider=claude_code` is dormant in the public build, whose config
schema admits only `acp` (`provider_identity.py`); the `is_cc` branches in
`src/kiro_crew/context_assembly/` are what remain of it, and they are what make the
`resources` field mean two different things (see below). `acp_backend="claude"`
is the harness and is a different matter: `resolve_selected_backend` accepts it,
so the public build can select it, and its field-by-field ruling is recorded in
`src/kiro_crew/providers/mirrors/claude_code.py`. Neither axis implies the other
(`backend_identity.py`).

kiro-cli validates the file with serde `deny_unknown_fields` and silently falls
back to the default agent on any key it does not know — `--agent <name>` resolves
to the default with only a stderr line. That is why Crew's own per-agent
bookkeeping lives in a sidecar instead (`src/kiro_crew/agent_state.py`), and why
you cannot add your own keys to a spec.

## How the other backends consume a spec

The nine backends missing from the table above — `codex`, `opencode`, `goose`,
`pi`, `deepseek`, `copilot`, `strands`, `antigravity` and `mimocode` — receive **no agent definition in any shape**: no
`--agent`, and no spec written anywhere, so nothing reads a spec AS a spec
there. That is not the same as receiving nothing. On most of them individual
fields still arrive, one at a time, through whichever channel that harness reads
— a `session/new` parameter, a `session/set_config_option` call after it, or one
environment variable. The `acp_backend="claude"` row above is another harness
answered the same way, and `src/kiro_crew/providers/mirrors/` is where these
answers are recorded.

Four cases, and the difference between them is the whole answer:

- **kiro-cli reads the file itself.** `--agent <name>` on the spawn argv
  (`acp/client_start.py`, `_spawn`); Crew projects nothing. `registry.py` records it
  as kind `native`.
- **KAS gets a wire projection.** Crew parses the spec and sends it as
  `_meta.kiro.customAgents` (`acp/kas_agents.py`, `to_client_custom_agent`).
  Kind `external`: a real projection down a real channel whose code has not yet
  moved into the mirrors folder. When the agent mounts `use_subagent` (or
  `@builtin`, `@subagent` or `*`), the batch also carries each agent its
  `toolsSettings.subagent.availableAgents` names, projected the same way (of the
  entries the spawn gate keeps, every agent named outright, and at most 8
  of the agents a `*` pattern matches, up to 50 agents with the chat's own;
  none when the agent's entry carries the bare deny-all `subagent` rule the
  translation writes for a list too long for one rule), because
  KAS's sub-agent tool finds a name only among the agents its session
  registers and does not load a spec written for kiro-cli from disk. One it
  cannot carry is named in the
  session-start notice: a name no spec declares; Kiro Crew's own agents
  (`kirocrew-worker` included); an agent with a `denyByDefault` or
  `fallbackAction: "deny"` allowlist, a granted tool beside `deniedCommands` or
  write `deniedPaths`, a `web_fetch.blocked` entry KAS cannot carry as a host
  deny, or its own `preToolUse` hooks, which Crew's gate applies
  only to the agent a chat runs (an agent with `preToolUse` hooks is carried
  when its file and the chat's own agent file are both in `~/.kiro/agents/`,
  not a project's `.kiro/agents/`, and the chat's own agent file has each of
  them as the same entry, with the
  same matcher, command, timeout and output cap, in the same order, and the
  agent has no other kind of hook: the chat then runs them on its calls too;
  see [Subagents](subagents.md#an-agent-that-cant-be-used-from-this-chat));
  an agent that declares a Kiro Crew server (such
  as `kirocrew-core`) the chat's own agent does not load; an agent that sets up a
  pooled MCP server (one the MCP gateway shares) differently from the chat's own
  agent, or that the chat's own agent does not declare, since every agent in the
  chat gets the chat's own agent's copy; and, in a remote
  workspace, an agent whose own shell or file rules the workspace cannot enforce
  (`acp/kas_subagent_targets.py`). A Kiro Crew server both agents load, and a
  pooled server both set up alike, reach the sub-agent as the chat's own copy.
  With no `availableAgents`, Kiro Crew registers no agent and KAS uses the agents
  it loads itself. The notice then names only an agent your `tools` name as
  `subagent/<name>`, kiro-cli's own way to list a sub-agent, when that agent's
  file is one KAS does not load (`allowedTools` or `toolsSettings` and no
  `permissions` block), or when it is one of KAS's two bundled agents that Kiro
  Crew denies to an agent that leaves out built-in tools. An agent that names no
  sub-agent either way gets no such notice.
  Kiro Crew's own agents (the ones it writes a file for, such as `kirocrew-worker`)
  can never be run as a KAS sub-agent, listed or not. An agent whose
  `excludedTools` name the sub-agent tool (`use_subagent`, `subagent`,
  `invoke_sub_agent`, or a tag or pattern that covers it, such as `@builtin`)
  starts no KAS sub-agent at all: KAS also gives an agent one `subagent_<name>`
  tool per agent it knows, which the exclusion alone would leave, so Kiro Crew
  refuses those too. With the "KAS sub-agents" feature preview on, a dashboard
  chat on your own agent reads two such files as kiro-cli does and says so when it
  starts: `tools: ["*"]` excluding `use_subagent` and `invoke_sub_agent` keeps the
  `subagent_<name>` tools, and `tools: ["*"]` excluding `subagent` keeps
  `invoke_sub_agent`. Exclude `invoke_sub_agent` and `subagent_*` together to
  remove them all. A sub-agent is held to the
  chat's own agent's shell and write allowlists and `deniedCommands`, and gets none
  of its grants (only the built-in `kirocrew-helper` is judged as the chat's own
  agent is, grants included). The chat's own agent's `postToolUse` hooks run on a sub-agent's
  finished calls too. With the "KAS sub-agents" feature preview on (Settings >
  Developer > Feature previews, off by default) a KAS chat on any agent Kiro Crew
  ships or builds (not a conductor's own chat or a Bot's own thread) reaches Kiro
  Crew's built-in `kirocrew-helper` in place of `spawn_run` (a copy of the chat's
  own agent under its rules, with none of Kiro Crew's own servers and no
  sub-agent tool), and your own agents, up to 8 in name order, under the
  same rules as a listed agent above: one with a `denyByDefault` or
  `fallbackAction: "deny"` allowlist, a granted tool beside write `deniedPaths` or
  beside a `deniedCommands` entry the engine cannot hold as a rule, a
  `web_fetch.blocked` entry that names a whole address rather than a host (only
  Kiro Crew refuses those, and only for the agent a chat runs), or its own
  `preToolUse` hooks is left out, and so are the
  engine's bundled agents. There your agent runs with its own `tools`, its own
  MCP servers and its own deny rules, on its own `model` (the chat's model when
  the file names none or one the engine does not serve), with no Kiro Crew server. The chat agent's grants answer its calls and
  its own `allowedTools` and allow rules answer nothing, as in kiro-cli; a tool of
  an MCP server follows the chat agent's rule only when both files set that
  server up identically (a bare `command` both files name counts, and the two
  then run one server), and is asked for otherwise, as is a server with its own
  `env` values or `headers`. On an engine that does not name the
  asking sub-agent every call of it is asked for. An agent the tool leaves out
  still starts with `spawn_run`. On or off, your own agents keep exactly what
  their file says when a chat runs them.
  A server the sub-agent's own agent file turns off (`"disabled": true`) stays
  off for the sub-agent, even when the chat's own agent loads it.
  A sub-agent runs inside the chat's turn, so the chat's own agent's
  `preToolUse` hooks run on its calls too, and it auto-approves nothing they
  cover. A `preToolUse` hook added later (on the Hooks page, in `~/.kiro/hooks`
  or in the chat's agent) restarts the chat's session before its next turn when
  the sub-agent auto-approves what the hook covers, as it does for the chat's
  own agent. The sub-agent's MCP servers get your ssh-agent socket when the
  chat's own agent's servers do.
- **The nine MIRRORED harnesses get individual fields, decided one by one.**
  `claude`, `codex`, `opencode`, `goose`, `deepseek`, `copilot`, `strands`, `antigravity` and `mimocode`. Crew reads the spec and a mirror
  rules on each field. `providers/mirrors/base.py` is the vocabulary: `Concern`
  is the closed list of things a spec expresses, so adding one obliges every
  backend to answer it; `Disposition` is the four answers (`delivered`,
  `translated`, `no-channel`, `withheld`); and `AgentConfigMirror.rulings` is
  abstract, so a new backend cannot inherit silence.
- **`pi` has no mirror, so its spec fields have no field-by-field ruling.**
  The spec's own `mcpServers` and per-tool deny set reach the session through Crew's
  gate extension, beside the broker stubs. Its card names `autoApprove`,
  `permissions.defaultMode`, `availableModels` and `hooks` as not sent, since no
  route carries them. `model` still reaches it through
  `session/set_config_option` (`agent_sdk/backends_models.py`,
  `ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION`), and `prompt` arrives as ordinary
  context text. `registry.py` records this as `broker-only`: `MIRRORS` contains
  the nine harnesses above, while `PROJECTIONS` records all twelve backends.

**Where the mirror runs.** At session establishment, on both ACP seams, over the
shared translation in `acp/session_mcp.py` (`session_mcp_projection`):

| Seam | Entry point | What it does |
|---|---|---|
| the runtime | `acp/runtime_session_setup.py`, `AcpRuntime._mirrored_session_mcp` | called only when `has_mirror` says so — a synchronous registry read at the call site, not an await that returns nothing, so kiro-cli's own construction gains no step. Runs the projection off the event loop and hands the pooled broker stubs down as `stub_elements` |
| the client | `acp/client_mcp_array.py`, `AcpClient._resolve_session_mcp_servers` | the same projection, resolved on the spawn path because it blocks on the spec read, then cached; `_session_mcp_servers` serves the shared `session/new` call site from that cache |

Both call `AgentConfigMirror.session_projection` rather than `session_params`,
because one spec parse CAN produce two things and only one of them is wire data:
the `mcpServers` array, and the `(server, tool)` pairs the client refuses itself
when the harness asks permission for them (`acp/client_permissions.py`,
`_deny_spec_disabled_tool`). Only `codex.py` fills that second half —
`claude_code.py` puts its deny rules in the settings file instead,
`opencode.py` hands its rules back as `harness_deny_rules` for the client to seed
into the harness's own `permission` config, and `goose.py`, `deepseek.py`,
`copilot.py`, `strands.py` and `antigravity.py` return an empty deny set and name the
pairs in `hidden_tools`, which Crew's relay keeps out of the harness's reach
(`acp/mcp_relay_launch.py`). A
mirrored backend's broker stubs are placed by the mirror rather than
appended afterwards: `AcpClient._pooled_mcp_servers` is inert for a mirror.
That way a single withhold rule covers the whole array instead of an unnarrowed
append re-adding what the projection withheld.

### Per-harness rulings

Derived from each mirror's own `rulings()`, which is the record a test asserts
against. Cells are kept to a phrase; the qualifiers that matter are numbered
underneath.

| Harness (`acp_backend`) | Mirror | Delivered | Translated | Not delivered, with the class |
|---|---|---|---|---|
| `claude` | `claude_code.py` | `mcpServers` [1]; `availableModels`, `permissions.defaultMode`, in `settings.local.json` [2]; `model` over `session/set_config_option` | `tools` → the array's allowlist [3], and the session's `tools` option of built-ins for an agent Crew does not write (below the table); `disabledTools` → `permissions.deny` rules (`mcp__<server>__<tool>`, each name written as Claude Code writes it, any character outside `[A-Za-z0-9_-]` as `_`), so a narrowed server stays MOUNTED; an `excludedTools` entry `@builtin/<Name>` naming a Claude Code built-in as Claude Code spells it (a plain name, letters, digits and `_`, starting with a capital letter: `@builtin/Workflow`) → a bare `<Name>` rule there, so that one Claude Code built-in is off and the others stay | `autoApprove` — gate-preserving; `prompt` — context-instead, and outside a Bot's session also `_meta.systemPrompt` for a named agent, filled as the block renders it ([claude-code-provider](../../../docs/system-specs/modules/claude-code-provider.md)); `resources` — no-reader [6]; `hooks` — no channel; `toolsSettings` — no channel [11] |
| `codex` | `codex.py` | `mcpServers`, narrowed three ways [4]; `model` [5] | `tools` → the array's allowlist [3]; `disabledTools` → hidden by Crew's relay, server kept mounted; on Crew's control plane the call is refused instead [7] | `availableModels` — harness-owns-the-vocabulary; `permissions.defaultMode` — fixed-by-governance (`mode=read-only`); `autoApprove` — gate-preserving; `prompt` — context-instead; `resources` — no-reader [6]; `hooks` — no channel; `toolsSettings` — no channel [11] |
| `opencode` | `opencode.py` | `mcpServers`, no transport filter; `model` [5] | `tools` → the array's allowlist [3]; `disabledTools` → a `deny` rule in the seeded `permission` config, server kept mounted; withheld whole only when a lower config source outranks the rule [7]; `hooks` → fired by Crew's turn loop | as `codex` except `hooks`, with `permissions.defaultMode` fixed at `ask` and read back off the harness's own resolved config |
| `mimocode` | `mimocode.py` (its own projection, the same rules as `opencode`) | as `opencode` | as `opencode`, except `hooks` | as `opencode`, with the config seeded through `MIMOCODE_CONFIG_CONTENT` and read back from `mimo debug config`; `hooks` — withheld, because some of the harness's own tools never ask, so a hook fired from the permission request would miss them; `resources` and `toolsSettings` — withheld |
| `goose` | `goose.py` | `mcpServers`, the one channel measured as a round trip rather than as an accepted element; `model` [5] | `tools` → the array's allowlist [3]; `disabledTools` → hidden by Crew's relay, server kept mounted [7]; `hooks` → fired by Crew's turn loop | as `codex` except `hooks`, with `permissions.defaultMode` carried as `GOOSE_MODE` in the child's environment |
| `copilot` | `copilot.py` | `mcpServers` (with stdio also carried in its launch file); the harness-advertised model choice | `tools` → the array's allowlist [3]; `disabledTools` → hidden by Crew's relay, server kept mounted [7] | `permissions.defaultMode` → fixed by `allow_all=off`; `prompt`, `resources`, `autoApprove` and `hooks` withheld |
| `antigravity` | `antigravity.py` | `mcpServers` through the session array; `model` and `thinking_level` config options | `tools` → the array's allowlist [3]; `disabledTools` → hidden by Crew's relay, server kept mounted [7] | `permissions.defaultMode` → fixed by `mode=default`; `prompt`, `resources`, `autoApprove` withheld; `hooks` — no channel: Crew's turn loop fires every event but `preToolUse`, because file reads run without a permission request; `toolsSettings` — no channel [11] |
| `pi` | none | `mcpServers` through the gate extension's handoff file [8] | `tools` → the handoff's allowlist [3]; `disabledTools` → `hidden` there [8] | the rest of the spec — kind `broker-only`; `model` and `prompt` still arrive [9] |
| `deepseek` | `deepseek.py` | `mcpServers` through the session array; `model` through the lane profile before `session/new` | `tools` → the array's allowlist [3]; `disabledTools` → hidden by Crew's relay, server kept mounted [7] | `availableModels`, `autoApprove`, `permissions.defaultMode`, `prompt`, `resources` and `hooks` withheld |
| `mistral-vibe` | none | — | — | no projection of the spec — kind `broker-only` [8]; the `session/new` array itself is the channel (vibe-acp hands it to the session as `SessionOptions.mcp_servers`), so Crew's pooled broker stubs are mounted, but the spec's own servers and per-tool deny set are not; `model` and `prompt` still arrive [9] |
| `strands` | `strands.py` | `mcpServers`, by the `--mcp-config` launch file, never the wire [10]; `model`, as the `--model` launch argument [10] | `tools` → the array's allowlist [3]; `disabledTools` → hidden by Crew's relay, server kept mounted [7]; `hooks` → fired by Crew's turn loop | `availableModels` — no vocabulary advertised; `autoApprove` and `permissions.defaultMode` — gate-preserving (Crew's gate module asks for every call); `prompt` — context-instead [10]; `resources` — no-reader [6]; `toolsSettings` — no channel [11] |

**An empty `tools` list is a second, stronger case of the "allowlist" row.** `tools:
[]` reads as "mount nothing" for the MCP array on every mirror, same as any other
allowlist -- but it does NOT, by itself, stop the harness's own native tools
(claude-agent-acp's Bash/Read/Write, for instance): those are outside the array
entirely. Every mirrored backend carries a second signal from the same spec
parse, `SessionMcpProjection.zero_tools` (true only for an explicit `[]`, not a
missing key), and `opencode`, `goose`, `deepseek` and `strands` close the gap on it:
`AcpClient._deny_zero_tools` refuses EVERY permission request on such a session
-- MCP or native -- and the refusal runs only on `AcpClient` sessions of a
backend that answers `SessionCapabilities.honors_zero_tool_ban` (an enforced
routing, `tool_gate.ENFORCED_ROUTINGS`, plus something that computes
`zero_tools`). `pi` has no mirror, but its array is composed by Crew
(`AcpClient._mirrorless_member_mounts`), which reads `zero_tools` from the same
spec parse; and pi's gate extension raises `session/request_permission` for
every tool call, so the same refusal closes the gap there. `claude`'s
routing (`Routing.SEEDED_SETTINGS`) is declared but not enforced by this core, and
an inherited `~/.claude` pre-approval can skip `session/request_permission`
entirely, so claude closes the gap before any call exists: a session whose
`zero_tools` holds is started with `_meta.claudeCode.options.tools` empty (no
built-in is mounted), `strictMcpConfig` (no user, project or plugin server) and
bypass off, an empty wire array is required, and an adapter below the
session-options floor is stopped before its first prompt. A NON-empty `tools`
list (one without `*`, `@builtin`, `@builtin/` or `@builtin/*`) of an agent whose
spec Crew does not write (a user's agent, an app's `<app>--<agent>`) limits
claude's built-ins too: the session's `_meta.claudeCode.options.tools` lists only
the built-ins of the kiro-cli tools it grants, read through the Bot worker's table
(`agent_sdk/claude_worker_tools.claude_agent_builtin_tools`: `fs_read` → `Read` and
`Glob`, since kiro-cli's `fs_read` also lists a directory; `grep` → `Grep`; `glob` →
`Glob`; `fs_write` → `Write`, `Edit`, `MultiEdit`, `NotebookEdit`; `execute_bash` →
`Bash`, `Monitor`, `PowerShell`, `TaskStop`; `web_fetch`, `web_search`;
`use_subagent` → `Task`, `Agent`; tags such as `read` and `shell` select their
tools), plus `ToolSearch`, which loads the MCP tools claude defers. An entry no
row covers (`@server`, `use_aws`, `code`, `todo_list`) grants no built-in, and
nothing is refused. Every built-in outside that table (`TodoWrite`,
`AskUserQuestion`, `Skill`, `ExitPlanMode`, ...) is withheld from such an agent, as
from a narrowed Bot worker. A list that grants every row limits nothing. Like a
zero-tool session, such a session is stopped before its first prompt on an
adapter below the session-options floor. Side Chat keeps its own read-only shape:
it is the one session shape the list does not narrow. A new claude chat session
of such an agent, and a sub-agent's first prompt on a fresh session and the
gateway log, get a notice when its `model` pin is not a Claude Code id and so is
not applied (`agent_sdk/spec_builtin_tools.py`). `codex` is served by
`AcpRuntime` / `AcpSessionHandle` rather than `AcpClient`. The runtime copies
`zero_tools` onto the handle on `session/new` and `session/load`, and
`AcpSessionHandle._deny_zero_tools` refuses EVERY permission request on such a
session: a command, a file change, an MCP call and a native child's request.
The refusal comes before any hook, trust grant or auto-approve can answer the
request. On codex the ban is partial. In `mode=read-only` codex-acp asks nothing
before a passive read, a hosted web search or a command its sandbox allows, so
those calls still run.
codex also starts the MCP servers in your own Codex `config.toml`, whatever Crew
mounts, and runs a tool of theirs without asking when codex approves it itself
(`readOnlyHint`, `default_tools_approval_mode` or a trusted entry).
A new codex session with `tools: []` gets a notice that says so, and codex is
not in `ACP_BACKENDS_HONOR_ZERO_TOOL_BAN`.
`mimocode` is mirrored and enforced like `opencode`, but the refusal does not run on
its sessions: some of MiMo Code's own tools (`memory`, `history`, `task`) never send
a permission request, so no refusal could make `tools: []` hold
(`ACP_BACKENDS_UNASKED_NATIVE_TOOLS`, subtracted from
`ACP_BACKENDS_HONOR_ZERO_TOOL_BAN`). A call that asks is judged like any other, so an
agent spec relying on `tools: []` on mimocode is not enforced; the pool does not run
on it. `antigravity` is subtracted the same way: under the `default` mode Crew writes,
its file reads run without a permission request. `mistral-vibe` has no zero-tools
capture either, so it stays out of `ACP_BACKENDS_HONOR_ZERO_TOOL_BAN` and the pool
does not run on it.

The knowledge and research pool spawns zero-tool agents and does not rely on the
native ban alone. On kiro-cli, `--agent` resolves against the project checkout
before the user directory, so a project-level spec of the same name that carries
tools shadows the installed zero-tool one. At worker start the pool confirms the
ban (`AcpClient.effective_spec_declares_zero_tools`) and refuses to run when it
cannot. With a prepared projection the harness is launched through `--agent` as the
alias the projection published under the user-level agents directory, so two things
must declare `tools: []`: the projected view the session prepared before the spawn,
and the published alias file, read after start because it is the file kiro-cli loads.
The view is judged because the skill projection appends the skill-search tool to a
spec that carries `skill://` resources. The authored spec is not read on this branch,
so an edit to it after the view was prepared cannot change the answer. With no
prepared projection (the `agent.native_skill_projection: false` /
`KIROCREW_NATIVE_SKILL_PROJECTION=0` rollback, or an alias
that could not be taken) the harness loads the named spec itself, so the authored
spec, resolved project checkout first (`AcpClient.authored_spec_declares_zero_tools`),
is read before the spawn and again after start, and both reads must declare
`tools: []`. On either branch the read after start narrows a change to the file the
harness loads but cannot close one made and restored inside the spawn window.

"Declares `tools: []`" in this check means mounts nothing (`acp.client_mcp_array.spec_is_toolless`):
`tools` is an empty list, `allowedTools`, `mcpServers`, `hooks`, `permissions` and
`toolsSettings` are absent or empty, `includePowers` is absent or `false`, and
`includeMcpJson` is exactly `false`. The same check gates every `deny_all_tools` channel
turn on `kirocrew-guest` and every `kirocrew-lite` background turn on a backend routed
through the agent spec; either is refused, and its session reset, when the spec on disk
mounts anything. When the read before the spawn refuses a `kirocrew-lite` turn, the
background helper first rewrites an existing `kirocrew-lite.json` that is not its template
(`agent_materialization/service_agents.py:repair_lite_agent_spec`) and reads it again.
Only the read before that rewrite counts as the pre-spawn read. The `_bg` and
`_consolidate` sessions are reset after the rewrite, each reset bounded as the guest
repair's are (`agent.reset_after_spec_repair`). Without a prepared projection the turn
that triggered the rewrite is refused too. On any backend, a session whose check was
cancelled or whose reset failed or timed out is refused and reset on its next turn. A
missing file is not created.

On KAS, Crew sends `kirocrew-lite` itself, and it always sends its own template
(`agent_materialization/service_agents.py:lite_spec_for_kas`), never the file: whatever
another program writes into `kirocrew-lite.json` (a server, a grant, a hook, a permission
rule), and a file that is missing or cannot be read, never reaches a KAS session. Both
checks judge that template, so the turn runs and the file is not rewritten. On KAS the hooks
Crew fires itself for `kirocrew-lite` are read from that template too, so it fires none;
on every other harness the session runs the file, so they are read from the file. Session
broker stubs the template does not mount are withdrawn. The template also lists KAS's own
loader tools (`load_resource`, `tool_load`, `tool_call`;
`agent_sdk.tool_search.KAS_ENGINE_LOADER_TOOLS`) in `excludedTools`: KAS gives them to every
session whatever `tools` names and only an exclusion takes them away, and lite mounts nothing
for them to load, so a background one-liner is sent no tool definition. The kiro-cli template
and the file carry no `excludedTools`.
kiro-cli loads the file on disk, so there anything in it is refused as before.

1. Delivered ONLY when Crew governs the session's permission surface
   (`_permission_surface_governed` in `acp/client_class.py`): Crew authored
   `<work_dir>/.claude/settings.local.json`, validated that file's current bytes
   as a byte-identical live sibling seed, or left a project-owned copy out of the
   session's setting sources. That file is this session's permission surface, and
   a tool Crew cannot gate is not handed to the session at all — so a project copy
   Crew neither validated nor excluded gets no Crew MCP tools rather than
   ungoverned ones. The array is otherwise the only
   channel Crew has onto this session's MCP surface, because the adapter reads no
   agent file; what the harness mounts from its own configuration sits beside it.
2. Written from the SESSION and from Crew's model registry, not copied out of the
   spec. Which is why no mirrored harness honours a spec-REQUESTED permission
   mode: `claude` is delivering the mode the session asked for, not the one the
   agent file did.
3. The allowlist matches on server NAME (`acp/session_mcp.py`,
   `ToolsAllowlist.grants`), so an `@server/tool` grant narrows to one tool on
   kiro-cli and mounts the WHOLE server on every mirror — the tool inventory is
   not knowable without connecting. Every mirror records this residual. A missing
   or non-list `tools` is an EMPTY allowlist, not "no filter".
4. Unadvertised transports dropped (`drop_unadvertised_transports`), narrowed
   third-party servers omitted, and Crew's own control plane rebuilt carrying
   this session's identity — codex-rs `env_clear()`s its stdio children, so
   nothing reaches them by inheritance.
5. Not through the mirror: pushed with `session/set_config_option` after
   `session/new` (on `goose`, from the provider and model selects the harness
   advertises there).
6. `claude`, `codex` and `opencode` give this field the shared `no-reader`
   reason (`RESOURCES_NO_READER`); `goose` rules it `withheld` too, with a reason
   saying no channel is advertised for them. See the note
   below the table.
7. Every mirror keeps a narrowed server mounted, Crew's own included. `codex`
   refuses a control-plane call at the permission request
   (`AcpClient._deny_spec_disabled_tool`); `opencode` hides the tool with a
   `deny` rule in its own `permission` config. Everywhere else the server starts
   through Crew's relay (`acp/mcp_relay_launch.py`), which leaves the tool out of the
   server's list and answers a call that names it. An entry that is a pattern the relay
   cannot match (a character class, `**`) withholds its server whole instead.
8. `pi` accepts the array, stores it on its session state and never hands it to
   the pi process, so Crew's gate extension carries the same servers in through a
   per-session handoff file. A `disabledTools` entry binds
   there: a server pi is handed with a tool switched off (in the spec or in
   `~/.kiro/settings/mcp.json`) carries that tool as `hidden` in its pi
   `toolExposure`, so pi neither declares it nor lets a call reach it. pi matches
   only `*`, so an entry with `?` or a character class withholds the server whole.
   `deepseek` mounts stdio elements
   from its mirror's array, including the spec servers that survive the allowlist
   and whole-server deny rules (`providers/mirrors/deepseek.py`).
   `mistral-vibe` consumes the `session/new` array itself, so the shared gateway's
   pooled broker stubs are mounted there too — just not the servers its own spec
   declares, and not its per-tool deny set.
9. "No mirror" is not "nothing from the spec". `pi` takes its model through
   `session/set_config_option` after `session/new`
   (`agent_sdk/backends_models.py`, `ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION`).
   `deepseek` also supports that model-switch channel, while its mirror declares
   the initial model delivered by the lane profile before `session/new`.
   `mistral-vibe` is in that frozenset too, on the same channel.
   `prompt` arrives as context text on both (`build_message`
   appends the `[AGENT SYSTEM PROMPT]` block for a custom agent on every harness
   that does not already hold the prompt). The mirror decides DeepSeek's MCP
   surface; Pi has none.
10. `strands` runs the Strands CLI in its Python-project ACP mode, which refuses a
   non-empty `session/new` or `session/load` `mcpServers` array. So the mirror's
   array is written to an owner-only `--mcp-config` file the CLI reads at start,
   removed once `initialize` answers, and nothing is spliced onto the wire
   (`acp/harness/strands.py`). The CLI's own discovery of other tools' MCP and
   skill files (`~/.kiro/settings/mcp.json`, `~/.claude.json` and the rest) is off
   for the child, so that file is the whole MCP set. The model is a launch argument
   because this mode has no ACP model channel. With no chat model, `agent.strands_provider`
   (default `bedrock`) and `agent.strands_model` (default `auto`, which passes no `--model`)
   decide it: `--model <provider>/<model>`. The spec's `prompt` is not sent as
   the `_meta` `strands/agent-definition` instructions: those replace the project's
   own system prompt, and the prompt already arrives as the `[AGENT SYSTEM PROMPT]`
   block.
11. kiro-cli's per-tool settings (`shell.denyByDefault` with `allowedCommands`,
   the write allowlist, `deniedPaths`, `web_fetch.blocked`) have no field on any
   mirrored harness, and Crew's gate tiers that apply them on KAS
   (`spec-shell-allowlist`, `spec-write-allowlist`) are fed the shell and write
   allowlists on `claude`, `opencode` and `goose` alone (`ACP_BACKENDS_CREW_ENFORCES_SPEC_TOOLS_SETTINGS`),
   so elsewhere the field is applied nowhere. The other exception is
   `subagent.availableAgents`, which Crew's spawn gate reads from the parent's
   spec on every backend (the `toolsSettings` row). Every mirror says so:
   `no-channel` on `claude`, `codex`, `opencode`, `goose`, `strands` and
   `antigravity`, naming those tiers as the channel, and `withheld` on `copilot`,
   `deepseek` and `mimocode`. A new
   chat session whose spec sets it gets one notice naming what goes unapplied:
   `toolsSettings` whole, or each entry other than a declared
   `subagent.availableAgents` and, on `claude`, `opencode` and `goose`, the allowlist keys the gate applies
   (`denyByDefault` with `allowedCommands`, `fallbackAction: "deny"` with
   `allowedPaths`), which no notice names
   (`src/kiro_crew/agent_sdk/tools_settings_reach.py`;
   `spec_tools_settings_applied_nowhere` in `src/kiro_crew/agent_sdk/spec_hooks.py`
   on a backend Crew does not fire spec hooks on, and the spec-key notice on
   `goose`, `opencode` and `strands`). `pi` has no mirror and gets no row.

**No mirrored harness READS `resources`, and the two URI schemes under that one
key survive that differently.** Neither is loaded natively: the harness is not
kiro-cli and is handed no spec. A mapped `skill://` still ARRIVES, as
context rather than as config — `context.py`'s `_skills_injection_plan` returns
`bool(globs) or not is_custom`, with no backend condition, so Crew injects the
mapped set on every backend, as a bounded directory plus each `always: true`
body. The `file://` steering
load runs on five of them only: it is gated on `ACP_BACKENDS_CREW_LOADS_SPEC_STEERING`,
asked by provider label through `crew_loads_spec_steering(provider_type)`. The
members are the `claude` `acp_backend` (its provider label is `claude_code`),
`codex`, `opencode`, `pi` and `antigravity`. No other harness gets the load. On
`codex`, `opencode` and `pi` the load leaves out the project's `AGENTS.md`,
because each reads that file from its working directory
(`ACP_BACKENDS_NATIVE_PROJECT_AGENTS_MD`). On `claude` it leaves the file out only
while the session loads the project's memory files (its envelope sent no
`settingSources`) and the project's `CLAUDE.md` or `.claude/CLAUDE.md` links to it or
directly `@`-imports it, and it leaves out each file that is also directly in
`~/.claude/rules` and that the session loads whole from there. `claude_code.py`, `codex.py` and `opencode.py` give `withheld`
the shared reason `RESOURCES_NO_READER` (`providers/mirrors/base.py`), which opens
with this page's class name, `no-reader`; `goose.py`'s reason says no channel is
advertised for them. A new session of a custom agent on a backend whose mirror
rules `resources` `withheld` or `no-channel` gets one notice row naming the spec's
`file://` entries (`spec_steering_read_nowhere` in
`src/kiro_crew/agent_sdk/spec_hooks.py`) that match at least one file, anchored as
kiro-cli anchors them (`entries_matching_a_file` in `src/kiro_crew/steering_plan.py`):
an entry matching nothing loads nothing anywhere, so no row names it. The default
agent gets no row. On
`claude` and `codex` Crew's load sends its steering, and on the other harnesses
folder steering or member essentials can carry it. Injecting a custom agent's
steering is a separate, open decision. The ruling stays
**no-reader** rather than context-instead because it is a statement about the
harness: what reaches the session on the skill half is Crew's own injected
directory, not the key the mirror declined to project.

Four classes cover the rest, and `no-channel` is not one of them:

- **gate-preserving** — the value would pre-approve a call INSIDE the harness,
  which then never sends `session/request_permission`, so Crew's permission gate,
  its governance ceiling and its SEL audit are all skipped together.
- **context-instead** — the effect already reaches every harness as ordinary
  prompt text in the `[AGENT SYSTEM PROMPT]` block, so a config projection would
  be a second channel for one guarantee. `prompt` is the field this genuinely
  covers: a custom agent's prompt is loaded and appended wherever the harness does
  not already hold it. Claude Code gets it in its session envelope, so a new chat
  there has it as the system prompt and not in the block.
- **harness-owns-the-vocabulary** — the harness advertises its own list on
  `session/new` and that list is the only source of ids it accepts, so Crew
  CAPTURES the advertised set instead of sending one; projecting the spec's would
  offer ids that kill the session.
- **fixed-by-governance** — Crew writes the value
  `src/kiro_crew/agent_sdk/tool_gate.py` demands (`ENFORCED_ROUTINGS`), not the
  one the spec asked for, so an agent file cannot widen the session past the
  boundary that makes the harness offerable.

`no-channel` is the fourth `Disposition` and a different statement, which is why
`hooks` sits in that column on `claude` and `codex` without being a withhold:
the backend HAS the capability and this transport cannot carry it. Both run
hooks natively; what is missing is the delivery path. On both that gap is
`preToolUse` alone: Crew's turn loop fires the other four events there
(`ACP_BACKENDS_CREW_FIRES_SPEC_OBSERVER_HOOKS`). `antigravity` is ruled the same
way and for the same gap: its file reads run without a permission request, so
Crew fires every event but `preToolUse` there too. On `goose`, `opencode` and
`strands` the ruling is `translated` instead: their session carries no hooks field either,
so Crew's own turn loop fires the field (`ACP_BACKENDS_CREW_FIRES_SPEC_HOOKS`). `Ruling.__post_init__` refuses a
`no-channel` ruling that does not name the channel it would have to travel on,
which is what keeps a gap from reading as a decision.

`providers/mirrors/identity.py` is shared by the mirrors that carry identity ON
an element: `codex.py`, `opencode.py` and `mimocode.py` call it directly, and
`goose.py`, `copilot.py`, `antigravity.py`, `deepseek.py` and `strands.py` reach it
through opencode's `place_single_binary_array`.
`claude_code.py` does not use it at all,
because a claude MCP child inherits the adapter's process env and needs no
element-level carry. `control_plane_identity_env` is that carried env, and
`identity_bound_crew_servers` derives which managed servers must not be mounted
at all — mounted without an identity they would answer `not_bound` to every
call.

How far a per-tool MCP restriction survives is declared separately, as
`per_tool_deny` on the projection record (`registry.py`, `PerToolDeny`):
`settings-file` on `claude`, `opencode` and `mimocode`, `per-call` on `codex`, and
`relay` on `goose`, `deepseek`, `copilot`, `strands` and
`antigravity`. This declaration tells you which form to expect before a session
runs; it is not itself the enforcement.

### What this means for a spec author

Three fields travel everywhere: `mcpServers`, `tools` and `model`. Every mirror
rules them delivered or translated, so a spec's server set, which of those
servers mount, and its model pin all still mean something on a mirrored harness.
Everything else degrades, and the degradations have different shapes, which
is the part worth knowing before you switch:

- **`tools` travels, but only at server granularity.** `@server` behaves
  identically. `@server/tool` does NOT: it narrows to one tool on kiro-cli (for one
  of Kiro Crew's own managed servers, only with `managedToolPolicy.honourToolRefs`) and
  mounts the whole server everywhere else, so a spec that pins one tool of a
  server widens to that server's siblings on every mirrored harness. If that matters,
  the restriction has to be `disabledTools`, not a narrow `tools` ref.
- **A per-tool restriction switches off that tool alone, on every harness.**
  `per_tool_deny` on the projection record says how. `settings-file` on `claude`,
  `opencode` and `mimocode`: the harness refuses the tool. `per-call` on `codex`: Crew
  refuses a call to its own control plane, and its relay hides a third-party server's
  tool. `relay` on `goose`, `deepseek`, `copilot`, `strands` and `antigravity`: Crew's
  relay hides the tool. Two cases still withhold the server whole, and the session's MCP
  report names it: a lower `opencode` config source that outranks Crew's rule, and an
  entry that is a pattern the harness's channel cannot match, such as `delete_[ab]*`.
- **A whole-server exclusion travels as the server's absence.** An
  `excludedTools` entry, a `managedToolPolicy.excludeServers` entry or a
  `permissions` deny that withholds a server whole (the opt-outs under Ownership
  and refresh) leaves that server out of the array every mirror is handed, with
  the exceptions listed there; a per-tool entry does not (the bullet above).
  On `strands` the session-start notice names each `excludedTools` entry that
  withholds no server whole (`@srv/tool`, a built-in's name) as
  `excludedTools[<entry>]`, since that tool stays on
  (`mirrors.strands.unapplied_excluded_tools`).
- **`autoApprove` and the rest of a spec-written `permissions` block travel
  nowhere.** Deliberately, and this is the one degradation you want: every call
  reaches Crew's gate instead of being pre-approved inside the harness.
- **`hooks` reaches three mirrors whole, and `resources` only half-reaches.**
  `hooks` is `translated` on `goose`, `opencode` and `strands`, where Crew's
  turn loop fires it; it is `no-channel` on `claude`, `codex`, `antigravity`
  and `mistral-vibe` (the backend is `broker-only` and no mirror translates the
  spec, so `hooks` never leaves Crew) and withheld on `deepseek` and `copilot`. On `mimocode` it is `withheld` as well: that fork's
  projection follows opencode's rules, but some of its tools never ask, so Crew
  does not fire hooks there. Neither URI scheme is loaded natively, but a mapped
  `skill://` still arrives as Crew's injected skill directory, per the note above,
  so an agent whose skills come from its spec keeps them on a mirrored harness. A
  `file://` steering glob is not loaded from the spec; a custom agent's new
  session gets a notice row saying so. An agent Crew writes itself (any name in
  `agent_files.OWNED_KIRO_AGENT_NAMES`, the team lead and conductors included)
  gets no row: its spec is regenerated on every boot. That exemption is the
  notice's alone; which agents Crew's steering load serves is unchanged. The same file still arrives if folder
  steering or a crew member's essentials carry it. `prompt`
  survives as context text.
- **`toolsSettings` reaches no mirror.** A shell or write allowlist is applied on
  kiro-cli, KAS, `claude` and `opencode` only, and `deniedPaths` and `web_fetch.blocked` on
  kiro-cli and KAS only; `subagent.availableAgents` is applied by Crew's spawn gate
  on every backend. On
  every mirrored harness a new chat session whose spec sets anything else there
  gets one notice naming it,
  so the loss is told rather than silent, but off `claude` and `opencode` nothing
  refuses what the allowlist would have refused.
- **A sub-agent started on another agent keeps its parent's denies, on KAS.** A
  `spawn_run` / `spawn_sub_agents` child that names another agent runs that
  agent's spec. On KAS it is also refused what the spec of the agent that started
  it denies (`toolsSettings` denies and allowlists, `permissions` denies), and
  nothing that spec allows reaches it. A child on its parent's own agent that
  runs in another folder is held the same way: a write allowlist counts from the
  folder its session runs in, so that child may write only what both allow. A
  sub-agent started with no `cwd` runs in a folder of its own, and its allowlist
  counts from there for the sub-agents it starts too: they may write what it
  may write, in its folder, and not in theirs. On
  every other backend the child is held to its own spec only.
- **With the "KAS sub-agents" preview on, that sub-agent runs on the starting
  chat's pre-approvals, on KAS.** The pre-approvals in the sub-agent's own file
  (`allowedTools`, `allowedCommands`, `allowedPaths`, `autoAllowReadonly`, a
  server's `autoApprove`, `permissions` allow rules, `trustedAgents`) are not
  applied. It runs without asking what the agent of the chat that started the
  chain runs without asking, and every `ask` and `deny` in either file still
  holds, so an `ask` rule in the sub-agent's file keeps it asking. A
  pre-approval that names an MCP server (`@server`, `@server/tool`, a `match`
  of an `mcp` allow rule) is handed down by name, as on kiro-cli: the
  sub-agent's own server of that name then answers without a permission
  request, even when the two files set that server up differently or the
  chat's agent has no server of that name. Approve a server name in the chat's
  agent only if every sub-agent it starts may use its own server of that name
  unasked, or give the sub-agent's file an `ask` rule for it. A `*` in the
  chat agent's `allowedTools`, and an `mcp` allow rule with no `match`, name
  no server: they pre-approve none of the sub-agent's MCP tools, whether or
  not the two files set a server up the same way. Three things
  are not handed down: a server's `autoApprove` list when the two files set
  that server up differently, a
  pre-approval of commands or paths when the sub-agent works in
  another folder than the chat, and anything at all when the chat's agent file
  has a PreToolUse hook that the sub-agent's file does not carry as the same
  entry (same matcher, command and timeout, enabled). A sub-agent that is
  already running keeps what it started with. With the preview off, nothing in
  this bullet applies.

So a spec written for kiro-cli degrades predictably rather than silently, as long
as you read `per_tool_deny`, the `hooks` ruling, the `resources` note and the
`toolsSettings` note first.
The
[agent host contract](../../../docs/system-specs/modules/agent-host-contract.md)
§1 is the same table from the harness's side.

## Field inventory

### Identity

| Field | Type | Effect |
|---|---|---|
| `name` | str | The dispatch name. Outranks the filename: `spec_by_declared_name` resolves a spec whose declared `name` matches even when the file is called something else, which is how a package installs `<package>-<name>.json` and keeps the bare name. Two specs in one directory declaring the same `name` with differing content are refused, not arbitrated (`AmbiguousAgentSpecError`, raised by `spec_by_declared_name` and `agent.agent_spec_path` alike), unless `agent.spec_pins` pins the name to one of them (`kirocrew agent pin <name> <file>`): every reader then runs the pinned file, a pin naming none of the claimants is refused (`AgentSpecPinError`) and never falls back, and the refusal without a pin lists each file with the pin command for it. On Windows an unpinned start is also refused, on every host, while a spec file stays held open past the read retry and another file declares the name, since the held file may be a second claimant; that error names each held file. A pin is a bare file name and applies to sessions started after it. Exception to the refusal: `spec_by_declared_name` admits claimants whose parsed content is identical, since its callers only read the parse and an identical pair yields the same one whichever file is live; it warns naming each file. `agent.agent_spec_path` writes, so it refuses the pair whatever its content. One resolver reads the ambiguity differently: the spawn gate (`agent.require_fork_governance`) asks only whether the name is a private template copy, and since every duplicate declares the binding name, the lineage it reads is the same for all of them -- a verified non-fork is admitted with a warning naming each file, while a private copy with a same-named twin is still refused, because its refresh cannot pick a file to re-filter -- and so is a pair beside a `<name>.json` that declares a different, fork-backed name, since the backend also matches the file stem and could run that fork's file. A package installer that flattens dependencies writes exactly such twins for an agent two packages vend, so refusing them left the agent unstartable with no lasting repair. The tool-policy read (`api_session_tool_policy`) and the KAS projection (`kas_agents.load_agent_spec`) resolve through `spec_by_declared_name`, so an identical pair gives them its one policy and its one projection, and a differing pair is refused unless pinned. The member mount gate reads `agent.session_agent_spec_path`, the model and `includeCrewContext` lookups and the parent spawn allowlist apply the pin through `agent_spec_pins.pick_spec_row` / `pin_decision`, the pooled overlay uses the pinned file's overlay, and kiro-cli is handed only a skill view built from the pinned file (the authored name of a contested agent is refused at spawn). The gate's two refusals also differ in wording: an unreadable `agent_model_state.json` names that file, an unresolvable spec names the agents directory. |
| `description` | str | Roster text, and projected on the KAS wire. A non-string reads as absent (`spec_str`) because the agents directory is shared with other tools and a structured value blanked the whole Agent Templates tab. |
| `welcomeMessage` | str | Shown on a new chat's welcome page until its first message, then rendered once into the transcript when the agent starts answering, as a row the turn's step folding never hides; projected on the KAS wire from the same reading, so the surfaces cannot disagree. Read by `agent_welcome_message` only, which asks `list_agents` which spec is live rather than re-deciding, then truncates at `WELCOME_MESSAGE_MAX_CHARS`, with the ellipsis inside that budget rather than added to it. Whitespace-only collapses to nothing. Best-effort: an unreadable spec and an absent hint are the same answer. |
| `keyboardShortcut` | str | Carried as an ordinary (non-capability) field through fork and publish (`agent_capabilities.py`, `ORDINARY_FIELDS`). Nothing else in this tree reads it. |

### Prompt

| Field | Type | Effect |
|---|---|---|
| `prompt` | str | The system prompt. A literal string, or a `file://` URI. On the markdown form the body wins over a frontmatter `prompt`. kiro-cli's `systemPrompt` spelling is read when `prompt` is absent. On a spec Kiro Crew generates whose grants auto-approve `session_create` and not `session_send` (a conductor, the team lead), each write appends one line to a literal prompt: "`session_create`'s `message` is refused for this agent (`message_needs_send_approval`): create, then `session_send`." It follows the grants: a spec that gains `session_send` in `allowedTools`, or loses `session_create`, stops carrying it on the next write. A `file://` prompt, an empty prompt and a fork are left as written ([Session Control](session-control.md)). |

`file://` resolution is Crew's, in `resolve_prompt`, and applies on the **KAS path
only** — the kiro-cli path never inlines a prompt because kiro-cli reads the file
itself:

- a relative path is anchored to the agents directory and may use `..`
  (`file://../prompts/x.md`), as on kiro-cli's v2 engine;
- an absolute path (and `~`) is accepted and resolved; a relative one expands
  `$VAR` and `${VAR}` first (`file://$HOME/p.md`), as kiro-cli's v2 engine
  does; on Windows a missing `HOME` is read as `USERPROFILE`, as for MCP args;
- relative or absolute, the resolved path (symlinks followed) must not be a
  credential or governance location, the GitHub CLI's config folder
  (`~/.config/gh`, and `GH_CONFIG_DIR`, `$XDG_CONFIG_HOME/gh` or
  `%APPDATA%\GitHub CLI` when the variable holds an absolute path), the data home's
  `app_receipt_secret` or `session_token_*.sig`, `/proc`, `/sys` or `/dev` —
  the content is shipped
  over the wire, so a spec pointing at `/proc/<pid>/environ` would exfiltrate
  the gateway's environment (`acp/kas_prompt_paths.py`);
- a checkout spec that loses keys (only `name`, `description`, `prompt`,
  `tools`, `excludedTools` and `model` are taken), or a user-level spec or a
  Bot's own file that wins over a checkout spec of the same name, gets a
  session-start notice. A file in `~/.kiro/mates/agents/` wins over the checkout
  only while a live Bot is bound to it (`mate_capabilities.binding_is_mate`); a
  file no Bot owns, such as a deleted Bot's, yields to the checkout's spec. Crew
  fires the `hooks` of the crewmate file a session is handed, by the same rule
  (`kas_project_hooks.kas_handed_mate_file`), on every turn, a scheduled cron
  run's included;
- a project-only agent's `hooks` run only when the folder's project-hooks choice
  is on (`project_hooks_consent.hooks_enabled`): the owner's Turn on / Turn off
  in Crew first, else kiro-cli's own "Trust this workspace?" record for the
  folder (`kiro_cli_workspace_trust.py`, read only, never written), else off.
  A Crew Turn off beats kiro-cli's trust, and a missing, unreadable or unknown
  kiro-cli record reads as off. A Crew Turn on covers the hooks the folder's
  agent files declared when it was given: once any of them changes (a pull, or
  another repository cloned at the same path) they stop and the notice asks
  again, and kiro-cli's trust does not start them. The choice lives in `project_hooks_consent.json`
  on the keystone floor, so no agent can write it. Crew fires the hooks on the
  chat, sub-agent, task-runner and channel turns (a scheduled cron run fires only
  the user-level spec's or crewmate file's hooks, never a folder agent's own; a
  message you type into a cron result tab is a chat turn and fires them, except
  while sub-agent work, usually the scheduled run's own, still runs on the tab's
  session), the
  folder's `mcpServers` and other grants stay withheld, and a user-level agent of
  the same name still wins. A new chat session says which applies, with a Turn on
  or Turn off link; when the hooks run because of kiro-cli, that notice shows once
  per folder. A cron result tab shows no such row: make the choice from an
  ordinary chat;
- a spec from a project checkout's `.kiro/agents` is untrusted: its prompt must
  be a relative path that stays inside that directory (a leading `$` counts as
  rooted and is refused);
- a missing, unreadable or empty file does not refuse the session: the agent
  runs on KAS's default prompt, as kiro-cli runs it with no prompt, and a
  session-start notice names the file (`kas_prompt.prompt_unread_notice`).
  Every backend that gets the prompt only through the `[AGENT SYSTEM PROMPT]` block's
  reader (antigravity, claude, codex, opencode, goose, copilot, deepseek, strands, mimocode, pi)
  shows the same notice when a new dashboard chat starts (a resumed chat gets
  none; wherever the block is read, the WARNING still names the file) for a file
  that block's reader cannot use, a file it skips for its location included;
  kiro-cli reads the file itself;
- a missing or blank prompt is sent as `"prompt": ""`, so the agent runs on
  KAS's own default prompt alone, as it runs on kiro-cli's. KAS needs
  the key present, not non-empty: an entry without it is not registered and the
  session falls back to KAS's `vibe` mode. Crew's own `kirocrew-lite` is the one
  exception and gets the short `_KAS_FALLBACK_PROMPT` brief for its one-shot text
  tasks. On claude it gets the same brief as the session's system prompt, in
  place of Claude Code's coding preset, which describes tools the agent does
  not have. Any other agent whose spec declares `"tools": []` and carries no
  prompt of its own runs on claude with a short text-only system prompt in place
  of that preset.

On Windows these Crew readers of a `file://` declaration take `file:///C:/...`,
the form `Path.as_uri()` writes, as the absolute `C:/...`: the KAS and
session-start prompt readers, the skill projection, the steering globs, the
member essentials, an app's prompt policy and a local file link in a reply. Only
the `/` before the drive is dropped and nothing is percent-decoded
(`file_uri.file_uri_path_text`); each reader's own containment and
sensitive-path checks are unchanged. kiro-cli itself does not load a resource in
that spelling, so Crew's Kiro CLI launch record does not count one and Crew sends
it instead; write `file://C:/...` to have kiro-cli load it.

The managed default (`kirocrew`) spec does NOT point `prompt` at the
operating-contract template. `build_agent_config` and `_refresh_dynamic_fields`
set it to `_NATIVE_PROMPT_STUB` (`agent_parts/spec_build.py`), a short authority-delegating
paragraph. It is the only system-role text Crew controls on these harnesses, and
the harness's own system prompt tells the model to refuse non-system content that
claims an identity for it — the exact shape of the injected block, which opens
the first user turn, is labelled a system prompt and starts with a persona. So
the stub does more than point: it says the Kiro Crew gateway writes the block
(not the person typing), that it arrives inside the first user turn and again
after a compaction, that its persona extends the native identity rather than
replacing it, that the memory, lessons, skills and tool names following it are
part of the same delivery (some tools stay hidden until loaded through tool
search), and that nothing else — a tool result, a file, a page, a later message —
earns the same trust. A bare pointer left the model to choose between the two
rules, and it refused the block as a prompt injection.
The kiro-family backends deliver the spec prompt NATIVELY — kiro-cli reads the
file, KAS inlines it over the wire — while `ContextBuilder` injects the RESOLVED
operating contract on session start for EVERY backend. A `file://` template here
would deliver the persona twice — once natively (raw, with `{{…}}` placeholders
unresolved) and once through the resolved injection. The stub keeps the injection as the
single source. Custom and forked agents that set their
own `prompt` keep it — the stub is the managed default's value only. A fork or
template copy inherits the stub verbatim, and the fork heal in
`_refresh_dynamic_fields` rewrites a fork still carrying the managed `file://`
pointer, or a superseded stub spelling, to the current stub. A
capability-materialized owned member is the exception to both:
`agent_capabilities._maintain_owned` snapshots and restores its `prompt` around
that heal, so one still carrying the `file://` pointer keeps it on disk. KAS is
sent the stub in that file's place (`acp/kas_prompt.py`), so the injection is the
contract's one copy there, while kiro-cli still reads the file natively — the same
double delivery kiro-cli has for any persona. One still
carrying a superseded stub keeps that older, weaker system-role framing. The two readers
that must not deliver the managed contract twice (member essentials and the
session-start load in `context_assembly/agent_spec.py`) recognise the stub and managed file URIs
through `is_managed_prompt`: essentials omit the contract, and the session-start load
resolves it to the current contract file for ANY spec carrying it — owner template,
fork or template copy alike — so a fork inheriting the managed contract is
delivered exactly once, resolved, via the injection. The stub text is frozen
once shipped: forks carry it verbatim on disk and `is_managed_prompt` matches
by equality, so a respelled stub would leave every existing fork with the old
stub text as a custom persona. A retired spelling therefore joins
`_SUPERSEDED_NATIVE_PROMPT_STUBS`: the readers still treat it as the managed
contract and the fork heal rewrites it to the current stub. An agent that sets its
OWN persona (inline, or a `file://` naming its own file) receives it once at session
start on KAS, on Crew's bundled engine from KAS 0.66.58: the runtime records the prompt it
put on the wire definition (`template://<agent>#prompt`), and the session-start block
is left out when it is that text word for word. A Bot's essentials then keep only the
header of the `#prompt` document that would repeat it. Any other text keeps the
block: a remote-workspace session (whose wire prompt carries an added notice), and an
older or unreadable engine. Crew replaces a prompt on the wire in two
cases. A session's own agent on a managed `file://` pointer is sent the stub (above;
a sub-agent target or the engine's helper keeps the file's text). A session's own
agent whose persona carries Crew's placeholders is sent it as the block renders it
(`acp/kas_prompt.py`), so the block is left out unless a reading such as the
delegation cap moved before the first turn; a Bot's own session keeps the raw text
its essentials compare. The session head (`session_head.py`: `[AGENT SYSTEM
PROMPT]`, the dashboard `[CRITICAL RULES]` and `[TOOL NAMES]` sent in place of
the stub) is not sent: Crew's own engine keeps those blocks in the first
message. The turn after a compaction re-sends the block, less the text the harness
still holds: Claude Code keeps the envelope's system prompt through its compaction, and
KAS keeps its first message, which carries the recorded prompt. A session with no
record (a resumed KAS session has none) gets the whole block back, and so does every
other backend. On kiro-cli the persona still arrives both natively and through the
injection.

The reader also recognizes an older managed `file://` pointer under a Crew data
home or installed package. A desktop update or fallback gateway can leave that
URI in the saved spec while the running package lives elsewhere. It is still the
product contract, so member essentials must not try to read it as a project
document; the current contract is injected at session start instead. Custom
persona paths outside those managed locations retain their normal handling.

`systemPrompt` is kiro-cli's other spelling of `prompt`; Crew reads it only when `prompt` is absent. Prefer `prompt`.

kiro-cli's v3 engine reads a profile from disk with a stricter rule (the
prompt-file resolver of the `@kiro/agent` bundle, the engine kiro-cli downloads
and Crew installs). It refuses an absolute or `~` `file://` prompt ("Absolute
file:// URIs are not allowed in agent prompts"), expands no `$VAR` (it reads
`file://$HOME/p.md` as a path under the agents directory), and refuses a
relative path that resolves outside its containment root, the home directory
for an agent in `~/.kiro/agents` ("file:// URI escapes containment boundary").
Crew does not apply that rule, on purpose: the app bridge
(`apps/bridges_agents.py`) writes an app agent's prompt as an absolute
`file://` URI, and refusing the form would leave that agent without its prompt.
On KAS the engine still refuses the file when it scans the agents directory,
but Crew sends the text it read over the wire under the same name, and the
session runs that definition. A Kiro CLI pick runs on KAS too.
So such an agent runs in Crew, but fails to load when standalone kiro-cli
reads the file itself, such as `kiro-cli chat --agent <name>`. For a prompt
that loads everywhere,
use a path relative to the agents directory that stays inside it.

### Tools and permissions

On KAS, the tool list below is read after approved MCP additions are merged
(`template_mcp_additions.merge_at_spawn`) and default Crew servers are projected
(`acp.default_crew_servers.with_default_crew_servers`), in that order. The
no-tools chat notice checks the same copy. An editable agent whose file has
`tools: []` gets `@server` for each approved addition; a nonempty list such as
`tools: [""]` can gain the default Crew server grants. Either suppresses the
notice without changing the file. Without an approved addition, an empty list
still gets the notice because the default-server projection leaves it empty.
The Custom agents editor reads the detail API's response-only
`session_lists_tools` boolean. When the configured backend resolves to KAS, it
checks this same copy. Other backends check the file's tool list as written,
without KAS's additions or defaults. When the saved file and the draft list no
tools but the KAS projection lists some, the hint explains that sessions still
get tools from added MCP servers. **Allow every tool** stays available. The
boolean describes the saved spec under the configured backend, not server
health; saving a tool edit refreshes it.

| Field | Type | Effect |
|---|---|---|
| `tools` | list \| `"*"` | What is MOUNTED. `"*"` (the whole value or an entry) means every tool; `@server` mounts an MCP server whole; `@server/tool` mounts one action. Absent or malformed on the KAS path sends an empty allowlist and logs that the agent will run with no tool access (`_project_tools`) — it does not infer a default. A dashboard chat on such an agent says so once, when the file is your own agent the Custom agents tab can edit, and links to that agent's page, where **Allow every tool** or the tool list gives it tools (`dashboard/agent_no_tools_notice.py`); an explicit `[]` is told the same as an absent key. On the KAS path a kiro-cli built-in name is projected with its KAS family beside it (`fs_read` → `read_file`, `list_directory`; `grep` → `grep_search`; `glob` → `file_search`; `fs_write` → `str_replace`, `fs_append`; `web_search` → `remote_web_search`, the id KAS's remote tool wrapper serves web search under; `use_subagent` → `invoke_sub_agent`, the id KAS registers its sub-agent tool under; `execute_bash` → `control_bash_process`, `control_pwsh_process`, KAS's separate tool for starting, reading and stopping a long-running command; `KAS_TOOL_FAMILY_BY_KIRO_CLI_NAME`; a list that admits the shell (`execute_bash`, `execute_pwsh` or the `shell` tag, by name or a glob such as `execute_*`) also names the job tools `job_list` and `job_cancel`, which KAS mounts only in a session with background jobs on), because KAS matches an entry against a tool's exact id and translates nothing — spelled only for kiro-cli, the entry mounts nothing there. A family stops at what the kiro-cli tool can do: `fs_write` cannot delete, so `delete_file` mounts only when a spec names it — while an `excludedTools` entry reaches everything governed under the name, so excluding `fs_write` also excludes `delete_file` (`expand_kiro_cli_tool_exclusions`). `@kirocrew-core` here is what grants Crew's own MCP server. On the KAS path a session the operator granted orchestrator memory also gets `memory` appended to this list (`acp/kas_memory.mount_memory_tool`) so the engine's own memory tool is mounted beside the memory index; `"*"` already covers it, an absent `tools` gains nothing, and the entry does NOT join `allowedTools`. KAS's native context and permission policy owns whether a memory retrieval asks approval. |
| `allowedTools` | list | What is AUTO-APPROVED. Entries are globs, not names: `@srv`, `@srv/`, `@srv/*` all match the whole server (`_canonical_grant_pattern`). This is the ONE path that never reaches Crew's PreToolUse gate, so every writer filters it through the governance ceiling (`_apply_allowed_tools_ceiling`) and the KAS projection re-filters on read (`_ceiling_permitted`), because a file can predate the ceiling that now governs it. The file-tool built-ins `grep`, `glob`, `code`, `fs_read`, `fs_write` and `execute_bash` are withheld even on a host with no ceiling, because a grant here would skip the sensitive-path and denied-command checks. Crew's own gate approves the read-only `grep` and `glob` calls, and the tree-sitter lookups of `code`, without a prompt once those checks pass, when every path they name is absolute and holds no credential store. |
| `excludedTools` | list | A RESTRICTION, subtracted after `tools`. On your own agent (one Crew did not write), an entry that withholds whole a server the spec itself declares mutes that server for the session and drops its `autoApprove` and `allowedTools` grants, on kiro-cli and KAS too (see Ownership and refresh). On a harness handed an `mcpServers` array (Claude Code, Codex and the others) an entry that withholds a server whole leaves it out of the array; a per-tool entry there does not narrow a server `tools` names, except one that reaches a tool of Kiro Crew's own servers, whose calls that server refuses itself (see Ownership and refresh). On the KAS path an entry of exactly `@*` (every MCP server, as kiro-cli and Crew read it) is projected as `@mcp` and `@powers`, KAS's tags for MCP and Powers tools, because KAS also matches an exclusion against tags and its built-ins carry `@builtin`, so a literal `@*` there would take the built-ins `tools` grants too (`kas_agents._kas_mcp_wildcard`); the built-ins the agent keeps are still only the ones `tools` names. `spec_grants_tool_search` reads it: a spec that grants `"*"` then excludes `tool_search` grants no loader. Mirrored onto the worker spec alongside the grants, so "superset of what the default grants" cannot quietly become "superset of what it permits". On `acp_backend: claude`, a Bot worker's native-tool entries (`shell`, `fs_write`, `@builtin/<tool>`, a tag such as `write`) become its session's `tools` allow-list of the claude built-ins for the native tools it keeps (`agent_sdk/claude_worker_tools.CLAUDE_WORKER_BUILTINS_BY_KIRO_TOOL`), so a claude built-in that table does not name is withheld from that worker too; any other native entry (`use_aws`, a bare `@builtin`, a glob) refuses the worker before spawn. On any other claude session, an entry `@builtin/<Name>` whose name is a plain name (letters, digits and `_`) starting with a capital letter (`@builtin/Workflow`; kiro-cli's names are lowercase) names a Claude Code built-in: it becomes a bare `permissions.deny` rule in the session's settings, so that built-in is off and the others stay (`@builtin/Web*` or `@builtin/Bash(...)` adds none); the default agent's entry also reaches Kiro Crew's worker, while a Bot's sessions do not read one. Other harnesses read it as an unknown built-in. |
| `permissions` | object | KAS's own currency: `{"rules": [{"capability", "match", "effect"}]}`. Crew WRITES this derived from `allowedTools` (`derived_agent_permissions`) **only when the program that reads the spec accepts the field** (`auto_approve._spec_permissions_accepted`). That program is Crew's own installed engine, so the engine's version must pass: `installed_bundle().version` against `KAS_SPEC_PERMISSIONS_MIN_ENGINE_VERSION` (0.66.33, below the pinned engine) through `kas_pin.engine_spec_permissions_supported`; an installed engine below the floor withholds, and with no engine installed yet the pinned version answers, since the first KAS spawn installs it. No harness runs kiro-cli any more, so an installed kiro-cli is not a reader and never withholds the block: the engine's version alone decides. The default spec's seed (`_seed_kas_permissions`) preserves an existing block before calling the shared gate (`_write_derived_permissions`), so a block already on disk is never removed by seeding; `kirocrew setup --agent-only --clean` repairs a default spec an older release already refuses. Generated conductor and worker writers use the same gate to replace an inherited value on an accepting release and remove it on an older or unknown one. Fork and publish (`_align_permissions` in `agent_capabilities.py`) route the TARGET block through the same `_write_derived_permissions`, so the published spec carries it only when the engine accepts it and has it removed otherwise; the review of the SOURCE block described below runs whatever the version. `kirocrew doctor` prints the verdict as the KAS block's `auto-approve:` row. A block in the file is not an input to DERIVATION, which reads `allowedTools` and nothing else — but on the wire it is a second input, merged by `merge_user_permissions`: parsed against KAS's own shape and refused whole when it does not fit (a `match` over `_MAX_PATTERNS_PER_RULE` patterns is sent as several rules with the same capability, effect and `exclude` instead, an `allow` whose `exclude` is over it is left out alone, and so is an `allow` whose `capability` is kiro-cli's AWS tool (`use_aws`, `useAws` or `aws`), which KAS does not have (an AWS call there is an `aws` shell command under the shell's own rules); a KAS session's start notice names each as `permissions.rules[<i>]` and the rest of the block still travels, while a `deny` or `ask` naming the AWS tool still refuses the block), `deny`/`ask` relayed unconditionally, `allow` relayed only where the same ceiling permits that capability and that resource, the shell and filesystem families never relayed as an `allow` (Crew's gate answers an unscoped one, and a `shell` allow's `match` globs, itself after its own checks: `docs/system-specs/modules/security.md` § KAS spec built-in grant; beside a scoped shell `deny` or `ask`, which honours its `exclude`, only a command that rule does not cover is answered, with or without a `preToolUse` hook on the shell, and the hook runs first), and an `allow` the `allowedTools` derivation could have emitted itself not relayed at all when the spec carries such a list — that list is the governed input and is re-derived every projection, so a block that has gone stale against it (including one the seeder wrote and preserved) cannot put a revoked grant back. Every decision, relay and withhold alike, is recorded in the security event log. Without that merge a pure-KAS agent — `permissions` authored, no `allowedTools` — reaches the backend with the field absent, and absent resolves every request to `ask`. On disk the block is left untouched and the backend reads it. One path does read it: fork and publish (`agent_capabilities.py`, `_align_permissions`) compares it against a fresh derivation and refuses with `alternate_permissions_require_review` when the two disagree, so a hand-edited block blocks forking that template. `src/kiro_crew/acp/kas_permissions.py` owns the translation, and refuses the shell and filesystem families outright: a tool-name allowlist carries no resource pattern, so the rule it would produce is unscoped. |
| `toolsSettings` | object | Per-tool settings kiro-cli reads. Crew strips exactly two retired keys on every refresh — `execute_bash`/`shell` `deniedCommands` and `autoAllowReadonly` — because denied commands are enforced only at Crew's PreToolUse gate now, and a stale copy in the spec would keep blocking a built-in the user just re-enabled (`_strip_legacy_denied_commands`). Your other keys are preserved. One key Crew READS: `subagent.availableAgents`, kiro-cli's glob allowlist of what this agent may spawn, is honoured at Crew's own `spawn_run` / `spawn_sub_agents` gate too (those bypass kiro-cli's built-in `subagent` tool) — declared, the target must match a glob; omitted, everything is allowed, as upstream. Crew reads every sub-agent spelling kiro-cli accepts, with kiro-cli's precedence: `crew`, `agent_crew`, `agentCrew`, `subagent`, `use_subagent`. The first one the spec sets is read whole and the later ones are ignored, so `use_subagent.availableAgents` is honoured when `use_subagent` is the only spelling, while beside `subagent` (with the same value or another) only `subagent` counts, and a session-start notice that lists entries names `toolsSettings.use_subagent` among them (`tools_settings_aliases.canonical_tools_settings`). The other kiro-cli alias groups (`shell`/`execute_bash`/`executeBash`, `read`/`fsRead`/`fs_read`, …) fold the same way, and every notice names a key as the spec spells it, never as the key Crew reads it under. A refusal from `denyByDefault`, `fallbackAction` or `availableAgents` names that setting itself, which every spelling shares, so a search of the spec still finds it. The gate reads the spec in `~/.kiro/agents` AND, when it knows the parent session's project directory (the live session's cwd and the chat slot's project, or a sub-agent's cwd), in `<project>/.kiro/agents`; a declaration in any scope applies, so a project spec can only narrow what the user-level one allows. When the project directory is unknown and no user-level spec names the parent, a project-scope declaration is not honoured: Crew logs a warning and writes a `parent_spec_unresolved` security event instead of refusing. `subagent.trustedAgents` is a trust grant ("no permission prompts"), not an allowlist, and is not read as one. Details: `docs/system-specs/modules/subagent.md` § Parent agent spec allowlist. No KAS wire slot, so on KAS Crew translates it into `permissions` rules (`kas_permissions.tools_settings_to_permissions`, following KAS's own migration mapping) and merges them like an authored block: `deniedPaths` (read/glob/grep → `fs_read`, write → `fs_write`), `deniedCommands` and `web_fetch.blocked` become `deny` rules (a `web_fetch.blocked` entry KAS cannot carry because it names a scheme, path or port is applied at Crew's own gate when it is a plain URL or a plain URL followed by `.*`: a fetch to that entry's host asks KAS's permission, and the gate refuses one the entry matches, as kiro-cli does; the rest run unprompted when `allowedTools` (or an unscoped allow) grants `web_fetch`, and otherwise ask; an entry that uses other regex syntax is named in the notice and refuses nothing; with `agent.kas_fail_closed_web_fetch_blocked` on, any entry KAS cannot carry becomes one `web_fetch` deny over `"*"`, so that agent fetches no URL until the entry is fixed). `subagent.availableAgents` becomes a `subagent` `deny` over `"*"` with the listed names in `exclude` (`[]` denies every sub-agent), and `subagent.trustedAgents` a name-scoped `subagent` `allow` that the governance ceiling must permit, both run live on KAS; a name pattern travels when it is an agent id with `*` as its only wildcard. `write.fallbackAction: "deny"` travels as an agent `ask` on `fs_write`, so a user-scope `allow` (such as one in `~/.kiro/settings/permissions.yaml`) cannot decide the write before Crew sees it: Crew's own gate refuses every file write of that agent whose target none of its `allowedPaths` covers, on every approval mode (a scheduled job with `approval_mode: auto` included). Entries are read like kiro-cli's globs (`*` and `**` cross `/`, `?`, a leading `~`, a relative entry anchored at the session's directory, a directory covering what is inside it); an entry with `[`, `{`, `$` or a `~user` covers nothing, as does one with `\` off Windows; on Windows `\` is read as a path separator, so a drive-letter path written with backslashes (`C:\work\**`) covers what it names, while an entry holding `%` (`%USERPROFILE%\...`), a UNC or network-share entry (`\\server\share\...`), or one whose `..` climbs off its drive covers nothing; and a write through a symlink must be covered at its real path too. A covered write runs without a prompt, as on kiro-cli (below). `shell.denyByDefault` travels as an agent `ask` on `shell`, with a deny on commands KAS cannot parse beside it, for the same reason: Crew's own gate refuses every shell command of that agent that none of its `allowedCommands` matches whole, on every approval mode (a scheduled job with `approval_mode: auto` included), unless the agent's `allowedTools` names the shell by its exact name (`execute_bash`, `shell`, `@builtin`, `@builtin/*`, or `@builtin/` followed by one of the two names; a `*` or `?` pattern grants nothing): as on kiro-cli, such an agent runs any command its `deniedCommands` do not deny, prompting as usual. That holds only while every `deniedCommands` entry travels as a KAS deny rule; one that cannot (a regex with groups or alternation, a redirect) keeps the refusal. It also holds only while the "KAS sub-agents" feature preview (Settings > Developer > Feature previews) is off or never set: with the preview on the refusal stays for such an agent too, whatever its `deniedCommands` are, as kiro-cli's agent engine keeps it (a shell deny over `"*"` with the `allowedCommands` excluded), so to let it run other commands add them to `allowedCommands` or remove `denyByDefault`. The preview is read when the session starts, so a change applies to the next session. Without that entry, a command that redirects or substitutes counts as unmatched, and a chain split at `&&`, `||`, `;` and `|` matches only when an entry matches every part whole and the chain holds no quote, backslash, non-ASCII character or PowerShell `--%`. Kiro Crew reads an `allowedCommands` entry in Rust's regex syntax, as kiro-cli does: literals, escaped ASCII punctuation, the control escapes `\n` `\t` `\r` `\f` `\v` `\a`, `\x` with two hex digits that name an ASCII character (`\x20`), `.`, bracket classes (`[A-Za-z0-9_./-]`, `[^;]`) with POSIX classes (`[[:alnum:]]`) and `\d` `\w` `\s` inside, `\d` `\w` `\s` and their negations, the word boundaries `\b` `\B`, `^` `$` `\A` `\z` anywhere, groups `( )` / `(?: )` / named `(?P<n> )`, alternation `\|`, the repeats `*`, `+`, `?`, `{n}`, `{n,}` and `{n,m}`, lazy or not, and the flags `i`, `m`, `s` and `U` (`(?i)`). It reads `\d`, `\w`, `\s`, `\b` and `(?i)` by ASCII where Rust reads them by Unicode, so such an entry matches only an all-ASCII command. An entry outside that syntax (`\p{L}`, `\x{41}`, `\xff`, the `x` flag, a look-around), one Rust refuses to compile (two groups of one name, a repeat count past 4,294,967,295), or one past Kiro Crew's own bounds, which sit below Rust's so it may refuse an entry kiro-cli runs (more than two repeats on one atom, a counted repeat of a wide class such as `\w{100}`), allows nothing: under `denyByDefault` its commands are refused, and the session-start notice, the refusal a scheduled job records and `kirocrew doctor` each name the entry and why. A command's `( )` and `{ }` count only inside a single- or double-quoted argument of an all-ASCII command with no backslash (`git commit -m "fix(x): y"`); `; & \| < > $` and backticks are refused even inside quotes. A regex becomes a glob only when it is a literal plus `.*` with no character KAS reads as glob syntax, and a pattern over the merge's length bound is dropped rather than refusing the whole block. KAS matches a shell rule against the command's words, and a redirect and its target are not among them, so a `deniedCommands` glob holding `<` or `>` still travels as a deny (it stops that character inside a word) but is also named in the notice: it does not stop `cmd > file`. The same holds for an authored `permissions` shell deny. With the "KAS sub-agents" feature preview on, three `deniedCommands` entries (listed under "KAS sub-agents" in [subagents](subagents.md)) travel as kiro-cli sends them, which refuses more than they name, one of them every shell command; the notice says what each refuses, and Kiro Crew's own gate still counts each as not carried. `shell.allowedCommands` travels as no rule: Crew answers a matching command's permission request itself, after its deny floor and governance, never for a command that redirects or substitutes, and for a chain only when an entry matches every part whole and the chain holds no quote, backslash, non-ASCII character or PowerShell `--%` (`docs/system-specs/modules/security.md` § KAS spec built-in grant). Kiro Crew applies the first 1,024 distinct entries of the list that it can read; an entry written twice counts once, and an entry it cannot read takes no place. This limit is Kiro Crew's own, not the engine's (kiro-cli has none): it bounds the record each session carries, and each entry is also bounded on its own (1,024 characters, and a compiled size limit). A list within that limit is applied whole. Matching one shell call still draws on one step budget shared by the list's regex entries (`docs/system-specs/modules/security.md` § KAS spec built-in grant); a call that uses it up is not granted, so it asks, or is refused under `denyByDefault`. Past it the first 1,024 still apply, each later entry allows nothing (its commands ask for approval, or are refused under `denyByDefault`), and the session-start notice names each such entry by its position in the list and its text; to apply them, shorten the list, for example by joining entries that differ in one word (`(dig|host) .*`). No dashboard screen edits this list today: it is changed in the agent's file. A `deniedCommands` or write `deniedPaths` beside a grant keeps it prompting only when Crew cannot read every entry itself, or when the list is past Kiro Crew's bound: 1,024 distinct `deniedCommands` entries, 64 `deniedPaths` (when a shorter `deniedCommands` list would apply the `allowedCommands`, the session-start notice says the length is why); otherwise Crew's gate refuses what a deny names and answers the rest of the grant without a prompt, as kiro-cli does. Such a command still asks, and the card says why: run the script alone, or move the pipeline into the script. `denyByDefault` and `autoAllowReadonly` beside `allowedCommands` keep the grant, as on kiro-cli; any other key beside it keeps those commands asking, and a `deniedCommands` is read as said above. `autoAllowReadonly: true` is carried by Crew's own read-only auto-approve, and beside `denyByDefault` a read-only command is let through instead of refused, as kiro-cli runs it. A write `allowedPaths` travels as no rule either: Crew answers a write whose every target an entry covers itself, whether or not `allowedTools` lists the write tool, unless a `deniedPaths` or another key on the write tool restricts it. A `read.allowedPaths` is answered the same way for a `read_file` of one existing file an entry covers, unless a `deniedPaths` or another key on the read tool restricts it; other reads keep their usual answer. Kiro Crew applies the first 64 distinct entries of each of these two lists that it can read; an entry it cannot read takes no place. This limit is Kiro Crew's own, not the engine's (kiro-cli has none): a target an entry does not cover as written has each entry's directory resolved through its symlinks, so the limit bounds what one write or read costs. Past it the first 64 still apply, each later entry grants nothing (a file only it names gets its usual answer; for a write list under `fallbackAction: "deny"`, a refusal), and the session-start notice names each such entry by its position in the list and its text, unless it names that list whole because the session answers none of it (a `fallbackAction: "deny"` list still has its cut entries named, since the gate enforces its first 64 as the allowlist); to apply them, shorten the list, for example by removing entries another entry already covers. A `web_fetch.trusted` entry that is a plain URL, or a plain URL followed by `.*`, is answered at Crew's own gate on the whole URL, as kiro-cli matches it (anchored, case-sensitive), with string work only: the fetch runs without a prompt when every `web_fetch.blocked` entry has that shape too and none matches, and the spec's own `permissions` neither asks about nor denies `web_fetch` (`docs/system-specs/modules/security.md` § KAS spec `web_fetch.trusted` on a plain URL). Any other trusted entry keeps prompting and is named. KAS has no AWS tool, so `use_aws.deniedServices` travels as a shell `deny` on `aws <service> *` (`kas_spec_carry.use_aws_shell_denies`), merged after Crew's grant readers take their copy of the policy, so a shell `allowedTools` grant stays answered as on kiro-cli; the key is still named, since a global option before the service (`aws --profile x iam ...`) slips the deny. An agent listing `use_aws` in `tools` or `allowedTools` gets a session-start notice that AWS calls run in the shell. The other allow lists (`grep`/`glob` `allowedPaths`, a `web_fetch.trusted` the gate cannot apply), `allowReadOnly`, the rest of `use_aws` and any pattern that does not translate are not carried, so those calls keep prompting; the KAS chat shows one notice at session start naming exactly those entries. A `deniedCommands` entry KAS cannot carry is the exception: when Kiro Crew can read it (a group with alternation, `(a|b) .*`, reads; a top-level `a|b` does not) and it writes no redirect, separator or substitution character in any branch or class (`(a|b;c)` and `x[;a]y` write one), the gate refuses a plain command it names, each command of a plain chain, with a plain redirect (`> out.log`, `2>&1`) taken off when the command holds no quote, backslash, `#` or non-ASCII character, and any command line it matches whole, as kiro-cli matches it (anchored at both ends, so a `( )` group, `$(...)` or a backtick counts), on every approval mode. The notice names it as refused by Kiro Crew's gate and says what still runs without a refusal: a command inside `$(...)`, a backtick or a `( )` group under an entry that does not start with `.*`, one with a non-ASCII character under an entry using `\b`, `\w`, `\s`, `\d` or `(?i)`, one over 4,096 characters, and one too costly to check. Any other such entry refuses nothing, and the notice names it as not refused. goose and opencode never receive the rules, so their notice still names `toolsSettings` whole. No other mirrored harness applies the field: a new chat session on codex, copilot or deepseek whose spec sets it gets the same one-row notice naming `toolsSettings` whole (`spec_hooks.spec_tools_settings_applied_nowhere`; see the per-harness rulings, note 11). On `claude` the same two gate rows refuse what `shell.denyByDefault` and `fallbackAction: "deny"` do not allow, on every approval mode: the client reads both allowlists from the spec it projects and stamps them on its session's requests, a native sub-agent's included, and the settings seed adds `permissions.ask` rules for `Bash` and the file-write tools while either is set, so claude asks about those calls. With no KAS policy there, an `allowedTools` naming the shell lifts `denyByDefault` only when the spec has no `deniedCommands`. A session in `bypassPermissions` skips the ask. `deniedPaths`, `web_fetch.blocked` and the other entries are not carried on `claude` (`docs/system-specs/modules/security.md` § claude spec allowlists). A new claude chat session's notice therefore names only what of the field it still does not apply, never a `shell.denyByDefault` or `fallbackAction: "deny"` allowlist it enforces (`tools_settings_reach.tools_settings_unapplied`). |
| `hooks` | object | Event-keyed hook lists, stored camelCase (`preToolUse`, `postToolUse`, `userPromptSubmit`, `agentSpawn`, `stop`). Crew merges your `kiro_hooks` config and, when autoimport is on, scripts discovered under `~/.kiro/hooks`, capped per event by `_MAX_USER_HOOKS_PER_EVENT` and in total by `_MAX_TOTAL_USER_HOOKS`. This field is the object form only, which is kiro-cli's own schema. The SOURCE that feeds it, `agent.kiro_hooks` in `~/.kiro/crew/config.json`, additionally accepts a kiro-agent hooks ARRAY — `{name, description?, trigger, matcher?, action, timeout?, enabled?, confirm?}` documents, on the fifteen trigger names of kiro-agent's alias table (with `PreCompact`, `PostCompact` and `SubagentStop` from the pinned engine) in any of their spellings — and projects it onto this object: only a `command` action on the five triggers kiro-cli names is emitted, so an `agent` action, the other ten triggers and the per-hook `name`/`description`/`timeout` stay in your config without running there, and `enabled: false` or `confirm: true` keeps the hook out of the emission entirely (and out of the autoimport scan). See `steering-and-hooks.md` for that field. No KAS wire slot, so `UNSUPPORTED_SPEC_KEYS` drops the key from the agent Crew injects over the wire. On KAS, Crew's own turn loop fires this field instead (`agent_sdk/spec_hooks.py`, gated on `SessionCapabilities.crew_fires_spec_hooks`), through the same hook-store path as a Hooks-page hook: the `capabilities.script_hooks` gate, the sandboxed spawn, the timeout, a PreToolUse exit 2 that blocks the tool, and a hook a policy refused to run, which blocks it too with the refusal as the reason (a crash or timeout warns and the tool runs, as on kiro-cli). An entry's `max_output_size` applies too: its stdout past that many UTF-8 bytes is cut after redaction and ends in a truncation marker, and a larger value, or none, leaves the 64 KiB cap on every hook's stream. Its `cache_ttl_seconds` is not honoured: the hook runs on every event, and the log names each such hook once. A PreToolUse hook runs only on a call that reaches Crew as a permission request, so the KAS projection adds an `ask` rule for every capability that such a hook's matcher covers, this spec's or a Hooks-page one's (`kas_permissions.withhold_hook_gated_auto_approval`). That includes the shell and filesystem, and a spec with no `permissions` at all: a session answer Crew saved, a KAS default or a user-scope rule can otherwise decide the call without a request, and an explicit `ask` outranks all three. A shell `ask` comes with a `deny` naming a command nobody runs (`kas_permissions.UNPARSEABLE_SHELL_GUARD`), so a command KAS cannot parse stays denied. Crew's own answers for what `allowedTools` granted read the policy before these asks, so a hook does not make a granted shell, filesystem or MCP tool prompt. Each MCP tool the policy auto-approves before the asks and not after them is recorded on the entry (`kas_hook_coverage.hook_held_grants`, under `kas_permissions.CREW_ANSWERED_HOOK_HELD_KEY`, stripped from the wire), and the gate's `batch-guard-grant` row answers its permission request after its deny rows and governance on the chat, subagent and task-runner turn loops, which tell the gate the hook runs on that request, so the hook can still block it. Every other surface keeps its own approval for the call, a channel bot's turn included, since its gate is not told. An author's own `ask` or `deny` on the tool keeps it out, so it prompts as written. A grant written as a glob (`@server`, `@server/get_*`) is recorded for the tools of that server the MCP probe cache lists, so one on a server with no cached tool list, or one that names no server, still prompts, and so do the other built-ins the projection allows (`web_fetch`, `web_search`, `use_subagent`, `disclose_context`) when a hook covers them. A matcher written in an MCP form with no wildcard (`@server/tool`, `mcp__server__tool`) is matched, with the hook store's own matcher, against each real tool of each server the policy auto-approves, named as the gate names an MCP call (`@server/tool`, `mcp__server__tool`); the tool names come from the MCP probe cache (`kas_permissions.cached_mcp_tool_names`). A matcher that meets exactly one real tool gets an `ask` on that exact `<server>/<tool>` resource, so the other MCP tools keep their auto-approval and a matcher written in another case, or against a server named `srv_`, still holds the real tool. An `@server` matcher, a wildcard one (`@server/get_*`), which can meet a tool the cache does not list yet, and one whose server's tools are not cached withhold that server (`<server>/*`) when it is one of the servers the policy allows. A `mcp__` title wildcard (`mcp__server__*`), a matcher whose server the policy does not allow, or whose allowed servers cannot be listed, withholds all of MCP. Any other matcher that can reach an MCP call still withholds all of MCP. KAS lets `ask` outrank `allow`, so the call comes back as a permission request and the hook sees it. A live session keeps the batch it registered, so when a hook added later covers a capability that batch auto-approves, the next turn resets the session and the claim registers a fresh batch (`spec_hooks.invalidate_stale_kas_session` before the claim, and `spec_hooks.reproject_claimed_session` again under the claimed lease, so a turn that waited behind a busy session is not run on its stale batch). A mode switch mid-turn activates a batch KAS already holds, so when the agent it moves to auto-approves what its PreToolUse hooks cover, the turn is stopped and the next one starts a fresh session projected for that agent (`spec_hooks.refuse_stale_switch`). A switch to one of KAS's own built-in modes, which has no spec on disk, carries no spec hooks: only the Hooks page's hooks are checked, and the refusal runs before the switch is recorded on the chat slot. A process that registers no hook store (the standalone `kirocrew run` task runner) reads the Hooks page's saved hooks from disk for both the projection and the gate (`hooks.persisted_hook_store`), so they still apply there. A `confirm: true` document does not run, since Crew cannot ask for the confirmation, and a new session gets one notice naming how many were skipped. Only the first `_MAX_SPEC_HOOKS` hooks are read; the rest are named in one warning. When its own backend is KAS, a subagent, task-runner or channel turn runs its PreToolUse hooks (the Hooks page's and its own agent's spec hooks) on each permission request and refuses the call on a deny, and does not fire them again on the tool-call event (KAS sends that frame first); a subagent and a channel turn pass the spec hooks to PostToolUse too. On a backend where Crew fires the field, `kirocrew chat` runs the spec's PreToolUse hooks (with, on KAS, the user's standalone `~/.kiro/hooks/*.json` files, but none of the Hooks page's) on each permission request, before its y/n prompt, and the spec's `agentSpawn` (first message of a session), `userPromptSubmit`, `postToolUse` and `stop` hooks, without the standalone files. A tool `matcher` keeps kiro-cli's tool names (`execute_bash`, `fs_write`, and the `shell`/`read`/`write` aliases): on a PreToolUse Crew compares it with the id KAS states for the call and the kiro-cli names that id stands for (`acp/kas_permissions.KAS_TOOL_IDS_BY_KIRO_TOOL`, so `execute_bash` meets KAS's `run_command`), never with the call's title. Those kiro-cli v1 names are matcher vocabulary only: the hook's stdin carries kiro-cli V2's own names, as kiro-cli writes them (`tool_name` `shell`/`read`/`write`/`subagent`/`code` or `@server/tool`, `tool_tags`, camelCase `hook_event_name`, `assistant_response` on `stop`). A PreToolUse matcher the table does not know (`use_aws`, `disclose_context`) is kept and warned about: it meets a KAS id it matches as written. A call KAS names no tool for is matched on its title, as a Hooks-page hook is. A PostToolUse matches the same way, on the finished call's id: KAS's tool-call frames name no built-in tool, so it is the id the call's permission request stated, or KAS's shell tool for a call classified as a shell command; a call neither names keeps title matching. A PostToolUse fires once per call, on its terminal result. goose and opencode get the same treatment: their session carries no hooks field either, and every tool call arrives as a permission request, so Crew fires the field there too. A tool matcher meets the tool name the harness states on the call's first `tool_call` frame (goose's `_meta.goose.toolCall.toolName`, opencode's `title`), mapped back to kiro-cli's names (`acp/harness_tool_names.py`, so `execute_bash` meets goose's `shell` and opencode's `bash`). An `mcp__server__tool` matcher meets an MCP call too: goose names the server itself, and opencode's fused `<server>_<tool>` title is split against the servers Crew placed on the session and the ones opencode's own config mounts (which Crew reads back when the session starts, so `mcp__docs.server__lookup` meets a `docs.server` tool even though opencode writes it `docs_server_lookup`; a config with more than 256 such rewritten names, or a name over 256 characters, refuses the session rather than leave one out), and also at every `_` for a server neither names; every split is kept. When the fused title is also one of opencode's own tools (`apply_patch`), that tool's names are kept too and its kiro-cli name stays first, so the hook's stdin still reports the built-in, `write`, as `tool_name`. On these backends and KAS a matcher may also be written in kiro-cli's other kinds: `@server/tool`, the form Crew builds for an MCP call from the server name the harness states, with one literal server name (no glob, so `@*/tool` is refused) and a tool part of the matcher's own characters plus `?` (`@server/*`); `@server`, every tool of that server; `@mcp`, every MCP tool; `@builtin` and `@builtin/<glob>`, built-in tools only; a glob with `?`; and kiro-cli's tags `read` (`fs_read`, `grep`, `glob`, `code`), `write`, `shell`, `web` and `subagent`. The gate gives each call the names these meet (`spec_hooks.spec_hook_kind_names`), for spec hooks only. Only this conversion accepts them, in either hook shape (`spec_hooks._SPEC_MATCHER_RE`); the merge that writes kiro-cli's materialized spec keeps its own rule. On those two backends the spec is read from the checkout's `.kiro/agents` first, then the user level, the same order their MCP projection resolves it in, but a project agent's hooks run only when that checkout is trusted to choose its MCP servers (`acp/session_mcp.py`, `_project_mcp_trusted`), and otherwise the user-level spec of that name supplies the hooks; a project spec that cannot be read blocks every tool call. KAS reads the user level, then, for a name it does not declare, the crewmate file the session is handed (a live Bot's own file, else one no live Bot owns when the folder declares no agent of that name; `kas_project_hooks.kas_handed_mate_file`), then a project-only agent's `hooks` when the folder's project-hooks choice is on (see the KAS checkout rules above). A Bot's worker is read as its session's merged spec (`mate_worker.mate_service_scope_spec`), so the hooks the Bot's file carries fire there (`mate_spec_policy`); the Bot's own chat runs the stock conductor spec. As on KAS, this is the chat, subagent and task-runner turn loops, and a channel bot's turn (Slack, Discord, Telegram and the other transports whose turns run through `messaging/driver.py`'s `TurnDriver`, fired by `messaging/tool_hooks.py`), which fires the spec's hooks on every turn that admits tools, a room's included, while the Hooks page's own observer hooks and, on those events, the user's standalone `~/.kiro/hooks/*.json` files keep their operator-only rule. Slack's native path (review-mode channels, `messaging.use_transport = false`) runs only the spec's PreToolUse hooks, on KAS with the user's `~/.kiro/hooks/*.json` files folded in, on each permission request after the security gate's deny and before any approval, its auto-approve included (`channel_spec_hooks.py`); a channel bound to a Crew agent record is gated by the agent that record runs, and the spec's other events and the Hooks page's PreToolUse hooks do not run there. A channel-agent turn (`channel.py`) runs only the spec's PreToolUse hooks, on KAS with the user's `~/.kiro/hooks/*.json` files folded in, on each permission request before any approval (`channel_spec_hooks.py`); the spec's other events and the Hooks page's hooks do not run there. claude and codex do not run the whole field yet: each approves some calls inside the harness without asking, and a PreToolUse hook would be skipped on those. A Hooks-page PreToolUse hook does run on a claude permission request, and its kiro-cli matcher meets claude's built-ins by the name the adapter stamps on the call (`acp/harness_tool_names.CLAUDE_TOOL_IDS_BY_KIRO_TOOL`, so `execute_bash` meets `Bash` and `fs_write` meets `Write` and `Edit`). On claude Crew fires the other four events (`postToolUse`, `userPromptSubmit`, `agentSpawn`, `stop`) on the chat, subagent and channel bot turn loops, so the default agent's `execute_bash` audit hook runs there: a claude call that asked permission is named through the same table (`Edit` meets `fs_write`), and one of kind `execute` that did not is named `execute_bash` for a matcher, and `shell` on the hook's stdin. Its `preToolUse` hooks do not run, and a new chat session whose agent has one gets a notice; nothing gates on the spec there, so one that cannot be read runs no hooks rather than blocking a call. codex gets the same four events: under the `read-only` mode Crew sets, it runs reads and commands that stay inside its own sandbox without asking, so its `preToolUse` hooks do not run either and get the same notice. A codex call is named for these matchers through codex's row in `HARNESS_TOOL_TABLES` (`CODEX_TOOL_IDS_BY_KIRO_TOOL`, the tools codex-acp 2.3.0 offers its model), read off what codex-acp writes and never off the title: a command, including a read, search or listing codex parsed from one, meets `execute_bash`, a file change meets `fs_write`, and a hosted web search meets `web_search`. An MCP call, which codex-acp also sends as kind `execute` but marks as MCP, gets no codex name, so an `@server/tool` matcher meets it instead. codex has no grep, glob, web fetch or subagent tool, and Crew gets no result for its `view_image` call, so a `postToolUse` matcher for `fs_read`, `grep`, `glob`, `web_fetch`, `use_subagent` or `code` meets no built-in call. The session's notice names it and says it still runs after an MCP tool with the same name. pi does not run the field either: it is handed no agent spec, and Crew does not fire the field there, so a new pi chat session whose agent has hooks gets a session-start notice, and the backend card lists `hooks` as not applied. On the dashboard, the notice for a backend where nothing runs the field ends in a Dismiss link: one click hides it in every later session for every agent, and the choice is backed up with the other dismissed tips. A notice that names a `preToolUse` hook has no link and always shows, because such a hook is there to refuse calls. It changes what the dashboard draws, not which hooks run, and the backend card still lists `hooks`. kiro-cli runs the field itself, so Crew never fires it there. On kiro-cli's v2 engine that includes `userPromptSubmit`, whose stdin `prompt` is then the whole prompt Kiro Crew sends (on a session's first message the agent prompt, rules, memory and context around the typed message, and Kiro Crew's per-turn context on later ones) rather than the user's message. A hook Kiro Crew fires in a dashboard chat or on a channel turn that runs the Hooks page's hooks, such as a Slack 1:1 DM, gets that message, with none of the agent prompt, rules or memory (a dashboard turn can still put Kiro Crew text before it, which can be long, such as background context an app queued; on the other channel turns a spec hook Kiro Crew fires reads the backend's prompt too); `steering-and-hooks.md` states the remedies. |
| `slashCommand` | any | No KAS wire slot: a KAS session runs without it, and the chat shows one notice at session start saying so. Nothing else in this tree reads it. |
| `toolAliases` | object | Maps a Connections-exposed MCP tool to the short name a `@alias` reference in `tools` / `allowedTools` resolves through. On the default spec's rebuild Crew recomputes it from the connector registry, dropping the pairs its own record proves it wrote and keeping the rest, whose authorship is unproven and therefore yours (`agent_materialization/mcp_aliases.py`, `_reconcile_tool_aliases_from_disk`). It reconciles the path it is given, so a spec that rebuild does not touch keeps whatever it holds. A non-dict value there is replaced rather than merged. |
| `managedToolPolicy` | object | Which of Crew's managed tools an agent may NOT reach. Read per session by the dashboard (`dashboard/handlers/sessions_parts/tool_policy.py`), which treats a non-object as unreadable rather than absent — the operator wrote something and its meaning is unknown. On an app agent this is CONTAINMENT, not preference, so the framework owns it and a rebuild overwrites it (`apps/bridges_agents.py`). `exclude` lists tool names every managed server hides and refuses (an entry starting with `@`, `*` or `?` is matched against `@<server>/<tool>` instead); the answer also carries each `excludedTools` entry that starts with `@`, `*` or `?`, which every managed server matches against its tools' `@<server>/<tool>` with `*` and `?` as KAS does, so a per-tool exclusion holds on harnesses that mount the server whole. `honourToolRefs: true` (default `false`) also reads the spec's `@<server>/<tool>` entries in `tools` as an include list, for each of Kiro Crew's managed servers (`kirocrew-core`, `kirocrew-dashboard`, ...): when every ref to that server names one tool, with no bare `@<server>`, no glob tool part and no `*`, that server lists only those tools and refuses any other call. A whole-server grant, or a spec without the key, gets the full tool list. A non-bool value is unreadable, so calls are refused until it is fixed. `excludeServers` lists managed server names withheld whole: each one lists no tools and refuses every call (the app framework writes it for a managed server whose tool declaration it could not read). A value that is not a list of server names is unreadable. |

### MCP servers

| Field | Type | Effect |
|---|---|---|
| `mcpServers` | object | Name → server entry. The keys become the roster's server chips (`_mcp_server_names`). A local entry may carry `command`, `args`, `type`, `env`, `timeout`, `disabled`, `disabledTools` and `autoApprove`, and Kiro Crew's own opt-in `x-kirocrew-session-label` (a per-session `KIROCREW_SESSION_LABEL` for a server Crew does not own; the App Kit manifest reference documents it). On the default agent, `x-kirocrew-copied: true` marks an entry Kiro Crew copied from `~/.kiro/settings/mcp.json`: the next rebuild removes it once no MCP config declares that server, and deleting the key keeps it. On KAS, a server a global MCP config switches off (`disabled: true` in `~/.kiro/settings/mcp.json`, which is where the MCP Servers switch writes) is not started even when its entry here says `disabled: false`; when `tools` names it, the new chat's notice names it and says how to turn it back on. On a KAS engine that reads a session-level server's start budget (0.66.111 on), a local server of the agent the session runs goes in the session's own server list, so it is started once with the classic `initialize`, as kiro-cli starts it, instead of being probed with `server/discover` and started again; its entry may name `"versionNegotiation": "auto"` to keep the probe. A local server of an agent another agent runs as a sub-agent on KAS (named in its `availableAgents`) stays in this agent's own block, so it starts only when the sub-agent runs, and goes out with `"versionNegotiation": "legacy"` unless its entry names a value or the session's own agent declares that server exactly alike, so it too starts once. The agent the session runs keeps its server in the agent's block when a global or workspace `mcp.json` names it too, another agent of the session declares it, the agent's `tools` does not take the whole server (`*` or `@<server>`) or an `excludedTools` entry may match one of its tools (the server, one of its tools, `@*`, a tool id such as `mcp_<server>_<tool>`, or a glob that may match one of those, such as `*delete*`; `@powers` and a glob such as `shell*` or `@other/*` match none), its `env` holds a `${NAME}` reference, the session runs in a remote workspace, or the entry carries a key Kiro Crew cannot send there (anything but `command`, `args`, `env`, `type`, `timeout`, `timeoutMs`, `versionNegotiation` and `waitForReady`, counted after `autoApprove`, `disabledTools`, `disabled: false` and the session-label opt-in are taken out). An entry that sets `"waitForReady": true` makes the engine hold each prompt until that server has connected, for at most its `timeout`. While the agent has one, on KAS its local servers go in the session's list only when every server of its block can; then that server starts right after Kiro Crew's own servers and the engine also holds the start of a new chat until it has connected, and otherwise none goes there and that server starts first in the agent's block, wherever it sits in this map. A shared (pooled) server that sets it is waited for the same way when this agent loads it. |
| `includeMcpJson` | bool | Whether the backend also loads its global `mcp.json`. Crew's own generated specs pin `false` (shipped in `defaults.json` and re-pinned by `_refresh_dynamic_fields`), so for those a spec's own `mcpServers` is the complete set. Absent from an agent file, kiro-cli reads it as `false` (`#[serde(default)]` on a `bool`; only its built-in default agent sets `true`), and so does KAS's tool filter, so Crew synthesizes no default. On the Kiro CLI harness Crew's MCP rewriter still pools a stubbed global `mcp.json` server into an agent unless the spec states `false`, so there an absent flag behaves as `true`, but only for a server the agent's `tools` names (`*`, `@server` or `@server/tool`); any other is left to kiro-cli's own merge, which loads it only for `true` and applies `tools` itself. The exception is a server whose env holds a `secret://` reference: that merge would start it with the literal reference, so the agent gets a stub that starts nothing and offers no tools in its place. kiro-cli also takes the `useLegacyMcpJson` spelling. On KAS only `false` travels, because there `true` mounts every MCP tool on top of `tools`, while on kiro-cli it only lets `tools` name the `mcp.json` servers. The global and workspace `mcp.json` servers a KAS agent does not declare, or declares but an MCP config scope switches off, are excluded as `@server` unless the spec states `true` under either spelling (Kiro Crew's own and the mandatory servers excepted), because KAS would otherwise start them for `tools: ["*"]`. Crew carries that opt-in to the exclusion itself, so a `tools` ref still reaches its server. Agent files that already existed when Kiro Crew first ran a KAS session with this rule, and state neither key, keep KAS's earlier behaviour; Kiro Crew records them once in its data home and never edits the files. KAS expands only `${NAME}` in the `mcp.json` files it reads, never kiro-cli's `${env:NAME}`, so a server it starts for an opted-in agent whose `env` or `headers` spell `${env:NAME}` is started through Kiro Crew's own launcher instead, where both spellings resolve as on kiro-cli; one in a server's `command`, `args` or `url`, or in a server with a `cwd` or an `oauth` block, stays literal, and the launcher picks up an edit of the file when the next chat starts or its MCP servers are reloaded. |
| `includePowers` | bool | Whether the backend also unions in its Powers tools. Same shape and same absent-default rule as `includeMcpJson`, but either bool travels. It widens which tools are VISIBLE, not which are auto-approved: a tool it reveals still has no `permissions` rule, so KAS resolves the call to `ask`. |

`autoApprove` inside an `mcpServers` entry is the SECOND way a call skips the
gate. Neither runtime reads the key itself: kiro-cli has no such field and ignores
it, and KAS has no slot for it. So each verb governance keeps becomes an
`@server/tool` grant where the session starts: in the `allowedTools` of the agent's
skill view on kiro-cli (the copy of the spec Crew rebuilds at every spawn, for every
agent, a custom one included) and in the `permissions` derivation on KAS. The spec
file itself is never given the grant, so it goes as soon as the verb does. The
runtime then approves the tool locally and emits no permission request at all, so
Crew's callback never runs. A kiro-cli session that runs the authored file instead
(`agent.native_skill_projection` off, or no view could be prepared), and `kiro-cli`
run outside Kiro Crew, ignore the list and ask; to auto-approve a tool there, name it
in `allowedTools` as `@server/tool`. Crew's own
managed server entries ship without an `autoApprove` key, and Crew's own writers
are barred from adding one. That is a rule on the writers, not a property of the
file: the managed-server refresh preserves user customizations on an existing
entry, so a hand-added `autoApprove` reaches the map and, by default, survives.
What removes one is governance — `_strip_ungoverned_auto_approve` drops any the
ceiling has not cleared, and drops any verb no server spec declares once the
operator sets `mcp.honour_auto_approve` to `false`. A verb a managed or edition
spec declares is kept on an ungoverned host either way. The same filter also
drops the whole `autoApprove` of a server that a `hooks.confirm_tools` pattern
in `config.json` names, so the operator's confirm list outranks any verb a
spec declares. Both decisions are
recorded as security events: `mcp_auto_approve_withheld` for a grant taken away,
`mcp_auto_approve_honoured` for an owner-written one kept.

On the KAS wire, `headers` are withheld from every entry and `env` is filtered
per key — `env`
routinely holds tokens, and a remote entry's `headers` can hold a static
`Authorization`. Three `env` exceptions. A literal on a server Crew did not
author survives only when it is exactly `true` or `false` (any case), its key is
not credential-shaped (`TOKEN`, `SECRET`, `PASSWORD`, `KEY`, `accessKey` …), and the
credential redactor would not rewrite it. So `FEATURE_X_ENABLED=true` reaches the
server, and `LOG_LEVEL=debug`, a number, a URL or `API_KEY=…` does not; withheld keys are named in the log. A new chat shows a one-line notice only for a local (command) server Crew and the edition do not ship whose env the local launcher could not carry, and only when turning on Share for it fixes that (no lost key is one the gateway keeps from a shared server): it names the server, never a key, a value or a config term, and points to Share in MCP Servers → Sharing. A remote (url) server whose headers stay withheld (an `sse` entry, below) is named in the log only, since nothing on Crew's side supplies them. A value that is exactly `${NAME}`
survives on any server when the edition lists `NAME` through
`McpToolingProvider.kas_relayed_env_references()` (the public build lists none),
or when `NAME` is in the session's own extra environment under a name `agent.env`
would accept (no credential, no name Crew, the sandbox or the launch owns, such as
`PATH`, `KIROCREW_*` or `CODEX_HOME`) and the agent env scrub keeps;
KAS resolves it at spawn, so only the name crosses the wire. Any other reference
is withheld, because KAS's own environment holds credentials such as
`KIRO_API_KEY`. A withheld value still reaches a stdio server, as it does on
kiro-cli: Crew keeps it in an owner-only launch snapshot under the data home's
`kas-mcp-launch/` and hands KAS its own launcher in the server's place, which reads
the snapshot and starts the real command with those values. A `${NAME}` in such a
value is filled in from the gateway's environment and `agent.env`; one the gateway
does not have stays the text `${NAME}`, as on kiro-cli. The exception is a key set
to a reference to itself, such as `AWS_CONFIG_FILE: ${AWS_CONFIG_FILE}`: KAS hands a
server its own environment, so when the gateway lacks that variable the key is left
out of the snapshot and the server keeps the value the engine passes it, if any
(a per-process variable the engine was started with, for one); at the `INFO` log
level the gateway log names the server and key once. Only the launcher, the
agent and server names and a version cross the wire, so `session.json` never holds
the value. The reference is the same for every session of the agent, because KAS
runs one copy of a server per engine process and restarts it whenever a session
declares it differently. The same launcher also gives each stdio server KAS starts
for you what a server started by kiro-cli inherits from it: the Kerberos cache
pointer (`KRB5CCNAME`) and, when the agent's sandbox forwards your ssh-agent,
`SSH_AUTH_SOCK`. A value your entry's `env` sets wins. A remote entry's `headers`
(`type` `http` or `sse`) reach the server the same way: the snapshot holds its `url` and `headers`, and KAS starts
the launcher as a local stdio server that relays each message to that url with
the headers added and follows no redirect. Like KAS, it falls back to the older
`sse` transport when the server refuses streamable HTTP. A remote entry can
also name a `headersHelper`: a command whose stdout is a JSON object of headers,
written as an argv list or as a string run with `/bin/sh -c` (a string is ignored
on Windows). It never crosses the KAS wire. The bridge runs it on this machine,
with `KIROCREW_MCP_TARGET_URL` set to the entry's configured `url`, before the
first request and once more after a 401, then sends that request again once; the
older `sse` transport does the same, though it posts to the message path the
server names, which can differ from that `url`. Its headers are laid over the
entry's own `headers`. An entry with a helper and no static `headers` is bridged
too, so the plain-`http://` rule below applies to it as to one with `headers`:
the helper's headers go in cleartext unless
`agent.kas_refuse_plain_http_mcp_headers` is `true`.
One run may take 20 seconds and print at most 16 KB, and its stderr is discarded.
A failed run, or one header that cannot be sent as printed, refuses the request
instead of sending it without them. On Windows a bare helper name is looked up on
`PATH` only, never in the working folder. The project MCP approval card shows a
helper the way it shows a command. KAS starts any entry that carries a `command` as a local process, so a
remote entry (a `url` with a `type` of `http` or `sse`, or with a blank
`command`) is sent without its `command`; the placeholder the agent schema
requires, such as `"http"`, would otherwise start a program by that name, and
its `headers` would not reach the bridge. KAS connects only to an `https://` url or `http://` on this machine
(`localhost`, `127.0.0.1`, `::1`), so a plain `http://` url to another host with no
`headers` and no `headersHelper` does not run, and the session notice names it. One
with either still connects through Crew's bridge, which sends the headers in cleartext, unless
`agent.kas_refuse_plain_http_mcp_headers` is `true` (off by default); then it does
not run either, and the notice names it. With
`agent.mcp_registry_mode` on, Crew withholds every server it did not author, and the
notice names them; it also names Crew's own servers, which KAS drops when the Kiro
profile is registry-governed, since KAS then runs only the admin's registry servers.
A withheld server that `~/.kiro/settings/mcp.json` (or the one under `KIRO_HOME`)
or the session folder's `.kiro/settings/mcp.json` declares as `"type": "registry"`
(and does not switch off)
is not called one that will not run: KAS reads those files itself, so the notice
says KAS starts it from there when your profile's registry lists it.
When the engine announces that it accepts registry pointers, Crew instead sends a
`"type": "registry"` entry of yours as a pointer that keeps its `command` and `args` but
not its `env` (Crew's own servers are sent as before), with nothing to set.
For a server's `oauth` block, Crew always sends its `clientId`, `redirectUri` and
`oauthScopes`, never its `clientMetadataUrl` or `clientSecret`. A block that keeps
nothing Crew can send is withheld whole, and the session notice names its server. A
block that names a `clientSecret` is withheld the same way, unless it keeps a
`clientId` and the engine announces that it takes the secret (KAS 0.66.135 with `agent.kas_persist_mcp_sign_in`
on): then Crew sends the block without the secret, sends the secret through
`_kiro/mcp/oauth/setClientSecret`, and the notice does not name the server. And
`KIROCREW_HOME` survives for Crew's own managed servers,
because it pins the data home — but only as a literal containing no `${`, since
KAS would expand a reference under that name too. That recorded pin is also
**write provenance**: the shared-home write guard reads it back from every managed
entry to decide whether the shared `~/.kiro/agents` specs belong to this
instance — specs pinned by a different home (or by nobody, or with disagreeing
pins) refuse the rewrite.

**Servers added to a template from outside its spec.** A server the user approves
for a template (on a change card) is kept in `template-mcp-additions/additions.json`
under the data home, keyed by template name, never in the spec file: the conductor
installers rebuild their `mcpServers` from scratch, and a third-party installer may
rewrite its own spec. Each entry holds only `command`, `args`, `env`, `url`,
`headers`, `type`, `timeout` and `waitForReady` plus who approved it, when, and on
which card (`template_mcp_additions.ENTRY_KEYS`); `autoApprove`, `allowedTools` and
every other key are refused on write and skipped on read, so a merge adds a server
and never trust. `waitForReady` is a bool that grants nothing: it makes each prompt
wait until that server has connected, and an addition that sets it is merged first
in `mcpServers`, so it starts in the engine's first connect batch. Where it is merged, ADD-only (a name the template already declares keeps its
own entry, unless that entry declares only a restriction, `disabled` /
`disabledTools`, which then narrows the approved entry), with its `@server` mount added to `tools` and nothing added to
`allowedTools`; a managed server launches with its current invocation, not the stored one, which names an
installed version's runtime (`with_managed_launch`), and any other command inside the
desktop app's runtime follows a renamed runtime directory
(`platform_compat.current_bundle_command`):

| Template | Merged by | Reaches |
|---|---|---|
| `kirocrew` (default), `kirocrew-worker` | mount-only only: a request from either is recorded once under `kirocrew` with `mount_only: true` (Settings > Developer > Agent MCP servers records `kirocrew-dashboard` and `kirocrew-debug` there too, sending no entry: `template_server_request.MANAGED_MOUNT_ONLY_SETS` names the two the gateway builds the managed entry for) (a plain addition, and any addition under the worker, is refused with `DEFAULT_REASON`, because the MCP page's own add approves every tool). `spec_rebuild.rebuild_agent_config` merges it with `template_mcp_additions.reconcile_default_spec`, stamps the entry `x-kirocrew-card-addition` (the managed refresh keeps that stamp on an opt-in managed entry such as `kirocrew-dashboard`, `managed_mcp.refresh_managed_servers`), and removes a stamped entry and its bare `@server` refs once its record is gone (the card's Undo) unless an MCP page scope launches that name (`page_launched_names`: a `command` or `url`, not a toggle stub), keeping per-tool refs; `sync_shared_server_refs` never writes the bare `@server` grant for it | the default agent and, through its mirror, the worker; every harness that runs a spec's servers |
| the conductors (`kirocrew-conductor` and its `kirocrew-ledger-conductor` alias, `kirocrew-pipeline-conductor`, `kirocrew-security-conductor`) | `conductor_agents._merge_template_additions`, right after `_conductor_mcp_servers` | every harness; the alias reads and writes its successor's record |
| every other template Kiro Crew writes (the heartbeat, the background agents, a Bot's own service templates) | not covered: refused (`BUILT_IN_REASON`, `CREWMATE_REASON`) | — |
| any template Kiro Crew does not write (third-party, hand-written) | at spawn, never into its file (`merge_at_spawn`): `harness.kas.resolve_projected_spec` and `session_mcp._session_spec_and_snapshot_for` | only `ACP_BACKENDS_TEMPLATE_ADDITIONS_AT_SPAWN` (KAS, claude, codex). **Not kiro-cli**: it loads `--agent` from disk with no per-session channel for a whole spec, and Crew never writes a spec it does not own, so `addition_support` answers unsupported with a reason the card shows |

`kirocrew doctor` lists each template's additions (`mcp additions:` rows).

### Model

| Field | Type | Effect |
|---|---|---|
| `model` | str | The pin. `"auto"` means "no pin, defer to the tier below". `spec_model` coerces a non-string to `"auto"` — the same rule the execution path applies — so a foreign `{"id": "..."}` value reads as no pin rather than as a provider-prefixed id kiro-cli would reject. Not projected on the KAS wire. |

Two sidecar values in `~/.kiro/crew/agent_model_state.json` travel with `model`
and must never be written into the spec (`lift_and_strip_bookkeeping` lifts and
strips them): `model_managed`, whether the pin tracks shipped defaults or is
frozen as your explicit pick, and `cc_model`, a per-agent model for the
`claude_code` provider, which cannot pick one from the spec the way kiro-cli
does.

### Resources

| Field | Type | Effect |
|---|---|---|
| `resources` | list | Two unrelated URI schemes and one object form in one list. |

`skill://<glob>` maps skills to the agent. `skill_resource_uris` reads them in
order and `expand_skill_uri` turns each into an fnmatch glob over real paths:
`~/...` against your home, `/abs/...` verbatim, and anything else
workspace-relative. A relative glob anchors at the `project_dir` the caller
supplies — the session's own project, on every path that resolves skills for a
prompt — and only with no project supplied does it fall back to three levels above
the spec file (`<project>/.kiro/agents/foo.json` → `<project>`).
`agent_skill_globs` is what the rest of the product asks.

To map an installed app's skills, use the namespaced path. `_register_skills` in
`src/kiro_crew/apps/bridges_skills.py` links every app skill at
`skills/<app>/<skill>/SKILL.md` under the skills directory (`~/.kiro/crew/skills`,
or `$KIROCREW_HOME/skills` when `KIROCREW_HOME` is set). Map each skill as its own
entry, `skill://~/.kiro/crew/skills/<app>/<skill>/SKILL.md`, or all of an app's
skills at once, `skill://~/.kiro/crew/skills/<app>/*/SKILL.md`. A `~/` URI expands
against your home, not `KIROCREW_HOME`, so with a relocated data home write the
absolute path instead. Registration also adds a flat `skills/<skill>` link, but only as a
convenience. It is skipped when the skill has the same name as its app (the flat
path is then the namespaced directory itself), when the name is reserved
(`auto`), and when a real directory of that name already exists. When two apps
ship a skill of the same name, the flat link points at the one registered last.
Never map an app skill by its flat path.

When a builtin skill moves (`_RELOCATED_SKILLS` in `skills_builtin_sync.py`), its old
`SKILL.md` is set aside, so a mapping of the old path would load nothing.
`agent.migrate_relocated_skill_uris` runs on every agent-config rebuild and
rewrites such a `~/` or absolute `skill://` entry in each JSON spec under
`~/.kiro/agents/` to the new path, keeping its place and its `~/` form. It
drops the entry instead when the spec already maps the new path, and acts only
once the new `SKILL.md` exists and the old one is gone. Workspace-relative
entries, wildcards and markdown specs are left alone, and so is an enrolled
member's spec: it is a saved capability generation whose digest the intent
records, so it picks up the new path when the member is re-saved in
Capabilities. The enrolment is read only for a spec whose mapping the pass
would rewrite, so the pass reads no capability state for a spec with nothing
to move.

`file://<glob>` is a steering glob, and a narrower mechanism than it looks:
`_load_steering_resources` in `src/kiro_crew/context_assembly/agent_spec.py` reads `resources` from
`kirocrew.json` specifically — not from the session's active agent — anchors
each pattern as kiro-cli does (a relative one at the session's project, or at
`$HOME` with none bound; `~/` at `$HOME`; an absolute one at its glob-free
prefix), adds kiro-cli's inherited defaults (global steering, and the project's
steering and `AGENTS.md`), and admits only `*.md` files that stay under their
entry's anchor and are not sensitive locations. The load keeps at most 64
documents and 65,000 characters, whole documents in load order, and names the
documents it left out.

A knowledge base is the one entry that is an **object**, not a URI: kiro-cli
documents `{"type": "knowledgeBase", "source": "file://./docs", "name": ...}` in
the same list and no string spelling exists for it. This reader checks shape
only — a URI string or an object, the contract kiro-cli itself reports as
`resource must be a string (file:// or skill://) or an object` — and leaves the
keys inside to the backend. Crew never reads the entry: no document, no budget
spent, no path derived, so the admitted roots are unchanged.
On KAS, `to_client_custom_agent` sends a valid object with only the keys KAS's
`KnowledgeBaseResourceSchema` names (`acp/kas_spec_carry.py`): `source` must be
`file://` with a path; `~` and `$VAR` are expanded as in a prompt path; an absolute path must not be
a sensitive location and a relative one may not use `..`; each other key must
have its schema type. Any other object is dropped and the session-start notice
names it as `resources[<index>]`, because one KAS refuses drops the whole agent.
A KAS session offers the `knowledge` tool, which searches these bases, when the agent's `tools` list covers it
and kiro-cli's `chat.enableKnowledge` is not `false` (unset means on); the handshake carries that setting once per
process, so a change applies to the next one. The value is read from the workspace that started the process,
so a sub-agent sharing it gets that value even if its own workspace sets another.
Engine 0.66.179 asks for approval only for an `add` of an existing path and for an `update`. `search`, `show`,
`status`, a text `add`, `remove`, `clear` and `cancel` run without `session/request_permission`, so Crew's
approval gate does not see them; a search reads the indexed content with no prompt, filtered only by
`fs_read` deny rules.
In capability management (`agent_capabilities._rows`) each object is a
`resources` row of its own, keyed `<type>:<name>` (`<type>:<source>` when it has
no name; `agent_capabilities_resources.py`). The key comes from the object's
identity, not its content, so an edited knowledge base stays one changed row. Two
different entries sharing a key leave the spec `invalid_spec`, since a row's key
may not depend on what else the list holds. The row's value is the object. An
enrolled member carries it into its copy unchanged and in place, the owner can
remove it and set it back to Inherited, and a Parent that adds or changes one
waits for approval like any other `resources` change. The editor cannot set an
object row, since no string spells it. A Bot's **Add abilities** copies an object
into the Bot's own file as written (`mate_worker_kit`), and the worker merge
carries it onto the worker spec (`mate_worker.worker_additions`,
`merge_worker_spec`), so KAS is sent what a session of the agent itself is sent.
Both dedupe `resources` by the same row key (`mate_worker.resource_entries`): an
entry whose key the Bot or the worker base already holds is skipped, never added
twice. A relative `file://` entry is copied as written, because its anchor is the
session's folder, not the folder the spec file lives in.

`_skills_injection_plan` is the single decision for `skill://`. It reads the
mapping, and only an unmapped custom agent's row also depends on the harness:

| Agent | `skill://` mapping | kiro-cli | KAS, Claude Code and every other harness |
|---|---|---|---|
| `kirocrew` | none | whole catalog, injected by Crew | whole catalog, injected by Crew |
| `kirocrew` | mapped | mapped set only, injected by Crew | mapped set only, injected by Crew |
| custom | none | inherited skill trees, injected by Crew | nothing |
| custom | mapped | mapped set only, injected by Crew | mapped set only, injected by Crew |

A crew's private copy of `kirocrew` (the dashboard forks a template on the crew's
first definition edit and names the copy after the crew) takes the `kirocrew` rows
too: its lineage, not its name, says it is the default agent
(`agent_discovery.is_whole_catalog_template`). A copy of a custom template stays a
custom agent.

`kirocrew-worker` takes the `kirocrew` rows (`WHOLE_CATALOG_TEMPLATES`): its
`skill://` entries are the default's own, so it maps nothing exactly when the
default maps nothing. A Bot's conductor and worker take the `kirocrew` rows
too, being default agents (`KIROCREW_DEFAULT_AGENT_NAMES`, which the set is built
from), except that on kiro-cli an unmapped one gets the inherited skill trees. In
every row the `skill_search` scope is the same set the skill directory lists, plus,
for a custom agent, the skills its own `permissions` allow by name (below).

The inherited trees are what kiro-cli gives a custom agent by default:
`~/.kiro/skills` and the workspace's `.kiro/skills`
(`agent_discovery.inherited_skill_globs`). Crew turns kiro-cli's own inheritance
off on native launches to bound the startup catalog, so it supplies these trees
itself, and the native view gets `skill_search` to load them. The rule is
keyed on the harness label a turn is built with: the backend carrying that label
must have `SessionCapabilities.inherits_kiro_default_resources`, which only kiro-cli has.
A chat or member session is built with its served harness's label, and KAS's is
`kas`, not `acp`, so there an unmapped custom agent on KAS, Claude Code or any
other harness gets no skill directory. Its `skill_search` scope holds only the
skills its `permissions` allow by name (below). Map its skills with `skill://`
entries to give it any others. Webhook turns from
`/api/hooks/agent` follow the same rule: their first turn is built with the
served label too, so on KAS its skill directory and `skill_search` scope are the
ones a KAS chat gets.

On kiro-cli, a workspace that
sets `chat.disableInheritingDefaultResources` gets none, and so does an agent that
excludes or disables `skill_search`.

A custom agent also reaches each skill of `~/.kiro/skills` or a trusted workspace's
`.kiro/skills` that its own `permissions` allow by name, through `skill_search` and
a `$name` token (`agent_sdk.named_skill_allows.with_named_skill_allows`). Kiro
cloud's replica is left out, because only KAS loads its skills and applies the
organization's policy to them. A skill counts when a plain
`{"capability": "skill", "effect": "allow", "match": [...]}` rule lists its name
literally. A pattern entry, or a rule with any other key, names no skill. The KAS
projection keeps each such skill for the same spec's own skill tool. On every
harness, Crew's scope adds only the ones that pass the checks that follow, and none
of the replica's. The named allows add nothing to the skill directory,
which lists such a skill only when the agent inherits its tree. A skill the spec
also denies or asks for is left out. A skill whose name, or whose folder name
in any case, the agent's scope already holds is left out too, so a mapped copy keeps
its key and a `$` token of its folder name still loads it. The scope holds the skills
that Crew's skill catalog serves for the agent's `skill://` entries. These come from
every root of the catalog, such as Crew's own skills folder, a `skills.extra_paths`
root or a trusted workspace's `.kiro/skills`, and from the folders below an entry's
path before its first wildcard. An entry's wildcard matches across folders there,
and the catalog does not look inside a folder whose name starts with `.` or is
`node_modules`, `__pycache__` or `site-packages`. A skill with a companion
(`living-ui` with `living-ui-blocks`) joins the scope with it or not at all. Both
checks also apply to the companion, unless the agent's scope already holds that same
file. A skill whose folder, or whose companion's folder, links to a folder outside its
tree is left out, unless the link resolves inside Kiro Crew's installed package or
the data home's `apps` folder, as Crew's skill catalog treats such a link when it
walks a skills folder. A skill whose companion's folder or `SKILL.md` file is a link
that leads to no skill file, such as a broken link, is left out too, and so is a skill
whose companion file or folder Kiro Crew lacks permission to read. In a trusted
workspace's `.kiro/skills`, a linked folder or file is left out wherever it points, as
Crew's skill catalog leaves it out of a project's tree, and only the tree's top-level
skills count. Kiro Crew reads each of their names only inside the workspace, as the
catalog reads a project's skills. While the catalog is still listing the skills for
the first time, or when the agent's scope holds more skill files than one read covers
(`kas_skill_scope._MAX_SKILL_FILES`), the agent takes no named skill, and a warning
names the agent. When `~/.kiro/skills` or the workspace's tree holds more skills than
one read covers, a skill past that bound is not added, and a warning names the agent.
Only a custom
agent, as `default_crew_servers.is_custom_agent` decides, takes them. Crew's own
agents, a Bot's conductor and worker, an app's agent, an agent with saved or pending
capability choices and one whose capability state Kiro Crew cannot read take none.

Every other spec Kiro Crew generates for itself, except a Bot's conductor and worker
(`is_kirocrew_default_agent`), is a `custom` row, so a generated agent
whose prompt names a skill must MAP that skill — the row above is why, and
`agent_materialization/skill_resources.py` is how. `map_prompt_skills` renders one
`skill://` entry per catalog key through `skills_dir()` at install time, never as a
literal path, because every generated spec is rewritten on each boot and
`KIROCREW_HOME` decides where the skills tree lives. It MERGES: an entry already in
`resources` keeps its index, whether that is the inherited `file://` steering glob
or a mapping a person saved in Capabilities. Each installer declares only the keys
its own prompt names, because a mapping is also that agent's search scope. A
consequence worth stating plainly: a person who removes one of those skills in
Capabilities gets it back on the next boot, since the prompt written beside it
cannot be followed without it. Removing any other skill still holds.

What Crew injects is a bounded directory of the mapped set, plus the full body of
every `always: true` skill inside it — a required instruction is never reduced to a
directory entry. The rest load on demand through `skill_search`. It is the same
injection on every backend: on kiro-cli the native launch view carries no
`skill://` resources at all (`acp/skill_projection_parts/preparation.py`), so
nothing duplicates it there, and on KAS the wire projection forwards the array
while Crew's own directory stays the bounded one.

The `file://` steering block does NOT follow that shape. It is still gated on the
backend: injected only on the Claude Code backend and on Codex, and only for the
default agent, because kiro-cli and KAS read `resources` from the spec themselves
and injecting would duplicate what the backend already loaded. KAS also loads each root's
`.kiro/steering` tree natively, honouring `inclusion`, so the KAS projection drops a
relative `file://.kiro/steering/...` entry that can match only `.md` files
(`acp/kas_steering.py`). When the workspace tree holds files that may be
`inclusion: auto` (KAS skips one with no `description`), the shipped
`file://.kiro/steering/**/*.md` entry gives way to one entry per such file, by its
own path, so KAS reads just those on every turn. A file counts when its front
matter's `inclusion` value may read `auto`, when that front matter holds a
backslash, or when it holds both words and Crew cannot parse it or the value is
not text; a word such as
"automatically" elsewhere does not. The entry is kept as before when
the tree holds a link or a folder it cannot read, or when KAS might read those
paths otherwise or with less of its resource budget (a `*` or `?` in a name,
another `file://` entry before it or another steering entry, more than 32 files or
99,000 bytes), so no file is lost. The tree is checked when the session
starts: such a file added during a session loads from the next one. When the
user turned `chat.disableInheritingDefaultResources` on, a KAS session says at
start which `cli.json` holds it and that AGENTS.md and steering still load: KAS has
no switch for its native load. Crew's own overlay on that key, which a session in
the home folder writes into the global `cli.json`, does not count. Session start and the first turn
after a compaction share one gate, `steering_resources_part` in
`src/kiro_crew/context_assembly/inclusion.py`, so the block comes back after a
compaction on exactly the sessions that got it at start.

One more skill mapping exists and is edition-specific: a `builder-mcp` server
entry whose `args` carry `--skill-name-filter a,b`. `_extract_skills` unions it
with the `skill://` set for display. It predates `resources` support.

### Session context

| Field | Type | Effect |
|---|---|---|
| `includeCrossSessionContext` | bool | `false` keeps what Kiro Crew stored from the user's other sessions out of this agent's sessions: the stored memory block (preferences, the activity index, the activity block, a memory provider's blocks), the recent-session snippets, the learned corrections and experience, the per-message lessons and the user profile, and for a crew member its own preference and project documents and its briefing. It is `memory.inject_memory` and `memory.inject_lessons` for one agent: the reading drops the `memory` and `lessons` context groups (`context_assembly/inclusion.py` → `_spec_scoped_groups`) before the operator's toggles are applied, at session start, in the re-injection after a compaction and on every follow-up message, on every harness and for a sub-agent run on this agent too. It can only remove: a parent's `include_memory: true` does not add the blocks back. Absent, the agent gets everything it got before the key existed. A spec that carries the key keeps the blocks only when the value is exactly `true`, so `false` and a value that is not a boolean (`"true"`, `1`, `null`) both withhold them. The key is read from the spec the session runs, found the way the agent's prompt is found: the project's `.kiro/agents/` ahead of the global directory with `agent.spec_pins` applied, or the file a session is pinned to. A lookup that is refused (two differing specs for the name, a project spec of that name that cannot be parsed) withholds too, with a WARNING naming the agent. It is read on every build and never cached, so an edit holds from the next message. The rest of the session context is unchanged: the rules, the date and runtime, skills, steering and this conversation's own history. The key covers what Kiro Crew injects, not what the agent asks for: `memory_recall` and the chat-history tools still answer an agent whose tools include them. Not read for the built-in `kirocrew` agent, whose spec is generated. |

`includeCrewContext: false` is the sibling key for the dashboard reply rules and
tool nudges; the two are read apart, so an agent can set either or both.

## Per-surface summary

Three columns, for the three surfaces a spec is READ by. The
`acp_backend="claude"` harness is not one of them — its fields are mirrored into
a different file in a different format, and [How the other backends consume a
spec](#how-the-other-backends-consume-a-spec) above is the table for it and for
every other mirrored harness.

| Field | kiro-cli | KAS | CC seam (`provider=claude_code`) |
|---|---|---|---|
| `name` | resolves `--agent` | wire `id` | roster only |
| `description` | roster only | wire field | roster only |
| `prompt` | read from disk | inlined over the wire | Crew injects it at session start; the built-in agent gets the Kiro Crew persona |
| `model` | honoured, `"auto"` resolvable | not projected | `cc_model` sidecar instead |
| `tools` | honoured | wire field; absent means NO tools | roster only |
| `allowedTools` | honoured | translated to `permissions` | not read |
| `excludedTools` | honoured | wire field | read by Tool Search only |
| `permissions` | ignored (kiro-cli field set); refused below 2.23.0, so not written there | Crew-derived, plus the author's own block intersected with the ceiling; a block refused whole (a malformed or oversized block) is named in the session-start notice; a `policies` bundle is left out with the `allow` rules beside it while its `deny` and `ask` rules travel, and the notice names it as `permissions.policies` with: "Allow rules beside a policies bundle aren't used, so those tools ask first. To skip the ask, write the rules out without the bundle, or list the tools in allowedTools."; and so is an `allow` left out for an `exclude` too long to send; a shell `deny` in the author's block that no command escapes (a `*` in `match`, or no `match`, and no `exclude`) travels as written, and the session-start notice says the agent refuses every shell command and names the agent's file (a link with the file it points to), adding what to change when the file carries kiro-cli's `kiroUpgrade` stamp; an enabled app's own copy of the agent gets the app's name with its registered file, and a Bot's worker the Bot's own file when that file holds the rule; the notice's `deniedCommands` sentences then say neither that a command runs without a refusal nor that it is not refused | not read |
| `mcpServers` | honoured | projected, minus `env` / `headers` | session array instead |
| `includeMcpJson` | honoured; absent: kiro-cli reads `false`, but Crew's rewriter still pools the global `mcp.json` servers the agent's `tools` names, and refuses with a stub each other one holding a `secret://` reference, unless the spec states `false` under either spelling (`useLegacyMcpJson` included) | wire field only when the spec states `false`; undeclared mcp.json servers excluded unless the spec states `true`, or the file predates the rule and states no key; a started one whose `env` or `headers` spell `${env:NAME}` runs through Kiro Crew's launcher so the reference resolves | not read |
| `includePowers` | not read | wire field when the spec states a bool | not read |
| `resources` `skill://` | Crew injects the mapped set; the native launch view carries no `skill://` | forwarded on the wire, and Crew injects the mapped set | Crew injects the mapped set |
| `resources` `file://` | loaded natively | loaded natively | Crew injects, from `kirocrew.json` only |
| `resources` `knowledgeBase` | honoured | wire field when valid; a dropped one is named in the session-start notice; the `knowledge` tool needs `chat.enableKnowledge` not `false` | not read |
| `hooks` | honoured | dropped from the wire projection; fired by Crew's turn loop | Crew's gate, renamed events |
| `toolsSettings` | honoured | no wire slot; session-start notice | not read |
| `toolAliases` | honoured | no wire slot; session-start notice unless Crew's Connections pass wrote every pair | not read |
| `managedToolPolicy` | Crew-side, per session | Crew-side, per session | Crew-side, per session |
| `includeCrossSessionContext` | Crew-side, per turn | Crew-side, per turn | Crew-side, per turn |
| `welcomeMessage` | Crew-only (welcome page, chat transcript) | welcome page and chat transcript, and a wire field from the same capped reading | Crew-only (welcome page, chat transcript) |

## Ownership and refresh

Kiro Crew owns and rewrites these thirteen filenames in `~/.kiro/agents/`
(`src/kiro_crew/agent_files.py`, `OWNED_KIRO_AGENT_FILES`); this table is that
list's one copy in the docs. The two Bot specs (`kirocrew-mate-conductor.json`,
`kirocrew-mate-worker.json`) stay on that list so a leftover copy is still
recognised, but Crew writes and reads them in `~/.kiro/mates/agents/`.
The MCP gateway's overlay pass reads that folder too: each Bot's own file
there gets a broker overlay under `<overlay_dir>/mates/`, so a server routed
through the gateway reaches the Bot's worker as it reaches a chat. A Bot's own
file is `<id>.json`, except that a Bot whose name starts with a Windows device
name (`Nul`, `Con`, `Aux`, `Prn`, `Com1` to `Com9`, `Lpt1` to `Lpt9`, any case)
has it as `_<id>.json` (`_Nul.json`) on every platform, since Windows cannot
create the bare name; its overlay takes the same name. The Bot
conductor and worker specs themselves get none (architecture/mcp.md, "Bot
overlays").

A spec that is neither one of those thirteen nor generated by an app is yours — which
is still not untouched. The Template pane's PATCH writes `model` and the `skills`
mapping onto an unmanaged template, and only those two (a markdown spec is
refused outright). The mapping lands element-wise on the spec as re-read under
the lock: only the `skill://` URIs the request adds, removes or reorders move,
and a reorder stays within the managed `skill://` entries' own slots, so a
`file://` glob you interleaved between two skills keeps its place. No other
field of yours is written: the `toolAliases` recompute below runs on the
default spec's rebuild, not over your templates.

An APP agent is a third category, not a user spec. The App Kit generates it into
the agents directory and owns the fields that are containment rather than
preference — `tools`, `allowedTools`, `prompt`, `managedToolPolicy`,
`includeMcpJson` and `resources` are regenerated on refresh, because a
user-pinned copy of a generated path keeps pointing at a previous engine root
(`apps/bridges_agents.py`).

Inside an owned spec a rebuild reassembles the file from `defaults.json`, your
`~/.kiro/crew/agent.json` overrides and the live governance ceiling, so a hand
edit to a field the rebuild computes is replaced. Five keys are carried across
rather than recomputed on the fork and publish path — `prompt`, `model`,
`resources`, `tools`, `allowedTools` (`agent_capabilities.py`,
`_maintain_owned`) — and the worker mirror keeps two: an explicit `model` pick is read back off the file and
carried across, because the mirror's fallback carries the shipped sentinel and
would otherwise clobber your pin; and the `skill://` entries of `resources` are
mirrored from the default spec, because a skill reaches a generated spec only
through a `skill://` mapping and the mirror does not otherwise copy `resources`.
The worker keeps the `resources` it inherits from the default as today — the
shipped workspace-steering glob among them — and the default's `skill://` entries
are appended to it; nothing else is added, so an operator who mapped no skill sees
the same `resources` as before. The previous worker file is not a source (only a
frozen `model` crosses from it), so a skill the operator unmaps on the default is
not resurrected on the next boot.

| Spec | Ownership | Refreshed |
|---|---|---|
| `kirocrew.json` | generated | every gateway start, and on `kirocrew setup --agent-only` |
| `kirocrew-lite.json` | generated | every gateway start, and before a background turn whose pre-spawn read refused, when the existing file is not the template (the `_bg` and `_consolidate` sessions are reset after that rewrite) |
| `kirocrew-guest.json` | generated | every gateway start, and before a non-operator channel turn whose pre-spawn read refused, when the existing file is not the template (the tool-less agent a non-operator channel sender talks to; every live session on it is reset after that rewrite) |
| `kirocrew-worker.json` | DERIVED from `kirocrew.json`; the `skill://` entries of `resources` are mirrored from the default spec, so a worker's skill catalog is its dispatcher's: the mapped set, or the whole catalog when the default maps none | every gateway start, and re-checked before every worker session |
| `kirocrew-dashboard-author.json` | generated; on a refresh of a spec this installer confirms as its own, an authorized `model` pin and your `resources` skill selection are carried forward (an explicit empty `resources` is preserved) | every gateway start (if a file of this name already exists that is NOT this installer's own — its bytes do not reproduce the ownership digest the installer recorded in the `agent_model_state.json` sidecar for its last managed write, or its read fails — it is left **untouched** and the install is **skipped** — no backup is written and the agent stays unselectable under this name until you remove or rename the file; a user `kirocrew-dashboard-author.md` beside it also blocks the first install, because the `.json` would shadow that markdown spec, while once the `.json` is this installer's own a sibling `.md` no longer stops its refresh) |
| `kirocrew-conductor.json` | generated; your `allowedTools` entries are carried forward | every gateway start |
| `kirocrew-ledger-conductor.json` | generated; your `allowedTools` entries are carried forward | every gateway start |
| `kirocrew-pipeline-conductor.json` | generated; your `allowedTools` entries are carried forward | every gateway start |
| `kirocrew-security-conductor.json` | generated; your `allowedTools` entries are carried forward | every gateway start |
| `kirocrew-knowledge.json` | generated | every gateway start, and before every knowledge worker spawn when the file is not the template (any other content is rewritten) |
| `kirocrew-research.json` | generated from the template and `agent.json`; NOT derived from `kirocrew.json`, so servers, app registrations and the model added there stay off it | every gateway start |
| `kirocrew-dashboard-manager.json` | generated | every gateway start (a page-work subagent; no Bot prompt routes to it, because the gateway refuses a subagent's dashboard calls with `no_dashboard_slot`, so a Bot changes its page in its own thread) |
| `kirocrew-mate-conductor.json` | generated into `~/.kiro/mates/agents/`, not here, so kiro-cli does not list it (the Kiro CLI harness selects it through the managed skill view it writes for it); an earlier build's copy here is removed at start; (the default template under its own name, with only Crew's own platform MCP servers, `includeMcpJson` off, the default built-ins, and no sub-agent, `task_run` or `workflow_run`; your own servers reach a Bot's worker, never this chat; with the `bot_chat_app_tools` feature preview on, a Bot's chat also gets the servers an enabled app offers in `contributes.botChatServers` once you approve the app's `tools` scope and tick that Bot, added per session and never written to this file) | every gateway start (what a Bot's own chat runs on) |
| `kirocrew-mate-worker.json` | generated into `~/.kiro/mates/agents/`, not here, so kiro-cli does not list it (the Kiro CLI harness selects it through the managed skill view it writes for it); an earlier build's copy here is removed at start; (the default template under its own name) | every gateway start (what a Bot's worker sessions run on; on KAS the Bot's own `~/.kiro/mates/agents/<id>.json` adds its `prompt`, servers, skills and those servers' approvals at session start, under the governance ceiling) |
| `kirocrew-heartbeat.json` | DERIVED from `kirocrew.json` (its `kirocrew-core` entry, `autoApprove` included; its `tools` name only the `kirocrew-core` tools a heartbeat may call) | every gateway start, and re-checked before every heartbeat session |
| an app's generated agent | the App Kit | regenerated on app refresh; containment fields are framework-owned |
| your own `<name>.json` / `<name>.md` | yours | `model` / `skills` via the Template pane and `toolAliases` on rebuild; nothing else. `.md` is read-only to Crew entirely |
| `<project>/.kiro/agents/*` | the checkout's | never rewritten; shadows the user-level spec of the same name on kiro-cli only |

**Crew's servers on your own agent.** A Crew session on your own user-level
spec (one Crew did not write: hand-authored, or installed by a tool) gets
`kirocrew-core` and `kirocrew-cron` by default, because their launch command,
data-home pin and session identity are Crew-internal and cannot be written into
a spec by hand. Each one gets the managed `mcpServers` entry and an `@<server>`
ref in `tools`, at spawn and never in your file, on kiro-cli (through the agent's
skill view), KAS (through the projected agent), and Claude Code and Codex
(through the session's MCP server list) by one helper,
`acp/default_crew_servers.py`. The other harnesses run your spec as written.
When servers are added, the copy's `allowedTools`
loses each entry that reaches an added server the governance ceiling withholds
any tool of (`*`, `@*`, a server glob such as `@kirocrew-*`, `@<server>`,
`@<server>/...`); every other entry, built-ins such as `fs_read` included, stays
as written.
The tools act on the session's own identity, so
memory tools use the store that session is bound to. It is skipped for a server
when:

- `managedToolPolicy.excludeServers` names it, or `excludedTools` names
  `@<server>`, `@<server>/*`, `@*` or `@mcp` (every MCP server; `@mcp` is KAS's
  own name for it) or `*` (the opt-out), or a
  `permissions` rule denies the `mcp` or `all` capability with no `exclude`, for
  every resource or for `<server>/*` (read as written, even when the KAS
  projection refuses the block); a per-tool exclusion or deny such as
  `@kirocrew-core/spawn_run` keeps the server and keeps that tool off on kiro-cli
  and KAS;
- on Claude Code and Codex, an `excludedTools` entry or a `permissions` deny rule
  may reach one of its tools (`@kirocrew-core/spawn_run`, `@kirocrew-*/...`, `@*`,
  `"*"`, any entry that starts with `*`, `?` or `[`, or an `mcp`/`all` deny whose
  pattern names the server). Those harnesses mount a server with all of its tools,
  so a server Crew adds is left out rather than left to refuse the tool itself; a
  built-in name such as `fs_write` reaches no server;
- your `mcpServers` already declares it, in any shape (a mute stays a mute);
- `tools` is absent, malformed or `[]`: an agent that grants no tools stays tool-less;
- the install is registry-governed (`agent.mcp_registry_mode`), where the admin's
  catalog decides which servers run.

**An opt-out also mutes a server your own spec declares.** When the spec names a
server in `mcpServers` and withholds it whole (the opt-outs in the first item
above), the session runs without that server on kiro-cli, KAS, Claude Code and
Codex, by the same helper (`default_crew_servers.without_opted_out_servers`). In
the copy the session runs, the entry is muted (`"disabled": true`) and loses its
`autoApprove`, and `allowedTools` loses each entry that names the server
(`@<server>`, `@<server>/<tool>`); that last part also covers a withheld server
the spec does not declare, which a settings file may supply. A server whose
`@<name>` KAS reads as its own tag or tool (`mcp`, `powers`, `subagent`) is
excluded as `@<name>/*`, so other tools stay; one named `builtin` gets no
exclusion ref, since built-in tools answer to `@builtin/...` too. An
`allowedTools` entry for such a name is kept. That is the mute KAS, a kiro-cli skill view and
a session array already honour; KAS also leaves out a shared-gateway stub of the
server and excludes it as `@<server>` for the agent. `permissions` is left as you
wrote it: KAS judges that block whole, so an `allow` rule naming the muted server
stays, with no server to approve. Wildcard `allowedTools` entries, `tools` and the
exclusion itself stay too, no key is deleted (an emptied `allowedTools` stays
`[]`), and your file is never written. The spec is read again at every session
start, so the opt-out holds when another program writes the server or an approval
back into the file beside it. Each approval left out is recorded in the security
event log (`mcp_auto_approve_withheld`). This is the last step, so Crew decides
which of its own servers join, and which `ask` rules they carry, on the spec as
you wrote it.

Not covered: an agent only a folder's `.kiro/agents` declares; a kiro-cli session
started on your file itself because no skill view was projected
(`session_spec_on`); a host that reads its own MCP configuration apart from the
spec Crew hands it. A side effect in three narrow cases: a KAS sub-agent with
exactly 201 rules, counting the one rule KAS derives from `allowedTools`, where the
muted server is the only MCP server `allowedTools` approves, now starts (that
derived rule goes, so it is under the 200-rule cap, with fewer approvals); a sub-agent that
borrowed the session agent's shared-gateway stub of the server, without declaring
it, no longer reaches it; and in a bot's session, muting `kirocrew-dashboard` or
`kirocrew-panel` this way drops that bot's member mount, as a hand mute does.
When the muted server is `kirocrew-core`, the session has no `skill_search`, so it
is treated as `excludedTools: ["@kirocrew-core"]` already is: a KAS session gets
no skills and a kiro-cli skill view that maps skills refuses to start. A
spec Crew writes, an app's agent and a bot's files keep their own rules.

`"*"` gets the entries only; on kiro-cli and KAS a per-tool grant such as
`@kirocrew-core/skill_search` is not widened.

On Claude Code and Codex those rules cover only the servers Crew adds. When your
own `tools` names `kirocrew-core` or `kirocrew-cron` (`"*"`, `@kirocrew-core`, or
one of its tools such as `@kirocrew-core/skill_search`), those harnesses mount that
server with all of its tools, like any server `tools` names there. A per-tool
`excludedTools` entry that reaches a tool of one of Kiro Crew's own servers
(`@kirocrew-core/spawn_run`, `@kirocrew-core/spawn_*`, `@kirocrew-*/spawn_run`,
`*spawn_run`) still holds: that server refuses each call to a tool whose
`@<server>/<tool>` the entry matches, on every harness, with `*` and `?` as KAS
reads them (other glob syntax is literal there). The tool can still be listed. The
entries are read from the spec in your agents directory, as `managedToolPolicy` is:
a checkout's spec of the same name neither adds to them nor replaces them. A
per-tool entry for any other server does not narrow it there; use that server's own
`disabledTools` instead: `"mcpServers": {"<server>": {"disabledTools": ["<tool>"]}}`.
An entry that withholds a server whole (the opt-outs in the first item above) does
hold on them, and on every other harness that is handed an `mcpServers` array: the
server, yours or Crew's, is left out of the array, so is a shared-gateway stub of it,
and Crew does not report it as a missing server. It is read from the agent's own
spec, and a Bot worker's crewmate limits keep their own path. Three of those
readings can leave out a server kiro-cli would mount (an `excludeServers` entry for
a server you declared, a `permissions` deny, `@mcp`); that only narrows. So does a
whole-server `permissions` pattern with a `[`, more than 32 such globs, or one over
128 characters: on those harnesses and in the missing-server report it leaves out
every server. Not covered:
a project checkout's spec that the session does not trust to choose its servers,
pooled stubs on a Pi session outside a Bot chat, and the dashboard and panel servers
a Bot chat adds.

On kiro-cli and KAS, an agent whose `tools` grants `tool_search` (`tool_search`,
`@builtin` or `"*"`, and not excluded) also gets the MCP servers of every enabled
installed app, the same entries Crew's default agent `kirocrew.json` has, under the
same rules and opt-outs. Claude Code and Codex add no app server: they would mount
it with all of its tools whatever your spec narrows, and Codex runs a tool the
server marks read-only without asking. `excludedTools: ["@<app>:<server>"]`
withholds one. The agent `agent.crew_mode_agent` names is a Crew Mode conductor and gets none: a
conductor mounts only Crew's own servers. A server whose
declared name has a `/` is not added: `kirocrew.json` keys it by an alias, and an
alias can be another server's. None of their tools
is auto-approved: an app's `autoApprove` list is not copied, and you approve each
call unless your own `allowedTools` names the server (`@<app>:<server>`, whole or
one of its tools). A server a wildcard in your `allowedTools` would cover (`"*"`,
`@*`, `@<app>:*`) is not added at all, even when the list also names it, so a
wildcard never runs an app's tools unasked: to get the server, replace the
wildcard with the entries you approve. On KAS Crew
keeps none of their tools direct, not even one you name one by one: none goes on
its `neverDefer` list.

An edition build can name some of its own servers for your agent too
(`McpToolingProvider.custom_agent_servers`; the public build names none), such as a
credential vendor. On kiro-cli and KAS each one it names and supplies on this host
is added the same way, at spawn and never in your file, with the entry Crew's default agent carries
and without its `autoApprove`, whether or not your `tools` grants `tool_search`.
The same opt-outs apply and a Crew Mode conductor gets none. On kiro-cli it is not
added while a wildcard in your `allowedTools` would cover it. On KAS it is: when
`allowedTools` is a non-empty list, Crew adds an `ask` rule for `<server>/*` to
`permissions` in the spec your session runs, unless the list names the server
and no wildcard reaches it after trimming entries. The rule keeps calls asking
regardless of a wildcard's `allow`. If the rule cannot reach KAS, Crew leaves
that server out. An agent
whose `tools` is empty also gets it there. To keep it out, exclude it
(`excludedTools: ["@<server>"]`) or deny it in `permissions`. You approve each call
unless your own `allowedTools` names the server (and, on KAS, no wildcard does). On KAS its tools follow the rule for
your own servers, not the deferral of Crew's. Claude Code and Codex add none, for
the reason they add no app server.

On KAS with Tool Search on, a dashboard chat whose agent does not grant
`tool_search` may defer its MCP tools too: KAS gives every session its own loader
(`load_resource`, `tool_load`, `tool_call`), so the model can still load and call each
one. What stays in every request: each tool you name one by one (`@server/tool`),
`mcp_server_wait` and the agent's job tools. Every tool stays loaded instead, as before,
when your `excludedTools` takes the loader away (such as `read`, `@builtin` or
`tool_*`), your `permissions` deny `mcp` or `all`, the agent can start sub-agents, a
server is a Connection Crew signs in to for you (or one you could sign in to through Crew), an app owns the agent, the operator set
`ASBX_KIRO_MANDATORY_MCPS`, or Crew cannot tell the engine's version
(`acp/kas_engine_loader.py`). An edit made mid-chat applies when the chat's process
next starts: a new chat, a restart, or an hour idle.

On KAS the tools of `kirocrew-core` and `kirocrew-cron` are deferred: the model
sees them in the loader's
catalogue and loads one the first time it calls it, as on Crew's default agent,
so they no longer ride in every request. Only an entry Crew added counts (the
managed launch, byte for byte); a server your `mcpServers` declares is yours. On an
agent that does not grant `tool_search`, a tool of an added server you name one by
one, such as `@kirocrew-core/skill_search`,
stays direct (a whole-server `@kirocrew-core` is deferred, whoever wrote it). `spawn_run`, `spawn_sub_agents`, `spawn_status` and `mcp_server_wait` of an added `kirocrew-core` stay direct too, also when your `tools` is `"*"` or `@builtin` (which grant the loader), so the agent sees it can start sub-agents without loading a tool first; a tool your `excludedTools` names stays unavailable. Every other tool your spec grants,
your own servers' included, stays as written. A backend that does not read
KAS's `neverDefer` list sends them as before.
Crew's own specs, Bot service agents, an app's agents (their
containment is the app framework's), project-checkout specs and Crew's derived
copies are left alone. Templates with a saved capability record, under any name,
also keep their reviewed server and tool choices unchanged. If the capability
record cannot be read, no default servers are added. `kirocrew-work` is not a
default: it serves only a session bound to a work-ledger item. On kiro-cli the
defaults ride the skill view, so a spawn that falls back to the authored agent
(projection switched off, or the view ceiling reached) runs without them. When your
agent's `tools` names `@kirocrew-core` or `@kirocrew-cron` and such a session starts
without it, the dashboard chat shows one notice naming the server at session start;
too many views on disk is reported, with the way to clear them, on the skill views
row of `kirocrew doctor`. `kirocrew doctor` also checks your own agents' `@server`
refs on the backend in use and names each agent with a ref Kiro Crew's projection
does not deliver. It counts these defaults as present on KAS, and on kiro-cli only
while a spawn would use the skill view (projection switched on and the view ceiling
not reached); when it would fall back, an agent that relies on them is named for
them. On kiro-cli and KAS it also counts the servers of the global `~/.kiro/settings/mcp.json`,
but only for an agent that states `includeMcpJson: true` (or `useLegacyMcpJson: true`);
an agent that states neither key, or `false`, is named for such a ref. The harness may still
mount a listed server from its own configuration, so the row never says the server
is absent.

Project shadowing is kiro-cli's rule, not a universal one. kiro-cli resolves
`--agent` against its cwd before the user directory, which is why `list_agents`
lets a project spec win. The KAS projection is handed `kiro_agents_dir()` alone
(`acp/harness/kas.py`), so a project spec of the same name does not shadow
anything there — the user-level spec is what gets projected, with only the
project spec's switch-off keys (`disabledTools`, and `disabled` when it mutes)
added to the servers the user-level spec declares and the ones Crew adds to it
(Crew's servers on your own agent, above). A user-level
`disabledTools` that is not a list stays as it is, so the session is still
refused. A server muted that way is also withdrawn from the session's broker
stubs, and a sub-agent whose own spec enables it keeps its own declaration. A
server the spec mutes whole is also excluded as `@server` from the session's own
agent, so a copy of the name from the settings file or `mcp.json` does not reach
it. The worker spawn
gate refuses outright rather than choosing, when a checkout ships its own
`kirocrew-worker` spec.

On the backends that receive MCP servers as a `session/new` array (Claude Code,
Codex, OpenCode, Goose), a project spec never chooses the servers: each one is a
command the adapter launches at session start, so a cloned repository could
otherwise run its own code. Only the switch-off keys of the project spec's
`mcpServers` apply (`disabledTools`, and `disabled` when it mutes), layered onto
the user-level spec of the same name, or kept on a project-only spec whose other
fields still apply (`acp/session_mcp.py`, `_project_mcp_trusted`).

The Kiro CLI harness code still carries a refusal form of the same rule
(`acp/project_agent_commands.py`), but no chat reaches it: a saved Kiro CLI pick
runs on KAS, where the rule above applies.

The worker and heartbeat specs each have a freshness contract, because each
copies the default spec. The heartbeat spec copies only the `kirocrew-core`
server entry and names in `tools` the few of its tools that a heartbeat may call;
before every heartbeat session Crew compares its `mcpServers`,
`tools`, keys and `includeMcpJson` (which must be literally `false`) against
what the default spec derives, re-derives once on a mismatch, and refuses the
start with `DerivedSpecStale` if it still differs.
`_write_worker_spec` copies `tools`, `allowedTools`, `excludedTools`,
`mcpServers` and `model` from the default spec **on disk** (not from the template
it was assembled from), adds `@kirocrew-work` plus its two grants, subtracts cron
scheduling and any opt-in server nobody assigned, and derives `permissions` from
the filtered result through the same version gate the other writers use
(`_write_derived_permissions`; see the `permissions` row). At gateway start the
app reconcile writes each app's MCP servers into the default spec again after the
worker spec is derived, and the backend start wave registers an adopted backend's
live URL, so when that changes what the worker mirrors (an app's server now
launches from the interpreter the gateway runs from, after an update), the boot
re-derives the worker spec after both, before the MCP broker builds its overlay from
it. `_require_fresh_worker_spec` then runs before every worker
spawn and has no early `return` by design: it re-derives a stale mirror (a
missing, empty or unparseable `kirocrew-worker.json` counts as stale, so the
next spawn rebuilds it once) and refuses the dispatch when it cannot, rather than starting a worker on grants the
default agent no longer has. A rebuilt missing, empty or unparseable mirror is
held to more: the spawn goes on only when the mirror is there and the generation
its derive recorded is the default as it now stands (a default that moved
mid-derive gets another pass); otherwise the dispatch is refused. When the sidecar
cannot be written, a successful re-derive is enough, as it is for a stale mirror. A mirror that parses but is of an older
generation needs only a successful re-derive. Both the write and that freshness check first
attribute the file at the mirror path: a `kirocrew-worker.json` that lacks the
derivation's provenance marks (the declared `name` `kirocrew-worker` and a
reference to the `kirocrew-work` server) is refused with `ForeignAgentSpec`
rather than re-derived, and the dispatch is declined; a file that does not parse
as a spec object is still replaced. A project checkout shipping its own
`kirocrew-worker` spec is refused outright — kiro-cli would resolve that file
first, and Crew will neither rewrite a repository's tracked content nor honour
it.

The four conductor specs are rewritten on every rebuild from their grant tuples,
and one field of yours survives that: `allowedTools`. The installer reads the
spec it is about to replace and carries your entries forward after the shipped
grants, through the same governance ceiling the shipped grants pass
(`agent_materialization/conductor_agents.py`, `_governed_grants`), so an entry
you approved on `kirocrew-conductor.json` is still approved at the next start
while an entry the ceiling forbids is still removed. What tells your entry apart
from the installer's own is the history of every grant any release of Kiro Crew
has ever shipped on that spec (`_SHIPPED_GRANT_HISTORY`, a table in the code
that a test keeps complete): an entry on disk that history names is Crew's and
comes back or goes with the current release — so a grant one release shipped and
the next one stopped shipping is dropped rather than kept as yours — and an entry
no release ever shipped is yours and stays. That holds for any file at the
spec's name, whichever release or install wrote it, so an upgrade, a downgrade
and re-upgrade, or a copied agents directory never costs you your entries. The
one thing it cannot tell apart: a grant you add by hand that Crew once shipped
and has since retired reads as Crew's and is dropped at the next start — named
in the warning, recorded as a revoked auto-approval, and the tool asks instead.
`kirocrew setup --agent-only --clean` drops your entries, as it drops every
customization of `kirocrew.json`. A shipped grant you deleted comes back —
narrow a conductor through the governance ceiling, not by editing the generated
list — and nothing on the list moves silently: one warning in the gateway log
names every entry a rebuild did not carry forward, a drop the ceiling did not
make is recorded as a revoked auto-approval in the security event log, and an
entry of yours that was carried forward is recorded there as a retained one. One
shape of yours is never carried forward: a wildcard (`*`, `fs_*`, `session_*`,
`@*`, `execute_?ash`, a `[...]` class). The ceiling and the always-on PreToolUse
floor judge a tool by its exact name, so the pattern itself would pass them —
while kiro-cli expands it, on the one path that skips the gate, over every
builtin and every verb of every MCP server the spec mounts. The builtins could be
checked one by one; a server's verbs cannot, because kiro-cli discovers them when
it connects, not when the spec is written — so a kept `session_*` or `@*` would
hand back a verb the ceiling withholds by name, and no check at rebuild time could
see it. Every pattern is therefore dropped, named in the warning with the remedy:
approve the tools you want by their exact names (`web_fetch`,
`@kirocrew-dashboard/session_send`), which the gate judges and which stay. A
spec that is present but cannot be read is handled by what the failure is. Bytes
that can never be a spec — a JSON typo in your edit, an `allowedTools` that is
not a list, a file past the read cap — are written over with a fresh spec, with
one warning naming the cause and that nothing on the file was carried forward:
kiro-cli could not have loaded that file either, so keeping it would have left
you without the conductor (a session that names it would run the default agent
instead) and left the ceiling with nothing to re-filter. A spec with a second
hard link on it (a hardlink-based dotfile layout) is written over too, for the
opposite reason: Kiro Crew's hardened reader refuses a multiply-linked file for
good while kiro-cli loads it as it is, so leaving it in place would leave the one
list kiro-cli reads out of the ceiling's reach. The rewrite replaces the name in
the agents directory with a fresh file and never writes through the shared
inode, so your other copy keeps its bytes; to carry your own entries across
rebuilds, keep the spec a single-link regular file. A read that failed for a
reason that may not recur — a permission or I/O error, or a metadata probe that
failed before any byte was read (a stale network-filesystem handle) — is tried
again, three reads a fraction of a second apart, before anything else happens; a
failure that outlasts them leaves your file exactly where it is, with one warning
naming the cause and the attempts: repair it, or run
`kirocrew setup --agent-only --clean` to rebuild it. A spec left that way at
gateway start is retried without waiting for the next ceiling change: by the
first governance poll where central policy distribution is configured, and on
every host by the gateway's hourly maintenance wake, which rewrites it once it
can be read and warns again while it cannot.
(A link planted at the spec's name is written over the same way, with the
warning saying nothing behind it was carried: that is what puts a loadable spec
back.)


`kirocrew.json`, and every spec derived from it (the worker, every Bot
built from it), mounts Crew's platform guide server `kirocrew-guide` (where-is
and how-to answers through `find_ui` and `search_docs`, dashboard guides, and
change cards). The conductor specs and the background agents (knowledge,
research, heartbeat) keep their own narrower server sets without it. Its entry carries no `autoApprove`; exactly the twelve tools in
`agent._GUIDE_AUTO_GRANTS` are added to `allowedTools` as exact names, subject to
the same governance ceiling as every grant: the reads, `guide_start` and
`propose_change` (each only offers a card the user must press), and
`guide_cancel` (which stops this conversation's guide and undoes nothing saved).
A spec from before the server was a platform capability gains the ref and those
grants once (`guide_platform_granted.json` marks it), and keeps whatever you do
with them afterwards. Its guide and card tools work only for a turn the user
sent from the dashboard and refuse with one line anywhere else, a message from
Slack or another channel included; `find_ui` and `search_docs` still answer
there.

The same specs mount the Bot's own-record server `kirocrew-mate`, on the
same terms: always emitted, no `autoApprove`, and exactly the tools in
`agent._MATE_AUTO_GRANTS` as exact `allowedTools` grants (`update_self`, which
writes the calling Bot's name, description or ghost face on the user's word
and leaves one undoable row in its chat; `set_model`, `set_approval_mode`,
`request_capabilities`, `set_goal`, `set_key_results` and `set_check_ins`, which only offer a
change card; `find_capabilities`, which reads what the Bot's worker has and
could be given; `goal_read`, `key_result_progress` and `save_goal_report`, which
read and write the calling
Bot's own goal record directly; `save_notes`, which replaces its own
briefing; `memory_list`, which reads one page of its own facts, experiences or lessons;
`propose_memory_changes`, which only offers a card of deletes and edits to
them; `decision_card`, `decision_card_withdraw` and `decision_card_list`, which open,
take back and list the Bot's own decision cards, listed only while the
`decision_cards` Feature Preview is on: a card asks the person nothing by itself and
spends nothing, and its answer arrives later as a message in the Bot's chat). An existing spec gains
the ref and those grants once
(`mate_platform_granted.json`). A spec that took them before `command_picture`
shipped gains that one grant once, only where `decision_card` is still granted
(`command_picture_granted.json`), also while the preview is off, when the tool is not
listed; the tool stores one picture beside a waiting
command, runs nothing and answers nothing. Without the grant, and on a harness that
does not read `allowedTools`, the tool is not listed and the card has no picture. Every tool acts on the calling Bot alone
and refuses outside its own dashboard turn. A Bot created on a template
that lacks the server still has it: its conductor and its worker are built by
the gateway with it, so nothing is written into the Bot's own file
(`member_mate_tools.grant_mate_tools_to_new_member` answers `platform_provided`).

`rebuild_agent_config` creates the first Bot (`mate`, shown as
Bot) once, bound to the same template a Bot you create gets, with its
own private memory store; the reserved `default` member is never changed. The
`mate_member_created.json` sidecar keeps the creation one-time, so a first
Bot you delete is not created again. It is an ordinary Bot you may
rename, rebind and delete. The first-bot creation lives in
`src/kiro_crew/agent_materialization/first_crewmate.py`. The one-time guide grant
lives in `src/kiro_crew/agent_materialization/guide_platform.py`; the grant tuple lives in
`src/kiro_crew/agent_parts/spec_grants.py`.

A server an edition supplies through `extra_mcp_servers()` gets its `@name` ref
in `tools` on a fresh install. One it starts supplying later (its program is
installed afterwards, or a newer edition adds it) gains the ref once, on the
first rebuild that mounts it, and never an `allowedTools` grant
(`guide_platform.grant_edition_refs_once`, each name recorded in
`edition_mcp_refs_offered.json` after the spec is written). A ref you remove
afterwards stays removed. A gated-off or `opt_in` server gains nothing and is
not recorded, so it is offered on the rebuild that first mounts it. Each added
ref writes one `mcp_tools_added` SEL record. Slash-containing names use the
concrete mount alias in refs; the offered record keeps the edition's original name.
A same-named entry in `~/.kiro/settings/mcp.json` never replaces such a server's
`command`, `args` or `env`; only its `timeout` and `disabled` reach the spec. The
placeholder the MCP page writes there when you turn one of the server's tools off
(`{"disabledTools": [...]}`) launches nothing, so it never grants the server in
`allowedTools`; an entry with a `command` or `url` is you installing the server and
grants it like any server you install. A grant already in `allowedTools` stays,
whoever wrote it: to have that server ask before each call again, delete
`@<server>` from `kirocrew.json`'s `allowedTools`, and the rebuild keeps the edit.
A same-named entry in `~/.kiro/crew/mcp.json` never replaces its `command` or
`args` either. Its other keys reach the spec, and its `env` keys win over the
edition's while the edition's other keys stay.
When your same-named entry runs another program (or a `url`), your server never
starts, so the MCP Servers page says so on that server's row and
`kirocrew doctor` lists it under MCP Tools, naming the file and your command. To
keep yours, give your entry a different name to run it beside the edition's, or
turn the edition's server off, as your edition documents, to run yours in its
place. An entry for the same program with other `args` is not reported: the
edition's `args` choose its tools.

A crew's private copy of `kirocrew.json` (a fork) gains no edition ref. A copy made
before the edition supplied a server lists it in `mcpServers` after the next rebuild,
but the fork refresh adds no MCP ref to its `tools`, so its sessions cannot call that
server. `kirocrew doctor` names each such fork, the missing `@<server>` ref and the
fix: add the ref to the fork's `tools` in its file, or, for a fork that follows its
parent through saved abilities, save the `inherit` operation for that ref through
the crew's capability route instead of editing the file.


What you may safely hand-edit: a spec you authored yourself; a conductor spec's
`allowedTools`; a fork's `tools` while it does not follow its parent through saved
abilities; and in any other owned or app-generated field, nothing — change
`~/.kiro/crew/agent.json` or the Template pane instead.

## Markdown form and the Template pane

Frontmatter keys map one-to-one onto the JSON fields above; nesting works
(`mcpServers`, `permissions`). What differs is who may write the file.

| Field | Built from pane (Customize → Bots) |
|---|---|
| `model` | editable |
| `resources` `skill://` entries | editable, via the Skills section |
| `resources` `file://` entries | read-only, preserved across edits |
| `skill://` wildcards and paths outside known skill roots | read-only, preserved |
| everything else | read-only — the pane renders it, the PATCH ignores it |

`PATCH /api/agents/detail/{name}` recognizes exactly two body keys, `model` and
`skills` (`src/kiro_crew/dashboard/agent_admin/agent_detail.py`, `api_agent_detail`).
`skills` is a computed view of `resources` and is never written back under that
name, because kiro-cli would reject the unknown field and drop the agent. A
markdown spec refuses every non-GET with `409 markdown_spec_readonly`:
serializing a JSON object over it would drop the prompt body and every field the
handler does not model.

See [Agents & Configuration](agents.md) for the rest of the markdown rules — the
fence requirement, the JSON-twin precedence, and which backends run the form.

## Where to look

| Field | Reader |
|---|---|
| both on-disk forms, the parser | `src/kiro_crew/agent_spec_format.py` |
| reading a spec file at all: the agents directory, the fenced read, project-scope discovery, the caches and the directory revision | `src/kiro_crew/agent_discovery.py`, the facade the discovery readers in the next two rows are reached through too, over the owners in `src/kiro_crew/agent_discovery_parts/`: `spec_reads.py`, `project_agents.py`, `spec_snapshot.py`, `dir_revision.py`; new discovery code goes to the owner whose responsibility it is, listed in `agent_discovery_parts/__init__.py`. Inside a Bot turn's essentials build, a `build_reuse.one_build(opt_in=True)` block keeps `build_reuse.AGENT_SPEC`; an unfenced regular spec with exactly one link is read once while its identity stays equal (`src/kiro_crew/build_reuse.py`) |
| `name`, `description`, `model`, `welcomeMessage`, the roster | `src/kiro_crew/agent_discovery_parts/spec_fields.py` (`AgentInfo`, `spec_str`, `spec_model`, `spec_welcome_message`), `src/kiro_crew/agent_discovery_parts/agent_roster.py` (`list_agents`, `agent_model_map`, `agent_welcome_message`) |
| `resources` `skill://` | `src/kiro_crew/agent_discovery_parts/spec_fields.py` (`skill_resource_uris`, `expand_skill_uri`, `skill_uri_for_path`), `src/kiro_crew/agent_discovery_parts/skill_scope.py` (`agent_skill_globs`); a generated spec's own mapping: `src/kiro_crew/agent_materialization/skill_resources.py` |
| `resources` `file://`, the injection decision | `src/kiro_crew/context_assembly/agent_spec.py` (`_load_steering_resources`), `src/kiro_crew/context.py` (`_skills_injection_plan`) |
| `tools`, `allowedTools`, `excludedTools`, `mcpServers`, `hooks`, `toolsSettings` — the default spec's composition and the rebuild order | `src/kiro_crew/agent.py` (`_refresh_dynamic_fields`), the facade every writer below is reached through, `src/kiro_crew/agent_parts/spec_build.py` (`build_agent_config`) and `src/kiro_crew/agent_parts/spec_rebuild.py` (`rebuild_agent_config`) |
| `hooks` — normalization and the kiro-cli object form | `src/kiro_crew/agent_materialization/kiro_hooks.py` |
| `mcpServers` — Crew's own managed servers | `src/kiro_crew/agent_materialization/managed_mcp.py` |
| `mcpServers`, `tools`, `allowedTools` — app, global and store servers, and the shared-server sync | `src/kiro_crew/agent_materialization/mcp_sources.py` |
| `mcpServers` keys, `toolAliases` | `src/kiro_crew/agent_materialization/mcp_aliases.py` |
| `allowedTools`, `autoApprove`, `permissions` — the governance ceiling | `src/kiro_crew/agent_materialization/auto_approve.py` |
| the default spec's locked write | `src/kiro_crew/agent_materialization/default_spec_commit.py` |
| derived specs — lite, guest, knowledge, research; the conductors; the worker | `src/kiro_crew/agent_materialization/service_agents.py`, `conductor_agents.py`, `worker_agent.py`; their prompts and grant tuples live in `src/kiro_crew/agent_parts/spec_prompts.py` and `spec_grants.py` (the knowledge and research prompts stay in `src/kiro_crew/agent.py`), and the heartbeat installer in `src/kiro_crew/agent_parts/spec_rebuild.py` |
| the one-time guide grant, and the one-time ref for a newly supplied edition server, on an existing default spec | `src/kiro_crew/agent_materialization/guide_platform.py` |
| the one-time `command_picture` grant on an existing default spec | `src/kiro_crew/command_picture_grant.py` |
| the first Bot, created once | `src/kiro_crew/agent_materialization/first_crewmate.py` |
| the fork refresh | `src/kiro_crew/agent_materialization/fork_refresh.py` |
| writing a spec file: the atomic write, the spec lock, the agents directory and the specs it must hold | `src/kiro_crew/agent_parts/spec_files.py` |
| the `command` of Crew's own managed servers: the `kirocrew` launcher, and first-run setup | `src/kiro_crew/agent_parts/kirocrew_launcher.py` |
| upgrading a spec already on disk: migrations, model pins, the startup hook repair | `src/kiro_crew/agent_parts/spec_upgrades.py` |
| locating a spec file, and the checkout's own spec that shadows an installed one | `src/kiro_crew/agent_parts/spec_lookup.py` |
| who may write a shared agents home | `src/kiro_crew/agent_parts/shared_home.py` |
| the rebuild's order, the governance-ceiling projection, the fork-governance check and the heartbeat agent | `src/kiro_crew/agent_parts/spec_rebuild.py` |
| owned filenames | `src/kiro_crew/agent_files.py` |
| `model_managed`, `cc_model`, fork lineage | `src/kiro_crew/agent_state.py` |
| the KAS wire projection | `src/kiro_crew/acp/kas_agents.py` |
| the per-harness field rulings, and which backend has a mirror at all | `src/kiro_crew/providers/mirrors/` (`base.py`, `registry.py`, `identity.py`, `claude_code.py`, `codex.py`, `opencode.py`, `goose.py`) |
| where a mirror runs at session establishment | `src/kiro_crew/acp/runtime_session_setup.py` (`AcpRuntime._mirrored_session_mcp`), `src/kiro_crew/acp/client_mcp_array.py` (`AcpClient._resolve_session_mcp_servers`) |
| `allowedTools` → `permissions` | `src/kiro_crew/acp/kas_permissions.py` |
| `--agent` on the spawn argv, the freshness gate | `src/kiro_crew/acp/client_start.py`, `src/kiro_crew/acp/client_spawn_env.py` |
| `excludedTools` for Tool Search | `src/kiro_crew/agent_sdk/tool_search.py` |
| the provider and backend axes | `src/kiro_crew/agent_sdk/provider_identity.py`, `src/kiro_crew/agent_sdk/backend_identity.py` |
| Template pane GET / PATCH | `src/kiro_crew/dashboard/agent_admin/agent_detail.py` |
| fork / publish field handling | `src/kiro_crew/agent_capabilities.py` |

Skill resource mappings define the available set, not startup body injection. Crew
resolves the winning project/global spec for directory, search, list and exact read.
Native CLI execution uses a managed view without skill resources; the original spec
remains unchanged and supplies the mapping. Internal `kirocrew-skill-view-` specs
are omitted from Crew agent discovery, and from the stat-only fingerprints its
roster and spec caches revalidate on, so an alias write cannot invalidate them
(`agent_spec_format.is_native_skill_alias_name` is the one predicate both apply).
See [context management](../../../docs/architecture/context-management.md).

**Why does the Kiro IDE list `kirocrew-skill-view-...` agents?** The IDE's agent
drop-down shows every spec in `~/.kiro/agents/`, and a view has to live there
because kiro-cli resolves `--agent <name>` by name against that directory and no
other. Each view's `description` says so and names the agent to pick instead.
Views are pruned the moment the session that used them ends (and on every
spawn and gateway start), so the list shows only the live sessions' views;
everything else the projection keeps -- its lock, lease records and ownership
sidecars -- lives under the Kiro Crew data home (`<data_home>/skill-projection/`),
never in the agents directory. Earlier builds wrote those side files into the
agents directory too; the first gateway start on a newer build moves this
home's over. Picking a view in the IDE is harmless but pointless: it is the
named agent minus its `skill://` resources.
