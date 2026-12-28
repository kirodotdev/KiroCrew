/**
 * A reconnect replay reconciles into the sub-agent cards the tab holds.
 *
 * Every (re)connect sends `subscribe_subagents`, and the gateway replays every
 * running and finished run, then `subagent_replay_done`. A replay that repeats
 * what a card shows keeps the card object, so the card and every whole-map
 * reader stay as they were; a card the replay does not name is dropped when it
 * ends; a pending spawn approval, which nothing replays, survives.
 */
import { describe, it, expect } from 'vitest'
import { createTestStore } from './helpers'
import {
  setActiveSlot,
  sseSubagentSpawn,
  sseSubagentTool,
  sseSubagentDone,
  sseSubagentSnapshot,
  sseSubagentPending,
  sseSubagentQueued,
  sseSubagentRetrying,
  markSubagentApprovalGone,
  reconcileSubagentApprovalGone,
  clearSubagentsForSnapshot,
  subagentReplayDone,
  subagentReplayTruncated,
  clearTerminalSubagents,
} from '../store/chatSlice'

const ACTIVE = 'chat-active'
const OTHER = 'chat-other'
const STARTED = 1_790_000_000

type Store = ReturnType<typeof createTestStore>

const snapshot = (id: string, slot = ACTIVE, extra: Record<string, unknown> = {}) => sseSubagentSnapshot({
  id, slot, task: `task ${id}`, agent: 'kirocrew', streaming: '', last_tool: 'shell', started: STARTED, tool_count: 2, ...extra,
})

/** The view after a first replay: two running cards, one finished card. */
function replayed(): Store {
  const s = createTestStore()
  s.dispatch(setActiveSlot(ACTIVE))
  s.dispatch(clearSubagentsForSnapshot())
  s.dispatch(snapshot('run-a'))
  s.dispatch(snapshot('run-b', OTHER))
  s.dispatch(sseSubagentDone({ slot: ACTIVE, id: 'done-c', elapsed: 4, task: 'task done-c', agent: 'kirocrew', outcome: 'completed' }))
  s.dispatch(subagentReplayDone())
  return s
}

/** The same replay again, as a reconnect sends it. */
function replayAgain(s: Store) {
  s.dispatch(clearSubagentsForSnapshot())
  s.dispatch(snapshot('run-a'))
  s.dispatch(snapshot('run-b', OTHER))
  s.dispatch(sseSubagentDone({ slot: ACTIVE, id: 'done-c', elapsed: 4, task: 'task done-c', agent: 'kirocrew', outcome: 'completed' }))
  s.dispatch(subagentReplayDone())
}

describe('reconnect replay reconcile', () => {
  it('keeps every map and card object when the replay repeats them', () => {
    const s = replayed()
    const before = s.getState().chat
    replayAgain(s)
    const after = s.getState().chat
    expect(after.subagents).toBe(before.subagents)
    expect(after.subagents['run-a']).toBe(before.subagents['run-a'])
    expect(after.subagents['done-c']).toBe(before.subagents['done-c'])
    expect(after.slotActivity[OTHER].subagents).toBe(before.slotActivity[OTHER].subagents)
    expect(after.subagentQueued).toBe(before.subagentQueued)
    expect(after.subagentQueuedReason).toBe(before.subagentQueuedReason)
  })

  it('keeps a running card and its tool-call timeline across the reconnect', () => {
    const s = replayed()
    s.dispatch(sseSubagentTool({ slot: ACTIVE, id: 'run-a', tool: 'fs_read', tool_count: 3 }))
    s.dispatch(sseSubagentTool({ slot: ACTIVE, id: 'run-a', tool: 'fs_write', tool_count: 4 }))
    const timeline = s.getState().chat.subagents['run-a'].toolCalls?.map(c => c.tool)
    s.dispatch(clearSubagentsForSnapshot())
    // The card stays on screen while the replay is in flight.
    expect(s.getState().chat.subagents['run-a']).toBeDefined()
    s.dispatch(snapshot('run-a', ACTIVE, { last_tool: 'fs_write', tool_count: 4 }))
    s.dispatch(subagentReplayDone())
    const card = s.getState().chat.subagents['run-a']
    expect(card.lastTool).toBe('fs_write')
    expect(card.toolCalls?.map(c => c.tool)).toEqual(timeline)
  })

  it('appends a tool that started while the socket was down, so it is the current row', () => {
    const s = replayed()
    s.dispatch(sseSubagentTool({ slot: ACTIVE, id: 'run-a', tool: 'fs_read', tool_count: 3 }))
    s.dispatch(clearSubagentsForSnapshot())
    s.dispatch(snapshot('run-a', ACTIVE, { last_tool: 'shell', tool_count: 4 }))
    s.dispatch(subagentReplayDone())
    const calls = s.getState().chat.subagents['run-a'].toolCalls?.map(c => c.tool)
    expect(calls?.slice(-2)).toEqual(['fs_read', 'shell'])
    // Replaying the same snapshot again adds nothing.
    const held = s.getState().chat.subagents['run-a']
    s.dispatch(clearSubagentsForSnapshot())
    s.dispatch(snapshot('run-a', ACTIVE, { last_tool: 'shell', tool_count: 4 }))
    s.dispatch(subagentReplayDone())
    expect(s.getState().chat.subagents['run-a']).toBe(held)
  })

  it('appends a changed tool whose count did not move, such as a pending permission request', () => {
    const s = replayed()
    s.dispatch(sseSubagentTool({ slot: ACTIVE, id: 'run-a', tool: 'fs_read', tool_count: 3, tool_call_id: 'tc-1' }))
    s.dispatch(clearSubagentsForSnapshot())
    s.dispatch(snapshot('run-a', ACTIVE, { last_tool: 'invoke_sub_agent', tool_count: 3, last_tool_call_id: 'tc-2' }))
    s.dispatch(subagentReplayDone())
    const calls = s.getState().chat.subagents['run-a'].toolCalls?.map(c => c.tool)
    expect(calls?.at(-1)).toBe('invoke_sub_agent')
  })

  it('updates the newest row title when replay refines the same call id', () => {
    const s = createTestStore()
    s.dispatch(setActiveSlot(ACTIVE))
    s.dispatch(snapshot('run-a', ACTIVE, { last_tool: 'shell', last_tool_call_id: 'tc-1' }))
    const held = s.getState().chat.subagents['run-a'].toolCalls
    expect(held).toEqual([{ tool: 'shell', id: 'tc-1' }])

    s.dispatch(clearSubagentsForSnapshot())
    s.dispatch(snapshot('run-a', ACTIVE, { last_tool: 'fs_read', last_tool_call_id: 'tc-1' }))
    s.dispatch(subagentReplayDone())
    const calls = s.getState().chat.subagents['run-a'].toolCalls
    expect(calls).toHaveLength(1)
    expect(calls?.at(-1)).toEqual({ tool: 'fs_read', id: 'tc-1' })
    expect(held).toEqual([{ tool: 'shell', id: 'tc-1' }])
  })

  it('seeds a replay-created card with its call id and ignores an approval count bump', () => {
    const s = createTestStore()
    s.dispatch(setActiveSlot(ACTIVE))
    s.dispatch(snapshot('run-a', ACTIVE, { last_tool_call_id: 'tc-1' }))
    const held = s.getState().chat.subagents['run-a'].toolCalls
    expect(held).toEqual([{ tool: 'shell', id: 'tc-1' }])

    s.dispatch(clearSubagentsForSnapshot())
    s.dispatch(snapshot('run-a', ACTIVE, { tool_count: 3, last_tool_call_id: 'tc-1' }))
    s.dispatch(subagentReplayDone())
    expect(s.getState().chat.subagents['run-a'].toolCalls).toBe(held)
  })

  it('appends an id-bearing replay after an id-less older replay row', () => {
    const s = replayed()
    const held = s.getState().chat.subagents['run-a'].toolCalls
    expect(held).toEqual([{ tool: 'shell' }])

    s.dispatch(clearSubagentsForSnapshot())
    s.dispatch(snapshot('run-a', ACTIVE, { last_tool_call_id: 'tc-1' }))
    s.dispatch(subagentReplayDone())
    const reconciled = s.getState().chat.subagents['run-a'].toolCalls
    expect(reconciled).not.toBe(held)
    expect(reconciled).toEqual([{ tool: 'shell' }, { tool: 'shell', id: 'tc-1' }])

    s.dispatch(sseSubagentTool({ slot: ACTIVE, id: 'run-a', tool: 'shell', tool_count: 2, tool_call_id: 'tc-1' }))
    expect(s.getState().chat.subagents['run-a'].toolCalls).toEqual([{ tool: 'shell' }, { tool: 'shell', id: 'tc-1' }])
  })

  it('adds no row when an approval moved the count under the same call id', () => {
    const s = replayed()
    s.dispatch(sseSubagentTool({ slot: ACTIVE, id: 'run-a', tool: 'shell', tool_count: 3, tool_call_id: 'tc-1' }))
    const held = s.getState().chat.subagents['run-a'].toolCalls
    s.dispatch(clearSubagentsForSnapshot())
    // Approving a child's request bumps tool_count and sends no frame.
    s.dispatch(snapshot('run-a', ACTIVE, { last_tool: 'shell', tool_count: 4, last_tool_call_id: 'tc-1' }))
    s.dispatch(subagentReplayDone())
    const card = s.getState().chat.subagents['run-a']
    expect(card.toolCalls).toBe(held)
    expect(card.toolCount).toBe(4)
  })

  it('appends a same-title call with a new id that ran while the socket was down', () => {
    const s = replayed()
    s.dispatch(sseSubagentTool({ slot: ACTIVE, id: 'run-a', tool: 'shell', tool_count: 3, tool_call_id: 'tc-1' }))
    const before = s.getState().chat.subagents['run-a'].toolCalls?.length ?? 0
    s.dispatch(clearSubagentsForSnapshot())
    s.dispatch(snapshot('run-a', ACTIVE, { last_tool: 'shell', tool_count: 4, last_tool_call_id: 'tc-2' }))
    s.dispatch(subagentReplayDone())
    const calls = s.getState().chat.subagents['run-a'].toolCalls
    expect(calls?.length).toBe(before + 1)
    expect(calls?.at(-1)).toEqual({ tool: 'shell', id: 'tc-2' })
  })

  it('keeps the newer live call when a replay snapshot collected before it lands after it', () => {
    const s = replayed()
    s.dispatch(sseSubagentTool({ slot: ACTIVE, id: 'run-a', tool: 'fs_read', tool_count: 3, tool_call_id: 'tc-1' }))
    s.dispatch(clearSubagentsForSnapshot())
    // A live call-2 frame overtakes the replay's already-collected call-1 snapshot.
    s.dispatch(sseSubagentTool({ slot: ACTIVE, id: 'run-a', tool: 'fs_write', tool_count: 4, tool_call_id: 'tc-2' }))
    const held = s.getState().chat.subagents['run-a']
    s.dispatch(snapshot('run-a', ACTIVE, { last_tool: 'fs_read', tool_count: 3, last_tool_call_id: 'tc-1' }))
    s.dispatch(subagentReplayDone())
    const card = s.getState().chat.subagents['run-a']
    expect(card).toBe(held)
    expect(card.toolCalls?.slice(-2)).toEqual([{ tool: 'fs_read', id: 'tc-1' }, { tool: 'fs_write', id: 'tc-2' }])
    expect(card.lastTool).toBe('fs_write')
    expect(card.toolCount).toBe(4)
  })

  it('hydrates a live-created card from a stale snapshot and keeps its newer tool state', () => {
    const s = createTestStore()
    s.dispatch(setActiveSlot(ACTIVE))
    s.dispatch(clearSubagentsForSnapshot())
    // A new tab: the live frame at count 3 overtakes the snapshot collected at count 2.
    s.dispatch(sseSubagentTool({ slot: ACTIVE, id: 'run-new', tool: 'fs_write', tool_count: 3, tool_call_id: 'tc-3' }))
    expect(s.getState().chat.subagents['run-new'].startedAtAssumed).toBe(true)
    s.dispatch(snapshot('run-new', ACTIVE, { agent: 'worker', label: 'Worker', last_tool: 'shell', tool_count: 2, last_tool_call_id: 'tc-2' }))
    s.dispatch(subagentReplayDone())
    const card = s.getState().chat.subagents['run-new']
    expect(card.task).toBe('task run-new')
    expect(card.agent).toBe('worker')
    expect(card.label).toBe('Worker')
    expect(card.startedAt).toBe(STARTED * 1000)
    expect(card.startedAtAssumed).toBeUndefined()
    expect(card.lastTool).toBe('fs_write')
    expect(card.toolCount).toBe(3)
    expect(card.toolCalls).toEqual([{ tool: 'fs_write', id: 'tc-3' }])
  })

  it('keeps the newer live call when an id-less stale snapshot carries a lower count', () => {
    const s = replayed()
    s.dispatch(clearSubagentsForSnapshot())
    s.dispatch(sseSubagentTool({ slot: ACTIVE, id: 'run-a', tool: 'fs_write', tool_count: 3 }))
    const held = s.getState().chat.subagents['run-a']
    s.dispatch(snapshot('run-a', ACTIVE, { last_tool: 'shell', tool_count: 2 }))
    s.dispatch(subagentReplayDone())
    expect(s.getState().chat.subagents['run-a']).toBe(held)
  })

  it('applies a current snapshot whose call id also sits earlier in the timeline', () => {
    const s = replayed()
    // Parallel calls, then permission frames that repeat each id at an unmoved count.
    s.dispatch(sseSubagentTool({ slot: ACTIVE, id: 'run-a', tool: 'shell', tool_count: 3, tool_call_id: 'c1' }))
    s.dispatch(sseSubagentTool({ slot: ACTIVE, id: 'run-a', tool: 'fs_read', tool_count: 4, tool_call_id: 'c2' }))
    s.dispatch(sseSubagentTool({ slot: ACTIVE, id: 'run-a', tool: 'shell', tool_count: 4, tool_call_id: 'c1' }))
    s.dispatch(sseSubagentTool({ slot: ACTIVE, id: 'run-a', tool: 'fs_read', tool_count: 4, tool_call_id: 'c2' }))
    s.dispatch(clearSubagentsForSnapshot())
    s.dispatch(snapshot('run-a', ACTIVE, { last_tool: 'fs_read', tool_count: 4, last_tool_call_id: 'c2', streaming: 'new text', stalled: true, idle_secs: 30 }))
    s.dispatch(subagentReplayDone())
    const card = s.getState().chat.subagents['run-a']
    expect(card.streaming).toBe('new text')
    expect(card.stalled).toBe(true)
  })

  it('keeps a stopped card stopped when a running snapshot taken before the stop lands after it', () => {
    const s = replayed()
    s.dispatch(sseSubagentDone({ slot: ACTIVE, id: 'run-a', elapsed: 20, outcome: 'stopped', stopped: true }))
    const stopped = s.getState().chat.subagents['run-a']
    expect(stopped.status).toBe('stopped')
    s.dispatch(snapshot('run-a', ACTIVE, { streaming: 'still going' }))
    expect(s.getState().chat.subagents['run-a']).toBe(stopped)
  })

  it('lets a replay revive a card retired for a gone approval, since the replay proves a launch', () => {
    const s = replayed()
    s.dispatch(sseSubagentPending({ slot: ACTIVE, id: 'spawn:p-2', task: 'awaiting', approval_id: 'ap-2' }))
    s.dispatch(markSubagentApprovalGone({ id: 'spawn:p-2', approval_id: 'ap-2' }))
    s.dispatch(reconcileSubagentApprovalGone({ slot: ACTIVE, id: 'spawn:p-2', approval_id: 'ap-2', agent: null }))
    expect(s.getState().chat.subagents['spawn:p-2'].status).toBe('stopped')
    s.dispatch(snapshot('spawn:p-2'))
    expect(s.getState().chat.subagents['spawn:p-2'].status).toBe('tool')
  })

  it('opens a finished card again when its run began anew while the socket was down', () => {
    const s = replayed()
    s.dispatch(clearSubagentsForSnapshot())
    s.dispatch(snapshot('done-c', ACTIVE, { started: STARTED + 60, streaming: 'second run', tool_count: 0, last_tool: '' }))
    s.dispatch(subagentReplayDone())
    expect(s.getState().chat.subagents['done-c']).toMatchObject({
      status: 'running', startedAt: (STARTED + 60) * 1000, streaming: 'second run', elapsed: 0,
    })
    expect(s.getState().chat.subagents['done-c'].result).toBeUndefined()
  })

  it('keeps a card finished when it ended during the replay that still lists it as running', () => {
    const s = replayed()
    s.dispatch(clearSubagentsForSnapshot())
    s.dispatch(sseSubagentDone({ slot: ACTIVE, id: 'run-a', elapsed: 9, outcome: 'completed' }))
    s.dispatch(snapshot('run-a'))
    s.dispatch(subagentReplayDone())
    expect(s.getState().chat.subagents['run-a'].status).toBe('done')
  })

  it('replaces a card whose replay differs', () => {
    const s = replayed()
    const before = s.getState().chat.subagents['run-a']
    s.dispatch(clearSubagentsForSnapshot())
    s.dispatch(snapshot('run-a', ACTIVE, { streaming: 'new text' }))
    s.dispatch(subagentReplayDone())
    const after = s.getState().chat.subagents['run-a']
    expect(after).not.toBe(before)
    expect(after.streaming).toBe('new text')
  })

  it('drops the cards the replay does not name, in every slot, and keeps pending approvals', () => {
    const s = replayed()
    s.dispatch(sseSubagentPending({ slot: ACTIVE, id: 'spawn:p-1', task: 'awaiting', approval_id: 'ap-1' }))
    s.dispatch(clearSubagentsForSnapshot())
    s.dispatch(snapshot('run-a'))
    s.dispatch(subagentReplayDone())
    const chat = s.getState().chat
    expect(Object.keys(chat.subagents).sort()).toEqual(['run-a', 'spawn:p-1'])
    expect(chat.slotActivity[OTHER].subagents).toEqual({})
  })

  it('keeps the cards on screen until the replay ends', () => {
    const s = replayed()
    s.dispatch(clearSubagentsForSnapshot())
    expect(Object.keys(s.getState().chat.subagents).sort()).toEqual(['done-c', 'run-a'])
    expect(Object.keys(s.getState().chat.slotActivity[OTHER].subagents)).toEqual(['run-b'])
  })

  it('treats a replay-done marker outside a replay as a no-op', () => {
    const s = replayed()
    s.dispatch(sseSubagentSpawn({ slot: ACTIVE, id: 'live-d', task: 'new', agent: 'kirocrew' }))
    const before = s.getState().chat
    s.dispatch(subagentReplayDone())
    expect(s.getState().chat.subagents).toBe(before.subagents)
  })

  it('clears a retry flag the replay cannot confirm, and keeps one set during the replay', () => {
    const s = replayed()
    s.dispatch(sseSubagentRetrying({ slot: ACTIVE, id: 'run-a' }))
    expect(s.getState().chat.subagents['run-a'].retrying).toBe(true)
    // The old socket missed the recovery; the replay says nothing about retries.
    s.dispatch(clearSubagentsForSnapshot())
    s.dispatch(snapshot('run-a'))
    expect(s.getState().chat.subagents['run-a'].retrying).toBeFalsy()
    // A retry frame on the new connection still lands.
    s.dispatch(sseSubagentRetrying({ slot: OTHER, id: 'run-b' }))
    s.dispatch(snapshot('run-b', OTHER))
    s.dispatch(subagentReplayDone())
    expect(s.getState().chat.slotActivity[OTHER].subagents['run-b'].retrying).toBe(true)
  })

  it('still resets queued counts a reconnect may have left stale', () => {
    const s = replayed()
    s.dispatch(sseSubagentQueued({ slot: ACTIVE, queued: 3 }))
    s.dispatch(clearSubagentsForSnapshot())
    expect(s.getState().chat.subagentQueued).toEqual({})
  })

  it('keeps the receipt instant of a stall the replay repeats', () => {
    const s = createTestStore()
    s.dispatch(setActiveSlot(ACTIVE))
    s.dispatch(snapshot('run-s', ACTIVE, { stalled: true, idle_secs: 90 }))
    const first = s.getState().chat.subagents['run-s']
    s.dispatch(clearSubagentsForSnapshot())
    s.dispatch(snapshot('run-s', ACTIVE, { stalled: true, idle_secs: 90 }))
    s.dispatch(subagentReplayDone())
    expect(s.getState().chat.subagents['run-s']).toBe(first)
  })
})

describe('what the replay left out of a slot (subagent_replay_truncated)', () => {
  const cut = (slots: Record<string, unknown>) => subagentReplayTruncated({ slots })

  it('sets each named slot and leaves another slot as it was', () => {
    const s = createTestStore()
    s.dispatch(cut({ [ACTIVE]: { n: 12, at_least: false }, [OTHER]: { n: 3, at_least: false } }))
    s.dispatch(cut({ [ACTIVE]: { n: 0, at_least: true } }))
    expect(s.getState().chat.subagentReplayCut).toEqual({
      [ACTIVE]: { n: 0, atLeast: true },
      [OTHER]: { n: 3, atLeast: false },
    })
    // Set, not added: a second count replaces the first.
    s.dispatch(cut({ [OTHER]: { n: 5, at_least: false } }))
    expect(s.getState().chat.subagentReplayCut?.[OTHER]).toEqual({ n: 5, atLeast: false })
  })

  it('ignores an unsafe slot key and a count that is not a non-negative integer', () => {
    const s = createTestStore()
    // Parsed, as the frame is, so `__proto__` is an own key and not the prototype.
    s.dispatch(cut(JSON.parse(`{
      "__proto__": { "n": 4, "at_least": false },
      "constructor": { "n": 4, "at_least": false },
      "bad-negative": { "n": -1, "at_least": false },
      "bad-fraction": { "n": 1.5, "at_least": false },
      "bad-string": { "n": "7", "at_least": false },
      "bad-entry": 7,
      "${ACTIVE}": { "n": 2, "at_least": false }
    }`)))
    s.dispatch(cut({ 'bad-infinite': { n: Infinity, at_least: false } }))
    expect(s.getState().chat.subagentReplayCut).toEqual({ [ACTIVE]: { n: 2, atLeast: false } })
    expect(({} as Record<string, unknown>).n).toBeUndefined()
  })

  it('is cleared by a new subscription, keeping the map when it is already empty', () => {
    const s = createTestStore()
    const empty = s.getState().chat.subagentReplayCut
    s.dispatch(clearSubagentsForSnapshot())
    expect(s.getState().chat.subagentReplayCut).toBe(empty)
    s.dispatch(cut({ [ACTIVE]: { n: 9, at_least: false } }))
    s.dispatch(clearSubagentsForSnapshot())
    expect(s.getState().chat.subagentReplayCut).toEqual({})
  })

  it('is cleared for the slot by Dismiss done, and only for that slot', () => {
    const s = createTestStore()
    s.dispatch(setActiveSlot(ACTIVE))
    s.dispatch(sseSubagentDone({ slot: ACTIVE, id: 'done-c', elapsed: 4, task: 't', agent: 'kirocrew', outcome: 'completed' }))
    s.dispatch(cut({ [ACTIVE]: { n: 9, at_least: false }, [OTHER]: { n: 1, at_least: true } }))
    s.dispatch(clearTerminalSubagents({ slot: ACTIVE }))
    expect(s.getState().chat.subagentReplayCut).toEqual({ [OTHER]: { n: 1, atLeast: true } })
  })
})
