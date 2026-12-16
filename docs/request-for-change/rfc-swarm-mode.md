---
title: Swarm mode -- a chat mode, beside Conductor mode, that starts and facilitates a free-mode swarm on one objective, with research mode as one additional run style
status: draft
revision: v18
author: vishwanath-gowda
created: 2026-12-15
last-audited: 2026-12-15
audited-at: df290b74f1
doc-pr: 54420
implementation-prs: []
tracking-issues: [53112]
supersedes: []
superseded-by: []
---

# RFC: Swarm mode

- Status: draft. Nothing is proposed for merge and nothing is decided by a maintainer.
  A prototype exists on an unpublished branch; it is evidence for this design, not a
  shipped change. This RFC lands first in an RFC-only pull request; an implementation
  pull request follows only after a maintainer records the decision (section 12), as
  the README's governance rule for a product-shape change asks.
- Code references in the text are a symbol and its file; Appendix A gives the line of
  each at `df290b74f1`, inside a fenced block so the line numbers stay out of prose.
- Related records:
  - [rfc-conductor-work-ledger.md](rfc-conductor-work-ledger.md) and
    [rfc-conductor-default-patrol.md](rfc-conductor-default-patrol.md): Conductor mode's
    ledger and patrol. Swarm mode uses neither and changes neither (5.1, 5.12).
  - [2026-10-27 Crew Mode is a composer switch to the conductor template](../decisions/2026-10-27-crew-mode-is-a-composer-switch-to-the-conductor-template.md),
    amended in part by [2026-10-29 Crew Mode ships behind a default-off Feature Preview](../decisions/2026-10-29-crew-mode-ships-behind-a-default-off-feature-preview.md)
    and [2026-11-04 Ultra Mode pauses its crew and runs on the team lead](../decisions/2026-11-04-ultra-mode-pauses-its-crew-and-runs-on-the-team-lead.md).
    Swarm mode gets its own switch beside that one and leaves it as it is; a new
    decision adds the second mode (section 12).
  - [2026-11-04 Conductors stay simple](../decisions/2026-11-04-conductors-stay-simple-and-new-abilities-go-to-workers.md),
    amended in part by [2026-11-08 A Bot chat does not announce inherited skills](../decisions/2026-11-08-a-bot-chat-does-not-announce-inherited-skills.md).
    It is about conductors. Swarm mode is not one, so the decision does not govern the
    facilitator by itself; section 12 asks for an explicit decision that applies the
    same rule to it.
  - [2026-11-24 A conductor gets the engine's sub-agents](../decisions/2026-11-24-a-conductor-gets-the-engines-sub-agents-under-the-kas-subagents-preview.md).
    The facilitator does not get them (section 5.1).

## 1. Summary

Swarm mode is a second chat mode beside Conductor mode. The person states an open
objective; the chat, run by a facilitator agent, helps them write a brief of the
objective and its limits; once the person presses Start, a group of identical member
sessions works the objective through a shared board of threads, versioned findings
and proposals, and stops when a recorded completion rule accepts a proposal, the
best-effort budget or the time limit is reached, or the person stops it.

The default run style is **free mode**: Kiro Crew provides only the environment and
its guardrails, and the members organize themselves for each objective, deciding
what to work on, which roles to take, when to propose, endorse or challenge, and
whether to bring in more members within the cap. A second style, **research mode**,
adds an independent verification step and person-approved recruiting for objectives
that need a checked deliverable (5.13). The facilitator picks the style for each
objective and writes the pick and its reason in the brief; the person can change it
before Start.

## 2. Motivation

Some problems are frontier problems: nobody knows the answer or the path to it, and
progress comes from exploring several contrasting ideas side by side and weighing
them against each other until the strongest survives. Conductor mode does not fit
these. It splits a goal into work items up front and checks each against an
acceptance bar, which works when the pieces are known before the work starts.

In Kiro Crew today a person has these ways to attack such a problem, and each costs
them:

- **A Conductor mode run with the ideas split up front.** The person (or the
  conductor) has to guess the contrasting directions before any evidence exists.
  Workers have no shared workspace and do not see sibling findings on their own; the
  conductor or the person must read each report and relay it, so an idea is
  challenged only when someone carries the challenge across.
- **A Conductor mode worker debate** (the goal-conductor skill's
  `references/worker-debate.md`). Workers can argue in shared files, but only once the
  conductor sets the debate up, assigns proposer and critic roles, relays every round
  and rules. The roles are fixed before the evidence, and every exchange costs a
  conductor turn.
- **Several plain chats, compared by hand**, or the `llm-council` and `best-of-n`
  skills, which run independent attempts and compare them once at the end. The
  attempts never react to each other's findings while they work.
- **Re-running rounds themselves.** The person runs a round, reads the results,
  writes the next round's prompts with what was learned, and repeats. Every round
  waits on them, and the stopping point is whenever they run out of time.

In all of these the person or a conductor is the coordinator: they move findings
between agents, notice when one idea undercuts another, and decide when the problem
is answered.

Free mode removes the coordinator. A frontier problem has no known split, so any
structure set before the work starts (roles, stages, a plan) is a guess made before
the evidence exists. In free mode the structure comes from the members, for each
objective: they find the contrasting ideas, take them up, challenge each other on the
board and decide together when one has won. Kiro Crew keeps only what makes that safe
to run unattended: identical members, a shared board, wakes, the limits and the
completion rule.

## 3. Goals and non-goals

Goals:

1. A person can start a free-mode swarm on one objective from a new chat and talk only
   to the facilitator while it runs.
2. Members organize themselves peer to peer through a shared board: no role list, no
   plan and no stages are set for them.
3. Kiro Crew enforces only the infrastructure: identical members, the member cap, the
   best-effort budget, the time limit, the allowed tools, approvals, Stop and the
   completion rule.
4. Research mode is available, in the same Swarm mode, for an objective that needs a
   verified deliverable (5.13).
5. Conductor mode's behavior does not change: each shared piece is reused exactly as
   it is, or Swarm mode gets its own construct beside it (5.12).

Non-goals:

- A fixed role list, a team object, a supervisor or a planner for members, in either
  run style.
- Swarms across machines or remote crews.
- Bot members (5.8; future work, section 11).
- Any change to Conductor mode's behavior, contracts or tool surface (5.12).
- Merging Swarm mode's constructs with Conductor mode's (later work, section 11).

## 4. Alternatives considered (within Kiro Crew)

| Alternative | Why not |
|---|---|
| Extend Conductor mode with a shared board | The conductor would still split the work and judge items; the swarm's value is that members choose the split from evidence. A board bolted onto Conductor mode either keeps the conductor as coordinator or changes Conductor mode's contract for every user. |
| Worker debate as the default | Roles (proposer, critic) are fixed up front and every round is conductor-relayed and conductor-ruled. Swarm mode keeps peer-to-peer talk, members' own roles and a recorded completion rule instead of a ruling. |
| `llm-council` / `best-of-n` | Independent attempts compared once at the end; no member revises its idea when another finds something. Good for a fixed answer set, not for a frontier problem. |
| Several plain chats, or iterative Conductor rounds run by the person | The person is the coordinator and the bottleneck (section 2). |
| A custom conductor template with a swarm prompt | Gets a prompt in but no board, no wake on change, no completion rule and no enforced budget, and it would be a conductor, which this mode is not. |

## 5. Design

**Run styles.** A swarm can be organized in many ways: at one end the members
organize themselves (free mode); then a staged process the run follows (structured,
here research mode); then designated roles and responsibilities, where each member
is given a fixed job; and other team shapes. This RFC is designed around free mode:
its full design, guardrails and tests are for free mode. Research mode is the one
additional style supported from the start, kept to what differs (5.13). Other
patterns can be added later as more styles (section 11). Every Swarm mode run has one
style, set in its brief.

- **Free mode** (the default, and what 5.1 to 5.12 describe): the self-organizing
  swarm. Kiro Crew provides identical members with one prompt, the board, wakes, the
  member cap, the best-effort budget, the time limit, the allowed tools, Stop and the
  completion rule. Members decide everything else, including whether to bring in
  more members within the cap. An accepted proposal ends the run.
- **Research mode** (5.13): the same board, guardrails and completion rule, plus two
  steps for an objective that needs a checked result. An accepted proposal is
  re-checked by an independent checker before the run ends, and only the person can
  add a member after Start.

**How the facilitator picks.** For each objective the facilitator weighs what the
answer has to be:

- an open frontier question, where the value is in contrasting ideas tried and
  weighed against each other and the members' own judgment is the bar: **free
  mode**;
- a question whose answer is a deliverable that must hold up to a re-check against
  its sources (a factual report, a claim someone will act on), or where the person
  wants to approve every added member: **research mode**.

The brief states the pick and a one-line reason ("Style: free: an open design question
with several competing approaches"). The person sees it before Start and can change it
by editing the brief, like any other line. The style is fixed at Start.

### 5.1 A mode of its own beside Conductor mode

Swarm mode is its own chat mode. Turning it on runs the chat on the facilitator agent,
`kirocrew-swarm`. The facilitator is not a conductor: it does not split a goal into
items, assign work or judge items against acceptance bars.

The design changes no Conductor mode behavior. Each piece Conductor mode owns is
either reused exactly as it is, or Swarm mode gets its own construct beside it. Where
a swarm construct needs a call from a shared site, the call is an added line whose
result is unchanged for every chat that is not a Swarm mode chat; 5.12 lists each
piece and which of the two applies. Merging duplicate constructs is later work
(section 11).

**Classification.** `crew_mode.CONDUCTOR_TEMPLATES` (`crew_mode.py`),
`crew_mode.conductor_agents()` and every predicate built on them stay as they are at
df290b7: `stamp_for_switch`, `runs_crew_mode`, `_row_is_root`, `slot_is_crew_mode_root`,
the lock (`agent_switch._crew_mode_lock_refusal`), the migration
(`crew_mode_migration._roots`, `_closed_roots`) and every caller of them. The
facilitator is in none of them, so a Swarm mode chat is not a Conductor mode root to
any of that code: it does not pass remote dispatch's root check
(`remote_dispatch_routes.py`), is not adopted onto a conductor goal board and gets no
conductor dashboard block (`dashboard_agentic.py`), is not counted in Conductor mode
metrics, gets no conductor widget pointer, engine sub-agents, tool-search or per-tool
limit exemption, worker guidance or return brief, and is never migrated onto the
configured conductor.

Swarm mode gets its own module, `kiro_crew.swarm_mode`, with:

- `SWARM_TEMPLATES`: the facilitator.
- its own stamp field, `swarm_mode_stamp`, and `runs_swarm_mode` /
  `slot_is_swarm_root`, which read only that set and that stamp.
- `swarm_member_keys(root)`: the member sessions the run's board names (5.3), read
  only by swarm code (the hold, the wake path and the Swarm panel).

| Need | Conductor mode construct | Swarm mode construct | Shared site touched |
|---|---|---|---|
| Is this chat a root of the mode | `runs_crew_mode`, `_row_is_root` | `runs_swarm_mode`, `slot_is_swarm_root` | none |
| Where members appear in the person's lists | Conductor mode root tree and its `crew_root` stamps | none: members are created by the facilitator, so they carry the `created_by` stamp and nest under the Swarm mode chat like any agent-created session, as at df290b7. After a restart a session nests there only through a gateway-written spawn edge (`_record_spawn`, best-effort); an empty session from an interrupted dispatch (5.3 step 4) may restore at the top level. Nesting is display only and never decides membership | none |
| Leave the agent out of a plain chat's picker | catalog `conductor_agents` field, client `isConductorAgent` | catalog `swarm_agents` field (new), client `isSwarmAgent` | additive: the picker also drops `swarm_agents`; the facilitator is a new agent, so no list a conductor chat shows today changes |
| Lock after the first message | `_crew_mode_lock_refusal` | `_swarm_mode_lock_refusal` | additive: the switch handler calls it first; it returns nothing for a chat that is not a Swarm mode root |
| Turned-on metric | `crew_turned_on` | `swarm_turned_on` | additive: one more count |
| Fork drops the mode | `chat_fork_conductor` | swarm fork strip | additive: a fork of a Swarm mode chat is a plain chat; other forks are unchanged |
| Who may create sessions | `create_session`'s session-control gate with the conductor bypass (`_conductor_bypass`) | the same gate, reused as is; the facilitator is an ordinary caller under it (5.3a) | none: `_conductor_bypass` and `_dispatch_bypass` are not edited or widened |
| Own-child send and close without a prompt | `tool_approval._CONDUCTOR_OWN_CHILD_AGENTS` | none: the facilitator spec has no `session_send` or `session_close`; members are woken by Kiro Crew (5.6) and closed by Kiro Crew at the end (5.7) | none |
| Agent install | conductor installer and its `conductor_held` ceiling sync | swarm installer for the facilitator and member specs | none: a swarm install failure never touches `conductor_held` |

**Mode switch.** The composer gets a separate Swarm mode chip and a separate switch
module, `swarmModeSwitch.ts`, beside `crewModeSwitch.ts`, which is not edited. The
composer dock renders the Swarm chip only when the gateway's catalog lists
`swarm_agents`. The chip is behind a default-off Feature Preview, `swarm_mode`, added
to both lists that must agree: `FEATURE_PREVIEW_FLAGS` (`config/sections_dashboard.py`)
and the `mc-preview-<name>` keys in `website/src/utils/previewFlags.ts`, which
`test/test_feature_previews_config.py` pins equal. This follows the precedent of the
2026-10-29 decision for Conductor mode.

**Side panel.** A Swarm mode chat gets its own Swarm panel. `ConductorModeCrewPanel`
is not edited; the side-panel host gains one added branch that renders the Swarm panel
for a Swarm mode root and is unchanged for every other chat. The Swarm panel reuses
only the visual session-row component, with swarm callbacks. The Board's existing
actions call conductor-root routes (`/crew-workers/{worker}/approve` and `/steer`,
`dashboard/handlers/crew_workers.py`), which check `_root_row` and `_tree_workers` and so
refuse a Swarm mode root; the Swarm panel does not call them. Instead:

- **Approve:** the generic per-slot route on the member's own slot,
  `POST /api/chat/slots/{slot}/approve` (`dashboard/routes/sessions.py`), as it is,
  offered only for a member the board names.
- **Steer:** the row's open action opens the member's own chat, where the person
  types through the ordinary send path as for any session of theirs. There is no
  swarm steer route. A message typed into a held member waits as an owed turn (5.4).

The facilitator never decides a member's approval; members' approvals follow the
person's own rules. Pause all (`crew_pause`) does not apply to a Swarm mode chat,
since it is not a Conductor mode root; the Swarm panel's Pause and Stop use the swarm
hold (5.4).

**Not used.** Swarm mode does not use the work ledger, its patrol or its wake on
report, which wake a conductor (`ledger_wake.py`). Membership, member questions and
member state live on the swarm board (5.3), and wakes come from the swarm's own wake
path (5.6) and run timer (5.7).

**The facilitator agent.** Built by its own installer, with its own charter. Its
spec is an allowlist, and it is written out in full rather than derived from the
default agent config (`build_agent_config()`), so it carries no default or edition
MCP server. `tools` lists exactly the verbs below and `mcpServers` lists exactly
`kirocrew-core` and `kirocrew-swarm-board`. How the list takes effect is set out in
"Making an allowlist hold" below.

| Verb | Auto-approved (`allowedTools`) | Why, and why the approval setting is safe |
|---|---|---|
| `fs_read`, `web_fetch` | yes | read what the person points at while drafting the brief |
| `@kirocrew-core/skill_search`, `@kirocrew-core/skill_fetch` | yes | read the `swarm-facilitator` skill, which the installer maps into the spec's `resources` with `skill_resources.map_prompt_skills`, as the other root installers do, so the skill can be found |
| `@kirocrew-swarm-board/swarm_start` | yes | records a `proposed` brief only; nothing runs until the person presses Start (5.3) |
| `@kirocrew-swarm-board/swarm_status` | yes | reads the board and adds a note, which members read as data (5.6) |
| `@kirocrew-swarm-board/swarm_stop` | no | ends the run, which cannot be undone, so it asks under the person's approval rules; the Swarm panel's Stop and the run timer are the authoritative stops |

The facilitator is the person's assistant, not a supervisor: it helps write the
objective and limits, records the brief, watches the board, relays questions and
reports. It never assigns work or roles, plans the run, or opens members; Kiro Crew's
swarm dispatcher opens them (5.3). So one Start opens the whole planned cohort, and a
member's ask is read and relayed, with no approval card. Everything else is not mounted: no `execute_bash` (a shell
could start sessions through Kiro Crew's CLI), no file-writing tool, no built-in
`session` group, no `@kirocrew-dashboard` verb (so none of `session_create`,
`session_send`, `session_broadcast`, `session_fork`, `session_continue`,
`session_retry`, `session_adopt`, `session_handoff`, `session_stop`, `session_close`,
`work_dispatch`), no other `@kirocrew-core` verb (so none of `task_run`,
`workflow_run`, `workflow_rerun_subtree`, `spawn_run`, the monitor verbs), and no
`@kirocrew-cron`, `@kirocrew-work` or `@kirocrew-mate`. It talks to the person in
its own chat.

**Making an allowlist hold.** At df290b7 a `tools` entry `@server/tool` mounts the
whole server (`agent_sdk/mcp_refs.py`, `parse_tools_refs`). For Kiro Crew's own
managed servers it narrows the server to the named tools only when the spec sets
`managedToolPolicy.honourToolRefs: true` and every ref to that server names one tool;
the server then refuses any other call, in the shared dispatcher, by session
(`rejected_not_included`, `mcp_shared_dispatch.py`; the include list is built in
`dashboard/handlers/sessions_parts/tool_policy.py` for `INCLUDE_LIST_SERVERS`).

**Which harnesses honour per-tool refs.** Exactly two backends at df290b7: Kiro CLI
(`ACP_BACKEND_KIRO`, the empty id) and KAS (`ACP_BACKEND_KAS`), both in
`agent_sdk/backends.py`. KAS is the default (`DEFAULT_ACP_BACKEND`), and a Kiro CLI
pick already runs on KAS once kiro-cli's v3 engine is confirmed
(`KIRO_SELECTION_BACKEND`). On these two a per-tool grant is not widened; on Claude
Code, Codex and the other mirrored harnesses, naming one tool of `kirocrew-core`
mounts the whole server (`src/kiro_crew/docs/agent-spec-fields.md`). This RFC calls
the two "ref-honouring backends". So, for the facilitator and both member specs:

- **The opt-in.** Each spec sets `honourToolRefs: true` and names Kiro Crew servers
  only as `@server/tool` refs: no bare `@server`, no `*` and no glob. Only the
  facilitator names `kirocrew-core`, and only as `@kirocrew-core/skill_search` and
  `@kirocrew-core/skill_fetch`. A member spec does not name `kirocrew-core` at all;
  it names only `@kirocrew-swarm-board/swarm_read` and `swarm_post`.
- **The new server joins the include list.** `kirocrew-swarm-board` is added to
  `OPT_IN_BIN_MCP_SERVERS` (`mcp_cleanup.py`), which feeds `KIROCREW_BIN_MCP_SERVERS`
  and so `INCLUDE_LIST_SERVERS`, with its `opt_in` entry in `agent._MANAGED_MCP_SERVERS`
  as the ratchet test there requires. This is additive: a new name, and every spec
  that names none of it gets the answer it gets at df290b7.
- **The server checks the role too.** Every `kirocrew-swarm-board` verb is checked in
  the gateway against the board: the facilitator verbs answer only the run's
  facilitator session, the member verbs only a session the board names as a member,
  and every other caller gets `not_a_swarm`. So even a whole-server mount cannot
  cross the role line.
- **Ref-honouring backends only, with no failover.** The facilitator, members and
  checker run only on a ref-honouring backend, checked in swarm-only code at three
  points, and a session never fails over off one.
  - **What is checked: the resolved backend, a runtime id.** The stored pick on the
    slot, `slot.backend` (`dashboard/state_parts/slot_session.py`), is never compared
    directly. It uses the config spelling: `"kiro"` is a Kiro CLI pick
    (`STORED_BACKEND_KIRO`), and `""` means no pick, in which case the slot runs
    the configured `agent.acp_backend`, which may be Claude Code or Codex. A
    session's resolved backend is:
    - with a live session, the backend it actually runs on:
      `state.sessions.get_provider(...).capabilities.backend`. This is the reader
      `_live_session_off_slot_backend` already uses
      (`dashboard/chat_turn/model_fallback.py`). A live provider with no
      `capabilities`, or whose `capabilities` names no backend, fails closed: the
      turn or the dispatch is refused with that reason, where
      `_live_session_off_slot_backend` leaves such a session alone.
    - before a session is live: for a slot with a pick,
      `resolve_selected_backend(backend_from_stored(slot.backend))`
      (`agent_sdk/backends.py`); for a slot with no pick, the configured
      `agent.acp_backend` as `KiroCrewConfig.load()` returns it, already passed
      through the same gate.
    The accepted values are exactly the runtime ids `""` (`ACP_BACKEND_KIRO`) and
    `"kas"` (`ACP_BACKEND_KAS`). They are compared only after resolution, so a stored
    `"kiro"` passes as Kiro CLI, and a stored `""` passes only when the configured
    backend resolves to one of the two. `SessionCapabilities` says nothing above the
    boundary may branch on `backend` (`agent_sdk/capabilities.py`); this gate is a
    named exception, as `_live_session_off_slot_backend` already is, because the
    property it needs (per-tool refs honoured and per-frame credits streamed) has no
    capability field at df290b7. Adding such a field would be a change to every
    backend's capabilities, so it is not done here; a backend that later honours
    per-tool refs needs one swarm-side edit to join the two ids.
  - **Start** refuses the run unless the facilitator's resolved backend is accepted.
  - **The swarm dispatcher** calls `create_session` in process with `backend=` set to the
    facilitator's resolved backend, a runtime id (`create_session` stores it with
    `backend_to_stored`, so a Kiro CLI member's slot holds `"kiro"`). It never goes
    through the session control route's resolver, `_requested_backend`
    (`dashboard/messaging_api/spawn.py`, used by
    `dashboard/handlers/session_control.py`), which is where `agent.acp_failover`
    moves a create to the next chain member. If that backend cannot start
    (`acp_failover_chain.can_start` on `probe_backend`), the dispatch is refused, the
    slot stays `planned`, and the Swarm panel says why. No session is created
    elsewhere.
  - **Every turn** of a swarm session passes the added dispatch-gate check (5.4),
    which also refuses the turn, with an error naming the backend, when the slot's
    resolved backend is not accepted (for example after a person switched it in the
    member's own chat). The turn ends with that error; nothing runs on the other
    backend.
  The runtime hop of `agent.acp_failover` (`acp_failover_chain.take_runtime_hop`)
  applies to sub-agent runs, which no swarm spec can start (5.10). Neither the
  resolver nor the failover chain is edited, so Conductor mode failover is unchanged.
- **Not a custom agent.** The three specs are in `agent_files.OWNED_KIRO_AGENT_FILES`
  (5.12), so `default_crew_servers.is_custom_agent` is false for them and the custom
  agent default servers, `kirocrew-core` and `kirocrew-cron` whole
  (`DEFAULT_CREW_SERVERS`), are never added.
- **The test checks what a session gets.** P1 checks the effective spec from
  `default_crew_servers.session_spec_on` and the policy answer for each of the three
  specs, not only the spec file. It also calls `task_run` as the facilitator, and
  `swarm_start` and `swarm_stop` as a member, and expects each to be refused.

**The swarm server.** The swarm tools live on a new MCP server, `kirocrew-swarm-board`
(named apart from the `kirocrew-swarm` agent so grants, logs and audits are not
ambiguous), mounted only on the facilitator and the member specs (5.10). `kirocrew-work` and
`work_dispatch` are not edited, so no conductor or Conductor mode worker is shown a
new tool or field. The facilitator's verbs are `swarm_start`, `swarm_status` and
`swarm_stop`; a member's are `swarm_read` and `swarm_post`. No agent verb opens a
member: the swarm dispatcher, swarm-only gateway code, opens every planned slot
(5.3, 5.3a).

### 5.2 Kiro Crew decides, the members decide

In free mode Kiro Crew decides only the environment and its limits; the person sets
the limits in the brief, and the members decide everything else.

| Kiro Crew decides | The members decide |
|---|---|
| The member cap and members at start, from the brief | What to work on, whether to specialize, which roles to take |
| One identical starting prompt, model and tool set for every member | Which threads to open, join or follow |
| The shared board: threads, versioned findings, proposals that cite exact versions | Whether to split or duplicate work, and how to organize |
| Who is woken by what, and how often (5.6) | When to propose, endorse, challenge or withdraw |
| The best-effort budget, the time limit, the allowed tools, approvals, Stop, the completion rule | Whether to bring in another member, within the cap and budget |

Research mode moves two lines from the right column to Kiro Crew: whether a member is
added after Start (the person decides) and whether an accepted proposal stands (an
independent checker decides) (5.13).

### 5.3 The flow and the run lifecycle

A free-mode run has no stages. The board records only whether the run is live and
how it ended:

`proposed` (a brief waiting for Start) -> `running` -> `accepted`, `stopped` or
`expired`. `budget_reached` is a hold, not a stage: the run waits there for a raise,
which moves it back to `running`, and the deadline still expires it.
`accepted`, `stopped` and `expired` are terminal; a new run is a new Swarm mode chat.
Research mode adds one state, `verifying`, between `running` and `accepted` (5.13).

1. **Brief.** The person states an objective. The facilitator helps them write a
   brief of the objective and its limits: objective, done-when, style and its reason
   (section 5, "Run styles"), members at start and cap, time limit, budget (shown as
   best-effort: a running turn can go over it), tools (read-only or changes allowed,
   5.10) and memory. The brief sets no roles, plan or workstreams. `swarm_start` records it as `proposed`. It arms no
   timer: no time is counted while the brief waits for Start.
2. **Start gate.** The run moves to `running` only when the person presses **Start**
   on the Swarm panel (`POST /api/chat/slots/{slot}/swarm/start`, owner-only, under the
   crew routes' no-app gate). The gate does not depend on approval mode: a tool
   approval is answered with no card when the slot is trusted or YOLO reaches it
   (`tool_approval._slot_is_trusted`, `dashboard/chat_turn/tool_approval.py`, and
   `yolo_reaches`, `dashboard/state_parts/dashboard_services.py`; the same predicates
   `decisions_hooks._session_auto_approves` reads), so a tool approval on
   `swarm_start` alone would not be a gate. Under the board lock, the Start route
   moves `proposed` to `running`, stamps `started_at`, computes the deadline from it
   and arms the run timer (5.7), all in one board write. Start is refused, with the
   setting named, when session control would refuse the facilitator (5.3a).
3. **Membership plan.** Start plans the first cohort: `members_at_start` member slots
   `m1..mN`, each a planned entry on the board (`members_at_start` at least 2, default
   3, and the cap at least `members_at_start`; Start refuses a smaller brief).
   `swarm_read` admits only a session the board names as a member of this run; any
   other session gets `not_a_swarm` and never joins or votes.
4. **Dispatch and reconciliation.** The swarm dispatcher, swarm-only gateway code,
   opens each planned slot as soon as it is planned; no agent asks for it. Membership comes only from the swarm's own record on the board,
   never from `created_by` or the session lineage: after a restart a child's restored
   `created_by` is an unverified claim (`_minted_node` and `lineage_parents`,
   `dashboard/session_memory.py`; `dashboard/slot_persistence/metadata_codec.py`), and
   several other verbs stamp the facilitator as creator too (`session_fork`,
   `work_dispatch`, `workflow_run`). Session control's `request_id` replay is process
   memory only (`dashboard/session_control_replay.py`), so it is not relied on either.
   Each slot moves through `planned`, `dispatching`, `dispatched` (with the key
   `create_session` returned), `seeding`, `seeded`, `joined` or `failed`:
   - **Claim.** Under the board lock, the dispatcher writes `dispatching` with a new
     attempt id for one planned slot, then calls `create_session` (5.3a) outside the
     lock, then writes `dispatched` with the returned key under the lock. Each attempt
     passes `create_session` a title naming the run, the slot and the attempt id
     (for example "swarm 3f2a m2 attempt 1"). The title is for the person only and is
     never read for membership. A second
     call for a slot already past `planned` returns that slot's state and creates
     nothing. Different slots are dispatched in parallel.
   - **Seed.** For a `dispatched` slot, the board writes `seeding`, then the identical
     starting prompt is sent as a `swarm` prompt (5.6), then the board writes `seeded`.
   - **After a restart**, each slot is settled from the board alone:
     - `dispatching`: whether the session was created is unknown, so the attempt is
       recorded as `interrupted` and the slot goes back to `planned`. This does not use
       the slot's one replacement: the interrupted attempt bound no member. A session
       created in that window is never bound, never seeded and never votes; it is an
       empty session under the facilitator, spends nothing (a new session starts
       with no turn, `create_session`'s contract), and the Swarm panel lists each
       interrupted attempt with the title it was given, so the person can find and
       close such a session wherever it restored. Interrupted attempts are outside
       the twice `member_cap` bound on member sessions, which counts bound sessions.
       Each gateway restart during a dispatch leaves at most one empty session for
       that slot, and the slot can be interrupted again on a later restart, so the
       number of empty sessions is bounded by the number of restarts, the create rate
       limit and slot caps, not by `member_cap`; the panel lists each one.
     - `dispatched`: the key is known and no seed was sent, so the seed is sent.
     - `seeding`: whether the seed landed is unknown. That session is closed by Kiro
       Crew and the slot goes back to `planned` for one replacement, so a member is
       never seeded twice and a message the person typed is never mistaken for the
       seed. This uses the slot's one replacement; a slot whose replacement is used
       stays `failed`. The cost is at most one seed turn per crash.
   - **Orphans.** A bound session of a terminal or corrupt run is closed by Kiro Crew,
     as at the end of a run (5.7).
   - A member whose session closed or failed is marked `failed` and leaves the voting
     set. The dispatcher opens one replacement session for that same slot id; a slot
     is replaced at most once. A replacement takes no new slot, so it never raises the
     count step 6 limits.
5. **Work.** Members coordinate through `swarm_read` / `swarm_post`. A question to the
   person is a `swarm_post` of kind `ask`, which wakes the facilitator (5.6). The
   facilitator answers or asks the person, and posts the person's comments with
   `swarm_status note=...`. A member that waits for a wake needs no report: the run
   timer and `swarm_status` track member state, not a ledger stale flag.
6. **More members.** In free mode, members decide whether to bring in another member:
   a `recruit` post adds one planned slot, which the dispatcher opens. Infrastructure
   limits, not a person's step, bound it. Under the board lock a recruit is refused,
   with the reason on the board, when:
   - the run has already planned `member_cap` slots. Every slot ever planned counts,
     failed ones included, so a failure never frees room. With each slot replaced at
     most once (step 4), a run opens at most `member_cap` live members at a time and
     at most twice `member_cap` member sessions over its life; the brief shows both
     numbers;
   - the brief has no budget: with no budget there is nothing to admit one more turn
     against, so only the members at start and their replacements run, and the brief
     says so; or
   - the budget admission rule for one more running turn (5.4) would fail. The cap, the budget and the allowed tools a new member gets are the ones
   the person approved at Start. A recruit joins the voting set for proposals opened
   after its join. In research mode only the person adds a member (5.13).
7. **Completion** (5.5) and **end** (5.7).

### 5.3a Session control

The swarm dispatcher creates each session by calling `create_session` as it is, with
the run's facilitator session as the caller (the sessions are the facilitator's
children, and no other agent is the caller), so every check it makes today applies unchanged: identity,
the session-control switch, workspace, rate and slot caps, and ownership. At df290b7
`create_session` refuses a caller when `agent.session_control` is off unless
`_dispatch_bypass` admits it (`dashboard/session_control_parts/session_create.py`),
and that bypass admits only a crew member or the owner's conductor, under the
`agent.member_dispatch` ceiling (`_conductor_bypass`, `_dispatch_bypass`,
`dashboard/session_control_parts/caller_access.py`). The facilitator is neither, and
the design does not widen either bypass. So:

- With `agent.session_control` on (its default, `config/sections_agent.py`), the
  facilitator is an ordinary owner caller and the dispatcher's creates pass.
- With it off, including an install that still stores the old `false` default, the
  Start route refuses with `session_control_disabled`, before any
  board write, and the Swarm panel names the setting. Start reads
  `session_control_enabled()` as it is.
- The facilitator has no `session_send` or `session_close` (5.1), so no other
  session-control call comes from it.
- **Facilitator tab closed.** `create_session` refuses a caller whose slot is not
  open (`caller_not_open`). The design keeps that: while the facilitator's slot is
  closed, every dispatch (a first member, a replacement, a recruit) is refused, the
  slot stays `planned` with that reason on the board, and nothing opens. The
  dispatcher retries when the facilitator's slot is open again. Running members are
  not affected.
- **Rate limit.** Each create spends one of the facilitator's create rate-limit
  tokens, as any create does: 20 creates per caller per 300 seconds
  (`MAX_SESSION_CREATES_PER_WINDOW`, `WINDOW_SECS`, `dashboard/create_rate_limit.py`).
  A run can need more than that in one window (twice `member_cap` member sessions,
  plus `max_checks` checkers in research mode), so the first members, replacements and
  recruits can hit the limit. A create it refuses stays `planned`, with the reason on
  the board, and is retried when the window allows.
- **Audit.** Session control's audit names the facilitator as the creator, since it
  is the caller. The board's `dispatched` event names the swarm dispatcher as the
  actor and the slot it filled, so the two together say who asked for each session.

A swarm-only bypass, if wanted for installs that keep session control off, is a later
decision (section 11), next to the 2026-11-06 decision that gave the conductor its own.

### 5.4 Budget: a best-effort limit

The brief's budget `N` is a best-effort limit on the run, in the credits Kiro Crew
already counts. Kiro Crew stops admitting turns and stops running ones as spend
approaches `N`, but a running turn can go over it, and the brief says so plainly.
Two readings exist at df290b7:

- **Settled spend:** the credits of each finished turn, written when the turn ends
  (`emit_turn`, `crew_log/emit_turn.py`) and read per slot from the per-turn usage
  store (`slot_turn_usage`, `dashboard/handlers/usage_spend.py`). An absent credit
  means an unmetered provider, never zero (`crew_log/projection_usage.py`).
- **In-flight spend:** on the ref-honouring backends (5.1), credits stream during a turn as
  `meteringUsage` entries that both ACP transports add to the running turn's
  `last_prompt_stats.credits` on every metadata frame: the client
  (`AcpClient._track_metadata`, `acp/client_usage.py`, called from
  `acp/client_turn.py`) and the session handle (`AcpSessionHandle._track_metadata`,
  `acp/session_handle_compaction.py`, called for a normal turn from
  `acp/session_handle_dispatch.py`). The session handle also bills an abandoned prompt
  after a cancel (`acp/session_handle_turn.py`).

The design:

- **What is counted:** every turn of every member, engine sub-agent turn
  inside a member (reported on the member's slot), the research-mode checker (5.13)
  and the facilitator from Start on.
- **Which harness:** every swarm session runs on a ref-honouring backend, Kiro CLI or
  KAS (5.1, "Making an allowlist hold"), which streams per-frame credits, as the drain needs to act before
  a turn ends. That it streams on every model the brief can pick is a P2 exit test,
  not an assumption here; Start refuses a model that does not.
- **Facilitator allowance:** Start reserves a fixed closeout allowance inside the
  budget (the brief shows it; default two facilitator turns at the run's measured
  facilitator cost, at least a floor). Members and the checker (research mode, 5.13) can never spend it.
  After the limit, the facilitator's turns draw only from it; when it is gone the
  facilitator is held too and the Swarm panel says the run ended at its budget.
- **Why it is best-effort.** Kiro Crew cannot cap a turn's credits at df290b7. The
  prompt request it sends a harness carries only the session id and the prompt
  blocks, with no token or credit ceiling (`_send_prompt`, `acp/client_turn.py`);
  `max_tokens` appears only as a stop reason a provider reports
  (`STOP_REASON_MAX_TOKENS`, `acp/types_stop.py`). The per-turn controls it has are
  time: the turn time limit (`current_turn_limit_secs`, read in
  `acp/client_timeouts.py`) and, after a Stop, the cooperative-cancel grace
  (`_CANCEL_GRACE_SECS`, 10 seconds, `acp/client_timeouts.py`) before a second Stop
  escalates to a hard kill (`stop_slot_turn`, `dashboard/chat_api/turn_stop.py`).
  Credits are seen only after a metadata frame reports what was already billed, and an
  abandoned prompt can keep billing after a cancel (`session_provider`,
  `acp/session_provider.py`).
- **Reading in-flight spend (the seam).** The ACP layer is not edited. A swarm-only
  sampler in the gateway, started by the Start route and stopped at a terminal state,
  reads `last_prompt_stats.credits` once a second from the live turn of each slot a
  running board names, both transports alike. It keeps the balance in memory under the
  board lock and writes the board only on a state change, so no chat outside a swarm
  run is read and no frame does file I/O.
- **The reserve `R` is an estimate.** `R` is an estimate, from observed spend, of what one
  running turn may still bill after Kiro Crew decides to stop it:
  `R = margin + rate * (poll + turn_grace + kill_window)`, where `poll` is the
  sampler's one-second interval and `margin` is the largest
  single-frame credit increment seen in the run, `rate` the largest credits-per-second
  seen in any run turn (each at least a brief floor), `turn_grace` is
  `_CANCEL_GRACE_SECS` and `kill_window` the time from the escalated Stop to the
  runtime's exit. It only grows as the run observes more. It is not a bound: a later
  turn can bill more.
- **Admission:** the board keeps `settled`, `in_flight` (per running turn) and the
  facilitator `allowance`, under the board lock so concurrent starts cannot pass
  against the same balance. A new member or checker (research mode, 5.13) turn is admitted only when
  `settled + sum(in_flight) + R * (running + 1) + allowance_unspent < N`. Before the
  limit a facilitator turn is admitted against the same rule without `allowance_unspent`
  (it is the allowance's owner); after it, a facilitator turn is admitted only while
  `allowance_unspent > 0`.
- **Drain:** on every sampler tick, and at every admission, the gateway checks `settled + sum(in_flight) + R * running + allowance_unspent >= N`, counting
  every running turn. When it holds, admission stops and Kiro Crew actively stops the
  running member and checker turns: each gets Stop, and a second Stop (the hard kill)
  follows after `_CANCEL_GRACE_SECS` if the turn has not ended.
- **What can still go over `N`:**
  - a running turn that bills more than `R` between the tick that triggered the drain
    and its exit, because a frame or the credit rate was larger than any seen before;
  - credits the provider bills after the local runtime has exited, for a request already
    sent, which Kiro Crew cannot observe;
  - credits billed between turns (a compaction), which both transports hold
    in `_between_turn_credits` (`acp/client_usage.py`,
    `acp/session_handle_compaction.py`) and add to the next turn, so the
    sampler sees them only when that turn settles;
  - engine sub-agent credits inside a member that the harness reports only in the
    settled usage, not in the member turn's frames;
  - work an approved shell command starts outside Kiro Crew's tools in an open run
    (5.10).
  Any amount seen past `N` is shown on the Swarm panel and raises `margin` and `rate` for the
  rest of the run. The brief states these cases next to the budget.
- **One admission point:** the check is an added call in the turn dispatch gate, next
  to the unchanged Pause all check every turn already passes before it reaches the
  provider (`turn_dispatch_gates`, `dashboard/chat_turn/turn_dispatch_gates.py`). It
  admits every turn of a slot that is not in a swarm run, so other chats are unchanged.
- **At the limit:** the run moves to `budget_reached` and Kiro Crew applies the swarm
  hold (below); running turns are ended; board writes are refused; the facilitator is
  woken and tells the person in the main chat what the swarm has.
- **The swarm hold: a swarm-only record.** Pause all's record is not touched. At
  df290b7 the pause file keeps one flat record per root under `paused` (`crew_pause.py`,
  written by `_body`); `crew_pause.pause`, `resume`, `release` and `holds_slot` stay as
  they are, and no swarm write goes into that file. The swarm hold is a new module,
  `kiro_crew.swarm_hold`, with its own file under `<data home>/swarms/`, written
  atomically:

  ```text
  swarm_holds: {
    <root>: {members: [...], reasons: {person?, budget?, expiry?}, since}
  }
  ```

  - A member is held while any reason is present. The facilitator, the root, is never
    held by it, so it keeps running; at a used-up allowance the facilitator is held by
    the admission check itself.
  - The Swarm panel's Pause and Resume add and remove the `person` reason; the budget
    limit and the raise add and remove `budget`; the deadline adds `expiry`. Removing
    one reason never removes another.
  - Continue on a held member (`chat_api/continue_turn.py`) is refused with
    `swarm_held` and the hold's reasons named; only the Swarm panel's Resume, a raise
    or the end of the run lifts a swarm hold.
  - `swarm_hold.holds_slot` answers from an in-memory index of held keys, loaded once
    at boot and updated on each write, as `crew_pause` answers from its own snapshot
    (`_live()`, read by `holds_turn`). A chat outside Swarm mode pays one set lookup
    per check.
  - **Owed turns.** The record also keeps `owed: [member]`, in the same swarm file.
    A member turn the hold refuses at the dispatch gate is recorded there, the way
    `crew_pause.owe_turn` records one for Pause all, and is never written to the pause
    file. A swarm wake for a held member is not sent; its reasons are merged into the
    member's pending wake (5.6), kept in the same record.
  - **Release keeps the debt until it is paid.** The record is removed only when it has
    no reason, no owed member and no pending wake. An owed entry is
    `{member, started}`, where `started` is the member slot's `_turns_started`, the
    turn counter `_hand_back` uses to tell whether another turn has carried the thread
    on (`dashboard/handlers/crew_pause.py`; the counter is a field of the live slot,
    `dashboard/state_parts/chat_slot.py`, not persisted). Removing the last reason:
    1. Under the board lock, snapshot `started` for every owed member, then write the
       record with `reasons` empty and `owed` (with the snapshots) and the pending
       wakes as they were, as Resume all snapshots before it lifts its hold.
    2. Hand each owed member back with `_hand_back`, called as it is with
       `started=<snapshot>`, as Resume all calls it. A turn that started and ended in
       the gap makes `_hand_back` drain instead of Continue, so a stopped turn is never
       continued after its thread moved on. Any other member only has its held queue
       drained.
    3. A member leaves `owed` only when `_hand_back` returns one of the outcomes
       Resume all accepts, `_HANDED_BACK` (`continued`, `drained`, `held`, `idle`,
       `closed`). `running`, `history_unavailable`, a Continue refusal and `error` keep
       it owed with its snapshot. The write that ends the release is shielded from
       cancellation and runs in a `finally`, as Resume all's is.
    4. Then each member with a pending wake gets one coalesced wake, and the wake
       leaves the record only once it is queued.
    A debt left in the record is retried in the same process on the next hold change
    or sampler tick, with its original snapshot. A debt found at boot has no valid
    snapshot, since the counter does not survive a restart, so it is never continued:
    it is settled with one swarm wake telling the member its turn was interrupted,
    which starts a new turn rather than continuing an old one. At a terminal state
    (`accepted`, `stopped`, `expired`, an unraised budget limit), owed debts and
    pending wakes are dropped and recorded on the board as "not continued: run
    ended", so no turn starts after the run stops.
  - **Where the hold is checked.** At df290b7, `crew_pause.holds_slot` / `holds_turn`
    have 30 call sites outside `crew_pause.py`, in 17 files. Each is classified, and a
    grep-parity test fails when a call site appears that the list does not name:
    - **Gain an added `swarm_hold.holds_slot(slot)` check beside the unchanged call**
      (20 sites), because a swarm member can reach them: the dispatch gate, the provider boundary
      (`turn_dispatch_gates.py`, two sites; the swarm branch records the owed turn in
      the swarm file); `enqueue_or_run_prompt` (`state_parts/slot_turns.py`); the
      person's typed send (`chat_api/chat_send.py`, five sites); Continue
      (`chat_api/continue_turn.py`, two sites); Regenerate (`chat_regenerate.py`);
      Rewind (`chat_rewind.py`); the queue cycle and drain
      (`chat_turn/queue_cycle.py`, three sites; `chat_turn/queue_drain.py`, two
      sites); the automatic continue after a rate limit (`limit_continue.py`); and
      the autonudge fire (`slack/gateway_runtime/nudge_dashboard_fire.py`, two sites).
      The open member spec withholds the loop verbs (5.10), but the default spec
      mounts all of `@kirocrew-core` (`config/defaults.json`, and
      `_WORKER_EXCLUDED_GRANTS` in `agent_parts/spec_grants.py` withholds only
      auto-approve from cron writes), so the check stays as a backstop: a held
      member's loop answers BUSY, as under Pause all, and spends no cycle.
    - **Left as they are**, because no swarm member reaches them: Slack and code
      channel paths (`slack/code_channels/resume.py`,
      `slack/handler_runtime/inbound.py`; a member has no channel link), Bot thread wakes, welcome and check-ins (`mate_thread_wakes.py`,
      `mate_welcome.py`, `goal_reminder.py`; each fires only on a Bot's own thread, and
      a member is not one), the work-ledger stale wake (`stale_wake.py`; a member has no
      ledger item), and workflow slots (`handlers/kas_workflows.py`). A member's turn that
      reached one anyway still stops at the dispatch gate.
    Each added check is false for every slot no swarm record names, so a chat outside
    Swarm mode behaves exactly as at df290b7.
  - A restart keeps the file, so a hold survives it. A downgraded gateway does not read
    it, so a downgrade is unsupported while a swarm run is active.
- **Raise:** the person raises the budget from the Swarm panel
  (`POST /api/chat/slots/{slot}/swarm/budget`, owner-only). That writes `budget_raised`,
  moves the run back, and removes the `budget` reason from the hold.
- **Restart:** at boot every running turn is gone, so `in_flight` is cleared and
  `settled` is reconciled from the usage store before any turn is admitted.

### 5.5 Completion rule

- A proposal cites the exact finding versions it rests on and snapshots its voters:
  the cohort's joined, not-failed members at creation, minus the proposer.
- It is **accepted** when more than half of its voters endorse it and no challenge is
  open, or when it has stood for the brief's quiet period with no open challenge and
  endorsements from at least a third of its voters (rounded up, at least one).
- It is **stale** when a cited finding gets a newer version; a stale proposal never
  passes and the proposer may post a new one.
- A **challenge** blocks it until the challenger posts `withdraw`, or until the
  proposer answers with a new proposal that the challenger endorses.
- A voter marked `failed` leaves the denominator of every open proposal, and a
  challenge it posted lapses.
- **Minimum cohort.** A proposal is refused while fewer than two members are joined
  and not failed, since a proposal needs at least one voter besides its proposer. A
  proposal whose voters all fail cannot pass; the Swarm panel says so, the
  dispatcher opens one replacement session for each failed slot, and the proposer
  posts it again once one has joined.
- In free mode an accepted proposal ends the run (5.7). In research mode it moves the
  run to `verifying` (5.13).

### 5.6 Wakes

- After a write, the members it concerns are woken (a followed thread, a mention, a
  newer version of a cited finding, a proposal, an accept).
- Wake text is Kiro Crew's own words plus board ids. No member's free text reaches
  another member's prompt; only member-chosen ids do, each at most 40 characters of
  `[a-z0-9-]` (`swarm_board._ID_RE` in the prototype).
- A wake to a running member is queued, not dropped: `enqueue_or_run_prompt`
  (`dashboard/state_parts/slot_turns.py`) already queues while a slot runs.
- Wakes coalesce: at most one wake per member per 60 seconds, merging the reasons, and
  at most 12 per member per hour, the ledger's own per-item cap
  (`ledger_wake.MAX_WAKES_PER_ITEM_PER_HOUR`, `ledger_wake.py`). Past the cap the
  change is still on the board for the member's next read. Run-level events (accept,
  stop, expiry, budget limit, and in research mode the verification result) and a challenge to the member's own
  proposal are exempt from the cap, so a capped member still learns what ends or
  blocks its work.
- A wake for a held member is not sent; it is kept as the member's pending wake and
  delivered once when the hold lifts (5.4).
- Wakes are delivered as a gateway prompt kind, `swarm`, added to
  `GATEWAY_PROMPT_INJECT_KINDS` (`dashboard/chat_utils_injected_rows.py`), so they
  render as a notice, not as the person's own bubble. That dict is also read by
  Regenerate, the queue drain and `enqueue_or_run_prompt`; a new key leaves every existing
  kind as it is.

### 5.7 Timers and the end of a run

- The Start route arms one gateway timer per run (5.3 step 2); `swarm_start` arms
  none. At boot the timer is re-armed only for a board in `running` or
  `budget_reached` (and `verifying` in research mode, 5.13), never for one still
  `proposed`. It fires at the deadline, at the earliest quiet-period deadline of an open
  proposal and, in research mode, at the current check deadline (5.13), re-evaluates under the board lock, and is re-armed on every challenge,
  withdraw, stale finding, accept and stop.
- **At the deadline:** from `running` or `budget_reached` (or `verifying`, 5.13), an `expired`
  event is written; the tree is held and running
  member turns are ended as at the budget limit; the facilitator is woken. A post that
  arrives after the deadline is refused; one that commits before it stands.
- **At an accept:** in free mode an accepted proposal is terminal: the run moves to
  `accepted` and ends. Research mode re-checks it first (5.13).
- **End of run:** only at a terminal state (`accepted`, `stopped`, `expired`) or an
  unraised budget limit does Kiro Crew close every member session, with the run's
  outcome on the board, so no member keeps waiting for a wake.

### 5.8 Memory

- `memory: none` (default): the swarm dispatcher opens members with no memory and no
  lessons. The `session_create` tool takes these as `include_memory` and
  `include_lessons` (its schema in `mcp_dashboard_tool_list.py`), and its route turns
  them into `create_session`'s `context_withheld` set with
  `session_context_scope.withheld_from` (`dashboard/handlers/session_control.py`). The
  recruit path uses that same translation and passes `context_withheld` to
  `create_session` as it is (5.3a). `work_dispatch` is not edited.
- `memory: chat`: members read the memory store this chat is bound to, usually the
  person's main memory, with every preference in it. The brief says so in those words.
- **Bot members are not in this RFC.** No path lets the facilitator open a Bot's own
  worker, the mate worker. `create_session` refuses any `agent_kind` other than `""` or
  `"template"` (the `invalid_agent_kind` refusal,
  `dashboard/session_control_parts/session_create.py`). `work_dispatch` can select a
  Bot by name when `agent_kind` is omitted, but that opens the Bot's own member
  session, not its mate worker. `_hands_off_to_own_worker` in the same file forces the
  mate worker only when the caller is already that Bot's conductor. That path also
  selects the Bot's harness, checks its worker kit and `max_workers`, binds its
  private memory and workspace, and seeds its approval posture. A swarm-only route to
  it would need its own security and lifecycle design (owner approval, Bot identity,
  private-store binding, worker caps, rename and delete), so it is future work
  (section 11), and a brief that names a Bot is refused.

### 5.9 Board storage, integrity and retention

- One append-only log per Swarm mode chat under `<data home>/swarms/<root>/`, each line
  a versioned, schema-checked event.
- **Torn tail:** under the board lock, before an append, a final line with no trailing
  newline is a torn write. It is moved to `events.torn.<n>` beside the log, the log is
  truncated to the last complete line, and a `recovered` event naming the removed byte
  count is appended. This is the one bounded rewrite of the log, and it is audited.
- **Fail closed:** any other unreadable or schema-invalid line puts the board in
  `board_corrupt`: every write and every admission is refused, the Swarm panel says so, and
  nothing rewrites the log.
- **Retention:** the board and its hold record are deleted with their chat, by an added
  call in the chat delete path that does nothing for a chat with no board. The
  ledger sweep (`ledger_sweep.py`) is not edited. Chat export does not include the
  board in the first phases (section 11).

### 5.10 Tools a member may use

The brief's tools line is enforced, and both member specs are allowlists. At df290b7
a worker mirrors the default agent's `tools`, `allowedTools`, `excludedTools` and MCP
servers (`worker_agent.py` in `agent_materialization`), and the default mounts the
built-in `session` group and all of `@kirocrew-core`, with both auto-approved
(`config/defaults.json`). That surface can start work no board names, so no member
spec mirrors it, and a denylist could never keep up with it. The code already
withholds the same verbs from the pipeline conductor because they "start persistent
work" (the comment on `_PIPELINE_CONDUCTOR_CORE_GRANTS`, `agent_parts/spec_grants.py`).

Members run on swarm-only specs, installed by the swarm installer (5.1), and each
spec's `tools` and `mcpServers` are written out in full, not copied, and take effect
as "Making an allowlist hold" (5.1) sets out: `honourToolRefs: true`, the board named
only as `@kirocrew-swarm-board/swarm_read` and `@kirocrew-swarm-board/swarm_post`, no
`kirocrew-core` ref, a ref-honouring backend only with no failover, and the server's
own role check. The ordinary
worker spec and its grant list (`_WORKER_WORK_GRANTS`) are not edited, so a Conductor
mode worker's tool list is unchanged. Anything not listed below is not mounted.

| Verb | Read-only spec | Open spec | Why |
|---|---|---|---|
| `fs_read`, `grep`, `glob` | yes, auto-approved | yes, auto-approved | read the person's files |
| `web_fetch`, `web_search` | yes, auto-approved | yes, auto-approved | read sources |
| `@kirocrew-swarm-board/swarm_read`, `swarm_post` | yes, auto-approved | yes, auto-approved | the board is how members work together |
| `fs_write` | no | yes, under the person's approval rules | change files |
| `execute_bash` | no | yes, not in the spec's `allowedTools`: it asks unless the person's Trust all, YOLO or another grant of theirs approves it | run builds and tests |
| `tool_search` | no | yes, as in the default spec | load the person's server tools on demand instead of listing every one on every turn, which members pay for |
| the person's own MCP servers (every `mcpServers` entry of the default agent that is not a `kirocrew-*` server) | no | yes, whole, under the person's approval rules | the person's tools |

Not mounted on either spec, with the reason:

- the built-in `session` group and `@kirocrew-dashboard` (`session_create`,
  `session_send`, `session_broadcast`, `session_fork`, `session_continue`,
  `session_retry`, `session_adopt`, `session_handoff`, `session_stop`, `work_dispatch`
  and the rest): they open or drive sessions the board does not name;
- `@kirocrew-core` (`task_run`, `workflow_run`, `workflow_rerun_subtree`, `spawn_run`,
  `spawn_sub_agents`, `monitor_start`, `monitor_watch`, `monitor_update` and the rest):
  they start runs, sessions or loops outside the member's turn;
- `@kirocrew-cron`: a job fires in a new `cron:<job id>` session
  (`handlers/_shared_route_guards.cron_creator_stamp`);
- `@kirocrew-work`, `@kirocrew-mate`, `@kirocrew-guide`, `@kirocrew-computer`, `code`,
  `introspect` and `report`: a member needs none of them. `tool_search` is in the
  open spec only; the read-only spec has no server to load.

A shell command in the open spec can still start a program that does work Kiro Crew
does not see, including Kiro Crew's own CLI. Each command follows the person's
approval rules, so under Trust all or YOLO it runs with no card; the brief for an
open run says so (5.4, "What can still go over `N`").

- **No named subset.** These two are the only choices. An agent spec's `mcpServers`
  is static and `session_create` takes no per-session server subset (its schema in
  `mcp_dashboard_tool_list.py`), so "these servers only" cannot be enforced with two
  installed specs. Per-run specs for a named subset are later work (section 11).

### 5.10a Delivery steps and what each may expose

These are delivery steps for building Swarm mode (section 8), not stages of a run. A
runnable Swarm mode must uphold the contract its brief shows. The Swarm panel's Start
route is therefore refused in every delivery step before the budget gate (5.4) and the
read-only member spec (5.10) both land; until then the mode can be exercised only by
that step's own tests.

### 5.11 Pieces

1. Classification and switch (5.1), with the `swarm_mode` Feature Preview.
2. The board, `kiro_crew.swarm_board`: fold, completion rule, wake rule and budget
   ledger as pure functions of the event list.
3. The `kirocrew-swarm-board` server: the facilitator's `swarm_start`, `swarm_status`,
   `swarm_stop`; a member's `swarm_read`, `swarm_post`. The facilitator spec and the
   two member specs (5.10). The swarm dispatcher (5.3).
4. Board routes: `GET .../swarm`, `POST .../swarm/start`, `POST .../swarm/stop`,
   `POST .../swarm/budget`, and for research mode `POST .../swarm/recruit`, all
   owner-only with no app caller.
5. The run timer, the budget sampler, the wake coalescer and the `swarm` inject kind.
6. The Swarm panel and the composer's Swarm mode chip.
7. `kiro_crew.swarm_mode` (classification) and `kiro_crew.swarm_hold` (5.4).
8. Research mode (5.13): the `verifying` state, checker slots and the Add member route.

### 5.12 Conductor mode unchanged

Every piece Swarm mode shares with Conductor mode, and how it shares it. "Reused as
is" means no line of it changes. "Additive" means a shared site gains a call or an
entry whose result is unchanged for every chat that is not a Swarm mode chat.

| Piece | Swarm mode | Conductor mode effect |
|---|---|---|
| Classification: `CONDUCTOR_TEMPLATES`, `conductor_agents()`, `runs_crew_mode`, `stamp_for_switch`, `_row_is_root`, `slot_is_crew_mode_root` | new: `swarm_mode.SWARM_TEMPLATES`, `runs_swarm_mode`, `slot_is_swarm_root`, `swarm_mode_stamp` | none: not edited |
| Session lists (`crew_root` stamps and every reader of them) | reused as is: members nest under the Swarm mode chat by their `created_by` lineage | none: not edited |
| Agent picker | additive: the catalog gains `swarm_agents`, and the picker also drops it | none: the facilitator is a new agent, so no list a chat shows today changes |
| Mode switch, chip, lock, migration | new: `swarmModeSwitch.ts`, Swarm chip, `_swarm_mode_lock_refusal`; never migrated | none: `crewModeSwitch.ts`, `CrewModeChip`, `_crew_mode_lock_refusal`, `crew_mode_migration` not edited; the switch handler gains one added call |
| Side panel | new: Swarm panel, reusing only the visual session-row component; additive: one branch in the side-panel host | none: `ConductorModeCrewPanel` and the `/crew-workers/` routes not edited |
| Pause record (`crew_pause`) | new: `swarm_hold` with its own file and owed list; `_hand_back` called as is | none: `crew_pause` and its file not edited; 20 of the 30 call sites 5.4 classifies gain an added check |
| Budget | new: the swarm sampler; additive: an admission call in the dispatch gate | none: the ACP layer is not edited; the gate admits every turn of a slot outside a swarm run |
| Session control (`create_session`, `_dispatch_bypass`, `_conductor_bypass`) | reused as is: the facilitator is an ordinary caller; Start refuses when session control is off (5.3a) | none: no bypass is edited or widened |
| Approvals | reused as is: the generic `POST /api/chat/slots/{slot}/approve` on the member's slot; member approvals follow the person's rules | none: `_CONDUCTOR_OWN_CHILD_AGENTS` and `_conductor_own_child_call` not edited; the facilitator has no `session_send` / `session_close` |
| Prompt inject kinds (`GATEWAY_PROMPT_INJECT_KINDS`) | additive: one `swarm` key | none: existing kinds and their readers unchanged |
| Work ledger, patrol, wake on report, ledger sweep | not used: membership and asks live on the swarm board | none |
| `kirocrew-work`, `work_dispatch` | not used: tools on the new `kirocrew-swarm-board` server; memory switches through `create_session` as it is | none: no new tool or field, job-tool budgets unchanged |
| Worker spec and grants | new: two swarm member specs | none: `_WORKER_WORK_GRANTS` and worker spec bytes unchanged |
| Agent install | new: swarm installer; additive: three entries in `agent_files.OWNED_KIRO_AGENT_FILES`, and `kirocrew-swarm-board` in `mcp_cleanup.OPT_IN_BIN_MCP_SERVERS` (so in `INCLUDE_LIST_SERVERS`) with its `agent._MANAGED_MCP_SERVERS` entry | none: `conductor_held` not touched; existing entries unchanged |
| MCP server and route registration (`server_runtime/mcp_routes.py`, `route_access.py`, `instance_pane_allow_data.py`, `.github/pane-route-class-baseline.txt`, a new schema map beside `MCP_WORK_SCHEMAS` in `validation_parts/opt_in_server_schemas.py`, and `agent_sdk/tool_search.JOB_TOOLS`) | additive: the new server, its schema map, `JOB_TOOLS` rows for the three new specs only, and the `/swarm` routes, under their own paths, not under `/api/work-ledger/` | none: existing routes and their gates unchanged |
| Feature Preview lists | additive: one `swarm_mode` entry in both lists | none |
| Chat delete | additive: removes the swarm board if present | none |
| Decisions | new decisions for Swarm mode (section 12) | none: existing decisions not amended |

### 5.13 Research mode

Research mode is the structured style, for an objective whose answer must be a
verified deliverable. It reuses free mode's board, members, wakes, guardrails (cap,
best-effort budget, time limit, allowed tools, Stop), completion rule, dispatcher and
hold, and changes only what this section lists. Members still organize themselves:
research mode sets no roles, plan or workstreams for them either.

| Section | Free mode | Research mode |
|---|---|---|
| 5.2 who decides | members decide whether to add a member, within the cap | only the person adds a member after Start; an independent checker decides whether an accepted proposal stands |
| 5.3 lifecycle | `proposed`, `running`, then terminal; `budget_reached` is a hold | adds `verifying` between `running` and `accepted`; `stopped`, `expired` and `budget_reached` are also reachable from `verifying`, and a raise returns the run to the state it left |
| 5.3 membership plan | `members_at_start` member slots | the same, plus up to the brief's `max_checks` checker slots (default 2), which never join or vote |
| 5.3 more members | a member's `recruit` post adds a slot under the cap and budget | a `recruit` post is shown to the person on the Swarm panel with an **Add member** button; only that button adds a slot: `POST /api/chat/slots/{slot}/swarm/recruit`, owner-only under the same no-app gate as Start, refused at the cap. A "yes" in the chat or a tool approval adds nothing, for the reason given for Start (5.3 step 2) |
| 5.5 completion rule | the same rule; an accept ends the run | the same rule; an accept moves the run to `verifying` |
| 5.6 wakes | run-level events exempt from the cap: accept, stop, expiry, budget limit | also the verification result |
| 5.7 end of run | an accept is terminal | see "Verification" below |
| 5.4 budget | member turns and the facilitator | also the checker's turns, admitted by the same rule |
| 8 phases | P1 | the research-mode step after the first run |

**Verification.** When the completion rule passes, the run moves to `verifying`.
Members are not woken then: they could write nothing, so a wake would spend a turn
for no effect; they are woken by the check result, a run-level event exempt from the
wake cap (5.6). During `verifying` the board accepts exactly one write: one `check`
from the checker currently doing the check. Every member write is refused, `withdraw`,
endorsements and `ask` included, so the proposal and the support that made it pass are
frozen until the check ends; a member who disagrees says so after a fail, or in the
next proposal. A `check` is accepted only when its run, checker slot, attempt id and
verification number match the open check; a member, a stale, timed-out or replaced
checker, and a second `check` for the same check are refused. The swarm dispatcher opens the next planned
checker slot on the read-only member spec, with a seed that gives it the proposal and
the findings it cites and asks it to re-check each claim against its source. The board
records the checker as not a member, so it cannot join or vote, and it reports its
result with `swarm_post` of kind `check`, the one kind a checker may post. A pass moves
the run to `accepted`. A fail records the checker's evidence on the board, marks the
proposal `refuted`, moves the run back to `running` within the remaining budget and
time, and wakes the cohort so a corrected proposal can follow. A checker that fails,
is stopped, or does not report within the brief's check limit (default 10 minutes,
inside the run's time limit) counts as a failed check, and the dispatcher opens the
next checker slot.

**Check deadline.** When a checker attempt becomes current, its deadline (attempt
start plus the check limit) is written on the board with the attempt id, and the run's
own timer (5.7), not a new one, gains it as a fire time: the timer fires at the
earliest of the run deadline, an open proposal's quiet-period deadline and the current
check deadline. At boot the timer is re-armed from the board for a board in
`verifying`, with the current attempt's stored deadline. When it fires at a check
deadline it settles, under the board lock, only the attempt whose id and verification
number match: that attempt is recorded as timed out and counts as a failed check, and
the dispatcher opens the next checker slot with a new deadline. A `check` that arrives
after its attempt was settled is refused, since that checker is no longer the current
one. While the run is in `budget_reached` or the person's Pause holds it, the check
deadline is suspended: the remaining time is stored, no attempt is settled, and on a
raise or Resume the deadline is re-armed with that remaining time. During a check a
quiet-period fire is skipped: the completion rule is not re-run until the run is back
in `running`. When the run deadline and a check deadline fall at the same moment, the
run deadline wins: the run expires and no next checker is opened.

**No checks left.** Once all `max_checks` checker slots are used, a failed or
timed-out check does not mark the proposal `refuted`, since no checker found it wrong:
the proposal is recorded `unverified` with the reason, the run moves back to
`running`, and the cohort is woken. From then on a proposal that passes the completion
rule is also recorded `unverified`, without entering `verifying`. The run keeps going
until its deadline, budget or Stop, and the Swarm panel says that no checks are left
and which proposals stand unverified, so the person can stop the run and take one.

The facilitator still only assists: research mode gives it no verb it lacks in free
mode, and it neither opens the checker nor rules on the check.

## 6. Security considerations

- Members run in the normal sandbox; Swarm mode lowers nothing.
- Wake text never carries a member's words (5.6); board content is bounded and refused
  whole past a bound.
- Member output is data: no member can change the brief, the cap, budget, tools or
  memory setting, and only the person can start, raise or stop from the Swarm panel.
  In free mode a member can add a member only within the cap and the budget admission
  the person approved at Start, and the new member gets the same spec (5.3 step 6).
- The start gate and the budget raise are person-only routes, independent of YOLO and
  Trust all (5.3); in research mode so is each added member (5.13). No agent verb
  opens a member; the swarm dispatcher opens only planned slots.
- Member sessions are created through `create_session` and its session-control gate as
  they are; no bypass is added (5.3a).
- Every swarm tool answers `not_a_swarm` outside a run. The `kirocrew-swarm-board` server is
  mounted only on the facilitator and member specs, so a channel agent or any other
  agent never has it.
- The facilitator and both member specs are allowlists (5.1, 5.10): none can open, drive or
  hand off a session, or start a task, workflow, spawn, loop or cron job, so no work
  starts outside the board's membership, budget, hold and end of run except through
  a shell command the person's approval rules allow in an open run (under Trust all or
  YOLO, with no card).
- A corrupted board fails closed (5.9).

## 7. Observability

The Swarm panel shows the run state, spend against the budget `N`, the reserve estimate `R`
with its margin and rate, any amount spent past `N`, time left,
membership with each member's state, threads, findings with versions and proposals
with their status. Every start, raise, stop, expiry, accept and refusal is audited on
the same SEL path the work ledger uses.

## 8. Phased plan

| Phase | Ships | Exit criteria (tests) | Blocked on |
|---|---|---|---|
| P1 | Swarm classification, switch and Swarm panel, Feature Preview, board and `kirocrew-swarm-board` server, Start route present but refused, run style in the brief, membership plan and swarm dispatcher, member recruiting within the cap, session-control refusal, timer, wake coalescer and inject kind, fail-closed board with torn-tail recovery, retention | Conductor mode unchanged: the conductor and worker spec bytes, the `kirocrew-work` and `work_dispatch` schemas and the job-tool budgets in `test/test_job_tools.py` equal df290b7's; the conductor and worker spec digests in `test/test_agent_refactor_spec_bytes.py` equal df290b7's, the tests that enumerate every installed spec (that file's `events` digest, `test/test_agent_execution_catalog.py`) change only by entries for the new specs, and the tests that enumerate Kiro Crew's managed or opt-in servers (`test/test_worker_agent.py`'s `_worker_unassignable_servers` set, the `_MANAGED_MCP_SERVERS` / `OPT_IN_BIN_MCP_SERVERS` ratchet) gain the `kirocrew-swarm-board` entry only; every other existing Conductor mode test passes unedited; `swarm_mode` is in both preview lists and `test/test_feature_previews_config.py` passes; a Swarm mode chat fails `runs_crew_mode` and remote dispatch's root check; YOLO and Trust all cannot start a run; the brief states the style and a one-line reason, and a style edited before Start is the one the run uses; a free-mode accept ends the run with no further step; a member's `recruit` within the cap and the budget admission opens one member on the brief's spec, and one past the cap or failing admission adds no slot and says why on the board; the facilitator has no verb that opens a member; with `agent.session_control: false` Start is refused and creates nothing, and with `agent.member_dispatch: false` the conductor bypass behaves as at df290b7; waiting past the time limit before Start still gives the full time limit after Start, and a restart arms no timer for a `proposed` run; preview off stops every running board; expiry with every member idle; quiet-period accept with no later call; running member receives its queued wake; capped member still receives an accept; half-written event then restart then append; a restart in `dispatching` binds no session and records an interrupted attempt; a restart in `dispatched` sends the seed once; a restart in `seeding` closes that session and opens one replacement; a child whose restored `created_by` names the facilitator but which no slot names is never bound, seeded or given a vote; two dispatches for one slot create one session; spec-contract tests compare the effective spec of the facilitator and both member specs (`default_crew_servers.session_spec_on`, plus the managed tool policy answer) with the allowlists of 5.1 and 5.10 exactly, a facilitator call to `task_run` and a member call to `swarm_start` or `swarm_stop` are refused, Start refuses a facilitator whose resolved backend is not Kiro CLI or KAS, including a no-pick facilitator (`slot.backend` `""`) with `agent.acp_backend` set to Claude Code; a Kiro CLI member is created through `create_session` (stored as `"kiro"`) and then has a turn admitted; with Kiro CLI or KAS unable to start and `agent.acp_failover` naming Claude Code or Codex, the dispatcher creates no session and no swarm turn starts on the fallback, including when the backend stops between Start and a recruit; a member turn on a slot switched to another backend is refused with an error; the refused-call checks run on both Kiro CLI and KAS; one Start opens the planned cohort with no approval card under Ask, Trust all and YOLO, and a member ask is read and relayed with no tool stall, so none mounts a built-in `session` verb, a `@kirocrew-dashboard` verb, a run-, workflow-, spawn- or monitor-starting `@kirocrew-core` verb, or `@kirocrew-cron`, and the facilitator has no `execute_bash`; a brief naming a Bot is refused; a brief with `members_at_start` below 2 is refused; a recruit is refused once `member_cap` slots have been planned, failed ones included, a replacement takes no slot, and no more than twice `member_cap` member sessions open over a run; with no budget every recruit is refused and only the members at start and their replacements run; while the facilitator's slot is closed no dispatch opens a session and each waits `planned` with that reason, then opens when the slot reopens; a live provider whose capabilities name no backend has its turn refused; a proposal is refused with one joined member; chat delete removes the board | decision (section 12) |
| P2 | Best-effort budget (5.4), the swarm hold record, the raise route | concurrent admissions against one balance; the drain fires counting every running turn and stops all of them; with a fake harness whose frames and rate stay within `R`, spend stays under `N`; a turn that bills past `R` is stopped, its amount past `N` is shown and raises `R`; a model that does not stream per-frame credits is refused; facilitator stops at its allowance; the sampler reads in-flight credits on both the client and session-handle transports and reads no slot outside a running board; a facilitator turn after the limit is admitted only while its allowance lasts; swarm hold holds every call site 5.4 marks (typed send, queued wake, Continue, Regenerate, Rewind, queue drain, rate-limit continue) and survives restart; a grep-parity test fails on an unclassified `holds_slot` call site; a turn refused while held is continued once on release; a send that starts and ends between reason removal and hand-back makes the hand-back drain, not Continue; a debt found at boot is settled with one wake and never continued; at a terminal state owed debts and pending wakes are dropped and recorded, and no turn starts; and a pending wake is delivered once; Continue on a held member is refused with `swarm_held`; a held member's autonudge answers BUSY; a release where `_hand_back` answers `running`, `history_unavailable`, a Continue refusal or `error`, is cancelled mid-way, or fails its write keeps the member owed and continues it once on the in-process retry, and a gateway restart during it leaves a boot debt, settled with one wake and never continued; an owner approve on a member works through the generic route and the Swarm panel offers none for a session absent from the board; removing one hold reason leaves the others; the pause file's bytes are unchanged by every swarm action, and a Conductor mode chat's Pause all, Resume all and Continue behave as at df290b7 while a swarm run is held; raise reopens; deadline expires a run waiting in `budget_reached` | P1 |
| P3 | Enforced read-only and open member specs (5.10) | a read-only member has no shell, no file write and no user MCP server; an open member's tools equal the 5.10 open allowlist: `fs_write`, `execute_bash` outside `allowedTools`, `tool_search` and the person's non-Kiro Crew MCP servers, and none of the denied built-in or Kiro Crew surfaces, and the brief says read-only is off and that Trust all or YOLO answers its commands with no card; a brief naming a server subset is refused | P1 |
| First run | Start route enabled under the preview, free mode | P1-P3 green; one end-to-end free-mode run with real sessions | P2, P3 |
| Research mode | `verifying`, checker slots, the Add member route (5.13) | a research-mode accept moves to `verifying` and a pass ends the run; a failed check reopens the run; during `verifying` only the current checker's `check` is accepted and every other write is refused, a member's `withdraw` and endorsement included, including a `check` from a member, from a stale, timed-out or replaced checker, and a second `check` for the same check, and a `check` racing a timeout or replacement is refused; a checker that never posts is settled by the run timer at its check deadline, counts as failed and the next checker slot opens, including after a restart before the deadline; once `max_checks` slots are used, no proposal is marked `refuted` without a `check`, it is recorded `unverified`, later passing proposals are recorded `unverified` without `verifying`, and the Swarm panel says no checks are left; members are not woken on entering `verifying`; a checker is refused at join and can post only `check`; YOLO and Trust all cannot add a member, a "yes" in the chat adds no slot, and a `recruit` post adds none until the person presses Add member; a free-mode run is unchanged by this step | first run |
| Graduation | Feature Preview removed | all phases green | maintainer |

Rollback: turning the preview off stops every running board (a `stopped` event with
reason `preview_off`), stops the sampler and timer, closes its members and removes its
hold record, so no hidden hold is left. It then hides the chip and refuses the routes.
The facilitator and member specs stay installed, so an existing Swarm mode chat still
opens, as a plain chat on the facilitator; its board stays on disk, read-only, until
the chat is purged.

## 9. Backward compatibility

- Conductor mode's constructs, contracts and tool surface are as at df290b7 (5.12).
  `conductor_agents()`, `kirocrew-work`, `work_dispatch`, the worker grant list and
  the pause file are not edited, so every conductor and Conductor mode worker sees the
  same tools and the same schemas, and the job-tool budgets do not move.
- The shared sites that gain a call or an entry (5.12: picker, switch handler, side
  panel host, the hold check sites of 5.4, the budget admission in the dispatch gate,
  fork, chat delete, inject kinds, owned agent files, server and route registration,
  preview lists) return the df290b7 result for every chat that is not a Swarm mode chat.
- With the `swarm_mode` preview off, no swarm run is active and no swarm hold stands;
  the installed specs stay so old chats open (section 8, Rollback).

## 10. Testing

Unit: board fold, completion rule (majority, quiet share, stale, challenge and
withdraw, failed voter), wake coalescing and caps, budget ledger arithmetic, corrupt
and torn lines, the style field. Routes: start gate under each approval mode,
membership admission, a member's recruit within and past the cap, note, stop, budget
limit and raise. Integration: the phase exit criteria above, and one real free-mode
run that starts, organizes itself, accepts and closes its members. Research mode has
its own exit tests (section 8) and one real run that also passes a check.

## 11. Open questions

1. One swarm per chat, or a re-run in the same chat after a terminal state?
2. Should the margin, rate and allowance floors default from the model price, or be
   required brief fields when a budget is set?
3. Future work: a per-turn credit cap in the turn request would make the budget strict
   (5.4).
4. Future work: merging Swarm mode's duplicate constructs with Conductor mode's (the
   classification sets, switch modules, side panels, hold records) is
   a later change with its own review; this RFC keeps them apart so Conductor mode does
   not change.
5. Should a chat export include the swarm board (5.9)?
6. Future work: per-run member specs for a named subset of the person's MCP servers
   (5.10), with their own lifecycle and a test that naming one server cannot mount
   another.
7. Should installs that keep `agent.session_control` off get a swarm-only bypass under
   the `agent.member_dispatch` ceiling (5.3a)? It would be its own decision, beside the
   2026-11-06 one, and would not touch `_conductor_bypass`.
8. Future work: Bot members, joining as their own mate worker through a swarm-only
   owner capability with its own security and lifecycle design (5.8).
9. Future work: more organization patterns as more run styles the facilitator can
   pick from, such as designated roles and responsibilities (each member given a fixed
   role and duties) or other team shapes. The style is one field of the brief, and each
   style other than free mode is a set of changes layered on free mode's core, as
   research mode is (5.13). Adding a style adds a value of that field, its section and
   its tests; free mode's rules and code path do not read any other style's, so they
   do not change.

## 12. Decisions requested

1. Swarm mode is a second chat mode beside Conductor mode, with its own switch,
   classification and hold, leaving Conductor mode unchanged (a new decision beside
   the 2026-10-27 decision, which it does not amend).
2. The facilitator follows the conductors-stay-simple rule: Kiro Crew's own servers
   and skills only, members carry the person's (a new decision that applies the
   2026-11-04 rule to a non-conductor root agent; the 2026-11-04 decision is not
   amended).
3. The facilitator does not get the engine's sub-agents (the 2026-11-24 decision stays
   conductor-only).
4. Swarm mode ships behind a default-off Feature Preview, graduating per section 8.
5. Swarm mode needs `agent.session_control` on and adds no session-control bypass
   (5.3a); the 2026-11-06 conductor bypass stays conductor-only.
6. Swarm mode is designed around free mode, the default run style, with research mode
   as the one additional style supported from the start; the facilitator picks the
   style per objective and the person can change it before Start (section 5).
7. Open question: could the first release ship with the member cap and time limit
   only, and the best-effort budget machinery (5.4: sampler, reserve, drain, owed-turn
   hand-back, boot debts) follow in a later release?

## 13. Implementation status: gap between this design and the prototype

The unpublished prototype differs from this design in these places. The prototype is
not public; its code will come in later pull requests after this design is accepted.

**Conductor mode code paths the prototype modifies.** Each is a gap to undo or to
isolate behind a swarm-only construct before an implementation pull request; this RFC
changes no code.

1. `crew_mode.py`: the facilitator is in `CONDUCTOR_TEMPLATES`, so `conductor_agents()`
   grew and every Conductor mode check treats a Swarm mode chat as a conductor: the
   catalog `conductor_agents` field and picker, engine sub-agents, tool-search and
   per-tool limit exemptions, fork stripping, the widget pointer, worker guidance,
   remote dispatch's root check, goal-board adoption and the conductor dashboard
   block. There is no `swarm_mode` module and no `swarm_agents` catalog field.
2. `dashboard/chat_api/agent_switch.py`: the shared `_crew_mode_lock_refusal` gained
   a swarm exception.
3. `dashboard/crew_mode_migration.py`: `_roots` skips swarm roots.
4. `dashboard/chat_turn/tool_approval.py`: `kirocrew-swarm` is added to
   `_CONDUCTOR_OWN_CHILD_AGENTS` instead of a separate set.
5. `work_dispatch`: `include_memory` / `include_lessons` were added for every conductor
   (`validation_parts/messaging_session_schemas.py`, `mcp_dashboard_tool_list.py`,
   `mcp_dashboard_session_runs.py`), and `test/test_job_tools.py` raises the conductor
   job-tool budgets to fit them: `kirocrew-conductor`, `kirocrew-ledger-conductor` and
   `kirocrew-team-lead` from 9,200 to 9,250, `kirocrew-pipeline-conductor` and
   `kirocrew-security-conductor` from 9,050 to 9,100. Both are to be undone.
6. `agent_parts/spec_grants.py`: `_WORKER_WORK_GRANTS` gained `swarm_read` /
   `swarm_post`, so every Conductor mode worker spec (`kirocrew-worker`,
   `kirocrew-mate-worker`) changed bytes and is offered two more tools.
7. `mcp_work.py`, `mcp_work_tool_list.py` (and `docs/work-ledger.md`): the five swarm
   tools are on `kirocrew-work`, which every conductor and worker mounts, instead of a
   separate `kirocrew-swarm-board` server.
8. `agent_parts/spec_siblings.py`: a failed facilitator install sets `conductor_held`,
   so it holds the conductor ceiling sync; `agent_materialization/conductor_agents.py`
   builds the facilitator inside the conductor installer.
9. `channel.py` (blocked list), `agent_sdk/tool_search.py` (`JOB_TOOLS` row) and
   `crew_log/projection_otel_usage.py` (map entry) gain swarm entries. They are
   additive, but the first two exist only because the tools are on `kirocrew-work`;
   with a separate server they go.
10. Website: `crewMode.ts`, `crewModeSwitch.ts` (`turnOnCrewMode(agent)` and the
    `turningOn` map), `CrewModeChip.tsx` (a `mode` prop), `ComposerDockView.tsx`,
    `ChatPage.tsx` and `ConductorModeCrewPanel.tsx` (renders `SwarmBoardSection` for
    swarm roots) are edited instead of a separate switch module, chip and Swarm panel.
    `turnOnCrewMode()` with no argument still targets the conductor.
11. More shared files the prototype edits for the same reasons, each to undo or move
    to a swarm-only home:
    - `validation_parts/opt_in_server_schemas.py`: `MCP_WORK_SCHEMAS` gains the five
      swarm tools (item 7's server).
    - `agent.py` (the conductor export group gains the facilitator's installer, grants
      and prompt), `agent_files.py` (`kirocrew-swarm.json` in
      `OWNED_KIRO_AGENT_FILES`; additive in the design too, 5.12) and
      `agent_parts/spec_prompts.py` (the facilitator prompt beside the conductor's).
    - `dashboard/server_runtime/mcp_routes.py` and `dashboard/route_access.py`: the
      member routes sit under `/api/work-ledger/swarm` and reuse the ledger caller gate;
      `instance_pane_allow_data.py` and `.github/pane-route-class-baseline.txt` list
      them. The design gives them their own path (5.12).
    - Website types and client: `api/client/chat.ts`, `types/index.chat.ts`,
      `types/index.ts`.
    - Docs that describe the prototype: `src/kiro_crew/docs/agents.md`,
      `src/kiro_crew/docs/work-ledger.md` and the "Swarm mode" section of
      `docs/system-specs/modules/crew-mode.md`, which says the facilitator is in
      `CONDUCTOR_TEMPLATES` so Pause all and the work ledger apply. They describe the
      build as it is and are rewritten with the implementation.
    - Existing tests edited to fit those changes: `test/test_agent_refactor_spec_bytes.py`
      (the `kirocrew-worker.json` and `kirocrew-mate-worker.json` digests and every
      `events` digest), `test_agent_refactor_contracts.py`,
      `test_agent_refactor_facade.py`, `test_agent_execution_catalog.py`,
      `test_conductor_base_work_ledger.py`, `test_crew_mode_workers.py`,
      `test_crewmate_prompts.py`, `test_mcp_work.py`, `test_work_ledger_doc.py`,
      `test_worker_agent.py`, `test_job_tools.py` and
      `website/src/components/CrewModeChip.test.tsx`. Under the design only the
      all-spec enumerations gain entries (section 8, P1).
    - New swarm-only files (`swarm_board.py`, `dashboard/handlers/swarm.py`, the
      `swarm-facilitator` skill, `SwarmBoardSection.tsx`, their tests and the locale
      strings) change no Conductor mode path.
    `crew_pause.py` and `turn_dispatch_gates.py` are not modified: the swarm hold is
    not built (item 16).

**Other gaps.**

12. No Feature Preview: the chip shows wherever Conductor mode does.
13. The start gate is a tool approval on `swarm_start`, which YOLO and Trust all answer.
    There is no swarm dispatcher: the facilitator opens the members at start itself
    with `work_dispatch` and work-ledger items (items 14 and 15), and it adds no member
    after Start, so a member's `recruit` post gets a note that this build does not add
    members; the design's dispatcher would add it within the cap. Session control is
    not checked at Start: members are dispatched with `work_dispatch`, where the
    facilitator is an ordinary caller (it is not in `caller_access.CONDUCTOR_AGENTS`),
    so with session control off each dispatch fails after the run has started.
14. Members join on first read with no membership plan; any session bound to an item
    of the chat's work ledger, the checker included, can join and vote.
15. Member items use `human_approval` and are left open at the end of a run.
16. The best-effort budget is not built: the budget is stored and shown only, there is
    no drain and no swarm hold, and the facilitator skill tells the facilitator to
    stop the run itself at the budget.
17. No run timer: expiry and quiet-period acceptance happen only when a tool is
    called, and running turns are not ended at the deadline.
18. Wakes are dropped for a running member, have no rate limit or cap, and render as
    a user bubble.
19. The completion rule counts every member that ever joined, lets one endorsement
    plus the quiet period pass, and has no withdraw.
20. The board skips unreadable lines instead of failing closed, and is not purged
    with its chat.
21. Bot members are not supported: the facilitator skill refuses them, and the board
    route only labels a joiner whose `agent_kind` is already `member`.
22. The tools line is guidance only, and the skill still offers named servers; members
    run on the ordinary worker spec.
23. Research mode is not built: there is no `verifying` state, no checker slot and no
    Add member route, and the facilitator skill offers free mode only.
24. The Start route does not exist; a run starts on the `swarm_start` approval.
25. The facilitator holds the session verbs: its grant tuple includes `session`
    (`agent_materialization/conductor_agents.py` on the branch), and the
    `swarm-facilitator` skill tells it to answer a member with `session_send`. The
    design removes both and answers members through the board (5.1, 5.3).
26. Member dispatch has no durable record: membership is read from the ledger item a
    session is bound to, there is no `dispatching` or `seeding` state, and a restart
    between a session's creation and its binding can open a second session for the
    same slot (5.3 step 4).
27. A brief may set `members_at_start` and `member_cap` to 1 (`swarm_board.parse_brief`
    on the branch), a run whose proposals have no voter and can never pass (5.5).
28. There is no style field on the board: every run is free mode. The facilitator
    skill's brief shows a `Style` line that is always `free`, with a reason, and the
    board does not record it.

## Appendix A. Line references at df290b74f1

Each symbol cited in the text, with its file and line at df290b74f1. Kept in a fenced
block so line numbers stay out of prose, as the docs rules ask.

```text
WINDOW_SECS (300)                         src/kiro_crew/dashboard/create_rate_limit.py:44
MAX_SESSION_CREATES_PER_WINDOW (20)       src/kiro_crew/dashboard/create_rate_limit.py:53
SessionCapabilities.backend (no branching) src/kiro_crew/agent_sdk/capabilities.py:108
caller_not_open                           src/kiro_crew/dashboard/session_control_parts/session_create.py:317
slot.backend stored pick ("" = no pick)   src/kiro_crew/dashboard/state_parts/slot_session.py:119
STORED_BACKEND_KIRO                       src/kiro_crew/agent_sdk/backends.py:567
ACP_BACKEND_KAS                           src/kiro_crew/agent_sdk/backends.py:467
backend_from_stored                       src/kiro_crew/agent_sdk/backends.py:1231
backend_to_stored                         src/kiro_crew/agent_sdk/backends.py:1247
resolve_selected_backend                  src/kiro_crew/agent_sdk/backends.py:1280
_live_session_off_slot_backend            src/kiro_crew/dashboard/chat_turn/model_fallback.py:102
create_session stores backend_to_stored   src/kiro_crew/dashboard/session_control_parts/session_create.py:1404
ACP_BACKEND_KIRO                          src/kiro_crew/agent_sdk/backends.py:559
DEFAULT_ACP_BACKEND (KAS)                 src/kiro_crew/agent_sdk/backends.py:571
KIRO_SELECTION_BACKEND                    src/kiro_crew/agent_sdk/backends.py:586
per-tool grant not widened on kiro/KAS    src/kiro_crew/docs/agent-spec-fields.md:1346
mirrors mount the whole server            src/kiro_crew/docs/agent-spec-fields.md:1349
dispatcher refuses a tool not included    src/kiro_crew/mcp_shared_dispatch.py:905
_requested_backend (failover hop)         src/kiro_crew/dashboard/messaging_api/spawn.py:211
session-control create uses it            src/kiro_crew/dashboard/handlers/session_control.py:526
create_session backend parameter          src/kiro_crew/dashboard/session_control_parts/session_create.py:160
slot.backend                              src/kiro_crew/dashboard/state_parts/chat_slot.py:483
acp_failover_chain (spawn and runtime)    src/kiro_crew/acp_failover_chain.py:1
_worker_unassignable_servers test         test/test_worker_agent.py:1177
parse_tools_refs (@server/tool mounts)    src/kiro_crew/agent_sdk/mcp_refs.py:88
honourToolRefs key                        src/kiro_crew/dashboard/handlers/sessions_parts/tool_policy.py:257
INCLUDE_LIST_SERVERS                      src/kiro_crew/dashboard/handlers/sessions_parts/tool_policy.py:266
OPT_IN_BIN_MCP_SERVERS                    src/kiro_crew/mcp_cleanup.py:456
KIROCREW_BIN_MCP_SERVERS                  src/kiro_crew/mcp_cleanup.py:468
_MANAGED_MCP_SERVERS                      src/kiro_crew/agent.py:670
build_agent_config                        src/kiro_crew/agent_parts/spec_build.py:615
DEFAULT_CREW_SERVERS                      src/kiro_crew/acp/default_crew_servers.py:68
is_custom_agent                           src/kiro_crew/acp/default_crew_servers.py:77
session_spec_on                           src/kiro_crew/acp/default_crew_servers.py:172
map_prompt_skills                         src/kiro_crew/agent_materialization/skill_resources.py:65
default agent tools (session, @kirocrew-core) src/kiro_crew/config/defaults.json:5
default agent allowedTools                src/kiro_crew/config/defaults.json:24
_PIPELINE_CONDUCTOR_CORE_GRANTS           src/kiro_crew/agent_parts/spec_grants.py:583
session_create (kirocrew-dashboard)       src/kiro_crew/mcp_dashboard_tool_list.py:618
session_stop                              src/kiro_crew/mcp_dashboard_tool_list.py:833
session_retry                             src/kiro_crew/mcp_dashboard_tool_list.py:881
session_continue                          src/kiro_crew/mcp_dashboard_tool_list.py:904
session_close                             src/kiro_crew/mcp_dashboard_tool_list.py:1094
session_send                              src/kiro_crew/mcp_dashboard_tool_list.py:1194
work_dispatch                             src/kiro_crew/mcp_dashboard_tool_list.py:1238
session_broadcast                         src/kiro_crew/mcp_dashboard_tool_list.py:1323
session_adopt                             src/kiro_crew/mcp_dashboard_tool_list.py:1430
session_handoff                           src/kiro_crew/mcp_dashboard_tool_list.py:1462
task_run                                  src/kiro_crew/mcp_tools/control_parts/schemas.py:174
monitor_watch                             src/kiro_crew/mcp_tools/control_parts/schemas.py:469
spawn_run                                 src/kiro_crew/mcp_tools/spawn_parts/schemas.py:384
spawn_sub_agents                          src/kiro_crew/mcp_tools/spawn_parts/schemas.py:805
workflow_run                              src/kiro_crew/mcp_tools/catalog/workflows.py:43
workflow_rerun_subtree                    src/kiro_crew/mcp_tools/catalog/workflows.py:175
skill_search                              src/kiro_crew/mcp_tools/skills.py:46
skill_fetch                               src/kiro_crew/mcp_tools/skills.py:616
_record_spawn (best-effort spawn edge)     src/kiro_crew/dashboard/session_control_parts/session_create.py:1875
_minted_node (restored created_by unverified) src/kiro_crew/dashboard/session_memory.py:449
restored creator for display only         src/kiro_crew/dashboard/slot_persistence/metadata_codec.py:1978
_lineage_minted stays False on restore    src/kiro_crew/dashboard/slot_persistence/metadata_codec.py:603
session_fork                              src/kiro_crew/mcp_dashboard_tool_list.py:771
workflow session opens as launcher        src/kiro_crew/dashboard/workflow_session_port.py:261
create_session starts empty               src/kiro_crew/dashboard/session_control_parts/session_create.py:168
_turns_started (live slot field)          src/kiro_crew/dashboard/state_parts/chat_slot.py:627
Resume all started snapshot               src/kiro_crew/dashboard/handlers/crew_pause.py:415
Resume all passes started                 src/kiro_crew/dashboard/handlers/crew_pause.py:435
cron_creator_stamp                        src/kiro_crew/dashboard/handlers/_shared_route_guards.py:122
AcpSessionHandle._track_metadata          src/kiro_crew/acp/session_handle_compaction.py:402
session handle in-flight credits          src/kiro_crew/acp/session_handle_compaction.py:433
session handle normal-turn caller         src/kiro_crew/acp/session_handle_dispatch.py:1273
_between_turn_credits                     src/kiro_crew/acp/client_usage.py:175
request_id replay (process memory)        src/kiro_crew/dashboard/session_control_replay.py:1
created_by set at mint                    src/kiro_crew/dashboard/session_control_parts/session_create.py:1261
created_by persisted at birth             src/kiro_crew/dashboard/session_control_parts/session_create.py:1557
create_session context_withheld           src/kiro_crew/dashboard/session_control_parts/session_create.py:162
withheld_from                             src/kiro_crew/session_context_scope.py:46
session_create route translation          src/kiro_crew/dashboard/handlers/session_control.py:508
lineage_parents                           src/kiro_crew/dashboard/session_memory.py:248
_HANDED_BACK                              src/kiro_crew/dashboard/handlers/crew_pause.py:302
Resume all re-hold in finally             src/kiro_crew/dashboard/handlers/crew_pause.py:446
crew_pause._live                          src/kiro_crew/crew_pause.py:216
crew_pause.holds_turn                     src/kiro_crew/crew_pause.py:653
default spec mounts @kirocrew-core        src/kiro_crew/config/defaults.json:19
_WORKER_EXCLUDED_GRANTS                   src/kiro_crew/agent_parts/spec_grants.py:558
MCP_WORK_SCHEMAS                          src/kiro_crew/validation_parts/opt_in_server_schemas.py:380
JOB_TOOLS                                 src/kiro_crew/agent_sdk/tool_search.py:342
CONDUCTOR_AGENTS                          src/kiro_crew/dashboard/session_control_parts/caller_access.py:81
_conductor_bypass                         src/kiro_crew/dashboard/session_control_parts/caller_access.py:134
_dispatch_bypass                          src/kiro_crew/dashboard/session_control_parts/caller_access.py:159
session_control_enabled                   src/kiro_crew/dashboard/session_control_parts/caller_access.py:765
member_dispatch_enabled                   src/kiro_crew/dashboard/session_control_parts/caller_access.py:785
create_session session-control gate       src/kiro_crew/dashboard/session_control_parts/session_create.py:305
agent.session_control default True        src/kiro_crew/config/sections_agent.py:1553
session_create include_lessons            src/kiro_crew/mcp_dashboard_tool_list.py:739
session_create include_memory             src/kiro_crew/mcp_dashboard_tool_list.py:746
work_dispatch agent_kind (template)       src/kiro_crew/mcp_dashboard_tool_list.py:1271
_root_row                                 src/kiro_crew/dashboard/handlers/crew_workers.py:104
_tree_workers                             src/kiro_crew/dashboard/handlers/crew_workers.py:137
api_crew_worker_approve                   src/kiro_crew/dashboard/handlers/crew_workers.py:997
api_crew_worker_steer                     src/kiro_crew/dashboard/handlers/crew_workers.py:1341
generic per-slot approve route            src/kiro_crew/dashboard/routes/sessions.py:71
crew_pause.owe_turn                       src/kiro_crew/crew_pause.py:406
Resume all hand-back (_hand_back)         src/kiro_crew/dashboard/handlers/crew_pause.py:325
client in-flight credits                  src/kiro_crew/acp/client_usage.py:177
session handle abandoned-prompt credits   src/kiro_crew/acp/session_handle_turn.py:1485
AcpPromptStats                            src/kiro_crew/acp/types.py:1468
holds_slot: chat_send                     src/kiro_crew/dashboard/chat_api/chat_send.py:938
holds_slot: chat_send                     src/kiro_crew/dashboard/chat_api/chat_send.py:987
holds_slot: chat_send                     src/kiro_crew/dashboard/chat_api/chat_send.py:1616
holds_slot: chat_send                     src/kiro_crew/dashboard/chat_api/chat_send.py:1732
holds_slot: chat_send                     src/kiro_crew/dashboard/chat_api/chat_send.py:1739
holds_turn: continue_turn                 src/kiro_crew/dashboard/chat_api/continue_turn.py:126
holds_turn: continue_turn                 src/kiro_crew/dashboard/chat_api/continue_turn.py:133
holds_slot: chat_regenerate               src/kiro_crew/dashboard/chat_regenerate.py:123
holds_slot: chat_rewind                   src/kiro_crew/dashboard/chat_rewind.py:235
holds_slot: queue_cycle                   src/kiro_crew/dashboard/chat_turn/queue_cycle.py:112
holds_slot: queue_cycle                   src/kiro_crew/dashboard/chat_turn/queue_cycle.py:132
holds_slot: queue_cycle                   src/kiro_crew/dashboard/chat_turn/queue_cycle.py:389
holds_slot: queue_drain                   src/kiro_crew/dashboard/chat_turn/queue_drain.py:657
holds_slot: queue_drain                   src/kiro_crew/dashboard/chat_turn/queue_drain.py:816
holds_slot: dispatch gate                 src/kiro_crew/dashboard/chat_turn/turn_dispatch_gates.py:953
holds_slot: limit_continue                src/kiro_crew/dashboard/limit_continue.py:251
holds_slot: goal_reminder (left)          src/kiro_crew/dashboard/goal_reminder.py:905
holds_slot: kas_workflows (left)          src/kiro_crew/dashboard/handlers/kas_workflows.py:195
holds_slot: kas_workflows (left)          src/kiro_crew/dashboard/handlers/kas_workflows.py:785
holds_slot: mate_thread_wakes (left)      src/kiro_crew/dashboard/mate_thread_wakes.py:608
holds_slot: mate_welcome (left)           src/kiro_crew/dashboard/mate_welcome.py:429
holds_turn: stale_wake (left)             src/kiro_crew/dashboard/stale_wake.py:311
holds_slot: stale_wake (left)             src/kiro_crew/dashboard/stale_wake.py:323
holds_slot: code channel resume (left)    src/kiro_crew/slack/code_channels/resume.py:675
holds_slot: nudge fire                   src/kiro_crew/slack/gateway_runtime/nudge_dashboard_fire.py:128
holds_slot: nudge fire                   src/kiro_crew/slack/gateway_runtime/nudge_dashboard_fire.py:420
holds_slot: slack inbound (left)          src/kiro_crew/slack/handler_runtime/inbound.py:1307
holds_slot: slack inbound (left)          src/kiro_crew/slack/handler_runtime/inbound.py:1364
GATEWAY_PROMPT_INJECT_KINDS reader        src/kiro_crew/dashboard/chat_regenerate.py:168
GATEWAY_PROMPT_INJECT_KINDS reader        src/kiro_crew/dashboard/chat_turn/queue_drain.py:1127
slot_is_crew_mode_root                    src/kiro_crew/crew_mode.py:662
_crew_mode_lock_refusal                   src/kiro_crew/dashboard/chat_api/agent_switch.py:307
crew_mode_migration._roots                src/kiro_crew/dashboard/crew_mode_migration.py:135
crew_mode_migration._closed_roots         src/kiro_crew/dashboard/crew_mode_migration.py:447
remote dispatch root check                src/kiro_crew/dashboard/handlers/remote_dispatch_routes.py:308
conductor dashboard block check           src/kiro_crew/dashboard_agentic.py:1760
goal-board adoption check                 src/kiro_crew/dashboard_agentic.py:1801
_WORKER_WORK_GRANTS                       src/kiro_crew/agent_parts/spec_grants.py:509
FEATURE_PREVIEW_FLAGS comment             src/kiro_crew/config/sections_dashboard.py:60
invalid_agent_kind refusal                src/kiro_crew/dashboard/session_control_parts/session_create.py:495
_hands_off_to_own_worker                  src/kiro_crew/dashboard/session_control_parts/session_create.py:1798
CONDUCTOR_TEMPLATES                       src/kiro_crew/crew_mode.py:64
APPROVAL_ROUTING_LIVE                     src/kiro_crew/crew_mode.py:122
conductor_agents                          src/kiro_crew/crew_mode.py:212
stamp_for_switch                          src/kiro_crew/crew_mode.py:222
runs_crew_mode                            src/kiro_crew/crew_mode.py:233
_row_is_root                              src/kiro_crew/crew_mode.py:392
fork template strip                       src/kiro_crew/dashboard/chat_fork_conductor.py:42
_CONDUCTOR_OWN_CHILD_AGENTS               src/kiro_crew/dashboard/chat_turn/tool_approval.py:331
_slot_is_trusted                          src/kiro_crew/dashboard/chat_turn/tool_approval.py:207
yolo_reaches                              src/kiro_crew/dashboard/state_parts/dashboard_services.py:446
_session_auto_approves                    src/kiro_crew/dashboard/chat_turn/decisions_hooks.py:736
emit_turn credits                         src/kiro_crew/crew_log/emit_turn.py:303
slot_turn_usage                           src/kiro_crew/dashboard/handlers/usage_spend.py:231
unmetered rule                            src/kiro_crew/crew_log/projection_usage.py:43
AcpClient._track_metadata                 src/kiro_crew/acp/client_usage.py:133
_track_metadata calls                     src/kiro_crew/acp/client_turn.py:981
stop_slot_turn                            src/kiro_crew/dashboard/chat_api/turn_stop.py:487
_send_prompt (no credit or token cap)     src/kiro_crew/acp/client_turn.py:1749
prompt request sent                       src/kiro_crew/acp/client_turn.py:1830
STOP_REASON_MAX_TOKENS                    src/kiro_crew/acp/types_stop.py:31
current_turn_limit_secs read              src/kiro_crew/acp/client_timeouts.py:130
_CANCEL_GRACE_SECS                        src/kiro_crew/acp/client_timeouts.py:255
abandoned prompt keeps billing            src/kiro_crew/acp/session_provider.py:321
best-effort cancel on a shared runtime    src/kiro_crew/acp/session_provider.py:733
turn dispatch gate pause check            src/kiro_crew/dashboard/chat_turn/turn_dispatch_gates.py:944
crew_pause.pause                          src/kiro_crew/crew_pause.py:364
crew_pause.resume                         src/kiro_crew/crew_pause.py:509
crew_pause.release                        src/kiro_crew/crew_pause.py:544
crew_pause file body (paused key)         src/kiro_crew/crew_pause.py:230
crew_pause.holds_slot                     src/kiro_crew/crew_pause.py:677
enqueue_or_run_prompt                     src/kiro_crew/dashboard/state_parts/slot_turns.py:867
enqueue_or_run_prompt pause check         src/kiro_crew/dashboard/state_parts/slot_turns.py:933
MAX_WAKES_PER_ITEM_PER_HOUR               src/kiro_crew/ledger_wake.py:71
GATEWAY_PROMPT_INJECT_KINDS               src/kiro_crew/dashboard/chat_utils_injected_rows.py:488
worker spec mirrored keys                 src/kiro_crew/agent_materialization/worker_agent.py:39
```
