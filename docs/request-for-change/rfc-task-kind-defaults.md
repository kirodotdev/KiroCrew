---
title: An owner-set default model and reasoning effort per kind of sub-agent work
summary: "Accepted 2026-12-15 by maintainer bolichen97 in [the design sign-off on #46306](https://github.com/kirodotdev/KiroCrew/pull/46306#issuecomment-7752266873), choosing the `subagent_<kind>` role keys. Nothing on main. Describes [#46306](https://github.com/kirodotdev/KiroCrew/pull/46306) for [#46294](https://github.com/kirodotdev/KiroCrew/issues/46294); verified at `c1740eb61f`, where `agent.role_models` has no task-kind role and `spawn_run` no `task_kind`. The implementing PR adds four sub-agent roles, `subagent_coding` / `_research` / `_writing` / `_review`, to `agent.role_models` and `agent.role_efforts`, and a closed `task_kind` on `spawn_run` that picks one the way `light` picks `subagent_light`, below only the call's own pick and above the plain and light sub-agent roles."
status: accepted
author: leozhad
created: 2026-12-13
last-audited: 2026-12-15
audited-at: c1740eb61f
doc-pr: 46306
implementation-prs: [46306]
tracking-issues: [46294]
supersedes: []
superseded-by: []
---

# RFC: An owner-set default model and reasoning effort per kind of sub-agent work

**Status:** `accepted` 2026-12-15 by maintainer bolichen97 in
[the design sign-off on #46306](https://github.com/kirodotdev/KiroCrew/pull/46306#issuecomment-7752266873), on `35caca8d3e`, choosing the role-key
shape: the four roles `subagent_coding`, `subagent_research`, `subagent_writing`
and `subagent_review` in `agent.role_models` and `agent.role_efforts` carry the
kind defaults, and nothing changes unless the owner sets one. The implementation
ships in the same pull request as this document, for issue
[#46294](https://github.com/kirodotdev/KiroCrew/issues/46294). Nothing is on main:
at `c1740eb61f`, `agent.role_models` has no task-kind role and `spawn_run` has no
`task_kind` argument.

## Summary

An owner can set a default model and a default reasoning effort for each of four
kinds of sub-agent work: `coding`, `research`, `writing` and `review`. Each kind is
a sub-agent role of its own, `subagent_<kind>`, in the existing `agent.role_models`
and `agent.role_efforts` maps. A caller that spawns a worker may name the kind of
its task with `spawn_run`'s `task_kind`, and the worker then takes that kind's role,
the way a `light` spawn takes `subagent_light`. Only a model or effort the call
names itself outranks it. The four roles are empty by default, so nothing changes
until the owner sets one.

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

- The owner chooses the model and effort for a kind of work, once, as a role pin.
- A caller names only a kind, never a model or a level.
- A spawn that names no kind, or a kind the owner left unpinned, resolves exactly
  as it does without this change.
- One mechanism maps a spawn's kind of work to a model and an effort: the role
  pins `light` already uses.
- The spawn receipt, the model the worker is asked for and the model it is served
  agree.

## Non-goals

- No classifier. Nothing infers a kind from the task text, and the feature adds
  no Decisions dimension.
- No kinds beyond the closed list. An owner cannot add a kind.
- No new Settings page rows. Like `subagent_light`, the four roles are written
  through the config, the Settings API or a change card.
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
id, a level or a role name sent as a kind is refused.

The calling agent picks the kind from its own reading of the task, as it already
picks a label or a backend. A wrong pick costs a model choice, never a permission:
a kind only selects one of the owner's role pins.

### The roles

Each kind is a sub-agent role: `subagent_coding`, `subagent_research`,
`subagent_writing` and `subagent_review` join `ROLE_MODEL_KEYS`, and
`task_kind_role(kind)` names a kind's role. They live in `agent.role_models` and
`agent.role_efforts` beside `subagent` and `subagent_light`, with the same
coercion (an unknown role is dropped on load; `auto` and junk read as unset). Either
field of a role may be left unset, and an unset field defers to the next tier.

The Settings keys are `agent.role_models.subagent_<kind>`, validated like the other
role models (same grammar and entitlement check, so an unserved id fails at write
time), and `agent.role_efforts.subagent_<kind>`, validated against the
`EFFORT_LEVELS` enum. Both are listed as cannot-widen in the change-card catalog:
they change which model runs, not what an agent may do.

### Precedence

Highest first:

| Tier (model) | Tier (effort) |
|---|---|
| explicit per-spawn / per-session `model` | explicit per-spawn / per-session effort |
| **`agent.role_models.subagent_<kind>`** | **`agent.role_efforts.subagent_<kind>`** |
| `agent.role_models.subagent_light` (a light spawn) | `agent.role_efforts.subagent_light` |
| `agent.role_models.subagent` | `agent.role_efforts.subagent` |
| the crew's own `model`, the template's `model` (spec pin), an app's `model` | the crew's own `reasoning_effort` |
| `agent.model` | role default (background workers), else `agent.reasoning_effort` |
| installed agent file / backend default | provider default |

A kind's role is the narrower sub-agent role, so for each field it comes before
the plain `subagent` pin, as `subagent_light` does for a light spawn. Those plain
pins cover sub-agents broadly, and every `spawn_run` worker is a sub-agent; if they
ranked first, an owner who had set one would see every kind ignored. The kind's
role also comes before `subagent_light`: a light helper that names a kind is still
that kind of work.

Like every role pin, a kind's pin is passed as the spawn's own pick, so it outranks
a crew's, a template's and an app's pin. An app's background spawn is the one
exception in practice: `resolve_app_spawn_model` fills that spawn's own `model` from
`apps.<name>.model`, so there the app's pin is the caller's pick and still outranks
the kind.

An explicit model or effort on the call outranks everything, as it does today.

### Where the order is applied

One reader, `model_choice._kind_role_pins`, returns a kind's role pins, and each
place that applies the plain role pin asks it first:

- The sharing plan (`run_start._sharing_plan`), which hands the provider factory
  the spawn's model and `reasoning_effort_override`. The kind's pins are pins from
  there on, so the factory, the session ladder and a session's reset or compaction
  successor carry them as they carry the plain role pin, with no kind of their own.
- The spawn receipt (`model_choice._spawn_effective_model`).
- The light-tier fill in `/api/spawn`, which fills only fields both the call and the
  kind's role left unset.
- The `model.route` skip (`_task_kind_pins_model`).

A kind's model outside the start backend's namespace reads as unset, so the plain
role pin keeps its place. Before that judgment the spawn resolves the worker's
backend from the admitted execution through `subagent_start_backend` off-loop. The
admission pricing probe cannot make that blocking read, so it keeps the plain role
model.

### Placement and routing

A kind's pins are placed like any role pin: a model shares the parent's runtime only
where that runtime can put one session on it, and an effort starts the sub-agent in
its own process. A pinned kind also keeps an otherwise unpinned start out of
`model.route`'s derived tiers. An unpinned kind changes neither.

### Carried through every restart

The kind is carried through the stagger queue, a continuation, a dashboard retry
of a failed run and a gateway restart (`state.json`), so each new start of the run
selects the same role. A session's reset or compaction successor needs nothing more:
it keeps the model and effort the start was given.

## Backward compatibility

Main has no task-kind role, so no existing setup changes. A setup changes only when
the owner pins a kind's role and a caller names that kind. Then:

| Owner has set | Spawn names that kind | Result |
|---|---|---|
| only a kind's role | yes | that role's model and effort |
| a kind's role and the plain or light sub-agent role | yes | the kind's role wins, field by field |
| a kind's role and a crew, template or app pin | yes | the kind's role wins, except an app's background spawn |
| a kind model that the backend later withholds | yes | the run records the kind model as requested and reports the different served model |
| anything | no, or an unpinned kind | unchanged |
| anything, plus a model or effort on the call | yes | the call's own pick wins |

The role-pin and lower-pin rows are the change an owner can notice: someone who
already pins a sub-agent role, crew or template model and then pins a kind sees
workers of that kind leave that pin.

Turning the feature off is clearing the four roles. A `git revert` of the pull
request removes them from `ROLE_MODEL_KEYS`; a saved `subagent_<kind>` key in
`config.json` is then dropped on load like any unknown role.

## Security considerations

A caller names a kind from a closed list, never a model id or a level. What the
kind runs on is the owner's role pin, writable only through the Settings paths
above, which apply the same validation as the other role pins. The pins cannot
widen what an agent may do. `model_owner_only` is untouched.

## Test plan

- Unit tests in `test/test_task_kind_defaults.py`: each kind is a role key and there
  is no second map (neither the config nor the session ladder takes a kind), the
  opt-in default, role coercion of the kind roles, `TestKindOutranksTheRolePin` (the
  receipt and the sharing plan take the kind's pins over the plain ones, each field
  on its own, a kind model the backend cannot serve leaves the role pin, the
  admission probe keeps the role model, the plan judges the kind on the worker's
  own backend, the light fill stays below the kind, and the pins reach the factory
  as the spawn's own), the spawn surface refusing a model id, a level or a role as a
  kind, the Settings write gate, placement, and the restart paths.
- The related backend test files around the spawn path, config and sessions.
- A real-machine run, recorded in the pull request's `## Real-machine
  verification` section. On one machine, in a throwaway home folder so the
  operator's own `~/.kiro` is never touched: pin `agent.role_models.subagent_coding`
  and `agent.role_efforts.subagent_coding`, then `spawn_run(task_kind="coding")` on
  main (kind ignored, chat default) and on the pull request's head (the kind's model
  and effort), showing the served model and effort. Then one spawn with no kind on
  the head, showing nothing changed, and the same with the plain sub-agent role pin
  set, showing the kind wins. Same command on both builds, and a cleanup line. It
  runs on the packaged fake ACP backend (`kiro_crew.testing.fake_acp_backend`), so
  it needs no sign-in; a logging launcher records the model and effort each child
  process received.

## Alternatives considered

- **Their own maps, `agent.task_kind_models` and `agent.task_kind_efforts`**, as
  this pull request first had it, resolved inside the provider factory and ranked
  above the role pins. Rejected: on main `light` already maps a kind of work the
  spawn names ("search, lookup, run-and-report, summarize") to a model and effort
  through `subagent_light`, so a second family would mean two mechanisms and a
  ranking rule between them that every spawn path has to keep in sync.
- **The plain role pin above the kind.** Rejected: with every `spawn_run` worker a
  sub-agent, it makes the feature a no-op for any owner who has set that pin.
- **A classifier that infers the kind.** Rejected for now: it adds a model call to
  every spawn and a second way to be wrong. An explicit kind can be added to a
  caller's prompt; a classifier could come later as a separate proposal.

## Open questions

- Is the closed list of four kinds the right size for a first version?
- Should the Settings page list the task-kind roles, and `subagent_light`, beside
  the plain sub-agent row?
