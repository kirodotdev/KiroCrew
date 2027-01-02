---
title: Conductor worker guidance and repo conductor rules (v0, conductor mode chats only)
summary: "v0 shipped in [#50644](https://github.com/kirodotdev/KiroCrew/pull/50644); left Feature previews on 2026-12-20 by maintainer bolichen97's ruling (`docs/decisions/2026-12-20-worker-grill-and-worker-guidance-graduate-from-feature-previews.md`): on in every build but LTS, with no switch. Answers [#47375](https://github.com/kirodotdev/KiroCrew/issues/47375); acceptance requested from a maintainer. Verified at `5746ad4dfd2`: a conductor mode chat dispatches `kirocrew-worker` for every leaf item (the `which_agent` section of `agent_parts/spec_prompts.py`), `WORK_DISPATCH_SCHEMA` takes no profile and no tool narrowing, and the only conductor setting is the global `agent.crew_mode_agent`. Proposes, for conductor mode chats only, worker profiles in `.kiro/crew/workers/*.md` that extend `kirocrew-worker`, repo rules in `.kiro/crew/conductor.md`, a per-chat allowed list and default stored on the ledger goal record, and a profile chip on the Board. Amended 2026-12-14: every usable file is offered, with no per-chat list or default."
status: draft
author: zejiangg
created: 2026-12-04
last-audited: 2026-12-20
audited-at: a43d0315582
doc-pr: 47382
implementation-prs: [50644]
tracking-issues: [47375]
supersedes: []
superseded-by: []
revision: 3
---

# RFC: Conductor worker guidance and repo conductor rules

**Status:** draft. v0 shipped in
[#50644](https://github.com/kirodotdev/KiroCrew/pull/50644) behind the
`conductor_worker_guidance` Feature Preview. On 2026-12-20 maintainer bolichen97
ruled that it leaves Feature previews: it is on in every build but LTS, with no
switch (`docs/decisions/2026-12-20-worker-grill-and-worker-guidance-graduate-from-feature-previews.md`).
The LTS edition, which does not offer conductor mode, reads nothing here. It
answers [#47375](https://github.com/kirodotdev/KiroCrew/issues/47375); acceptance
requested from a maintainer. Every claim was checked at `origin/main`
`4132a6d9d1f`; the graduation at `a43d0315582`. Citations name a file and a symbol.

- **Amended 2026-12-06 (owner decision):** "worker profiles" become **worker
  guidance**: named text only, no new agent-definition format. The `model`,
  `effort`, `skills`, `tools`, `excludedTools` and `mcp` fields, the tool and
  MCP narrowing, and the `session_create` narrowing work are removed. A new
  section says why this is not a custom agent and how it relates to Bot dynamic
  capabilities. The first version merged in
  [#47382](https://github.com/kirodotdev/KiroCrew/pull/47382); the file name is
  kept so links to it still work.

## Summary

A conductor mode chat gets named **worker guidance**: markdown files whose
body is extra text for one kind of item. The conductor picks one per item, by
description. The worker is always the stock `kirocrew-worker`; guidance only
adds text after its prompt and **grants nothing**. A repo can also add
**conductor rules** in one file. The owner picks, per chat, which guidance
files the chat may use from a new composer chip, and the Board shows which
guidance each item ran with.

v0 covers conductor mode chats only. Normal chat (`spawn_run`) and Bots come
later; workflows are not a target.

## Problem

| Today | Where |
|---|---|
| Every leaf item gets the same worker. The prompt's "Which agent" table sends a leaf to `kirocrew-worker`, a large item to a child `kirocrew-conductor`, or a fit to a `select_crew` crew. | `agent_parts/spec_prompts.py`, the `which_agent` section |
| Per-item instructions are retyped into every call's `seed`. Nothing named or reusable. | `validation_parts/messaging_session_schemas.py`, `WORK_DISPATCH_SCHEMA` |
| The only conductor setting is `agent.crew_mode_agent`: one global key that swaps the whole conductor, which must then re-implement the ledger contract. | `config/sections_agent.py`, `crew_mode_agent` |
| A repo cannot tell the conductor how to plan (budgets, split rules, which guidance for which files). | no such file is read |

The worker does not lack abilities. `kirocrew-worker` mirrors the default
agent's tools, grants and MCP servers (`agent_materialization/worker_agent.py`,
`_WORKER_MIRRORED_SHAPES`) and its `skill://` resources
(`_mirror_worker_skill_resources`), plus the work-ledger server. Tools outside
its job set load on demand (`agent_sdk/tool_search.py`, `JOB_TOOLS`), and a
skill loads when the worker asks for it. What is missing is a way to tell one
kind of worker what this repo expects, once.

So the owner cannot say "test items get these notes" once, for one repo, and
see that it happened.

## Why not a custom agent, and how this relates to Bot dynamic capabilities

| | Kiro custom agent | Bot dynamic capabilities / worker kit | Worker guidance (this RFC) |
|---|---|---|---|
| What it changes | a whole session: prompt, tools, MCP servers, hooks | what a Bot's worker can **use**: servers, skills, resources, grants | what a conductor's worker is **told** |
| Who changes it | the person who writes the file | the owner, on an approval card or the worker-kit route | the person who writes the file; the owner picks it per chat |
| Where it lives | `.kiro/agents/<name>.json` | the crewmate's own agent file | `.kiro/crew/workers/<name>.md` |
| Can report to the ledger | not by default (see below) | yes (`kirocrew-mate-worker`) | yes (stock `kirocrew-worker`) |

- **A custom agent does not get the worker contract.** It configures a whole
  session and brings its own prompt, so it lacks the stock worker prompt's
  reporting contract (`agent_materialization/worker_agent.py`,
  `worker_prompt`). The ledger server `kirocrew-work` is `opt_in` (`agent.py`,
  `_MANAGED_MCP_SERVERS`), so no spec-writing loop gives it to an agent; only
  the installers that build Crew's own workers and conductors add it
  (`agent_materialization/worker_agent.py`, `_write_worker_spec`;
  `agent_materialization/conductor_agents.py`, `_conductor_mcp_servers`). An
  owner can mount it by hand in their own user-level agent file, but a
  checkout-defined agent under `<repo>/.kiro/agents/` keeps only `name,
  description, prompt, tools, excludedTools, model` and no servers at all
  (`acp/harness/kas_spec_projection.py`, `PROJECT_SPEC_HONOURED_KEYS`), so a
  worker built from a repo's agent has no `work_report`.
- **Bot dynamic capabilities change what a worker can use, with owner
  approval.** `crewmate_dynamic_capabilities.py` (`FIELD =
  "dynamic_capabilities"`) gates `find_capabilities` and `request_capabilities`,
  whose grant lands on an owner card. The worker kit
  (`mate_worker_kit.py`, `KIT_KEYS`; route
  `dashboard/handlers/member_worker_kit.py`, `api_member_worker_kit`) copies
  another agent's servers, skills, resources and approvals into the crewmate's
  file, and fills that file's one `prompt` slot. Both write the crewmate's
  agent file. Worker guidance writes no agent file, adds no ability and is
  read for conductor mode chats only, so in v0 the two never touch the same
  field or the same worker.
- **Steering is the wrong place.** Kiro steering already has `always`,
  `manual`, `auto` and `fileMatch` inclusion
  (`src/kiro_crew/docs/steering-and-hooks.md`; `acp/kas_steering.py`), but no
  mode scopes a file to one kind of worker: steering is read by every session
  in the workspace. The default agent ships the `file://.kiro/steering/**/*.md`
  glob (`config/defaults.json`) and `kirocrew-worker` keeps it
  (`agent_materialization/worker_agent.py`, `_mirror_worker_skill_resources`),
  so an `always` file meant for one kind of worker would reach the main chat
  too. Hence a worker-only folder.

## v0 proposal

| # | Piece | What it does |
|---|---|---|
| 1 | Worker guidance | `<layer>/.kiro/crew/workers/<name>.md`. The conductor sees each file's `name` and `description` and picks one per item. `work_dispatch` gets `guidance=<name>`. The gateway still starts `kirocrew-worker` with `agent_kind=template`, and appends the body after the stock worker prompt. |
| 2 | Conductor rules | `<layer>/.kiro/crew/conductor.md`, appended after the stock conductor prompt under a labelled heading. Global first, then project. |
| 3 | Per-chat settings | A ⚙ chip in the conductor chat's composer: which guidance files this chat may use, and its default. Stored on the conductor's ledger goal record. Never written back to files. |
| 4 | Board chip | Each item shows its guidance name: `test-writer`. |

### Dispatch flow

```
conductor plans an item
   │  reads: guidance allowed in this chat (name, description, source)
   ▼
work_dispatch(agent="kirocrew-worker", agent_kind="template",
              guidance="test-writer", title, acceptance, seed, ...)
   │
gateway: allowed in this chat? ──no──> refused guidance_not_allowed
   │ yes
   ▼
stock kirocrew-worker, its prompt unchanged
+ guidance body appended under "Worker guidance (from <path>)"
   │
item record stores {guidance name, source path, content hash}
```

| Rule | v0 |
|---|---|
| `guidance` omitted | the chat's default guidance; none set = stock `kirocrew-worker` with no added text, as today |
| Unknown name | refused `guidance_unresolved`, no fallback |
| `model`, `reasoning_effort`, `skills`, `backend` | per-call fields, exactly as today; guidance sets none of them |
| `agent` with `guidance` | must be `kirocrew-worker` with `agent_kind="template"`; anything else is refused |
| Large item -> child conductor | unchanged; the child conductor inherits the parent chat's allowed list |

New backend work, none of which exists today: `WORK_DISPATCH_SCHEMA` gains
an optional `guidance` field; the gateway reads the two file layers, checks the
chat's allowed list, appends the body and writes the name, path and hash on the
item record.

## File format

`<repo>/.kiro/crew/workers/test-writer.md`:

```markdown
---
name: test-writer
description: Writes and fixes tests. Use for items whose acceptance is a test run.
---
Run the repo's test command before you report done. Paste the real output.
Load the kirocrew-worktree-dev skill before you touch the checkout.
```

| Field | Required | Meaning |
|---|---|---|
| `name` | yes | id; must match the file name |
| `description` | yes | when the conductor should use it |
| body | no | appended after the stock worker prompt, under `Worker guidance (from <path>)` |

Any other key (`model`, `effort`, `skills`, `tools`, `excludedTools`, `mcp`,
and so on) is ignored and listed as ignored in the read-only Settings view. A
body may name a skill in prose; the worker loads it the way it loads any skill
today.

`<repo>/.kiro/crew/conductor.md` is plain markdown, no frontmatter.

## Precedence

Three layers. Right wins.

```
global ~/.kiro/crew/  ->  project <repo>/.kiro/crew/  ->  this conductor chat
```

The project layer is the workspace root, the same place `conductor.md` lives.

| Kind | Rule |
|---|---|
| Guidance with the same `name` | the project file replaces the global one |
| Conductor rules | joined: global, then project |
| Chat: allowed guidance | a subset of the files the two layers define |
| Chat: default guidance | used only when a call omits `guidance` |

Above all three: the governance ceiling, the sandbox tier and approval mode.
No layer here can change them.

Existing global keys stay as they are and keep governing normal chat:
`agent.subagent_timeout_secs`, `agent.subagent_memory`, `model`,
`role_models`, `reasoning_effort`.

## Safety

A cloned repo is untrusted input. Guidance and conductor rules are text only.

| A repo file may | A repo file may not |
|---|---|
| add prompt text (guidance body, `conductor.md`) | replace or remove the stock conductor or worker prompt |
| name a skill in prose | grant a tool, an MCP server, a skill, a model or an approval |
| | change approval mode, sandbox tier, trust or auto-approve |
| | touch memory scope or the ledger's caps |

Prompt text from a repo is data, not authority: it sits under a heading that
names its path, after the stock prompt, the way `AGENTS.md` and steering already
load. The item record keeps the file's path and hash, so the owner can see
what ran.

## UX

**Composer chip** (conductor mode chats; beside the existing conductor mode
chip, `components/CrewModeChip.tsx`):

```
┌──────────────────────────────────────────────────────────┐
│ Ask the conductor...                                     │
├──────────────────────────────────────────────────────────┤
│ [⚡ Conductor] [⚙ Guidance: 2]           main  ▸ Send     │
└──────────────────────────────────────────────────────────┘
```

**Popover** (click ⚙):

```
┌ Worker guidance for this chat ───────────────────────┐
│ ☑ test-writer       project  .kiro/crew/workers/…    │
│ ☑ ui-fixer          global   ~/.kiro/crew/workers/…  │
│ ☐ reviewer          project  .kiro/crew/workers/…    │
│                                                      │
│ Default   [none ▾]                                   │
│ Rules     ~/.kiro/crew/conductor.md · .kiro/crew/…   │
│                                       [View files]   │
└──────────────────────────────────────────────────────┘
```

Read-only list of files; editing is by hand in v0.

**Board item** (`pages/CrewBoardPage.tsx`, `ConductorModeCrewPanel.tsx`):

```
┌ it_3 Add pagination tests ─────────── running · 12m ┐
│ [test-writer]                                       │
└─────────────────────────────────────────────────────┘
```

Hover shows the guidance file's source path. An item without guidance shows no
chip.

## Out of scope (v0)

| Deferred to v1 | Not planned |
|---|---|
| normal chat (`spawn_run`) | workflows |
| Bots (and a Bot that conducts) | a new agent-definition format |
| ledger-event hooks (`item.done` and so on) | per-worker tool, MCP, model or skill fields |
| `.claude/` import | |
| a UI editor that writes guidance files | |

## Open questions

| # | Question | Default |
|---|---|---|
| 1 | Can the chat change its allowed list after the first item is dispatched? | Yes; it applies to the next dispatch only |
| 2 | Does a child conductor's own ⚙ narrow further? | Yes, as a subset of its parent's list |
| 3 | Should guidance be read fresh at each dispatch or once per chat? | At each dispatch; the item records the hash it used |
| 4 | A `.local` personal file layer, as Claude Code has? | Not in v0 |
| 5 | When Bots come in v1, where does guidance sit beside the worker kit's `prompt` slot? | After it; the kit's slot stays the owner-approved one. Decide in the v1 RFC |

## Amendment 2026-12-11: Bot dynamic capabilities has no switch

Owner decision 2026-12-11 removed `crewmate_dynamic_capabilities.py` and the
per-Bot `dynamic_capabilities` field. `find_capabilities` and
`request_capabilities` work for every Bot, and a grant still lands only on an
owner card. The comparison above stands; only "gates" no longer applies.

## Amendment 2026-12-14: every file is offered, no per-chat choice

Owner decision 2026-12-14: worker guidance should be as simple as
`conductor.md`, and the conductor's pick should be visible. This replaces row 3
of the v0 table, the "allowed in this chat?" step and the `guidance` omitted
row of the dispatch flow, the two "Chat:" rows of Precedence, and open
questions 1 and 2:

- Every usable file in `~/.kiro/crew/workers/` and the chat's
  `<workspace>/.kiro/crew/workers/` is offered at once. A workspace file still
  replaces a global one of the same name.
- There is no per-chat allowed list and no default: the ⚙ popover has no tick
  boxes and no default picker, `guidance_not_allowed` is gone, and an item
  that omits `guidance` runs with none. A child conductor is offered the files
  of its own workspace. `guidance_unresolved` still refuses an unknown or
  broken name.
- The popover lists each file by name under its layer's heading (Global, This
  workspace), laid out like the conductor.md rows; a name opens the file's
  description, as the conductor's turn note shows it, and its path. It says
  when a workspace file hides a global one, and, behind a "How the conductor
  picks" fold, how the conductor picks: one file per task whose description
  fits the work, none when nothing fits. The Board item label shows the pick.
- A `worker_guidance {allowed, default}` an older build stored on a ledger
  header is kept as stored and read by nothing; no ledger is rewritten.
