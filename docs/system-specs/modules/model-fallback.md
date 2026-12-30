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
warning and does not fail the model change. A cancel (a Stop, a bounded wait) that
lands after the switch waits up to 30 seconds for that effort write before it goes
on, and cancels a write still running then. Without the wait, the next restore probe
would see the session on the primary and clear its record without switching, so
nothing would write the primary's effort.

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
  the automatic-routing sentinel. A Claude Code family alias
  (`CLAUDE_CODE_PASSTHROUGH_ALIASES`) is kept as written whatever Claude Code's
  cached model list holds, and its kiro id follows it in the chain: the walk tries
  the alias only on a chat whose model list holds it, and judges the kiro id
  after it as it judges any other entry.
- An empty value produces an empty chain, so the fallback branch remains inert
  and the existing terminal error path handles the failure.

`TestFallbackModelLoad` in `test/test_config_loader_agent_section.py` and
`TestCoerceFallbackModel` in `test/test_role_models.py` pin the default,
normalization, concrete-value ordering, and empty-value opt-out. The dashboard
PATCH schema in `dashboard/core_config_schema.py` applies the model-id grammar and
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
continue and then fails. Kiro's per-user limit does not swap either, but the
dashboard continues such a turn each time while the request limit gate is on
([acp-client.md](acp-client.md#kiro-request-limit-gate)). On the dashboard each continue is its own turn, so a
continue that fails before its first token takes the zero-activity ladder above;
the swap after activity covers a continue that streamed and then failed. The
sub-agent counts activity across the whole run, so its continue takes the
post-activity branch. A continue goes out again instead when, on a run that
applied no candidate, a throttle or capacity error that no candidate takes ends a
continue: the run waits on the dependency scope and sends a continue when the
coordinator holds the run, at most `TRANSIENT_RETRIES` times for a continue
refused before any event and as many for one that streamed first, because the
sub-agent's whole run is one turn and its one continue would never renew
([subagent.md](subagent.md)).
`stream_and_collect` does not swap after activity: its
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
candidate, except a Claude Code family alias, which is sent only to a harness that
lists it; this is load-bearing because entitlement cannot be determined without that set.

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
  while the provider marker remains active. That walk runs only before any text
  or tool call, because its retry replays the original prompt.
- A cron agent turn's post-token resume (`_cron_stream_with_posttoken_resume`,
  `slack/gateway_runtime/cron_dispatch.py`) covers the turn after that point.
  It gives the model one CONTINUE re-prompt on the live session after a
  transient error that lands once text has streamed or a tool call has fired
  (`acp_error_after_tool_activity`). When that continue fails
  on a capacity or throttle error, the function moves the live session through
  `llm_helpers.advance_fallback_after_activity` (the sub-agent's helper, with
  `surface="cron"`) and the candidate gets its own continue, never the task
  again; each candidate the chain reaches gets exactly one. The chain is the
  caller's `fallback_models`, the one `stream_and_collect` walks before any text,
  and the walk starts past the candidate the provider's sticky marker names
  (`_posttoken_fallback_state`), so a candidate the pre-token walk or an earlier
  turn already left is not revisited. The continuation calls pass
  `probe_restore=False`, so `stream_and_collect`'s start-of-call restore probe
  does not hand the continuation back to the primary the session just left. A
  spent chain attaches the exhaustion story and raises the last continue's
  error, tagged `TOOL_ACTIVITY_ATTR` so no caller replays the task; a plain 5xx,
  a dropped connection and an empty chain raise after the one continue. Kiro's
  per-user rate limit never moves the session. While the request limit gate is on, a
  refusal after output continues the run again, and up to `TRANSIENT_RETRIES` refusals
  in a row may end a continue before its first output; with the gate off it raises
  after the one continue. The call sites in `cron_turn.py` already prefix
  the result through `annotate_model_fallback` and bill the usage row to the
  model the marker names; `carried_credits` sums every interrupted prompt.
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
  ends on its own error row. A pre-token spent usage limit (`AcpError.usage_limit`) on a
  `<provider>/<model>` id skips same-model retries and advances immediately to the next
  fallback candidate naming another provider (`excluded_providers` skips same-provider and
  unprefixed entries including `auto`, and remembers every spent provider for the walk);
  without one (or for an unprefixed model) the turn ends on its `usage_limit` card. The notice is `model_server_error_fallback` when the selected
  model's ladder ended on a provider 5xx (`slot._fallback_walk_server_error`, written at the
  walk's first swap) and `model_throttled_fallback` otherwise. On exhaustion
  `_on_acp_error_card` (`chat_turn/turn_failures.py`) renders the slot-local walk in the
  terminal error.
- `subagent_manager/run_turn.py::_run_inner_impl`'s nested `_stream_with_transient_retry` follows the zero-activity branch,
  uses the shared candidate helper, and applies `annotate_model_fallback` to
  the completed result and to the whole answer a claimed completed ending
  rewrites `result.txt` from, the copy `GET /api/spawn/{id}` returns for a done
  run (`spawn_status`, and the member text `spawn_sub_agents` inlines in place of
  the completion event); output kept after a generate failure appends the same
  line to `result.txt` with its warning, unless another path already owns the run's ending. After activity, with its one continue spent, it moves through
  `llm_helpers.advance_fallback_after_activity` and the candidate's own continue
  (`_TRANSIENT_CONTINUE_MSG`) takes the in-turn retry with its `subagent_retrying` event
  and SEL record, never the dependency coordinator: the error's scope is the primary's,
  which the session has just left. On a spent chain that helper attaches the exhaustion story and the error raises.

- The channel turns retry a refused model, not a throttle. `llm_helpers.retry_refused_model` wraps
  the stream of `messaging/driver.TurnDriver` and of native Slack. When the account cannot use the
  session's model (a reopened KAS session is sent its saved pin unjudged), it moves the session to
  `reactive_model_candidate` and sends the message once more. When that is `auto` and the account's
  known list leaves `auto` out, or there is no other choice (`auto` itself was refused), the first
  listed model that was not refused is used. No second send follows an event of
  `acp.types.PROMPT_ANSWER_EVENTS` (the set that makes the session forget the row a rewind needs),
  one that showed or asked the chat something, or a steer. The steer stamp is read before the switch
  and before the rewind; a message that was rewound is sent again unless the person pressed Stop or
  the caller's gate refuses (shutdown). A recorded message the backend did not remove is not sent
  again, and a replacement refused as well is not retried: both raise the first error, except that a
  replacement refused after it did something raises its own. The second prompt's `[ACTIVE MODEL]`
  line names the replacement. The retry posts nothing: it hands the notice to the caller's
  `messaging.switch_notice.SwitchNotice`, which joins it to the first answer text that shows, after
  the caller's own filters. So a review draft holds it, a turn that shows no text or ends quietly
  has none (the swap is then in the log only), and the transcript has it with the answer. No
  `TURN_FALLBACK_ATTR` marker is written: the pick is kept, and a later reopen tries it again.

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
fallback selection from becoming a persistent user pin. The first turn that sends
a prompt after a model-access swap skips the probe (`_model_access_swap_unserved`):
it is that swap's own replay, and restoring there would send it back to the model
that just refused the account. A cancelled replay drops the skip, so the next
genuine turn probes as usual.

A cancel (a Stop, a bounded wait) can reach a swap inside its `set_model` after the
session has switched, while the provider still awaits its own work (the effort
re-apply, the settings re-seed). The throttle walk, its dashboard adapter, the
refusal hop and the model-access swap then still write the record their restore
reads, when the provider's model string shows the session moved
(`swap_landed_before_cancel`), and let the cancel go on. A cancel before the switch
lands writes nothing. `test/test_model_fallback_swap_cancel.py` cancels at each await
of the swap.

A cancel ends the walk's cycle with no card and no requeue, so none of the exits that
reset the cycle's state runs: the walk's position (`_fallback_candidate_idx`,
`_fallback_walked`), the same-model budget the swap rewound (`_transient_5xx_retries`),
the turn's re-send count (`_turn_retries`) and the L1 count the health panel shows
(`_infra_retries`, which every no-requeue exit resets with the budget; the L1 ladder
keeps its own attempts). Every top-level turn resets them as it
hands back its slot (`turn_entry._turn_release_handles`), unless one of two things
holds. A retry is still queued: an entry `_queue_recovery` queued with a kind (its meta
carries `recoveryTurnId`), on the queue or among the reports a Stop holds, which the
drain sends once the slot can run. That is the turn's own retry, or the walk's replay
that a steer or a sub-agent completion runs ahead of and that is cut short; a retry
another cycle queued keeps the state too. A kindless entry is a person's message put
back and continues nothing. Or the turn did not land and queued nothing (a tool call
written as text, a promise-only notice): the landed reset keeps those counters too. A
turn that lands resets them whatever waits on the queue. So after a cancelled walk with
nothing queued, the next turn gets the whole same-model ladder, its walk starts at the
chain's first candidate, its card names only the candidates it tried, and the restore
probe's index condition holds. `test/test_fallback_walk_after_cancel.py`
cancels inside the swap, in the backoff after it and in the same-model backoff.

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
  id is used directly. A Claude Code family alias
  (`CLAUDE_CODE_PASSTHROUGH_ALIASES`) is kept as written, and
  `_resolve_refusal_fallback_target` sends it as written only to a chat whose model
  list holds it; any other chat (KAS lists no models) is sent its kiro id. The
  dashboard PATCH schema applies the same grammar and validator as
  `agent.fallback_model`.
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
  is detectable at restore, and refuses a candidate equal to the refusing
  model; when a fallback IS configured but resolves to that same model
  (`_refusal_fallback_is_same_model`), a separate `notice` row carrying the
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
  model-access, image-history, thinking-binding or lost-session requeue
  queues it as the completion it is
  (`SUBAGENT_COMPLETION_KIND`, as the sign-in retry does), with no family
  record, and a soft Stop in flight does not skip the model-access swap
  for it. The lost-session arm keeps its Stop gate for it, because it cannot
  tell a hard kill that already settled from a soft Stop; a hard kill
  (`_stop_state == "killing"`) discards it like the rest of the queue. Nothing else revokes it, the admission sweep exempts it like any queued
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
  instead of dropping: it rewrites the walk's restore target to the refusal
  primary, so the walk's own restore returns the session there rather than to
  the intermediate candidate.

The refusal retry is dashboard-only. Unattended surfaces (cron, heartbeat,
sub-agents) keep the terminal refusal behavior.

Every content-filter decline WARNING ends with the same fields, rendered by
`chat_turn/turn_settle._decline_log_fields`: the retry line in
`_refusal_fallback_retry`, and the streamed-explanation and text-less lines of
a decline nothing retried. They are `model=` (the session's active model; on
the retry line, the primary read before the swap; redacted and cut to 120
characters), `origin=` (the turn's `_crew_log_actor`), `recovery=` (the turn
is a queued recovery), `prompt_chars=` (the prompt's length in characters) and,
only when the provider reports one, `context=<used>/<window>` (on the retry
line, read before the swap, so it is the primary's window, not the fallback's).
`_decline_context_tokens` reads it: a used count of 0 that the provider marks
unknown (`context_usage_unknown()`, as right after a compaction) leaves the
field out, so the line never reads `context=0/<window>` for an unmeasured
context. No prompt text reaches the line.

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
- A promotion is the model kiro-cli is now on, and Crew reflects it.
  `_resolved_model_id` takes the target, and so does `_model` when the session
  was pinned; an unpinned session stays unpinned. On the dashboard
  (`dashboard/engine_fallback.py`) a pinned slot's `slot.model` takes it (a pin
  the session withheld at startup, `model_pin_refused`, which the engine never
  ran, is left alone, and so is a pick the user made during the turn,
  `_deferred_model_switch_key`, which the turn boundary applies; the line then
  reads `for this turn`) and the promotion counts as a pick
  (`_model_pick_gen` and the client pick epoch move),
  so a re-apply (respawn, warm-pool claim, cold start) or a pending Crew restore
  does not put the session back on the model kiro-cli left. Chained promotions
  (A to B, then B to C) count as one move from A to C, unless a channel already
  followed the first, which leaves its pick on B.
  `test_engine_fallback.py::test_the_next_cold_start_requests_the_model_the_engine_promoted`
  pins it. A Bot's thread with no pick of its own is unpinned here: `slot.model`
  holds only a person's pick, never a copy of the Bot's model, so the promotion lasts
  only as long as the live session and the thread's next fresh start asks for the
  Bot's model again. A promotion stored in such a thread would outlive every later
  change to the Bot's setting, and the Bot's composer offers no model control to
  clear it. An unpinned slot records the promoted id as `engine_promoted_model`
  instead, display only: the dashboard's teardown of the session drops it, an armed
  reset hides it, and the composer chip names the promoted model while
  `served_model` still equals it.
  A person's own pick in the thread (on KAS, `/model <id>` typed there)
  still wins and still takes the promotion.
  `test_bot_thread_follows_bot_model.py` pins both.
- A promotion while Crew's own throttle or refusal fallback serves the slot
  (`_active_fallback_model` or `_refusal_fallback_primary` set) is the one
  exception on the dashboard. The model the engine moved off is Crew's fallback
  candidate, not the user's model, so `slot.model` keeps the user's primary and
  neither the pick generation nor the epoch moves. Crew's record follows the
  engine instead (`_retarget_crew_fallback` moves `_active_fallback_model`, the
  turn marker and `_refusal_fallback_candidate` onto the target), so Crew's
  restore still finds the session on its candidate and returns it to the
  primary. The line reads `answered by <to> for this turn`, because Crew moves
  the session off that model. The unattended surfaces hold only the provider's
  marker, so `probe_fallback_restore` does the same at the next turn's start: when
  the tracker's last promotion moved Crew's candidate to the model now serving,
  the marker follows and the restore runs. The probe consumes that promotion,
  so a later one chains from the new candidate even when the restore failed. A
  promotion back onto the primary ends Crew's fallback on every surface: the
  record is cleared, there is nothing to restore, and the line names the primary
  as the conversation's model.
- Every usage row bills an engine move to the model the engine ran, through one
  rule, `llm_helpers.engine_attributed_model(pin, provider)`: the dashboard row
  (`dashboard/chat_turn/turn_stats.py`), cron sequential and isolated
  (`slack/gateway_runtime/cron_turn_sequence.py`, `cron_turn.py`) and sub-agent rows
  (`subagent_manager/usage_row.py`). A
  turn-scoped hop leaves a pinned `slot.model` on the pin, so the row cannot
  read the pin; Crew's own fallback keeps its separate
  `provider_fallback_active` check.

What the user sees is kiro-cli's end-of-turn line (`EngineFallbackWalk.line`):
`"<from> refused|was unavailable|yielded"` per hop, then `answered by <to> for
this turn`, `answered by <to>, now this conversation's model`, `<to> produced
no answer` (a multi-hop walk that faulted), `No model answered`, or `cancelled`, with a promotion named on every line that does not
already name it. Which ending it is comes from the turn's terminal stop reason,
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
with no text still count it. A channel turn's `messaging/driver.TurnDriver`
cuts the same run from the reply it returns. It first releases what its text
filters and redactor hold, keeps the run's leading whitespace (the tool-call
break), and hands the cut text to the renderer as `REFUSAL_HOP`.
`Renderer.on_refusal_hop` takes it back only while the run is an exact tail of
what the renderer still holds or edits, and returns whether it did; the default
keeps what was shown. iMessage, Weixin, Feishu, Teams and Slack's channel
renderer hold the whole reply until the turn ends. Discord, Telegram, WhatsApp,
WeCom and Webex cut it from the message they still edit and redraw it; a run a
rotation, seal or fold already put on a message of its own stays, and WhatsApp
settles a flush in flight before it decides. A `refusal` terminal with no text
after the hop sends `REFUSAL_KEPT`, which puts the text back on a renderer that
took it. `kirocrew chat` (`cli_chat.py`) cannot take printed text back: plain
mode prints a note on stderr at the hop, and another when no model answered
after it; `--json` and the Stop hook get the reply with the run cut. The
dashboard's live view of a channel turn (`messaging/dashboard_live.py`) keeps its
streamed copy until the reply row replaces it. Not cut yet (#42779): cron's
post-token resume (`slack/gateway_runtime/cron_dispatch.py`), which keeps the
partial from `on_chunk` ahead of the continuation's text after a transient error.

The dashboard appends the line once from the turn's `finally`, as a persisted
notice, whatever path ended the turn. The unattended surfaces (cron sequential
and isolated, heartbeat, sub-agent runs) prefix it to the delivered result
through `annotate_model_fallback(..., stop_reason=)`, passing the terminal stop
reason each already captures; a caller that saw no terminal passes `None` and the
line reads as answered. While Crew's own fallback marker is set, a promotion is
worded as a move for this turn, because Crew restores its primary next run.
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
still follows the engine there, because the session handle keeps it.

Where a surface SHOWS which model a conversation is on, it follows the engine
rather than naming the model that refused:

- The sub-agent tab's model chip, the `subagent_done` frame and the completion
  card all read `SubagentInfo.resolved_model`, set at spawn from the session's
  served model. At the end of a run, `subagent_manager/run_turn.py` replaces it with
  `engine_served_model(client)` (the walk's last target, else the session's
  standing promotion, which outlives a recovery prompt's new walk) when the
  engine moved the session. The run persists the model when the engine's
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
- The Telegram, Discord and Webex `/model` pickers keep their own per-conversation
  `_model_pref`, which is also what a cold start re-applies. After each turn,
  `follow_engine_promotion` moves a pinned pick onto a model the engine promoted,
  the same rule as a pinned dashboard slot. An Auto pick stays Auto, and a
  turn-scoped hop changes nothing. The caller passes the pick it read when the
  turn started, the same value it hands the cold start (`before=`), so a pick
  the user changed during the turn is left alone, and so is a pick naming a model
  other than the one the promotion replaced (a `/model` choice stored for the
  next session while the live one still ran the earlier model). The follow
  reads the session's standing promotion (`EngineFallbackTracker.promotion`),
  not the turn's walk, because a prompt the channel runs after the answer
  (post-turn compaction) starts a new walk. A promotion is read only while the
  session still serves it: an agent switch that activates its own model
  without `set_model` makes it stale for the served-model reader and the
  follow alike. A turn-scoped hop after the promotion does not, since the
  next prompt goes back to the promoted model (`next_prompt_model`). Each promotion is read once,
  followed or skipped, so a later turn cannot apply it again. Discord follows only after a prompt the call
  ran (`TurnOutcome.stop_reason` set), so a BUSY or refused monitor wake leaves
  the running turn's promotion to that turn. Discord and Webex follow before
  their post-turn attachment cleanup, the first await after the session is
  released, so a prompt that starts there cannot reset the walk first. A resumed dashboard session on
  Telegram or Discord is left alone, since its model is the dashboard slot's.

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

- Swapping models after activity has begun inside `stream_and_collect` itself (it
  replays the prompt; the surfaces that continue in session, the dashboard, the
  sub-agent ladder and cron's post-token resume, each own that swap), on a plain
  5xx or connection error, or in a nested dashboard prompt. (The refusal fallback
  above is a distinct trigger: it replays the whole message when no tool ran
  and continues from the completed work when one did.)
- A heartbeat or other `stream_and_collect` caller without a continue-in-session
  step of its own.
- Per-crew, per-cron, or per-role fallback chains.
- A dedicated per-turn model field on the ACP wire.
- kiro-cli changes. The engine-side fallback above is read, never driven.

## Tests

`test/test_engine_fallback.py` covers the engine notice decoders, the tracker,
the end-of-turn wording, and the handle, dispatcher and dashboard seams.
`test/test_refusal_hop_text.py` covers the refusal hop's cut on each turn loop
that uses `RefusalHopText`, and the put-back and the transient and
rejected-model replay guards through `stream_and_collect`.

`test/test_channel_model_refusal_retry.py` covers the channels' retry of a refused model.

`test/test_llm_helpers_fallback_chain.py` and
`test/test_llm_helpers_fallback_restore.py` cover chain derivation, candidate
selection, retry state, story handling, and unattended restore. `test/test_dashboard_chat.py`
covers dashboard fallback and slot restore. `test/test_subagent_turn_resilience_retry.py`
and `test/test_cron_gateway_integration_llm.py` cover sub-agent and gateway wiring.
`test/test_cron_posttoken_fallback.py` drives cron's post-token resume through the
real `stream_and_collect` with a scripted session: the swap and the candidate's own
continue, a throttle after a tool call and before any text, the walk over several
candidates, the spent chain's story, and the errors that never walk.
`test/test_config_loader_agent_section.py`, `test/test_role_models.py`, and
`test/test_dashboard_handlers_core_coverage_agent_settings.py` cover configuration
loading and PATCH validation.
