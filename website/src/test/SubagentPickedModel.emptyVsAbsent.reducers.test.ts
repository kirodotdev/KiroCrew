/**
 * `picked_model` on the lifecycle frames distinguishes "not said" (absent:
 * keep the cached pick) from "said empty" (an explicit '' clears it) — the
 * same distinction `backend` already makes in these reducers (PR #24463
 * round 4, item 2). The done reducer and both snapshot branches kept the old
 * pick on an explicit '', so a card outlived a refused pick still naming the
 * refused model.
 */
import { describe, it, expect } from 'vitest'
import { createTestStore } from './helpers'
import {
  setActiveSlot,
  sseSubagentSpawn,
  sseSubagentTool,
  sseSubagentDone,
  sseSubagentSnapshot,
} from '../store/chatSlice'

const ID = 'pick-empty-vs-absent'
const SLOT = 'chat-pick-empty-vs-absent'
const PICKED = 'claude-opus-5-5'

function store() {
  const s = createTestStore()
  s.dispatch(setActiveSlot(SLOT))
  s.dispatch(sseSubagentSpawn({ slot: SLOT, id: ID, task: 'review the diff', agent: 'kirocrew', picked_model: PICKED }))
  return s
}
const sub = (s: ReturnType<typeof createTestStore>) => s.getState().chat.subagents[ID]

describe('picked_model: absent keeps the cached pick, an explicit "" clears it', () => {
  it('subagent_done with picked_model absent keeps the pick', () => {
    const s = store()
    s.dispatch(sseSubagentDone({ slot: SLOT, id: ID, elapsed: 5 }))
    expect(sub(s).pickedModel).toBe(PICKED)
  })

  it('subagent_done with picked_model: "" clears the cached pick', () => {
    const s = store()
    s.dispatch(sseSubagentDone({ slot: SLOT, id: ID, elapsed: 5, picked_model: '' }))
    expect(sub(s).pickedModel).toBeFalsy()
  })

  it('a done frame that builds a card from nothing never mints a pick from ""', () => {
    const s = createTestStore()
    s.dispatch(setActiveSlot(SLOT))
    s.dispatch(sseSubagentDone({ slot: SLOT, id: ID, elapsed: 5, task: 'review the diff', agent: 'kirocrew', picked_model: '' }))
    expect(s.getState().chat.subagents[ID].pickedModel).toBeFalsy()
  })

  it('a reconnect snapshot with picked_model absent keeps the pick', () => {
    const s = store()
    s.dispatch(sseSubagentSnapshot({ id: ID, slot: SLOT, task: 'review the diff', agent: 'kirocrew', streaming: '', last_tool: '', started: 100 }))
    expect(sub(s).pickedModel).toBe(PICKED)
  })

  it('a reconnect snapshot with picked_model: "" clears the cached pick', () => {
    const s = store()
    s.dispatch(sseSubagentSnapshot({ id: ID, slot: SLOT, task: 'review the diff', agent: 'kirocrew', streaming: '', last_tool: '', started: 100, picked_model: '' }))
    expect(sub(s).pickedModel).toBeFalsy()
  })

  it('a stale snapshot with picked_model: "" clears the cached pick', () => {
    const s = store()
    s.dispatch(sseSubagentTool({ slot: SLOT, id: ID, tool: 'fs_read', tool_count: 2 }))
    s.dispatch(sseSubagentSnapshot({ id: ID, slot: SLOT, task: 'review the diff', agent: 'kirocrew', streaming: '', last_tool: 'fs_read', started: 100, tool_count: 1, picked_model: '' }))
    expect(sub(s).pickedModel).toBeFalsy()
  })
})
