---
title: Conductor worker profiles and repo conductor rules (v0, conductor mode chats only)
status: draft
author: zejiangg
created: 2026-12-04
last-audited: 2026-12-04
audited-at: 5746ad4dfd2
doc-pr: null
implementation-prs: []
tracking-issues: [47375]
supersedes: []
superseded-by: []
---

# RFC: Conductor worker profiles and repo conductor rules

**Status:** draft. Nothing built; this document changes no code. It answers
[#47375](https://github.com/kirodotdev/KiroCrew/issues/47375); acceptance
requested from a maintainer. Every claim was checked at `origin/main`
`5746ad4dfd2`. Citations name a file and a symbol.

## Summary

A conductor mode chat gets named **worker profiles**: markdown files with
frontmatter that the conductor picks from, one per item, by description. A
profile always **extends** the stock `kirocrew-worker`; it is never a new Kiro
agent. A repo can also add **conductor rules** in one file. The owner narrows
both per chat from a new composer chip, and the Board shows which profile each
item ran with.

v0 covers conductor mode chats only. Normal chat (`spawn_run`) and Bots come
later; workflows are not a target.

## Problem

| Today | Where |
|---|---|
| Every leaf item gets the same worker. The prompt's "Which agent" table sends a leaf to `kirocrew-worker`, a large item to a child `kirocrew-conductor`, or a fit to a `select_crew` crew. | `agent_parts/spec_prompts.py`, the `which_agent` section |
| Per-item shape is typed into every call: `work_dispatch` takes `model`, `reasoning_effort`, `backend`, `trigger_skills`, `seed`. Nothing named or reusable. | `validation_parts/messaging_session_schemas.py`, `WORK_DISPATCH_SCHEMA` |
| `work_dispatch` cannot narrow a worker's tools. | same schema; `session_create.py` takes no tool list |
| The only conductor setting is `agent.crew_mode_agent`: one global key that swaps the whole conductor, which must then re-implement the ledger contract. | `config/sections_agent.py`, `crew_mode_agent` |
| A repo cannot tell the conductor how to plan (budgets, split rules, which worker for which files). | no such file is read |
| A project agent under `.kiro/agents/` keeps only `name, description, prompt, tools, excludedTools, model`: no MCP servers, so it cannot reach `@kirocrew-work`. | `acp/harness/kas_spec_projection.py`, `PROJECT_SPEC_HONOURED_KEYS` |

So the owner cannot say "test items go to a Sonnet worker with the worktree
skill and these notes" once, for one repo, and see that it happened.

## A profile is not a Kiro agent

| | Kiro agent | Claude Code sub-agent | Crew worker profile (this RFC) |
|---|---|---|---|
| What it configures | a whole session: prompt, tools, MCP servers, hooks | a delegation target the main agent hands a task to | a delegation target the conductor hands an item to |
| Who picks it | the person, at session start | the main agent, by `description` | the conductor, by `description` |
| Prompt | replaces | its own | **appended** after the stock worker prompt |
| Ledger contract | must re-implement | n/a | inherited from `kirocrew-worker` |
| File | `.kiro/agents/<name>.json` | `.claude/agents/<name>.md` | `.kiro/crew/workers/<name>.md` |

A profile follows the Claude Code sub-agent idea, not the Kiro agent one.

## v0 proposal

| # | Piece | What it does |
|---|---|---|
| 1 | Worker profiles | `<layer>/.kiro/crew/workers/*.md`. The conductor sees each profile's `name` and `description` and picks one per item. `work_dispatch` gets `profile=`. The gateway resolves it to `agent=kirocrew-worker`, `agent_kind=template`, plus the profile's fields. |
| 2 | Conductor rules | `<layer>/.kiro/crew/conductor.md`, appended after the stock conductor prompt under a labelled heading. Global first, then project. |
| 3 | Per-chat settings | A ⚙ chip in the conductor chat's composer: which profiles this chat may use, and its default profile. Stored on the conductor's ledger goal record. Never written back to files. |
| 4 | Board chip | Each item shows its profile: `test-writer · sonnet`. |

### Dispatch flow

```
conductor plans an item
   │  reads: profiles allowed in this chat (name, description, source)
   ▼
work_dispatch(profile="test-writer", title, acceptance, seed, ...)
   │
gateway: allowed in this chat? ──no──> refused profile_not_allowed
   │ yes
   ▼
agent=kirocrew-worker, agent_kind=template
+ model / effort / trigger_skills / tool narrowing from the profile
+ profile body appended to the worker prompt
   │
item record stores {profile, source path, content hash}
```

| Rule | v0 |
|---|---|
| `profile` omitted | the chat's default profile; none set = stock `kirocrew-worker`, as today |
| Unknown name | refused `profile_unresolved`, no fallback |
| Explicit `model` / `reasoning_effort` on the call | still win over the profile (still checked by the model guard) |
| `agent` with `profile` | `agent` must be omitted or `kirocrew-worker`; anything else is refused |
| Large item -> child conductor | unchanged; the child conductor inherits the parent chat's allowed list |

New backend work, none of which exists today:

| Piece | Why |
|---|---|
| `session_create` takes a tool narrowing for a template session | `tools` / `excludedTools` |
| `session_create` takes an MCP server narrowing | `mcp` |
| `WORK_DISPATCH_SCHEMA` makes `agent` optional when `profile` is set | `agent` is `required=True` today |

## File format

`<repo>/.kiro/crew/workers/test-writer.md`:

```markdown
---
name: test-writer
description: Writes and fixes tests. Use for items whose acceptance is a test run.
model: claude-sonnet-4.5        # optional; must pass the model guard
effort: medium                  # optional
skills: [kirocrew-dev/kirocrew-worktree-dev]   # becomes trigger_skills
tools: [fs_read, fs_write, execute_bash]       # optional; a SUBSET of kirocrew-worker's
excludedTools: [web_fetch]      # optional
mcp: [playwright-mcp]           # optional; only servers already in the owner's config
---
Run the repo's test command before you report done. Paste the real output.
```

| Field | Required | Meaning |
|---|---|---|
| `name` | yes | id; must match the file name |
| `description` | yes | when the conductor should use it |
| `model`, `effort` | no | defaults for the worker |
| `skills` | no | skill keys the owner already has |
| `tools`, `excludedTools` | no | narrow the stock worker's tools |
| `mcp` | no | narrow to these of the owner's configured servers |
| body | no | appended after the stock worker prompt, under `Project notes (from <path>)` |

Unknown keys are ignored and listed in the read-only Settings view.

`<repo>/.kiro/crew/conductor.md` is plain markdown, no frontmatter.

## Precedence

Three layers. Right wins.

```
global ~/.kiro/crew/  ->  project <repo>/.kiro/crew/  ->  this conductor chat
```

| Kind | Rule |
|---|---|
| Profile with the same `name` | the right layer replaces the whole profile (no field mixing) |
| Conductor rules | joined: global, then project |
| Chat: allowed profiles | a subset of the profiles the two file layers define |
| Chat: default profile | used only when a call omits `profile` |
| Explicit `work_dispatch` fields | win over the profile |

Above all three: the governance ceiling, the sandbox tier and approval mode.
No layer here can change them.

Existing global keys stay as they are and keep governing normal chat:
`agent.subagent_max_turns`, `agent.subagent_timeout_secs`,
`agent.subagent_memory`, `model`, `role_models`, `reasoning_effort`.

## Safety

A cloned repo is untrusted input. A repo file can only **narrow**.

| A repo file may | A repo file may not |
|---|---|
| add prompt text (profile body, `conductor.md`) | replace or remove the stock conductor or worker prompt |
| narrow tools, add `excludedTools` | add a tool `kirocrew-worker` lacks |
| pick MCP servers already in the owner's config | add or start an MCP server |
| pick skills the owner already has | install a skill |
| pick a model the model guard allows | change approval mode, sandbox tier, trust or auto-approve |
| | touch memory scope or the ledger's caps |

Prompt text from a repo is data, not authority: it sits under a heading that
names its path, after the stock prompt, the way `AGENTS.md` and steering already
load. The item record keeps the profile's path and hash, so the owner can see
what ran.

## UX

**Composer chip** (conductor mode chats; beside the existing conductor mode
chip, `components/CrewModeChip.tsx`):

```
┌──────────────────────────────────────────────────────────┐
│ Ask the conductor...                                     │
├──────────────────────────────────────────────────────────┤
│ [⚡ Conductor] [⚙ Workers: 3]            main  ▸ Send     │
└──────────────────────────────────────────────────────────┘
```

**Popover** (click ⚙):

```
┌ Workers for this chat ───────────────────────────────┐
│ ☑ kirocrew-worker   built-in                         │
│ ☑ test-writer       project  .kiro/crew/workers/…    │
│ ☑ ui-fixer          global   ~/.kiro/crew/workers/…  │
│ ☐ reviewer          project  .kiro/crew/workers/…    │
│                                                      │
│ Default   [test-writer ▾]                            │
│ Rules     ~/.kiro/crew/conductor.md · .kiro/crew/…   │
│                                       [View files]   │
└──────────────────────────────────────────────────────┘
```

Read-only list of files; editing is by hand in v0.

**Board item** (`pages/CrewBoardPage.tsx`, `ConductorModeCrewPanel.tsx`):

```
┌ it_3 Add pagination tests ─────────── running · 12m ┐
│ [test-writer · sonnet]                              │
└─────────────────────────────────────────────────────┘
```

Hover shows the profile's source path. An item without a profile shows no chip.

## Out of scope (v0)

| Deferred to v1 | Not planned |
|---|---|
| normal chat (`spawn_run`) | workflows |
| Bots (and a Bot that conducts) | a profile that is a separate Kiro agent |
| ledger-event hooks (`item.done` and so on) | |
| `.claude/` import | |
| a UI editor that writes profile files | |

## Open questions

| # | Question | Default |
|---|---|---|
| 1 | Should a repo profile that pins a pricier model need the owner's consent once per folder? | No in v0: the model guard already bounds it; revisit with hooks in v1 |
| 2 | Can the chat change its allowed list after the first item is dispatched? | Yes; it applies to the next dispatch only |
| 3 | Does a child conductor's own ⚙ narrow further? | Yes, as a subset of its parent's list |
| 4 | Should profiles be read fresh at each dispatch or once per chat? | At each dispatch; the item records the hash it used |
| 5 | A `.local` personal file layer, as Claude Code has? | Not in v0 |
