import { describe, expect, it } from 'vitest'

import reducer, { appendMessage, confirmOptimisticSend, selectContinuable, selectResumeInterrupted, selectTurnInterrupted } from '../store/chatSlice'
import { slotIsRemoteBound } from '../store/dashboardSlice'
import type { ChatMessage } from '../types'

/**
 * Two predicates, two jobs.
 *
 * `selectContinuable` decides whether the UI OFFERS Continue on an empty
 * composer — mirroring `_has_conversation` in
 * `src/kiro_crew/dashboard/chat_handlers.py`, which authorizes the press under
 * the slot lock. `selectTurnInterrupted` only decides what the button SAYS,
 * mirroring `_is_interrupted` (`chat_api/continue_turn.py`), which makes the same split to pick the
 * continuation body handed to the model.
 *
 * These tests pin both so the pairs cannot drift apart silently — a drift on the
 * first pair means the button appears where the server refuses it, and on the
 * second it means the button promises one thing while the agent is told another.
 */
const msg = (role: string, content = 'x', meta?: Record<string, unknown>): ChatMessage =>
  ({ role, content, cls: '', ...(meta ? { meta } : {}) }) as ChatMessage
/** A row carrying its own transcript ts — the identity the settle mark names. */
const at = (role: string, content: string, ts: string, meta?: Record<string, unknown>): ChatMessage =>
  ({ role, content, cls: '', ts, ...(meta ? { meta } : {}) }) as ChatMessage

const state = (over: Partial<{ messages: ChatMessage[]; slotRunning: boolean; slotStopping: boolean; pendingTurnSlot: string | null }> = {}, slots: Array<{ key: string; subagents_running?: boolean; executor?: 'local' | 'remote'; has_conversation?: boolean }> = []) =>
  ({
    chat: {
      messages: [],
      slotRunning: false,
      slotStopping: false,
      pendingTurnSlot: null,
      activeSlot: 'slot-1',
      ...over,
    },
    dashboard: { slots },
  }) as never

describe('selectContinuable', () => {
  it('allows retry of an interrupted legacy turn carrying old setup metadata', () => {
    const blocked = state({ messages: [msg('user'), msg('error', 'owner setup required', {
      code: 'memory_unavailable',
      recovery: { kind: 'initialize_member_memory', member: 'reviewer' },
    })] })
    expect(selectContinuable(blocked)).toBe(true)
    expect(selectTurnInterrupted(blocked)).toBe(true)
  })

  it.each([
    undefined,
    { code: 'memory_unavailable' },
    { code: 'memory_unavailable', recovery: { kind: 'initialize_member_memory', member: '' } },
    { code: 'other_error', recovery: { kind: 'initialize_member_memory', member: 'reviewer' } },
  ])('does not infer setup from error prose or malformed metadata: %j', meta => {
    expect(selectContinuable(state({ messages: [msg('user'), msg('error',
      'memory_unavailable: Create private memory', meta,
    )] }))).toBe(true)
  })

  it.each(['user', 'assistant'])('ignores a prior setup refusal after a later %s turn', role => {
    expect(selectContinuable(state({ messages: [
      msg('user'),
      msg('error', 'owner setup required', {
        code: 'memory_unavailable',
        recovery: { kind: 'initialize_member_memory', member: 'reviewer' },
      }),
      msg(role, 'the next turn'),
    ] }))).toBe(true)
  })

  it('is false for a brand-new chat with no messages', () => {
    // The composer's send button must stay disabled exactly as it is today —
    // there is no conversation to hand back.
    expect(selectContinuable(state())).toBe(false)
  })

  it('is true when the last conversational row is the user (nothing came back)', () => {
    // The gateway-restart-during-an-update shape: the turn's task died with the
    // process and nothing was ever appended.
    expect(selectContinuable(state({ messages: [msg('user', 'do the thing')] }))).toBe(true)
  })

  it('is true for the first turn of a chat when it produced nothing', () => {
    // A first turn that dies still deserves recovery; only a ZERO-message
    // session is excluded.
    expect(selectContinuable(state({ messages: [msg('user', 'first ever prompt')] }))).toBe(true)
  })

  it('is true after a clean completion, so the button doubles as "keep going"', () => {
    // This is the case a force-quit lands in: os._exit runs no cleanup, so no
    // error row is ever written and a KILLED turn is shape-identical to this
    // one. Refusing here is what left the user with no way back.
    expect(selectContinuable(state({
      messages: [msg('user'), msg('assistant', 'all done')],
    }))).toBe(true)
  })

  it('is true when an error row follows the assistant (streamed partway, then died)', () => {
    expect(selectContinuable(state({
      messages: [msg('user'), msg('assistant', 'starting…'), msg('error', '⟳ Connection lost — please retry.')],
    }))).toBe(true)
  })

  it("reads a harness advisory as the turn's answer, and a mode report not", () => {
    // Mirrors `test_a_turn_an_advisory_answered_does_not_read_as_interrupted`.
    const advisory = msg('notice', '⚠️ Stop says: the test suite is still failing', { kind: 'harness_advisory' })
    expect(selectTurnInterrupted(state({ messages: [msg('user'), advisory] }))).toBe(false)
    expect(selectTurnInterrupted(state({ messages: [msg('user'), advisory, msg('error', 'boom')] }))).toBe(true)
    // A held advisory the runner's teardown lands after the error row.
    expect(selectTurnInterrupted(state({ messages: [msg('user'), msg('error', 'boom'), advisory] }))).toBe(true)
    expect(selectTurnInterrupted(state({ messages: [msg('user'), msg('notice', 'ℹ️ This session switched to Plan mode.')] }))).toBe(true)
  })

  it('is true when tool rows ran but no assistant text landed', () => {
    expect(selectContinuable(state({
      messages: [msg('user'), msg('tool_call', 'grep'), msg('tool_result', 'hit')],
    }))).toBe(true)
  })

  it('is false when the transcript holds only a compaction notice', () => {
    // Scaffolding, not conversation: nothing for a continuation to reason from.
    // Mirrors `_has_conversation`, which skips the same row.
    expect(selectContinuable(state({
      messages: [msg('assistant', 'Auto-compacted at 80%.', { kind: 'compaction' })],
    }))).toBe(false)
  })

  it('is false when the transcript holds only a session-reload notice', () => {
    // Same class of assistant-role system notice as compaction (isSystemNoticeKind).
    expect(selectContinuable(state({
      messages: [msg('assistant', 'Session reloaded: …', { kind: 'session_reload' })],
    }))).toBe(false)
  })

  it('is false when the transcript holds only non-conversational rows', () => {
    expect(selectContinuable(state({
      messages: [msg('tool_call', 'grep'), msg('tool_result', 'hit')],
    }))).toBe(false)
  })

  it.each([true, false])('takes the server guard when the loaded rows hold no floor: %s', has => {
    // A long turn's tool rows fill all the rows a fresh open loads; the server's
    // guard (`_has_conversation`) read rows this tab has not.
    const rows = [...Array.from({ length: 99 }, () => msg('tool', 'read page')), msg('error', 'restarted')]
    expect(selectContinuable(state({ messages: rows }, [{ key: 'slot-1', has_conversation: has }]))).toBe(has)
  })

  it('is false when a user row exists but carries no content', () => {
    expect(selectContinuable(state({ messages: [msg('user', '')] }))).toBe(false)
  })

  it('is false while a turn is running', () => {
    expect(selectContinuable(state({ messages: [msg('user')], slotRunning: true }))).toBe(false)
  })

  it('is false while a stop is in flight', () => {
    expect(selectContinuable(state({ messages: [msg('user')], slotStopping: true }))).toBe(false)
  })

  it('is false while an optimistic local turn is pending', () => {
    expect(selectContinuable(state({ messages: [msg('user')], pendingTurnSlot: 'slot-1' }))).toBe(false)
  })

  it('is false while a subagent is still running on the slot', () => {
    expect(selectContinuable(state({ messages: [msg('user')] }, [{ key: 'slot-1', subagents_running: true }]))).toBe(false)
  })

  it('is unaffected by a subagent running on another slot', () => {
    expect(selectContinuable(state({ messages: [msg('user')] }, [{ key: 'other', subagents_running: true }]))).toBe(true)
  })

  it('is false on a crew-bound slot — the server refuses Continue there', () => {
    // `relay_archive_refusal` answers 409 `relay_archive_read_only` for
    // `executor == "remote"`, so an offer here is a button that cannot work.
    expect(selectContinuable(state({ messages: [msg('user')] }, [{ key: 'slot-1', executor: 'remote' }]))).toBe(false)
  })

  it('is false on a read-only cron run transcript — the server refuses Continue there too', () => {
    expect(selectContinuable(state({ messages: [msg('user')] }, [{ key: 'slot-1', executor: 'local', cron_run_read_only: true }]))).toBe(false)
  })

  it('is false on a crew-bound slot whose relayed turn died mid-stream', () => {
    // An archive whose last relayed turn died ends on this trailing `error`
    // row, so without the guard the composer would offer a guaranteed-409
    // Resume. `selectTurnInterrupted` still reads it as
    // interrupted — that half is true and unchanged; only availability moves.
    const bound = state({ messages: [
      msg('user', 'what shall we do?'),
      msg('assistant', 'I’ll check whether the retrospective is still active'),
      msg('error', 'The crew running this session stopped responding.'),
    ] }, [{ key: 'slot-1', executor: 'remote' }])
    expect(selectTurnInterrupted(bound)).toBe(true)
    expect(selectContinuable(bound)).toBe(false)
  })

  it('a quiet end (nothing_to_do tool row) is a finished turn, not an interruption', () => {
    // Mirrors `is_quiet_end_row` / `test_not_interrupted_after_a_quiet_end`:
    // [user, tool, tool] is the crash tail too, so only the row's persisted
    // trusted identity may close the turn.
    const quietMeta = { tool_call_id: 'b', tool_name: 'nothing_to_do', mcp_server: 'kirocrew-core', ends_turn: true }
    const quiet = state({ messages: [
      msg('user', 'patrol'),
      msg('tool', '🔧 gh pr view', { tool_call_id: 'a' }),
      msg('tool', '🔧 @kirocrew-core/nothing_to_do', quietMeta),
    ] })
    expect(selectTurnInterrupted(quiet)).toBe(false)
    // Same identity, no `ends_turn`: the applier refused (a person opened the
    // turn), so the turn is unanswered.
    const refused = state({ messages: [
      msg('user', 'patrol'),
      msg('tool', '🔧 @kirocrew-core/nothing_to_do', { tool_call_id: 'b', tool_name: 'nothing_to_do', mcp_server: 'kirocrew-core' }),
    ] })
    expect(selectTurnInterrupted(refused)).toBe(true)
    // A tool row AFTER the quiet end: the model kept working past it, so the
    // quiet-end row no longer closes the turn.
    const laterWork = state({ messages: [
      msg('user', 'patrol'),
      msg('tool', '🔧 @kirocrew-core/nothing_to_do', quietMeta),
      msg('tool', '🔧 gh pr view', { tool_call_id: 'c' }),
    ] })
    expect(selectTurnInterrupted(laterWork)).toBe(true)
    // The same shape, but the turn settled: the clean settle path stamped
    // `meta.quiet_end_settled` on the quiet-end row with the ts of this turn's
    // newest tool row, so the turn is over.
    const settled = state({ messages: [
      msg('user', 'patrol'),
      msg('tool', '🔧 @kirocrew-core/nothing_to_do', { ...quietMeta, quiet_end_settled: true, quiet_end_settled_ts: 't3' }),
      at('tool', '🔧 gh pr view', 't3', { tool_call_id: 'c' }),
    ] })
    expect(selectTurnInterrupted(settled)).toBe(false)
    // Turn N settled naming its newest tool row (ts t3); turn N+1 reuses the
    // queued user row, runs its own tool and is cut off. Its tool row reuses
    // the provider's call id "c" (DeepSeek numbers calls ``call_0`` again per
    // turn), so only the row's own ts tells them apart: the newest tool row is
    // t4, not t3, the mark cannot settle it, and Resume stays offered.
    const settledThenLaterCutOff = state({ messages: [
      msg('user', 'patrol'),
      msg('user', 'queued'),
      msg('tool', '🔧 @kirocrew-core/nothing_to_do', { ...quietMeta, quiet_end_settled: true, quiet_end_settled_ts: 't3' }),
      at('tool', '🔧 gh pr view', 't3', { tool_call_id: 'c' }),
      at('tool', '🔧 edit', 't4', { tool_call_id: 'c' }),
    ] })
    expect(selectTurnInterrupted(settledThenLaterCutOff)).toBe(true)
    // A settled row whose named tool row was dropped by a lazy tail restore has
    // no identity to compare: the mark stays inert and the turn reads as
    // interrupted rather than a reused call id closing it.
    const settledWithNoNamedRow = state({ messages: [
      msg('user', 'patrol'),
      msg('tool', '🔧 @kirocrew-core/nothing_to_do', { ...quietMeta, quiet_end_settled: true, quiet_end_settled_ts: 't9' }),
      at('tool', '🔧 edit', 't4', { tool_call_id: 'c' }),
    ] })
    expect(selectTurnInterrupted(settledWithNoNamedRow)).toBe(true)
    // Closing the chat during the later tool work stamps `meta.turn_end` on the
    // newest row (`_mark_turn_end`), but never `quiet_end_settled`: the close
    // cut the turn off, so Resume stays offered.
    const cutOffByClose = state({ messages: [
      msg('user', 'patrol'),
      msg('tool', '🔧 @kirocrew-core/nothing_to_do', quietMeta),
      msg('tool', '🔧 gh pr view', { tool_call_id: 'c', turn_end: true }),
    ] })
    expect(selectTurnInterrupted(cutOffByClose)).toBe(true)
    // A failed turn carries the mark on its error row too; an error is not a
    // settled end, so Resume stays offered.
    const failed = state({ messages: [
      msg('user', 'patrol'),
      msg('assistant', 'starting…'),
      msg('error', 'The model failed to generate a response', { turn_end: true }),
    ] })
    expect(selectTurnInterrupted(failed)).toBe(true)
    // A failed turn with file changes: the flush appends a content-less
    // assistant row after the error and `_mark_turn_end` stamps that newest
    // row. The mark must not hide the error row below it.
    const failedWithFileChangeRow = state({ messages: [
      msg('user', 'edit the file'),
      msg('assistant', 'starting…'),
      msg('error', 'The model failed to generate a response'),
      msg('assistant', '', { turn_end: true, file_changes: [] }),
    ] })
    expect(selectTurnInterrupted(failedWithFileChangeRow)).toBe(true)
    // Quiet end, later tool work, then the turn fails before any reply text:
    // the flush appends a content-less assistant row after the error and the
    // runner stamps it. The error must still decide the turn.
    const failedAfterQuietEndWork = state({ messages: [
      msg('user', 'patrol'),
      msg('tool', '🔧 @kirocrew-core/nothing_to_do', { ...quietMeta, quiet_end_settled: true, quiet_end_settled_ts: 't3' }),
      at('tool', '🔧 edit', 't3', { tool_call_id: 'c' }),
      msg('error', 'The model failed to generate a response'),
      msg('assistant', '', { turn_end: true, file_changes: [] }),
    ] })
    expect(selectTurnInterrupted(failedAfterQuietEndWork)).toBe(true)
    // A settled heartbeat's mark on its quiet-end row is behind a tool row, so
    // it cannot settle the next heartbeat that ran a tool and failed.
    const failedAfterSettledHeartbeat = state({ messages: [
      msg('user', 'patrol'),
      msg('tool', '🔧 @kirocrew-core/nothing_to_do', { ...quietMeta, quiet_end_settled: true, quiet_end_settled_ts: 't3' }),
      at('tool', '🔧 edit', 't3', { tool_call_id: 'c' }),
      msg('error', 'The model failed to generate a response', { turn_end: true }),
    ] })
    expect(selectTurnInterrupted(failedAfterSettledHeartbeat)).toBe(true)
    // A settled previous turn, then a sub-agent completion opens the next turn
    // and that turn fails: the older quiet-end mark must not settle it.
    const failedAfterSubagent = state({ messages: [
      msg('user', 'first'),
      msg('tool', '🔧 @kirocrew-core/nothing_to_do', { ...quietMeta, quiet_end_settled: true, quiet_end_settled_ts: 't3' }),
      at('tool', '🔧 gh pr view', 't3', { tool_call_id: 'c' }),
      msg('subagent', 'sub-agent finished'),
      msg('error', 'The model failed to generate a response', { turn_end: true }),
    ] })
    expect(selectTurnInterrupted(failedAfterSubagent)).toBe(true)
    const titleOnly = state({ messages: [
      msg('user', 'patrol'),
      msg('tool', '🔧 echo nothing_to_do', { tool_call_id: 'a' }),
    ] })
    expect(selectTurnInterrupted(titleOnly)).toBe(true)
    const foreign = state({ messages: [
      msg('user', 'patrol'),
      msg('tool', '🔧 nothing_to_do', { tool_call_id: 'a', tool_name: 'nothing_to_do', mcp_server: 'other-mcp', ends_turn: true }),
    ] })
    expect(selectTurnInterrupted(foreign)).toBe(true)
  })

  it('a quiet end on a backend that names no tool (KAS) is still a finished turn', () => {
    // KAS states the server and no tool name, so the applied row carries
    // `mcp_server` + `ends_turn` and nothing else. This is the persisted shape
    // that offered Resume after every patrol quiet end.
    const kasMeta = { tool_call_id: 'b', mcp_server: 'kirocrew-core', done: true, ends_turn: true }
    const kas = state({ messages: [
      msg('nudge', '[auto-nudge cycle 25] patrol'),
      msg('tool', '🔧 @kirocrew-work/work_ledger_read', { tool_call_id: 'a', mcp_server: 'kirocrew-work' }),
      msg('tool', '🔧 @kirocrew-core/nothing_to_do', kasMeta),
    ] })
    expect(selectTurnInterrupted(kas)).toBe(false)
    // A real interruption on the same backend still offers Resume: the turn
    // died after an ordinary tool, or the quiet end was refused (no stamp).
    const died = state({ messages: [
      msg('nudge', '[auto-nudge cycle 25] patrol'),
      msg('tool', '🔧 @kirocrew-work/work_ledger_read', { tool_call_id: 'a', mcp_server: 'kirocrew-work' }),
    ] })
    expect(selectTurnInterrupted(died)).toBe(true)
    const refused = state({ messages: [
      msg('user', 'patrol'),
      msg('tool', '🔧 @kirocrew-core/nothing_to_do', { tool_call_id: 'b', mcp_server: 'kirocrew-core', done: true }),
    ] })
    expect(selectTurnInterrupted(refused)).toBe(true)
    // A present identity half that names another tool never closes the turn.
    const wrongTool = state({ messages: [
      msg('user', 'patrol'),
      msg('tool', '🔧 Run Command', { tool_call_id: 'b', tool_name: 'execute_bash', mcp_server: 'kirocrew-core', ends_turn: true }),
    ] })
    expect(selectTurnInterrupted(wrongTool)).toBe(true)
  })

  it('still offers Continue on a local slot while another slot is crew-bound', () => {
    expect(selectContinuable(state({ messages: [msg('user')] }, [
      { key: 'other', executor: 'remote' },
      { key: 'slot-1', executor: 'local' },
    ]))).toBe(true)
  })

  it('is true even when restored queue items are present — they are never auto-drained', () => {
    // A restored queue entry (meta.restored===true, from disk on restart) is
    // never auto-drained, so there is no double-fire risk. The scan skips past
    // restored queued rows to find the real conversation content.
    expect(selectContinuable(state({
      messages: [msg('user'), msg('queued', 'next one', { restored: true })],
    }))).toBe(true)
  })

  it('is false when an interrupted slot has a live queued entry', () => {
    // A live entry (no restored flag) may drain once its hold clears; Resume
    // here would race that drain. Backend case 1b: refuses with 409.
    expect(selectContinuable(state({
      messages: [msg('user'), msg('error', '\u27F3 This turn was interrupted.', { kind: 'gateway_restart_interruption' }), msg('queued', 'live entry')],
    }))).toBe(false)
  })

  it('is false when a finished turn has a queued follow-up — the runner will drain it', () => {
    // A settled conversation (user + assistant) with a queue: not interrupted,
    // so the runner is about to drain the queue and Continue would double-fire.
    // The selectTurnInterrupted(state) inner call returns false, so the early
    // return fires and selectContinuable returns false.
    expect(selectContinuable(state({
      messages: [msg('user'), msg('assistant', 'done'), msg('queued', 'next one')],
    }))).toBe(false)
  })

  it('is false when a parked synthetic recovery entry is at the queue head', () => {
    // After the first Resume press, continue_slot_turn inserts a recovery entry
    // (kind='synthetic_recovery', no restored flag) at queue position 0. The
    // recovery entry has no meta.restored, so selectContinuable returns false:
    // the restored gate does not fire and the fallback return false runs.
    // This matches backend case 1b: the recovery has no RESTORED_QUEUE_KEY.
    expect(selectContinuable(state({
      messages: [
        msg('user', 'do the thing'),
        msg('error', '\u27F3 This turn was interrupted when the app restarted.', { kind: 'gateway_restart_interruption' }),
        msg('queued', '[Continue \u2014 requested by the user]', { kind: 'synthetic_recovery' }),
      ],
    }))).toBe(false)
  })

  it('reads past an injected recovery row to the real floor beneath it', () => {
    expect(selectContinuable(state({
      messages: [msg('user'), msg('inject', '[Continue — requested by the user]\nresume')],
    }))).toBe(true)
  })

  it("is true when a heartbeat prompt is the chat's only request and its turn failed", () => {
    expect(selectContinuable(state({
      messages: [msg('inject', '💓 Heartbeat\n\nreport', { injectKind: 'heartbeat' }), msg('error', 'session start timed out')],
    }))).toBe(true)
  })

  it.each(['webhook', 'cron', 'resource'])("is true when a %s message is the chat's only request and its turn was cut", (injectKind) => {
    expect(selectContinuable(state({
      messages: [
        msg('inject', 'report the build', { injectKind }),
        msg('error', 'cut', { kind: 'gateway_restart_interruption' }),
      ],
    }))).toBe(true)
  })

  it.each(['recovery', 'user_replay'])('is false when only a %s inject row is present', (injectKind) => {
    expect(selectContinuable(state({
      messages: [msg('inject', 'resume', { injectKind })],
    }))).toBe(false)
  })
})

describe('selectTurnInterrupted', () => {
  it('is false for a brand-new chat with no messages', () => {
    expect(selectTurnInterrupted(state())).toBe(false)
  })

  it('is true when the last conversational row is the user (nothing came back)', () => {
    expect(selectTurnInterrupted(state({ messages: [msg('user', 'do the thing')] }))).toBe(true)
  })

  it('is true when an error row follows the assistant', () => {
    // Without the trailing error this transcript is shape-identical to a clean
    // completion, so the error row is the only signal that separates them.
    expect(selectTurnInterrupted(state({
      messages: [msg('user'), msg('assistant', 'starting…'), msg('error', 'boom')],
    }))).toBe(true)
  })

  it('is FALSE after a clean completion, even though Continue is still offered', () => {
    // The distinction the two selectors exist for: the button is available, but
    // it must not claim an interruption the transcript does not show.
    const s = state({ messages: [msg('user'), msg('assistant', 'all done')] })
    expect(selectContinuable(s)).toBe(true)
    expect(selectTurnInterrupted(s)).toBe(false)
  })

  it("reads past a decision card's news to how the turn itself ended", () => {
    const news = msg('error', 'its card is not back yet', { notice: 'decision_card_save_failed' })
    expect(selectTurnInterrupted(state({ messages: [msg('user'), msg('assistant', 'done'), news] }))).toBe(false)
    expect(selectTurnInterrupted(state({ messages: [msg('user'), msg('error', 'boom'), news] }))).toBe(true)
    expect(selectTurnInterrupted(state({ messages: [msg('user'), msg('assistant', 'x'), msg('error', 'boom'), news] }))).toBe(true)
  })

  it('is false after a force-quit that left no error row', () => {
    // Honest, and the reason `selectContinuable` cannot key on this: the turn
    // WAS killed mid-flight, but nothing recorded it, so the copy stays neutral
    // rather than guessing.
    expect(selectTurnInterrupted(state({
      messages: [msg('user'), msg('assistant', 'starting…'), msg('tool_call', 'grep')],
    }))).toBe(false)
  })

  it('diverges from selectContinuable on a superseded error row', () => {
    // The ErrorCard contract: its Continue button is wired to `interrupted`, not
    // `continuable`, because `i === lastErrorIdx` only means "newest error row" —
    // never "the transcript ends badly". Here the newest error is mid-transcript
    // and a later turn completed, so the composer stays continuable while the
    // stale failure card must NOT offer to resume a request it does not describe.
    const s = state({
      messages: [msg('user', 'a'), msg('error', 'boom'), msg('user', 'b'), msg('assistant', 'done')],
    })
    expect(selectContinuable(s)).toBe(true)
    expect(selectTurnInterrupted(s)).toBe(false)
  })

  it('is true while a turn runs, so it cannot gate the ErrorCard alone', () => {
    // Why the ErrorCard needs `continuable && interrupted`, not `interrupted`
    // alone: this predicate carries NONE of the busy checks. Gating the card on
    // it by itself renders a live Continue that handleContinue early-returns on —
    // a dead control. Both halves are load-bearing and neither is sufficient.
    const s = state({ messages: [msg('user', 'a'), msg('error', 'boom')], slotRunning: true })
    expect(selectTurnInterrupted(s)).toBe(true)
    expect(selectContinuable(s)).toBe(false)
  })

  it.each(['restored', 'withdrawable'])('is true with a %s message queued behind an interrupted turn', (flag) => {
    // A restored queue entry, or a sign-in put-back, on an interrupted slot:
    // both selectors return true and Resume is offered.
    const s = state({ messages: [msg('user', 'a'), msg('error', 'boom'), msg('queued', 'next', { [flag]: true })] })
    expect(selectTurnInterrupted(s)).toBe(true)
    expect(selectContinuable(s)).toBe(true)
  })

  it.each([[true, true], [false, false]])('a put-back head (%s) lets Resume past a plain card behind it: %s', (head, want) => {
    const [held, plain] = [msg('queued', 'held', { withdrawable: true }), msg('queued', 'next')]
    const s = state({ messages: [msg('user', 'a'), msg('error', 'boom'), ...(head ? [held, plain] : [plain, held])] })
    expect(selectContinuable(s)).toBe(want)
  })

  it('reads the pane slot, not the active one, for a restored queue behind an interrupted turn', () => {
    // Split view: the pane's own slot is interrupted with a restored queue
    // while the active chat finished cleanly. The pane's Resume must follow
    // the pane's transcript, and the active chat must stay unaffected.
    const pane = [msg('user', 'a'), msg('error', 'boom'), msg('queued', 'next', { restored: true })]
    const s = state({
      messages: [msg('user', 'q'), msg('assistant', 'done'), msg('queued', 'later', { restored: true })],
      slotMessages: { pane },
      slotRun: {},
    } as never)
    expect(selectContinuable(s, 'pane')).toBe(true)
    expect(selectContinuable(s)).toBe(false)
  })

  it('ignores an old error once the assistant replied after it', () => {
    // The error belongs to a superseded turn; the conversation moved on.
    expect(selectTurnInterrupted(state({
      messages: [msg('user'), msg('error', 'boom'), msg('user', 'again'), msg('assistant', 'done')],
    }))).toBe(false)
  })

  it('skips a compaction notice rather than treating it as the assistant floor', () => {
    expect(selectTurnInterrupted(state({
      messages: [msg('user'), msg('assistant', 'Auto-compacted at 80%.', { kind: 'compaction' })],
    }))).toBe(true)
  })

  // The completed-/compact shapes, mirroring `is_turn_interrupted` in
  // `src/kiro_crew/dashboard/state_parts/transcript_rows.py` (test_is_interrupted.py pins the same
  // five tails). Only the PAIR -- a /compact user row whose compaction result
  // row is present -- reads as finished; the tag alone must not decide (the
  // auto-compaction case above is a real interruption carrying the same row).
  it('is FALSE when /compact is answered by its compaction notice (case A)', () => {
    expect(selectTurnInterrupted(state({
      messages: [
        msg('user', 'q'), msg('assistant', 'a'),
        msg('user', '/compact'),
        msg('assistant', 'Conversation compacted: summary', { kind: 'compaction' }),
      ],
    }))).toBe(false)
  })

  it('already reads an untagged lookalike reply as the floor (case B)', () => {
    expect(selectTurnInterrupted(state({
      messages: [msg('user', '/compact'), msg('assistant', 'Conversation compacted: summary')],
    }))).toBe(false)
  })

  it('is true when /compact got nothing back (case C)', () => {
    expect(selectTurnInterrupted(state({
      messages: [msg('user', 'q'), msg('assistant', 'a'), msg('user', '/compact')],
    }))).toBe(true)
  })

  it('matches /compact on its first whitespace token, arguments included', () => {
    expect(selectTurnInterrupted(state({
      messages: [
        msg('user', '/compact focus on tests'),
        msg('assistant', 'Conversation compacted: summary', { kind: 'compaction' }),
      ],
    }))).toBe(false)
  })

  it('does not let a stale completed /compact mask a later unanswered turn', () => {
    expect(selectTurnInterrupted(state({
      messages: [
        msg('user', '/compact'),
        msg('assistant', 'Conversation compacted: summary', { kind: 'compaction' }),
        msg('user', 'next request'),
      ],
    }))).toBe(true)
  })

  it('stays true when an error row trails the compaction notice', () => {
    // Same evidence rule as the plain-assistant branch: a completed compaction
    // followed by an error ended badly; hiding Resume there strands the user.
    expect(selectTurnInterrupted(state({
      messages: [
        msg('user', '/compact'),
        msg('assistant', 'Conversation compacted: summary', { kind: 'compaction' }),
        msg('error', 'Connection lost -- please retry.'),
      ],
    }))).toBe(true)
  })

  it("matches the first token by Python's whitespace rule, not JS \\s", () => {
    // The backend rule is content.split()[0]: U+0085 separates tokens, U+FEFF
    // does not, and trim() must not eat a leading BOM. test_is_interrupted.py
    // pins the same three tails so the mirrors cannot diverge on them.
    const notice = msg('assistant', 'Conversation compacted: summary', { kind: 'compaction' })
    expect(selectTurnInterrupted(state({
      messages: [msg('user', '/compact\u0085focus'), notice],
    }))).toBe(false)
    expect(selectTurnInterrupted(state({
      messages: [msg('user', '/compact\uFEFFcontinue'), notice],
    }))).toBe(true)
    expect(selectTurnInterrupted(state({
      messages: [msg('user', '\uFEFF/compact'), notice],
    }))).toBe(true)
  })

  it('does not let a borrowed-tag notice (stuck turn, recycle) complete a /compact', () => {
    // Those writers reuse kind="compaction" for the follow-up scan's skip and
    // mark themselves with meta.notice; a stuck /compact stays interrupted.
    for (const noticeKind of ['stuck_turn', 'session_recycled']) {
      expect(selectTurnInterrupted(state({
        messages: [
          msg('user', '/compact'),
          msg('assistant', 'notice text', { kind: 'compaction', notice: noticeKind }),
        ],
      }))).toBe(true)
    }
  })

  it('reads an injected recovery row as a turn opener', () => {
    expect(selectTurnInterrupted(state({
      messages: [msg('user'), msg('inject', '[Continue — requested by the user]\nresume', { injectKind: 'recovery' })],
    }))).toBe(true)
  })

  it('does not let an older Stop mask a newer interrupted inject turn', () => {
    for (const injectKind of ['cron', 'recovery', 'user_replay', 'synthesis']) {
      expect(selectTurnInterrupted(state({
        messages: [
          msg('user', 'first'),
          msg('system', 'Stopped', { kind: 'stop_event' }),
          msg('inject', 'continue queued work', { injectKind }),
          msg('tool', 'read complete'),
        ],
      }))).toBe(true)
    }
  })

  it('treats an answered dispatching inject as finished', () => {
    expect(selectTurnInterrupted(state({
      messages: [msg('user'), msg('inject', 'go on', { injectKind: 'user_replay' }), msg('assistant', 'done')],
    }))).toBe(false)
  })

  it('looks through an untagged inject (note, hook halt, refusal notice) to the real floor', () => {
    // These rows dispatch nothing, so a trailing one is not an unanswered turn
    // and a deliberately halted run must not offer Resume.
    for (const meta of [undefined, { noteSession: 'dashboard:front' }, { injectKind: 'unknown' }, { injectKind: 7 }]) {
      expect(selectTurnInterrupted(state({
        messages: [msg('user', 'first'), msg('assistant', 'answered'), msg('inject', 'halted', meta)],
      }))).toBe(false)
      expect(selectTurnInterrupted(state({
        messages: [msg('user', 'first'), msg('inject', 'halted', meta)],
      }))).toBe(true)
    }
  })

  // The composer mints its bubble with `meta.optimistic`, and only the send's
  // own receipt or a correlated echo clears it. Until one does, nothing proves
  // the server ever received the text, so no turn was opened and none was
  // interrupted: a Resume offered here posts a bare continue against a
  // transcript that never held this message, and the agent answers the
  // request before it. The flag is client-minted and never sent, so the
  // backend mirror `is_turn_interrupted` never sees a row carrying it and
  // needs no matching branch.
  it('is false while the trailing user row is an unconfirmed optimistic send', () => {
    expect(selectTurnInterrupted(state({
      messages: [msg('user', 'first'), msg('assistant', 'answered'), msg('user', 'did this arrive?', { optimistic: true, sendId: 's-1' })],
    }))).toBe(false)
    expect(selectTurnInterrupted(state({
      messages: [msg('user', 'did this arrive?', { optimistic: true, sendId: 's-1' })],
    }))).toBe(false)
  })

  it('does not let a send-failure error row behind the unconfirmed send read as an interruption', () => {
    // A `transport-error` appends its error row after the bubble and leaves the
    // bubble standing; the error is about the send, not about a reply that died.
    expect(selectTurnInterrupted(state({
      messages: [msg('user', 'first'), msg('assistant', 'answered'), msg('user', 'did this arrive?', { optimistic: true, sendId: 's-1' }), msg('error', 'Connection error')],
    }))).toBe(false)
  })

  it('reads the same row as an interrupted turn once confirmOptimisticSend clears the flag', () => {
    // The receipt path of a delivered send: the flag goes, the row is the
    // server's, and an unanswered one is an interruption exactly as before.
    let chat = { ...reducer(undefined, { type: '@@INIT' }), activeSlot: 'slot-1' }
    chat = reducer(chat, appendMessage({ role: 'user', content: 'did this arrive?', cls: '', meta: { sendId: 's-1' } }))
    expect(chat.messages[0].meta?.optimistic).toBe(true)
    expect(selectTurnInterrupted({ chat, dashboard: { slots: [] } } as never)).toBe(false)

    chat = reducer(chat, confirmOptimisticSend({ slot: 'slot-1', sendId: 's-1' }))
    expect(chat.messages[0].meta?.optimistic).toBeUndefined()
    expect(selectTurnInterrupted({ chat, dashboard: { slots: [] } } as never)).toBe(true)
  })
})

/**
 * The shared crew-bound predicate. `selectContinuable` (above) and ChatPage's
 * regenerate / edit-resend gates both route through this ONE spelling, so the
 * two client surfaces cannot drift from each other or from the server's
 * `relay_archive_refusal`. The `selectContinuable` cases above already exercise
 * it end-to-end (executor: 'remote' -> not continuable); these pin the predicate
 * itself, including the keying that a slot-object test could otherwise leave
 * ambiguous.
 */
describe('slotIsRemoteBound', () => {
  it('is true only when executor is "remote"', () => {
    expect(slotIsRemoteBound({ executor: 'remote' })).toBe(true)
  })

  it('is false for a local slot', () => {
    expect(slotIsRemoteBound({ executor: 'local' })).toBe(false)
  })

  it('is false when executor is absent — an older gateway still ships it, so an absent one is a missing lookup, not a bound slot', () => {
    expect(slotIsRemoteBound({})).toBe(false)
  })

  it('is true for a cron run transcript reopened read-only — the server answers 409 `cron_run_read_only`', () => {
    expect(slotIsRemoteBound({ executor: 'local', cron_run_read_only: true })).toBe(true)
    expect(slotIsRemoteBound({ executor: 'local', cron_run_read_only: false })).toBe(false)
  })

  it('is false for a missing slot (null / undefined)', () => {
    expect(slotIsRemoteBound(undefined)).toBe(false)
    expect(slotIsRemoteBound(null)).toBe(false)
  })

  it('keys on executor, not instance_id — a half-open binding (instance named, executor not yet remote) is NOT bound', () => {
    // The server refuses this same half-open shape; the predicate must agree by
    // reading `executor` alone, never the presence of an `instance_id`.
    expect(slotIsRemoteBound({ instance_id: 'nobita' } as { executor?: string })).toBe(false)
  })
})

describe('selectTurnInterrupted on a model the backend refused', () => {
  // The terminal card a spent ladder leaves on a capacity/rollout refusal
  // settles the turn: Resume would send it to the same refused model. Mirrors
  // `is_model_unavailable_row` in `state_parts/transcript_rows.py`.
  const card = (carrier: 'meta' | 'kind') =>
    carrier === 'meta'
      ? msg('error', "❌ Model 'claude-haiku-5.5' is unavailable", { kind: 'model_unavailable' })
      : ({ ...msg('error', "❌ Model 'claude-haiku-5.5' is unavailable"), kind: 'model_unavailable' } as ChatMessage)

  it.each(['meta', 'kind'] as const)('reads the card as settled (%s carrier)', carrier => {
    expect(selectTurnInterrupted(state({ messages: [msg('user'), card(carrier)] }))).toBe(false)
  })

  it('looks past the retry notices before the card', () => {
    const retrying = msg('error', '⟳ Connection unstable — retrying…')
    expect(selectTurnInterrupted(state({ messages: [msg('user'), retrying, card('meta')] }))).toBe(false)
  })

  it('still counts a later unanswered turn as interrupted', () => {
    expect(selectTurnInterrupted(state({ messages: [msg('user'), card('meta'), msg('user', 'again')] }))).toBe(true)
  })

  it('still counts a later sub-agent completion turn as interrupted', () => {
    const sub = msg('subagent', '[sub-agent completion]')
    expect(selectTurnInterrupted(state({ messages: [msg('user'), card('meta'), sub] }))).toBe(true)
    expect(selectTurnInterrupted(state({ messages: [msg('user'), card('meta'), sub, msg('error', '❌ HTTP 503')] }))).toBe(true)
  })

  it.each([
    ['a throttle', msg('error', '❌ Bedrock is throttling requests.')],
    ['another kind', msg('error', '❌ limit', { kind: 'usage_limit' })],
  ])('keeps Resume on %s', (_label, row) => {
    expect(selectTurnInterrupted(state({ messages: [msg('user'), row] }))).toBe(true)
  })
})

describe('selectResumeInterrupted below wake-ups', () => {
  // The rows of `test/test_cut_turn.py`: the two readings must agree.
  const cut = [
    msg('user', 'count the files'),
    msg('assistant', 'I start'),
    msg('error', 'The gateway restarted', { kind: 'gateway_restart_interruption' }),
  ]
  const reminder = [msg('user', 'note RED', { inboxDeliveryId: 'sch_a_1' }), msg('assistant', 'RED')]
  const offered = (messages: ChatMessage[], interrupted?: boolean) =>
    selectResumeInterrupted(state({ messages }, [{ key: 'slot-1', running: false, ...(interrupted === undefined ? {} : { interrupted }) } as never]))

  it.each([
    ['a reminder', reminder],
    ['reminders in one turn', [msg('user', 'wake', { inboxDeliveryId: ['sch_a_1', 'schq_b_1'] }), msg('assistant')]],
    ['a kept pause', [msg('user', 'You waited for this', { inboxDeliveryId: 'schp_a_1' }), msg('assistant', 'read it')]],
    ['a webhook message', [msg('inject', 'build failed', { injectKind: 'webhook' }), msg('assistant')]],
    ['a cron report', [msg('inject', 'report', { injectKind: 'cron' }), msg('assistant')]],
    ['a Resume that failed and a reminder', [msg('inject', 'continue', { injectKind: 'recovery' }), msg('assistant', 'The fi'), msg('error', 'throttled'), ...reminder]],
    ['a reminder that was retried', [reminder[0], msg('inject', 'go on', { injectKind: 'recovery', recoveryTurnId: 't1' }), reminder[1]]],
    ['a reminder that a second restart cut', [reminder[0], cut[2], ...reminder]],
    ['a reminder that the gateway resumed', [reminder[0], cut[2], msg('inject', 'continue', { injectKind: 'recovery' }), reminder[1]]],
    ['a Resume that a second restart cut', [...reminder, msg('inject', 'continue', { injectKind: 'recovery', cutTurn: 'm1' }), cut[2], ...reminder]],
  ])('keeps the offer after %s', (_name, wake) => {
    expect(selectTurnInterrupted(state({ messages: [...cut, ...wake] }))).toBe(false)
    expect(offered([...cut, ...wake], true)).toBe(true)
  })

  it.each([
    ['a message', [msg('user', 'never mind'), msg('assistant')]],
    ['a message from a chat app', [msg('user', 'hi', { inboxDeliveryId: 'C1:171.2' }), msg('assistant')]],
    ['a Resume', [msg('inject', 'continue', { injectKind: 'recovery', cutTurn: 'm1' }), msg('assistant')]],
    ['a retry of the Resume', [msg('inject', 'continue', { injectKind: 'recovery', cutTurn: 'm1' }), msg('inject', 'go on', { injectKind: 'recovery', recoveryTurnId: 't1', cutTurn: 'm1' }), msg('assistant')]],
    ['a loop cycle', [msg('nudge', 'cycle 2'), msg('assistant')]],
    ['a sub-agent report', [msg('subagent', 'report'), msg('assistant')]],
  ])('ends the offer after %s', (_name, later) => {
    expect(offered([...cut, ...reminder, ...later, ...reminder])).toBe(false)
  })

  it('offers nothing without a cut turn, or when the gateway says the turn finished', () => {
    expect(offered([msg('user'), msg('assistant'), ...reminder])).toBe(false)
    expect(offered([...cut, ...reminder], false)).toBe(false)
  })

  it('lets Resume past a restored queue', () => {
    expect(selectContinuable(state({ messages: [...cut, ...reminder, msg('queued', 'next', { restored: true })] }))).toBe(true)
  })
})

describe('selectTurnInterrupted below a sub-agent card under the assistant role', () => {
  // The card of a run a restart cut lands after the parent turn's interruption
  // row. Mirrors the cases in `test/test_interrupted_under_subagent_cards.py`.
  const content = '[Subagent completion event]\nAgent `7c2e91ab` failed: lost to gateway restart\nTask: count'
  const cards: [string, ChatMessage][] = [
    ['with its facts', msg('assistant', content, { subagentCompletion: { kind: 'single', agentId: '7c2e91ab', outcome: 'failed' } })],
    ['by its header', msg('assistant', content)],
  ]
  const cut = msg('error', 'This turn was interrupted when the app restarted.')

  it.each(cards)('keeps Resume on the turn the restart cut (%s)', (_label, card) => {
    const s = state({ messages: [msg('user'), msg('tool'), cut, card, card] })
    expect(selectTurnInterrupted(s)).toBe(true)
    expect(selectContinuable(s)).toBe(true)
  })

  it.each(cards)('offers no Resume below a finished or stopped turn (%s)', (_label, card) => {
    expect(selectTurnInterrupted(state({ messages: [msg('user'), msg('assistant', 'Started both.'), card] }))).toBe(false)
    expect(selectTurnInterrupted(state({ messages: [msg('user'), msg('system', 'Stopped', { kind: 'stop_event' }), card] }))).toBe(false)
  })

  it('reads a reply that only mentions the header as a reply', () => {
    expect(selectTurnInterrupted(state({ messages: [msg('user'), msg('assistant', '[Subagent completion event] is how a run reports back.')] }))).toBe(false)
  })
})
