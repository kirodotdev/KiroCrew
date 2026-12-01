---
title: Let agent sessions arm Auto (decision model) on the sessions they create or switch, behind an owner consent
status: draft
author: kirocrew agent session, directed by jeeshofone
created: 2026-11-29
last-audited: 2026-11-29
audited-at: 87c71904be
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
`87c71904be`. A citation names the file and a symbol in it, not a line number.
Paths are under `src/kiro_crew/` unless they start with `test/` or `docs/`.

## 1. Summary

A conductor, a team lead or a Bot that dispatches workers through
`session_create`, `work_dispatch` or `session_set_model` cannot put a worker on
**Auto (decision model)**. Every spelling of the entry is refused with
`model_owner_only` (HTTP 403), because arming per-turn routing is an owner
action. An owner who wants routed workers must open each worker chat and pick the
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
- With it off, two things change from today: an agent's `session_create` or
  `session_fork` that would give the new session plain `auto` starts it on the
  default model instead (the reply says so), and `session_create` with the exact
  sentinel is refused as `model_owner_only` instead of `model_rejected`
  (section 8). Everything else is as today.

## 2. Terms

- **Sentinel.** The id the picker sends for Auto (decision model):
  `JEV_ROUTE_MODEL = "auto:jev"` in `dashboard/chat_handlers.py`. Its two display
  spellings, `Auto (decision model)` and `Auto (Jev)`, are the other members of
  `_JEV_ROUTE_SPELLINGS` in `dashboard/session_control_parts/model_switch.py`.
- **Arm.** Putting a slot on `model="auto"` with `slot.jev_route=True`, so its
  user turns ask the `model.route` decision point which tier model to run on
  (`_jev_route_armed` in `dashboard/chat_turn/decisions_hooks.py`).
- **Agent caller.** A session-control call that carries an attested caller
  session key, the way every `session_*` tool call does.

## 3. Motivation

### 3.1 What main does today

Three doors put a model on a slot directly, and a fork copies one (3.4). Only one
of them resolves the sentinel.

| Door | Code | Sentinel today |
|---|---|---|
| Model picker route and the in-turn `/model` command | `switch_slot_model` in `dashboard/chat_api/slot_model.py` | Resolved to `model="auto"` plus `slot.jev_route=True` when `caller.owner` is true (`is_owner_dashboard_request`). `SlotAgentSwitchCaller.for_turn` is never the owner. A non-owner gets `owner_only`. |
| `session_set_model` | `set_model_target` in `dashboard/session_control_parts/model_switch.py`, committed by `apply_pending_model_pick` | Every sentinel spelling and plain `auto` are refused with `model_owner_only` before any other gate. The pick is deferred and committed at the target's next turn start, which re-runs the gate synchronously and sets `slot.jev_route=False`. |
| `session_create` and `work_dispatch` | `create_session` in `dashboard/session_control_parts/session_create.py`, `_model_pin_refusal` in `dashboard/session_control_parts/session_create_pins.py` | `auto:jev` fails `_MODEL_NAME_RE` (`validation_parts/input_bounds.py`) and is refused as `model_rejected`. Explicit `auto` is ACCEPTED: `_model_rejected_reason` admits it and `_normalize_model` only maps deprecated names, so the child starts on `slot.model == "auto"` (see 3.4). |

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
4. One predicate decides whether an agent may arm, and one function resolves the
   sentinel, for every door.

## 5. Non-goals

- Changing the model picker, the in-turn `/model` command, or the owner gate in
  `switch_slot_model` for HTTP and turn callers.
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
that a session an agent armed goes back to its default model when it is reloaded
or Kiro Crew restarts (6.4).

`api_decisions_consent_put` admits `is_owner_dashboard_request` callers. A Shared
Crew teammate passes that check (`dashboard/handlers/core_config_patch.py` notes the same of the
owner gate). This scope lets agents spend the host owner's credential, so the PUT
accepts a change to it only from `is_host_owner_dashboard_request`, as
`dashboard/handlers/core_config_patch.py` does for admission keys (open question Q1).

### 6.2 One predicate

Beside `_is_jev_route_pick` in `dashboard/chat_api/slot_model.py`:

```python
def agent_may_arm_route(state, caller_session_key: str) -> str | None:
    """Why the agent session may NOT arm routing, or None to admit it."""
```

It returns a refusal reason, in this order:

| Order | Refused when | Read from |
|---|---|---|
| 1 | the keystone does not record `agent_route_arm`, or cannot be read | `consented_agent_route_arm` |
| 2 | no slot answers to the caller session key | `caller_slot_key` |
| 3 | the caller slot is app-scoped (`slot._app` non-empty) | the slot |
| 4 | the caller is ownership-fenced | `_caller_is_ownership_fenced` |
| 5 | the caller is channel-linked, mirrored or Slack-bound | `linked_session_key`, `get_mirror_link`, `channel_drives_session` |
| 6 | the caller is a cron run | `cron_job_id_from_session_key`, the `cron-` tab name (`cron_tab_name`) |

The keystone read is a small file read. The callers make it off the event loop
before their synchronous sections, as `_jev_preview_on` is read today, and pass
the answer in; the synchronous commit at turn start uses the value the turn read.

The target is judged by the gates that already run: `authorize_target` for
`session_set_model`, the creation rules for `session_create`, and
`relay_archive_refusal` for a read-only relay archive.

The HTTP picker route and `/model` never call this predicate. Their gate stays
`caller.owner`.

### 6.3 One resolution

The sentinel resolves to the state `switch_slot_model` already writes for it,
`model="auto"` and `jev_route=True`. One helper beside the predicate,
`arm_route_for_agent(slot)`, writes that state plus an in-memory mark,
`slot._jev_route_by_agent=True`. The doors:

- `switch_slot_model`: unchanged, except that every pick it commits clears the
  mark (and its rollback restores it), so an owner pick is never treated as an
  agent's.
- `session_set_model`: the exact sentinel and its two display spellings pass the
  early `model_owner_only` refusal only when `agent_may_arm_route` admits the
  caller. `PendingModelPick` records `jev_route=True`. `apply_pending_model_pick`
  asks the predicate again in its synchronous commit section. If it now refuses
  (the consent was withdrawn in between), the model half of the pick is dropped
  and audited as a gate refusal is today. Otherwise it calls
  `arm_route_for_agent`.
- `session_create` and `work_dispatch`: the exact sentinel is checked before
  `_model_pin_refusal`. When the predicate admits, the child starts armed. When it
  refuses, the call fails with `model_owner_only` instead of today's
  `model_rejected` charset refusal, so the caller learns why.
- `session_create` with plain `auto`: when the child's model would be plain `auto`
  (the explicit argument, or a crewmate's inherited `worker_model: "auto"`), the
  predicate is asked. When it admits, `auto` arms the child as the sentinel does,
  with the mark. When it refuses, the child bypasses inheritance and starts on its
  own agent's default or the global default model, never a crewmate's own pin,
  and the reply names the fold
  (`"model_folded": "auto"` beside the model it started on) and why. Nothing is
  refused, so a caller that sent `auto` keeps working. The fold is its own
  branch in `create_session`, after the inheritance step: it clears `model_name`
  so it does not re-enter inheritance and pick up `worker_model: "auto"` again.
  It does not reuse the `inherited_model_dropped` branch, which refuses an
  explicit pin and whose reply flag renders as an unusable Bot profile model. (A crewmate's own `model: "auto"` is not a
  second source: `worker_session_defaults` already reads it as inherit.)
- `session_fork` by an agent (`fork_slot` with `jev_route_allowed=False`): a
  parent on plain `auto` gives the child `auto` only when the predicate admits,
  and then through `arm_route_for_agent`, with the mark; otherwise the child
  starts on inherit `""`, and the fork reply carries the same `"model_folded":
  "auto"` field as the create reply. A fork of an agent-armed parent never copies the
  parent's arm by value. An OWNER's fork from the dashboard
  (`jev_route_allowed=is_owner_dashboard_request`) of an agent-armed parent copies
  `auto` and `jev_route` without the mark: the child is an owner arm, which
  withdrawal does not reach, because the owner chose it.
- "Plain `auto`" means the case-folded match, `.strip().lower() == "auto"`, as
  `_jev_route_armed` reads it and `session_set_model` already folds it:
  `_model_pin_refusal` admits `Auto` and `AUTO` too.
- `arm_route_for_agent` on a slot the owner already armed (owner-picked
  `jev_route=True`, or an owner `auto` with no mark) leaves it an owner arm and
  sets no mark, so withdrawal and the persistence rule never touch it.
- The mark is cleared by the writers that set `slot.model` or `jev_route` to
  something else, among them: `switch_slot_model` and the bulk `api_chat_slots_model`
  (`dashboard/chat_api/slot_model.py`), the concrete-model commit in `apply_pending_model_pick`
  (`dashboard/session_control_parts/model_switch.py`), `_clear_loaded` (`dashboard/chat_follow_default.py`), `_clear_open`
  (`dashboard/bot_chat_follow.py`) and the harness-change reload in
  `dashboard/agent_admin/crew_update.py`. Others (the provider reload in
  `dashboard/server_runtime/config_watch.py` and the `legacy_base` fold in
  `dashboard/chat_api/slot_effort.py`) need not, because of the backstop: the persistence rule and
  the disarm below apply only to a slot whose mark is set AND whose `jev_route` is
  set or whose `model` folds to `auto`, so a mark a later writer missed cannot
  erase a concrete pick.
- The throttle fallback is the exception the backstop does not cover. It keeps
  its own copy of the pin, `slot._fallback_slot_model`, taken when the fallback
  starts (`dashboard/chat_turn/model_fallback.py`), and its restore
  (`_probe_fallback_restore_for_slot_locked`, whose `on_restored` callback
  `_heal_backfilled_slot_model` writes that copy back to `slot.model`) checks only
  the pick generation (`slot._model_pick_gen`) and the client pick epoch. After a
  disarm the copy would put `auto` back with no mark. So the disarm counts as a
  pick: it bumps `slot._model_pick_gen`, and the restore's existing staleness
  check then discards the saved `auto` instead of writing it back.

### 6.4 Withdrawing it wins

`_route_model_for_turn` (`dashboard/chat_turn/decisions_hooks.py`) already reads
the keystone off the event loop. For a slot carrying `_jev_route_by_agent`, it
also reads `agent_route_arm`. When the scope is no longer recorded, the turn does
not route; the slot is disarmed (`jev_route=False`, and `model` moved from `auto`
back to inherit `""`, so the `model == "auto"` arm in `_jev_route_armed` does not
keep it routing); the mark is cleared; `slot._model_pick_gen` is bumped, as any
pick bumps it; and the SEL records the disarm. The disarm must beat every path
that could put `auto` back in memory, and the throttle fallback's restore
(`_heal_backfilled_slot_model`) is one: the bump makes its staleness check
discard the copy it saved (6.3). The
composer chip then reads the inherited model.

An owner who wants that session routed after withdrawing the scope picks Auto
(decision model) in its picker, which is an owner arm and is not affected.

**Across a restart.** Measured at `87c71904be`: the mark is in memory, so the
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
default model when it is reloaded or Kiro Crew restarts." Every in-process rehydrate (History resume, `rehydrate_slot_from_history_async`)
restores from the same persisted `""`.

One case no turn-start check reaches, and which this RFC does not change: the
transcript metadata line is agent-writable (the `_read_model` comment), so an
agent that writes `"model": "auto"` into a transcript gets the implicit arm after
the next restart. That holds for every slot on main today, owner chats included,
and is open question Q2.

### 6.5 Audit

Every admitted and refused arm writes the existing session-control SEL record
(`_audit` in `dashboard/session_control_parts/model_switch.py`, the create audit in `dashboard/session_control_parts/session_create.py`) with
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

Two behaviour changes (section 8): an agent's `session_create(model="auto")` or
`session_fork` of an `auto` slot no longer arms routing without the consent, and
`session_create` with the exact sentinel answers `model_owner_only` instead of
`model_rejected`. The migration is one owner act: record `agent_route_arm` on the
Decisions card once. Such children then arm again, but unlike today the arm does
not survive a reload or a restart (6.4).

One residual this plan does not reach: sessions an agent created on plain `auto`
before the upgrade sit on disk as `"model": "auto"` with no mark, so they restore
armed and withdrawal never reaches them. A one-time fold at upgrade would need to
know which sessions an agent created, and the only record of that (`created_by`
in the metadata line) is agent-writable, so the RFC names the residual instead.
The owner can pick a model in those sessions, or close them.
Otherwise the scope is absent on every keystone and nothing else changes until
the owner records it. One implementation PR, about 200 lines of source
(backend and the card switch) and 250 of tests, built after this RFC is accepted.

## 8. Backward compatibility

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
  the arm no longer survives a reload or a restart (6.4); today a persisted `auto`
  child stays routed across a restart. After the reload it runs on inherit, which
  `dashboard/chat_turn/turn_admission.py` resolves as `slot.model or agent_model`, so it can cost more
  than `auto` did. That includes a crewmate worker armed from the owner's own
  `worker_model: "auto"` pin: the pin is lost at the first reload, so the card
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
- **Who can arm.** Only agent sessions on the owner's own dashboard. The cross-app
  case the owner gate names (an allow-listed non-owner with an empty `app` claim)
  never reaches the predicate, because it arrives through the HTTP picker route.
  App-scoped sessions, fenced deputies, channel-driven sessions (whose turns any
  allowed channel user can type) and cron runs are refused by the predicate.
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
- **Q6. When to fold, and what an armed session restores to.** Should the
  plain-`auto` fold apply only while `_jev_preview_on` holds? And should an
  agent-armed session that came from plain `auto` restore on `auto` with routing
  off, rather than on inherit, which needs a gateway-held record of the arm? That keeps `auto`, the cheaper backend default, on
  installs where it never routes, at the cost that turning the preview on later
  arms those sessions without the consent. As proposed, the fold always applies
  without the consent, which is safe for routing but can cost more (section 8).
- **Q5. Error code.** Is changing `session_create`'s refusal of the exact sentinel
  from `model_rejected` to `model_owner_only` acceptable?
