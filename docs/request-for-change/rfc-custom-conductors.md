---
title: Custom conductors - several conductor agents per crew, and a Conductor switch in the agent creator
status: draft
author: jeeshofone
created: 2026-12-08
last-audited: 2026-12-08
audited-at: f60d289464
doc-pr: 49115
implementation-prs: []
tracking-issues: [49102, 49103]
supersedes: []
superseded-by: []
---

# RFC: Custom conductors

**Status:** draft. Nothing built; this document changes no code. Answers
[#49102](https://github.com/kirodotdev/KiroCrew/issues/49102); acceptance
requested from a maintainer. Every claim was checked at `origin/main`
`f60d289464`. Citations name a file (under `src/kiro_crew/` unless named
otherwise) and a symbol, not a line: `scripts/docs_lint.py` refuses line
citations in prose, because a name survives the refactor that moves the line.

## Summary

A crew keeps the shipped conductor (`kirocrew-conductor`) as its default and can
list more conductor agents next to it. A chat picks one of them when conductor
mode turns on. The agent creator gets a **Conductor** switch that turns a custom
agent into one of those conductors: the owner writes its description, model and
instructions, and Crew supplies everything else (the work-ledger tools, session
control, the conductor skills, the no-write tool list and the per-verb
auto-approvals), built from the same spec body as `kirocrew-conductor`.

Five changes carry it:

1. A new config key, `agent.conductor_agents`, lists the extra conductors. It is
   the conductor flag: an agent is a custom conductor because the owner listed it
   in config, never because of anything in its own JSON.
2. `agent.crew_mode_agent` names the default conductor and applies to new chats
   only. Changing it moves no live chat.
3. A listed agent runs a spec Crew derives from `kirocrew-conductor`, with the
   owner's prompt appended after the shipped conductor prompt.
4. The agent creator's Conductor switch writes the list entry and shows what the
   switch adds and what it leaves out.
5. A conductor chat that another session created and then released, or that was
   handed workers, becomes a conductor mode root with its own side panel.

## Motivation

### Current state

| Today | Where |
|---|---|
| One key names the conductor a chat runs when conductor mode turns on. | `config/sections_agent.py` `AgentConfig.crew_mode_agent`; read by `crew_mode.py` `crew_mode_agent` |
| Changing that key moves every live conductor mode root onto the new agent, busy ones at their next idle point. This includes roots on the team lead and on other shipped conductors, because each of them is in the conductor set. The setting's own help text says "Takes effect live for new chats". | `dashboard/server_runtime/config_watch.py` `_apply_crew_mode_agent` -> `dashboard/crew_mode_migration.py` `migrate` over `_roots`; pinned by `test/test_crew_mode_decisions.py` `test_a_changed_conductor_moves_every_idle_root_and_audits_each` (moves a `kirocrew-team-lead` root) |
| The conductor set is the five shipped conductor templates plus the one configured agent. There is no way to have two custom conductors. | `crew_mode.py` `conductor_agents`, `crew_mode.py` `CONDUCTOR_TEMPLATES` |
| A custom agent named in `agent.crew_mode_agent` runs its own spec plus Crew's default servers for custom agents (`kirocrew-core`, `kirocrew-cron`), and as a conductor it gets no app or edition servers. It gets neither `kirocrew-dashboard` nor `kirocrew-work`, nor the conductor body. To conduct, the owner must hand-write those mounts, the per-verb `allowedTools`, the skill mapping and the no-write tool list that the shipped conductor gets from its installer. | `agent_materialization/conductor_agents.py` `_conductor_spec`, `_conductor_mcp_servers`, `_conductor_shipped`; `acp/default_crew_servers.py` `DEFAULT_CREW_SERVERS` and its module docstring: "`kirocrew-work` is deliberately not in the set" |
| Several conductor behaviours are keyed on the shipped names only, so a custom conductor does not get them even when it is `agent.crew_mode_agent`: owner-tab session-control admission, auto-approved sends and closes into its own children, and the patrol wake that may reset its own chat. | `dashboard/session_control_parts/caller_access.py` `CONDUCTOR_AGENTS` (conductor and its ledger alias); `dashboard/chat_turn/tool_approval.py` `_CONDUCTOR_OWN_CHILD_AGENTS` (conductor and team lead); `autonudge_selfarm.py` `WAKE_RESET_AGENTS` (conductor and its ledger alias) |
| A conductor mode root is a row with no `created_by`. `session_release` clears the session tree's parent edge but never the live birth stamp, so a released conductor chat is not a root while its tab stays open. After a gateway restart or reopen, the slot carries the creator only on its saved line, the settled tree decides, and the same chat is a root. The answer depends on whether the slot was reopened. | `crew_mode.py` `_row_is_root` (first clause reads `row.get("created_by")`); `dashboard/session_control_parts/session_tree.py` `release_target` (emits `on_session_released`, never touches `_created_by`); `crew_mode.py` `_live_creator_of`; pinned for the reopened case by `test/test_crew_mode_decisions.py` `test_a_reopened_worker_on_a_conductor_template_is_not_a_root` ("a tracked node with no parent edge is a session `session_release` let go, so it stands on its own") |
| `session_handoff` already moves the tree edge of each handed-off session to its new manager. The receiver is not a root, so the walk in `stamp_rows` finds no root above the workers and they are listed as plain sessions. | `dashboard/session_control_parts/session_handoff.py` `_move_tree_edge`; `crew_mode.py` `stamp_rows` |
| The agent creator (Customize, Agents tab) creates a template from a name, a description and an optional copy source. It has no notion of a conductor. | `website/src/pages/overview/AgentTemplatesTab.tsx` (create modal); `dashboard/handlers/agent_templates.py` `api_agent_template_create`; editable keys `TEMPLATE_DEFINITION_KEYS` |

### Problems

1. **One global key moves every chat.** An owner who points
   `agent.crew_mode_agent` at a custom conductor for one goal moves every open
   conductor mode chat onto it, including chats running a different goal on the
   shipped conductor. The code does this on purpose: the migration's module
   docstring and the watcher's comment both say "one switch for every Crew Mode
   chat", on a key edit and on a change of the shipped default. The setting's
   help text says the opposite ("Takes effect live for new chats"). This RFC
   proposes the help text's behaviour and asks a maintainer to rule on it
   (Open question 1).
2. **A custom conductor must re-implement the conductor.** The shipped
   conductor's tool list, mounts and grants are spec bytes Crew writes and
   revises (`_conductor_spec`). A hand-written copy drifts from them on the next
   release, and a missing `kirocrew-work` mount gives a conductor whose board
   never fills (`_conductor_mcp_servers` docstring). Issue #47375 records the
   same cost: "a replacement conductor must re-implement the ledger contract".
3. **A custom conductor is a second-class conductor.** The name lists in the
   table above leave it out, so it asks for approvals the shipped conductor does
   not, and it needs the global `agent.session_control` opt-in to dispatch from
   the owner's own tab.
4. **A handed-off conductor has no panel until a restart.** A conductor that
   was started by another session (for example, to move a long-running goal to
   a new chat), then released and handed that session's workers, shows no side
   panel, no lock, and no workers under it in the sidebar while its tab stays
   open. Its workers stay listed as plain sessions. After a restart the same
   chat becomes a root, so the person sees two answers for one chat.

## Goals

- Several conductor agents in one crew, chosen per chat, with the shipped
  conductor as the default.
- Changing which conductor is the default never moves a live chat.
- A custom conductor is defined by its description, model and instructions.
  Crew owns the rest of its spec and keeps it in step with the shipped
  conductor.
- The agent creator can make one, shows what it adds, and refuses an agent that
  cannot be one.
- A released conductor chat is a root at once, not only after a restart, and
  shows the crew handed to it.
- No approval, grant, mount or sandbox path is wider for a custom conductor than
  for `kirocrew-conductor`.

## Non-goals

- Custom pipeline or security conductors. A listed agent conducts the goal
  charter only. The pipeline and security conductors keep their own installers.
- Extra MCP servers or skills on a conductor. Decision
  `2026-11-04-conductors-stay-simple-and-new-abilities-go-to-workers.md` keeps
  conductors to Crew's own servers and the skills they name. This RFC does not
  change that (see Open question 2).
- Worker profiles and repo conductor rules. Those are
  [rfc-conductor-worker-profiles.md](rfc-conductor-worker-profiles.md) (#47375).
  This RFC composes with them (Design section 3).
- Conductors in a normal chat's agent picker (#35806). Listed conductors stay
  out of that picker and out of sub-agent rosters, as the shipped ones do.
- A conductor per sidebar folder ([rfc-folder-conductor.md](rfc-folder-conductor.md),
  #18335).

## Design

### 1. Config

```json
{
  "agent": {
    "crew_mode_agent": "kirocrew-conductor",
    "conductor_agents": ["release-conductor", "docs-conductor"]
  }
}
```

- `agent.crew_mode_agent` keeps its name and default. It is the **default
  conductor**: the agent conductor mode turns on when the person does not pick
  one. Its help text already says "Takes effect live for new chats"; that becomes
  true.
- `agent.conductor_agents` is new: a list of agent template names, default `[]`,
  at most 16 entries. Each entry must resolve in the template namespace, the same
  test `crew_mode_migration._usable` applies today. The loader refuses, with a
  named reason, a name that is a Bot (crewmate) only, an app agent
  (`agent_spec_format.is_app_agent_launch_name`), a shipped conductor
  (`crew_mode.CONDUCTOR_TEMPLATES`), a mate service agent, or a markdown or
  package spec the owner cannot edit. An unusable entry is dropped from the set
  with one notice, and the rest stay in force.
- `agent.crew_mode_agent` may name a listed agent. Then the default conductor is
  that custom conductor.
- `crew_mode.conductor_agents` keeps its meaning for every name it holds today:
  the shipped templates, the default and its aliases. Two rules keep listed
  names out of it, because every reader of it decides by name alone and a
  listed name must never be a conductor by name: listed entries never join it,
  and a default that is also listed leaves it (an unlisted custom default stays
  in it, as today).
- A new `crew_mode.offered_conductors` is `conductor_agents` plus every usable
  listed entry. It serves only the readers that decide what to offer: the agent
  catalog, the normal picker's filter, the composer menu and `stamp_for_switch`.
- Two new predicates decide for a listed name (section 3):
  `crew_mode.listed_conductor_binding(slot)`, a durable gateway-owned fact that
  the conductor mode switch put this slot on this listed agent, and
  `crew_mode.listed_conductor_session(slot)`, that binding plus a live start
  attestation. `runs_crew_mode` reads the binding for a listed name instead of
  the raw stamp. A plain tab or ordinary sub-agent on a listed agent has no
  binding and is never conductor mode. Every reader that today tests
  `conductor_agents` or `runs_crew_mode` is listed in section 3 with the
  predicate it reads.

**Back-compat for today's custom `agent.crew_mode_agent`.** A custom agent named
there and not listed in `agent.conductor_agents` keeps today's behaviour (its
own spec plus Crew's default servers). Phase 3 adds a `kirocrew doctor` check
for that case: it warns when the default conductor is a custom agent that is not
listed and whose spec does not mount `kirocrew-work` or `kirocrew-dashboard`. The same check lists every chat `conductor-bindings.json` holds, since
those block a downgrade (section 6).
Today's doctor (`doctor_checks/mcp.py` `_doctor_authored_agent_mcp_refs`)
reports only references a spec already names, so an omitted mount produces no
warning. Listing the agent opts it into the derived spec of section 3. Nothing
changes for an install until its owner lists an agent.

### 2. Which conductor a chat runs

- **New chat.** The "Conductor mode" chip above a new chat's input box keeps its
  text label (decision `2026-12-05-the-input-box-conductor-mode-switch-is-a-bolt-alone.md`).
  When `agent.conductor_agents` is not empty, the chip gains a menu of goal
  conductors, each once: `kirocrew-conductor`, then each listed conductor with
  its description, with the default marked and preselected. The shipped
  conductor is always offered, also when the default is a listed agent. Picking one turns conductor mode on with
  that agent through the ordinary agent switch (`useCrewModeSwitch` in
  `website/src/pages/chat/page/crewModeSwitch.ts` calls `switchAgent(name, 'template')`
  instead of `switchAgent(crewModeAgent(), 'template')`). The server already
  stamps a switch onto a conductor as conductor mode
  (`crew_mode.stamp_for_switch`), which Phase 3 points at
  `crew_mode.offered_conductors`.
- **Before the first message** the chat may move between conductors or turn
  conductor mode off, as it may today (decision
  `2026-10-27-crew-mode-is-a-composer-switch-to-the-conductor-template.md`).
- **After the first message** the lock holds (`crew_mode_locked`), between
  conductors too.
- **Mid-chat switch.** The bolt in a chat that has messages stays a bolt alone
  and turns on the default conductor. A different conductor is picked in a new
  chat. This keeps the 2026-12-05 decision as written.
- **Other entry points** that start conductor mode by name (Slack conductor
  threads, `kirocrew chat --headless`) keep using the default
  (`cli_chat_headless.resolve_conductor_agent`; `config/sections_slack.py`).
  When the default is listed, they write the binding through the same seam as
  the switch (section 3). An
  optional `conductor=` argument there is out of scope for v1.

### 3. The derived spec of a listed conductor

A conductor mode session on a listed agent, one whose stamp names that agent
because the conductor mode switch put it there, runs a spec Crew builds at
spawn. Nothing is written to the owner's file. A plain chat or a sub-agent on
the same agent has no such stamp. It runs the agent's own spec, as any custom
agent does, and is never a conductor.

| Field | Source |
|---|---|
| `tools`, `allowedTools`, `mcpServers`, skill mapping, hooks, KAS policy | The body `_conductor_spec` builds for `kirocrew-conductor`, from a pure builder that reads no spec on disk and merges nothing: as the `clean=True` rebuild of `_governed_grants` (`agent_materialization/conductor_agents.py`) carries no prior grants forward, and without `_merge_template_additions`, which adds servers the owner approved for a template by name. The shipped grants still pass the governance ceiling. |
| `name` | the listed name |
| `description` | the owner's file |
| `model` | the owner's file, else the shipped conductor's resolution |
| `prompt` | `with_conductor_ask(_CONDUCTOR_SYSTEM_PROMPT)`, then a labelled heading, then the owner's `prompt`, capped at 16 KB |
| anything else in the owner's file (`tools`, `mcpServers`, `resources`, `hooks`, `toolsSettings`) | ignored, and named as ignored in the agent creator |

The prompt order is: shipped conductor prompt (the ledger contract and the ask
policy), then the owner's conductor instructions, then repo conductor rules if
#47375 ships them. The heading names the source, for example
`## Owner instructions for this conductor (release-conductor)`.

What this guarantees is capability parity, not behaviour parity. The owner's
text can add planning rules, tone and domain notes, and it can also tell the
conductor to skip parts of the ledger flow. Text order inside one prompt is not
an enforcement boundary. The owner is trusted to write their own conductor's
instructions, and no text can add a tool, a mount or an approval. What the
ledger contract enforces in code (bound items, `accept_eval`, the wake rules)
holds whatever the prompt says.

The seam is the one `default_crew_servers` already uses to change a custom
agent's spec at spawn without writing the file: the skill view on kiro-cli
(`acp/skill_projection_parts/preparation.py`, `prepare_native_skill_projection`)
and the projected spec on KAS (`acp/harness/kas_spec_projection.py`,
`resolve_projected_spec`), with `default_crew_servers.session_spec_on`
(`acp/default_crew_servers.py`) as the single read a check judges a spec by.
Today that seam only adds servers; it has not been shown replacing `tools`,
`allowedTools` and `prompt` wholesale. Phase 3 therefore opens with a probe on
both backends, and its verdict is written into this document before the rest of
the phase is built. If a backend cannot take the replacement there, the fallback
is a Crew-owned derived spec file, which is a larger change with its own security
review, and the RFC is amended before Phase 3 continues.

**Shape check.** Before a listed conductor starts, Crew compares the effective
spec on that backend with the pure body: `tools`, `allowedTools`, `mcpServers`,
`resources`, `hooks` and the KAS policy must be equal, and only `name`,
`description`, `model` and the appended prompt may differ. A failure refuses the
start with a notice naming the agent and the field. This is the "refuse a
conductor without the ledger tools" check, applied where editing the file later
cannot bypass it.

**Binding record.** The slot's stamp is restored from its saved metadata line,
which an agent's file tools can edit (`dashboard/slot_persistence/metadata_codec.py`
restores it as written; `dashboard/chat_turn/tool_approval.py` `_vouched_creator_of`
says the same of the saved creator). So for a listed name the raw stamp decides
nothing. The gateway keeps its own record instead, `conductor-bindings.json`
under the data home. Each entry maps a slot key to the listed agent conductor
mode started on. It holds no identity copied from agent-writable state (the
saved `tab_id` and the provider session map are both agent-writable). Instead,
the write order and a start-time reconciliation keep every interrupted state
fail-closed, as the bullets below set out.

- **One writer.** Every path that starts conductor mode on a listed agent calls
  one gateway seam. It writes the entry first and the stamp second, and undoes
  the entry if the stamp write fails. The paths: the composer's conductor mode switch, the Slack
  conductor thread (`slack/conductor_thread.py` `_bind`, which today creates the
  slot through `slack/code_channels/binding.py` `create_bound_session` without
  the switch), and `kirocrew chat --headless`. A path that starts conductor mode
  on a listed default without the seam is a bug the Phase 3 tests catch.
- **Every switch updates it.** A move onto another listed conductor rewrites
  the entry before the metadata. A move onto any other agent (a shipped
  conductor, an unlisted default, a plain agent), or turning conductor mode off,
  first marks the entry `leaving`, then writes the metadata, then removes the
  entry. A `leaving` entry refuses every start of its slot, whatever the list
  and the default say, so a crash between those writes can never leave a chat
  that once ran derived with no record of it.
- **Delete.** The entry is removed before the transcript is, and a delete whose
  entry removal fails stops with an error, so no entry outlives its transcript
  and a recycled slot key starts with no entry. Every path that removes a saved
  history goes through that seam: the history delete
  (`dashboard/handlers/sessions_parts/delete_routes.py` `_delete_claimed_session`,
  `dashboard/handlers/sessions_parts/delete_claim.py` `_delete_history_session`)
  and any retention or cleanup sweep. Phase 3 lists them all and tests a
  recycled key through each.
- **Reconciliation at gateway start**, before any slot starts: an entry is
  dropped when the slot's saved history is gone (a closed chat keeps its
  history and its entry), or when the slot's saved agent and stamp do not both
  name the entry's agent. That resolves a crash between the two writes of a
  create or a switch: a half-written create leaves an entry that the stamp does
  not match, and it is dropped before any agent runs. A `leaving` entry whose
  slot's saved stamp no longer names its agent finished its switch and is
  dropped; one whose stamp still names it stays and keeps refusing.
- **A stamp without a binding refuses.** A slot whose stamp names a listed agent
  but which has no matching entry (a switch away interrupted after the entry
  was removed, or a forged stamp) is refused at start with a notice asking the
  person to pick a conductor again. It never runs as a plain chat on the
  agent's own spec. A plain tab has no stamp and is not affected.
- **Listing asks before adopting.** A chat that already ran conductor mode on
  a custom agent before the owner listed it (today's custom
  `agent.crew_mode_agent`) has a stamp and no entry, so listing that agent
  would refuse it. The saved agent and stamp are agent-writable, so they cannot
  prove such a chat is genuine. When a name is added to the list, the dashboard
  shows the owner one card naming each chat whose saved agent and stamp both
  name it, with a box per chat. Only the owner's click on that card writes their
  entries (decision `2026-11-20-agents-ask-before-changing-gateway-trusted-files.md`:
  the person's click is the consent). A chat left unticked stays refused, with
  a notice that says how to adopt it later from the agent creator.
- **Unlisting keeps it**, because that is what stops a fallback (below).

The file is refused to file tools (`security/paths_lists.py`
`_WRITE_PROTECTED_HOME_PATHS`) and has a READONLY sandbox disposition, as
`session-tokens` has. Phase 3 adds it to `security.sensitive_home_dirs()` in the
same change, because `test/test_sandbox_governance_mask.py` pins the crew-home
dispositions to that list.

`listed_conductor_binding(slot)` is true when the slot's stamp names its agent
and the record maps the slot key to that same agent. It does not check whether the agent is still listed: a chat bound to an
agent the owner has since unlisted stays a root for display and keeps its lock
until its next start, which is refused. A forged stamp or an entry for another
agent makes it false. An agent that edits metadata while the gateway runs can
only match an entry the switch wrote for that slot and agent, which is the
conductor the person already chose.

**Start attestation.** At every start of a bound session, the gateway decides in
two steps whether it runs the derived spec.

1. Before the spec is composed, a **candidate** fact is computed from the
   session key: the binding holds, the agent is listed now, the preview is on,
   and the owner's file resolves. The spec composers read the candidate, so they never wait on an
   answer that depends on their own output.
2. After the spec is composed, the shape check runs on the final effective
   spec. Only when it passes is the **attestation** recorded on the live
   provider for that run, in a field the composer sets as an output of the
   start, as it sets `member_dispatch_mounted` for a Bot's conducting worker
   (`mate_worker_conducts.holds_conducting_kit`). Phase 3 names the field on
   each backend's provider.

The attestation is recomputed at every start. If any condition fails for a slot
the record holds, the start is refused with a notice that names the agent and
the failed condition, and the chat stays readable. It never falls back to the
agent's own spec, because a locked conductor chat on its own spec would lose the
ledger mounts and could gain servers the conductor never gets. This is how
unlisting, turning the preview off and deleting the file all take effect: at
the chat's next start.

One case keeps today's path: a stamped session on the configured
`agent.crew_mode_agent` that is not listed and that the record does not hold
runs the agent's own spec, as every custom default does today (section 1,
back-compat). A slot the record holds is refused instead, also when its agent
is still the default, so unlisting an agent that is also the default never moves
a chat that ran as a derived conductor onto the agent's own spec.

The two spec composers read the candidate, never the name:

- `default_crew_servers.with_default_crew_servers` treats a candidate session
  as Crew-owned (`is_custom_agent` false), so it adds neither
  `DEFAULT_CREW_SERVERS` (`kirocrew-core`, `kirocrew-cron`) nor app or edition
  servers. `kirocrew-core` comes from the pure body; `kirocrew-cron` is absent,
  as on `kirocrew-conductor`.
- `kas_engine_subagents.hands_work_to_sessions` takes the session key as well
  as the agent (its one caller, the engine sub-agent mount decision in the same
  module, already holds the key) and answers true for a candidate session, so
  the engine's own sub-agent tool is not mounted, as for the shipped conductor.
- The shape check is the final gate: a composer that added anything fails it,
  and the start is refused instead of widening the session.

**Which predicate each reader uses.** Readers that change how a conductor chat
behaves or is shown read the binding, which is durable and needs no live
provider, so a restored conductor is a root before its next start and its
workers stay under it. Readers that grant an admission or a tool read
`listed_conductor_session`, which also needs the live attestation. A plain tab
that was open on the agent before it was listed has no binding: it stays a plain
chat and keeps its app servers, edition servers and engine sub-agent tool.

**Name lists.** The admission lists differ today: two hold the conductor and its
ledger alias, one holds the conductor and the team lead. A listed agent joins
each as `kirocrew-conductor` would, never as the team lead, and only through
`listed_conductor_session`. A name listed after a session started is not
admitted until that session's next start.

| Reader | Predicate for a listed agent |
|---|---|
| `crew_mode.conductor_agents` | none: listed names, and a listed default, are not in it (section 1) |
| `crew_mode.runs_crew_mode`, `_row_is_root`, `stamp_rows`, `slot_is_crew_mode_root` | binding |
| the lock (`dashboard/chat_api/agent_switch.py`), close (`dashboard/chat_api/conductor_close.py`), pause roots (`crew_pause.py`), return brief (`dashboard/warm_task_brief.py`), fork (`dashboard/chat_fork_conductor.py`), dispatch notice (`dashboard/crew_dispatch_notice.py`), metrics (`metrics/crew_mode.py`), migration roots (`dashboard/crew_mode_migration.py`) | binding, through `slot_is_crew_mode_root` |
| board adoption and the Dashboard block (`dashboard_agentic.py`), self-rename refusal (`dashboard/session_directive_apply_slot.py`) | binding, through `runs_crew_mode` |
| `dashboard/chat_api/agent_switch.py` thread-binding and prior-agent tests | `offered_conductors` for a switch target; binding for the slot itself |
| `acp/default_crew_servers.py` `with_default_crew_servers` (default, app and edition servers) | candidate |
| `acp/kas_engine_subagents.py` `hands_work_to_sessions` | candidate |
| `caller_access.CONDUCTOR_AGENTS` (`_owner_tab_conductor`) | session; every other condition stays, including "no `_created_by`" |
| `tool_approval._CONDUCTOR_OWN_CHILD_AGENTS` (`_conductor_own_child_call`) | session; still needs `agent.conductor_own_child_verbs` and a verified own child |
| `autonudge_selfarm.WAKE_RESET_AGENTS`, read in `autonudge_authz.py`, `dashboard/chat_turn/context_cap.py` and `dashboard/session_directive_apply_slot.py` | session; the set stays as it is and each reader also admits a slot the predicate holds for |
| `dashboard/handlers/remote_dispatch_routes.py` gate 4, `dashboard/chat_turn/tool_approval.py` `_crew_root_own_worker_call` | session (root status alone is not enough) |
| `context_assembly/agent_spec.py` widget-token rule | session |
| `agent_sdk/tool_search.py` `JOB_TOOLS` (tools kept out of deferral) | session; gets the `kirocrew-conductor` row, and the row's token budget test covers it |
| `crew_log/projection_otel_usage.py` agent-kind map | binding; counts as `conductor` |
| `subagent_parts/spawn_allowlists.py` `UNADVERTISED_AGENTS` | listed names join it, so no roster offers them. An explicit spawn is accepted by `subagent_parts/agent_policy.py` `_validate_agent` as any custom agent is and runs the agent's own spec as an ordinary sub-agent, never a conductor (Open question 8) |
| `conductor_board_contract.BOARD_CREW_NAME` | unchanged; a listed conductor uses the same board |

The rule for each row is the same: a bound, attested conductor holds exactly the
tool surface of `kirocrew-conductor`, so admitting it grants nothing new. An
unbound slot gets nothing from a listed name, and a bound slot that is not
attested gets the conductor's narrowing (lock, pause, brief) but no admission.

### 4. Agent creator

In `AgentTemplatesTab.tsx`:

- The create modal gains a **Conductor** switch, shown while conductor mode is
  available and the `custom_conductors` feature preview is on. With it on, the
  modal asks for name, description and (optionally) a model. Copy-from is
  limited to other listed conductors.
- `POST /api/agents/templates` takes `conductor: true`. The handler, under its
  existing owner gate (`_require_owner(request, "agent_templates.create")`),
  writes a spec holding `name`, `description`, `prompt` (empty) and `model` only,
  then appends the name to `agent.conductor_agents` through the owner's config
  write. Both writes happen or neither does; a failed config write removes the
  new file.
- The detail pane of a listed conductor shows:
  - editable: description, model, and the prompt, labelled "Conductor
    instructions (added after the shipped conductor's rules)";
  - read-only, under "What a conductor gets": the tools, the mounted servers,
    the auto-approved verbs and the mapped skills of the derived spec, read from
    the same function the spawn uses so the list cannot drift;
  - read-only, under "Not used while Conductor is on": any `tools`,
    `mcpServers`, `resources` or `hooks` the file holds.
- `PATCH /api/agents/detail/{name}` on a listed conductor refuses `tools` and
  `allowedTools` with a new code, `conductor_spec_fixed` (400), the way it
  refuses `TEMPLATE_READ_ONLY_KEYS` today.
- Turning the switch **on** for an existing template keeps the file and lists
  the name. The pane then shows which of its fields stop being used.
  It also opens the adoption card of section 3 for the chats that already run
  the agent, and the pane keeps a button that reopens that card for chats left
  unticked.
- Turning the switch **off** removes the name from the list. Before saving,
  the creator names the conductor mode chats that run the agent and says they
  will not start again until the agent is listed again (start attestation,
  section 3). Their history stays readable.
- **Delete.** `template_references` (`dashboard/handlers/agent_templates.py`),
  the delete guard, counts `agent.crew_mode_agent` and `agent.conductor_agents`
  as references with their own kind, and also every live or saved conductor
  mode root the binding record maps to the agent. A listed or default conductor,
  or one a binding still names, cannot be deleted while any of those name it. Today the
  guard counts none of them. If the file is gone anyway (removed outside Crew),
  the root's next start fails attestation and is refused with a notice.

**Edits outside the creator.** The owner can also edit `agent.conductor_agents`
in Settings or from a terminal, or turn the preview off, while a listed
conductor root is live. The same rule applies: a running session keeps the
attestation it started with until its turn ends and the session stops; its next
start re-checks and is refused if the agent is no longer listed. The dashboard
shows one notice naming each affected chat. No session is ever wider than
`kirocrew-conductor`, and an unlisted conductor stops running at its next
start, so the owner's edit is a real revocation.

### 5. Root rule after release and handoff

Today the answer depends on whether the slot was reopened (Current state).
The fix makes the live answer match the reopened one: `crew_mode._row_is_root`
stops reading the birth stamp. It keeps its other
clauses (no `parent` edge, not an app's, not remote, Persistent, runs a
conductor) and leaves the creator question to the readings its callers already
make: `stamp_rows` (`creator_of`, which returns `""` for a row whose settled
tree node has no parent) and `slot_is_crew_mode_root` (`_live_creator_of`, the
same reading for a live slot). Both already fall back to `created_by` and the
saved creator when lineage is not settled or the tree never saw the row, so a
row with no tree record behaves as today.

`saved_row_is_root` (closed sessions, read from the metadata line) reaches the
birth stamp today only through `_row_is_root`. The `created_by` clause therefore
moves into `saved_row_is_root` itself, with one exception: a session the seeded
tree holds as a parentless node is a root. Without that move, every closed
worker on a conductor template would read as a saved root, and the
shipped-default migration and the known-roots pass would act on it.

Result, with no change to `session_release` or `session_handoff`:

1. Conductor A creates conductor B. B is A's worker, as today.
2. A (or B) releases B. B's tree node has no parent. B is a root: side panel,
   lock after its next message, listed in the person's sidebar.
3. A hands its workers to B. `_move_tree_edge` hangs each one under B, so
   `stamp_rows` stamps `crew_root = B` on them and they move under B in the
   sidebar and the Crew panel.

`_created_by` stays as it is, because create, fork and memory follow the
creator (`session_handoff` module docstring).

Everything that reads root status changes for B. Each reader and its effect:

| Reader | Effect on a released conductor B | Why it widens nothing |
|---|---|---|
| `crew_mode.stamp_rows`, sidebar and Crew panel | B is listed as a root; its workers move under it | display only |
| `dashboard/chat_api/agent_switch.py` (the lock) | B's agent locks after its next message | narrows what B can do |
| `dashboard/crew_mode_migration.py` `_roots` | B is a migration target | until Phase 2, a key edit moves B like every other root, as today; Phase 2 then limits migration to the old shipped default |
| `crew_pause.py` (pause roots) | Pause all on B holds B's crew | acts only on B's own workers |
| `dashboard/warm_task_brief.py` (brief threads) | B gets the return brief | display only |
| `dashboard/chat_fork_conductor.py` | forking B forks a conductor mode chat | the fork is the person's own chat |
| `dashboard/crew_dispatch_notice.py` | B's new workers get the crew dispatch notice | display only |
| `metrics/crew_mode.py` | B counts as a root | metrics only |
| `dashboard/chat_turn/session_events.py` | B's events carry the root flag | display only |
| `dashboard/chat_api/conductor_close.py` `_conductor_line` | closing B previews and closes the open sessions B still manages, as closing any root does | B manages them after the handoff; a session handed or moved away from B stays open. The close preview lists them before anything closes |
| `dashboard/handlers/remote_dispatch_routes.py` (`crew=` gate 4) | B passes gate 4 | gate 3 still refuses any slot with `_created_by` or `_lineage_minted` (`owner_only`) |
| `dashboard/chat_turn/tool_approval.py` `_crew_root_own_worker_call` | none today. Once `crew_mode.APPROVAL_ROUTING_LIVE` is turned on, B's verified reads of workers handed to it stop prompting, because `_vouched_creator_of` reads the settled tree edge `_move_tree_edge` wrote | intended: B manages those workers after the handoff, and a root's reads of its own crew are what that switch exists to exempt. Phase 1 tests both switch states |

**What B still cannot do.** `_owner_tab_conductor`
(`dashboard/session_control_parts/caller_access.py`) keeps refusing any slot
with `_created_by`, so B does not get the owner-tab session-control admission.
B can send to and close the workers handed to it (the own-child exemption reads
the settled tree through `_vouched_creator_of`), but it can open new workers only
while the global `agent.session_control` opt-in is on, or through its manager.
Whether a released conductor should get its own admission is Open question 7.
This RFC does not change it.

### 6. Migration

`_apply_crew_mode_agent` stops moving chats when the owner edits
`agent.crew_mode_agent`. `crew_mode_migration` keeps one job: when an update
changes the shipped default and the owner never set the key, move roots that
run the previous shipped default. Roots on a listed conductor, on the team lead,
or on the pipeline or security conductors never move.

`crew-mode-conductor.json` records today, in `applied`, "the conductor every
root has been moved onto" (`dashboard/crew_mode_migration.py`
`write_applied`), written only once every root is on it. The new rule cannot
keep that meaning. Phase 2 adds a versioned field beside it,
`shipped_default_applied`, and stops writing `applied`, which stays frozen at
its last value. That keeps the file readable by older code but does not make a
downgrade safe: older code takes its early return in `reconcile` when `applied`
matches its target, and it does not know `agent.conductor_agents`, so roots on
listed conductors would run their own specs there. Closing a chat does not
help: a closed chat keeps its saved stamp, and older code trusts the stamp
alone. Downgrading is therefore unsupported while `conductor-bindings.json`
holds any entry, whatever the list and the preview say; the `kirocrew doctor`
check of section 1 lists those chats, and deleting them clears the entries.
Whether to ship a down-migration instead is Open question 9. A test runs the old
`read_applied` and `reconcile` against a file the new code wrote and pins that
they leave roots where they are. Phase 2's other tests cover: an upgrade with an
owner-edit migration still pending (it is dropped, and the roots stay where
they are), an interrupted shipped-default migration (it finishes), a key set by
the owner (nothing moves), and the key cleared again (nothing moves until the
next shipped-default change).

This changes the behaviour `test_a_changed_conductor_moves_every_idle_root_and_audits_each`
pins, which is a product-shape change (Open question 1).

## Migration plan

Each phase is one PR and can ship or be dropped on its own.

| Phase | What | Exit criteria |
|---|---|---|
| 0 | This RFC, plus a decision entry once accepted. | Merged with `status: accepted`. |
| 1 | Root rule (section 5). Independent of the rest; filed as the bug [#49103](https://github.com/kirodotdev/KiroCrew/issues/49103). | A test creates A -> B on `kirocrew-conductor`, releases B, hands A's worker W to B, and asserts `B.crew_mode_root` and `W.crew_root == B`. A released non-conductor stays a plain row. `_owner_tab_conductor` still refuses B. `crew=` from B still answers `owner_only`. Pause all on B pauses W and nothing outside B's crew. With `APPROVAL_ROUTING_LIVE` forced on in a test, B's read of W is exempt; off, it prompts. The live answer equals the reopened answer for the same slot. A closed, unreleased worker on a conductor template is still not a saved root. Closing B previews W and closes it; a worker moved from B to another session stays open. |
| 2 | Default applies to new chats only (section 6). Blocked on Open question 1. | Editing `agent.crew_mode_agent` moves no live root. A shipped-default change with the key unset still moves roots on the old default, and only those. The four state-file transitions in section 6 pass after a restart. |
| 3 | **Blocked on Open question 3.** Opens with the seam probe (section 3), its verdict recorded here. Then the `agent.conductor_agents` key, loader validation, `crew_mode.offered_conductors` set, the binding record and both predicates, derived spec and shape check (sections 1 and 3), behind the `custom_conductors` preview. | A listed agent's effective spec equals `kirocrew-conductor`'s except `name`, `description`, `model` and the appended prompt (byte test on both backends). A listed agent whose file adds `fs_write`, a server or a hook starts without them. A crewmate, app agent or shipped name in the list is refused with its reason. Removing a name from the list, turning the preview off, or deleting the file while its root is live refuses that root's next start with one notice, and never starts it on its own spec. A listed conductor's effective spec on both backends has no `kirocrew-cron`, no app or edition server and no engine sub-agent tool. A plain tab that was open on the agent before it was listed stays a plain chat, keeps its app servers, edition servers and engine sub-agent tool, does not adopt the board, and fails `crew=` with `conductor_mode_only`. After a gateway restart, before any turn, and after a provider teardown, a listed conductor is still a root for display, the lock and close (by its binding), and its workers stay under it; `crew=`, the owner-tab admission and the own-child exemption refuse it until its next start attests. A listed agent that is also the default, unlisted after its chat was bound, has that chat's next start refused: it never starts on the agent's own spec. A chat the record never held on an unlisted custom default still runs its own spec, as today. An unstamped tab and an ordinary sub-agent on a listed agent that is also the default stay plain. A slot bound to listed conductor A whose saved metadata is edited to name listed conductor B is not a candidate; nor is a slot moved from A to `kirocrew-conductor` whose metadata is then edited back to A; nor a slot whose create was interrupted between the entry write and the stamp write (restart test after each write); a delete whose entry removal fails leaves the chat in place; a slot stamped A with no entry is refused at start, not run on its own spec; a closed chat keeps its entry across a restart. A switch away from a bound listed default interrupted after the `leaving` mark, followed by unlisting the agent, still refuses the chat and never starts it on its own spec. A tab whose saved metadata is forged to name agent X and a stamp before X is listed gets no entry when X is listed unless the owner ticks it on the adoption card; a genuine custom-default conductor chat the owner ticks is bound. A recycled slot key gets no entry through any history-removal path. A Slack conductor thread and a headless conductor chat on a listed default start on the derived spec with a binding and an attestation. An unlisted, still-bound chat stays a root with its lock until its next start, which is refused. The binding record's READONLY disposition passes `test/test_sandbox_governance_mask.py`, and a deleted session's entry is removed. The doctor check warns for an unlisted custom default with no `kirocrew-work` mount and for one with no `kirocrew-dashboard` mount, and stays quiet when both are present. |
| 4 | Name lists (section 3 table). Needs phase 3. The `UNADVERTISED_AGENTS` row is blocked on Open question 8. | Each listed row admits an attested listed agent and refuses the same name on its own spec; a test per list. A plain tab and an ordinary sub-agent on a listed agent can rename themselves, get no conductor Dashboard block (`dashboard_agentic.py` `root_session_dashboard_block`), no widget token, no wake-reset treatment and no `JOB_TOOLS` conductor row. An explicit spawn of a listed name behaves as Open question 8 decides, on both backends. |
| 5 | Composer menu (section 2). Needs phase 3. | With one listed conductor, a new chat's chip offers two conductors, also when the listed one is the default; picking the second starts conductor mode on it; the lock holds after the first message; the mid-chat bolt turns on the default. |
| 6 | Agent creator (section 4). Needs phase 3. | Create with the switch on writes the spec and the list entry together; PATCH of `tools` on a listed conductor answers `conductor_spec_fixed`; switch off with a live root names that chat, and its next start is refused; deleting a listed, default or kept conductor is refused by `template_references`; the read-only lists match the spawn's derived spec. |
| 7 | Preview graduates. | Maintainer decision. |

## Backward compatibility

- An install with no `agent.conductor_agents` behaves as today in phases 3 to 6.
- A custom `agent.crew_mode_agent` keeps its own spec until listed (section 1).
- Phase 2 changes what an edit of `agent.crew_mode_agent` does to live chats.
  That is the intended fix, and it needs the decision in Open question 1.
- Phase 1 makes released conductor chats into roots, with every effect in the
  section 5 table, and moves workers handed to them under them. Only rows that
  were released, or handed to a released conductor, change.
- Persisted formats: the new config key is additive and the new
  `conductor-bindings.json` record is gateway-owned. The slot stamp
  (`crew_mode_agent` on the slot) keeps its spelling, but for a listed agent it
  decides nothing without a binding, while older code trusts it alone; that is
  why a downgrade with bindings is unsupported (section 6). `crew-mode-conductor.json`
  gains a versioned field and freezes `applied`; a downgrade while
  `conductor-bindings.json` holds any entry is unsupported (section 6).

## Security considerations

- **Who sets the flag.** The flag is an entry in the owner's `config.json`. That
  file is refused to agents' file tools (`security/paths_lists.py`,
  `_WRITE_PROTECTED_HOME_PATHS`) and sealed read-only in the sandbox
  (`sandbox_precreate.py`, `_CREW_PRECREATE_READONLY_FILE_LEAVES`;
  `sandbox_leaves.py`, `_CREW_READONLY_LEAVES`; decision
  `2026-11-20-agents-ask-before-changing-gateway-trusted-files.md`). The
  dashboard writes it only from owner-gated routes. A Bot, an app or an agent
  cannot list itself or another agent. `propose_change` gets no kind that edits
  this key in v1.
- **No trust bit in the agent's own file.** An agent JSON carries no conductor
  field, wherever it lives (kiro-cli's agents tree, a project's `.kiro/agents`, a
  package). A file that another tool installs cannot make itself a conductor, and
  the argument does not depend on which agents trees are sealed. The owner's
  file contributes only description, model and prompt text.
- **Nothing wider than the shipped conductor.** Conductor status for a listed
  name comes from the start attestation, never from the name alone, and a failed
  attestation refuses the start instead of falling back. The derived spec is the shipped
  conductor's body through the same governance ceiling (`_governed_grants`).
  The name lists admit a listed agent only on that spec, checked on the running
  session, not on the name.
- **The owner's prompt.** It is text the owner wrote, placed after the ledger
  contract. It can ask the conductor to do things, as any prompt can. It cannot
  add a tool, a mount or an approval. The 16 KB cap bounds context cost.
- **Roots.** Section 5 lists every reader of root status. None admits a
  released conductor to session control or remote dispatch:
  `_owner_tab_conductor` and remote dispatch gate 3 both refuse any slot with
  `_created_by`. The one approval effect is `_crew_root_own_worker_call`, which
  is inert while `crew_mode.APPROVAL_ROUTING_LIVE` is `False`; once that switch
  is on, B's reads of workers handed to it are exempt, as for any root's own
  crew. The RFC adds no path that sets that flag. A worker that releases itself and runs a conductor becomes a root
  in the person's own sidebar, which makes it more visible to the person.
- **Bots.** A Bot's own conductor (`kirocrew-mate-conductor`) is out of scope.
  The loader refuses a Bot's name in the list.

## Alternatives considered

| Alternative | Why not |
|---|---|
| Keep one global key and make the migration skip roots on other conductors. | Fixes Problem 1 only. Two custom conductors still cannot coexist, and a custom conductor still re-implements the spec. |
| A `"conductor": true` field in the agent JSON. | Puts a trust bit in a file other tools install and that kiro-cli may validate. The owner's config is already the trusted place for such a choice. |
| Let a custom conductor keep its own tools and servers, and only check that the ledger tools are present. | Widens the conductor beyond what decision 2026-11-04 allows, and makes every name-list admission a security review of each owner's spec. |
| A conductor per sidebar folder (#18335, `rfc-folder-conductor.md`). | Answers "which conductor owns this folder", not "which conductor runs this goal". It can read `agent.conductor_agents` later to offer a listed conductor for a folder. |
| Worker profiles only (#47375). | Customises the workers and adds repo rules to the conductor prompt. It does not give a crew a second conductor, and it leaves Problem 1 and Problem 4 as they are. The two RFCs compose. |
| List conductors in the normal agent picker (#35806). | Contradicts decision 2026-10-27, which makes conductor mode the way onto a conductor. |

## Interaction with recorded decisions

- `2026-10-27-crew-mode-is-a-composer-switch-to-the-conductor-template.md`:
  **extended**, not superseded. Conductor mode stays a composer switch onto a
  conductor template with a stamp and a lock. "The conductor template named by
  `agent.crew_mode_agent`" becomes "a conductor template the chat picks, by
  default the one `agent.crew_mode_agent` names". A decision entry recording
  that extension is part of phase 0.
- `2026-11-15-conductor-mode-runs-on-the-conductor-by-default.md`: kept. The
  default stays `kirocrew-conductor` when the key is unset.
- `2026-11-04-conductors-stay-simple-and-new-abilities-go-to-workers.md`: kept.
  A custom conductor gets no user servers and no user skills. Binding conductor
  mode to owner-defined agents at all is the "explicit owner decision" that entry
  asks for (Open question 3).
- `2026-11-22-a-bots-owner-can-let-its-workers-conduct.md`: kept, and the
  precedent. It already supersedes 2026-11-04 in part, for a Bot's conducting
  worker, behind an owner-only switch that is off by default and that the Bot
  cannot change. This RFC follows the same shape: an owner-only list, empty by
  default, and admission read off what the running session took at start
  (`mate_worker_conducts.py` `holds_conducting_kit`).
- `2026-11-14-a-new-chat-can-leave-a-default-agent-conductor-before-its-first-message.md`,
  `2026-11-17-active-conductor-mode-uses-one-bolt.md` and
  `2026-12-05-the-input-box-conductor-mode-switch-is-a-bolt-alone.md` (which
  supersedes 2026-11-17 in part): kept. The menu sits on the new-chat chip, which
  keeps its text label under both.

## Open questions

| # | Question | Proposed default |
|---|---|---|
| 1 | May an owner's edit of `agent.crew_mode_agent` stop moving live roots (section 6)? It reverses the behaviour `test_a_changed_conductor_moves_every_idle_root_and_audits_each` pins. | Yes: new chats only, as the setting's help text says. The migration keeps shipped-default changes. |
| 2 | May a listed conductor map named skills of its own (read-only documents, such as a release runbook)? | No in v1, per decision 2026-11-04. Open issue [#48827](https://github.com/kirodotdev/KiroCrew/issues/48827) and its pull request [#48907](https://github.com/kirodotdev/KiroCrew/pull/48907) propose operator skills for the team-lead agent; if a maintainer accepts that, a listed conductor should follow the same rule. |
| 3 | Is a custom conductor an acceptable binding of conductor mode to custom agents under decision 2026-11-04? | Yes, because the derived spec keeps the conductor's capability set fixed; only the prompt is the owner's. Needs the owner decision that entry names. |
| 4 | Should the mid-chat bolt offer the conductor menu too? | No in v1, to keep the 2026-12-05 bolt-alone decision. |
| 5 | Should Slack conductor threads and `kirocrew chat --headless` take a `conductor=` argument? | Later, once the menu ships. |
| 6 | Does phase 1 need its own issue as a T1 bug (a released conductor is a root only after its slot is reopened), separate from this RFC? | Yes; filed as [#49103](https://github.com/kirodotdev/KiroCrew/issues/49103), and it can ship without the rest. |
| 7 | Should a released conductor that is now a root get the owner-tab session-control admission (`_owner_tab_conductor`), so it can open workers without the global `agent.session_control` opt-in? | No in this RFC. It moves a trust boundary and needs its own design. |
| 8 | May a conductor or worker spawn a listed conductor by name as a sub-agent? | Yes, as an ordinary sub-agent on the agent's own spec, never as a conductor; not offered in any roster. A child conductor of a listed kind through `work_dispatch` is later work. |
| 9 | Should Phase 3 ship a down-migration that converts or deletes bound chats so an install can downgrade? | No in v1: downgrade is unsupported while bindings exist, and the doctor lists them. |
