---
title: Worker tools for a dispatched agent — mount work_brief and work_report on a conductor's chat whatever agent it runs
summary: "Phase 1 (the mount behind `work_ledger.mount_worker_tools`, off) is in [#60943](https://github.com/kirodotdev/KiroCrew/pull/60943); nothing of it is on main. Answers [#54823](https://github.com/kirodotdev/KiroCrew/issues/54823). Accepted 2026-12-25 by maintainer bolichen97 ([sign-off on #58001](https://github.com/kirodotdev/KiroCrew/pull/58001#issuecomment-8057592063)) with the default answer to each of its five open questions. Verified at `c92187c3d8`: `DEFAULT_CREW_SERVERS` in `acp/default_crew_servers.py` leaves `kirocrew-work` off every custom agent, so an agent a conductor dispatches through `work_dispatch` can call `work_brief` and `work_report` only when its own spec mounts that server. Proposes a session-level mount for conductor-created chats, narrowed to those two tools through `ToolPolicy.included`, behind `work_ledger.mount_worker_tools` (off)."
status: in-progress
author: abhiravg (drafted with an agent session)
created: 2026-12-23
last-audited: 2026-12-27
audited-at: e5d517bf50
doc-pr: 58001
implementation-prs: [60943]
tracking-issues: [54823]
supersedes: []
superseded-by: []
---

# RFC: Worker tools for a dispatched agent

Status: accepted 2026-12-25 by maintainer bolichen97, on `04c2287f1b`, with
the default answer written for each of the five open questions
([sign-off on #58001](https://github.com/kirodotdev/KiroCrew/pull/58001#issuecomment-8057592063)). The
answers are recorded as decided in §10. It answers
[#54823](https://github.com/kirodotdev/KiroCrew/issues/54823). Code read at
`c92187c3d8`.

Phase 1 is in progress in [#60943](https://github.com/kirodotdev/KiroCrew/pull/60943), against main `e5d517bf50`; it is
not yet verified on a real machine or in live ACP captures. It adds
`work_ledger.mount_worker_tools` (off), the selection in `worker_tools.py`, the
mount in `acp/worker_tools_mount.py`, the `include` narrowing, the second-line
refusal (`worker_tools_only` from every conductor route) and the `[WORK ITEM]`
note. Three differences from §5 below were accepted for Phase 1 by maintainer
bolichen97 on 2027-01-01 ([decision on #60943](https://github.com/kirodotdev/KiroCrew/pull/60943#issuecomment-8295967903)):
the KAS `permissions` allow rule, no grant on the other hosts, and no never-defer.
The setting stays off by default; turning it on by default is a new decision.
Two parts of §5 landed narrower than written:

- **§5.4, the grant.** On KAS the two tools are granted under the governance
  ceiling, as decision 5 says: an authored `allowedTools` list is widened, and
  a spec without one gets an `allow` rule in its `permissions` block. On the array hosts the element is mounted with no grant of
  its own, as the Bot goal mount is: a call is asked as any mounted tool is,
  under the session's approval mode (a conductor's child inherits its creator's
  posture at create). No spec-level MCP grant reaches those hosts' gate today.
- **§5.5, never-defer.** Not built. KAS computes `neverDefer` once per agent at
  spawn (`agent_sdk/tool_search.job_tool_ids`, which never reads the session),
  so a per-session mount cannot join it without breaking that rule. A deferred
  worker tool is loaded as the `[TOOL NAMES]` block says.

## 1. Summary

A conductor can dispatch any agent with `work_dispatch`, but only an agent whose
own spec mounts `kirocrew-work` can call `work_brief` and `work_report`. A
specialist agent that Kiro Crew did not write seldom does. It finishes its item
and cannot say so, and the conductor falls back to reading its transcript.

This RFC proposes one session-level mount, the fourth of a pattern Kiro Crew
already uses for Bot sessions: when a conductor creates a chat, Kiro Crew adds
`kirocrew-work` to that one session's MCP servers, narrowed to `work_brief` and
`work_report`. The agent file on disk is not touched, and no other session on
that agent changes. A `[WORK ITEM]` context note tells the agent to call
`work_brief` first. The whole change sits behind a new setting,
`work_ledger.mount_worker_tools`, off by default.

## 2. Motivation

### 2.1 Today

- `kirocrew-work` is opt-in. `DEFAULT_CREW_SERVERS` in
  `src/kiro_crew/acp/default_crew_servers.py` adds only `kirocrew-core` and
  `kirocrew-cron` to a custom agent, and its docstring says `kirocrew-work` is
  "deliberately not in the set". The reason, in the `mcp_work.py` module
  docstring, is context cost: almost every session would only ever get
  `not_bound` from it.
- Only specs Kiro Crew writes mount it: the `kirocrew-worker`
  (`agent_materialization/worker_agent.py`), the conductors
  (`agent_materialization/conductor_agents.py`), and a Bot's conductor and
  worker (`_mount_work_ledger` in `agent_materialization/service_agents.py`).
- `work_dispatch` (`_run_work_dispatch` in `mcp_dashboard_session_runs.py`)
  already takes an `agent`. Whether that agent can report depends on its spec.
- A spec installed by a package manager is rewritten on every update, so a
  hand edit that adds the server does not last. That is the point #54823 makes.

### 2.2 The problem, as seen

A conductor dispatched an orchestrator agent from a third-party agent package to
a work item. The agent did the work, then could not report: its spec lists no
`kirocrew-work`, so neither worker tool existed in its session. The conductor
learned the outcome only by reading the transcript, and the item looked stale on
the board until then. The same holds for any specialist agent a person installs.

### 2.3 What already exists

Kiro Crew already mounts servers per session, without editing the agent file,
for Bot sessions:

- `kirocrew-dashboard`, `kirocrew-panel` and `kirocrew-mate`, appended to the
  session's `mcpServers` array on both `session/new` and `session/load`
  (`acp/runtime_session_create.py`, `acp/runtime_session_load.py`,
  `acp/client_mcp_array.py`).
- One element writer, `_member_session_element` in
  `members_parts/member_sessions.py`, which carries the session's identity
  (signed per-session token, session key, bound port, home override).
- `acp/member_goal_mount.py` for the array hosts and
  `acp/kas_member_goal_tools.py` for KAS, which declares the server in the
  projected spec instead.
- The withholds: a spec that withholds the server whole (`withheld_whole` in
  `acp/default_crew_servers.py`), a server switched off (`disabled`), or one of
  its tools switched off (`disabledTools`) gets no mount.

`kirocrew-work` is already in `IDENTITY_BOUND_SERVERS`
(`acp/session_mcp.py`), so its identity carriage needs nothing new.

## 3. Goals

- A chat a conductor creates can call `work_brief` and `work_report`, whatever
  agent it runs, on every backend that takes a session-level mount.
- No conductor verb reaches that chat: not `work_ledger_record`,
  `work_ledger_read`, `work_ledger_rebuild`, `work_ask_record` or `accept_eval`.
- The agent's own rules win. A spec that withholds `kirocrew-work` gets no mount.
- Nothing changes while `work_ledger.mount_worker_tools` is off.

## 4. Non-goals

- Changing `work_dispatch`, `session_create`, the work ledger or the
  `kirocrew-work` tools themselves.
- Worker profiles (#47375), which extend `kirocrew-worker` rather than mount
  onto other agents.
- strands, copilot and antigravity support (§6.5). They keep today's transcript
  fallback.
- Turning the setting on by default. That is a later product-shape decision
  (§7, Phase 3).

## 5. Design

### 5.1 Which sessions get the mount

A session gets the mount when the setting is on and either holds:

1. **It is bound** to a work-ledger item. `session_is_bound_worker` in
   `dashboard/handlers/work_ledger_caller.py` answers this from the session's
   own binding file.
2. **Its creator held a ledger when it was created.**

Rule 2 exists because binding happens after the spawn. `work_dispatch` runs
create, then bind, then seed, and a bind is refused for a session that does not
exist yet. `session_create` schedules an eager spawn
(`dashboard/chat_turn/eager_spawn.py`, `_EAGER_SPAWN_DEBOUNCE_SECS` is 1.5 s),
so a mount keyed only on the binding races the spawn and usually loses. The
creator is already stamped on the slot in the synchronous window after the mint
(`slot._created_by` in `dashboard/session_control_parts/session_create.py`). A
second in-memory stamp there, "the creator held a ledger", set from
`holds_ledger` (`dashboard/handlers/work_ledger_conductor.py`), answers rule 2
before the spawn. Like `_lineage_minted`, it is not persisted. After a restart,
rule 1 covers a session that was bound by then.

Before the bind and after an item moves away, the tools answer `not_bound`,
exactly as they do for any unbound caller.

The mount is skipped when:

- the spec already declares `kirocrew-work` in any shape;
- the spec withholds it whole (`withheld_whole`), or it is `disabled`, or one of
  its tools is in `disabledTools`;
- the session is a channel agent, a Bot session (its installer already mounts
  the server), or a remote dispatch (that lands on the peer's
  `kirocrew-worker`).

### 5.2 How it is mounted

- **Array hosts** (claude, codex, opencode, mimocode, goose, deepseek, pi): a
  new `acp/worker_tools_mount.py`, a sibling of `member_goal_mount.py`, appends
  one element built by `_member_session_element` with the `mcp-work`
  subcommand. It runs at the same three sites as the goal mount, on create and
  on load, because `session/load` re-initializes the session's servers.
- **KAS**: the projected spec gains the server and the two tool refs, as
  `with_member_goal_tools` does in `acp/kas_member_goal_tools.py`.
- The backend set is `ACP_BACKENDS_MEMBER_PANEL`
  (`agent_sdk/backends_members.py`), the set already measured for these mounts.

### 5.3 Narrowing to two tools

A per-tool `tools` ref is not enough on claude and codex, which mount a server
whole and ignore per-tool exclusions. The narrowing therefore uses
`ToolPolicy.included` (`mcp_shared_policy.py`), which the shared dispatcher
enforces at list time and at call time on every harness (`within_policy` in
`mcp_shared_listing.py`).

Today `included` is derived only from the agent's own spec, in `_policy_answer`
(`dashboard/handlers/sessions_parts/tool_policy.py`). `api_session_tool_policy`
already adds one session-scoped entry the same way, `with_result_tool`
(`dashboard/crew_api_structured_output.py`). A sibling adds
`include["kirocrew-work"] = ["work_brief", "work_report"]` for a session the
§5.1 rule selects and whose spec does not declare the server. The conductor
verbs then neither list nor run there.

### 5.4 Approval

The worker tools are granted through `allowedTools` under the governance
ceiling, as for `kirocrew-worker`, and never through an `autoApprove` key (the
`mcp_work.py` docstring explains why). The grant follows the mount: a withheld
mount is a withheld grant. A host whose governance does not let the gate be
skipped gets a prompt, which the worker reports as `reason: approval`.

### 5.5 Telling the agent

- A `[WORK ITEM]` block in the session-start context
  (`context_assembly/session_start.py`) while the session is bound: call
  `work_brief` first, report at milestones, report before stopping. Delivered
  once per context window and again after compaction, like the `[WORKER MCP]`
  record (`context_assembly/worker_mcp.py`).
- `work_brief` and `work_report` join the session's never-defer tools
  (`JOB_TOOLS` in `agent_sdk/tool_search.py`), so a custom agent does not find
  them behind the loader.

### 5.6 Binding a session that already runs

A session bound after its spawn without rule 2 (for example a person's own chat
bound by a conductor) has no mount until its servers are re-initialized:

- KAS: mark it for re-inject; it applies at the next turn boundary
  (`acp/session_provider_mcp_reinject.py`).
- Array hosts: the next `session/load` picks it up.
- The hosts in §6.5: never.

A tool list cannot change mid-session: the servers declare `listChanged: false`.

## 6. Security considerations

### 6.1 What a hostile agent gains

The same power `kirocrew-worker` has today, given to more agents. It can set
its own item's status, summary, artifacts and claimed PR (bounded and redacted),
wake the conductor with `question` or `blocked`, set `needs_human`, and claim
`done` with false evidence, which `accept_eval` checks. It gets no verdict and
no other item. It cannot reach a prompt: nothing on `kirocrew-work` reaches
`enqueue_or_run_prompt`.

### 6.2 No conductor verbs

The `include` entry is the first line (§5.3). A gateway-side refusal of the
conductor routes for a caller that holds only the injected mount is the second.
Without both, a session holding `work_ledger_record` could open its own ledger
with `action=goal` and dispatch.

### 6.3 Identity

The element carries the session's own identity through
`_member_session_element`. A worker's item comes only from its own binding file,
so no parameter can name another item.

### 6.4 Native sub-agents

A Crew `spawn_run` child gets its own key and reads `not_bound`. A native
in-process child does not: Claude's Task runs inside the parent process
(`acp/client_native_children.py`), and KAS sub-agent targets share the session's
Crew servers under its identity (`acp/kas_subagent_targets.py`). Either could
call `work_report` as the parent. This already holds for `kirocrew-worker`; the
mount widens it to orchestrator agents, which use sub-agents more. Decision 1.

### 6.5 Hosts that cannot take it

- strands' credential mask hides the gateway secret from a child it starts.
- copilot and antigravity are not in the member backend set.

These keep the transcript fallback and `UndeliveredCallWatch`
(`undelivered_call_watch.py`); decision 4 covers their dispatch. The Kiro CLI
harness is not among them: it is removed, and a stored `"kiro"` backend runs on
KAS (AGENTS.md, "Harness parity"), which takes the mount (§5.2). The comment on
`ACP_BACKENDS_MEMBER_DISPATCH` in `agent_sdk/backends_members.py` that still
names kiro-cli v2 is out of date.

## 7. Migration plan

**Phase 1: the mount, behind the setting (off).** Add
`work_ledger.mount_worker_tools` (default `false`) to `WorkLedgerConfig`
(`config/service_sections.py`), mirroring `work_ledger.remote_dispatch`. Build
§5.1 to §5.5 on the array hosts and KAS. Exit criteria, each a test:

- With the setting on, a session created by a ledger holder lists exactly
  `work_brief` and `work_report` from `kirocrew-work`, on create and on load,
  on each backend in the set.
- With the setting off, or for a session no rule selects, the `mcpServers`
  array and the tool policy answer are byte-identical to main.
- A spec that withholds `kirocrew-work` whole, or a global `disabled` or
  `disabledTools` on it, gets no mount and no grant.
- `work_ledger_record` is refused for a mounted session on claude and codex,
  at list time and at call time.
- A `spawn_run` child of a mounted session reads `not_bound`.
- The `[WORK ITEM]` block appears only while the session is bound.
- A live ACP capture on KAS, claude and codex, as the member mounts have.

**Phase 2: bind after start, and the dispatch note.** §5.6's re-inject on bind,
and a line in the `work_dispatch` reply when the target backend cannot mount
(§6.5). Exit: a KAS session bound after spawn lists the two tools on its next
turn; a dispatch to a §6.5 host of an agent without `kirocrew-work` says the
worker cannot report, and the dispatch goes ahead (decision 4).

**Phase 3: default on.** After one release with the setting off. A changed
default is a product-shape decision, so it needs its own maintainer sign-off.

Each phase is one PR and can be abandoned alone.

## 8. Backward compatibility

Compatible. With the setting off nothing changes. With it on, a spec that
already mounts `kirocrew-work` keeps its own entry and grants, and every
withhold the spec or the host writes still wins. Nothing is removed or renamed.

## 9. Alternatives considered

| | What | For | Against |
|---|---|---|---|
| (a) | This RFC: a session-level `kirocrew-work`, two tools | Reuses the member-mount pattern, its identity and withholds; no file edits; cost only on conductor-created chats; keeps conductor verbs out by construction | New predicate and include path; strands, copilot and antigravity excluded; a bind after start needs a reload |
| (b) | Two relay tools on `kirocrew-core` | Core already reaches custom agents on every harness | Adds schemas to every session unless hidden by policy, the cost `mcp_work.py` rejects; same timing race; splits one surface over two servers |
| (c) | The agent's package adds `kirocrew-work` to its spec | No Kiro Crew change | Launch command, home pin and identity are Kiro Crew internals; package updates rewrite the file; adds all seven tools; one vendor at a time |
| (d) | Keep the transcript fallback | Nothing to build | The conductor guesses; the failure in §2.2 repeats; the undelivered watch only flags |

## 10. Decisions

Accepted 2026-12-25 by bolichen97 with the default this RFC proposed for each
question. Each is now decided.

1. **Native in-process sub-agents (Claude Task, KAS sub-agent targets) are not
   refused the worker tools in Phase 1.** The exposure equals
   `kirocrew-worker`'s today, and nothing yet tells such a child apart from its
   parent. Revisit when a harness gives children their own identity.
2. **The predicate is the ledger-holder stamp plus the binding (§5.1)**, not an
   explicit dispatch mark on `session_create`. It needs no new parameter and is
   decided before the eager spawn.
3. **Two tool schemas on every conductor-created chat is an acceptable context
   cost.** Only conductor-created chats pay it, and the setting is off by
   default for one release so the cost can be measured first.
4. **A dispatch of an agent without `kirocrew-work` to a host that cannot mount
   it (§6.5) is warned about, not refused.** The `work_dispatch` reply says the
   worker cannot report (Phase 2), and the dispatch still goes ahead.
5. **The injected grant auto-approves through `allowedTools` under the
   governance ceiling**, as for `kirocrew-worker`, never through an
   `autoApprove` key. A governed host still prompts.
