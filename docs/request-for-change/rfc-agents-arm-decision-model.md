---
title: Let agent sessions arm Auto (decision model) on the sessions they create or switch, behind an owner consent
summary: "Nothing built; it changes no code. Answers [#44528](https://github.com/kirodotdev/KiroCrew/issues/44528); acceptance requested from a maintainer. Verified at `de1b42b6d3`: `session_set_model` refuses every spelling of Auto (decision model) and plain `auto` with `model_owner_only` (`set_model_target` in `dashboard/session_control_parts/model_switch.py`), `session_create` refuses the `auto:jev` sentinel as `model_rejected` but accepts plain `auto`, and only the owner's picker sets `jev_route`, while plain `auto` arms by itself (through `session_create`, an app, or a person's `/model auto`) (`switch_slot_model` in `dashboard/chat_api/slot_model.py`). Proposes one seam that every slot-model writer goes through, and an owner consent, an `agent_route_arm` scope on the decision keystone (`decisions/consent.py`), absent by default, that lets agent sessions arm it on sessions they create or switch. Related to, not overlapping, [#41143](https://github.com/kirodotdev/KiroCrew/pull/41143)."
status: draft
author: kirocrew agent session, directed by jeeshofone
created: 2026-11-29
last-audited: 2026-12-07
audited-at: de1b42b6d3
doc-pr: 44530
implementation-prs: []
tracking-issues: [44528]
supersedes: []
superseded-by: []
---

# RFC: Let agent sessions arm Auto (decision model) on the sessions they create or switch

**Status:** draft. Nothing is built, and this document changes no code. It asks a
maintainer of the decision seam and session control to accept or change the
design.

Answers [#44528](https://github.com/kirodotdev/KiroCrew/issues/44528).

**Where the code facts come from.** Every code fact was read at `origin/main`
`de1b42b6d3`, except the Phase 1 migration list in 6.2 and the revocation points
in 6.4, which were re-read on `origin/main` at `4ca62dc34e`; none of the files
they cite changes a model or routing line between the two. A citation names the file and a
symbol in it, not a line number.
Paths are under `src/kiro_crew/` unless they start with `test/` or `docs/`.

## 1. Summary

A conductor, a team lead or a Bot that dispatches workers through
`session_create`, `work_dispatch` or `session_set_model` cannot put a worker on
**Auto (decision model)**. `session_set_model` refuses every spelling of the
entry with `model_owner_only` (HTTP 403), and `session_create` refuses the
`auto:jev` sentinel as `model_rejected`, because arming per-turn routing is an
owner action. An owner who wants routed workers must open each worker chat and pick the
entry from its model picker.

This RFC proposes one owner-only consent, a new `agent_route_arm` scope on the
decision seam's keystone (`decisions_consent.json`), absent and so off by default.
While the owner has recorded it, an agent session may arm the entry on a session
it is already authorized to create or switch. App-scoped callers, ownership-fenced
deputies, channel-linked or mirrored sessions, cron sessions and relay archives
stay refused. The same consent also governs plain `auto` on `session_create`
and `session_fork`, which today start a routed session without it (3.4): without
the consent such a session starts on the default model instead. Withdrawing the consent wins over every
arm an agent made under this RFC, at the next turn of each armed session and
across a gateway restart (residuals: section 7 and Q2).

### 1.1 What changes for a user

- The Decisions card (Settings, Developer, Feature Previews) gains one switch
  beside its other consent scopes: "Agents may arm Auto (decision model) on
  sessions they create or switch". It is off on every install until the owner
  turns it on, and turning the Decisions switch off clears it.
- With it on, a conductor can call `session_create(model="auto:jev")` or
  `session_set_model(target, model="Auto (decision model)")`, and the worker's
  composer chip reads Auto (decision model), as if the owner had picked it. One
  difference: an owner's pick survives a restart, and an agent's arm does not
  (6.4).
- With it off, several things change from today, and section 8 lists each one.
  Among them: an agent's `session_create` or `session_fork` that would give the
  new session plain `auto` starts it on the default model instead (the reply says
  so); `session_create` with the exact sentinel is refused as `model_owner_only`
  instead of `model_rejected`; and an app's plain `auto` pick folds to the default
  model, whatever the consent says.

## 2. Terms

- **Sentinel.** The id the picker sends for Auto (decision model):
  `JEV_ROUTE_MODEL = "auto:jev"` in `dashboard/chat_handlers.py`. Its two display
  spellings, `Auto (decision model)` and `Auto (Jev)`, are the other members of
  `_JEV_ROUTE_SPELLINGS` in `dashboard/session_control_parts/model_switch.py`.
- **Arm.** Putting a slot in a state `_jev_route_armed`
  (`dashboard/chat_turn/decisions_hooks.py`) reads as routing, so its user turns
  ask the `model.route` decision point which tier model to run on. Either
  `slot.jev_route=True`, which the picker's sentinel sets beside `model="auto"`,
  or a `model` that is plain `auto` (case-folded), which arms by itself while the
  Decisions switch is on.
- **Agent caller.** A session-control call that carries an attested caller
  session key, the way every `session_*` tool call does.

## 3. Motivation

### 3.1 What main does today

Four doors put a model on a slot directly, and a fork copies one (3.4). Only one
of them resolves the sentinel.

| Door | Code | Sentinel today |
|---|---|---|
| Model picker route and the in-turn `/model` command | `switch_slot_model` in `dashboard/chat_api/slot_model.py` | Resolved to `model="auto"` plus `slot.jev_route=True` when `caller.owner` is true (`is_owner_dashboard_request`). `SlotAgentSwitchCaller.for_turn` is never the owner. A non-owner gets `owner_only`. |
| `session_set_model` | `set_model_target` in `dashboard/session_control_parts/model_switch.py`, committed by `apply_pending_model_pick` | Every sentinel spelling and plain `auto` are refused with `model_owner_only` before any other gate. The pick is deferred and committed at the target's next turn start, which re-runs the gate synchronously and sets `slot.jev_route=False`. |
| `session_create` and `work_dispatch` | `create_session` in `dashboard/session_control_parts/session_create.py`, `_model_pin_refusal` in `dashboard/session_control_parts/session_create_pins.py` | `auto:jev` fails `_MODEL_NAME_RE` (`validation_parts/input_bounds.py`) and is refused as `model_rejected`. Explicit `auto` is ACCEPTED: `_model_rejected_reason` admits it and `_normalize_model` only maps deprecated names, so the child starts on `slot.model == "auto"` (see 3.4). |
| An app's chat-slot controls (App SDK) | `switch_model` in `apps/chat_slot_controls.py` (#44854, after this RFC's first audit) | The exact sentinel is refused (`_is_jev_route_pick`, "owner-only"), but plain `auto` passes `_normalize_model` and `_model_rejected_reason` and is written to `slot.model`. So an app session can arm its slot today, which contradicts "app-scoped callers stay refused". The app's own turns never route, because they carry the actor `app` and the routing gate in `turn_dispatch_gates.py` requires `user`, but a turn a person types into that slot does. The picker routes `api_chat_slot_model` and `api_chat_slots_model` let an app do the same. This RFC treats both as a gap the implementation PR closes (6.3). |

The reason for the owner gate is written in `switch_slot_model`: arming hands the
per-turn model choice to the decision model, and a dear tier spends the owner's
credential on a model the caller never named. The cross-app gate admits an
allow-listed non-owner whose `app` claim is empty, so it cannot carry that
decision.

What a routed turn may spend is bounded by two facts the routing gate in
`dashboard/chat_turn/turn_dispatch_gates.py` names as the owner's: the Jev preview
consent (the keystone `_jev_preview_on` reads) and the `decisions.model_route` tier
map (`DecisionsConfig.model_route` in `config/sections_decisions.py`). Only the
first is out of an agent's reach everywhere: the tier map is in `config.json`, which
the keystone's own docstring (`decisions/consent.py`) treats as agent-writable,
because the config files are sealed only inside the Linux namespace sandbox
(`config/loosening_provenance.py`, `enforcement_active`). A turn delivered by
`session_send` already routes like a typed one when its slot is armed.

Two precedents exist:

- `dashboard/chat_fork.py` copies `jev_route` onto a fork only when the forking caller
  passed the owner predicate (`jev_route_allowed`).
- A crewmate's owner-written `worker_model: "auto"` is kept verbatim, so that
  crewmate's workers start on `slot.model == "auto"`, which `_jev_route_armed`
  treats as armed while the preview is on
  (`test/test_session_control_create_inherits_model.py`).

### 3.2 The problem

An owner who runs a conductor and wants its workers routed has no way to say so
once. The crewmate precedent covers Bots only; a conductor running the
`kirocrew-conductor` template is not a crewmate (`_dispatching_crewmate` returns
`None` for a template caller). Every worker needs a manual pick, and a worker
created after the owner stops watching never gets one.

### 3.3 Where a decision-seam grant lives

`decisions/consent.py` puts every grant of the decision seam in the keystone
`decisions_consent.json`, never in `config.json`: the switch, the consented
endpoint, the history ceiling, and the scopes `tool_args`, `compaction`,
`memory_text` and `nudge_evidence`. The keystone is a sandbox read-only leaf
(`sandbox_leaves.py`), the file tools refuse it, its only writer is the
owner-gated `api_decisions_consent_put` (`dashboard/handlers/decisions.py`), and an
absent or malformed scope reads as no. `test/test_decisions_config.py`
(`TestDefaults.test_no_field_here_is_a_switch`) pins that no field of the
`decisions` config section arms anything. A permission for agents to arm routing
is that kind of grant, so it goes on the keystone.

### 3.4 An agent can already start a routed session

`session_create(model="auto")` is accepted today and the child starts on
`slot.model == "auto"`. `_jev_route_armed` treats that as armed, and
`src/kiro_crew/docs/decisions.md` says a chat on plain `auto` is routed while the
Decisions switch is on. A crewmate's `worker_model: "auto"` reaches the same state.
So the owner gate on `session_set_model` is not the only door today. A
`session_fork` of a slot on `auto` is a third: `fork_slot` (`dashboard/chat_fork.py`) builds
the child with the parent's `model`, and `dashboard/session_control_parts/session_tree.py` passes
`jev_route_allowed=False`, which withholds only `jev_route`, so the fork lands on
`auto` and is armed the same way. The `session_create` code path: `create_session` (`dashboard/session_control_parts/session_create.py`) keeps `model_name = "auto"` because
`_model_pin_refusal` passes it to `_model_rejected_reason`, which admits `auto`,
and writes it to `slot.model`; the child's first user turn then passes the
`_jev_route_armed(slot)` condition in `dashboard/chat_turn/turn_dispatch_gates.py`, and
`_route_model_for_turn` routes it once `_jev_preview_on` holds. This RFC closes
both doors with the same consent (6.3, section 8).

### 3.5 Other open work

[#41143](https://github.com/kirodotdev/KiroCrew/pull/41143) (RFC
`rfc-settings-default-decision-model.md`, draft, for
[#31302](https://github.com/kirodotdev/KiroCrew/issues/31302)) proposes that the
Default Model on Settings, Chat can be Auto (decision model), so new OWNER chats
start armed. It leaves session-control children out. This RFC covers only
sessions an agent creates or switches. The two are related but do not overlap:
neither changes the other's surface, and either can be accepted alone.

## 4. Goals

1. An owner can let agent sessions arm Auto (decision model) on the sessions they
   create or switch, with one explicit, visible act.
2. The consent stays the owner's: on the keystone, default off, owner-only to
   write, and withdrawing it stops routing on every agent-armed session at its
   next turn.
3. Every caller the owner gate refuses today for a reason other than "not the
   owner" stays refused.
4. One function, the model-write seam, decides whether a writer may arm, for
   every code path that writes a slot's model (6.2). A guard test keeps new
   paths on it.

## 5. Non-goals

- Changing the model picker's UI, the `/model` command's parsing, or the owner
  gate `switch_slot_model` applies to the sentinel for a `person` writer. Who
  counts as a `person`, and what an `agent` or `app` writer may do through the
  picker routes and `/model`, do change (6.2, 6.3, section 8).
- Changing plain `auto` on `session_set_model`. It keeps refusing it with
  `model_owner_only`, so a caller that names `auto` to mean "the cheap default"
  gets no routing it did not ask for.
- Letting an agent change the tier map, the preview consent or the new scope.
- The Default Model for owner chats (#41143).
- Keeping an agent's arm across a gateway restart (6.4).

## 6. Design

### 6.1 The consent

A new scope on the keystone, beside `tool_args` and the others, in
`decisions/consent.py`:

- `STATE_KEY_AGENT_ROUTE_ARM = "agent_route_arm"`, read by
  `consented_agent_route_arm(state=None) -> bool`, named as `STATE_KEY_TOOL_ARGS`
  and `consented_tool_args` are. Only a literal `True` consents; absent,
  malformed or unreadable reads as no, because `load_state` fails soft to `{}`
  and `{}` holds no `True`.
- It is a key in the keystone file, so it has the file's posture with no new
  entry: `decisions_consent.json` is on `_CREW_SECRET_LEAVES`
  (`security/paths_lists.py`), so the agent's file tools can neither read nor
  write it, and it is a read-only leaf in `sandbox_leaves.py`, so the sandboxed
  shell cannot write it.
- Written only by `api_decisions_consent_put` (`dashboard/handlers/decisions.py`),
  as a scope-only write or with the switch, following that handler's existing
  rules: absent in a body preserves the recorded value, and a disabling write
  clears it. A scope is only meaningful while the seam is on.
- No field is added to the `decisions` section of `config.json`, so
  `TestDefaults.test_no_field_here_is_a_switch` keeps holding.

The Decisions card (`website/src/pages/settings/DecisionsCard.tsx`) shows it as
one more scope switch, with its label and help in the i18n catalogs. It says
that the agents' sessions then route on the levels in "Model per difficulty
tier", that withdrawing it stops that routing at each session's next turn, and
that a session an agent armed goes back to its default model after Kiro Crew
restarts, or when it is reloaded while no other tab holds it (6.4).

`api_decisions_consent_put` admits `is_owner_dashboard_request` callers. A Shared
Crew teammate passes that check (`dashboard/handlers/core_config_patch.py` notes the same of the
owner gate). This scope lets agents spend the host owner's credential, so the PUT
accepts a change to it only from `is_host_owner_dashboard_request`, as
`dashboard/handlers/core_config_patch.py` does for admission keys (open question Q1).

### 6.2 Phase 1: one model-write function

The guard does not live on each door. Today every write of a slot's model or its
routing flag lands in a storage point that does not know who asked: the
`_ChatSlot.model` and `_ChatSlot.jev_route` setters
(`dashboard/state_parts/chat_slot.py`), the constructor through
`get_or_create_slot(model=...)` (`dashboard/state_parts/slot_directory.py`), and
the whole-unit moves in `dashboard/transcript_binding.py` (`bind_transcript`,
`_copy_unit`). So each door decides for itself whether plain `auto` or the
sentinel is allowed, and review kept finding further doors.

Phase 1 adds one function, and every writer moves onto it. It is its own pull
request with no behaviour change:

```python
def set_slot_model(slot, value: str, *, by: ModelWriter) -> SlotModelResult:
    """The one function that turns a requested model into the slot's model unit."""
```

`ModelWriter` says who asked, as one of five kinds:

| Kind | Who |
|---|---|
| `person` | a person's own typed choice: the owner's picker, the owner's or a member's new-tab create, or `/model` in a turn whose resolved actor `_crew_log_actor` is `user` with `_directive_user_origin` true (`dashboard/chat_turn/turn_entry.py:_turn_open`; `_turn_actor` itself is empty on a typed turn) |
| `agent` | an agent session, with its caller key and the consent it read off the loop; or a writer with no caller key, which is always judged without the consent |
| `app` | an app, by its `app` claim |
| `copy` | a value copied from another slot, judged as the kind of whoever asked for the copy |
| `restore` | a value already decided coming back: a rollback, a restore from disk, a clear to inherit, a normalisation of an admitted value, the engine fallback, a whole-unit move |

On an HTTP route the kind comes from the transport, never from the route:

- an owner or teammate dashboard request (`is_owner_dashboard_request`, with a
  present, empty `app` claim) is `person`;
- a request with an `app` claim is `app`;
- a request authenticated by the internal secret (`request["internal_auth"]`) or
  made for a script cron (`cron_slot_creator`), with no `app` claim, is `agent`
  without the consent. A process inside the agent sandbox can read
  `X-Internal-Secret` (`dashboard/sandboxed_internal_caller.py`), so such a call is never a
  person's;
- any other request is `agent` without the consent (fail closed).

The value is judged after the same normalisation the slot will apply to it, and
no more: `_normalize_model` (`dashboard/chat_utils.py`) and the case fold always,
and the legacy effort base (`legacy_effort_base` in `model_switch.py`), which
strips a `[level]` suffix, only on a pair-id backend, where it would strip it
later. So `auto[high]` counts as plain `auto` on a pair-id backend, where a later
effort commit would fold it to `auto`, and stays an ordinary pick everywhere
else, as `_jev_route_armed` reads it today. No value changes meaning, and spend
does not change.

**Threat model.** Code running in the gateway process is trusted. The
mechanisms below stop accidental writes from product code. They do not try to
stop deliberate in-process reflection (`object.__setattr__`, `ctypes`, `gc`):
code that can do that can already do anything the gateway can. The guarantee
that matters here is about agents, which never run code in the gateway process,
and about apps through the routes and supported App SDK calls they are given.
An app's own in-gateway Python is trusted like product code (`apps/chat_slot_sdk.py`).
Every route an agent can reach, and every app-claimed route or SDK call, that
sets a slot's model goes through `set_slot_model`: HTTP routes, MCP tools and
slash commands in a turn. Crew dispatch to a peer goes through `judge_slot_model`
and the peer rule instead (6.3). The Phase 1 test checks those routes. A finding that needs
in-process reflection to reach the model cells is answered by this paragraph,
not by more code.

One residual follows from the same model: an owner token is the owner.
`/api/token/local` (`dashboard/local_secret_routes.py`) mints a plain owner
token with no `app` claim for any caller that
`member_memory_auth.local_owner_bootstrap_provenance` admits. That includes a
gateway-spawned app backend and an agent process outside the namespace sandbox
(on Windows, on macOS, or on Linux without user namespaces), because
`.local_secret` is visible to the sandbox. A request with that token is a
`person` write and arms with no consent. Closing it would change who may mint
an owner token, which is wider than this RFC (Q9).

**What enforces it.** Phase 1 relies on two mechanisms, and this RFC claims only
what they give.

1. **Read-only fields.** The routing state's write surface is closed:
   - `_ChatSlot.model` and `_ChatSlot.jev_route` (`dashboard/state_parts/chat_slot.py`)
     become read-only properties;
   - `model` becomes keyword-only on `get_or_create_slot`
     (`dashboard/state_parts/slot_directory.py`) and `_ChatSlot.__init__`, so a
     positional model is a `TypeError`;
   - on `TranscriptBinding` (`dashboard/transcript_binding.py`), `model`,
     `jev_route` and the agent mark become one immutable record,
     `@dataclass(frozen=True, slots=True)` (the repo requires Python 3.12 or
     later), held in a single cell. Without `__dict__`, neither a computed-name
     `setattr` nor a `vars()` or `__dict__` write can change it. Only
     `set_slot_model` and the whole-unit moves replace that cell:
     `bind_transcript` when a tab joins or leaves a conversation, and the copy
     `_copy_unit` makes today, which moves into that function in Phase 1. The
     routing-record cell is not in `MODEL_UNIT`, the name tuple `_copy_unit`
     iterates, so the remaining computed-name `setattr` there cannot replace it;
     `bind_transcript` replaces it directly instead (6.3). The
     other `MODEL_UNIT` cells (reasoning effort, the effort overlay mark, the pick
     counters, the deferred switch key, `model_set`) stay as they are: they never
     arm routing, so their writers keep their current paths.

   Any other write to `model`, `jev_route` or the mark from product code then
   raises at runtime, whatever the scan sees.
2. **A conservative scan as a backstop.** An AST scan over `src/kiro_crew` flags
   every store to an attribute named `model`, `jev_route`, `jev_route_by_agent`
   or `_binding`, every store to the binding's routing-record cell, every
   `setattr` whose name is the string `model`, `jev_route` or
   `jev_route_by_agent`, every `get_or_create_slot` or `_ChatSlot(` call that
   passes a model by name, by position or in a `**` mapping, and every dict
   literal or subscript store with a `"model"` key in a module that sends a peer
   request. Python's AST has no receiver types, so the scan does not try to tell
   a slot from anything else. It over-matches on purpose: each flagged site that
   is not `set_slot_model` must be on a named allow-list in the test, by file and
   function, with its reason. The allow-list covers two groups:
   - non-slot stores of the same names, such as an agent profile's `model` in
     `crew_update.py:api_kirocrew_agent_update`, a cron job's `model`, and the
     relay `_binding` in `dashboard/kiro_relay/ingress.py:bind_host`;
   - the storage points themselves: `_ChatSlot.__init__` (which builds the record
     a tab is born with, not marked chosen), the record replacement inside
     `set_slot_model`, `TranscriptBinding.__init__`, `init_session_fields` in
     `dashboard/state_parts/slot_session.py`, and `bind_transcript`.

   Computed-name `setattr` calls are not scanned. Over 170 exist in product
   code, and on the slot properties and the slotted frozen record they raise
   at runtime anyway (mechanism 1).

   A `**` mapping is allowed only when a unit test pins its keys to exclude
   `model`, as for `metadata_codec.slot_args`.

Phase 1 also moves the test suite's direct `.model` and `.jev_route` stores
(about 259 of them) onto a test helper that calls `set_slot_model`.

**Validation-only form.** A request forwarded to a peer writes no local slot, so
`set_slot_model(slot, ...)` has nothing to write. The seam also exposes
`judge_slot_model(value, *, by) -> SlotModelVerdict`, the same rule without the
write, and every forwarding site calls it before it builds the peer request.

A new site with one of these names fails CI until someone adds it to the
allow-list with a reason, or routes it through `set_slot_model`. This RFC does not
claim the migration list below is complete. The two mechanisms are what make a
missed writer fail in Phase 1.

**Phase 1 migration list,** as found by review so far, by file and function:

| Kind | Writers |
|---|---|
| `person` | `dashboard/chat_api/slot_model.py`: `switch_slot_model` (its commits, its same-value shortcut that sets `jev_route` alone, and its rollback) and `api_chat_slots_model`; `dashboard/kas_local_commands.py`: `_inspect_switch_model_text`, which becomes `person` only for a typed turn and `agent` otherwise; `dashboard/chat_api/slot_create.py`: `api_chat_slot_create` for the owner's or a member's new-tab create, with no `app` claim |
| `agent` | `dashboard/session_control_parts/model_switch.py`: `set_model_target`, `apply_pending_model_pick`; `dashboard/session_control_parts/session_create.py`: `create_session`; `dashboard/chat_api/slot_model.py`: `api_chat_slot_model` and `api_chat_slots_model`, `dashboard/chat_api/slot_create.py`: `api_chat_slot_create`, and `dashboard/chat_fork.py`: `api_chat_slot_fork`, each for an `internal_auth` or `cron_slot_creator` caller with no `app` claim. Phase 1 only classifies them; a target check on the routes that lack one today belongs to Phase 2 (section 8) |
| `agent`, validation only | `dashboard/handlers/remote_dispatch_routes.py`: `_create` (also reached from `dashboard/handlers/remote_placement.py`), which builds the peer request; `dashboard/handlers/remote_ingest.py`: `create_bound`, which forwards it (6.3) |
| `app` | `apps/chat_slot_controls.py`: `switch_model`; `apps/chat_slot_sdk.py`: `ChatSlotSDK.open`; `apps/worker_slots.py`: `acquire_worker_slot`; `dashboard/chat_api/slot_create.py`: `api_chat_slot_create` and the picker routes when the request carries an `app` claim |
| `copy` | `dashboard/chat_fork.py`: `fork_slot` and `_shape_fork_child` |
| `agent`, without consent | `slack/code_channels/binding.py`: `resolve_session_spec` and `create_bound_session`. Their model comes from `config.json` (`slack/features.py:code_channel_defaults`), which an agent can write, so it never arms (6.3). The writer carries no caller key |
| `restore` | `dashboard/slot_persistence/metadata_codec.py`: `_read_model`; `dashboard/slot_persistence/metadata_values.py`: `_restore_model_fields`; `dashboard/chat_follow_default.py`: `_clear_loaded` and its rollback; `dashboard/bot_chat_follow.py`: `_clear_open`; `dashboard/agent_admin/crew_update.py`: the harness-change reload; `dashboard/server_runtime/config_watch.py`: the provider reload; `dashboard/chat_api/slot_effort.py`: the `legacy_base` fold; `dashboard/chat_turn/turn_admission.py`: the `_normalize_model` step; `dashboard/chat_turn/model_fallback.py`: `_heal_backfilled_slot_model`; `dashboard/engine_fallback.py`: the engine fallback; the bulk route's clears that set `jev_route = False` alone; `dashboard/transcript_binding.py`: `TranscriptBinding.__init__`, which writes the empty `model` and `jev_route` a new binding starts with; `dashboard/state_parts/chat_slot.py`: `_ChatSlot.__init__`, reached only from `get_or_create_slot` |

History resume (`dashboard/chat_api/resume.py`) and the restart builders
(`dashboard/chat_persistence_parts/slot_builders.py`) are not writers: they pass
`**metadata_codec.slot_args(...)`, which never returns `model`, and their model
comes back through `_restore_model_fields`.

A `restore` write never arms on its own, with one disclosed exception: transcript
metadata is agent-writable, so a hand-written `"model": "auto"` restored through
`_read_model` and `_restore_model_fields` arms after a restart (6.4, Q2).
Otherwise a restore may only put back an arm the unit already held, and it
carries the mark with it (6.3).

### 6.3 The Auto guard, in the seam

This phase, and every later one, builds only on the Phase 1 function. The guard is
one rule inside `set_slot_model`: only a `person` writer, or an `agent` writer
whose consent recorded `agent_route_arm`, may arm. Routes are examples; the
writer kind is the contract.

- **"Arming" values.** The sentinel and its two display spellings, and plain
  `auto` in the case-folded match (`.strip().lower() == "auto"`), the way
  `_jev_route_armed` reads it. `_model_pin_refusal` admits `Auto` and `AUTO` too.
- **`person`.** As today, including the owner gate the picker applies to the
  sentinel (`caller.owner`). That gate now also covers the new-tab create
  (`api_chat_slot_create`), which takes any string today, so a member who is not
  the owner can no longer create a slot on the sentinel (section 8). A
  `/model auto` is a `person` write only in a turn a person typed: the resolved
  `_crew_log_actor` is `user` and `_directive_user_origin` is true. That includes a
  reply typed in a linked channel thread (`slack/handler_runtime/inbound.py` runs
  linked-thread input with commands on), and Q7 asks whether an allowed channel
  user who is not the owner should keep it.
- **Automation turns are not person turns.** A cron run, an autonudge wake, a
  `session_send` delivery, a gateway, crew or subagent turn, or an app turn
  carries another actor or `_directive_user_origin` false. A `/model` in such a
  turn is an `agent` write, so `/model auto` and the sentinel are refused there
  unless the turn's own session has the consent.
- **Remote crew dispatch.** `session_create(crew=...)` and work-item placement
  forward a `model` to a peer (`remote_dispatch_routes._create`,
  `remote_ingest.create_bound`). It arrives over the owner-token proxy at the
  peer's `api_chat_slot_create` and would read there as the peer owner's own pick.
  The peer cannot judge it as an agent write: no peer slot answers to the hub's
  caller key, and no authenticated agent-writer marker crosses the wire. A marker
  would also fail open across versions, because an older peer ignores it and an
  older hub never sends it.
  
  So the HUB judges the value before forwarding, with `judge_slot_model`, as an
  `agent` write without the consent: the sentinel is refused with
  `model_owner_only`, and plain `auto` is dropped from the forwarded request, so
  the peer starts the session on its own default. `_create`'s reply then carries
  `"model_folded": "auto"` and stops echoing `auto`, as the local create and fork
  replies do. A hub agent's `session_send` to a peer session
  (`remote_dispatch_routes._send`) is also forwarded raw, as
  `{"message": ..., "turn_origin": "agent"}`, without the `[sent by session`
  envelope, so a `/model auto` in it would reach the peer's slash dispatch. It is
  on the Phase 1 list. The hub cannot judge it: the text can name a peer-local
  prompt (`/prompts get <name>`) whose content opens with `/model auto`, and the
  peer expands and runs that prompt with the agent actor kept. So the guarantee
  is enforced by the peer:
  - A peer that runs this RFC advertises the capability `agent_turn_model_seam` in
    a `capabilities` list in its `/api/version` reply, which the hub already
    fetches. `_send` (`remote_dispatch_routes.py`) reads it beside the peer
    version it checks today (`_ignores_turn_origin`). It means every agent-origin turn there,
    expanded prompts included, writes a model only through `set_slot_model` as an
    `agent` writer.
  - For a peer without that capability, or whose capabilities cannot be read, the
    hub wraps the agent-origin text in the provenance envelope that local
    `session_send` already uses (`_SEND_PROVENANCE` in
    `session_control_parts/session_messaging.py`). Its first word is then
    `[sent`, so no slash command, `/model`, `/prompts` or any other, can run from
    it on any peer version. Only those peers are affected.
  Arming a peer's session under the peer owner's own consent would need a
  capability both sides negotiate, with an authenticated marker; that is Q8,
  outside this RFC.
- **`agent` with the consent.** The arm is written by `arm_route_for_agent`:
  `model="auto"`, `jev_route=True`, and the mark `jev_route_by_agent=True`. An
  `agent` writer counts as having the consent only when all of these hold, in
  this order. Otherwise it is treated as without it, below.

  | Order | Refused when | Read from |
  |---|---|---|
  | 1 | no slot answers to the caller session key | `caller_slot_key` |
  | 2 | the caller slot is app-scoped (`slot._app` non-empty) | the slot |
  | 3 | the consent the caller read off the loop does not record `agent_route_arm` | the `ModelWriter` |
  | 4 | the caller is ownership-fenced | `_caller_is_ownership_fenced` |
  | 5 | the caller is channel-linked, mirrored or Slack-bound | `linked_session_key`, `get_mirror_link`, `channel_drives_session` |
  | 6 | the caller is a cron run | `cron_job_id_from_session_key`, the `cron-` tab name (`cron_tab_name`) |

  The target is still judged by the gates that already run: `authorize_target`
  for `session_set_model`, the creation rules for `session_create`, and
  `relay_archive_refusal` for a read-only relay archive.
- **`agent` without the consent.**
  - The exact sentinel is refused with `model_owner_only` (for `session_create`
    this replaces today's `model_rejected`).
  - Plain `auto` on `session_set_model` stays refused.
  - Plain `auto` on a new or forked session folds: the session bypasses
    inheritance and starts on its own agent's default or the global default
    model, never a crewmate's own pin, and the create or fork reply carries
    `"model_folded": "auto"`. The fold is its own branch after the inheritance
    step, so it does not pick up `worker_model: "auto"` again, and it is not the
    `inherited_model_dropped` branch, which refuses an explicit pin. The folded
  child's birth record (`_persist_birth` in `create_session`) writes an explicit
  `"model": ""`, as 6.4 requires for an agent-armed slot. With the key absent,
  `_read_model` would take its legacy branch after an idle restart and restore
  the agent's configured model, which could be `auto`.
- **`app`.** An `app`-claimed write never arms (an app backend holding an owner
  token is the owner, 6.2). Plain `auto` folds to inherit `""` with no consent
  read, so it fails closed. The sentinel is refused on every app writer. That is
  new for `ChatSlotSDK.open`, `acquire_worker_slot` and `api_chat_slot_create`,
  which pass a model string to the constructor unchecked today (section 8). No fold is
  reported, because the App SDK return contract (seam level 24,
  `switch_model` and `ChatSlotSDK.set_model`) has `""` for success and a
  non-empty string only for "retry". An app sees the fold by reading the slot's
  model.
- **`copy`.** A copy takes the kind of whoever asked for it, by the transport rule
  in 6.2, so a fork asked for by an internal caller is an `agent` write. An agent's fork is an
  `agent` write of the parent's value. An owner's dashboard fork is a `person`
  write, so a fork of an agent-armed parent made by the owner becomes an owner
  arm without the mark.
- **Code-channel config.** The code-channel binding takes its model from
  `config.json`, which an agent can write outside the Linux sandbox (3.3). So it
  is an `agent` write without the consent: plain `auto` folds and the sentinel
  is refused. An owner who wants a routed code channel picks Auto (decision
  model) in its tab.

**The consent read.** The seam never reads a file. Each `agent` caller reads
`consented_agent_route_arm()` off the event loop before its synchronous section,
and the `ModelWriter` carries the answer:
- `session_set_model` takes no prewarm today (`api_session_control_set_model`
  says so), so it only queues the pick and its arm is judged when the pick is
  committed, with the consent read at that commit point (6.4);
- `session_create` and `session_fork` read it with their
  existing prewarm;
- the turn-start commit of a pending pick uses the value turn admission read
  (6.4).

**The mark.** It lives in the routing record (6.2) beside `model` and
`jev_route`. The record cell leaves `MODEL_UNIT` (`dashboard/transcript_binding.py`),
whose other cells keep their meaning. `bind_transcript` replaces the record cell
itself in both of its branches, the shared unit a tab joins and the private copy
a tab leaves with, so the record moves exactly as the unit did. Since #44813 those cells are shared by every tab on the
conversation, so a per-tab mark would let an owner pick on one tab sit beside
another tab's mark, or a save from an unmarked tab write `"model": "auto"`.
- Every seam write that is not an agent arm clears the mark, and a rollback
  restores it with `model` and `jev_route`. That includes the `_clear_loaded`
  failed-save rollback in `dashboard/chat_follow_default.py`, which restores the
  mark along with the value it puts back.
- `arm_route_for_agent` on a slot the owner already armed leaves it an owner arm
  and sets no mark.
- As a backstop, the persistence rule and the disarm (6.4) apply only while the
  mark is set AND `jev_route` is set or `model` folds to `auto`.

**The throttle fallback.** It keeps its own copy of the pin,
`slot._fallback_slot_model` (`dashboard/chat_turn/model_fallback.py`), and its
restore (`_heal_backfilled_slot_model`) checks only `slot._model_pick_gen` and the
client pick epoch. So the disarm bumps `slot._model_pick_gen`, and that staleness
check then discards the saved `auto`.

### 6.4 Withdrawing it wins

The revocation check is one function, run at the two points where a pending pick
is committed, and it reads the consent off the loop at each:

- **Turn admission.** `_turn_admit` (`dashboard/chat_turn/turn_admission.py`),
  where it calls `apply_pending_model_pick`, runs for every dashboard turn
  kind, including automation and app turns, not only the user turns
  `_route_model_for_turn` routes. Its prewarm runs today only inside the
  pending-pick branch, so the consent read gets a branch of its own: it runs
  whenever the slot has a pending pick OR carries the mark. It reads
  `consented_agent_route_arm()` there, off the loop, beside
  the session-control prewarm it already does.
- **The channel-turn boundary.** `land_model_pick_after_channel_turn`
  (`dashboard/session_control_parts/model_switch.py`) commits a pick after a
  Slack, Discord, Telegram, Teams or cron turn, with no dashboard turn passing
  `_turn_admit`. It reads the consent beside its `prewarm_enabled_check`, so a
  pick queued while the consent stood cannot land after it is withdrawn. Today
  the release observer schedules it only for a slot with a pending or deferred
  pick (`wire_session_release_listener` in `dashboard/state_parts/session_events.py`,
  `channel_pick_waits_on` in `model_switch.py`). A slot carrying the agent mark
  joins that set, so an armed slot with nothing pending is still checked after a
  channel turn.

A typed reply in a linked Slack thread runs through `_run_chat`
(`slack/handler_runtime/inbound.py:route_linked_thread`) and can route, so it
passes `_turn_admit` and the first point covers it. Other channel turns
cold-start on the default model ladder rather than on `slot.model`, and do not
route. `land_model_pick_after_channel_turn` takes its consent read in a branch of
its own for a marked slot, because its `prewarm_enabled_check` today runs only
inside the pending-pick branch. So these two points cover every turn that can
route and every commit.
Each applies its one reading twice:
- to commit any pending `session_set_model` pick (`apply_pending_model_pick`);
- to check a marked slot, and when the scope is no longer recorded, disarm it:
  `jev_route=False`; `model` moved from `auto` back to inherit `""`, so the
  `model == "auto"` arm in `_jev_route_armed` does not keep it routing; the mark
  cleared; `slot._model_pick_gen` bumped, as any pick bumps it (6.3); and the
  disarm recorded in the SEL; and the live session moved off the tier routing put
  it on. `_route_model_for_turn` (`dashboard/chat_turn/decisions_hooks.py`) leaves
  the provider on the routed tier after `set_model`, so without a switch the first
  turn after withdrawal could still run there. At turn admission the disarm does
  what a committed pick does there. `_turn_admit` already holds the session lock
  (`slot_switch_session_lock`, which is not reentrant) when it runs, so the disarm
  takes no lock and reports a change, and admission calls `arm_model_switch_reset`
  and saves the slot, exactly as it does after `apply_pending_model_pick` returns
  true. `_consume_pending_reset` spends that reset before the session is
  acquired, so the turn starts on the inherited model. At the channel-turn
  boundary no lock is held, so `land_model_pick_after_channel_turn` may switch the
  live session back to the baseline `_jev_route_baseline` latched, under the
  session and pick locks, as it already switches a deferred pick. Its
  `live_only=True` path keeps `_deferred_model_switch_key` when a live switch
  fails or is cancelled, and the disarm keeps a witness the same way: it sets a
  pending-disarm mark on the model record, under the existing turn lease, and
  clears it only once the live session reports the baseline model. Until then the
  next dashboard turn sees the mark and arms the admission reset, and the next
  channel boundary retries the switch.

`_route_model_for_turn` reads nothing new and routes what admission left armed.
The composer chip then reads the inherited model.

An owner who wants that session routed after withdrawing the scope picks Auto
(decision model) in its picker, which is an owner arm and is not affected.

**Across a restart.** Measured at `de1b42b6d3`: the mark is in memory, so the
check above cannot reach a slot after a gateway restart. Such a slot comes back
armed through its persisted model, not through the mark: the `model` row of the
field table in `dashboard/slot_persistence/metadata_codec.py` writes `slot.model` to the
transcript metadata line (`line=` and `merge=` both `_always(lambda s: s.model)`),
`_read_model` restores it through `_restore_model_fields`
(`dashboard/slot_persistence/metadata_values.py`), and `_jev_route_armed` reads the restored
`auto` as armed; `_route_model_for_turn` then asks only `_jev_preview_on` for a slot
without `jev_route`. Reading the keystone at every turn start for every `auto` slot
would not help, because after a restart an agent's arm and the owner's own `auto`
pick are the same bytes.

So the arm is not persisted, and the in-memory writer that could bring it back,
the fallback restore's `_heal_backfilled_slot_model`, is beaten by the disarm's
pick-counter bump (above). Three writers put `model` on disk, and each writes
an explicit `"model": ""` (inherit) for an agent-armed slot. The key must be
present: with it absent, `_read_model` takes its legacy branch and restores the
agent's configured model, which could be `auto` and would re-arm the slot. This
applies to an agent-armed slot (the mark AND `jev_route` or a `model` that
folds to `auto`, 6.3): the `model` row's
`line=` and `merge=` writers, and the birth record `create_session` writes through
`_persist_birth`, which for a child created and left idle is the only record on
disk (its own comment says so) and today writes `"model": slot.model` whenever a
model was asked for. History resume (`dashboard/chat_api/resume.py`) and channel surfacing
(`dashboard/channel_slots.py`) restore through the same `_restore_model_fields` from those
writes, so they need no change of their own. After a restart an agent-armed
session restores on inherit and is not routed, whatever the keystone says, and
withdrawing the consent before or during the restart wins. The cost is that an
agent's arm lasts until the next restart even while the consent stands; the
agent arms it again, or the owner picks the entry. The card help text says so in
one sentence: "A session an agent put on Auto (decision model) goes back to its
default model after Kiro Crew restarts, or when it is reloaded while no other tab
holds it." That limit is exact: an in-process rehydrate (History resume,
`rehydrate_slot_from_history_async`) restores from the persisted `""` only for a
lone tab. When another live tab holds the conversation, the reloaded tab keeps
the live unit, arm and mark included, by two paths that the implementation tests
cover separately: a targeted rehydrate goes through `metadata_codec.py:apply`,
which skips the model row because `transcript_binding.py:live_model_outranks_disk`
holds, and History resume, whose purpose the model row excludes, runs its own
precedence check in `dashboard/chat_api/resume.py:_resume_slot_from_history_noted`. That arm
is still in memory, so withdrawal still reaches it at the next turn.

One case no turn-start check reaches, and which this RFC does not change: the
transcript metadata line is agent-writable (the `_read_model` comment), so an
agent that writes `"model": "auto"` into a transcript gets the implicit arm after
the next restart. That holds for every slot on main today, owner chats included,
and is open question Q2.

### 6.5 Audit

Every admitted and refused arm writes the existing session-control SEL record
(`_audit` in `dashboard/session_control_parts/caller_access.py`, which `model_switch.py` imports, the create audit in `dashboard/session_control_parts/session_create.py`) with
`detail={"jev_route": true, "admitted_by": "agent_route_arm"}` on an admit, and
the refusal reason on a refusal. The turn-start disarm writes
`operation="jev_route_disarm"`, `source="agent_route_arm_withdrawn"`.

### 6.6 Docs

- `src/kiro_crew/docs/session-control.md`: the `session_set_model` refusal
  paragraph, the `model_owner_only` error-table row and the `session_create`
  `model` row name the consent.
- `src/kiro_crew/docs/decisions.md`: the routing section says agents can arm it
  once the owner allows it, and how to withdraw it.

## 7. Migration plan

Section 8 lists every behaviour change. The one that needs a migration is that an
agent's `session_create(model="auto")` or `session_fork` of an `auto` slot no
longer arms routing without the consent. The migration is one owner act: record `agent_route_arm` on the
Decisions card once. Such children then arm again, but unlike today the arm does
not survive a restart, or a reload while no other tab holds the conversation
(6.4).

One residual this plan does not reach: sessions an agent created on plain `auto`
before the upgrade sit on disk as `"model": "auto"` with no mark, so they restore
armed and withdrawal never reaches them. A one-time fold at upgrade would need to
know which sessions an agent created, and the only record of that (`created_by`
in the metadata line) is agent-writable, so the RFC names the residual instead.
The owner can pick a model in those sessions, or close them.
Otherwise the scope is absent on every keystone and nothing else changes until
the owner records it. Two implementation PRs, built after this RFC is accepted:
- **Phase 1:** `set_slot_model` (6.2), every writer on the migration list moved
  onto it, and the guard test. Any writer the list missed is found by the test in
  this phase and moved too. No behaviour changes.
- **Phase 2 and later:** the Auto guard inside `set_slot_model`, the keystone
  scope, the revocation points and the card switch (6.1, 6.3, 6.4), built only on
  the Phase 1 function.

## 8. Backward compatibility

- **Behaviour change for apps.** Today an app's `switch_model` (App SDK seam level
  24) or a picker request with an `app` claim can put its slot on plain `auto`.
  The app's own turns are not routed, but a person's typed turn in that slot is,
  while the Decisions switch is on (3.1). Under this RFC that pick folds to
  inherit `""`, which resolves through `slot.model or agent_model` and can cost
  more than `auto`. The call still returns `""`, so the app is not told; it can
  read the slot's model. Affected: an app that relies on plain `auto` for a cheap
  default or for routing a person's turns. There is no migration, because app
  sessions stay outside the consent.
- **New refusals for apps.** `ChatSlotSDK.open`, `acquire_worker_slot` and
  `api_chat_slot_create` refuse the sentinel and its display spellings, which
  they pass through unchecked today. `switch_model` refuses only the exact
  `auto:jev` today (`_is_jev_route_pick`), so refusing the display spellings is
  new there too.
- **New refusal for non-owner persons.** The new-tab create refuses the sentinel
  from a member who is not the owner (6.3).
- **Automation turns and code channels.** A `/model auto` or the sentinel in a
  cron, autonudge or other non-typed turn is refused unless that session has the
  consent, and a code channel's configured plain `auto` folds to inherit (6.3).
- **Remote crew dispatch.** A forwarded sentinel is refused on the hub, and a
  forwarded plain `auto` is dropped, so the peer session starts on its own
  default (6.3).
- **Slash commands to older peers.** A hub agent's `session_send` to a peer that
  does not advertise `agent_turn_model_seam` now arrives wrapped in the
  provenance envelope, so it can no longer run any slash command there. Today an
  agent can send `/model`, `/prompts get`, `/compact` or any other command to such
  a peer and have it run. That stops until the peer is upgraded. The words still
  reach the peer's model as text.
- **Target checks for internal callers (Phase 2).** The single-slot and bulk model
  routes gain a target check for sandboxed internal callers, as the fork route has
  today (`OWN_SLOT_ROUTES` and `own_slot_route_refusal` in
  `dashboard/sandboxed_internal_caller.py`). A keyless
  caller, a cron script or a create has no target to check, and stays judged as
  an `agent` writer without the consent, which can never arm.
- **Internal HTTP callers.** A request authenticated by the internal secret, or
  made for a script cron, is judged as an `agent` writer without the consent on
  the model, create and fork routes (6.2). Today plain `auto` from such a caller
  arms; under this RFC it folds, and the sentinel is refused.
- **Behaviour change.** Today an agent's `session_create(model="auto")`, a
  crewmate worker inheriting `worker_model: "auto"`, or an agent's `session_fork`
  of a slot on `auto` starts a session on `auto` that is routed while the
  Decisions switch is on (3.4, with the code paths). Under this RFC, without
  `agent_route_arm` that session starts on the child's agent default or the
  global default model, never a crewmate's own pin (inherit, for a fork) and the create or fork reply names the fold.
  The fold resolves `""` through `slot.model or agent_model` at turn admission
  (`dashboard/chat_turn/turn_admission.py`), so it can move a worker onto a DEARER model than `auto`:
  `worker_session_defaults` (`config/sections_agent_fields.py`) documents
  `worker_model: "auto"` as the pin for cheap workers under a costly crewmate.
  And because the consent is absent on every install until recorded, and cleared
  while the Decisions switch is off, the fold also applies on installs where
  `auto` never routes (`_route_model_for_turn` returns on `_jev_preview_on`).
  Affected: any agent or crewmate profile that sends or inherits plain `auto`,
  whether or not the Decisions switch is on. Q6 asks whether to fold only while
  the preview is on.
- **With the consent recorded.** An agent's plain-`auto` child arms as today, but
  the arm no longer survives a restart, or a reload while no other tab holds the
  conversation (6.4); today a persisted `auto` child stays routed across a
  restart. After such a restart or reload it runs on inherit, which
  `dashboard/chat_turn/turn_admission.py` resolves as `slot.model or agent_model`, so it can cost more
  than `auto` did. That includes a crewmate worker armed from the owner's own
  `worker_model: "auto"` pin: the pin is lost at the first restart or lone-tab reload, so the card
  sentence names the session, not only the agent's choice. Q6 covers this too. Affected: an agent, or
  an owner's crewmate profile, that relies on plain `auto` to arm routing while
  the Decisions switch is on. Migration: the owner records the consent once
  (section 7). The call never starts failing.
- **Error code change.** With the scope absent, every refusal is unchanged except
  one: `session_create` with the exact sentinel answers `model_owner_only` (403)
  instead of `model_rejected` (400). Both refuse; only the code differs.
- The keystone gains one optional key; a keystone written before it reads as no.
- No other stored format changes. `jev_route` and the new mark stay in memory
  only, and an agent-armed slot persists its model as `""` through all three
  writers, the birth record included (6.4).

## 9. Security considerations

- **Spend.** An agent arm cannot name a model. It hands the choice to the decision
  model, which picks among the `model_route` tiers and only while the owner's
  preview consent holds. The tier map is in `config.json` (3.1), which this RFC
  does not change; the keystone's endpoint binding already shows the project's
  answer to an agent-writable address, and a tier-map ceiling on the keystone is
  open question Q3.
- **Who can arm.** Only agent sessions on the owner's own dashboard, apart from
  the owner-token residual (6.2, Q9). The cross-app
  case the owner gate names (an allow-listed non-owner with an empty `app` claim)
  is a `person` writer only when it is an owner or teammate dashboard request; with
  an `app` claim it is an `app` writer, and over the internal secret it is an
  `agent` writer without the consent (6.2).
  App-scoped sessions, fenced deputies, channel-driven sessions (whose turns any
  allowed channel user can type) and cron runs never count as having the consent
  (6.3).
- **Which targets.** Unchanged: only targets the caller may already create or
  switch.
- **Writing the consent.** Only the owner-gated consent route writes the keystone;
  agent shells and file tools cannot (3.3, 6.1). A Shared Crew teammate is refused
  a change to this scope (6.1).
- **Why not `config.json`.** `config.json` is writable by an auto-approved agent
  shell wherever the namespace sandbox is not running (macOS, a container without
  user namespaces), since `config/loosening_provenance.py` seals it only where
  `enforcement_active` holds. A switch there could be turned on by the agent it
  empowers. `test/test_decisions_config.py::TestDefaults::test_no_field_here_is_a_switch`
  pins that no field of the `decisions` section arms anything, and the
  `decisions/consent.py` docstring states the rule: an authorization goes where the
  agent cannot write it.
- **Revocation.** Withdrawing the scope, or the Decisions switch, disarms each
  agent-armed session at its next turn (6.4). Sessions the owner armed are not
  touched.
- **Restart.** An agent-armed slot persists its model as inherit, so it restores
  unarmed and withdrawal wins across a restart (6.4). The remaining case is not
  this RFC's: transcript metadata is agent-writable, so a hand-written
  `"model": "auto"` re-arms any slot after a restart on main today. This is open
  question Q2.

## 10. Stated costs and limits

- A routed worker can run on a dearer tier than the conductor would have picked.
  That is the owner's choice when recording the scope.
- Autonudge wakes have no session of their own; they wake an existing chat. A
  conductor woken by autonudge is an ordinary agent caller and is admitted.

## 11. Alternatives considered

- **A `decisions.allow_agents_arm_route` field in `config.json`.** Declined:
  `config.json` is agent-writable outside the Linux sandbox, and the project keeps
  every decision-seam grant on the keystone (3.3).
- **Pass-through from an owner-armed caller.** A caller whose own slot has
  `jev_route=True` may arm its children, as a fork inherits. Declined: an owner
  who wants routed workers would have to put the conductor itself on routing,
  and a conductor is often pinned to a strong model on purpose.
- **Both the consent and an armed caller.** Strictest, but it has the same cost
  as the pass-through.
- **Rebuild `session_set_model` on `switch_slot_model`.** It would give one
  commit path, but `switch_slot_model` awaits the provider after its last gate,
  which is exactly what the deferred pick avoids, and it is a larger change than
  this feature needs.
- **Admit plain `auto` on `session_set_model` too.** Declined (section 5).
- **Fold plain `auto` only while the preview is on.** Open as Q6.
- **Leave plain `auto` on `session_create` and `session_fork` unchanged.**
  Declined: those doors would then arm routing and only one would answer to the
  consent.
- **Read the keystone at every turn start for every `auto` slot.** Declined: after
  a restart an agent's arm and the owner's own `auto` pick cannot be told apart,
  so it would either disarm the owner's chats or miss the agent's (6.4).

## 12. Relation to other documents

- `rfc-settings-default-decision-model.md` (#41143): related, not overlapping
  (section 3.5).
- `src/kiro_crew/docs/session-control.md` and `src/kiro_crew/docs/decisions.md`:
  updated by the implementation PR.

## 13. Open questions for maintainers

- **Q1. Teammates.** Should a change to `agent_route_arm` be host-owner only, as
  proposed, or follow the other scopes, which a Shared Crew teammate can change?
- **Q2. Agent-written metadata.** Transcript metadata is agent-writable, so a
  hand-written `"model": "auto"` arms any slot after a restart (6.4). Should the
  implicit arm (`model == "auto"`) require a gateway-held record of who chose it,
  for owner and agent slots alike? That is wider than this RFC.
- **Q3. Tier map.** Should the keystone also record the tier map the owner
  reviewed, as it records the endpoint, so an agent-written `model_route` cannot
  widen what an armed session may spend?
- **Q4. Settled.** Plain `auto` on `session_create` and `session_fork` answers to
  the same consent (6.3, section 8).
- **Q5. Error code.** Is changing `session_create`'s refusal of the exact sentinel
  from `model_rejected` to `model_owner_only` acceptable?
- **Q6. When to fold, and what an armed session restores to.** Should the
  plain-`auto` fold apply only while `_jev_preview_on` holds? And should an
  agent-armed session that came from plain `auto` restore on `auto` with routing
  off, rather than on inherit, which needs a gateway-held record of the arm? That keeps `auto`, the cheaper backend default, on
  installs where it never routes, at the cost that turning the preview on later
  arms those sessions without the consent. As proposed, the fold always applies
  without the consent, which is safe for routing but can cost more (section 8).
- **Q7. A person's `/model auto`.** A `/model auto` typed on the session's own
  surface, or in a linked channel thread (`slack/handler_runtime/inbound.py` runs
  linked-thread input with commands on), is a `person` write and arms with no
  consent (6.3). Agent text cannot reach it, because a `session_send` body opens
  with the `[sent by session` envelope (`session_control_parts/session_messaging.py`)
  and the slash dispatch keys on the first word. Should an allowed channel user
  who is not the owner keep that, or should it answer to the picker's owner gate?
- **Q8. Peer consent.** Should a later RFC let a hub arm a peer's session under the
  peer owner's own `agent_route_arm`, through a negotiated capability and an
  authenticated agent-writer marker? Until then the hub forwards no arming model
  value. A peer with `agent_turn_model_seam` judges a forwarded agent turn as an
  `agent` write, and for a peer without it the hub's envelope stops any slash
  command, so neither can arm (6.3).
- **Q9. Local owner tokens.** Should `/api/token/local` stop minting a plain owner
  token for processes the namespace sandbox does not cover, or mint one marked as
  an agent's (6.2)?
