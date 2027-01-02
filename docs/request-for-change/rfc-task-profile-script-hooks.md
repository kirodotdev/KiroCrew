---
title: Task profiles decide their own agent's script hooks
summary: "Accepted by maintainer bolichen97 on 2026-12-22 ([decision](https://github.com/kirodotdev/KiroCrew/pull/54399#issuecomment-7940607270)): option C. A `task` profile naming `capabilities.script_hooks` decides its agent's spec hooks; it may widen a `user` spec's hooks on a sealed host and only narrow a `project` spec's. Code in [#54399](https://github.com/kirodotdev/KiroCrew/pull/54399); nothing on main, verified at `9c4c4f5f930e`."
status: accepted
author: rnoack1
created: 2026-12-17
last-audited: 2026-12-24
audited-at: 9c4c4f5f930e
doc-pr:
implementation-prs: [54399]
tracking-issues: [54398]
supersedes: []
superseded-by: []
---

# RFC: Task profiles decide their own agent's script hooks

Status: accepted by maintainer bolichen97 on 2026-12-22 ([decision](https://github.com/kirodotdev/KiroCrew/pull/54399#issuecomment-7940607270)): option C. The code is in [#54399](https://github.com/kirodotdev/KiroCrew/pull/54399). Nothing is on main. Measured at main `9c4c4f5f930e`.

## Summary

A governance profile bound to an agent (`{"bind": {"type": "task", "id": "<agent>"}}`)
already decides that agent's tool calls and spawns. It does not decide that agent's
own script hooks: every `capabilities.script_hooks` check asks with the session key
only, so the surface profile (`cron`, `subagent`, ...) always answers. #54399 makes a
`task` profile that **names** `capabilities.script_hooks` have a say over its agent's
spec hooks. A `task` profile that leaves the row out changes nothing.

One question is a maintainer's to settle, because it moves a trust boundary: when
that row **enables** hooks, may it run the agent's hooks where the surface profile
refuses them? This RFC lays out the options and recommends one.

## Motivation

### Current state

- `resolve_active_scope` (`platform/governance_profiles.py`) resolves
  app bind → task bind (the agent) → surface bind, most specific first, and the
  tool gate (`hook_runtime/governance_gate.py`, `_governance_denial`) and the spawn
  gate (`subagent_parts/agent_policy.py`, `_vet_spawn_governance`) pass the agent.
  For tool calls and spawns, an agent's `task` profile answers in place of the
  surface's, in both directions.
- `capabilities.messaging` and `capabilities.browse` use the other rule: the
  surface or app profile is asked first, then each `task` profile is asked alone,
  and both must permit (`channel_delivery._vet_caller_messaging`,
  `browser_harness.governance.agents_deny_browse`). A `task` profile can only
  narrow there.
- On main, the hook checks (`_script_hooks_capability_denied`, `event_refusal`,
  `hook_refusal`, `hook_refusal_without_audit`) pass no agent, so a `task`
  profile never reaches them.

### Problems

1. **An agent's tool calls and its hooks follow different profiles.** A `task`
   profile that keeps an agent's tool calls tight cannot also keep its hooks off on
   a surface that allows hooks.
2. **Allowing one agent's hooks means editing a profile every agent shares.** An
   owner can already name one agent's hooks in the surface profile's `hooks` list
   (`<agent>/PreToolUse/*`). But that file is shared by every agent on the surface,
   and a distribution that seeds surface profiles rewrites it when its own copy
   changes. An agent package that needs its PreToolUse guards to run on unattended
   surfaces has nowhere of its own to say so. A refused PreToolUse hook blocks the
   tool call it guards, so such an agent cannot work on cron or sub-agent turns
   until the owner edits the shared file again.

## Goals

- A `task` profile that names `capabilities.script_hooks` can keep its agent's
  hooks off, through the gate or its `events`, `hooks` or `commands` lists.
- An owner can let one agent's hooks run on an unattended surface by writing a file
  bound to that agent alone.
- Nothing changes for hooks no agent owns, for agents with no `task` profile, or
  for a `task` profile that does not name the row.

## Non-goals

- Changing the policy ceiling or the LTS lock. Both still bound every answer.
- Changing how Hooks-page hooks, `~/.kiro/hooks` files or project hook files are
  judged. They belong to no agent and keep the surface profile.
- Changing messaging or browse.
- Any new scope or catalog entry.

## Design

The agent is `hook_event_governance.hook_agent(hook)`: the `<agent>` of an agent
spec hook's `spec:<agent>:<Event>:<n>` id, read only when `spec_origin` is `user` or
`project`. `hook_event_governance.deciding_agent(agent)` returns it only when
`resolve_task_bound_profile(agent)` names `capabilities.script_hooks`; otherwise
`""`, and the check asks exactly as main does. Every place a hook is judged asks
with that agent: `run_script_hook`, the skills-only path in `ScriptHookStore.fire`,
KAS's `executeHook` gates and the sub-agent projection
(`kas_target_hooks._policy_permitted`).

What a `task` profile that names the row does with an **enable** is the open
decision. The options:

| Option | A `task` row that enables hooks, on a surface that refuses them | A `task` row that refuses hooks, on a surface that allows them |
| --- | --- | --- |
| A. Replace | runs | refused |
| B. Intersect (the messaging/browse rule) | refused | refused |
| C. Replace for user-level specs, intersect for project specs (decided; #54399 ships it) | runs for a `user` spec hook, refused for a `project` spec hook | refused |
| D. Surface opt-in: the surface profile lists the agents whose `task` profile may widen it | runs only if the surface names the agent | refused |

**Decision: C** ([bolichen97, 2026-12-22](https://github.com/kirodotdev/KiroCrew/pull/54399#issuecomment-7940607270)).

- It keeps the tool-call rule for hooks the owner wrote: a `user`-origin spec lives
  under the owner's own agents folder, and the `task` profile lives in `profiles/`,
  which agents and their code cannot write (the governance trust root in
  `src/kiro_crew/docs/blocked-commands.md`). Widening there needs two files only the owner
  controls. That holds only where Kiro Crew's sandbox seals the agents folder against agents, so a `user` spec widens only on such a host (`user_specs_sealed`).
- It applies the messaging rule to hooks a repository supplied. A `project` spec's
  hooks load only when the checkout is trusted to run commands
  (`session_mcp.trusted_project_agent_spec`), but a trusted checkout that ships a
  spec under the name of an agent the owner widened should not inherit that
  widening. Under C it can only be narrowed.
- B solves problem 1 but not problem 2: the agent's hooks would still need the
  shared surface file. D solves problem 2 only after the owner edits the shared
  file once, and adds a new list to the schema.

## Migration plan

1. **Phase 1, #54399.** Ship option C. `deciding_agents(agent, spec_origin)` asks a `user` spec's hook of the agent's `task` profile alone, on a sealed host,
   and every other hook of the surface and then that profile alone, refusing when either refuses.
   Exit criteria: with a `cron` surface that disables hooks and a `task` profile
   that enables them, a `user` spec hook runs and a `project` one, or one on an unsealed host, is refused
   (`test/test_governance_hook_agent_profile.py::test_a_user_spec_hook_runs_and_a_project_spec_hook_of_the_same_agent_does_not`);
   with a `task` profile that omits the row, both follow the surface; a policy that
   disables hooks refuses both; an LTS build with no policy row refuses both.
2. **Phase 2 (optional).** A startup or audit warning for a `task` profile whose
   `script_hooks` row widens past its surface, so an owner sees the effect.
   Exit criteria: one warning per such profile per load, naming the profile and
   the surface.

## Backward compatibility

Main never asks a `task` profile about hooks. After Phase 1, a `task` profile that
already names `capabilities.script_hooks` (written for nothing, since main ignored
it for hooks) starts deciding its agent's hooks. One that omits the row changes
nothing. `git revert` of Phase 1 restores main exactly: no data or config format
changes.

## Security considerations

- Widening (options A, C, D) needs a file in `profiles/`, which the tool gate, file
  tools and OS sandbox keep out of agents' reach.
- The policy ceiling and the LTS lock bound the answer in every option (#54399's
  tests pin both).
- A hook that runs still meets the shell deny list, the sandbox and the
  `commands` list of whichever profile answers.
- Audit rows name the agent whose profile decided.
- A `user` spec and a `project` spec with the same agent name never mix. A session
  loads one spec per name, and a trusted checkout's spec replaces the user-level
  one whole (`spec_hooks._agent_spec_with_origin`). Each hook carries its own
  spec's `spec_origin`, set in memory when the spec is read and never taken from a
  hook file, so under C a `project` hook reaches `deciding_agent` as `project`, is
  always intersected, and cannot inherit the widening meant for the `user` spec.

## Alternatives considered

- **Status quo.** Owners name agents' hooks in the surface profile's `hooks` list.
  Leaves both problems.
- **Options A, B and D** in the table above.

## Open questions

1. Which option? Resolved: C ([decision](https://github.com/kirodotdev/KiroCrew/pull/54399#issuecomment-7940607270)).
2. Should Phase 2's warning ship with Phase 1?
