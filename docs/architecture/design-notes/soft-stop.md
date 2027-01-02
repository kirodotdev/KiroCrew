# Cooperative stop, with a hard-kill fallback

A user-initiated Stop (the dashboard button, Slack `!stop`)
first asks kiro-cli to cancel the turn cooperatively and escalates to a hard
process kill only when it does not acknowledge within a budget. This note records
why the escalation exists, why each surface behaves as it does, and the races the
implementation has to survive.

## Why cooperative first

A hard kill discards in-memory kiro-cli state, so conversation context has to be
re-injected from JSONL on every resume, and that re-injection is lossy:
mid-stream tokens not yet flushed to JSONL are gone, and in-flight tool results
are discarded. It also pays a process respawn (the warm pool cushions this but
does not eliminate it) and risks orphaning MCP child processes.

The ACP protocol gives a clean acknowledgement: `stopReason: "cancelled"` on the
`session/prompt` response. So the cooperative path is preferred, and the kill is
kept only as the fallback for a backend that demonstrably will not honor a
cancel.

## Why the kill is still reachable

Cooperative cancel can block indefinitely behind a long tool call, which is why
kill-first was the earlier policy. A stop that silently does nothing is worse
than a stop that costs a respawn, so the budget exists to bound the wait, and a
second press escalates immediately for a user who is not willing to wait it out.

## The budget

`agent.soft_stop_budget_secs` (`AgentConfig` in `config/sections_agent.py`), default `10.0`, clamped to
`[0.5, 60.0]`. `AgentConfig.__post_init__` clamps rather than raises, matching
what the dashboard PATCH path and the loader already do; an out-of-range value
logs a WARNING. `config/schema.py` picks the field up automatically by dataclass
introspection, so it is editable from the CLI and from Settings with no extra
plumbing.

A caller that knows its turn acknowledges late passes `ack_budget` to
`stop_turn`, which replaces the budget for that one stop. The dashboard Stop
button's first press on a typed `/compact` (`slot._compact_command_turn`) passes
the compaction wait budget (`SessionManager.compact_wait_budget_secs()`, 300 s
unless `session.compact_wait_secs` sets it). KAS acknowledges a cancel during a
compaction only when its summary call returns, which can take longer than the
soft-stop budget, and the hard reset at the end of that budget restarts the
session. The chat shows the stop as pending until the engine reports the
compaction cancelled; a second press still kills. The press's request stays open
for that wait, and the wait applies on every backend: one whose compaction never
acknowledges a cancel keeps the first press pending until the compaction wait
ends, where it used to reset after the soft-stop budget. The second press is the
way out.

The budget is also handed down into the ACP client, and that matters: the client's
read loop abandons a cancelled turn as unresponsive once its own grace window
elapses, so a grace shorter than the caller's budget would make the loop bail
first and force a session-losing hard kill even though the caller was still
willing to wait. `cancel_session(grace_secs=)` therefore sets
`_cancel_grace_secs = max(_CANCEL_GRACE_SECS, grace_secs)` (floor 10s), so a
configured budget above the floor genuinely extends the window.

## The layers

### ACP client

`AcpClient.cancel_session(grace_secs)` writes the `session/cancel` JSON-RPC
**notification** (no id, per the ACP spec) and returns. The acknowledgement does
not come back as a response to that message: it arrives as `stopReason` on the
in-flight `session/prompt` response. The client sets `_cancelled` and
`_cancel_ts` so `_read_message` can enforce the grace window, then writes to
stdin and drains.

The turn's completion is observable through two pieces of state:

- `_last_stop_reason`, set from the prompt response's `stopReason` when the read
  loop dispatches a completion, and cleared at the start of each turn. It is also
  set to `STOP_REASON_END_TURN` on the synthetic completion the client emits for a
  stale turn (kiro-cli finished but never sent `result`), so a stale turn
  finalizes normally instead of surfacing as a timeout.
- `_turn_done`, an `asyncio.Event` set when the turn reaches any done boundary.

`wait_turn_done(timeout)` awaits that event and returns the stop reason, or raises
`asyncio.TimeoutError`. `has_active_turn()` returns False as soon as
`cancel_session()` has been called, even before the agent acknowledges, so a
caller that needs to force a kill regardless of cancel state must skip that check.

`STOP_REASON_CANCELLED` and `STOP_REASON_END_TURN` live in `acp/types.py`
alongside the other reasons (`refusal`, `stale_recover`, a tool-stall marker).

### Provider

```python
CancelOutcome = Literal["acked", "timeout", "no_turn", "error"]

async def cancel(self, *, wait_ack_timeout: float = 0.0) -> CancelOutcome
```

The default of `0.0` is fire-and-forget, which is what internal programmatic
callers (the task runner, the subagent manager, `llm_helpers`) want: they are not
presenting a stop affordance to a user and must not block on an ack. A positive
timeout sends the cancel and then waits for the ack, returning `"acked"` only for
a `cancelled` or `end_turn` reason and `"timeout"` otherwise.

The API is a single keyword float rather than a request dataclass on purpose:
the user-facing escalation policy (double-press means kill now, the budget)
belongs at `SessionManager.stop_turn()`, not in the provider. Adding provider-level
knobs later is the trigger to reconsider the shape.

### `SessionManager.stop_turn`

```python
StopOutcome = Literal["soft", "hard", "idle", "compacting"]

async def stop_turn(
    self, key, *, force=False, preserve_queue=False, on_soft=None, on_hard=None
) -> StopOutcome
```

The sequence:

0. If the session's own automatic `/compact` turn holds it and `force` is not
   set, return `"compacting"` before anything else: nothing is recorded, nothing
   is cleared, and the caller reports that nothing was stopped. Callers with side
   effects of their own probe `session_lifecycle.compaction_in_flight` before
   them and run them only after an outcome other than `"compacting"`.
   The declined press arms a second-press hatch for the person who pressed:
   the dashboard keeps it on the slot (`_stop_declined_at`), the channels in
   `session_lifecycle.decline_stop` / `consume_stop_declined`, keyed by
   session AND presser because a group route or `dm_scope = "unified"` puts
   several people on one session key and one person's decline must not arm
   another's first press as the force that resets the session under both. The
   marker store is swept of expired entries on every write and count-bounded
   (`STOP_DECLINED_MARKERS_MAX`, key halves bounded by
   `STOP_DECLINED_KEY_MAX_CHARS`); an eviction or refusal is counted and logged.
   `decline_stop` sends the refusal BEFORE it writes the marker, and writes one
   only when the send reports delivery EXPLICITLY -- `True`, nothing else: the
   hatch turns the next press into a hard reset, and the only thing that makes
   that press informed is the sentence it carries, so an undelivered refusal must
   arm nothing. `None` is the value a transport whose send swallows its own error
   returns when nothing landed, which is why an unknown result counts as not
   delivered; the out-of-band sends on that path (`_say`, `_reply`,
   `_update_ephemeral`, `post_message`) therefore report whether the message
   landed rather than returning nothing. A send failure also makes the retry more
   likely rather than less, because a person who saw no answer presses again
   within seconds. For the same reason `messaging.commands.stop_running_turn`
   owns the send through a required `deliver`, rather than returning the text for
   its caller to post afterwards; `deliver` hands back what landed, and a falsy
   handle arms nothing.
   Every marker a compaction's declines armed dies when that compaction ends
   (`_set_compacting` off clears the slot's `_stop_declined_at` through the
   compacting observer and the channel markers through `clear_stop_declined`,
   folding each marker's key onto the live one), so a second compaction that
   starts inside the window owes its own first refusal.
   A repeat by the same presser inside `STOP_DECLINED_ESCALATION_SECS` forces
   through `session_lifecycle.force_stop_keeping_others`: the queue is detached
   before the hard stop (the reset pops the session and its queue, and
   `preserve_queue` alone cannot save what the pop discards), the presser's own
   entries are dropped from the handles, and the other people's are handed to
   the successor the hard stop respawns, so the reset is theirs and the queue
   stays everyone's (the dashboard's escape from a decline hard-kills with
   `preserve_queue=True` for the same reason: on a channel-linked slot the
   session queue is the linked channel's; the slot's own queue is still
   discarded, as on any hard kill); when no successor starts, or the reset raised after its pop,
   they are parked (bounded per key by `PARKED_QUEUE_MAX`, across keys by
   `PARKED_QUEUE_TOTAL_MAX`, keys by `STOP_DECLINED_KEY_MAX_CHARS`, each entry's
   message id, text and kwargs by `PARKED_ENTRY_*_MAX_CHARS`; refusals and evictions counted
   and logged) rather than dropped, ahead of anything `stop_turn` parked during the
   stop, so they keep the order a successor that starts gets (the oldest is still the
   one a bound evicts), and the next session registered or claimed
   under the key adopts them (`adopt_parked_queue`, called from the allocation
   layer), so the hard stop's respawn or any later ordinary start delivers them.
   With `preserve_queue`, `stop_turn` parks whatever landed on the session after
   the caller's detach right before the reset pops it, so that window loses
   nothing either. `clear_queue(only=...)` unlinks its handles' files before
   the session guard, since a hard stop can pop the session between the detach
   and the clear. The failure arm's cotenant wait (`_await_cotenants`) polls the
   Stop counter too: a force Stop landing while a restart is held for sub-agents
   has already reset the parent, so the wait ends, the compaction settles
   `cancelled`, and the live sub-agents are neither cancelled nor recycled again.
1. Clear the queue, unless `preserve_queue=True` (the interrupt flow, which wants
   the next queued message to run).
2. If `force`, go straight to the hard kill.
3. Otherwise `provider.cancel(wait_ack_timeout=budget)`.
   - `"acked"`: set `session.prev_turn_cancelled = True`, await `on_soft`, return
     `"soft"`.
   - `"no_turn"`: return `"idle"`.
   - `"timeout"` or `"error"`: fall through and escalate.
4. Hard kill: push an abort frame to gatewayd for the session's runtime PIDs (with
   the session's stub token, so on a process other chats share gatewayd cancels
   only this session's calls), then
   `reset(key)`, then fire a background respawn, then await `on_hard`, and return
   `"hard"`.

**A turn the handle no longer tracks.** On a shared-runtime session the handle's
`is_turn_active` can read False while the engine still runs the prompt: a prior
`cancel()` sets `_cancelled`, and a synthetic terminal (the cancel-unacked
recovery, a tool stall, the turn ceiling, an abandoned consumer) sets `_turn_done`
and ends the prompt generator, whose `finally` clears the runtime's turn mark. The
engine itself was never told, or never answered. `cancel` therefore does not answer
`"no_turn"` from the handle flag alone. `AcpSessionProvider.cancel`, and
`AcpProvider.cancel` over a session-provider client, ask
`cancel_untracked_turn` (`acp/session_provider_untracked.py`), which reads
`native_turn_running()`: whether the engine still owes this session's prompt an
answer (`AcpRuntime.session_prompt_unanswered`). The runtime keeps a prompt's
routed request id until the engine's answer arrives, and the reader pops it before
it queues that answer, so the reading turns False at a real terminal whatever the
consumer is still doing, and stays True through every synthetic one. When the
engine owes an answer, the session's `session/cancel` goes out and the engine has
the Stop budget (`agent.soft_stop_budget_secs`) to answer: `"acked"` when it does,
so `stop_turn` settles a soft stop; `"timeout"` when it is still running, so
`stop_turn` escalates to the hard kill, which ends that session's own backend the
way `session_close` does. Otherwise `"no_turn"`. Without this a Stop on such a turn
was a no-op that only `session_close` could end (B063).

An `"acked"` cancel on a tracked turn is trusted as before: the engine answered it.
The owner decided that an acked cancel stays a soft stop, even while the engine
still owes an answer.

The hooks are awaited so a caller can settle its UI before the turn's own
async-generator handler observes the completion event. A hook that raises is logged
and swallowed: a UI-update failure must not abort a stop.

`prev_turn_cancelled` is set only on the soft path, because kiro-cli discards a
cancelled turn from its own conversation log, so the next prompt has to re-inject
the lost context (see [Context restore](#context-restore-after-a-soft-cancel)).

The abort push exists because in the pooled topology in-flight tool work runs in
backend processes that a local `reset()` does not reach. It is best-effort, and
deliberately loud when it has no target. The session layer asks the provider for
`runtime_abort_target()` and hands the opaque target it gets back to
`mcp_gateway.abort.schedule_abort_for` without opening it. When the provider names
no reachable runtime, the session layer logs a WARNING rather than failing
silently, because otherwise the push could stop firing and the escape-hatch
behavior would regress quietly. The initiation is SEL-audited at the point of
decision, since `schedule_abort_for` is fire-and-forget and the downstream
applied-audit only fires on success.

**Eager respawn is a UX optimization, not a correctness requirement.** After a hard
kill, the successor start (`_respawn_as`) runs as a tracked background task (a
strong reference is kept, because the event loop holds only a weak one and the task
could otherwise be garbage-collected mid-respawn). It calls the ordinary
`get_or_create(key)` with the stopped session's own identity
(`allocation_identity`, as the reset successor does), so the chat keeps running on
the agent it is set to, the warm pool and the persisted session-resume mapping are
honored with no new fast path, and it re-arms the successor's first-turn
observation, so a failed native resume replays the history. It then releases the
per-session semaphore that `get_or_create` acquires on every return path, so the
next real user message can run. On failure it logs at debug and does nothing more:
the next user message calls `get_or_create` again, so a transient pool exhaustion
recovers on its own and a deeper problem surfaces on that message exactly as it
would have anyway.

### Handler response to a cancelled turn

`stop_reason` is now load-bearing at the surfaces, and a cancelled turn is
deliberately **not** treated as a failure:

- `record_success` is skipped, and the per-interaction telemetry event is not
  emitted.
- Memory consolidation is skipped for that turn.
- The empty-response retry is suppressed. A cancelled turn legitimately produced no
  visible output, and blind-retrying it would re-run work the user just stopped.
- The refusal-recovery continuation is suppressed
  (`dashboard/state.should_queue_refusal_recovery` gates on it), because a user stop
  is not a policy block and must not trigger an automatic retry.

## Surfaces

### Dashboard

`POST /api/chat/slots/{slot}/stop` (`dashboard/chat_api/turn_stop.py`), with an optional
`?force=true`.

**First press** sets `slot._stop_state = "soft_pending"`, inserts a `stop_event`
transcript message, and
calls `stop_turn(..., force=False, preserve_queue=True, on_soft=, on_hard=)`. The
queue is deliberately preserved here: a stop should cancel the running turn and
leave queued messages for the user to process or dismiss individually. If the
provider reports `"idle"`, the orphaned card is resolved immediately. When that
`"idle"` lands on a slot that still reads `running` — the turn reached its done
boundary at the provider but the slot has not seen the terminal event settle it —
the reply carries `info: "no active turn"` so it does not read as "stopped a
running turn". Three cases answer `{"ok": true}` instead, because the press ends a
turn whose runner holds the slot with no provider turn (session.md): a runner still
preparing its turn (`turn_stop._cancel_preparing_runner`), a dashboard send still
waiting in Shared Crew fair admission before its runner starts
(`admission_entry.cancel_waiting_send`), and a runner that reached the provider and
outlives its provider turn. For that last one the press waits the soft-stop budget
(`agent.soft_stop_budget_secs`) for the runner to end, then cancels it
(`turn_stop._end_runner_past_its_provider_turn`), so a stuck runner does not leave
the slot `running` press after press.
A genuine in-flight turn whose cooperative cancel does not confirm answers
`stop_turn` with a non-acked outcome instead, which escalates to the hard kill on
its own (step 2 above). A turn the handle no longer tracks answers `"timeout"` or
`"acked"` from `cancel` too (above), so by the time `"idle"` reaches this handler
the engine owes the session no answer — the handler names the state rather than
forcing a reset. When the escalation runs, the press's `on_hard` settles the stop
card to its real hard-stop state, so the transcript records the stop that
happened rather than a `"soft"` card for a Stop that changed nothing (B063).

**One signal for "a turn is running."** `session_status` and `session_read_message`
both read `running` from the slot's execution state, so they agree with each other.
The Stop path and the steer path read `native_turn_running()`: when the handle says
no prompt but the engine still owes one an answer, the steer log says the turn runs
untracked instead of "no prompt in flight", and the steer still queues — a Stop is
what ends that turn, after which the queued message runs.
That settle, and the `"compacting"` undo, apply only while `_stop_generation`
still equals the value this press claimed. A turn end can reset the posture
during the `stop_turn` await and a later press can claim a new generation or
escalate this card (`_stop_escalated_card_id`);
the older press's outcome then leaves that press's card and `soft_pending`
alone, so its next press still escalates. `/interrupt` follows the same rule
with its `claim_generation`.

**Second press escalates on ANY second press**, not only when the client computed
`force=true`. The client derives `force` from the WS-echoed `stop_state`, which can
lag on a slow connection; the backend's own `_stop_state` is the authoritative
"already soft_pending" signal, so a second press always means kill it. Escalation
sets `_stop_state = "killing"`, clears the queue **and** the unconsumed steers (a
hard kill means discard everything, and the end-of-turn requeue would otherwise
resurrect them), records `_stop_escalated_card_id`, and calls
`stop_turn(force=True)`.

Both paths first call `_unblock_pending_waits`, because a chat runner suspended on a
tool approval or a pending question card would otherwise never observe the stop.

**Repeat presses are idempotent.** A press while `_stop_state` is not `idle`, or
while the slot is not running, logs and returns `{"ok": true, "info": ...}` with a
`noop` SEL outcome.

#### The transcript card and its precedence rules

The `stop_event` entry is a `system` message whose structured payload is
JSON-encoded into **both** `cls` (so `parse_cls_meta` populates `meta` on the wire,
which is what the frontend routes on) and `content` (for consumers that read only
content). The payload carries `kind`, `id`, `state`
(`stopping` / `stopped` / `stop_failed_reset` / `force_stopped`), `outcome`, `ts_start` and `ts_end`.
`_resolve_stop_event` rewrites it **in place** by id and re-broadcasts, so
`StopEventCard` transitions from its pulsing "Stopping" state to a settled one.

Two race rules are load-bearing, and both exist because a turn tearing down
concurrently drives `_stop_state` back to `idle`:

- **The resolver's guard keys on `_stop_event_id`, never on `_stop_state`.** The card
  id is already the idempotency token: `_resolve_stop_event` no-ops on `None` and
  clears the id once it has settled the card. Gating on the state instead meant that
  when teardown won the race, the hard callback bailed, the resolver never ran, and
  the card pulsed at "stopping" for the rest of the session.
- **Precedence has its own non-racy marker.** A cooperative ack arriving after the
  user escalated must not relabel a hard kill as a clean stop, and `_stop_state`
  cannot carry that fact because teardown resets it to `idle` from `killing` just as
  readily as from `soft_pending`. So the escalation path sets
  `slot._stop_escalated_card_id`, which teardown never touches, and only the **soft**
  callback defers on it. `hard` is terminal and nothing outranks it, and
  `_resolve_stop_event` reads the same marker to settle an escalated hard kill as
  `force_stopped` rather than `stop_failed_reset`. The marker holds
  an **id** rather than a boolean, because a bare flag left set would make the NEXT
  card's cooperative ack defer to a hard callback that never fires, stranding that
  card at "stopping".

Each callback is also bound to the specific `card_id` it was created for, not to
whatever card happens to be in flight when it fires. `stop_turn` awaits these
callbacks, so one can still be pending when teardown resets the posture, a new turn
starts, and a second stop opens a NEW card; reading `slot._stop_event_id` at call
time would settle that newer card with the older outcome and clear its posture, so
the newer stop's own callback would find nothing left to settle. A `card_id` of
`None` is valid (a stop that escalated before any card existed): such a callback
still releases the posture, it just has no card to label.

#### The frontend Stop button

`_stop_state` is serialized to the slot as `stop_state`, and `_stopping` is a
property over it (`!= "idle"`) so existing callers keep working. The button has
three shapes:

- **`soft_pending`:** a clickable force-kill affordance.
  `utils/stopDebounce.decideStopAction` ignores a second press that lands within
  `FORCE_KILL_ARMING_MS` (400ms) of the soft press, so a frantic double-tap cannot
  immediately hard-kill. Nothing is lost by waiting: the backend auto-escalates on
  its own once the budget elapses. The arming timestamp is tracked **per slot**, so
  the window is measured against that slot's own soft press.
- **`killing`:** disabled with a spinner, because the kill is in flight.
- **`killing` past `useStopEscapeHatch`'s `KILLING_ESCAPE_MS` (15s):** re-enabled as
  a "Force reset" affordance with a "taking longer than expected" hint. The hard kill
  itself has stalled, so the press must re-dispatch `force: true`;
  `isEscalationState()` returns true for `killing` as well as `soft_pending` for
  exactly this reason, since a plain soft cancel would be ignored as redundant by the
  backend and the button would be a no-op.

`StopEventCard` renders each payload state with `lucide-react` icons and the
danger design tokens, and the pulsing state uses a Framer Motion opacity loop rather
than new CSS keyframes.

### Slack and other channels

`!stop` posts an **ephemeral** Block Kit message with a `Kill Now` button
(`slack/blocks.build_stopping_blocks`), then calls `stop_turn` with `on_soft` and
`on_hard` callbacks that post a thread reply on resolution: a soft "Execution
stopped." or a hard "Execution stopped, session reset." If `stop_turn` returns
`"idle"` neither callback fires, so the caller explicitly dismisses the stale
"Stopping" ephemeral. While the session is still held, most often by a turn still
building its prompt that the recorded Stop ends, the reply is "⏹ Execution
stopped."; once the session is released it is "Nothing running." The Stop button
and the inline Stop button answer the same way.

The resolution reply is a normal thread message, not ephemeral, so the audit trail
is visible to other thread participants and to the context builder.

**The `Kill Now` button re-checks the allowlist.** `_handle_stop_kill_now` calls
`is_allowed_user()` even though `dispatch()` already enforces it, and audits a
denial. Slack's ephemeral scoping is a UI-level nicety, not a security boundary: an
attacker can craft a raw HTTP POST carrying `action_id: "stop_kill_now"`. On the
hard path it replaces the ephemeral in place via `response_url`
(`replace_original: true`) with `build_stop_failed_blocks()`, and posts the thread
reply against the ephemeral's own `thread_ts` (falling back to its message ts)
rather than the session key, because for a linked dashboard session those differ and
the session key is not a valid Slack thread.

## Sub-agents of the stopped session

A Stop names the parent's turn, and the parent's sub-agents are separate runs
with their own sessions. Each kind of Stop, and the end of the conversation,
treats them in its own way. Stop-all (`cancel_for_parent`) is the explicit "stop
the children too" action and is not covered here.

**A soft Stop leaves the children running.** The user stopped one turn, not the
work it delegated, so an acknowledged soft cancel in `stop_turn` or the
dashboard's `stop_slot_turn` cancels or pauses no child. A cancel that is not
acknowledged within the budget escalates to the hard kill, and the hard-Stop rule
below then applies. **After a person's Stop, a child's report waits for the chat's
next turn.** This is the settled rule for a regular dashboard chat and for a Bot
thread (`mate_thread_wakes.hold_after_stop`) alike: a child that finishes after the
Stop does not start a turn of its own while the hold lasts, because that turn would
carry on with the stopped work and could spawn the next wave, and the Stop would read
as undone. `slack/gateway_runtime/subagent_injection.py` queues a completion as a
`subagent_completion` entry whether the parent is idle or busy, and an idle parent
starts it through `_start_next_queued_turn`. A person's Stop that takes effect on the
stop route holds the tab (`dashboard/stop_report_hold.py`), and while it is held that
drain moves such entries aside, so none starts a turn. When the hold ends, how the held reports are
delivered, and what a conversation discard does with them are in
[`subagent.md`](../../system-specs/modules/subagent.md), *Dashboard Stop and subagent
UI*. The rule covers a person's press of a tab's Stop (the stop route). An app token's
Stop, `session_stop`, the Crew board's Stop, a code channel's Stop and a tab bound to
another session hold nothing,
and a parent with no dashboard tab (a Slack or other channel session) has no slot: its
completion goes straight into the parent's session through
`_inject_subagent_into_channel_parent`, which does not check for a Stop at all. Whether
those completions should wait for the person too is not decided.

**A hard Stop reaps the children that share the parent's process, with a
reason.** The hard kill's `reset` is a recycle that spares the parent's runs by
design, but the provider shutdown it ends with takes down every run that opened
its session on the parent's runtime (`session_sharing`, the default). Left alone,
each of those runs would fail as an unclaimed runtime death ("killed (provider
shutdown)") with an error tombstone and a failure report into the parent. So
`reset(stop_shared_children=True)` selects those runs
(`_select_shared_children`) and stops them first (`_stop_shared_children`):
each is stamped `_reap_reason = "user_stop"` with the origin "stopped by a hard
Stop of the parent", and the reset waits up to `_SHARED_CHILD_STOP_WAIT_SECS`
(2s) for every reap to start. A started reap is what makes `_run` read the
shutdown's runtime death as the echo of this stop. A run on a dedicated process
survives the recycle and is left running, as on a soft Stop. The compaction
restart's wait for co-tenants uses the same selection.

**The end of the conversation refuses children that were claimed but not
started.** Conversation teardown cancels the parent's queued and running
children, and a report from any of them that has not yet passed the delivery
gate is dropped (`_teardown_cancelled_ids`). A report already past the gate can
still deliver, as the residual note in `cancellation.py` records.
Two kinds of child are deliberately left uncancelled. A child parked on a spawn
approval keeps the person's decision: if they approve it later, it runs and its
report is dropped. A child whose row a claimer has admitted but not yet started
is left to that claimer, because the row may carry a decision the person made (a
spawn approval is the visible case), which a teardown has no standing to revoke.
The claimer ends it instead of starting it: the pump in
`subagent_manager/admission/pump.py` reads the teardown mark (`_parent_ended`)
before the start write and again after it, and a marked row is cancelled
(`_cancel_torn_down_claim`) rather than started, so no run executes against a
conversation that has ended.

**A child parked on a spawn approval does not hold the parent's user messages.**
`subagents_hold_user_messages` skips it, as it skips a stalled child. The rule
and its reason live in the sub-agent spec
([`subagent.md`](../../system-specs/modules/subagent.md), the `_STALL_IDLE_SECS`
row).

## Context restore after a soft cancel

kiro-cli does not persist a cancelled turn to its ACP conversation log, so after a
soft cancel the model has no memory of what the user asked or what it had started
saying. Two mechanisms cover that, both reading the persisted transcript rather than
the backend's state.

**`context.build_cancelled_turn_preamble`** scans backwards for a `stop_event`
marker, takes the user message that opened the turn plus any assistant text in
between, caps each at 2000 characters, and renders the block below. With Runtime Fabric on
the cap keeps the end of that text
([session](../../system-specs/modules/session.md#interrupted-turn-context-restore)). Its row read,
`context_assembly/cancelled_turn_rows.py`, keeps at least the newest 20 rows, and
further back (at most `CANCELLED_TURN_MAX_ROWS`, 1000) until they hold the stopped
turn's opener, so a turn whose tool calls wrote many rows still reaches its request.
When a wake opened the stopped turn (a `nudge` or `subagent` row), the read starts
at it and names no earlier request, which was already answered. A turn opener newer
than the newest marker opens the stopped turn when its own run (an `assistant` or
`tool` row) follows it, since a channel Stop writes no marker and the marker is then
an older Stop's; an opener with nothing after it, such as a report saved after the
Stop or a queued row, leaves the marker as this Stop's. A `user` row whose only
reply is a locally answered command's (`meta.localCommand`, which
`_append_command_reply` writes) is neither an opener nor a run, since the model
never saw it, and the command's rows are left out of the rows the restore reads. A
dashboard notice about the session (`meta.kind` in
`system_notice_kinds.SYSTEM_NOTICE_KINDS`: a compaction, a session reload or switch,
a memory change, a Task Runner notice) is no run either and is left out too, so a
`/compact`, a reload or a notice after the Stop still leaves the marker as this
Stop's. A locally answered reply that carries no `meta.localCommand` mark still
reads as a run. An `inject` row that does not continue a request (a cron delivery,
not a recovery or replay) is not read as an opener, and the read keeps to the newest
20 rows past it:

```
[PREVIOUS TURN WAS CANCELLED BY THE USER — context restore]
The following user request was interrupted mid-response. Do not emit any
standalone acknowledgment of the cancellation. Use this restored context
silently and respond only to the current user request, referencing the
interrupted work only when the current request depends on it.

Cancelled user request:
<user text>

Partial assistant response before cancel:
<assistant text>
[END PREVIOUS TURN]
```

It falls back to "the latest user entry" when no `stop_event` marker is present
(Slack writes no card), which is safe for two reasons: `prev_turn_cancelled` is a
one-shot flag consumed immediately before the preamble is built, and callers persist
the NEW user message to the conversation log only **after** the preamble is built,
so at that moment `recent()` holds only prior turns and the latest user entry is the
cancelled one. It is consumed one-shot on the first prompt after a cancel, so
subsequent prompts see only the normal ACP-held conversation.

The dashboard also hands it the prompt's history replay (`replay=`). A cold start
rebuilds the replay from the same transcript, and a Stop on a fresh chat's first turn
leaves the first-turn history debt armed, so that replay can already hold the stopped
request as a `User:` row. The restore then returns `""`: the request reaches the model
once, through the replay, and the stop note in the session context still says the turn
was stopped. A replay whose budget dropped the request row keeps the restore.

A mid-turn steer is a `user` row marked `meta.steer`: it was injected into the
running turn and did not open it. When the newest user row before the marker is a
steer, the request is the plain `user` row before it, and each steer the turn took
is carried in the partial assistant response, in order, as
`[Steered mid-turn] <text>`, outside the cap on the assistant text. A steer whose
`meta.steerState` is `requeued` is left out: the Stop teardown moved it to the
queue, where it runs as the next prompt, or the user dismissed it. The Resume
restore reads its partial output through the same rule
(`replay._partial_turn_output`). A `recovery` or `user_replay` inject (a Resume
press, a replay of the user's own words) continues the turn above it, so the walk
steps past it. When a nudge, a sub-agent completion or any other `inject` row sits
between them, or the window holds no opener, the steer stays the request, because
any of those may have opened the turn.

**`context._build_stop_event_notes`** separately injects up to
`_STOP_EVENT_CAP` (3) short system notes for recent **resolved** `stop_event`
entries, so the model can see that a previous turn was halted rather than completed.
The scan is bounded because a stop from hundreds of turns ago is not actionable
context.

`history_append.py` preserves the `cls` JSON for `role == "system"` messages (other roles
rely on role-derived cls defaults), and session restore preserves it on reload, so
card rendering and both context mechanisms survive a gateway restart.

## Concurrency

`stop_turn` does **not** take the per-session semaphore, so a first call still
awaiting `wait_turn_done(budget)` and a second `force=True` call can run
concurrently. That is acceptable: the first call's cancel has already been written,
`reset()` is idempotent, and once the second call's reset kills the process the
first call's ack-wait fails and converts to a coherent `"timeout"` outcome. The
callbacks de-duplicate through the card-id and escalation-marker rules above, so
whichever order they land in, the card settles once and settles correctly.

## Telemetry

Each stop surface emits a SEL tool invocation (`!stop`, `dashboard_stop`,
`stop_kill_now`) carrying the `StopOutcome` and metadata, including whether the
backend escalated. `stop_turn` additionally logs the outcome and elapsed time at
INFO for each branch (`soft-acked`, `idle`, `escalated-to-hard`, `hard-done`), which
is what makes the soft-success rate and the distribution of ack latency observable
without extra instrumentation. That is the evidence for tuning the default budget:
raise it if soft-success is low, lower it if acks land well under the current value.
