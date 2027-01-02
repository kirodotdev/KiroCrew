# Context Management

What Kiro Crew puts in front of the model, in what order, and where each piece
comes from. Six questions, one section each: a fresh main chat session, the
per-turn additions, a sub-agent, the default agent versus any other agent, a
crew member's session, and which crew-member private files exist today.

This is a contributor document: it cites private symbols throughout, so it lives
here rather than in the packaged end-user tree (`src/kiro_crew/docs/`), whose
charter routes an engineering note to `docs/`. The packaged index links across to
it.

Everything here is read from the current code, and citations name a file and a
**symbol** (`src/kiro_crew/context_assembly/turn_message.py` → `build_message`)
rather than a line number, which rots. Where an older doc disagreed with the code, that doc was
corrected rather than annotated.

Detail this file deliberately does not restate:

| For | Read |
|---|---|
| Agent specs, `skill://` mapping, config files | [Agents & Configuration](../../src/kiro_crew/docs/agents.md) |
| Skill authoring, frontmatter, discovery tools | [Skills](../../src/kiro_crew/docs/skills.md) |
| Spawning, limits, results | [Subagents & Parallel Work](../../src/kiro_crew/docs/subagents.md) |
| Memory types, V1/V2, modes | [Memory & Learning](../../src/kiro_crew/docs/memory-and-learning.md) |
| Section internals and budget rationale | [memory-skills-hooks spec](../system-specs/modules/memory-skills-hooks.md) |
| Crew records, binding, `select_crew` | [crew-mode spec](../system-specs/modules/crew-mode.md) |
| Sub-agent lifecycle, host/profile resolution | [subagent spec](../system-specs/modules/subagent.md), [platform-context spec](../system-specs/modules/platform-context.md) |

## 1. Main chat session start

One function assembles the whole first-turn prompt: `ContextBuilder.build_message`
(`context_assembly/turn_message.py`) with `is_new_session=True`. It appends ~30
separately sourced strings and returns them joined.
`ContextBuilder.build_session_context` (`context_assembly/session_start.py`) builds
the middle — the part wrapped in `[SESSION CONTEXT …]`, and the only part injected
once rather than per turn.

**When a memory provider answers.** `build_session_context` asks
`memory_provider.chokepoints.session_route` once. On the default config that is the
builtin route and every block below is built as written. In `replace` mode the memory
and lessons family comes from the provider's `context` items instead, rendered by
`memory_provider/render.py` into the same frames and budgets (preferences and facts,
the activity index, the background activity block, `[Learned corrections]`,
`[Learned experience]`, `[Memory tools]` naming the provider), with every item scrubbed
like recalled text; a provider that cannot answer leaves `[Memory unavailable] ...` and
Crew's stores are not read. In `augment` mode one `[Memory from <name> (read-only)]`
background block follows Crew's own, at most a quarter of the pool. A read-blocked
(temporary) build asks nothing. A provider's `document` item (Global V1's
`preferences.md` or `projects.md`, moved whole) renders where Crew renders that file. In
`replace` mode a harness that reads `_meta.kiro.settings` is spawned with its own memory
switched off, so no second memory adds a block of its own.

### Block order

Each block is a bracket marker that is also a contract with the model.
`context_blocks.py` → `_MARKERS` is the authoritative list and `_CLOSERS` the ones
that close; the metering reads the final string back through them, so that table
cannot disagree with what was sent. Every opener except the request header
(`_LINE_START_EXEMPT`) is matched only at the start of a line, so a new block must
begin on its own line; the assembly newline-terminates the caller's
`request_prefix_context` for that reason.

| # | Block | Fed by | Condition |
|--:|---|---|---|
| 1 | `[AGENT SYSTEM PROMPT]` | `config/prompt.md` (on the Claude Code backend with `kiro-cli` respelled `claude code`, nothing else renamed; on a KAS session whose agent mounts the engine's sub-agent tool, the `kas_subagents` feature preview, its one `spawn_sub_agents` sentence, and the order to start a helper the person asks for, name that tool instead (`replace`), read once per session like the browse gate: `_engine_subagent_gates`, `kas_engine_subagents.contract_engine_subagent_mode`; its Slack, person-chat and agent-reader spans follow the session key and whether a dashboard tab shows it, see §2, item 5); `_load_agent_prompt` for a custom agent | skipped on a slim resume (unless the chat started with a session head its resumed session no longer holds, or, on the Claude Code backend, the restored history does not show a named agent's prompt as it is now: `session_head.history_holds`, or a minimal turn's history may have been compacted unseen, or a channel guest's message carries the prompt of an agent its session does not run), and at a session start on a KAS known to apply that exact text as the agent's prompt (`template://<agent>#prompt`, recorded through kiro-cli 2.33.1 or later, or on Kiro Crew's own engine from KAS 0.66.58; a custom agent's prompt with Crew's placeholders is sent there as this block renders it), on Claude Code whose session envelope carries it (same record), or holding it in its session head (`session_head.py`) |
| 2 | `[CRITICAL RULES]` | `_critical_rules_for` (runtime-conditional: the dashboard, channel or sub-agent variant, the last for a workflow step too; a dashboard or channel one is its `*_ASK_HELD` twin, a one-line pointer in place of `ASK_CORE`, when row 1's block in this message holds `ASK_CORE`, or on KAS when the agent is a crew kind (`ASK_AT_AGENT_RANK_AGENTS`) whose `template://<agent>#prompt` record holds it) | unless the agent sets `includeCrewContext: false`, or the session head holds this exact text |
| 3 | `[CURRENT DATE]` | `session_start.current_date_block`: `get_local_tz` + `KiroCrewConfig.timezone`, the zone's abbreviation followed by its IANA name (`18:26 PST (America/Los_Angeles)`) unless the abbreviation is the name (`UTC`) | always; again in every later message |
| 4 | `[CURRENT AGENT]` / `[RUNTIME]` | `_runtime_display_name`, trusted `runtime_source` from the dispatcher (`sections.runtime_identity_block`; the `[RUNTIME]` line is `runtime_head`, one spelling for this block, the minimal start and the follow-up refresh) | when a session key exists. A sub-agent's or a workflow step's block is the two lines alone: no person reads it, so the sentence about suggesting another interface to a user is left out |
| 4a | `[TOOL NAMES]` | `context_assembly/tool_names.py` → `tool_names_block` | Selected by `provider_type`, one block per harness naming that harness's own loader: kiro-cli `tool_search` by `<server>::<tool>` id, Claude Code `ToolSearch` with `select:mcp__<server>__<tool>`, MiMo Code `mcp_tool_search`, Codex `tool_search` for an MCP tool its list lacks (Codex defers every MCP tool for a model that supports tool search), a one-line no-loading note on every other harness that lists its tools directly, and for KAS the text below; an unknown or absent label gets none, and neither does an agent whose spec mounts no tool (`agent_files.TOOL_LESS_AGENT_NAMES`: the background helper, which also writes a workflow's script, a channel guest's agent and the Knowledge Library's). On native Windows the block of a harness behind the Windows harness mask also names the folders prepared for that harness's writes (`windows_write_limit`). Prompts and skills point at this block instead of naming a loader: `config/prompt.md` says to load a deferred tool as this block says and quotes only the refusals that mean deferred (a tool that "does not exist", `This tool is deferred`, `has not been loaded yet`). Also in a minimal start and re-sent after compaction; left out of both a full session start and that re-send when the session head holds this exact text. The kiro-cli and Claude Code blocks quote their harness's own refusal of a bare name (`A tool with the name … does not exist`, `No such tool available: …`) as deferred, not missing; the Claude one names `browser` by its full name, because a small model does not find that name from a pattern alone and tells the person the browser is not set up. On Claude Code a sub-agent's or a workflow step's block ends with one more line, to pass `run_in_background: false` in every `Agent` call (`_CLAUDE_RUN_HELPERS_LINE`), or, for a run told to start no agents unless its task asks for them, that it has no `Agent` and starts helpers with `spawn_sub_agents` (`_CLAUDE_FOCUSED_HELPERS_LINE`; claude-code-provider, *The built-ins a sub-agent run leaves out*). On KAS, direct calls use active definitions, with qualified-name examples and recovery for legacy loaders that return only bare names. The KAS block also follows the session's agent: `memory_recall` is a direct-call example only for an agent whose `JOB_TOOLS` row keeps it direct, and every other agent is told to call it directly only when its active tool definitions list it, to load it first when the current catalogue lists it, and that it is not available when neither does. The direct-call examples follow the same row: a row that holds a `kirocrew-work` tool shows the three work examples, any other row one tool of its own (the default agent's `memory_recall`), so no example names a server the agent does not mount; an example teaches the spelling and does not say the tool is in the session. The KAS block, not `prompt.md`, names the loader pair (`load_resource` or `tool_load`, by engine build) and says a loader that is itself not available means the other loader, not the direct-call fallback; it spells one ID out (`browser` is `tool::kirocrew-core::browser`), and for a Bot's chat a second (`session_create`, which hands work to a worker and which that chat's `JOB_TOOLS` row leaves behind the loader), because a small model that has the bare name alone looks for a command of that name in the shell; both quote the engine's two answers for a deferred tool (`This tool is deferred`, `has not been loaded yet`), and `prompt.md` reads them as deferred only where the session's tool list has the loader its block names. Loader inputs copy exact catalogue IDs; executor calls preserve the returned ID and never use the direct-call fallback |
| 4b | `[ACTIVE MODEL]` | `context_assembly/sections.py` → `active_model_block`, from the live provider's `served_model` (the accessor the dashboard's model label reads); the harness gate in `agent_sdk/served_model_identity.py` | goose sessions only (`crew_states_served_model`: goose's own system prompt names no model, kiro-cli's does), when the session reports a model; also in a minimal start and a slim resume, and restated every follow-up (§2). Without it a model asked which model it is answers from training priors |
| 5 | `[CREW MEMBER OPERATING MODE]` | constant prose | member DM slot, and `_member_dispatch_held`: the live session's `member_dispatch_mounted` (whether its composer actually appended the session-control entry), falling back to `_member_backend_can_dispatch` only when no provider evidence reached the build. `member.operating_mode_part` is the one gate for the session start and the first turn after a compaction |
| 6 | `[MEMBER IDENTITY]` … | `_build_member_section` (see §5) | V1 member sessions |
| 7 | `[UI LANGUAGE]` | `_build_ui_language_section`, the configured language | only when set explicitly; again after a resume and a compaction. `session_start.language_part` sends it with row 7a |
| 7a | the reply-language line | `sections.workflow_language_line`: `dashboard.preferred_language`, else "Reply in the user's language." | a workflow run's own session only, in place of row 20; also in a minimal start, a slim resume and each later step of a named session |
| 8 | `[CONTEXT SCOPE]` | `_build_context_scope_section` | a parent withheld a group (§3) |
| 9 | `[USER PROFILE]` | onboarding answers in config | non-empty, `lessons` group. `session_start.orientation_parts` is the one gate of rows 9 to 11 for the session start and the first turn after a compaction |
| 10 | `[WORKSPACE IDENTITY]` | `workspace_dir_for` | `kirocrew` agent only |
| 11 | `[DOCUMENTATION]` | `_build_docs_section`, the packaged docs dir | `kirocrew` agent, `project` group |
| 12 | `[Steering resources]` | `_load_steering_resources` → `file://*.md` in `~/.kiro/agents/kirocrew.json`, each anchored as kiro-cli anchors it (relative at the session's project, else `$HOME`; `~/` at `$HOME`; absolute at its own prefix), plus kiro-cli's inherited defaults (global steering; the project's steering and `AGENTS.md` when one is bound, except on Codex, OpenCode and Pi, which read `AGENTS.md` from their working directory, and on Claude Code when its session loads the project's memory files and the project's `CLAUDE.md` or `.claude/CLAUDE.md` links to or directly imports `AGENTS.md`, `agent_spec.harness_reads_agents_md`), less each file that is also directly in `~/.claude/rules` and that a Claude Code session loads whole from there (`agent_spec.claude_loaded_user_files`), front matter stripped; a `manual`/`auto`/`fileMatch` document withheld (`folder_steering.every_session_body`); gated by `context_assembly/inclusion.py` → `steering_resources_part` | **`ACP_BACKENDS_CREW_LOADS_SPEC_STEERING` backends**, `kirocrew` agent, `project` group, not a member chat; re-sent after a compaction (§2, item 8) |
| 13 | `[THREAD CONVERSATION HISTORY]` | `build_session_replay` (lossless, newest first, only rows after the newest typed `/clear` row, `clear_command.is_clear_command_row`), else `_recall_rows` truncation | new, non-resumed session |
| 14 | `[PREVIOUS TURN WAS CANCELLED …]` | `_build_stop_event_notes` | recent user stop |
| 15 | `[Memory …]` + `[Memory activity index]` + `[Memory activity]` + `[Memory tools]` | `memory.py` → `get_context`, `activity_index`, `get_activity_context` | not temporary, `memory` group; the activity block also needs `memory.inject_activity`, and `[Memory tools]` an agent that mounts tools (`agent_files.TOOL_LESS_AGENT_NAMES` do not) |
| 16 | `[Skills:]` (pinned bodies, then discovery) | `skill_runtime/delivery.py` → `get_context` | see §4 |
| 17 | `[Learned corrections …]`, then `[Learned experience …]` | vector `get_lessons_context`, else `lessons.jsonl` | `lessons` group; standing rules in the first block, `on_topic` past findings in the second, which a request overlapping none of them leaves as a notice only |
| 18 | `## Recent Session Context` | `conversation_log.recent_with_provenance` | `memory` group; left out on the first turn after a conversation reset (`/clear`, Reset conversation), when the dashboard turn passes `conversation_reset=True`, because its snippets would be the forgotten turns |
| 19 | `[FOLDER STEERING …]` | `context_assembly/inclusion.py` → `_render_folder_steering_section`, bounded by `_STEERING_CAP` (a fixed allowance, not a share of the base) | every provider; non-member chat, `project` group, not a minimal run; a slim resume re-sends it under the post-compaction gate, unless the provider reports compaction (a member's envelope carries it instead) |
| 20 | `[RESPONSE PREFERENCES]` | `_build_response_preferences_section` | reply-style level set; a Bot whose own Focus has its reply-style switch on (`member.member_soul`) gets the reply language only; not a sub-agent or a workflow step (`sections.AGENT_READ_SOURCES`) |
| 21 | `[CONVERSATION HISTORY …]` | outer replay, `build_session_replay`; its header names what a text replay omits (tool calls, their results, unwritten reasoning) | compressed history passed |

**The session head moves rows 1, 2 and 4a out of the message on KAS.** For a
dashboard chat of the default agent with the managed prompt stub, on a KAS known to
apply a client prompt, those three blocks ride in the agent's prompt, the engine's
first message, so its prompt cache serves them on every later chat; every other row
stays in the message (`session_head.py`; decision
`docs/request-for-change/rfc-kas-session-head-in-agent-prompt.md`; wire and records:
[providers](../system-specs/modules/providers.md)). A block whose record differs
from the render by one byte is sent here as before. The engine keeps its first message
through its own summary, so the turn after a compaction reads the same records. A held
block keeps its protected charge (`ContextParts.charge_held`), so memory admission is
the same as when it was in the message.

**A heartbeat's row 1 is the prompt of the agent its session runs.** The build names
that agent in `prompt_agent` and not in `agent`, so every other row, the skills rows
included, stays the default agent's
([heartbeat](../system-specs/modules/heartbeat.md), Session Identity).

**A Memory V2 member is the one exception to this order.** Its essentials
envelope (`_build_v2_essentials`) is not a row in the table: the last step of
`build_session_context` splices it in immediately after the critical-rules block,
ahead of every other block. Three rows are suppressed for it, each on the same
`not essentials` gate: the member row (6), steering (12) and the memory family
(15) — the envelope carries its own persona, project documents and memory
binding, so re-injecting those would duplicate them (§5). Read the table as the
V1 / non-member order.

**The per-chat steering list reads these gates, never a copy.**
`src/kiro_crew/steering_plan.py` answers, for one chat, whether each global,
project and folder steering file reaches it: `briefing` for a member chat (the
envelope decides), `harness` where KAS (`native_steering`) or kiro-cli (while the
workspace inherits default resources, or for a document the agent's own
`resources` name) loads it, or where a live Claude Code session loads it whole from
`~/.claude/rules` (row 12; a member chat included), and `no` on a harness with
no path (`_project_steering_delivered`). A file that session loads reads
`always`, whatever its `inclusion` says, because Claude Code does not read that key.
Before the first turn, such a file that Crew leaves out reads `harness` too, from the
rules a session starting now would load.
Where Crew writes the text it reads the writer itself, not a copy of its rules: on
the `ACP_BACKENDS_CREW_LOADS_SPEC_STEERING` backends (the `kirocrew` template the turn resolves) the rows come from
`context_assembly.agent_spec.steering_resource_documents`, the one list
`_load_steering_resources` joins, so a document the load keeps is `yes`, one it
withholds is `no`, and one it reads from outside the two trees (`AGENTS.md`, on
Claude Code, unless Claude Code reads it through the project's `CLAUDE.md`, row 12)
gets its own row; folder documents are `yes` only when row 19's bounded section, rendered
at the same `caps.steering` after the same `_folder_steering_delivery_snapshot` skip
(the live session's launch record included), keeps them, and `briefing` in a member
chat, whose essentials envelope decides them. `GET /api/chat/slots/{slot}/steering`
(`dashboard/handlers/chat_steering.py`) serves it to the Context breakdown tab;
`test_chat_steering_plan.py` pins the Claude Code verdicts to what
`_load_steering_resources` sends. Design:
`docs/request-for-change/rfc-chat-steering-context.md`.

**A chat can switch one of those files off, where Crew writes its text.**
`src/kiro_crew/steering_off.py` stores, per session key, the resolved paths a chat
switched off (`chat_steering_off.json` under the data home, paths only, sealed
read-only for the agent like the other keystone leaves; see
[security](../system-specs/modules/security.md)). `build_message` reads that set
itself (`steering_off_for(session_key)`) when its caller passes none, so every
channel's turn honours it, and passes it as `steering_off` beside `steering_dirs`
through `build_session_context` and
`post_compaction_parts` to one writer: `_load_steering_resources`, the Claude Code
`[Steering resources]` load, at session start and after compaction, which leaves
those documents out. Every identity in this exchange (the load's `resolved`, the
plan's `_resolved_target` and Claude memory targets, the handler's `_resolved_str`,
and the store's records on the way in and out) is spelled without Windows' `\\?\`
prefix (`platform_compat.strip_extended_length_prefix`, lexical), so a `\\?\`
project directory or a racing resolve cannot list a loaded document as not loaded or
inject one the chat switched off; a record written under the prefixed spelling is
read as the plain one. The same load also serves Codex, but only a Claude Code chat
honours the set: the Claude Code backend reads neither steering tree itself, so
that load is the one sender Crew can name for an in-tree file there, and a Codex
chat's list offers no switch, so a set stored while the chat ran on Claude Code
is ignored once it runs on Codex. An empty
set takes exactly the old call, so the turn text is unchanged.
`PUT /api/chat/slots/{slot}/steering` switches a row whose `switch` is `on` or
`off`: only a Claude Code chat's files that load sends whose resolved target sits inside
`~/.kiro/steering` or `<project>/.kiro/steering`. A file the load reads but
withholds (`inclusion` other than `always`) reaches no turn, so it reads `none`
and keeps its own reason. The load's own documents from
outside the trees (`AGENTS.md`, `~/.claude/CLAUDE.md`), a tree link that
resolves outside its tree, and every file of a tree whose root is itself a link
(only the home or project anchor is resolved), and a tree file a Claude Code
memory file (`CLAUDE.md`, `CLAUDE.local.md`, `.claude/CLAUDE.md`) links to or
imports with `@path`, read `none`, because Claude Code loads `CLAUDE.md`
itself and removing Crew's copy would not hold. A tree file that is also directly in `~/.claude/rules` reads
`none` too before the chat's session starts, and `unavailable` once the live session
loads it. Folder steering takes no
switch-off on any harness, because a harness may load a folder file itself (Codex
and kiro-cli load the project `AGENTS.md`); those rows read `none` too, and a
file KAS or kiro-cli loads reads `unavailable`. #34598 tracks offering it where
one harness can say exactly which files it loads. A crewmate's
essentials envelope is not filtered: every chat whose turns carry it (the
crewmate's DM, an ordinary chat that picks the crewmate, or the crewmate's
worker or delegate) keeps its rows `briefing`. The route reads that from the
turn's owner (`resolve_turn_owner`'s record, else the chat's crewmate pick), not
from the slot's mode.

Then the per-turn blocks of §2 follow, and the user's own text is last. This
build happens *after* the user's message arrives, so it lands directly on
time-to-first-token: `build_session_context` stamps `_mark(...)` per group
(`member`, `preamble`, `profile`, `workspace`, `docs`, `steering`,
`thread_history`, `stop_notes`, `memory`, `skills`, `lessons`, `provenance`,
`finalize`) and `_emit_context_section_timings` logs and histograms them. A
gateway makes the skills read once ahead of its first session
(`skill_first_read.first_read_after_ready`, past readiness and on a worker
thread), so that session's `skills` mark does not carry the process's first
read; the build itself reads through the loader as before. A re-walk of the
skill list that has come due is started ahead of the build in the same way: when
the person focuses or types in the chat, and again as a turn that starts its
session begins its claim (`dashboard/skill_read_ahead`), so a session start's
`skills` mark does not carry the re-walk either
([memory-skills-hooks spec](../system-specs/modules/memory-skills-hooks.md)).

### What memory contributes at session start

`build_session_context` calls `MemoryStore.get_context` with
`include_activity=False` for the protected half, then
`MemoryStore.get_activity_context` for the background half:

- **Preferences** — injected **complete**, not capped, while the protected set
  stays under the model-safe ceiling.
- **Semantic memory** — the eligible `pref.*` records
  (`get_preferences_context`) are protected but bounded by the startup allowance
  `_PREFS_STARTUP_CAP` in `context_assembly/budget.py`: over it, rows are ranked by
  overlap with the request and kept whole; a row that would cross the cap is
  skipped and the lower-ranked rows are still tried, and an omission notice
  points at `memory_recall` for the rest. Task facts arrive in the activity
  block below, query-ranked and with the `pref.*` rows dropped
  (`get_semantic_context(facts_only=True)`) so nothing ships twice.
- **`activity_index()`** — protected: a bounded index of project headings and
  the last three days' titles (the `days` default of `activity_index`; its `cap`
  default bounds the characters), plus a
  `[Memory tools]` line pointing at `memory_recall` for the bodies.
- **Projects, daily history (14 full days, then decayed summaries and counts to
  day 180), task facts, episodic fragments** — the `[Memory activity]` block,
  one **ordinary background part** under the section
  caps (`projects`, `memory_history`, `semantic`, `_EPISODIC_INJECT_CAP`). The
  admission loop admits it whole or drops it whole, so a long history can never
  displace preferences or lessons. `memory.inject_activity: false` withholds
  it and the `[Memory tools]` line then says so.
- **Dashboard change lines** -- the owner's own change on a route a change card
  can also write (`change_card_catalog.MEMORY_ROUTES`), made through a card or
  by hand on the Settings page, appends one `Dashboard: <what changed> (via ...)`
  line to Global memory history (`dashboard/handlers/change_cards.py`
  `_record_memory`). It is how a Bot asked "why did this change?" can answer
  from `diagnose_settings`' `recent_changes`, and why a hand edit is recorded too:
  a card-only log would miss the change the user is asking about. A line names
  what changed, never a secret, environment or token value
  (`describe_manual_change`), and with `memory.persistence_enabled` off nothing is
  written.

Lessons (`learn_add`) are separate and injected for **every** agent, custom
included. A lesson with no `repo_scope` applies everywhere; a scoped one reaches
only sessions whose project is inside that tree. The legacy `scope="workspace"`
tier never reaches a prompt. In a Shared Crew every admitted person's lessons and
preferences land in the one Crew store and reach every session, the owner's
included; a newer conflicting lesson replaces the older one (see
[Shared Crew memory changes](../system-specs/modules/shared-crew.md#memory-changes)).
The stored `written_by` label is never injected.

### Budgets and caps

Two independent allowances plus one ceiling. Every limit is in characters, not
tokens, because characters are exact and free to count.

Each per-block budget is `_budget(fraction)` — a **share of the base**, never a
number of its own. The base, the shares and `_ResolvedCaps` live in
`src/kiro_crew/context_assembly/budget.py`. The share is what the code states and what stays true when the
base moves, so the table quotes the share and the constant to read it from rather
than a byte figure (`docs/system-specs/common/code-style.md` owns this rule).

| Name | Share of the base | Constant |
|---|---|---|
| Background admission — the base every share below divides | whole | `_CONTEXT_BUDGET_BASE` |
| Preferences | 2.6% | `_MEMORY_PREFS_CAP` |
| Projects | 3.9% | `_MEMORY_PROJECTS_CAP` |
| Daily history | 16% | `_MEMORY_HISTORY_CAP` |
| Lessons (ordinary budget) | 22.6% | `_LESSONS_CAP` |
| Learned experience (past findings) | 5% | `_LESSON_EXPERIENCE_CAP` |
| Semantic / episodic | 7.7% each | `_SEMANTIC_MEMORY_CAP`, `_EPISODIC_MEMORY_CAP` |
| Preamble headroom | 3% | `_PREAMBLE_HEADROOM` |

Seven more limits are fixed constants rather than shares of that base, so read each
one where it is defined:

| Name | Constant |
|---|---|
| Standing-rule block at session start (window-independent) | `_LESSONS_STARTUP_CAP` |
| `[Skills:]` startup index (the `_SKILLS_CAP` default on every window; `skills.index_budget_chars`, or the security policy's `skill_budgets.index_budget_chars` which wins over it, sets another value, clamped to 5% of the session's model window in characters and never below the default; the only path a skill's name and description have to the model at session start, so a 15% share of the pinned base named about 25 skills and dropped the rest of a large library without notice; an authored block, so it is not charged to the pool and the memory blocks are not charged for it; the index says how many skills it lists of how many, and Customize → Skills → Context budget shows the same listed count, against a total that also counts the gated skills (§4, item 5)) | `_SKILLS_CAP` |
| `[FOLDER STEERING …]` section (window-independent; every document in it is an every-session rule, and on a harness that does not load `.kiro/steering` itself it is the only path those trees have) | `_STEERING_CAP` |
| Confined project skill bodies | `PROJECT_SKILL_BODY_CAP` in `skills_body_reads.py` is each body's read limit; the total a trusted project's `always: true` bodies share is `caps.project_skill_bodies`, that same value by default and set by `skills.project_always_budget_chars` or the policy's `skill_budgets.project_always_budget_chars`, clamped like the index |
| Episodic block on a new session | `_EPISODIC_INJECT_CAP` |
| Memory activity index | the `cap` default of `activity_index` in `memory.py` |
| Per-message truncation on the fallback path | `_PER_MESSAGE_CAP` |

Thread history has its own reference base, `_HISTORY_REFERENCE_BASE`, and takes
21% of it on the fallback path (`_HISTORY_BUDGET_CHARS`) and 27% compressed
(`_COMPRESSED_HISTORY_CAP`), each then scaled by the model window. One embedding
deadline covers a whole prompt build: `_PROMPT_BUILD_EMBED_TIMEOUT_SECS`, five
seconds; a missed embedding is ranked by keyword. A dashboard turn starts the
embedding of the user's own span of the first message (`recall_query`, what the build
ranks unless the turn matches no skill), before the build (`embed_startup_query`), beside session startup
when the turn has to start the session itself. A build that finds that embedding
cached reads it at once, and one that finds it still running joins it and waits
`memory.startup_recall_timeout_secs` (one second) instead. On that same cold start
the build's memory reads start early too (`prefetch_session_memory`); the build
takes them only when none of their inputs moved, and reads for itself otherwise.
A background embed already inside the model does not hold these waits: the
build's query embed stops it at the model's next step and runs first
(`embeddings_preempt.py`; see
[memory-skills-hooks](../system-specs/modules/memory-skills-hooks.md)).

- **Admission is by whole block, never by slicing the joined prompt.** Protected
  blocks (rules, preferences, identity, steering, pinned skill bodies) go first and
  are never truncated below the model-safe ceiling; the rest spend what is left, and
  an omitted block is named in a `[Context budget: omitted …]` line.
- **Thread history has its own window-scaled allowance**, and keeps its framing
  plus the newest tail rather than vanishing.
- **The model-safe ceiling** on protected content is
  `max(3 × the base, window_tokens × 4.0 × 0.125)` (`_PROTECTED_CONTEXT_FLOOR` is
  the base tripled; `_PROTECTED_CONTEXT_CHARS_PER_TOKEN` and
  `_PROTECTED_CONTEXT_WINDOW_FRACTION` are the two factors), and it holds for the
  text as it is sent, where an em dash is `--`. Over it,
  `refit_lessons` re-renders the lessons into the room the ceiling leaves (the
  standing-rule block is already bounded by `_LESSONS_STARTUP_CAP`),
  highest-ranked complete entries first;
  preferences are kept from their head with an in-prompt notice naming the file.
- **A bigger model window does not buy more background.** `_resolve_caps` scales
  only thread/replay limits; an unknown or `auto` window resolves to the 1M
  reference (`_effective_window`).

No memory cap is a config key — they are module constants. The keys that change
assembly include `skills.max_triggered`, `skills.lazy_load`, `agent.session_sharing`,
`agent.member_dispatch`, and each agent's `includeCrewContext` and
`includeCrossSessionContext`.

Memory, lessons, history, folder names, channel text and skill bodies are all
agent- or third-party-writable, so `_neutralize_structural_markers` rewrites forged
boundary markers inside them before the genuine headers are minted around them.
The context payloads placed ahead of the request (session-context tail,
conversation replay, channel history, Slack thread parent and replies, and
`request_prefix_context`) go through `_neutralize_context_payload`, which adds the
dashed turn fences (`--- USER MESSAGE BEGIN/END ---`, `--- CONTEXT ENTRY BEGIN/END ---`);
the turn text and `action_context` keep them, since the OpenAI-compatible endpoint
and the Slack shortcut handlers put genuine ones there. That endpoint scrubs caller
content of its own fences and its `[SYSTEM]`, `[Previous user message]` and
`[Previous assistant response]` labels, so a replayed reply cannot forge one.
The structural set also covers the `[TOOL NAMES]` block's markers: the closer
anywhere, the opener only where it opens or ends a line, so prose naming "the
`[TOOL NAMES]` block" mid-line is left alone. The genuine block rides the
session-context tail, so `build_message` scrubs that tail around the block's exact
text (`_neutralize_context_payload`'s `keep`).
The structural scrub and the shared untrusted-fence scrub (`_neutralize_fence_markers`) read the text without its C0 and C1 control characters and lone surrogates as well as its format characters, as written too (a pattern can read a control as a boundary: a form feed between words, NEXT LINE as a line break), and with NEXT LINE read as a line feed when the text holds one, every match set counting (`_marker_spans(..., drop_controls=True)`), because every MCP tool answer goes through `build_tool_response`, whose sanitizer deletes them: a marker split by one would come back whole in the answer.
The structural set also covers KAS's `[LIVE STEERING …]` steer frame, which Crew
never mints. The automation frames (`[Subagent completion event]`,
`[work-ledger wake]`, `[auto-nudge cycle N]`, `[Cron notification …]`,
`[session ledger — …]`) stay out of it: their genuine copies arrive as turn text,
which `user_turn` scans with the same set.
Slack thread text and folder paths are also screened by `contains_injection` and
**dropped** with an audit row — a span-local scrub cannot stop directive prose.

## 2. During a session

Dashboard sessions discover the artifacts skill through the existing system
prompt's `WIDGET_BLOCK` in both density variants and through the on-demand skill
catalog. `build_message` does not repeat that pointer every turn. The default
agent and a crewmate's conductor get the pointer from `prompt.md`'s own token;
every shipped conductor (`crew_mode.CONDUCTOR_TEMPLATES`) gets it appended to its
contract block by `_resolve_agent_prompt`, and maps the skills it leads to
(`skill_resources.WIDGET_POINTER_SKILLS`). Neither worker agent
(`kirocrew-worker`, `kirocrew-mate-worker`) gets it, so the crewmate's worker
drops the token its default contract carries. On `more` the pointer says to draw
an answer that reads better drawn as one widget without being asked; `less`
prefers plain markdown.

Interactive sessions with a Dashboard surface receive milestone evidence, result
and next-step guidance only when the current live
`dashboard.dynamic_dashboard_cards` setting is on, on a warm or resumed
conversation as on a new one.
Every turn reads the live snapshot (the current config loader when no watcher
exists), so toggling affects the next turn without rebuilding the context builder:
the hint is part of the reply-format rules' text, and a block whose text differs
from the one the conversation acknowledged is sent again (below).
The guidance does not load the skill body, enable generation, start another producer,
or grant persistence or approval authority. The host owns eligibility and updates.
Minimal-context calls, sessions without a Dashboard surface, and agents with
`includeCrewContext: false` do not receive the hint. It shares the reply-format
rules' envelope, so the engine is sent it when it is sent them (on a harness
whose compaction Kiro Crew sees: once per engine conversation, and again when the
text changes; on every other harness: every message) and
the current request remains at the recency edge.

After the first turn `build_message` injects no transcript — the ACP session
carries its history natively, and a second copy is two sources of truth. Per turn
it adds:

| Block | Source | When |
|---|---|---|
| `[CURRENT DATE]` | `session_start.current_date_block` | every follow-up, with the time that message was sent: the agent prompt names the line as its clock, a Bot's prompt as the zone of each time it reports, and a chat in use keeps its conversation past midnight. A message that switches the agent has the line in its new head. Each message has another text, so the line is bound in no slot |
| `[RUNTIME]` refresh | trusted `runtime_source` | every follow-up; on a channel the line brings the diff-block mandate, which says itself that it holds until another interface is named. At the wire the line, the mandate included, is sent as the reply-format rules are (below), in `RUNTIME_SLOT`: a turn on another surface changes its text, so it goes out, and the session start's (or a resume's) `[RUNTIME]` header counts for the line, so the first follow-up on the start's surface is not sent it. On a channel the header counts only when its message also states the channel's diff rule |
| `[ACTIVE MODEL]` refresh | the live provider's `served_model` | every follow-up on a goose session that reports a model, because a live `set_model` keeps the conversation and the session-start line would name the old model. Inside one turn, a retry loop that switches the model before re-sending the prompt it built (`stream_and_collect`, the sub-agent ladder) sends it through `ActiveModelLine` (`llm_helpers_parts/model_fallback.py`), which rewrites the line to the model now serving. The dashboard restates it the same way after its start-of-turn restore probe and Jev routing (`_turn_dispatch_gates`); its throttle swap re-queues the user's text, so that prompt is rebuilt |
| Channel history | `channel_history.context_for` | group-channel turns, except a thread turn that carries `[SLACK THREAD REPLIES]` |
| `[SLACK THREAD CONTEXT]` | thread parent / metadata | Slack threads. At the wire the form that only names the thread (`turn.thread_ids_block`) is sent as the reply-format rules are (below), in `THREAD_SLOT`: another thread changes its text, so it goes out. The form with the thread's first message, and the one that says it was withheld, go out with every message that carries them |
| `[SLACK THREAD REPLIES]` | `slack/thread_replies.py`, fenced as untrusted | a Slack thread turn with replies it has not seen |
| `[PROJECT]` | the slot's project dir (`turn.project_line`) | every turn, `project` group. At the wire the line is sent as the reply-format rules are (below), in `PROJECT_SLOT`: another project changes its text, so it goes out. For a chat whose project is a fork's own copy, the line also names the folders its copied messages point at (`fork_copy.sources_of`, read from the copy's name), so that note goes out with it |
| `[BOARD]` | slot board tags, sanitized ids | slot carries tags |
| `[DASHBOARD]` | `dashboard_agentic.root_session_dashboard_block` → `session_turn_block`, the Bot block keyed by the session's own store key: the page line (and, on a board page, the board lines), no field-write lines (no `kirocrew-panel`) | a dashboard chat that is a ROOT session (`is_root_session`) running the conductor template (conductor mode; not a Bot, `agent_kind != "member"`), not a Bot DM, and whose page has been ADOPTED (a Bot's block rides in its member section instead) |
| `[RESOURCES]` | `resource_status.probe`; with the runtime fabric on, one reading kept for 2 s for every message built on the host (`context_turn_fabric.py` `_turn_probe`; other callers read fresh) and the agent budget's report (`AgentBudget.report`, no host read, worded by `budget_report`) | host memory tight/critical (on macOS a kernel memory-pressure level of WARN or worse instead, while it can be read), or the agent slice within `_SLICE_TASKS_TIGHT_RATIO` of its cgroup `pids.max`; not in a minimal context. A tight or critical line gains the budget's in-use and waiting counts. Separately, while starts wait in the agent budget, every build, a minimal one too, except a turn a person sent (on a dashboard slot, `directive_user_origin`; on Slack, Telegram or a `messaging` channel, `build_message`'s `person_turn`, set from that channel's own person test and never on a recovery replay), carries one line: that agent starts are waiting and how many, the slots in use, the reading's age, that waiting starts run in turn and are not to be started again (one that cannot start reports it), and not to add a wave now. Nothing waits: no line |
| `[MCP SERVERS]` | `context_assembly/mcp_servers.py` → `turn_block`, from the session's MCP report (`SessionMcpReport.not_ready`) through the gateway's `mcp_states_for_session` | the session has a server it cannot use: every turn while one is still connecting (the turn can wait for it with `mcp_server_wait`), once per change for settled states (failed, needs a sign-in, switched off, held back for a `secret://` env reference, left out by a registry; under `agent.mcp_registry_mode` the held-back rule names no Share fix and says no `secret://` reference is resolved for the user's own servers while the mode is on), and once, by name, a server an earlier block listed that the report now holds as connected (never one that only stopped being listed). A rebuilt window (a new conversation, the first turn after a compaction) is told again, since what the old window was told is not in it. The prompt is written after the context is built, so both transports read the block again right before the write (`acp/mcp_block_refresh.py`) and send the one true of the session then: a server that connected in between is not named as still starting. Names only, screened and fenced, up to 256 on the still-starting row (every name the session's report holds) and twelve on a settled one, then a count; never a failure reason. A session whose report left servers out at its bound gets one more row, once per count: how many servers are not tracked, and that one of them may be the server the request needs. Not in a minimal context, and not for a sub-agent child, whose spawn names its servers |
| `[AWS ACCESS]` | `context_assembly/aws_access.py` → `turn_block`, from fixed text (the lines `deny_guidance.py` also puts in the AWS refusal advice) | once per context window: a new conversation and the first turn after a compaction. A chat gets the first steps (`chat_note`): run `aws` plainly, when a profile flag applies, the owner's own credential command where the shell can see the owner's AWS files, otherwise no retry after a failed lookup and one call of Kiro Crew's own route (the `aws_access` tool, which a person confirms) and the `aws login` hand-out. What each sandbox tier shows of `~/.aws` and what a failed lookup means ride that tool's refusal (`mcp_tools/aws_access.py`). An agent without the tool sees no such refusal, so its note holds both (`note_text`). `_has_access_tool` reads that from the agent's spec and what a spawn on its harness adds, and any doubt counts as without. The text names every tier, because no code that builds a prompt is handed the tier a session got. One more sentence rides either note when `aws.project_profiles` binds any folder. A Bot's own chat gets one line instead: its worker does AWS work. A dispatch-only conductor (`agent_files.DISPATCH_ONLY_CONDUCTORS`: the goal conductor, its ledger alias, the pipeline and the security conductor, whose charters say they never do a work item's work) gets a shorter line, `conductor_note`: AWS work is a work item to dispatch, `aws` run plainly where its charter lets it, the profile rule, the owner's own credential command, no retry, the `aws_access` tool once and the `aws login` hand-out. The worker's chat gets a chat's note, so the bound-folder sentence rides there. The session counts as told only once a turn settles as landed (`aws_access.settle`, called from `rollback_skill_bodies` / `commit_skill_bodies`); until then every build carries the note, so a caller that never settles sends it each turn. Not in a minimal context, not for an agent whose spec mounts no tool (`agent_files.TOOL_LESS_AGENT_NAMES`) and not for a turn with no session key. A sub-agent's or a workflow step's session gets `subagent_line` on the same rail on its fresh (not resumed) first message, with no told record (`turn_block(child_window=...)`): nothing re-injects its context |
| `[WORKER MCP]` | `context_assembly/worker_mcp.py` → `turn_block`, from the spec its dispatch reads (`automated_mcp_scope.read_child_spec` of `kirocrew-worker` on the configured backend in the turn's project for a conductor, `mate_worker.member_worker_spec` for a Bot's own chat) | once per context window and again when the worker's rows (name and description) change. The names dispatch takes (`worker_mcp_selection.offer`, the conductor's own narrowing applied, a scope-switched-off server left out), the always-kept ones left out, up to 40 rows; a name not in a character set with no bracket, angle or line break, over 128 characters or reading as an instruction is counted with the rest, never shown cut, and the count names `worker_capabilities` for a conductor. One description each, capped at 60 characters and cut to that character set; on a backend that cannot narrow a worker the closing rule says to leave `mcp_servers` out; nothing for an empty list. Only for `kirocrew-conductor`, `kirocrew-ledger-conductor` and the mate conductor; not in a minimal context, not for a sub-agent child or a turn with no session key. Settled like `[AWS ACCESS]`. A worker whose record carries a conductor's `mcp_servers` (`worker_mcp_selection`) gets the same block, fenced the same way, naming the servers its own spec has that the selection withheld and how to ask its conductor for one; a session with no selection gets nothing from it |
| `[SCRATCH MOVED]` | `context_assembly/scratch_moved.py` → `turn_block`, from the paths the session allocation recorded (`note_moved`) | once, on the next turn after a resume that could not rejoin the chat's earlier scratch directory (the sweep reclaimed it, or the ownership check refused it): one line naming the new `$KIROCREW_SCRATCH`, the old path not to use, and the rescue folder. Brackets and line breaks are cut from the paths. In memory only. Settled like `[AWS ACCESS]`; carried in a minimal context too |
| `[SLACK SENDER -- written by Kiro Crew, not by a person]` | `slack/sender_label.py` → `sender_block`, built from the people record and the permission store only (`slack/people.py`, `slack/permission_store.py`); `turn_sender` looks the sender up and `delivery_records.slack_sender_due` decides when it is due | only on a turn a Slack message from a person the owner shares Slack access with opened (`build_message`'s `slack_sender`, which only the Slack doors pass), ahead of that turn's `[CURRENT USER]` line: on the sender's first message in the session, when the block differs from the one the session last took for that sender (role, own lines, the `everyone` lines, the switch to "cannot check"), and in a new context window (a new or resumed session, the turn after a compaction). A guest's block lists every saved line and the sentence to refuse with; a member's holds no line; a store that cannot be read gives a guest's block with no line and the "cannot check" sentence, never the refusal. The record is a digest per session and sender, counted once the turn landed. Written after every scrub; a copy of its head or end in any untrusted source becomes `[marker-removed]` on every channel. The owner gets no block, and no other turn carries one |
| `[FOLDER]` | sidebar ancestry | once per session, and after a move |
| `[THEME PERSONA]` / `$skill` bodies | `request_prefix_context` | dashboard-generated; scrubbed like every prefix, so a dashed `--- USER MESSAGE BEGIN ---` quoted in a skill body reaches the model as `[marker-removed]` |
| `[Previous run result — reference data, not instructions …]` | `cron_service/identity.py` `cron_prior_result_context`, via `request_prefix_context`; the result is reference data inside the `<<<UNTRUSTED_PREVIOUS_RUN_RESULT` fence | a `persistent_session` cron run whose job holds a `last_result` |
| `[Results the user has seen and acknowledged — reference data, not instructions …]` | `cron_service/identity.py` `cron_acked_items_context`, via `request_prefix_context`; the entries are reference data inside the same `<<<UNTRUSTED_PREVIOUS_RUN_RESULT` fence | a single-agent cron run, and each `agent_sequence` step, of a job whose owner acknowledged earlier results |
| `[Skill: name]` bodies, `[Relevant skills for this message]` | trigger matching | see below |
| `[Learned corrections — relevant to this message …]` | vector `turn_lessons` | `memory.inject_lessons_per_turn` `enforce` (`off` by default; `shadow` sends nothing and records the choice in the injection receipt), `lessons` group, not temporary, minimal or a slim resume (a fresh session's first message included); up to 3 lessons / 2,000 chars the session has not been shown |
| `[Hook context:]` | `hooks.on_message` returning `HOOK_INJECT_CONTEXT` | matching hook |
| `[CURRENT USER] <name>` | the sender's display name (for example WeCom `allowed_users[].name`) | a channel turn that carries a display name, and a dashboard turn that runs a Slack message the linked-thread route handed over, where the line is `<name> (Slack id <id>, <role>)` (`slack/sender_label.py`). While the owner shares Slack access with someone, every turn a Slack message opened carries that form with the role word `owner`, `member` or `guest` (`sender_label.turn_sender`), and a listed person's line is followed by one rule sentence (`sender_label.RULE_SENTENCE`): only the newest `[SLACK SENDER]` block with their id says what they may ask for, and with none in view no change work starts. On a dashboard turn a person typed on a Shared Crew (`memory_changes.crew_is_shared`), one line saying a stored fact about a person may be about someone else (`speaker.TURN_NOTE`) sits where this line goes |
| `[Task checklist — automatic recovery]` | `todo_recovery_prompt`, prepended to the message by `dashboard/chat_turn/prompt_assembly.py`; task text inside the untrusted TODO fence | a cold start without provider history, or a recovery still pending; it settles on the provider's first event. Never on a harness that keeps its checklist itself (`SessionCapabilities.keeps_own_checklist`, claude), which has no `todo_list` tool |
| `[Task checklist — person edited]` | `todo_sync_prompt`, prepended the same way | a warm turn with person edits not yet stated to the agent; marked stated on the provider's first event. Never on a harness that keeps its checklist itself, as above |
| `[REPLY FORMAT RULES]` + guidance | `_interactive_guidance`; its `ask_question` and `suggest_followup` paragraphs are the only trigger either card tool has (`config/prompt.md` names neither), so only a session whose card can render is told to call one (the size paragraph, `sizing.SIZE_FIRST_GUIDANCE`, tells the agent to judge how big the request is, count the long parts that can run at the same time and, for two or more, start them all together, one sub-agent or worker per part (a session with sub-agents does one part itself); the slow-work paragraph after it, `turn.SLOW_WORK_GUIDANCE`, tells it to do what later steps allow already before it starts or waits for something slow; both stand here, right above the request, because the agent settles them in the step that starts the work; a run no person reads -- a cron job, a sub-agent, a webhook, a task or workflow step -- has no such block and carries these two alone, in the same place, in every built message (`turn.plan_guidance`): its size paragraph, `sizing.SIZE_FIRST_UNATTENDED`, tells it to use the sub-agent tool that waits, because its reply is its whole result, and a chat that runs one API turn (`remote_turn.is_one_turn`) carries that paragraph in its block for the same reason; `sizing.size_rule` picks the paragraph, and gives none to a turn that can hand nothing out, nor to one that would wait for a person's yes with nobody there ([subagent](../system-specs/modules/subagent.md), "Delegation policy"); the `[OPTIONS:]` paragraph is `turn.OPTIONS_REMINDER`, which states every constraint the critical rules put on the line and its labels; while the Smart notification setting `dashboard.smart_notification` is on (`notifications.inbox.enabled`, the live snapshot only) it ends with `OPTIONS_BRIEF_SENTENCE`, asking the agent to say before the tag why the person is needed, which choice it recommends and why, and what each choice leads to later; a conductor's worker grill paragraph is `worker_grill.GUIDANCE`) | interactive sessions, in every built message: each paragraph starts a line and a blank line follows it, so the request header starts its own line. At the wire, on a harness whose compaction Kiro Crew sees (kiro, kas, codex, claude), a chat with a crew member included: once per engine conversation, and again after anything that can drop it; the suggest_followup paragraph, which only a turn a person sent carries, has its own slot. Everywhere else: every message. A Bot's own chat with the owner, while the `decision_cards` Feature Preview is on, also carries `decision_cards_note.py`'s paragraph after the `ask_question` note: when to open a decision card, that it comes before the `[OPTIONS:]` rules for that decision, and, on Claude Code and on KAS when it defers them, how to load the card tools. With the preview off the guidance is unchanged and the chat's binding is not read |
| `[Size estimate from the decision model: …]` | `sizing.size_line`, from the `work.size` decision point ([decisions § 19](../system-specs/modules/decisions.md)) | a turn that holds a request, when a decision model is on for `work.size` and its answer is clear: one line saying that parts of the request can run at the same time, or that it is one piece of work. It is about this one request, so it stands outside the rules block. Never for a turn made of Kiro Crew's own words, a sub-agent, a turn whose message a message hook changed, or a turn that carries no size paragraph, such as a Dashboard card's |
| `[CURRENT USER REQUEST …]` + the user's text | the turn | always last |

**A server the chat is only joining.** With the runtime fabric on, a server that
runs already is not on the `[MCP SERVERS]` block's still-starting row while the
chat is only joining it. A text of its own, fenced the same way, says to use its
tools without a wait (`context_mcp_servers_fabric.py`, from
`acp/mcp_joining_fabric.turn_states`; which servers:
[mcp](mcp.md), *A server that is still starting*).

The request keeps source provenance through assembly. `user_text_range` names
what the person typed inside a dashboard envelope, and a declarative transform
reports where its unchanged input lands after its prefix and suffix. Marker and
sender-tag scrubbing, quick-prompt replacement, and punctuation folding map that
range forward before `prompt_segments.around` marks the request. An empty range,
used when an `@prompt` body replaced the typing, extends only to the retained
input's end, never into a transform suffix. A transform without an exact input
map is injected in full, so generated hook text cannot be upgraded into an
attachment. A quick-prompt token at the start of a transform's own output still
expands, but that whole generated expansion is injected. Without a transform,
an out-of-range caller span is clamped to the turn as before. Quick-prompt
instructions from the person's mapped slice remain request text, while their
typed-text attribution stays empty.

The guidance paragraphs sit **before** the request header on purpose: trailing
them displaced the request from the prompt's recency edge and the model regressed
to an older question. The block opens on its first rule, one paragraph per line
group with a blank line after each, so the header starts its own line and the
context breakdown finds it there. A turn with no context at all has no header,
and its guidance trails the text with the bytes it always had.

**The engine is sent the reply-format rules once per conversation, where Kiro
Crew sees the harness's compaction.** Every built message carries the block, as
it always did: the builder's output does not change, so everything that reads
the built message (the user-span bookkeeping, the context extents below, a
caller's own prefixes, logs) reads what it read before. The engine replays its
own history, so a second copy only grows the context. `build_message` binds the
block as the provider's delivery envelope in its own slot (`EssentialDelivery.bind`
with `slot=RULES_SLOT`, the send-once writer a member's essentials use in theirs, see
[providers](../system-specs/modules/providers.md)), and the provider takes the
block out of the prompt at the wire while this conversation has acknowledged
it. There is no second record of what was sent: the delivery is the one place
that knows when a conversation may have lost it, and it decides at the send,
after the client is ready.

The suggest_followup paragraph, the block's last, is bound apart in
`FOLLOWUP_SLOT`, because only a turn a person sent carries it
(`user_origin_gate_admits`): a sub-agent completion, a cron notification or a
wake between two of a person's turns changes neither slot's text, so neither
that turn nor the person's next one is sent the rules again. The engine then
reads the copy a person's turn carried on the automated turns after it, so the
paragraph says itself that the card shows only on a turn a person sent. When a
conversation's first turn is an automated one, the rules go out without the
paragraph, and the first turn a person sends carries the paragraph alone, with
no marker, right before the request header. That is intended: the rest of the
block is held, and the paragraph explains itself.

| What happens | Why the next prompt carries the block again |
|---|---|
| the turn that carried it did not complete (cancelled, failed, no answer) | no acknowledgment; the delivery voids the attempt, except that a `cancelled` turn on KAS or Claude Code (`keeps_history_on_cancel`) keeps the earlier acknowledgments and, once the model had answered, acknowledges its own, and a turn that failed before any model output keeps the earlier ones on KAS, kiro-cli and Claude Code (`keeps_history_on_unanswered_failure`); every other harness voids them on any failed turn |
| a start, a reload, a new provider | the provider's `start` invalidates; a new provider has a new delivery |
| a new engine session, a fresh conversation on a warm process, a replaced client or process | the acknowledgment names another `context_incarnation` |
| `/clear`, `/compact`, a compaction Kiro Crew starts, a cancel (not on KAS or Claude Code) | invalidated before the send (`prepare_command`, `invalidate`) |
| a native clear, a compaction or an agent switch seen in a turn, one the agent or its engine started included | `RECEIPT_INVALIDATING_EVENTS`, through `EssentialDelivery.note_event` |
| the rules' text changed | another digest; the suggest_followup paragraph has its own slot, so an automated turn that leaves it out changes neither. A Dashboard card's turn carries no size paragraph, so it is sent its own copy of the rules, and the chat's next turn is sent the chat's again |
| for `[RUNTIME]`, `[PROJECT]` and a Slack thread's ids: another surface, project or thread | another digest |
| the session's re-injection mark is set | the bind is forced (below) |

In a chat with a crew member the two slots are acknowledged apart and voided
together: a failed turn, a clear, a compaction or another conversation drops
both, and a forced bind
drops only its own slot, so re-sending the member's essentials on a resume of
the same conversation does not re-send the rules, as it would not in a chat with
no member.

The `[RUNTIME]` and `[PROJECT]` lines are bound beside the rules, each in its own
slot (`RUNTIME_SLOT`, `PROJECT_SLOT`, because a slot takes out one contiguous
span), with the same forcing, so a warm follow-up on the dashboard is 416 bytes
plus the project path shorter. They are bound on every turn of a
compaction-reported harness that carries the rules, and on a turn that is not
interactive when its caller read the re-injection mark (a cron turn, a heartbeat,
a task step): the engine conversation is one, so such a turn holds the lines an
interactive turn holds. The non-interactive build of a caller that never reads
the mark (a continued sub-agent, a workflow step) binds nothing. A build that does
not bind a slot (that build, a harness outside the set, a provider that does not
say) withdraws that slot's candidate, so what the message carries goes out as built.
The block that only names a Slack thread is bound the same way, in `THREAD_SLOT`.
`[ACTIVE MODEL]` is not bound: its one harness, goose, is outside the set.

A Bot conversation's reply-first guidance (`responsive_chat.RESPONSE_GUIDANCE`)
heads the request prefix of every turn the person sends. The dashboard passes it
as `once_prefix_context`, and the builder binds it the same way in
`PREFIX_GUIDANCE_SLOT`, only when the prefix starts with it, so whatever follows
it there (a recovery reference, a `$skill` body) still goes out on its turn.

A session start, and a slim resume, name the surface in their own `[RUNTIME]`
header, which the first follow-up on that surface would only repeat. The build
binds that header in `RUNTIME_SLOT` as the follow-up line it stands for
(`EssentialDelivery.bind(stands_for=)`), forced, so the start keeps its header
and, once the start lands, a follow-up on the same surface is not sent the line.
A follow-up on another surface has another digest and goes out, and so does one
after a start that did not land, or one that named no `runtime_source`. A resume
does not adopt the earlier provider's `[RUNTIME]` receipt; its own header counts
instead. On a channel the follow-up line also brings the diff-block mandate, so the
header stands for both only when the message states the channel's diff rule itself, in
its `[CRITICAL RULES]`. A start without them (an agent with `includeCrewContext: false`,
a minimal start) stands for the line alone, so the first follow-up there is sent both.

A turn no prompt opened passes no delivery stream: the agent started it
(`stream_unsolicited`), or its engine did (`stream_observe`, a Kiro Workflows
step). Its reader, on each provider layer, hands every event to
`EssentialDelivery.note_event`, so a compaction in it voids the receipts as one in
a prompt's turn does. Some callers never read the re-injection mark (a channel
nudge, a sub-agent's completion in a channel thread), and the delivery is all that
tells them.

The per-turn binds (the rules, the suggest_followup paragraph, the `[RUNTIME]` and `[PROJECT]` lines, a Bot conversation's reply-first guidance
and a Slack thread's ids) are forced only by the session's re-injection mark, which the
builder is handed as `needs_reinjection`. It is the session's own record of a
compaction, so it finds something left to void only where the two disagree. A
start's rules and line binds are not forced, because the delivery sees a start; its
`[RUNTIME]` header bind always is (above), so a start never strips its own header. A
build that reads the mark set also drops the acknowledgment of every send-once
slot (`SEND_ONCE_SLOTS`) it does not bind (`EssentialDelivery.forget`): the
compaction may have taken a block that build leaves out, such as an automated
turn's suggest_followup paragraph or the rules of a cron turn or a task step
(neither is interactive), so the next build that carries it sends it in full.

The block goes out on every message, as it did before, wherever it cannot be
taken out safely:

- **A harness outside `ACP_BACKENDS_COMPACTION_REPORTED`**, or a provider that is
  not known. The set (kiro, kas, codex, claude: the set the sent-picture record
  uses, under the name of what it means) names the harnesses whose compaction
  sends a frame this client reads; the builder asks the turn's provider
  (`LLMProvider.reports_compaction`). opencode, goose and pi compact on their
  own with no frame this client reads; copilot, strands and deepseek have no
  capture of one.
- **Any path that does not send the built message through the provider's
  stream**, or that changes the block's text on the way.

What could still leave a conversation without the block is the limit the
essentials receipt states for itself: a notification that arrives between turns
and is read only after the next prompt was written
(`test_reply_format_once.py`: a table of every event above on both providers,
read at the wire). The marker scrub (`_neutralize_reply_format_markers`) is not
part of any of this: it runs over the assembled prefix on every message, so
nothing else can mint the header.

### Trigger-matched skills

Off by default. `skills.max_triggered` defaults to **0**, which disables per-turn
word-overlap matching entirely; discovery then runs through the skill index,
`skill_search` and the `$skillname` token. Set it positive to re-enable matching.
The mechanism, when on:

- `skills_selection.py` → `get_triggered_skills` scores each visible skill's comma-separated
  `triggers` through `trigger_match.py` → `trigger_score`. A phrase's score is the
  fraction of *its* words present in the message, and a Chinese, Japanese, Thai,
  Lao, Khmer or Burmese word is present when it occurs anywhere inside the
  message, since those scripts are written without spaces; an entry's score is
  its best phrase; a `!`-prefixed
  phrase whose words all appear is a veto evaluated after every positive, so
  phrase order cannot change the outcome. Case is ignored,
  except in a phrase prefixed with `=`: its words must appear exactly as
  written, so `=Word` fires on "Word" and not on "word".
- The bar is `MIN_TRIGGER_OVERLAP = 0.7`. `always: true` skills are excluded (already
  pinned) and a `repo_scope` mismatch suppresses mechanically. So does a skill the
  turn cannot use: `computer-use` while the session's Computer Use reading (the
  one its agent prompt's block is rendered from) is off. Matches are then
  truncated to `max_triggered`, highest score first.
- The session's skill scope then narrows the matches in `build_message`: its
  pinned scope (`skill_scope_pin.py`) when it has one, else the agent's `skill://`
  mapping from `agent_skill_globs`. That lookup names the turn's session, so a
  Bot's worker reads the mapping in its session's merged spec, as its session-start
  skill directory does. Both lookups are strict, as `skill_search`'s are, so a
  scope that cannot be resolved admits no triggered skill. A scope with no globs
  narrows nothing, and a turn with no match looks up no scope.
- The message matched is the person's own request, so a sub-agent completion the
  gateway injects into a channel or `cron:` parent passes `""` (`slack/gateway_runtime/subagent_injection.py`). The dashboard passes it as
  `skill_trigger_text`, without the context it prepends (sub-agent notices,
  background context, and on an auto-nudge cycle the `[auto-nudge cycle N]`
  header and ledger news), and passes `""` on a turn whose text the person did not
  write (a recovery or Continue continuation, the synthesis prompt, an MCP
  App's message), which then matches and selects nothing. The headless callers
  that wrap a request in Kiro Crew's own text pass the request alone: a
  task-runner step its own title and description (`task_prompt.task_trigger_text`,
  not the role text, the plan's other steps, the spec or the instructions), a
  task decomposition the spec, a workflow authoring turn the intent (through
  `WorkflowScope.prompt`, not the authoring instructions or the reference
  workflows), and a heartbeat task its text without the `HEARTBEAT_KEEP`
  reminder. Other callers match the turn text.
  A Slack-thread auto-nudge, and a Discord or Webex DM one, read the loop's
  message instead of the `[auto-nudge cycle N]` text (and ledger snapshot) they
  deliver: `_fire_slack_inner_nudge` passes it to `build_message`, and
  `_fire_dm_nudge` hands it to the dispatcher's `handle_message` as
  `skill_trigger_text`, which the channel pipeline (`ChannelTurns.answer`,
  `ChannelTurn.skill_trigger_text`) passes to the build.
  A single-agent cron turn reads the job's prompt; the results its owner
  acknowledged travel ahead of the request as `request_prefix_context`, which no
  trigger reads (`slack/gateway_runtime/cron_turn.py`).
- `skill_runtime/delivery.py` → `split_triggered` decides delivery. **A matched
  skill's full body lands in the prompt as `[Skill: name]` the first time it
  matches in a provider session**; a later match of the same unconfined skill in
  that same session demotes to the one-line pointer in `[Relevant skills for this
  message]` instead, because the provider replays the body from native history
  (see "Per-session body dedup" below). The session is the build's
  `session_key`, or `skill_bodies_session` for a caller that builds without one
  on a real session: the heartbeat names its `_hb` session there, so a skill two
  tasks of one cycle match reaches it once. An unconfined skill opts out entirely
  with `inject_on_trigger: false` and contributes only that pointer line from
  `skill_runtime/delivery.py` → `trigger_hint`. A confined project skill always
  takes the body path on every match (never demoted), because handing out a live
  path would bypass the descriptor-pinned reader.
- The matcher emits one SEL audit row recording the matched set, the
  frontmatter-level body/pointer split, and any negative-trigger deny. When the
  per-session dedup demotes a body the matcher counted as delivered, a second
  `skill_delivery` row is emitted after dedup naming what the prompt *actually*
  carries (bodies vs pointers vs demoted), so an auditor is never told a demoted
  body reached the prompt. That correction row fires only on a turn where a
  demotion diverged from the matcher's claim; a no-demotion turn keeps its one
  row.
- The Jev decision point (`decisions/points/skills_select.py` →
  `selected_skills`, wired through the `select` callable) may **replace** the
  matched set for a sampled session; `None` keeps the match, `[]` empties it. See
  [Jev Skill Selection](../../src/kiro_crew/docs/decisions.md).

#### Per-session body dedup

`ContextBuilder._dedup_triggered_bodies` (`context_assembly/delivery_records.py`) keeps, per provider
session, a digest-keyed record of which skill bodies the prompt carried. Both the
session key and each skill key are stored as fixed-size digests, and both levels
are LRU-bounded: `_SENT_SKILL_BODY_SESSIONS` (512) sessions and
`_SENT_SKILL_BODY_ENTRIES` (64) skills per session. An eviction re-sends that body
on its next match, never drops the skill.

- **Reset.** The record for a session is dropped on a new session, on the first
  turn after a compaction that armed `needs_reinjection` (Kiro Crew's own, or a
  backend compaction the turn's stream reported: the dashboard runner arms it as the
  status arrives, and every other turn loop that consumes the flag passes
  `compacted=True` to `rearm_reinjection` as its turn settles), and when
  the agent on that key changes. The reset runs whether or not a skill matches that turn.
- **Commit or roll back.** The record is written at build time, and each build
  keeps an undo entry for what it wrote. A turn that lands calls
  `commit_skill_bodies`; a turn that does not land calls `rollback_skill_bodies`,
  so the next turn re-sends the body. Every turn loop settles the record in its
  `finally`, beside `rearm_reinjection`; `drive_turn` derives the choice from
  the driver's landed result. `test/test_skill_body_dedup.py` pins both outcomes.
- **Confined skills are exempt.** A confined project skill takes the body path on
  every match.
- **Known soft failure.** A turn path that never consumes the flag, such as the Slack thread's
  auto-nudge turn (`gateway._fire_slack_nudge`), does not arm it either. When the
  backend compacts under such a turn the record still names bodies the rebuilt
  window does not hold, so the next match of a recorded skill gets its pointer line
  rather than its body. The agent still learns the skill applies and can read it.

### What comes back after compaction

kiro-cli compacts its own window and drops the session-start blocks with it.
`SessionManager.mark_needs_reinjection` arms a one-shot flag on confirmed
compaction, the Claude branch arms it when its compaction times out
after taking the turn semaphore, and a threshold `/compact` that fails
with no status reported arms it on a session that failure keeps (the
harness-managed (KAS) branch, or a kiro-cli restart whose successor cannot
start)
([session](../system-specs/modules/session.md), "Context compaction"); the
next turn reads it through `consume_reinjection` (owned by
`messaging/turn_bracket.py`, re-exported from `messaging/dispatch.py`) and passes
`needs_reinjection=True`. Every turn loop that can compact (calls
`check_context_usage` or `compact_if_needed`) must consume the flag, forward it and
`rearm_reinjection` it when the turn does not land or its stream reported a
completed backend compaction, or delegate to `drive_turn` or
answer through `messaging.dispatch.ChannelTurns`; `test/test_reinjection_gate.py`
pins that per module. The flag is also kept in the session map
(`session_map.COMPACTED_FLAG`) until a turn lands, so a restart or resume before
then does not lose it: that resume's slim prompt carries the list below too, and
a fresh start drops the copy. "Lands" is the same verdict that keeps the flag
clear: `rearm_reinjection` settles the copy for a turn that consumed the flag,
landed and saw no backend compaction, so the copies never disagree. `build_message` then
re-adds, once:

1. the memory activity index and, for an agent that mounts tools, the `[Memory tools]` line;
2. `[REINJECTED AFTER COMPACTION — skills index for discovery]` — the same loader
   call and the same agent gate as session start, via `_skills_injection_plan`;
3. `[REINJECTED AFTER COMPACTION — response preferences]`, re-read from current
   config so a level changed mid-session lands;
4. the member section, re-read from disk — so the member gets its *current*
   briefing and permanent rules back, not the pre-compaction copy. Ahead of it, in a
   member's DM chat, row 5's block: the delegation rule of the agent prompt points
   at it, so without it a Bot has the rule to hand work to a worker and no way to;
5. `[AGENT SYSTEM PROMPT]` — the managed spec prompt is a stub pointing at this
   block, so a compaction that drops it leaves the session with no contract.
   Two harnesses keep the prompt they were handed through a compaction
   (`SessionCapabilities.keeps_agent_prompt_on_compaction`): Claude Code keeps the
   session's system prompt, and KAS keeps its first message, which carries the
   agent's prompt. There the block is left out when the native
   `template://<agent>#prompt` record holds the prompt (both sides
   whitespace-trimmed); when the record is a prefix ending at a line break, only
   the text after it is restored. A restored Claude conversation must also have been
   shown the prompt, by its history or by a message that landed since. A session head
   that holds this exact text leaves it out too. The whole block comes back in every
   case with no such record: a resume of a named agent on KAS (a load writes none), an
   engine too old to apply the prompt, the managed stub (a Bot's conductor and worker
   run on it), a prompt edited since the session started, and every other harness.
   The stub (`agent_parts/spec_build.py` → `_NATIVE_PROMPT_STUB`) is also the system-role text
   that tells the model the block is gateway-written, arrives inside the first
   user turn and again here, and is not a prompt injection — without it, the
   harness's own rule against identity claims in non-system content applies to
   the block too (`agent-spec-fields.md` → Prompt).
   This one is the *session-start* copy: `{{MAX_SUBAGENTS}}` carries the reading
   `_session_cap_figure` took when the session started, because the cap in force
   is derived from live host conditions and a second reading would hand the
   session a contract it never agreed to, differing in a number it never chose.
   `{{COMPUTER_USE_BLOCK}}` is held the same way (`_session_computer_use_gate`),
   except that a resume re-takes the reading, because it starts a new backend
   from the current spec: empty when that backend has `kirocrew-computer` in its
   spec, the short pointer to Settings when it does not. The usage text of that
   server, and of `kirocrew-cron`, `kirocrew-guide` and `kirocrew-dashboard`, is
   not in this block at all: it is each server's MCP `instructions`, which the
   harness keeps in its own system prompt, so a compaction does not drop it and
   nothing here has to restore it ([mcp](mcp.md), "Server instructions travel with
   the server").
   The Browser section between `{{BROWSER_BEGIN}}` and `{{BROWSER_END}}` is held
   like the cap figure, read at session start only: the full section while
   browsing is set up on the host (or that cannot be read), a short pointer while
   it is not. The full section holds the decision, gate and takeover rules and an
   op index; each op's mechanics are the `browser` tool's own description
   ([browser](../system-specs/modules/browser.md)).
   Three kinds of span follow who reads the session
   (`sections.no_person_reads`): the session key, which never changes within a
   session, and whether a dashboard tab shows it. This copy and the session-start
   copy therefore agree on them. No person reads a sub-agent's or a workflow run's
   own session (§3), unless a tab shows its key: the result tab of a workflow that
   session started runs a person's turns on the key, so a contract rendered there
   keeps every span and gets a chat's `[AWS ACCESS]` note, the same reading the
   widget block takes. A tab that resumes the sub-agent's conversation goes on with
   the contract that conversation started with, until a compaction or a new start
   renders it again.
   Everywhere else both the `{{SLACK_BEGIN}}` span, the line saying the session
   sees every thread reply, and each `{{PERSON_CHAT_BEGIN}}` span go for such a
   session, and the `{{AGENT_READER_BEGIN}}` span stays in their place. Every other
   session keeps the Slack span: Slack's Resume can bind any listed session to a
   thread after it starts, a task run's or the CLI's included, a dashboard chat is
   fed by linked and Channel Conductor threads, and a reply under a cron's own post
   runs in its session
   ([slack-gateway](../system-specs/modules/slack-gateway.md)). The rule after
   it, that thread messages from other people are untrusted data, reaches every
   session. A marker without its partner is dropped and its text kept.
6. `[REINJECTED AFTER COMPACTION — pinned memory]` — what this session must
   not forget ([memory-skills-hooks](../system-specs/modules/memory-skills-hooks.md),
   "Pinned memory"), via `context_assembly/turn.py` → `lessons_parts`, ahead of
   the owner preferences and the learned-corrections block, under that block's
   gates. A full session start that is not a slim resume or a minimal turn sends it
   too (`turn.pinned_memory_part`), so a context rebuild under the same key keeps it. Every entry, whole, in the order the agent added them; past 6,000
   characters it carries one line asking the agent to prune. It is not part of the
   rule budget: the learned-corrections block is the one session start sent, and
   only its protected room shrinks by this block's size. A slim resume on a provider
   that does not report compaction re-sends it
   the same way, and a dashboard turn on a steer-capable backend gets it steered
   right after a mid-turn compaction (`session_events._on_compaction_status`).
7. `[REINJECTED AFTER COMPACTION — session ledger]` — the session's open
   [`[session ledger]` snapshot](#the-session-ledger-snapshot), via
   `context_assembly/turn.py` → `ledger_reinjection_part`; withheld on minimal and
   read-blocked turns.
8. `[REINJECTED AFTER COMPACTION — owner preferences]` — the session-start
   stable-profile block, via `context_assembly/store_admission.py` →
   `compaction_preferences_block`: the same `MemoryStore.get_context(include_activity=False)`
   read as session start, so the whole `preferences.md` (cut only at the model-safe
   ceiling) and the `pref.*` rows under `_PREFS_STARTUP_CAP`, ranked against the
   user's text for that turn (on a turn that matches no skill, such as a runner
   continuation, the last request a person sent in the session on a dashboard slot
   or from a Slack door, and for an `@prompt` turn the prompt body session start
   ranks; a wake or a trusted bot's Slack post keeps nothing:
   `store_admission.lesson_query`),
   with the same omission line. Same store and gates as
   session start: nothing on a read-blocked turn, when the `memory` group or
   `memory.inject_memory` withholds it, on a provider route that replaces Crew's
   memory, or for a private member (its own preferences ride its essentials).
   A slim resume on a provider that does not report compaction re-sends it too, beside
   the lessons; one that reports compaction holds it in its history until a compaction.
   `[REINJECTED AFTER COMPACTION — learned corrections]` — the session-start
   `[Learned corrections …]` / `[Learned experience …]` blocks, via
   `context_assembly/store_admission.py` → `compaction_lessons_block`: the same
   store choice (`_lessons_renderer`), startup budgets and gates as session start
   (`lessons` group and `memory.inject_lessons`, nothing on a read-blocked turn,
   nothing for a private member whose own store is not prepared), ranked against
   the same text as the preferences block. With per-message lessons on (the
   `[Learned corrections — relevant to this message …]` row above), the
   shown-lesson record restarts from this block, so that block does not repeat it.
9. `[REINJECTED AFTER COMPACTION — steering resources]` — row 12's text, Claude
   Code and Codex backends only, through the same `steering_resources_part` gate as
   session start, payload scrubbed of structural markers. kiro-cli loads the agent's
   `resources` natively and keeps them across its own compaction, so the kiro and
   KAS paths get nothing here.
10. `[REINJECTED AFTER COMPACTION — goal-conductor]` — one line telling a
   conductor to re-read the `goal-conductor` skill, whose body the compaction
   dropped, via `context_assembly/turn.py` → `conductor_reread_part`: a chat on
   `kirocrew-conductor` (or a deprecated alias of it; the pipeline, security and
   team-lead conductors run their own skills), and a crewmate's DM thread under the
   gate session start appends `conductor.patrol` with (dispatch tools held, ledger
   tools on the binding). Workers, plain chats and minimal turns get nothing.
11. `[CRITICAL RULES]` — the reply contract (the `[OPTIONS:]` contract paragraph,
    the stray-output rule and one option-label paragraph, diff blocks, path and
    link rules, the ask policy) in the session's own variant
    (`_critical_rules_for`), after the agent contract. The agent contract restored
    just before it (on Claude Code also the part the envelope still holds), or a KAS
    record of it, that holds `ASK_CORE` gives the
    `*_ASK_HELD` twin, which points at the policy instead of repeating it. Same
    opt-out as session start (`includeCrewContext: false` gets none), and left out
    where the session head holds that exact text (`session_head.holds`): the KAS
    agent prompt that carries it outlives the compaction. `[TOOL NAMES]` follows it
    under the same test, except on a slim resume, whose header has sent that block. A
    slim resume that re-injects sends the rules here only, not a second time in its
    resume block. A slim resume that does not re-inject re-anchors the full variant in its resume
    block: it has no record of the agent's prompt (a KAS load writes none). Beside
    an agent prompt it re-sends that holds `ASK_CORE`, a named agent's on Claude
    Code, it re-anchors the twin.
11. `[CONTEXT SCOPE]` — row 8's notice, from the caller's own groups, so a
    sub-agent run or a session opened with `session_create` is still told what its
    parent withheld. Nothing when nothing was withheld.
12. `[UI LANGUAGE]`, `[USER PROFILE]`, `[WORKSPACE IDENTITY]` and `[DOCUMENTATION]` —
    rows 7 and 9 to 11, through the functions session start calls. No later turn
    names them, so without this a long chat writes its tool-call purposes in the
    language the user typed, and no longer knows who it talks to, its workspace path
    or where the docs are.

If that turn does not land (cancelled, stalled, refused, errored, no completion),
`rearm_reinjection` puts the flag back, so the context is never lost to a failed
turn. A dashboard turn cancelled after the model answered, on a harness that keeps
a cancelled turn (`keeps_history_on_cancel`: KAS, Claude Code), is landed for this
verdict (`prompt_assembly._copy_landed`): its copy is in the conversation. That
cancel is what a Bot's responsive steer sends once its grace runs out
(`responsive_chat.STEER_GRACE_SECONDS`); before, it re-armed the flag, and the
steer's own turn re-sent the whole post-compaction set into a conversation that
held it (133,473 characters on 2026-12-14 18:58:51). A turn the backend cut at its token or step cap (`max_tokens`,
`max_turn_requests`) did land: the backend keeps it, so the channel, cron and
heartbeat loops pass `reinjection_landed` (or `driver_reinjection_landed`) to the
re-arm, and no second copy goes out. The dashboard re-arms on the same verdict
(`prompt_assembly._copy_landed`): a turn it counts as landed (`_turn_lands`) keeps
the copy owed unless its completion arrived with a kept stop; an empty-response
give-up counts against it only when it left the prompt unanswered (no tool, thought
or shown text), and a turn whose next session will not hold its prompt (a discarded
conversation, a reset before a real `end_turn`) keeps it owed. The
task runner keeps its success verdict: a capped turn ends its step as failed,
with no further attempt on that session. That verdict is the
re-arm's only; `stop_reason_landed` still gates `note_turn_landed` and the other
settles. A minimal-context turn
gets back only the date line, the UI language, the agent contract and the
reply-style preferences; the critical rules, the scope notice, rows 9 to 11, memory
index, skills index, lessons, steering resources, folder steering, member section,
operating mode and session ledger stay withheld
(`post_compaction_parts(minimal_context=True)`).

### The `[session ledger]` snapshot

`session_ledger.py` → `render_snapshot` renders a
compact block (`goal`, `phase`, `next`, the last three `tried`, artifacts, bounded
by `_SNAPSHOT_MAX_CHARS`) and `dashboard/handlers/autonudge.py` prepends it to a
**monitor /
auto-nudge cycle message**, so each cycle starts from durable state rather than
transcript memory. `build_message` adds the same block once on the first turn
after a compaction (item 6 above), scrubbed of structural markers, unless that
turn's text already carries it. It is empty when the session has no ledger or its phase is
terminal. See [Session Ledger](../../src/kiro_crew/docs/session-ledger.md), [Monitor Loops](../../src/kiro_crew/docs/monitor-loops.md).

## 3. Sub-agent sessions (`spawn_run`)

A sub-agent's prompt is built by the **same** `build_message`, from
`subagent_manager/run_turn.py` (`_run_inner_impl`), with three differences.

**The task text.** A spawn naming no agent gets `_SYSTEM_PREFIX` ("You are a
focused sub-agent…") prepended; an explicit `agent=` does not, so the named
agent's own contract is not overridden. A run resumed after an unexpected
cancellation also carries `_CANCEL_RESUME_PREFIX`. A continued run
(`spawn_continue`, a restart resume), named agent or not, opens with
`_NEXT_TASK_NOTE`: a finished task's limits on its reply were for that reply
only. Without it a child refused to report what the task before had told it to
leave out. The unnamed-agent reading also reaches
`build_message` as `spawns_forbidden`, and Kiro Crew's own contract then leaves
out its sub-agent span (`sections.subagent_section`): every tool the span
teaches starts agents or manages the runs they make, and the prefix lets the
child start one only when its task says to. Such a task reaches the tool by the
tool's own description. A fork (a custom agent whose spec carries the managed
contract) leaves it out too: KAS sends that spec the stub and renders nothing
live, and an unnamed child runs on its parent's template. `post_compaction_parts`
takes the same reading, so a restored block matches the session start's. A
custom agent's own prompt keeps its span: KAS renders that prompt into the
agent's wire definition without this reading, and a block that did not match it
would be sent as well. The skill index follows the span: where the span goes, so
do the rows of the packaged skills whose procedure starts agents or sessions
(§4, Listing gates).

**Switchable context groups.** `spawn_run` exposes three booleans, all defaulting
to true, declared once in `mcp_tools/spawn_parts/schemas.py` → `_context_group_props` so the two
spawn tools cannot drift:

| Flag | Drops | Advertised rule |
|---|---|---|
| `include_memory` | preferences, activity index, semantic, provenance — and, for a V2 member, its manual anchors (§5); no child gets the member's briefing, with or without this flag | false when the task is fully specified by the text you wrote |
| `include_lessons` | learned corrections, user profile | false only when the child purely reads and reports |
| `include_project` | `[PROJECT]`, `[DOCUMENTATION]`, steering | false when the work is outside the active project tree |

`subagent_parts/run_record.py` → `_context_groups_of` turns them into the `context_groups` set that
both `build_message` and the `state.json` record read, so a retried or continued
run sees the scope its caller asked for. Anything withheld is named to the child
in `[CONTEXT SCOPE]` — an unexplained gap makes a sub-agent invent user
preferences, and naming it converts that into an honest "not provided".

The same two groups can be dropped for one agent, on any surface. An agent spec
that sets `includeCrossSessionContext: false` loses the `memory` and `lessons`
groups in every build: `context_assembly/inclusion.py` → `_spec_scoped_groups`
subtracts them from the caller's set in `build_session_context` and in
`build_message`, ahead of the operator's `memory.inject_memory` /
`memory.inject_lessons` intersection, so every row above conditioned on one of
those groups is left out, and so is the re-injection after a compaction. The key
is read on every build from the spec the agent's prompt is read from (the
project's spec ahead of a global one, or a pinned session's file), by
`_agent_includes_cross_session_context`. It only removes groups, it is silent
like the operator's toggles (no `[CONTEXT SCOPE]`, which names a parent's
choice), and a key that is present but not exactly `true`, or a spec lookup that
is refused, withholds. The same function drops the two groups in a conversation that
others read, a group's or a channel guest's (`is_shared_session_key`), on every turn
whoever starts it, and there the memory tools leave the same material out
([messaging](../system-specs/modules/messaging.md), "Its memory tools"). So a group on a Bot gets the Bot's identity and rules, never its
saved preferences and projects.

A session opened with `session_create` can leave out the same two groups, one at
a time: `include_memory: false` and `include_lessons: false`, the names
`spawn_run` uses. The create route keeps the groups left out on the slot
(`slot.context_withheld`, `session_context_scope`), and every chat turn of that
session passes the groups it keeps to `build_message` as `context_groups`
(`chat_turn/prompt_assembly.py`), so the session start, each follow-up message, the
turn after a compaction and the first turn after a restart all leave them out, and
`[CONTEXT SCOPE]` names them to the session. A slot that withholds nothing passes no
`context_groups`, so its message is built as before. Withheld memory also reaches
the allocation as `include_memory=False`, which on the claude backend keeps Claude
Code's own auto-memory out, as for a sub-agent run. The project group is not
offered. It is a choice about cost, not a fence: the metadata line is a file the
session can write, and `memory_recall` still answers.

These switches only remove, so a block is sent only when none of them removed
it:

| Switch | Set by | Applies to |
|---|---|---|
| `memory.inject_memory` / `memory.inject_lessons` | the operator, in config | the whole install |
| `includeCrossSessionContext: false` | the agent's author, in the spec | every session of that agent, memory and lessons together |
| `is_shared_session_key` | Kiro Crew, from the session's key | every conversation that others read, memory and lessons together |
| `include_memory` / `include_lessons` | the caller of `session_create` or `spawn_run` | that one session or run, each group on its own |

**What a sub-agent does not get.** No channel history, Slack thread context, board
tags, folder breadcrumb, dashboard tool nudges, or the parent's reply-style
preferences — and not the parent's conversation, so the brief must be
self-contained. Its `[AGENT SYSTEM PROMPT]` leaves out the person-chat spans:

- the diff rule. The parent receives the head of the child's text
  (`agent.completion_keep`), so diffs ahead of the report push the report out.
  `[CRITICAL RULES]` has the child name each changed file instead, and they carry
  the fence rule that stands beside the diff rule. A build with no
  `[CRITICAL RULES]`, a minimal cron run, keeps the contract's own copy of both;
- the image-thumbnail line and the `[OPTIONS: …]` paragraph (`[CRITICAL RULES]`
  forbids the marker there);
- the `find_ui`, `propose_change` and `propose_hook` lines, the agent-config and
  sandbox-config bullets and the monitoring paragraph. `guide_start` and the card
  tools refuse a sub-agent (`mcp_guide._off_dashboard`), and no monitor loop can be
  armed on its key. `find_ui` and `search_docs` still answer it where the guide
  server is mounted, and that server's instructions carry the look-it-up-first
  rule. KAS mounts no `kirocrew-guide` for a child (`SUBAGENT_REFUSED_SERVERS`),
  because the two read-only tools are not worth its memory per run;
- `set_project` and `reset_conversation` (`directive_origin` refuses them);
- the AWS access bullet: the child's first message carries its own AWS line instead
  (`aws_access.subagent_line`), which names the same `aws_access` route.

In their place it gets the `{{AGENT_READER_BEGIN}}` span, two bullets no other
session renders. A missing MCP server, setting or hook is named in the result, Kiro
Crew's own config files are never hand-edited, and a read-only error on them is the
sandbox. Waiting is `wait` inside the turn; a run whose session states background
jobs on watches an outside system with a job started with `start_in_background: true`
that loops its check, which the run waits for
(`sections.JOBS_RUN_AGENT_READER_WAIT_SENTENCE`). The destructive-AWS ban, every
untrusted-data rule and the turn-end contract stay. It does inherit a
member parent's captured member id and memory store, so a crew's silo survives
delegation.

**A workflow step reads the same.** The run's script reads the text of a
`ctx.agent()` step, and of the turn that writes the script, so both get the
sub-agent's reading of the contract, `[CRITICAL RULES]`, `[RUNTIME]` and
`[AWS ACCESS]`, and no `[RESPONSE PREFERENCES]` (`sections.AGENT_READ_SOURCES`). The
guide, card and monitor tools refuse a step's session too, and a person-only
directive it calls is refused out loud
([workflows](../system-specs/modules/workflows.md)). A run's result is also shown to
the person who started it, so a step gets one line of its own for the reply language
(`sections.workflow_language_line`).

A **fresh** run also gets no slim resume: it is a new session with no transcript to
restore. A **continued** run (`spawn_continue`, or `keep=True` resumed later) is the
opposite — `run_turn.py` passes `resumed=True` into `build_message`, so it takes the
slim-resume path of §2 and gets the refreshed header over its restored history
rather than the full session-start build. A continuation that did not actually
resume fails closed rather than running without its prior context.

### Shared session vs dedicated process

`subagent_manager/run_start.py` → `_should_use_session_sharing_impl`: sharing needs
`agent.session_sharing` true (default **true**), a live parent session on a backend
in `ACP_BACKENDS_SESSION_SHARING` (kiro-cli or codex), and no per-run `model`,
`allowed_tools`, `bare` or `backend`. `keep=True`, a continuation, a
per-run model or effort override, or a member launch force the dedicated path.

| | Shared runtime | Dedicated process |
|---|---|---|
| Process | the parent's runtime (kiro-cli or codex) | its own process |
| Start cost | ~200ms | ~3–5s |
| Context assembly | identical `build_message` call | identical |
| `$KIROCREW_SCRATCH` | **the parent's** | **the parent's** (mounted as a second window) |

`agent_scratch.py` → `allocate_scratch` gives each spawned agent **process**
`<data home>/scratch/<token8>/`, and `scratch_env` points
`TMPDIR`/`TMP`/`TEMP` at it — per process, not per session
(`acp/client.py` for a dedicated client, `acp/runtime.py` for a runtime). It also
pins kiro-cli's chat log there, but only where `cap_kiro_cli_logs` can bound it
(`_CAN_CAP_LOGS`); on Windows the key is omitted and kiro-cli keeps its default
location, since a pinned log nothing rotates is worse than the CLI's own unlink.

`$KIROCREW_SCRATCH` itself follows the **session tree**, not the process. A
shared-session child runs in the parent's process and sees the parent's directory
for free; a dedicated-process child and a companion runtime are spawned with the
parent's `work_scratch_dir` as `shared_scratch`, which the spawner mounts as a
second private window into the masked scratch root and names as the child's
`KIROCREW_SCRATCH` (`scratch_env(own, shared=…)`). So a brief staged under
`$KIROCREW_SCRATCH` is readable by every child, however it was placed, and a
`_bg` runtime recycled for age or RSS hands the sessions it takes over the same
directory (its replacement inherits and adopts it). With the runtime fabric on, a chat
on a shared Kiro engine works in a folder of its own inside that directory, and its
children with it (`session_scratch_fabric`). Reclamation is keyed on
process liveness rather than on file age — a directory is removed only once every
process group recorded in its `.owner` marker is dead **and** the whole tree has
been idle past a grace window, and an ownerless directory is never deleted in place: after a
week with no write in the default root, one with an allocator's name is moved into the sweep's
quarantine. Any other ownerless one stays where it is, and `kirocrew doctor` counts them, with
their size and oldest last write (`doctor_checks/scratch.py`). On macOS the Seatbelt
deny over the masked root re-opens `file-read-metadata` on the literal
directories above each window (`sandbox_plan.window_ancestors`) and nothing else:
`realpath` of a window `lstat`s every component, so without it a harness that
canonicalizes its `$TMPDIR` — the Copilot CLI's `session/new` — fails on its own
directory. Siblings stay unlistable and unreadable. One consequence reaches
git: a worktree of a shared clone placed in one session's scratch reads as
`prunable` to every other session's git, so one `git worktree prune` there
deletes its metadata. The prompt's clone recipe therefore forbids that prune in
a shared clone and tells the agent to remove only worktrees it created. The
seams and the
ownership rule: [subagent](../system-specs/modules/subagent.md#one-kirocrew_scratch-per-session-tree).

## 4. Default agent vs other agents

One function decides, for both session start and post-compaction re-injection:
`context.py` → `_skills_injection_plan`. It returns `(inject?, globs)` from two
facts — whether the agent's JSON maps skills, and whether the agent is a default
agent or the `kirocrew-worker` derived from one (`WHOLE_CATALOG_TEMPLATES`, built
from `KIROCREW_DEFAULT_AGENT_NAMES` plus `kirocrew-worker`, so it names `kirocrew`
and the Bot's conductor and worker too). A crew's private copy of one of these
templates counts as it (`is_whole_catalog_template`): the dashboard names the copy
after the crew, so only the copy's lineage in `agent_model_state.json` says it is
the default agent. Every scope reader asks that predicate; only the strict read of a
template with no file asks the set by name. The harness matters for one row of the table: an
unmapped custom agent on kiro-cli gets the skill trees kiro-cli lets it inherit,
and nothing on any other harness (`src/kiro_crew/docs/agent-spec-fields.md` has
the per-harness table). `is_cc` is accepted and ignored (steering, below, is the
one block the backend does gate). `skill_search` (`session_skill_globs`) and KAS's
skill rule (`kas_skill_scope`) read the same set, so an unmapped template in it
searches the whole catalog its startup directory lists. A Bot's conductor and
worker read their mapping from the Bot folder
(`mate_worker.mate_service_scope_spec`) rather than the roster; on kiro-cli an
unmapped one there takes the inherited trees, and on every other harness it takes
the `kirocrew` rows of the table.

| Agent | `skill://` mapping | Skills it sees | Why |
|---|---|---|---|
| `kirocrew`, `kirocrew-worker`, Bot conductor and worker | none | the whole catalog (bounded discovery) | the default path |
| `kirocrew`, `kirocrew-worker`, Bot conductor and worker | mapped | only the mapped set, on **either** backend | bounded directory and scoped activation |
| custom | none | **nothing**, or on kiro-cli the inherited trees | the agent is expected to bring its own |
| custom | mapped | only the mapped set, on **either** backend | bounded directory and scoped activation |

The plan hands `agent_skill_globs` the session's key, so a Bot's worker
is scoped by its merged kit, the worker base plus its Bot's additions
(`mate_worker.mate_service_scope_spec`), in its context as in `skill_search`.

The mapping is read by `agent_discovery_parts/skill_scope.py` → `agent_skill_globs`, which pulls the
`skill://` entries out of the spec's `resources` (`skill_resource_uris`) and
expands each into an fnmatch glob over real paths (`expand_skill_uri`:
`skill://~/…` against the home dir, `skill:///abs/…` verbatim, a relative URI
against the `project_dir` the caller supplies — the session's project on this path
— falling back to the project root inferred from the spec's location only when no
project is supplied). `file://` steering entries are deliberately excluded, and an
`only=` list matching nothing yields **no** skills rather than the full catalog.

A mapping defines availability on both backends. Crew supplies a bounded directory
and an agent-scoped `skill_search` pointer; ordinary bodies load only when selected.
`skill_search(action="list", offset=...)` pages through the complete resolved set,
including skills absent from the startup directory. `action="read", key="full/key"`
loads that exact key. Qualified `$namespace/name` references match complete keys;
an unqualified leaf is accepted only when unique within the available set.

Native Kiro loads skill names/descriptions at startup and bodies on demand.
It does **not** eagerly load every `skill://` body, but its metadata directory is
unbounded. Crew's native launch view therefore removes `skill://` entries while
retaining the authored mapping for Crew discovery. Managed transport aliases
preserve the original agent identity in Crew. The workspace CLI overlay disables
inherited native resources; inherited steering and AGENTS.md are carried as explicit
file resources unless inheritance was already disabled. Authored specs stay intact.
This applies to native CLI launch paths; it does not redefine ACP, which is the
transport protocol. MCP Tool Search discovers tool schemas, not skill bodies.

### What "lazy skill loading" means here

1. **Bounded discovery, always.** Default and mapped agents receive a directory
   inside the skills section allowance, with list/search/read instructions for
   the omitted tail. Ordinary trusted project skills also activate on demand,
   through the descriptor-confined reader rather than a mutable checkout path.
2. **`skills.lazy_load`** (default true) selects the ranked `## Available Skills`
   index. Each row shows the skill's key, the value `skill_search` reads, and its
   file path, or a `skill_search` call for a trusted project's skill. A package's
   skill an agent maps shows its name instead of its key.
   False selects the shorter search pointer and up to eight names. Both
   order rows the same way (the user's own skills take up to six of the first
   eight places, the highest-ranked remaining skills fill the rest) and use the
   same allowance; mapping never expands it.
3. **Required instructions.** The operator's `always: true` bodies share an
   explicit 99,000-byte startup capacity, including rendered headings and framing.
   An unavailable or over-capacity required body fails context construction with an
   actionable error; required instructions are never silently truncated or deferred.
   A trusted project's `always: true` bodies have their own project skill budget
   instead, so a checked-out repository cannot fail the session: one that does not
   fit or cannot be read is left out with a warning, and an in-prompt notice names
   it with its `skill_search` read pointer (within a bound; the rest are counted).
4. **Activation.** Search considers metadata and body terms together, ranking
   overall query coverage before rarity and metadata preference. Incremental body
   indexing has a short work budget; incomplete results say so and can be retried.
   Paginated listing and exact reads remain available during indexing. Trigger-time
   loading (§2), when enabled, is also constrained by an explicit mapping.
5. **Listing gates (whole catalog only).** An unmapped agent's index leaves out a
   few packaged skills: one whose row says nothing a reader can use
   (`delivery._ROWLESS_SKILLS`), one that needs macOS on another host
   (`_MACOS_SKILLS`), and one the session's own contract names in an
   off-block: Computer Use off names `computer-use`, Browser off names
   `web-browse`, which names `browser-auth`. A sub-agent whose contract carries no
   sub-agent span (§3) also gets no row for the packaged skills whose procedure
   starts agents or sessions (`agent_spec._AGENT_STARTING_SKILLS`: `best-of-n`,
   `goal-conductor`, `llm-council`, `pipeline-conductor`, `security-conductor`,
   `team-lead`). A skill the user wrote or edited in one of those folders keeps its
   row. Search, list, read, `$key` and triggers reach a gated skill as before, and
   it counts in the index totals. A mapped agent lists its whole mapping.

### Consequence for `kirocrew-worker`

`agent_materialization/worker_agent.py` → `_write_worker_spec` derives the worker spec as
`default + @kirocrew-work − cron scheduling − unassigned opt-in servers`. The
mirrored keys are `_WORKER_MIRRORED_SHAPES`: `tools`, `allowedTools`,
`excludedTools`, `mcpServers`, `model`. `resources` is not among them:
`_mirror_worker_skill_resources` appends the default's `skill://` entries to the
template's `file://` steering glob, so the worker maps exactly what the default maps.

`WHOLE_CATALOG_TEMPLATES` therefore puts the worker on the `kirocrew` rows of the
table: with no mapping it sees the whole catalog its dispatcher sees, and with the
default's mapping it sees that set, in its skill directory and in `skill_search`
alike. Trigger matching is gated on `not is_custom` in `build_message`, which
reads `is_kirocrew_default_agent`, so per-message matching stays with the default
agents and the worker is not one of them, unless its conductor chose a list.

`session_create(skills=[...])` (and `work_dispatch`, which passes it on) gives a
worker that list: per-message matching then runs for `kirocrew-worker` or a Bot's
own worker over the listed keys only, before the `skills.max_triggered` cap, so at
the shipped cap of 0 nothing triggers. `worker_trigger_skills.listed_for` takes a
list only for those two templates, so a conductor never matches. The list narrows
nothing else: `skill_search`, `$key`, file reads and the skill directory keep the
worker's whole scope. The create route checks each key against the scope the
child will have (`child_skill_globs`) and refuses an unknown one by name
(`unknown_skills`). The list rides the transcript's metadata line
(`trigger_skills`), so a restart keeps it. That line is a file the worker can
write, so every turn first cuts the list to the session's own scope
(`worker_trigger_skills.in_session_scope`, the reader `skill_search` uses). With no
list, a seed that wants a procedure followed names it. Memory, lessons, critical
rules and hooks are unaffected: those are injected for every agent.

The generated agents whose own prompt names a skill carry a `skill://` entry for
exactly the skills their prompt tells them to read: each conductor, the team lead,
the dashboard author and the dashboard manager
(`agent_materialization/skill_resources.py`), which is row 4 of the table. The
worker's prompt names none, so it maps nothing beyond the default's own entries.

## 5. Crew mode (Crew page)

A **crew member** is an entry in `config.json` under `agents.<name>` binding a
kiro-cli template (`kiro_agent`), a workspace, a memory store, a model and
free-text `triggers`; `config/loader_agents.py` → `resolve_agent_bindings` turns the name
into `ResolvedBindings`, and the member's own space lives in `members.py` and its `members_parts/` owners.

### The member's DM session

`context_assembly/member.py` → `build_member_section` (reached through
`ContextBuilder._build_member_section`) assembles four layers, in fixed precedence
order — earlier outranks later, with one stated exception:

| Layer | Owner | Source | Writable by |
|--:|---|---|---|
| 1 `[MEMBER IDENTITY]` | product, derived | the crew's key (its short name), `display_name`, `description` + `triggers` in `config.json`. The head names both names: the display name is what the user sees and what a rename changes, the short name is a system identifier that stays | dashboard |
| 2 `[HOW YOU WORK]` | product | `_MEMBER_HOW_YOU_WORK`, identical for every member except item 6 (below) | nobody |
| 3 `[PERMANENT RULES]` | the user | `<data home>/member-records/member-rules/<slug>.json` | dashboard only |
| 3c `[YOUR FOCUS]` (was `[YOUR SOUL]`) | the user | `<data home>/member-records/member-soul/<slug>.json`; below the rules and goals, read as a description, not a rule. While it is set, the project `SOUL.md` is left out of the member's essentials | dashboard only (the Bot editor's Focus section) |
| 4 `[CURRENT ASSIGNMENT]` | the member, or the user when the member's spec mounts no file tool | `<data home>/members/<slug>/briefing.md` | the member's own file tools, when its spec mounts one; otherwise the user, by hand |

The exception: layer 3's own header claims precedence over the whole section,
protocol included, so the user's safety boundary is never formally outranked by
product prose.

Layers 2 and 4 are the member's **desk**: they describe how the member runs its
own DM thread. The desk follows the SURFACE, not the store and not the selection.
`_desk_withheld(execution_context, desk_member)` is the one predicate, every
builder call site passes its verdict, and either of its two reasons makes the
section layers 1 and 3 only — no placeholder stands in for the desk, the briefing
is not read, and the identity sentence describing the DM thread is dropped:

- **No caller named the turn as the desk.** `build_message` and
  `build_session_context` take the desk from their own `member=` argument, which
  the dashboard passes for a `mode == "member"` slot only, and take the OWNER —
  whose identity, rules and memory the turn carries — from the execution record.
  Every plain dashboard chat resolves to the stock `default` crew alias, which
  the loader classifies `selection_kind == "member"`; that is the right store
  binding and was the wrong desk trigger, so the two are captured separately.
  An ordinary chat on a crew alias, a cron turn, a channel turn and every
  delegate get identity and permanent rules only.
- **The store runs under an explicitly selected template**
  (`_template_selected_on_member_store`): the execution record carries the
  member's `member_id` and store with `selection_kind == "template"`, the shape
  `session_create(agent=…)` and `spawn_run(agent=…)` both mint for a member
  caller. The session is that member's *delegate*, sent to do the work, and the
  desk protocol's second item hands substantial work to a separate session — the
  loop a delegate must not enter.

The delegate keeps the member's identity because the memory it reads and writes
is that member's, and keeps `[PERMANENT RULES]` because the user's bounds on a
member follow its memory, not its surface or template. A member whose record
carries no persisted `member_id` is never a template-selected delegate in this
sense: it is named by `selection_kind == "member"` and `selection_name` alone, and
no record field can carry "this member, under that template". The
`session_create` arm keeps that selection and changes only the template, so its
child keeps layers 1 and 3 — losing the member would lose layer 3 with layer 1 —
and loses the desk through the surface reason, while the spawn gate's
`spawn_run(agent=…)` child of such a member is a plain template run on the
parent's store with no member section.

A **temporary** turn (`blocks_reads`) withholds layer 4 on every legacy delivery
path: at the desk the section carries the `withheld by this turn's memory/privacy
scope` placeholder instead of the briefing. An incognito turn blocks memory writes
only and still reads it.

Two failure behaviours are deliberate and opposite. A **missing** rules file reads
as `""` (the normal unbounded-by-choice state). An **existing but unreadable** one
raises `MemberRulesUnreadable` and **aborts the turn** — a member the user bounded
must not keep running with no bounds. The briefing is total by contract: any
failure reads as "no briefing yet", and content past `MEMBER_BRIEFING_MAX_CHARS`
is cut with a visible marker so the member prunes it. On Windows that
read fails closed (`member_briefing_supported`) and the section says the layer is
unavailable. A member whose spec mounts no built-in that writes files (no
`fs_write` under its `write` alias or its KAS ids, no `code`, no `*` or
`@builtin`, once `excludedTools` is subtracted;
`member_mate_tools.binding_has_file_write`), which is every conductor template,
still has the layer read, but item 6 and the layer's header say it cannot write
the file and send its working memory to the DM thread. Such a briefing is
deliberately the user's: nothing the member holds can change it, so one written
before the member lost its file tools (or by hand through the shell) stays
injected as it is. The header names the file and says it may be out of date,
item 6 tells the member that the thread wins where the two disagree and to tell
the user when the briefing is stale, and the user clears it by editing or
deleting that file; the dashboard's Notes tab shows it read-only. Every variable
payload runs through `_scrub_member_payload` first.

`members_parts/member_sessions.py` → `member_turn_context` is the single chokepoint deciding, per
session lifecycle, whether the section is delivered and whether the rules gate
runs: `FRESH` (session start), `WARM_REINJECTION` (post-compaction; a minimal
turn stays `WARM`, gate only), `WARM` (gate only — the section is still live in
the conversation), `SLIM_RESUME` (re-inject the *current* section over the
restored, possibly stale copy), `MINIMAL` (cron; none).

### Member-scoped memory

- An explicitly created member owns a **Memory V2** store keyed by an immutable
  `member_id` that survives renames and template changes: facts, rules,
  experiences, summaries and vectors in one SQLite database.
- A V2 member's prompt carries **no** searched memory block. It gets the bounded
  essential envelope from `_build_v2_essentials` plus a `[Memory tools]`
  instruction to call `memory_recall` with a specific question. A store that
  cannot be prepared prints `[Member memory unavailable]` and the turn continues —
  substitution with Global memory is never authorized.
- Legacy and auto-discovered members stay on **Global V1** and read §1's block.
- Isolation is routing for the built-in tools, not secrecy against arbitrary code
  running as the same OS user.

### Routing and dispatch

`select_crew` (roster / bind) is answered by `mcp_core_parts/crew.py` → `_do_select_crew`,
and `route_crew` by its own `_do_route_crew` beside it. Routing scores the crews'
free-text `triggers` through the same
`trigger_match.py` primitive the skill matcher uses (`rank_triggered`), so the two
cannot disagree. A bind records a routing-*intent* pointer via
`members.record_activity` (`via="select_crew"`), keyed under `decided_in` because
the decision is made in the parent session while the crew runs elsewhere. The
sandboxed tool cannot reach the crew log, so the gateway writes the pointer on
`POST /api/member-routing/decision`.

A member dispatches real work instead of running it inline. Its DM thread mounts
the dashboard session-control server per session
(`members.member_dispatch_session_server`); the member caller is authorized
automatically for sessions it created, bounded by `agent.member_dispatch`.

**The inheritance rule that matters:** `dashboard/session_control_parts/session_create.py` resolves a
new session's agent as `agent.strip() or caller_slot.agent` — an omitted `agent`
makes the child inherit the **caller's** agent, so a session created from a
conductor is born a conductor, with no file-writing tools and unable to do the
work. Pass `agent="kirocrew-worker"` (or the intended implementer) explicitly, and
a self-contained brief with `session_send`. For a member-bound caller that explicit
template selects the child's persona, not its memory: the child keeps the caller's
store and member identity and takes `selection_kind == "template"`, which is what
makes it the member's delegate of §5 — identity and rules, no desk (which no
created session has: the desk is delivered only where a caller's `member=` names
the DM thread).

## 6. Crew-member private files: implemented vs planned

Audited against `<data home>/members/<slug>/` and the keystone-gated
`<data home>/trust/` subtree. A member's activity lives in its per-member event
log under `<data home>/crew-log/members/`, not in the member directory; a legacy
`activity.jsonl` found there is folded into that log once and retired to
`activity.jsonl.migrated`. `briefing.md` appears in the member directory once the
member writes one, and `[CURRENT ASSIGNMENT]` renders
`(empty — write your first briefing there …)` until it does.

| Capability | Status | Evidence |
|---|---|---|
| Per-member markdown separate from `~/.kiro/agents/*.json` | **Not as a member-private file** | The only member-owned markdown is `briefing.md` (`members_parts/prompt_layers.py` → `member_briefing_path`), which is working memory, not a persona. Persona lives in the agent spec — and `agent_spec_format.py` does support a markdown spec (`<name>.md`, YAML frontmatter + body as the prompt, JSON wins when both exist) — but that file sits in the agents directory shared with every other tool, not in the member's private space. |
| Per-member working memory (briefing) | **Implemented** | `members_parts/prompt_layers.py` → `member_briefing_path`, `read_member_briefing`, `member_briefing_supported`; injected as layer 4 by `context_assembly/member.py` → `build_member_section`. Agent-writable by design, with no dashboard endpoint — the member edits it with its own file tools, and a member whose spec mounts none is told it cannot, so its briefing is the user's to edit or delete by hand. Capped at `MEMBER_BRIEFING_MAX_CHARS` on read. |
| Per-member permanent rules | **Implemented** | `members_parts/prompt_layers.py` → `member_rules_path`, `read_member_rules`, `write_member_rules`; stored under `member-records/member-rules/`, a directory the OS sandbox masks and the file tools refuse, so nothing the member runs can rewrite its own boundary. `MEMBER_RULES_MAX_CHARS` cap enforced on write (a human dashboard action), never truncated on read. |
| Private per-member memory | **Implemented for explicitly created members** | Memory V2: one SQLite database per immutable `member_id`, resolved by `config/loader_agents.py` → `resolve_agent_bindings` and `execution_context.py` → `member_config_for_id`; bounded essentials from `member_essential_context.py`, recall through `memory_recall`. **Gap:** legacy and auto-discovered members remain on Global V1 and are not migrated, and a member cannot choose or rebind a shared store. |
| Per-member activity log | **Implemented** | `members_parts/member_activity.py` → `record_activity`, `read_activity`, backed by the per-member event log (`eventlog/log.py`, a `member`-kind crew log); each record is one `activity/record` event under the caps that module applies per append. There is NO rotation, because a sequence-ordered reader cannot survive a file renamed out from under it or a dropped oldest row; the log is bounded per row and per value and accumulates over a member's lifetime. A legacy `activity.jsonl` is folded in once and retired to `activity.jsonl.migrated`. |
| Per-member permission control | **Partial** | Real and enforced, but keyed on the **template**, not the member: `agent_capabilities.py` resolves owner-reviewed intent over `agent_state.CAPABILITY_SECTIONS` (`mcpServers`, `tools`, `allowedTools`, `autoApprove`, `skills`, `prompt`, `model`, `resources`). A member gets its own permissions only through a **private copy** of its template (`private_to` lineage; `dashboard/agent_admin/template_lineage.py` → `_foreign_private_copy_owner`, `dashboard/agent_admin/crew_removal.py` → `_prune_private_copy_of_deleted_crew`), which is refused to a second crew. **Gaps:** two members sharing one template share its permissions; `[PERMANENT RULES]` is prompt-level guidance, not an enforced gate; and `agent.member_dispatch` is one global ceiling rather than a per-member one. |
| Per-member DM binding | **Implemented** | `members_parts/dm_bindings.py` → `dm_binding_path`, `read_dm_binding`, `write_dm_binding`; under `member-records/member-bindings/`, because the binding is the thread's identity authority. |

The stated purpose of the private-file direction is per-member private memory plus
per-member permission control; both exist today, in the forms above.

## Where to look

| Question | Files |
|---|---|
| What is in the first-turn prompt, in what order | `src/kiro_crew/context.py` (`ContextBuilder`), whose `build_message` and `build_session_context` live in `src/kiro_crew/context_assembly/turn_message.py` and `session_start.py`, composed from the other owners there |
| Which block is which, and how big it was | `src/kiro_crew/context_blocks.py` (`_MARKERS`, `_CLOSERS`, `measure_prompt`) |
| Budgets, caps, the protected ceiling | `src/kiro_crew/context_assembly/budget.py` (`_budget`, `_ResolvedCaps`, `admit_background`), `src/kiro_crew/context.py` (`_resolve_caps`) |
| Marker and fence scrubs of untrusted text | `src/kiro_crew/context_assembly/markers.py`, `src/kiro_crew/context.py` (`_neutralize_structural_markers`) |
| Replay and recall projection | `src/kiro_crew/context_assembly/replay.py`, `src/kiro_crew/context_assembly/cancelled_turn_rows.py` (the rows a cancelled-turn restore reads), `src/kiro_crew/context.py` (`build_session_replay`, `_recall_rows`) |
| Memory block contents | `src/kiro_crew/memory.py` (`get_context`, `activity_index`, `get_activity_context`) |
| Lessons | `src/kiro_crew/learn.py`, `src/kiro_crew/vector_memory_runtime/lesson_write.py` (`write_lesson`), `src/kiro_crew/vector_memory_runtime/lessons.py` (the lesson readers, ranking and tiered rendering) |
| Skill index, pinned bodies, discovery | `src/kiro_crew/skill_runtime/delivery.py` (`get_context`), `src/kiro_crew/skills_body_reads.py` (`load_skill`) |
| Trigger matching, and its model-picked override | `src/kiro_crew/trigger_match.py`, `src/kiro_crew/skills_selection.py` (`get_triggered_skills`), `src/kiro_crew/skill_runtime/delivery.py` (`split_triggered`, `trigger_hint`), `src/kiro_crew/decisions/points/skills_select.py` |
| Which agents get skills | `src/kiro_crew/context.py` (`_skills_injection_plan`), `src/kiro_crew/agent_discovery_parts/skill_scope.py` (`agent_skill_globs`), `src/kiro_crew/agent_discovery_parts/spec_fields.py` (`expand_skill_uri`) |
| Steering and hooks | `src/kiro_crew/context_assembly/agent_spec.py` (`_load_steering_resources`, `steering_target_admissible`), `src/kiro_crew/hooks.py` |
| Post-compaction re-injection | `src/kiro_crew/messaging/turn_bracket.py` (`TurnBracket`, `consume_reinjection`, `rearm_reinjection`; re-exported by `messaging/dispatch.py`) |
| Ledger snapshot on nudge and post-compaction turns | `src/kiro_crew/session_ledger.py` (`render_snapshot`), `src/kiro_crew/dashboard/handlers/autonudge.py`, `src/kiro_crew/context_assembly/turn.py` (`ledger_reinjection_part`) |
| Sub-agent context scope | `src/kiro_crew/subagent_parts/run_record.py` (`_context_groups_of`), `src/kiro_crew/mcp_tools/spawn.py`, `src/kiro_crew/mcp_tools/spawn_parts/schemas.py`, `src/kiro_crew/mcp_tools/spawn_parts/wave.py` |
| Sub-agent prompt assembly, shared vs dedicated | `src/kiro_crew/subagent_manager/run_turn.py` (`_run_inner_impl`), `src/kiro_crew/subagent_manager/run_start.py` (`_should_use_session_sharing_impl`, `_sharing_plan_impl`) |
| Scratch directories | `src/kiro_crew/agent_scratch.py` (`allocate_scratch`, `scratch_env`) |
| The worker agent spec | `src/kiro_crew/agent_materialization/worker_agent.py` (`_write_worker_spec`) |
| Member identity, rules, briefing, activity, V2 essentials | `src/kiro_crew/members.py` (the facade of the owners in `src/kiro_crew/members_parts/`), `src/kiro_crew/context_assembly/member.py` (`build_member_section`, `build_v2_essentials`), `src/kiro_crew/member_essential_context.py` (the facade of `member_essential_limits.py`, `member_essential_roots.py` and `member_essential_notes.py`) |
| Crew records, routing, binding | `src/kiro_crew/config/loader_pipeline.py`, `src/kiro_crew/config/loader_agents.py`, `src/kiro_crew/mcp_core_parts/crew.py` |
| Per-member permissions | `src/kiro_crew/agent_capabilities.py`, `src/kiro_crew/agent_state.py` |
| Session creation and agent inheritance | `src/kiro_crew/dashboard/session_control_parts/session_create.py` |
