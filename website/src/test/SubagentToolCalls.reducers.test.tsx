/**
 * Subagent tool-call timeline (#13628): `lastTool` is overwritten by every
 * `subagent_tool` frame, so the card used to show one tool name for a whole
 * run. `toolCalls` keeps the recent calls in order. These pin:
 *  - each call is listed once, in arrival order;
 *  - a gated call's second frame (same `tool_count`) updates the entry rather
 *    than listing the call twice;
 *  - the coalesced batch frame feeds the same timeline;
 *  - the list is capped, while `toolCount` keeps the true total;
 *  - a reconnect snapshot keeps the timeline the card already had;
 *  - a refinement (`is_update`) renames its call's row wherever it sits;
 *  - a finished call's result attaches to its row by id, survives a replay,
 *    and a status read fills the rows and adds, in order, the calls the card
 *    does not list.
 */
import { describe, it, expect, beforeEach } from 'vitest'
import { createTestStore } from './helpers'
import { setActiveSlot, sseSubagentSpawn, sseSubagentTool, sseSubagentBatchUpdate, sseSubagentSnapshot, sseSubagentToolResult, fillSubagentToolCalls } from '../store/chatSlice'

// Mirrors SUBAGENT_TOOL_CALLS_CAP in the subagent reducer module. Tests outside
// src/store may import the store only through the chatSlice facade, whose
// export list is pinned, so the number is restated here.
const SUBAGENT_TOOL_CALLS_CAP = 50

const ID = 'tl0001'

function setup() {
  const store = createTestStore()
  const slot = 'chat-tool-timeline'
  store.dispatch(setActiveSlot(slot))
  store.dispatch(sseSubagentSpawn({ slot, id: ID, task: 't', agent: 'kirocrew' }))
  return { store, slot }
}
const sub = (store: ReturnType<typeof createTestStore>) => store.getState().chat.subagents[ID]
const tools = (store: ReturnType<typeof createTestStore>) => (sub(store).toolCalls ?? []).map(c => c.tool)

describe('subagent tool-call timeline', () => {
  it('lists every call in arrival order instead of only the last one', () => {
    const { store, slot } = setup()
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'Running: ls', tool_count: 1 }))
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'Reading src/a.ts', tool_count: 2 }))
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'Running: npm test', tool_count: 3 }))
    expect(tools(store)).toEqual(['Running: ls', 'Reading src/a.ts', 'Running: npm test'])
    expect(sub(store).lastTool).toBe('Running: npm test')
  })

  it('a gated call sending a second frame with the same tool_count is listed once', () => {
    const { store, slot } = setup()
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'Terminal', tool_count: 1 }))
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'Running: git status', tool_count: 1 }))
    expect(tools(store)).toEqual(['Running: git status'])
  })

  it('frames without tool_count but with new titles are each listed', () => {
    const { store, slot } = setup()
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'a' }))
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'b' }))
    expect(tools(store)).toEqual(['a', 'b'])
  })

  it('a native card re-sending the same status without a count is listed once', () => {
    // `_native_subagent_sync` re-broadcasts an unchanged status on every
    // list_update, with no tool_count.
    const { store, slot } = setup()
    for (let i = 0; i < 5; i++) store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'Reading files' }))
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'Running tests' }))
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'Running tests' }))
    expect(tools(store)).toEqual(['Reading files', 'Running tests'])
  })

  it('a counted frame with a repeated title is a new call', () => {
    const { store, slot } = setup()
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'Running: npm test', tool_count: 1 }))
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'Running: npm test', tool_count: 2 }))
    expect(tools(store)).toEqual(['Running: npm test', 'Running: npm test'])
  })

  it('the two frames of one gated call share a tool_call_id and are listed once', () => {
    const { store, slot } = setup()
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'Terminal', tool_count: 1, tool_call_id: 'c1' }))
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'Running: git status', tool_count: 1, tool_call_id: 'c1' }))
    expect(tools(store)).toEqual(['Running: git status'])
  })

  it('a child permission request with an unmoved count but a new id is a new call', () => {
    // run.py counts a backend child's request only at approval, so its frame
    // repeats the parent's tool_count; it must not overwrite the parent's call.
    const { store, slot } = setup()
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'spawn child', tool_count: 1, tool_call_id: 'p1' }))
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'child: Running: rm x', tool_count: 1, tool_call_id: 'k1' }))
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'child: Running: rm y', tool_count: 1, tool_call_id: 'k2' }))
    expect(tools(store)).toEqual(['spawn child', 'child: Running: rm x', 'child: Running: rm y'])
  })

  it('the coalesced batch frame feeds the same timeline', () => {
    const { store, slot } = setup()
    store.dispatch(sseSubagentBatchUpdate({ updates: [{ id: ID, slot, tool: 'x', tool_count: 1 }] }))
    // Coalescing dropped calls 2..4; only the latest reached the client.
    store.dispatch(sseSubagentBatchUpdate({ updates: [{ id: ID, slot, tool: 'y', tool_count: 5 }] }))
    expect(tools(store)).toEqual(['x', 'y'])
    expect(sub(store).toolCount).toBe(5)
  })

  it('caps the list while toolCount keeps the true total', () => {
    const { store, slot } = setup()
    const n = SUBAGENT_TOOL_CALLS_CAP + 7
    for (let i = 1; i <= n; i++) store.dispatch(sseSubagentTool({ slot, id: ID, tool: `t${i}`, tool_count: i }))
    const list = tools(store)
    expect(list).toHaveLength(SUBAGENT_TOOL_CALLS_CAP)
    expect(list[0]).toBe('t8')
    expect(list[list.length - 1]).toBe(`t${n}`)
    expect(sub(store).toolCount).toBe(n)
  })

  it('a reconnect snapshot keeps the timeline the card already had', () => {
    const { store, slot } = setup()
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'a', tool_count: 1 }))
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'b', tool_count: 2 }))
    store.dispatch(sseSubagentSnapshot({ id: ID, slot, task: 't', agent: 'kirocrew', streaming: '', last_tool: 'b', started: 1, tool_count: 2 }))
    expect(tools(store)).toEqual(['a', 'b'])
  })

  it('an id-bearing frame after a replay-seeded row is listed as its own call', () => {
    // The replay seeds one row with no id; a child's request then arrives with
    // an id and the same tool_count, so the count alone would merge it.
    const store = createTestStore()
    const slot = 'chat-tool-timeline'
    store.dispatch(setActiveSlot(slot))
    store.dispatch(sseSubagentSnapshot({ id: ID, slot, task: 't', agent: 'kirocrew', streaming: '', last_tool: 'spawn child', started: 1, tool_count: 1 }))
    expect(tools(store)).toEqual(['spawn child'])
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'child: Running: rm x', tool_count: 1, tool_call_id: 'k1' }))
    expect(tools(store)).toEqual(['spawn child', 'child: Running: rm x'])
  })
})

// claude-agent-acp names a call before its input streamed ("Read File") and sends
// the real title in a tool_call_update; the run loop relays it as a frame marked
// `is_update`, with the call's id and an unmoved count.
describe('subagent tool-call refinement', () => {
  it('renames the newest call in place and updates lastTool', () => {
    const { store, slot } = setup()
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'Read File', tool_count: 1, tool_call_id: 'r1' }))
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'Read /work/a.png', tool_count: 1, tool_call_id: 'r1', is_update: true }))
    expect(sub(store).toolCalls).toEqual([{ tool: 'Read /work/a.png', id: 'r1' }])
    expect(sub(store).lastTool).toBe('Read /work/a.png')
    expect(sub(store).toolCount).toBe(1)
  })

  it('renames an earlier call where it sits and leaves lastTool on the newest', () => {
    // Two children's calls interleave, so a refinement can name a call that is no
    // longer the newest; without the mark it would be listed a second time.
    const { store, slot } = setup()
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'Terminal', tool_count: 1, tool_call_id: 'b1' }))
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'Edit', tool_count: 2, tool_call_id: 'e1' }))
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'touch made.txt', tool_count: 2, tool_call_id: 'b1', is_update: true }))
    expect(tools(store)).toEqual(['touch made.txt', 'Edit'])
    expect(sub(store).lastTool).toBe('Edit')
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'Edit note.txt', tool_count: 2, tool_call_id: 'e1', is_update: true }))
    expect(tools(store)).toEqual(['touch made.txt', 'Edit note.txt'])
    expect(sub(store).lastTool).toBe('Edit note.txt')
  })

  it('an unmarked frame naming an earlier call is still listed as a call, as before', () => {
    const { store, slot } = setup()
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'a', tool_count: 1, tool_call_id: 'c1' }))
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'b', tool_count: 2, tool_call_id: 'c2' }))
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'a again', tool_count: 2, tool_call_id: 'c1' }))
    expect(tools(store)).toEqual(['a', 'b', 'a again'])
  })

  it('a refinement of a call this client never listed is recorded as that call', () => {
    // Above the coalescing threshold the call's own frame can be merged into its
    // refinement, so the refinement is the first this client hears of the call.
    const { store, slot } = setup()
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'Terminal', tool_count: 1, tool_call_id: 'b1' }))
    store.dispatch(sseSubagentBatchUpdate({ updates: [{ id: ID, slot, tool: 'Read /work/a.png', tool_count: 2, tool_call_id: 'r1', is_update: true }] }))
    expect(tools(store)).toEqual(['Terminal', 'Read /work/a.png'])
    expect(sub(store).lastTool).toBe('Read /work/a.png')
    expect(sub(store).toolCount).toBe(2)
  })

  it("an unlisted older call's refinement is listed before the newest call", () => {
    // Coalesced: c1's own frame was merged away, then c2, then c1's refinement.
    const { store, slot } = setup()
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'Terminal', tool_count: 2, tool_call_id: 'c2' }))
    store.dispatch(sseSubagentBatchUpdate({ updates: [{ id: ID, slot, tool: 'Read /work/a.png', tool_count: 2, tool_call_id: 'c1', is_update: true }] }))
    expect(tools(store)).toEqual(['Read /work/a.png', 'Terminal'])
    expect(sub(store).lastTool).toBe('Terminal')
  })

  it('the coalesced batch frame renames an earlier call where it sits', () => {
    const { store, slot } = setup()
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'Task', tool_count: 1, tool_call_id: 'a1' }))
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'SubagentHandback', tool_count: 2, tool_call_id: 'k1' }))
    store.dispatch(sseSubagentBatchUpdate({ updates: [{ id: ID, slot, tool: 'say pong', tool_count: 2, tool_call_id: 'a1', is_update: true }] }))
    expect(tools(store)).toEqual(['say pong', 'SubagentHandback'])
    expect(sub(store).lastTool).toBe('SubagentHandback')
  })
})

// A managed run sends `subagent_tool_result` when a call finishes, carrying the
// id its `subagent_tool` frame named; the run's status read returns the same
// records, with each call's title, as `tool_calls`.
describe('subagent tool-call results', () => {
  beforeEach(() => {
    // A tree without these actions fails each test here, on an assertion.
    expect(sseSubagentToolResult).toBeTypeOf('function')
    expect(fillSubagentToolCalls).toBeTypeOf('function')
  })

  it('attaches a finished call to the row its id names and drops one naming no row', () => {
    const { store, slot } = setup()
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'Read file', tool_count: 1, tool_call_id: 'c1' }))
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'Run tests', tool_count: 2, tool_call_id: 'c2' }))
    store.dispatch(sseSubagentToolResult({ slot, id: ID, tool_call_id: 'c1', input: '{"path":"a"}', output: 'text', status: 'completed', duration_ms: 120 }))
    store.dispatch(sseSubagentToolResult({ slot, id: ID, tool_call_id: 'gone', output: 'x', status: 'failed', duration_ms: 1 }))
    expect(sub(store).toolCalls).toEqual([
      { tool: 'Read file', id: 'c1', input: '{"path":"a"}', output: 'text', status: 'completed', durationMs: 120 },
      { tool: 'Run tests', id: 'c2' },
    ])
  })

  it('a result for a card the store does not hold creates none', () => {
    const { store, slot } = setup()
    store.dispatch(sseSubagentToolResult({ slot, id: 'tl0002', tool_call_id: 'c1', status: 'completed', duration_ms: 3 }))
    expect(store.getState().chat.subagents.tl0002).toBeUndefined()
  })

  it('a reconnect snapshot keeps the results its rows hold', () => {
    const { store, slot } = setup()
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'a', tool_count: 1, tool_call_id: 'c1' }))
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'b', tool_count: 2, tool_call_id: 'c2' }))
    store.dispatch(sseSubagentToolResult({ slot, id: ID, tool_call_id: 'c2', output: 'done', status: 'failed', duration_ms: 9 }))
    store.dispatch(sseSubagentSnapshot({ id: ID, slot, task: 't', agent: 'kirocrew', streaming: '', last_tool: 'b', last_tool_call_id: 'c2', started: 1, tool_count: 2 }))
    expect(sub(store).toolCalls).toEqual([
      { tool: 'a', id: 'c1' },
      { tool: 'b', id: 'c2', output: 'done', status: 'failed', durationMs: 9 },
    ])
  })

  it('a status read lists its calls on a card with none', () => {
    const { store, slot } = setup()
    store.dispatch(fillSubagentToolCalls({ slot, id: ID, calls: [
      { tool_call_id: 'c1', tool: 'Read file', output: 'text', status: 'completed', duration_ms: 5 },
      // A record with no title has no row to draw.
      { tool_call_id: 'c2', status: 'completed', duration_ms: 1 },
    ] }))
    expect(sub(store).toolCalls).toEqual([
      { tool: 'Read file', id: 'c1', output: 'text', status: 'completed', durationMs: 5 },
    ])
  })

  it('a status read fills the listed rows by id and lists an earlier call before them', () => {
    const { store, slot } = setup()
    store.dispatch(sseSubagentTool({ slot, id: ID, tool: 'Read file', tool_count: 1, tool_call_id: 'c1' }))
    store.dispatch(fillSubagentToolCalls({ slot, id: ID, calls: [
      { tool_call_id: 'c0', tool: 'Older call', status: 'completed', duration_ms: 2 },
      // With no id it could be a row the card already lists, so it adds none.
      { tool: 'No id', status: 'completed', duration_ms: 3 },
      { tool_call_id: 'c1', tool: 'Read file', input: 'a.txt', status: 'refused', duration_ms: 4 },
    ] }))
    expect(sub(store).toolCalls).toEqual([
      { tool: 'Older call', id: 'c0', status: 'completed', durationMs: 2 },
      { tool: 'Read file', id: 'c1', input: 'a.txt', status: 'refused', durationMs: 4 },
    ])
  })

  it('a status read adds the calls a reloaded card does not list, in order', () => {
    const slot = 'chat-tool-timeline'
    const records = [
      { tool_call_id: 'c1', tool: 'Read file', output: 'a', status: 'completed', duration_ms: 1 },
      { tool_call_id: 'c2', tool: 'Edit file', output: 'b', status: 'failed', duration_ms: 2 },
      { tool_call_id: 'c3', tool: 'Run tests', output: 'c', status: 'completed', duration_ms: 3 },
    ]
    const filled = [
      { tool: 'Read file', id: 'c1', output: 'a', status: 'completed', durationMs: 1 },
      { tool: 'Edit file', id: 'c2', output: 'b', status: 'failed', durationMs: 2 },
      { tool: 'Run tests', id: 'c3', output: 'c', status: 'completed', durationMs: 3 },
    ]
    // A reload during the run seeds the card with its latest call only.
    const reloaded = () => {
      const store = createTestStore()
      store.dispatch(setActiveSlot(slot))
      store.dispatch(sseSubagentSnapshot({ id: ID, slot, task: 't', agent: 'kirocrew', streaming: '', last_tool: 'Run tests', last_tool_call_id: 'c3', started: 1, tool_count: 3 }))
      return store
    }
    const store = reloaded()
    store.dispatch(fillSubagentToolCalls({ slot, id: ID, calls: records }))
    expect(sub(store).toolCalls).toEqual(filled)

    // A row no record names, the call still running, keeps its place.
    const running = reloaded()
    running.dispatch(sseSubagentTool({ slot, id: ID, tool: 'Grep', tool_count: 4, tool_call_id: 'c4' }))
    running.dispatch(fillSubagentToolCalls({ slot, id: ID, calls: records }))
    expect(sub(running).toolCalls).toEqual([...filled, { tool: 'Grep', id: 'c4' }])
  })
})
