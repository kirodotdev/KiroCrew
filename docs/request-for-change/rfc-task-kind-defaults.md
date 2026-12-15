---
title: An owner-set default model and reasoning effort per kind of sub-agent work
status: draft
author: leozhad
created: 2026-12-13
last-audited: 2026-12-13
audited-at: d2c519b74f
doc-pr: 46306
implementation-prs: [46306]
tracking-issues: [46294]
supersedes: []
superseded-by: []
---

# RFC: An owner-set default model and reasoning effort per kind of sub-agent work

Status: draft, proposed and not yet accepted. The implementation ships in the
same pull request as this document, [#46306](https://github.com/kirodotdev/KiroCrew/pull/46306), for issue
[#46294](https://github.com/kirodotdev/KiroCrew/issues/46294). Nothing is on main:
at `d2c519b74f`, `agent` has no `task_kind_models` or `task_kind_efforts` field and
`spawn_run` has no `task_kind` argument. Acceptance is requested from a maintainer.

## Summary

An owner can set a default model and a default reasoning effort for each of four
kinds of sub-agent work: `coding`, `research`, `writing` and `review`. A caller
that spawns a worker may name the kind of its task with `spawn_run`'s `task_kind`.
The worker then starts on the owner's model and effort for that kind. Only a model
or effort the call names itself outranks the kind. Both maps are empty by default,
so nothing changes until the owner sets a kind.

## Motivation

Today an owner can pin one model and one effort for every sub-agent, through
`agent.role_models.subagent` and `agent.role_efforts.subagent`. Work is not that
uniform. An owner may want review and coding workers on a strong model at high
effort, and research or writing workers on a cheaper one. The only way to get that
now is for the calling agent to name a model id on each `spawn_run`. That puts a
model choice, and the owner's spend, in the agent's hands, and it breaks when the
account stops serving that id.

A kind lets the agent say what the work is, and lets the owner decide what that
work runs on.

## Goals

- The owner chooses the model and effort for a kind of work, once, in Settings.
- A caller names only a kind, never a model or a level.
- A spawn that names no kind, or a kind the owner left unpinned, resolves exactly
  as it does without this change.
- The dashboard's model chip, the spawn receipt and the model the worker is
  served all agree.

## Non-goals

- No classifier. Nothing infers a kind from the task text, and the feature adds
  no Decisions dimension.
- No kinds beyond the closed list. An owner cannot add a kind.
- No change to `model_owner_only`, to what an agent may change, or to a session
  that is not a spawned worker.
- No change to `model.route`'s derived tiers, other than that a pinned kind is not
  routed (below).

## Design

### The kinds and how a caller picks one

The kinds are a closed vocabulary, `config.sections.TASK_KINDS`: `coding`,
`research`, `writing`, `review`. `spawn_run` takes `task_kind` as an enum of those
four, batch-wide, and a `tasks[]` object may override it for one task. The tool
describes it as: "What the work is. Picks the owner's default model and effort for
that kind, if set; only this call's own pick outranks it." `POST /api/spawn`
validates the same allow-list (`validation_parts/core_agent_schemas.py`), so a model
id or a level sent as a kind is refused.

The calling agent picks the kind from its own reading of the task, as it already
picks a label or a backend. A wrong pick costs a model choice, never a permission:
a kind only selects a row of the owner's map.

### The owner's maps

`agent.task_kind_models` maps a kind to a model id and `agent.task_kind_efforts`
maps a kind to a reasoning effort. Both are `{}` by default. Either field of a kind
may be omitted, and an omitted field defers to the next tier. An unknown kind is
dropped on load; `auto` and junk read as unset.

The Settings keys are `agent.task_kind_models.<kind>`, validated like
`agent.role_models.*` (same grammar and entitlement check, so an unserved id fails
at write time), and `agent.task_kind_efforts.<kind>`, validated against the
`EFFORT_LEVELS` enum. Both are listed as cannot-widen in the change-card catalog:
they change which model runs, not what an agent may do.

### Precedence

Highest first:

| Tier (model) | Tier (effort) |
|---|---|
| explicit per-spawn / per-session `model` | explicit per-spawn / per-session effort |
| **`agent.task_kind_models.<kind>`** | **`agent.task_kind_efforts.<kind>`** |
| `agent.role_models.subagent` or `.subagent_light` (applicable role pin) | `agent.role_efforts.subagent` or `.subagent_light` |
| the crew's own `model`, the template's `model` (spec pin), an app's `model` | the crew's own `reasoning_effort` |
| `agent.model` | role default (background workers), else `agent.reasoning_effort` |
| installed agent file / backend default | provider default |

The kind sits above the sub-agent role pins because it is the narrower choice.
This includes the `subagent_light` model and effort pins a light helper takes.
Those role pins cover sub-agents broadly, and every `spawn_run` worker is a
sub-agent. If a role pin ranked first, an owner who had set it would see every
kind default ignored, and the feature would do nothing for them.

The kind also outranks a crew's, a template's and an app's pin. That follows from
the row above: the role pin already outranks those pins for a spawn, because the
spawn passes it as its own pick. Any place for the kind between the role pin and
those pins would make the order circular. An app's background spawn is the one
exception in practice: `resolve_app_spawn_model` fills that spawn's own `model`
from `apps.<name>.model`, so there the app's pin is the caller's pick and still
outranks the kind.

An explicit model or effort on the call outranks everything, as it does today.

### Where the order is applied

- The provider factory's selection, `KiroCrewConfig.acp_effective_model`, and the
  model ladder, `config.loader.resolve_effective_model` (which the model chip and
  `session._session_model` read), place the kind just under the caller's pick.
- `KiroCrewConfig.resolve_session_effort` returns the kind's effort before the
  crew's pin and the defaults.
- The spawn passes a role pin to the factory as its own pick. Before the sharing
  plan (`run_start._sharing_plan`) or spawn receipt
  (`model_choice._spawn_effective_model`) decides whether a kind pin displaces
  it, the spawn resolves the worker's backend from the admitted execution through
  `subagent_start_backend` off-loop. The admission pricing probe cannot make that
  blocking read, so it conservatively retains the role model; a pinned kind still
  prices the start as dedicated. The model and the effort are judged apart: a
  kind that pins only an effort leaves the role model in place, and the other way
  round. A kind model outside the start backend's namespace reads as unset and
  displaces nothing.
- The light tier fills only fields left unset by both the call and an applicable
  kind pin. Its `subagent_light` model and effort therefore remain role pins below
  the narrower kind.
- `SubagentInfo.requested_model` records an applicable kind model independently
  of the factory override. The kind still reaches the factory through
  `task_kind`, while requested-versus-served comparison can report a backend that
  withheld the requested model.

### Placement and routing

A sub-agent whose kind the owner pinned starts its own process, like any model or
effort pin: the parent's shared runtime cannot switch either per session. A pinned
kind also keeps an otherwise unpinned start out of `model.route`'s derived tiers.
An unpinned kind changes neither.

### Carried through every restart

The kind is carried through the stagger queue, a continuation, a dashboard retry
of a failed run, a gateway restart (`state.json`) and a session's reset or
compaction successor (`allocation_identity`), so a run keeps its kind's model and
effort across all of them.

## Backward compatibility

Main has no kind, so no existing setup changes. A setup changes only when the owner
sets a kind and a caller names it. Then:

| Owner has set | Spawn names that kind | Result |
|---|---|---|
| only a kind pin | yes | the kind's model and effort |
| a kind pin and a plain or light sub-agent role pin | yes | the kind wins over the role pin |
| a kind pin and a crew, template or app pin | yes | the kind wins, except an app's background spawn |
| a kind model that the backend later withholds | yes | the run records the kind model as requested and reports the different served model |
| anything | no, or an unpinned kind | unchanged |
| anything, plus a model or effort on the call | yes | the call's own pick wins |

The role-pin and lower-pin rows are the change an owner can notice: someone who
already pins a sub-agent role, crew or template model and then sets a kind sees
workers of that kind leave that pin. Recording the kind model as requested adds a
warning only when the backend serves a different model; it does not change model
selection.

Turning the feature off is clearing the maps. A `git revert` of the pull request
removes the fields; a saved `task_kind_models` or `task_kind_efforts` key in
`config.json` is then kept as an unknown key and read by nothing.

## Security considerations

A caller names a kind from a closed list, never a model id or a level. What the
kind runs on is the owner's map, writable only through the two Settings paths
above, which apply the same validation as the role pins. The maps cannot widen what
an agent may do. `model_owner_only` is untouched.

## Test plan

- Unit tests in `test/test_task_kind_defaults.py`: coercion of unknown kinds and
  levels, the opt-in default, the model ladder and the effort chain (the kind over
  the crew and template pins, under the caller's pick), the factory selection
  agreeing with the ladder, the spawn surface refusing a model id or a level as a
  kind, the Settings write gate, placement, the restart paths, and
  `TestKindOutranksTheRolePin`: the receipt and the sharing plan drop a displaced
  role pin, each field displaces only its own role pin, and a kind model the
  backend cannot serve leaves the role pin in place. The rank tests fail on the
  order the pull request had before this document.
- The related backend test files around the spawn path, config and sessions.
- A real-machine run, recorded in the pull request's `## Real-machine
  verification` section. On one machine, in a throwaway home folder so
  the operator's own `~/.kiro` is never touched: set
  `agent.task_kind_models.coding` and `agent.task_kind_efforts.coding`, then
  `spawn_run(task_kind="coding")` on main (kind ignored, chat default) and on the
  pull request's head (the kind's model and effort, its own process), showing the
  served model and effort. Then one spawn with no kind on the head, showing nothing
  changed, and the same with the sub-agent role pin set, showing the kind wins. Same
  command on both builds, and a cleanup line. It runs on the packaged fake ACP
  backend (`kiro_crew.testing.fake_acp_backend`), so it needs no sign-in; a
  logging launcher records the model and effort each child process received.

## Alternatives considered

- **The role pin above the kind**, as this pull request first had it. Rejected:
  with every `spawn_run` worker a sub-agent, it makes the feature a no-op for any
  owner who has set the role pin.
- **The kind between the role pin and the crew or template pin.** Rejected: the
  role pin already outranks those pins for a spawn, so the order would be circular.
- **A classifier that infers the kind.** Rejected for now: it adds a model call to
  every spawn and a second way to be wrong. An explicit kind can be added to a
  caller's prompt; a classifier could come later as a separate proposal.
- **More role names** (for example `agent.role_models.subagent_review`). Rejected:
  it multiplies role keys for one concept, and a role names who runs, not what the
  work is.

## Open questions

- Is the closed list of four kinds the right size for a first version?
