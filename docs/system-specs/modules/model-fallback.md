# Model fallback

`agent.fallback_model` controls an optional retry after an active model exhausts
its transient-error budget before activity begins, or, on the dashboard and
sub-agent paths, after a capacity or throttle error outlasts the one continue a
turn gets once activity began. The implementation is
Kiro Crew-side: `llm_helpers.advance_fallback_candidate` changes the model through
the substitute `set_model` seam, and `test/test_llm_helpers_fallback_chain.py` pins that a
successful swap is observable before it is recorded.

On the ACP provider that seam is `AcpProvider.set_model`, so every fallback swap
and every primary restore re-applies the slot's reasoning effort to the newly
selected model (`reapply_live_effort`); an effort re-apply that fails is logged as a
warning and does not fail the model change.

A harness that takes its model at launch (`ACP_BACKENDS_MODEL_AT_LAUNCH`, Strands)
has the same seam: its `set_model` relaunches the process on the candidate and
reloads the session (`acp/launch_tuning.py`). It advertises no model list, so no
candidate is skipped as unadvertised; a chain entry another harness's catalog owns
is refused by that `set_model` instead, and the walk skips it. `auto` relaunches on
the model the harness's own settings name. The restore probe relaunches on the
primary the same way.

On such a harness only, an `auto` candidate is recorded as the model the session
serves after the swap (the marker, the walk's active entry and the returned candidate),
so the restore probe compares the marker against what the session runs. Every other
harness records `auto` as before.

## Configuration

`AgentConfig.fallback_model` is normalized by
`config/sections_agent.py:coerce_fallback_model`. `llm_helpers.configured_fallback_chain`
is the shared derivation used by the fallback callers:

- The automatic-routing sentinel is the field default; its configured value
  produces a chain containing that sentinel.
- A concrete model value produces a chain that tries the configured value before
  the automatic-routing sentinel.
- An empty value produces an empty chain, so the fallback branch remains inert
  and the existing terminal error path handles the failure.

`TestFallbackModelLoad` in `test/test_config_loader_agent_section.py` and
`TestCoerceFallbackModel` in `test/test_role_models.py` pin the default,
normalization, concrete-value ordering, and empty-value opt-out. The dashboard
PATCH schema in `dashboard/handlers/core_config_schema.py` applies the model-id grammar and
`_validate_role_model`; that validator allows the automatic and empty values,
rejects a known unusable concrete value, and permits a concrete value when no
advertised-model set is available, except that on an `acp`-namespace backend it
refuses a registered model with no kiro id (`model_registry.lacks_acp_id`).

## Trigger and candidate walk

The fallback path is eligible only after the normal transient retry budget is
spent on a transient error with no qualifying prior activity. Each surface
tracks that condition in its own stream loop: `llm_helpers.stream_and_collect`
requires no result text or tool activity, `dashboard/chat_runner.py` requires
no emitted or thought activity, and `subagent_manager/run_turn.py::_run_inner_impl`'s nested `_stream_with_transient_retry`
requires no activity. On all three, Kiro's per-user rate limit
(`AcpError.user_rate_limit`) never starts the walk: every model spends the same
allowance, so a swap cannot clear it and the error surfaces as its own, with no
line saying the model was throttled.

After activity, the dashboard and the sub-agent first spend their one continue
on the same model. When the error after that continue is a capacity or throttle
error (`llm_helpers.acp_error_is_capacity_or_throttle`: the structured
`acp_error_is_throttle` verdict or `AcpError.model_unavailable`, never Kiro's
per-user rate limit `AcpError.user_rate_limit`, which every model shares), they advance
the chain one candidate and continue the turn on the same live session there,
giving the candidate its own continue; they never replay the original prompt
after activity. A plain 5xx or a dropped connection after activity keeps the one
continue and then fails. On the dashboard each continue is its own turn, so a
continue that fails before its first token takes the zero-activity ladder above;
the swap after activity covers a continue that streamed and then failed. The
sub-agent counts activity across the whole run, so its continue always takes the
post-activity branch. `stream_and_collect` does not swap after activity: its
retry replays the original prompt, which could repeat a tool's side effect.

`llm_helpers.advance_fallback_candidate` owns candidate selection for all three
paths. It preserves the original primary from an existing provider marker when
available, otherwise from the active model. It then skips the primary, the
currently active model, and candidates absent from a known advertised-model
set. Membership and both skips are judged through `resolve_pin_spelling_on` with
the provider's backend, so on a backend that advertises pair ids a bare chain entry
folds to the advertised spelling, and without a backend the generic fold applies (a
persisted entry carrying a stale `<namespace>::<bare-id>` qualifier still matches a
backend that advertises the bare id); an entry absent under both spellings stays
skipped. An unavailable advertised set does not reject a
candidate; this is load-bearing because entitlement cannot be determined
without that set.

The helper calls the substitute `set_model` path and verifies that the serving
model changed before it records the candidate, publishes `TURN_FALLBACK_ATTR`,
or logs the swap. This witness prevents a non-raising no-op model selection from
being announced as a fallback. The wire call, the witness, the marker, and the
walked/active records all carry the advertised spelling of the candidate
(`_fallback_wire_spelling`); the chain's own spelling drives only the walk
bookkeeping. `TestSetModelWitness`,
`TestAdvanceFallbackCandidateAutoPrimary`,
`TestAdvanceFallbackCandidateNamespacedChain`, and `TestFallbackState` in
`test/test_llm_helpers_fallback_chain.py` cover no-op handling, marker-seeded primary
selection, advertised-model filtering, spelling folds, and chain progress.

`FallbackState.should_retry_active` owns the per-candidate retry allowance, and
`fallback_rewound_transient_budget` derives the dashboard counter from the same
allowance. The pinning tests in `test/test_llm_helpers_fallback_restore.py` and
`TestRunChatModelFallback` in `test/test_dashboard_chat.py` prevent the three
surfaces from granting different candidate budgets.

When no candidate can advance, `FallbackState.exhaustion_story` describes the
candidates actually tried. `stream_and_collect` and the sub-agent attach that
story to the terminal exception for their delivery paths; the dashboard retains
its slot-local walked candidates to render its terminal error. `fallback_story_of`
redacts and bounds the attached story centrally, and `append_fallback_story`
uses it for cron alerts, sub-agent errors, and heartbeat failure logs. Central
handling is load-bearing because fallback model values are configuration input
and each error surface must receive the same safe text.

## Surfaces

- `llm_helpers.stream_and_collect` accepts a caller-supplied fallback chain.
  The Slack gateway passes `configured_fallback_chain()` for its cron and
  heartbeat work, then `annotate_model_fallback` prefixes a delivered result
  while the provider marker remains active.
- `dashboard/chat_runner.py` swaps through `_fallback_swap_for_turn`
  (`dashboard/chat_turn/model_fallback.py`, which owns the dashboard's four swap and restore
  helpers named below) after its pre-activity transient branch; `_on_acp_transient_exhausted`
  (`chat_turn/acp_recovery.py`) persists a notice and requeues the same message as a synthetic
  recovery item. After output streamed and the one continue is spent
  (`slot._posttoken_retry_used`), a capacity or throttle error with a configured chain
  routes to `_on_acp_posttoken_fallback` (`chat_turn/acp_recovery.py`). It persists the
  partial FIRST, while the session is still on the model that wrote it, so the partial's
  usage row and footer name that model; then it swaps through `_fallback_swap_for_turn`.
  `_on_acp_posttoken_transient` writes the same notice (`_announce_fallback_swap`, shared by
  both arms) below the partial, re-arms `_posttoken_retry_used` and queues the continue on
  the live session; when that continue is dropped during its backoff (Stop, a follow-up, a
  steer), the walk state is reset as on the other no-requeue exits. A swap that finds no
  candidate ends on `_on_acp_error_card`, whose own persist finds the partial already
  saved. Both swaps' conditions exclude nested prompts, a Stop-suppressed cycle and Kiro's
  per-user rate limit (`AcpError.user_rate_limit`), which every model shares, so that turn
  ends on its own error row. The notice is `model_server_error_fallback` when the selected
  model's ladder ended on a provider 5xx (`slot._fallback_walk_server_error`, written at the
  walk's first swap) and `model_throttled_fallback` otherwise. On exhaustion
  `_on_acp_error_card` (`chat_turn/turn_failures.py`) renders the slot-local walk in the
  terminal error.
- `subagent_manager/run_turn.py::_run_inner_impl`'s nested `_stream_with_transient_retry` follows the zero-activity branch,
  uses the shared candidate helper, and applies `annotate_model_fallback` to
  the completed result. After activity, with its one continue spent, it moves through
  `llm_helpers.advance_fallback_after_activity` and the candidate's own continue
  (`_TRANSIENT_CONTINUE_MSG`) takes the in-turn retry with its `subagent_retrying` event
  and SEL record, never the dependency coordinator: the error's scope is the primary's,
  which the session has just left. On a spent chain that helper attaches the exhaustion story and the error raises.

`annotate_model_fallback` redacts model values before rendering and leaves the
marker in place. That persistence is load-bearing: subsequent successful turns
on the fallback remain visibly identified until restoration succeeds.

## Sticky restore

A successful swap is sticky on the provider through `TURN_FALLBACK_ATTR`.
`probe_fallback_restore` makes one start-of-turn attempt to restore the primary
for unattended callers. It keeps the fallback on a transient restore failure;
if the session no longer serves the recorded fallback, it clears stale state
without selecting a model.

The dashboard adapter,
`chat_turn/model_fallback._probe_fallback_restore_for_slot_locked`, applies the same probe to
slot-held state. It snapshots `slot.model` and `_model_pick_gen` when fallback
activates. Explicit single-slot and bulk model picks, plus a provider switch,
increment the generation; a rejected single-slot pick restores its prior
value. A changed generation makes the fallback record stale, so restore cannot
override an explicit user choice. When automatic provider backfill changes
`slot.model` without changing the generation, the restore hook reinstates the
activation snapshot before clearing fallback state. This prevents an automatic
fallback selection from becoming a persistent user pin.

`TestRunChatModelFallback` in `test/test_dashboard_chat.py` and
`TestSlotProbeWrapsSharedRestoreBody` in `test/test_dashboard_chat_model_pick.py`,
together with the restore tests in
`test/test_llm_helpers_fallback_restore.py`, pin the stale-record, explicit-pick, and backfill
invariants.

## Refusal fallback (`agent.refusal_fallback_model`)

A second, independent fallback with a different trigger: the model's CONTENT
FILTER declined the turn (`STOP_REASON_REFUSAL`), which the transient ladder
never enters because a refusal is deterministic for the model that issued it.
The premise of this feature is that refusal is NOT deterministic across model
families — a different model routinely accepts what another's filter declined
— so the dashboard retries the declined message once on a configured model.

- `AgentConfig.refusal_fallback_model` is normalized by
  `config/sections_agent_fields.py:coerce_refusal_fallback_model`: the empty default
  disables the feature (junk input collapses to disabled, never to enabled);
  the automatic sentinel defers to the `recommended_model` the provider's
  refusal envelope names, resolving to disabled when it names none; a concrete
  id is used directly. The dashboard PATCH schema applies the same grammar and
  validator as `agent.fallback_model`.
- `chat_turn.model_fallback._refusal_fallback_retry` (called with the turn) gates the
  retry: interactive prompts only (no nested depth, and only a turn whose
  ledger actor is `user` — a cron, autonudge, or sub-agent wake keeps the
  terminal refusal, since nobody attends its announced swap), not while a
  Stop is suppressing requeues, never while a USER
  follow-up is already queued (`_has_user_queued_followup` — user speech in
  the queue is the user's next
  intent, often a correction of the refused message, and the replay's
  index-0 insert would jump it; a queued cron notification or sub-agent
  completion is orchestration and does not suppress the retry), and at most
  once per user message
  (`slot._refusal_fallback_attempted`) so a refusal from the fallback too is
  terminal and renders the ordinary card plus a fallback-also-declined note.
  The Stop and queue gates are re-checked after the swap lands: a stop or a
  follow-up arriving during the `set_model` await unwinds the swap through
  the witnessed restore helper and surfaces the refusal instead. Both gates
  read the monotonic `_stop_pressed()` counters alongside the stop-state
  check, so a Stop that pressed and already resolved back to idle during
  the turn (or during the swap await itself) still suppresses the retry —
  the state check alone would miss it, and the enqueue-time stop-generation
  snapshots would bake the moved counter in, blinding the drain purge.
- `chat_turn/model_fallback._refusal_fallback_swap` performs one explicit hop through the
  substitute `set_model` seam with the same silent-no-op witness as the chain
  walk, records `(primary, candidate)` on the SLOT (deliberately not
  `TURN_FALLBACK_ATTR`, whose start-of-turn probe would restore the primary
  before the retry ran), snapshots `_model_pick_gen` so a later explicit pick
  is detectable at restore, and refuses a candidate equal to a model that
  refused the prompt: the session's own, or the model kiro-cli ran it on last
  (`engine_attributed_model`), which the switch back at the prompt's end has
  already taken the session off. When a fallback IS configured but resolves to
  the session's own model (`_refusal_fallback_is_same_model`), a separate `notice` row carrying the
  `refusal_fallback_same_model` gateway-notice token says the retry was skipped
  because the fallback is the same model and to pick a different one, rather
  than the `fallback_off` sentence that reads as no fallback set. When the session is unpinned (the automatic-routing sentinel, so the
  active model reads as unknown), the swap runs only when the sentinel is
  advertised as a switch target: the restore leg would have to
  `set_model("auto")`, and a partition that does not serve the sentinel
  refuses it, which would strand the session on the candidate for every
  later turn. Unprovable return leg → the refusal surfaces unswapped. A
  CHAINED swap — a second refusal arriving while a kept record still
  names the true primary (the prior restore failed or silently no-oped) —
  preserves that recorded primary instead of overwriting it with the stale
  fallback the session is stranded on, so the eventual restore returns to the
  user's real model rather than to fallback A. While the record is live, the
  turn-end usage row treats the session like an active throttle fallback: the
  provider's resolved model is the temporary candidate, never persisted into the
  durable pin (no site writes the served model into `slot.model`, see
  model-selection.md), and usage rows attribute to the model that actually served
  the turn.
- The retry is requeued at queue index 0 as a synthetic recovery item, in one
  of two shapes decided by `_turn_tool_calls`. A turn refused before it
  dispatched any tool replays the declined message verbatim, carrying its
  attachment lists in their original typed form (`files` and `dirs` stay
  distinct meta keys, so a folder attachment retries as a folder); streamed
  text alone does not change that. A turn refused AFTER dispatching a tool is
  continued instead: the fallback model, in the same session, receives
  `_REFUSAL_FALLBACK_RESUME_MSG` as a CONTINUATION payload with no attachments
  (the original turn already delivered them), because replaying the message
  would run its side effects twice. Because a verbatim replay is the
  user's own words, it cannot be
  recognized by the fixed synthetic-recovery texts — and not by text at
  all: the drain redacts credentials, inside URLs too, after the swap
  records the raw message, so string equality breaks for exactly the
  content most likely to draw a refusal. Recognition is the drained
  entry's queue id, matched by the drain (the entry must drain alone; a
  merge folding user input into the dispatch is a correction, not the
  retry) and passed into the runner as a parameter. The consuming turn
  re-validates before honoring it — recorded binding, slot and session
  stop generations, pending steers, queued user follow-ups — because the
  drain's own checks run before the turn task is spawned and a Stop,
  correction, or rebind can land in that window; a tripped check aborts
  the replay with the same cancellation notice the drain purge uses, the
  allowance stays spent, and the model swap is unwound by the next genuine
  turn's restore probe. The abort returns before the turn's `try`, so
  `_run_chat`'s exit guard runs the turn's tail (learn-cron-dashboard.md,
  "Every turn exit runs the turn's tail"): the superseding message
  dispatches unless the sub-agent hold or the admission sweep keeps it, and
  otherwise `_finish_queue_cycle` starts an armed synthesis or sends the
  terminal `chat_done`. The later pre-stream supersession abort sits inside
  the `try` and leaves the tail to the turn's `finally`. The model-access
  and image-history replays carry the same consume-seam check and the same
  exit, and all three families revoke by one rule
  (`RecoveryReplays.revalidate` in `dashboard/recovery_replays.py`: a
  rebind away from the recorded
  session, a Stop past the enqueue snapshots or in flight, or user input
  queued behind the replay), at the drain and again at the consume seam,
  each posting its family's cancellation notice. The model-access replay is
  identified only by the queue id its swap recorded: the drain matches the
  drained entry against it and claims it for the turn (`_run_chat`'s
  `_replay`), which keeps
  the spent one-shot for that replay alone, so a record whose entry left the
  queue another way (a hard kill's clear, the admission sweep) can never
  make a later turn read as the replay. A sub-agent completion the model
  never consumed is classified once, at the requeue
  (`_replay_owes_delivery`), and only when the turn's message IS the
  completion: dispatched as one, or a recovery entry `_queue_recovery`
  marked as its verbatim requeue (`_replays_completion`). It is a result the
  parent is still owed, so a
  model-access or image-history requeue queues it as the completion it is
  (`SUBAGENT_COMPLETION_KIND`, as the sign-in retry does), with no family
  record, and a soft Stop in flight does not skip the model-access swap
  for it; a hard kill (`_stop_state == "killing"`) discards it like the rest
  of the queue. Nothing else revokes it, the admission sweep exempts it like any queued
  completion, and a newer user message runs after it. Without a family
  record its turn refreshes the model-access one-shot like any completion
  turn; the bound on a second swap is then the candidate selector itself,
  because a swap fires only for a model absent from the advertised list and
  its candidate is always taken from that list. The synthesis turn (actor
  `subagent`, runner-authored), a runner-written continuation or retry
  prompt queued for the completion, and a turn after the completion was
  consumed owe nothing and stay ordinary, cancellable recoveries. A
  genuine new message drops a stale record (a Stop
  can purge the queued replay) and re-arms the one-retry allowance —
  GENUINE meaning user-origin: a kind-tagged recovery requeue of the
  user's own words (a pre-output process failure re-queueing the turn)
  never re-arms, and a recovery requeue of the replay itself — whichever
  recovery family issued it — carries the
  retry identity onto the fresh entry with refreshed stop snapshots, so
  the re-run is still the episode's one retry rather than a fresh episode
  (a crashing fallback replay cannot re-arm and cycle), and the drain's
  refusal-specific validation covers the requeue-to-dispatch window a
  family's own requeue-time guards cannot see.
- Restore is single-message: at the start of the first turn that is neither
  the replay nor a synthetic recovery continuation (a runner-authored
  continuation of the fallback turn must finish on the model that produced
  it), `chat_turn/model_fallback._restore_refusal_fallback` moves the session back to the
  recorded primary — a definite restore, not a probe, because the primary is
  not throttled. The record is applied only under the binding the swap
  recorded: when the slot has since rebound to a different session, the
  client on hand serves the rebound session, and applying the record
  through it would move that session's model to a primary it never chose —
  the restore drops the record with a warning instead (the recorded
  session is unreachable through the slot). It runs immediately
  after session acquisition, before the
  `slot.model` backfill and any model-window-dependent prompt construction,
  so the genuine turn is assembled against the primary's context window. The
  restore is witnessed like the swap: a non-raising `set_model` that did not
  move the model keeps the record for the next turn instead of stranding the
  session on the fallback. A pick-generation that moved since the swap, or a
  session already off the candidate by other means (explicit pick, reset),
  clears the record without selecting a model; a failed restore keeps the
  record for the next turn. The explicit-pick guard is two-layered because
  two slots can drive one wire session (a channel-born slot and its
  dashboard alias share `effective_session_key`): the slot-local pick
  generation covers picks on this slot, and a CLIENT-scoped explicit-pick
  epoch — stamped by the live-switch path on the shared client object and
  snapshotted at swap time — covers a pick made through any alias. The
  stamp lands immediately after `set_model` succeeds, before the effort
  reapply: the wire session serves the pick from that moment, so a reapply
  failure that falls back to reset must not leave the landed pick
  unstamped for a sibling restore to overwrite. A pick
  that took the session-reset path replaces the client entirely; the
  moved-off check catches it except when the alias picked exactly the
  candidate, an accepted compound-corner residual. Both the swap and the
  restore run under the same session-scoped switch lock the pick handlers
  take (`llm_helpers.slot_switch_session_lock`), acquired before the slot's
  pick lock. The lock keys off the TURN's binding, captured once at turn
  start and threaded into the swap, which stamps it on the slot; the
  restore locks on that recorded key rather than a live re-derivation. A
  slot's binding is mutable mid-turn (a cron result binds an unbound slot,
  a relink moves a bound one), and deriving at each seam would put swap and
  restore in disjoint lock domains while the replay drained onto a session
  the refused turn never ran on — the drain purges the replay when the
  live binding differs from the recorded one (the unbound-to-bound case is
  already dropped by the admission sweep's fail-closed booleans; the
  recorded-key check catches the bound-to-bound relink those booleans
  cannot see, and clears the episode's dispatch-gate record either way).
  The restore reads the epoch snapshot once before its
  `set_model` await, so without that serialization a pick landing inside
  the await window would be applied first and silently overwritten when the
  restore's write completed last; the swap writes the snapshot AFTER its
  own `set_model` await, so an unserialized pick landing inside that await
  would be folded into the snapshot and blind the restore's guard. Under
  the lock the switches are strictly
  ordered — a pick either completes first (the epoch check drops the
  record) or starts after the restore finishes and wins by ordering. Two seams cooperate with that rule. The
  same-value pick short-circuit in `dashboard/chat_api/slot_model.py` (the "nothing to switch"
  early return) is suppressed while either fallback record is live, so a user
  re-picking the displayed primary actually moves the wire model back — the
  pick-generation bump then makes the restore a deliberate no-op rather than
  the only path off the fallback. And when the moved-off model is explained
  by an ACTIVE throttle walk whose recorded restore target is the refusal
  candidate (the walk advanced off it mid-retry), the restore hands over
  instead of dropping, whichever model the walk landed on, the refusal primary
  included: it rewrites the walk's restore target to the refusal
  primary, so the walk's own restore returns the session there rather than to
  the intermediate candidate.

The refusal retry is dashboard-only. Unattended surfaces (cron, heartbeat,
sub-agents) keep the terminal refusal behavior.

## Engine-side fallback (kiro-cli)

Users read this as the settings page's Kiro harness fallback note (`website/src/pages/settings/KiroHarnessFallbackNote.tsx`).

kiro-cli can move a turn onto another model by itself, inside one
`session/prompt`, under both of its engines: KAS (the `kas` harness,
`kiro-cli acp --agent-engine v3`) when its model fallback is enabled, and the V2
engine (the default `kiro` harness). Crew sees
an ordinary terminal for such a turn, so its own fallback above never runs for
it; the engine reports the move in a notice instead. `acp/engine_fallback.py`
is the only reader of the two wire shapes:

- KAS: `session_info_update` with `_meta.kiro.kind: "model_fallback"`,
  `{from, to?, trigger, scope, reason?, agentSubtaskId?}`. `scope: "session"`
  means KAS pinned the target as the session's model.
- V2: `_kiro.dev/session/update` with `update.sessionUpdate: "model_fallback"`,
  `{from, to, cause, source, promoted}`; the promotion is a second notice.

Both decode to `ModelFallbackNotice` with the rules kiro-cli's own terminal UI applies,
so the two clients tell a user the same thing: an id is accepted only as one
token of the engine's model-id grammar (and only when the credential scrub
leaves it unchanged), an unknown `trigger` is reported as `unknown`, an unknown
`scope` keeps the hop without promoting, a KAS notice carrying `agentSubtaskId`
is a sub-agent's own move and is not shown, and a same-id move is a retry on
one model rather than a switch. `_dispatch.classify_notification` (and
`AcpClient`'s classifier) route the V2 notice as action `model_fallback`
rather than as sub-agent activity; the KAS notice arrives through
`AcpSessionHandle._handle_kas_session_info`. Both emit `EVENT_MODEL_FALLBACK`.

State follows the engine, through `EngineFallbackTracker` on the handle and on
`AcpClient`:

- A turn-scoped hop sets `_resolved_model_id` to the target, so the turn's usage
  and stats (`read_effective_model`) are credited to the model that answered.
  The next prompt puts the prior value back, unless something else changed it
  since, because the engine starts that prompt on the user's model. Each move
  (hop, promotion, restore) rebases the context stats to the new model's window
  (`AcpPromptStats.rebase_to_window`), as `set_model` does. A model
  switch that lands in between (`set_model` on the handle or the client) cancels
  the restore through `EngineFallbackTracker.note_model_set`, including a switch
  onto the hop's own target, which the value comparison alone cannot tell apart
  from the hop.
- A promotion is a fallback that kiro-cli keeps after the prompt: on a refusal it
  makes the target the session's model (`model-fallback-adoption.ts`,
  `promote: trigger === 'refusal'`), and kiro-cli offers no client option to keep
  the move to the prompt. Crew keeps it to the prompt itself. While the prompt
  runs, `_model` and `_resolved_model_id` name the target, and
  `EngineFallbackTracker.promotion` records the move with the owner's
  `_model`, `inherited_model` and `model_pin_refused` from before it. When the
  prompt ends, `llm_helpers.restore_engine_promotion` moves the session back to
  the model it ran before the move through the one restore body,
  `probe_fallback_restore` (its moved-off check, witness and never-raise rule),
  then puts those three fields back, so a pinned session keeps its pin and an Auto
  or unpinned one stays Auto or unpinned; an Auto session goes back to `auto` even
  when the engine named the model Auto had routed the prompt to. However the
  record ends (a witnessed switch, a moved-off or stale record, a cancel after the
  switch lands) the fields are put back, and a switch back that fails or is
  refused leaves them as they were before it, since the session still runs the
  target. Chained promotions (A to B, then B to C)
  go back to A, and so does a promotion after a turn-scoped hop in the same prompt
  (A to C for availability, then C refused and B promoted): the hop's restore value
  is the model the prompt started on. A promotion back onto that model (A to B,
  then B to A) needs no switch, and a promotion the session left without
  `set_model` is stale; both are forgotten with the three fields put back and
  nothing switched. An agent switch (`set_mode`) ends the promotion when kiro-cli's
  `agent/switched` frame names a model: the handle drops the record as it judges
  the switch at the next prompt's start (`_served_default_after_set_mode`), and the
  provider's retry before that prompt waits for the judgement. A switch whose frame
  names no model leaves the session on the fallback, which that prompt's end
  switches back. The fallback answers the refused prompt only: if the session's own
  model refuses again on the next prompt, the engine may fall back again, for that
  prompt only. `test/test_engine_fallback_turn_scoped.py` pins every case.
- Every prompt `AcpProvider` sends restores there: `stream` and `stream_command`
  restore when the terminal passes through, before it reaches a caller that stops
  reading at it, and again when the stream closes (a cancel, an error, a caller
  that stops early, a teardown step that raises), and `compact` restores when its
  drain ends, a drain its caller cancels included. A sub-agent run on its own
  process prompts through that `AcpProvider` too. A shared-runtime run streams on
  its `AcpSessionProvider` itself, with no `AcpProvider` above it, so that
  provider's own `stream` makes the same switch backs for every prompt of the run
  (`acp/session_provider_engine_fallback.py`): before the prompt is written, its
  `[ACTIVE MODEL]` line restated as above, at its terminal and when its stream
  closes. An `AcpProvider` sends through the session's `stream_events`, which sends
  the prompt and nothing else, so each prompt is switched back by one provider. The
  run's teardown restores once more (`subagent_manager/run_lifecycle.py`) before it
  keeps the transcript a continue loads: on every ending but a reap, a limit, a
  cancel or an error included, and after the run's ending is claimed (with no await
  after its complete event) and its last usage row is written, so that row bills the
  model that ran. The switch back goes through the provider's `set_model`, so an
  `AcpProvider` applies the slot's effort again; a shared run's
  `AcpSessionProvider.set_model` switches the model only. A cancel during the switch
  back (a Stop, a bounded wait) waits for it to finish, its effort write included,
  for at most `_SWITCH_BACK_CANCEL_WAIT_SECS`, and then goes on with the owner's
  fields put back. kiro-cli writes the switch to
  its own session record, so a reload or a gateway restart starts on the session's
  own model too. A model switch made since the move (a person's or an agent's pick,
  Crew's own swap) goes through `set_model`, whose `note_model_set` drops the
  record, so it is never undone. A switch back that fails or is unwitnessed keeps
  the record, and the next prompt `stream`, `stream_command` or `compact` sends
  tries again before it is written, so that prompt starts on the session's own
  model whenever the switch can be made. The prompt was built on the fallback, so
  when that retry moves the session `stream` restates the prompt's `[ACTIVE MODEL]`
  line to the model it runs on. The dashboard turn makes the same retry itself,
  after Crew's own turn-start restores and before its `model.route` baseline
  (`_jev_route_baseline`) and the line are read (`chat_turn/turn_dispatch_gates.py`).
  While no switch back has landed, that baseline, and the one a sub-agent start is
  priced against (`model_route.inherited_baseline`), name the model the switch back
  returns to (`provider_return_model`; an owner on Auto names none, as an Auto
  session does), so a routed turn never puts the session back on the fallback.
  Crew's own turn-start restores run before that retry. When a pending engine
  promotion explains why the session moved off Crew's candidate, the shared probe
  compares against the engine's live target and restores Crew's primary instead of
  dropping Crew's record (see Crew's restores below). With no matching promotion, a session found off Crew's fallback still drops
  Crew's record and restores nothing
  (`test_engine_fallback.py::test_without_the_switch_back_crews_restore_drops_its_record_instead`).
  A chat's switch back runs inside its turn's own lease, so no live pick can land
  during its round trip: the dashboard defers a mid-turn pick to the turn
  boundary, after the switch back, and a channel's `/model` needs the session's
  `try_acquire`. The record is kept in memory only, so a gateway restart before a switch back
  lands leaves an unpinned chat on kiro-cli's session record, which names the
  fallback; a pinned chat's cold start asks for its pick. A session that replaces
  one in the same process takes the model fields from before the promotion
  (`fields_before_promotion`), never the fallback `_model` names until a switch back
  lands: a fresh conversation (`session_provider_new_conversation.py`) re-applies the
  chat's pick or inherited default, or nothing for an unpinned or Auto chat, and a
  reload for an MCP change (`session_provider_mcp_reinject.py`) re-applies the pick.
  That reload restores kiro-cli's record, which names the fallback, so the promotion
  moves to the reloaded handle (`carry_promotion`) and the next switch back returns
  an inherited, unpinned or Auto chat to its own model there too. The same in-memory
  record also limits a shared-runtime sub-agent run whose teardown switch back
  fails: it keeps the fallback transcript, so a continue of an unpinned run loads it.
- A native slash command (`_kiro.dev/commands/execute`) sends no prompt, so
  `AcpProvider.stream_command` starts its turn's walk itself
  (`begin_turn_without_prompt`): its footer names the model the session runs, not
  the last prompt's fallback.
- The refused turn stays credited to the model that answered it after the switch
  back: its footer and turn stats (`dashboard/handlers/usage.py:read_turn_model`)
  and its usage row (`engine_attributed_model`, below) read the turn's walk
  (`engine_served_model`) before the session's own fields, and the walk lasts until
  the next prompt starts. A prompt that starts while a switch back is still
  pending runs on the fallback, so its walk starts on the promotion's target
  (`EngineFallbackTracker.begin_prompt`): its footer and usage row name that model
  even once its own end switches the session back. The per-interaction telemetry event names the session's
  model (`_model`), as it does for a turn-scoped hop.
- No pick Crew stores takes the fallback: not the dashboard slot's `slot.model`,
  its pick generation or the client pick epoch, not a channel's `_model_pref`
  (Telegram, Discord, Webex), and not a Bot chat's model. The dashboard records
  the notice on the turn's walk only (`chat_turn/session_events.py`), and the
  channels read nothing after a turn. A pick a person makes during the refused
  turn is applied at the turn boundary, after the switch back, and wins; kiro-cli
  itself skips the promotion when the pick reaches it during the turn. A dashboard
  pick of the model a failed switch back left the session on can succeed with no
  switch, because the session already serves it (`slot_model._live_serves_target`);
  that pick ends the promotion (`keep_promotion_as_pick`), so no switch back undoes it.
  `test_engine_fallback.py::test_the_next_cold_start_requests_the_slots_own_pick`
  and `test_bot_thread_follows_bot_model.py` pin the dashboard and the Bot thread.
  `engine_promoted_model`, the display-only slot field the chip read after a
  promotion, has no writer.
- Crew's own throttle and refusal restores, the dashboard's and the unattended
  marker's alike, pass their state through the shared probe. If the engine's switch
  back succeeded, Crew's candidate matches again and the restore returns the session
  to Crew's primary. If the promotion still stands, the probe compares against the
  engine's current model and leaves the promotion, Crew's record and the marker as
  they are: a primary switch that lands ends the promotion (`note_model_set`), so
  the session's pick and served model name the primary; an engine already back on
  Crew's primary ends both with no switch and no field write; and a raised, refused,
  silent-no-op or cancelled restore leaves both for the provider's before-prompt
  retry, which returns the session to Crew's candidate. The promotion's saved owner
  fields are never written over Crew's primary: Crew's own swap set them to its
  candidate. Crew's swaps themselves, the throttle walk (`advance_fallback_candidate`)
  and the refusal swap, take the primary they record from the model the session goes
  back to while a promotion stands (`engine_return_model`: the promotion's source,
  `auto` for an Auto owner), not from the fallback it serves. Once the switch back
  has landed, both also skip the model kiro-cli ran the failed prompt on
  (`engine_attributed_model`) as well as the session's own, and the
  poisoned-conversation canary probes that model (`chat_turn/turn_failures.py`). The engine's own
  `state=(source, target)` restore never matches itself, because the probe matches
  Crew's candidate against the promotion source, while that call's candidate is the
  target.
- Every usage row bills an engine move to the model the engine ran, through one
  rule, `llm_helpers.engine_attributed_model(pin, provider)`: the dashboard row
  (`dashboard/chat_turn/turn_stats.py`), cron sequential and isolated
  (`slack/gateway_runtime/cron_turn_sequence.py`, `cron_turn.py`), sub-agent rows
  (`subagent_manager/usage_row.py`), and a background turn's row and crew-log entry
  (`llm_helpers_parts/background_turns.py:background_turn`). A background turn reads
  it with the turn's billing, before its fresh conversation replaces the session and
  the walk with it; the consolidation pass's warnings
  (`history_consolidation_pass._call_llm`) name the same model. A
  turn-scoped hop leaves a pinned `slot.model` on the pin, so the row cannot
  read the pin; Crew's own fallback keeps its separate
  `provider_fallback_active` check.

What the user sees is one end-of-turn line (`EngineFallbackWalk.line`):
`"<from> refused|was unavailable|yielded"` per hop, then `answered by <to> for
this turn`, `<to> produced no answer` (a multi-hop walk that faulted),
`No model answered`, or `cancelled`. A promotion is not named, because Crew moves
the session back once the prompt ends. Which ending it is comes from the turn's terminal stop reason,
for both engines (`acp/engine_fallback.py:walk_outcome`): a cancel cancelled; a
refusal, a timeout, a stale recovery, an `error:` reason or an empty one did not;
any other reason (`end_turn` among them) answered. A promotion is NOT read as an answer: KAS pins its target at
move time, before that target answers.

The terminal is trustworthy on both engines because of one rule at the ACP
layer, not in any consumer. `AcpPromptStats.terminal_refusal` relabels a
prompt's terminal `refusal` whenever a refusal was recorded on
`_kiro.dev/metadata`, because Kiro ends a filtered turn `end_turn`. In a V2
refusal fallback that recorded refusal belongs to the model being left. On the
wire it arrives as a `_kiro.dev/metadata` refusal, then the `model_fallback`
hop, then the prompt's answer: `stopReason: end_turn` when a later hop answered,
`refusal` when none did. That order is kiro-cli 2.32.0's, captured off the wire
in `test/fixtures/acp_frames/kiro/refusal-fallback-live.jsonl`, and
`test_engine_fallback.py` replays the capture through a session handle. So
`EngineFallbackTracker.apply` drops the recorded refusal on a V2 refusal hop
(`_drop_superseded_refusal`). A target that refuses too records a fresh refusal,
which folds as usual. A decline, an availability hop and every KAS notice leave
it alone; KAS reports its own terminal. Clearing at the hop rather than the
promotion matters, because the promotion notice can reach the client after a
refusal the target sent, and clearing there would wipe that refusal.

Every consumer reads the terminal from the same `EVENT_COMPLETE`: the dashboard
notice and refusal card, cron, heartbeat, the sub-agent run's outcome
classification, and the channel turns. So none of them carries an engine check
of its own.

The refused model's text is cut by one rule, `acp/engine_fallback.py:RefusalHopText`,
on the turn loops that collect a turn's text and hand it over whole:
`llm_helpers.stream_and_collect` (cron sequential and isolated, heartbeat, and
its other callers), the background one-liner (`run_bg_oneliner`), a
team-channel agent's post (`channel._stream_task`), a webhook hook turn
(`dashboard/handlers/hooks.py`), a task-runner step (`task_executor.execute_task`),
the task-runner refine turn, and the title, prompt-optimizer and eval scenario
turns (`messaging/auto_title.py`, `dashboard/handlers/optimizer.py`,
`eval/runner.py`). On a refusal hop (`cause: refused`, not a
promotion) the text since the last tool call leaves what the loop collected;
text before that call stays. When no model writes text after the hop and the
turn ends `refusal`, the cut text is put back, so the reply is not empty. Text
a loop already passed on as it streamed (`stream_and_collect`'s `on_chunk`) is
not taken back, so `stream_and_collect`'s retries that replay only an attempt
with no text still count it. Not cut yet (#42779): `kirocrew chat`
(`cli_chat.py`) and `messaging/driver.TurnDriver`, which show text to the reader
as it arrives; and cron's post-token resume
(`slack/gateway_runtime/cron_dispatch.py`), which keeps the partial from
`on_chunk` ahead of the continuation's text after a transient error.

The dashboard appends the line once from the turn's `finally`, as a persisted
notice, whatever path ended the turn. The unattended surfaces (cron sequential
and isolated, heartbeat, sub-agent runs) prefix it to the delivered result
through `annotate_model_fallback(..., stop_reason=)`, passing the terminal stop
reason each already captures; a caller that saw no terminal passes `None` and the
line reads as answered.
Crew's refusal retry is dashboard-only, so there is no
refusal card to suppress on those surfaces. Native Slack inbound runs its own
turn loop (`slack/handler_runtime/turn.py:_run_turn`), which reads only the V2
refusal hop (`cause: refused`, not a promotion): `_AnswerStream.on_model_fallback`
drops the refused model's streamed text, and `_deliver_answer` forces the final
seal to overwrite the live message and prefixes the line through
`annotate_model_fallback`. When no later hop answered (a `refusal` terminal with
no text), the refused text is put back under the line, so the reply is never
empty. A throttle or capacity hop keeps its partial text and prints no line
there. The dashboard turn and the sub-agent run drop the refused text on the
same hop, from the text since the last tool call: the dashboard's open segment
(`dashboard/chat_turn/session_events.py:_on_model_fallback`: the segment, its
chunk rows and the live tail, so the flush saves the fallback's text alone and
its `chat_message` overwrites the tab's streamed copy), and the sub-agent's
final segment, from the prompt in flight only (`subagent_manager/run_turn.py`:
the result, the live partial and `result.txt`; a partial an earlier prompt
streamed, which a transient continue keeps, stays). Text before that tool call
is an earlier model call's and stays,
unless an open code block or marker deferred the dashboard's cut there; on the
captured wire there is none. When no model writes text after the hop and the
turn ends `refusal`, the refused text is put back (`_restore_refused_text` on
the dashboard; the sub-agent's result and `result.txt`), as on Slack. The standalone
channel transports (Telegram, WhatsApp, Discord, Webex, Slack transport mode,
and the autonudge wake turn) run through `messaging/driver.TurnDriver`, which
prints no fallback line, the engine's or Crew's own; the session's model state
still follows the engine there, because the session handle keeps it, and the
provider moves the session back when the prompt ends.

Where a surface SHOWS which model a conversation is on, it follows the engine
rather than naming the model that refused:

- The sub-agent tab's model chip, the `subagent_done` frame and the completion
  card all read `SubagentInfo.resolved_model`, set at spawn from the session's
  served model. At the end of each prompt, where the run settles that prompt's
  usage (`_RunCreditAccounting.settle`), `engine_attributed_model` replaces it with
  `engine_served_model(client)` (the walk's last target, else the session's
  standing promotion, which outlives a recovery prompt's new walk) when the
  engine moved the session; a switch back leaves the walk alone. When the prompt
  had no move, it takes the session's served model
  instead (`""` on Auto, which names no model): the switch back after an earlier
  prompt's move put the session back on the run's own model, which that prompt ran on.
  Every ending settles the run's last prompt, a stop, an error, a limit and a reap
  included, and the run's finished write records that prompt's model with the
  result flag (`write_finished_result`'s fields). The run persists the model when the engine's
  notice arrives (`EVENT_MODEL_FALLBACK`), while it is live and holds its
  conversation, so every ending has it and no write lands after `done`, where
  it could roll back a continue's `keep`. The session's `served_model` cannot
  be used for this: a turn-scoped hop leaves a pinned `_model` alone. A swap
  Crew's own sub-agent ladder makes, before or after activity, goes through
  `set_model`, so the run reads the new `served_model` and records and persists
  it the same way as soon as the swap lands; a swap onto `auto`, which names no
  model, records `""` (unknown) rather than keep the model that refused. A
  dashboard tab that was already open keeps the chip it last drew then: its
  store never clears a known model id to `""`.
- The Telegram, Discord and Webex `/model` pickers show their own per-conversation
  `_model_pref`, which is also what a cold start re-applies. A promotion never
  moves it: the fallback answered one turn, and the provider moves the live
  session back to the model the pick put it on when that turn's prompt ends.

App code reaches all of this through `agent_sdk/drivers/acp_vocab.py`, which
re-exports the engine-fallback names, so no consumer imports `kiro_crew.acp`
for it (`scripts/check_agent_sdk_boundary.py`).

Crew's own fallback is unchanged and is not gated on the engine's: a turn the
engine moved that still ends in an error or a refusal enters Crew's walk or
refusal retry as before. A turn the engine recovered never reaches them, because
it ends `end_turn` on both engines (above), so they need no gate on the engine's
walk. Two
consequences are accepted. Crew may then take another hop in the same turn, past
the engine's own hop limit. And a turn-scoped hop is not reflected in
`served_model` (it prefers the pinned `_model`), so Crew's walk can choose the
engine's failed target as its own candidate when that model is also configured
as `agent.fallback_model`.

## Non-goals

- Swapping models after activity has begun in `stream_and_collect` (it replays the
  prompt; a swap there needs a continue-in-session design first), on a plain 5xx or
  connection error, or in a nested dashboard prompt. (The refusal fallback
  above is a distinct trigger: it replays the whole message when no tool ran
  and continues from the completed work when one did.)
- Per-crew, per-cron, or per-role fallback chains.
- A dedicated per-turn model field on the ACP wire.
- kiro-cli changes. The engine-side fallback above is read, never driven.

## Tests

`test/test_engine_fallback.py` covers the engine notice decoders, the tracker,
the end-of-turn wording, and the handle, dispatcher and dashboard seams.
`test/test_engine_fallback_turn_scoped.py` drives a real `AcpProvider` over a
session handle on both engines' model wire and pins that the engine's fallback
answers its own prompt only, for every kind of chat pick.
`test/test_engine_fallback_pending_switch_back.py` drives the same stack while a
switch back has still to land: Crew's restores and swaps over it, the next prompt's
footer, usage row and `[ACTIVE MODEL]` line, a cancel during the switch back, the
dashboard turn and pick, and a shared-runtime run's later prompts.
`test/test_refusal_hop_text.py` covers the refusal hop's cut on each turn loop
that uses `RefusalHopText`, and the put-back and the transient and
rejected-model replay guards through `stream_and_collect`.

`test/test_llm_helpers_fallback_chain.py` and
`test/test_llm_helpers_fallback_restore.py` cover chain derivation, candidate
selection, retry state, story handling, and unattended restore. `test/test_dashboard_chat.py`
covers dashboard fallback and slot restore. `test/test_subagent_turn_resilience_retry.py`
and `test/test_cron_gateway_integration_llm.py` cover sub-agent and gateway wiring.
`test/test_config_loader_agent_section.py`, `test/test_role_models.py`, and
`test/test_dashboard_handlers_core_coverage_agent_settings.py` cover configuration
loading and PATCH validation.
