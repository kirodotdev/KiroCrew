---
title: Let an operator grant session_send without the power to steer a running turn
summary: "Nothing built; it changes no code. Acceptance requested from a maintainer. Verified at `b6868b211a`: `session_send` carries `steer` as a boolean argument (`mcp_dashboard_session_tools.py`) and `session_broadcast` as `mode: steer`, both delivered through `session_messaging.send_to_target`, and no policy layer (`disabledTools`, `excludedTools`, `managedToolPolicy`) reads tool arguments. The document recommends a per-agent `managedToolPolicy.peerSteer: false` checked in the gateway, over a separate `session_steer` tool (which would widen existing `session_send` exclusions) and a generic per-argument key. Tracks [#21572](https://github.com/kirodotdev/KiroCrew/issues/21572)."
status: draft
author: JLargent42
created: 2026-12-01
last-audited: 2026-12-01
audited-at: b6868b211a
doc-pr: null
implementation-prs: []
tracking-issues: [21572]
supersedes: []
superseded-by: []
---

# RFC: Let an operator grant session_send without the power to steer a running turn

- Status: draft (no acceptance recorded). Nothing is built; this document changes no
  code. Every claim about main was checked at `b6868b211a`. Section 11 holds the
  questions a maintainer has to answer.
- Author: JLargent42
- Tracks [#21572](https://github.com/kirodotdev/KiroCrew/issues/21572), which is
  `parked` and `tier:T3`, and which the triage comment of 2026-11-05 asked to be
  proposed through this directory.

## 1. Summary

An operator can take `session_send` away from an agent, but cannot give it
`session_send` and take away only `steer=true`. The steer form cuts into a target's
running turn; the plain form waits for the turn to end. Those are different powers,
and today no policy key can tell them apart.

This document compares four ways to close that gap and recommends one: a named
per-agent switch, `managedToolPolicy.peerSteer: false`, checked by the gateway at the
one function every peer steer passes through (`send_to_target`), plus the remote-crew
branch that leaves before it. The switch is absent by default, so nothing changes for
anyone who does not write it.

## 2. Motivation

### 2.1 What main does

**One tool, one argument.** `session_send` is declared in `_session_tools()`
(`src/kiro_crew/mcp_dashboard_session_tools.py`) with a boolean `steer`
property. The issue cites `mcp_dashboard.py`; the tool list moved to
`mcp_dashboard_session_tools.py` since. The fan-out sibling `session_broadcast`
carries the same choice as a required `mode` enum, `queue` or `steer`. The validator's comment on the field states the current framing in so many
words: "Delivery MODE, not a permission"
(`SESSION_SEND_SCHEMA` in `src/kiro_crew/validation_parts/messaging_session_schemas.py`).

**Every peer steer reaches one function.** The MCP runner `_run_session_send`
(`src/kiro_crew/mcp_dashboard_session_runs.py`) posts `steer` to
`POST /api/session-control/send`. The route `_send`
(`src/kiro_crew/dashboard/handlers/session_control.py`) type-checks it as a bool
and calls `send_to_target` (`src/kiro_crew/dashboard/session_control_parts/session_messaging.py`).
`broadcast_to_targets` in the same module delivers each target through the same
`send_to_target`, with `steer=(mode == "steer")`. `work_dispatch`'s seed is
sent with `"steer": False` (`_run_work_dispatch` in `mcp_dashboard_session_runs.py`), so it
never steers.

One path leaves before `send_to_target`: a call carrying `crew=` is handed to
`crew_routes.handle_crew_call` at the top of `_send`, and the remote-dispatch route
forwards `steer` to the peer instance
(`src/kiro_crew/dashboard/handlers/remote_dispatch_routes.py`, read beside
`handle_crew_call`). The MCP side sets it in `run_crew_send`
(`src/kiro_crew/mcp_session_crew.py`).

**Where tool policy is enforced.** Three layers exist, documented in
`docs/architecture/mcp.md` ("Containment for app agents has three layers") and in
`src/kiro_crew/docs/agent-spec-fields.md`:

| Layer | Key | Enforced by | Sees arguments? |
|---|---|---|---|
| Harness | `mcpServers.<s>.disabledTools` | kiro-cli filters the list before the model sees it (the containment table in `mcp.md`); other harnesses translate it to a deny rule or withhold the server (the per-harness table in `agent-spec-fields.md`) | No, names only |
| KAS / spec | `excludedTools` | KAS by tool id; Crew's own servers also match `@`/`*`/`?` entries | No |
| Crew's own servers | `managedToolPolicy` (`exclude`, `honourToolRefs`, `excludeServers`) | `GET /api/session-tool-policy` (`api_session_tool_policy` in `dashboard/handlers/sessions_parts/tool_policy.py`), applied on `tools/call` in `mcp_shared_dispatch.py` through `caller_tool_policy` and `ToolPolicy.excludes` (`mcp_shared_policy.py`) | No: the check reads `tool_name` only |

Every layer can exclude `session_send` as a whole. None reads `tool_args`.

**Other gates that touch this.** A spec's own `preToolUse` hooks run in Crew's
approval path and can block a call (`_pre_tool_hooks_should_block`,
`dashboard/chat_turn/tool_approval.py`). A conductor's own `session_send` into a
child it created is exempt from the approval prompt whatever `steer` says
(`_conductor_own_child_call` and `_CONDUCTOR_OWN_CHILD_VERBS` in `tool_approval.py`).
Ownership (`authorize_target`, called inside `send_to_target`) fences who may be
reached, not how.

### 2.2 What it costs

The issue's case: a "coordination desk" agent that nudges workers between turns. Its
operator wants to grant the queue and withhold the cut-in. Today the only way to say
that is a prompt rule, which the agent may ignore. The issue's probe (Kiro Crew 0.9.0,
2026-10-17) showed the agent can pick `steer=true` at will.

The workarounds that exist are partial:

- A `preToolUse` hook that inspects `steer` can block it, but only where Crew's gate
  fires that event. `agent-spec-fields.md` records (its `no-channel` note) that `preToolUse` has
  no channel on `claude`, `codex` and `antigravity`, and (in its sub-agent notes) that Crew's gate applies
  an agent's own `preToolUse` hooks only to the agent a chat runs, not to a KAS
  sub-agent's spec. It is also a script, not a declared policy.
- Excluding `session_send` and `session_broadcast` whole removes the queue too, which is
  the power the operator wanted to keep.

## 3. Goals

1. An operator can write one key in an agent's spec that refuses every peer steer from
   that agent, while plain `session_send` and `session_broadcast mode=queue` keep
   working.
2. The refusal holds on every harness, because the check is Crew's, not the harness's.
3. The refusal covers every path that steers a peer: `session_send`, `session_broadcast`
   and the `crew=` remote path.
4. Writing nothing changes nothing.

## 4. Non-goals

- A general language for restricting any tool by argument value (section 9.2 weighs it).
- Restricting the human composer's own steer (`chat_handlers.api_chat` and
  `decisions/points/message_steer.py`). That is the person, not an agent.
- `spawn_steer` on `kirocrew-core`. It steers the caller's own sub-agent, is already its
  own tool, and `disabledTools` / `managedToolPolicy.exclude` can name it today.
- Changing who may be reached (`authorize_target`) or the approval exemption for a
  conductor's own children.

## 5. Design (recommended: option C)

### 5.1 The key

```json
{ "managedToolPolicy": { "peerSteer": false } }
```

- Absent or `true`: today's behaviour.
- `false`: this agent may not steer another session.
- Any other value: unreadable, with the same treatment `_policy_answer`
  (`tool_policy.py`) gives a non-bool `honourToolRefs` today:
  `ManagedToolPolicyUnreadable`, so the operator learns the key is broken instead of it
  being read as "allowed".

It lives in `managedToolPolicy` because that object already means "which of Crew's
managed tools an agent may not reach" (the `managedToolPolicy` row of `agent-spec-fields.md`), is read per session
from the agents directory, and is memoised (`_read_managed_tool_policy_sync`,
`tool_policy.py`).

### 5.2 Where it is checked

In the gateway, not in the MCP server:

1. `send_to_target`, after `authorize_target` and before the steer arm. When
   `steer=True` and the caller's agent has `peerSteer: false`, raise
   `SessionControlError(code="steer_not_allowed", status=403)`. Nothing is delivered.
2. `api_session_control_broadcast`, before any target resolves. When `mode == "steer"`
   and the caller has `peerSteer: false`, refuse the whole call with the same code.
   Delivering some targets and refusing others would be a partial cut-in nobody asked
   for.
3. The `crew=` branch at the top of `_send`, before `handle_crew_call`, with the same
   check. The caller's policy lives on the caller's instance, so the sending side is the
   one that can apply it.

The caller's agent is resolved from `caller_session_key` the way
`api_session_tool_policy` already resolves it (dashboard slot, sub-agent, then
`state.sessions.get_agent`). A caller whose agent cannot be resolved is not refused:
that matches how `tools/call` treats an identity reason today
(`mcp_shared_dispatch.py`, the `tool_policy.unenforced_call` audit), and a policy that
cannot be found names no exclusion. A spec that is found but unreadable refuses the
steer, matching the fail-closed rule for `policy_unreadable`.

Why the gateway and not `mcp_shared_dispatch.py`: the route is the narrower point.
One check covers three tools and any future caller of `send_to_target`, and the comment
on the target-list bound in `api_session_control_broadcast` says an in-sandbox agent shell can reach these routes
directly. I did not verify whether such a shell holds the internal secret
`_require_internal` demands, so this document does not claim the MCP layer is
bypassable; it only notes the route is the one place every steer passes.

### 5.3 What the agent sees

The refusal text names the fix: "steer is not allowed for this agent
(managedToolPolicy.peerSteer); send without steer and the message runs when the
target's turn ends." Each refusal is audited with `log_api_access`, outcome `denied`,
operation `session_control.steer`.

The tool listing does not change in phase 1. The `steer` property stays in the schema
for every agent. Hiding it per session is section 11 Q3.

### 5.4 Prompts that tell agents to steer

`PATROL_MESSAGE` and its siblings in `conductor_patrol.py`, the `goal-conductor` and
`pipeline-conductor` skills and `crewmate_prompts.json` tell conductors to use
`session_send with steer: true`. An operator who sets `peerSteer: false` on such an
agent gets refusals at those points. The refusal text above is enough for the agent to
recover. No prompt is changed, because the switch is off for every shipped agent.

## 6. Phases

| Phase | PR content | Exit criteria |
|---|---|---|
| 1 | Key parse in `_policy_answer`; the three checks in 5.2; refusal code; audit; one row each in `src/kiro_crew/docs/agent-spec-fields.md` and `src/kiro_crew/docs/session-control.md` | A test agent with `peerSteer: false`: `session_send steer=true` to a busy target returns `steer_not_allowed` and the target's transcript gains nothing; `steer=false` queues; `session_broadcast mode=steer` delivers to no target; `mode=queue` delivers; a `crew=` steer is refused before any forward; a non-bool value is refused as unreadable; an agent without the key steers as today |
| 2 (blocked on Q3) | Drop `steer` from `session_send`'s listed schema and `steer` from `session_broadcast`'s `mode` enum for such a session, in the gateway-built listing (`mcp_listing_gateway.py`) | The listed schema for that session carries no `steer`; every other session's listing is byte-identical |

Each phase is one PR and can be dropped on its own.

## 7. Backward compatibility

- Compatible on main: the key is new, absent means allowed, and no shipped spec writes
  it.
- A rollback, or an older gateway reading a newer spec, ignores the key:
  `_policy_answer` passes unknown keys through as written (`tool_policy.py`) and
  nothing reads them. The restriction then fails open. The `docs` row must say so.
- Mixed-version remote crews: the check runs on the sending instance, so a newer caller
  is restricted whatever version the peer runs.

## 8. Security considerations

- The change only removes a power. It cannot widen anything an agent has today.
- The caller's identity is the gateway-attested `caller_session_key` that
  `authorize_target` already trusts, not a value from the request body.
- An unreadable policy refuses the steer, as `policy_unreadable` refuses calls today.

## 9. Alternatives considered

### 9.1 Option A: a separate `session_steer` tool (the issue's first ask)

Split `session_send steer=true` into its own tool, and `session_broadcast mode=steer`
into a second one, so `disabledTools` can name each.

- Cost: two new tools; every name list that holds `session_send` must learn the new
  ones: `CHANNEL_AGENT_BLOCKED_TOOLS` (`channel.py`), `_WRITE_MCP_TOOLS`
  (`acp/batch_guard.py`), `_ROLE_TOOLS` (`tracing/turns.py`), `_HANDOFF_TOOLS`
  (`crew_timeline.py`), `CREW_TOOLS` (`mcp_session_crew.py`),
  `validation_parts/server_registries.py`, `session_send_receipts.py`, and
  `_CONDUCTOR_OWN_CHILD_VERBS`. Every prompt in 5.4 is rewritten.
- Risk, and the reason it is not recommended: **it widens existing policy.** An operator
  who today excludes `session_send` (in `disabledTools`, `excludedTools` or
  `managedToolPolicy.exclude`) has also excluded steering. After the split, a new
  `session_steer` tool is not in their list, so the agent gains the power to cut in. The
  only cure is an implicit alias rule ("excluding `session_send` also excludes
  `session_steer`"), like `expand_kiro_cli_tool_exclusions`
  (`platform/tool_names.py`) does for `fs_write`. That rule would have to hold in
  kiro-cli's own filter too, which Crew does not own.
- Breaks: specs that grant `@kirocrew-dashboard/session_send` under `honourToolRefs`
  lose steering until they add the new ref; saved transcripts and receipts keyed on
  `session_send steer=true` read differently from new ones. Keeping `steer` on
  `session_send` for a deprecation window keeps the gap open for that window.

### 9.2 Option B: per-argument restriction (the issue's second ask)

`"disabledToolArguments": {"session_send": {"steer": [true]}}`.

- B1, beside `disabledTools` in `mcpServers`, enforced by "the same gate": not
  possible as asked. That gate is the harness. kiro-cli filters names before the model
  sees the list (the containment table in `mcp.md`), and the other harnesses turn per-tool names into deny
  rules or withhold the server (the per-harness table in `agent-spec-fields.md`). None is handed
  argument values by Crew. I did not read kiro-cli's source, so I cannot say whether it
  could be taught to.
- B2, inside `managedToolPolicy`, enforced on `tools/call` in `mcp_shared_dispatch.py`
  next to `ToolPolicy.excludes`. This works for Crew's own servers on every harness.
  Cost: a small matching language (which types, how an omitted argument that defaults
  to the denied value is judged, nested objects), and the operator must list each
  spelling: `session_send.steer=true`, `session_broadcast.mode="steer"`, and any
  steer-capable tool added later is uncovered until someone adds it. It reaches no
  third-party server.
- Not recommended now because the one known need is one power with three spellings.
  If a second argument-level need appears, B2 is the natural next step, and option C's
  key can then be defined as shorthand for those entries.

### 9.3 Option D: no change, document the hook

Document a `preToolUse` hook that blocks `steer=true`. Zero code. It fails on `claude`,
`codex` and `antigravity` (no `preToolUse` channel) and on a KAS sub-agent's own spec
(2.2), and it is a script the operator must write and keep.

## 10. Not verified

- Whether an in-sandbox agent shell can call `/api/session-control/send` directly with
  the internal secret. A comment in `api_session_control_broadcast` says it can
  reach the route; `_require_internal` (`session_control.py`) requires the secret.
- How Bot (member) worker specs are merged, and so whether an operator can set
  `managedToolPolicy` on a Bot's worker the same way. I read only the plain agent-spec
  path.
- kiro-cli's internal handling of `disabledTools`; only this repository's description of
  it was read.
- The issue's own probe was not re-run.

## 11. Open questions

1. **Which option?** Recommendation: C, a named `managedToolPolicy.peerSteer` switch
   checked in the gateway. It cannot widen existing exclusions (A can), holds on every
   harness (B1 cannot), and covers all three steer paths with one key (B2 needs one
   entry per spelling).
2. **Refuse or downgrade?** When a restricted agent asks to steer, refuse with
   `steer_not_allowed` (recommended), or queue the message as if `steer=false`?
   Downgrading is friendlier to a conductor prompt but delivers a message the caller
   thought would cut in, which is the confusion `_run_session_send`'s
   "Your steer could not go into the running turn" note exists to prevent.
3. **Hide `steer` from the listing (phase 2)?** Recommendation: not now. Phase 1's
   refusal is enough, and a per-session schema is more moving parts in the listing
   gateway.
4. **Key name.** `peerSteer` is proposed. Any name works if it is one boolean in
   `managedToolPolicy`.
