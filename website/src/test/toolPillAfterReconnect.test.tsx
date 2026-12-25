// A tool call that returned while the socket was down, in a turn that is still
// running: after the reconnect's transcript re-read the server row says the call
// is done, and its pill must stop reading as running. The `tool_result` frame is
// live only, so the tab's tool log never hears of the return.
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import { screen, act } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import ToolCallLine from '../pages/chat/ToolCallLine'
import { allToolCallsReturned } from '../pages/chat/ChatFooter'
import { refreshSlot, selectSlotToolLog, setActiveSlot, sseChatMessage, sseToolActivity, sseToolResult, switchSlot, warmSlotCache } from '../store/chatSlice'
import type { ChatMessage } from '../types'

if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver
}

const SLOT = 'S'
const TS = '2026-12-05T01:00:00.000Z'
let PAGE: Record<string, unknown>[] = []
let FAIL_NEXT_READ = false
/** Holds the next read open: `reached` fires when the read goes out, and the
 *  page is answered once `open` settles. */
let GATE: { reached: () => void; open: Promise<void> } | null = null

vi.mock('../api/client', async (importOriginal) => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      chatSlotDetail: vi.fn((slot: string) => {
        if (FAIL_NEXT_READ) {
          FAIL_NEXT_READ = false
          return Promise.reject(new TypeError('Failed to fetch'))
        }
        const page = { key: slot, messages: [...PAGE], has_more: false, next_before: 0, total: PAGE.length, running: true, queue: [] }
        const gate = GATE
        GATE = null
        if (!gate) return Promise.resolve(page)
        gate.reached()
        return gate.open.then(() => page)
      }),
    },
  }
})

afterEach(() => {
  vi.useRealTimers()
  FAIL_NEXT_READ = false
  GATE = null
})

beforeEach(() => {
  PAGE = []
})

const content = (id: string) => `🔧 Running: sleep 30 && echo ${id}`
const userRow = { role: 'user', content: 'go', cls: 'msg msg-u', ts: TS, meta: { mid: 'u1' } }
const toolRow = (id: string, meta: Record<string, unknown> = {}, mid = `m-${id}`) => ({
  role: 'tool', content: content(id), cls: '', ts: TS, meta: { mid, tool_call_id: id, ...meta },
})

/** A tab that watched `ids` start live: a user row, one tool row and one log entry per call. */
function watchedStore(ids: string[]) {
  const store = createTestStore()
  store.dispatch(setActiveSlot(SLOT))
  store.dispatch(sseChatMessage({ slot: SLOT, role: 'user', content: 'go', ts: TS, meta: { mid: 'u1' } }))
  for (const id of ids) {
    store.dispatch(sseChatMessage({ slot: SLOT, role: 'tool', content: content(id), ts: TS, meta: { mid: `m-${id}`, tool_call_id: id } }))
    store.dispatch(sseToolActivity({
      slot: SLOT, tool: `sleep 30 && echo ${id}`, kind: 'execute', purpose: '', input_preview: '', tool_call_id: id, is_shell: true,
    }))
  }
  return store
}

/** The shell pills' "Running" activity line, a minute into the call. */
function activityLines(store: ReturnType<typeof createTestStore>, rows: ChatMessage[], slot: string): number {
  vi.useFakeTimers()
  vi.setSystemTime(Date.now() + 60_000)
  const view = renderWithProviders(<>{rows.map(m => <ToolCallLine key={m.meta?.mid as string} message={m} running={true} slot={slot} />)}</>, { store })
  act(() => { vi.advanceTimersByTime(1_000) })
  const n = screen.queryAllByTestId('shell-activity').length
  view.unmount()
  vi.useRealTimers()
  return n
}

const toolRows = (rows: ChatMessage[]) => rows.filter(m => m.role === 'tool')

describe('tool pills after a reconnect re-read of a running turn', () => {
  it('control: a watched call that has not returned reads as running', () => {
    const store = watchedStore(['tc1'])
    expect(activityLines(store, toolRows(store.getState().chat.messages), SLOT)).toBe(1)
  })

  it('stops showing a call the server row says returned while the socket was down', async () => {
    const store = watchedStore(['tc1'])
    PAGE = [userRow, toolRow('tc1', { done: true, output: 'done' }), { role: 'assistant', content: 'finished', cls: 'msg msg-a', ts: TS, meta: { mid: 'a1' } }]
    await store.dispatch(refreshSlot(SLOT))
    expect(store.getState().chat.slotRunning).toBe(true)
    expect(activityLines(store, toolRows(store.getState().chat.messages), SLOT)).toBe(0)
  })

  it('settles only the calls the page marks done; a call still running keeps its line', async () => {
    const store = watchedStore(['tc1', 'tc2'])
    PAGE = [userRow, toolRow('tc1', { done: true, output: 'a' }), toolRow('tc2')]
    await store.dispatch(refreshSlot(SLOT))
    const rows = toolRows(store.getState().chat.messages)
    expect(rows).toHaveLength(2)
    expect(activityLines(store, rows, SLOT)).toBe(1)
  })

  it('a call that had streamed part of its output reads returned, so the footer may watch the quiet', async () => {
    const store = watchedStore(['tc1'])
    store.dispatch(sseToolResult({ slot: SLOT, tool_call_id: 'tc1', output: 'line 1\n', final: false }))
    expect(allToolCallsReturned(selectSlotToolLog(store.getState(), SLOT))).toBe(false)
    PAGE = [userRow, toolRow('tc1', { done: true, output: 'line 1\nline 2\n' })]
    await store.dispatch(refreshSlot(SLOT))
    expect(allToolCallsReturned(selectSlotToolLog(store.getState(), SLOT))).toBe(true)
    expect(activityLines(store, toolRows(store.getState().chat.messages), SLOT)).toBe(0)
  })

  it('a catch-up read that fails leaves the call to the next read, which settles it', async () => {
    const store = watchedStore(['tc1'])
    PAGE = [userRow, toolRow('tc1', { done: true, output: 'done' })]
    FAIL_NEXT_READ = true
    await store.dispatch(refreshSlot(SLOT))
    expect(activityLines(store, toolRows(store.getState().chat.messages), SLOT)).toBe(1)
    await store.dispatch(refreshSlot(SLOT))
    expect(activityLines(store, toolRows(store.getState().chat.messages), SLOT)).toBe(0)
  })

  it('a call that returned while this tab was on another chat settles when the tab switches back', async () => {
    const store = watchedStore(['tc1'])
    PAGE = []
    await store.dispatch(switchSlot('T'))
    PAGE = [userRow, toolRow('tc1', { done: true, output: 'done' })]
    await store.dispatch(switchSlot(SLOT))
    expect(store.getState().chat.activeSlot).toBe(SLOT)
    expect(activityLines(store, toolRows(store.getState().chat.messages), SLOT)).toBe(0)
  })

  it('a mounted background pane settles a call its reconnect warm read says returned', async () => {
    const store = watchedStore(['tc1'])
    PAGE = []
    await store.dispatch(switchSlot('T'))
    expect(allToolCallsReturned(selectSlotToolLog(store.getState(), SLOT))).toBe(false)
    PAGE = [userRow, toolRow('tc1', { done: true, output: 'done' })]
    await store.dispatch(warmSlotCache(SLOT))
    expect(store.getState().chat.activeSlot).toBe('T')
    expect(allToolCallsReturned(selectSlotToolLog(store.getState(), SLOT))).toBe(true)
  })

  it('a call a later backend session reissued while the read was out keeps running', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date(TS))
    const store = watchedStore(['tc1'])
    store.dispatch(sseToolResult({ slot: SLOT, tool_call_id: 'tc1', output: 'earlier session', final: true }))
    PAGE = [userRow, toolRow('tc1', { done: true, output: 'earlier session' })]
    let reached!: () => void
    let open!: () => void
    const readOut = new Promise<void>(r => { reached = r })
    GATE = { reached, open: new Promise<void>(r => { open = r }) }
    const refresh = store.dispatch(refreshSlot(SLOT))
    await readOut
    vi.setSystemTime(new Date(TS).getTime() + 5_000)
    store.dispatch(sseToolActivity({
      slot: SLOT, tool: 'sleep 30 && echo tc1', kind: 'execute', purpose: '', input_preview: '', tool_call_id: 'tc1', is_shell: true,
    }))
    open()
    await refresh
    expect(allToolCallsReturned(selectSlotToolLog(store.getState(), SLOT))).toBe(false)
  })

  it('a refinement of the call that lands while the read is out still lets the page settle it', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date(TS))
    const store = watchedStore(['tc1'])
    PAGE = [userRow, toolRow('tc1', { done: true, output: 'done' })]
    let reached!: () => void
    let open!: () => void
    const readOut = new Promise<void>(r => { reached = r })
    GATE = { reached, open: new Promise<void>(r => { open = r }) }
    const refresh = store.dispatch(refreshSlot(SLOT))
    await readOut
    vi.setSystemTime(new Date(TS).getTime() + 5_000)
    store.dispatch(sseToolActivity({
      slot: SLOT, tool: 'sleep 30 && echo tc1', kind: 'execute', purpose: 'wait', input_preview: 'sleep 30', tool_call_id: 'tc1', is_shell: true, is_update: true,
    }))
    open()
    await refresh
    expect(allToolCallsReturned(selectSlotToolLog(store.getState(), SLOT))).toBe(true)
  })

  it('an id an earlier backend session used keeps the current call running', async () => {
    const store = watchedStore(['tc1'])
    PAGE = [userRow, toolRow('tc1', { done: true, output: 'earlier session' }, 'm-old'), toolRow('tc1')]
    await store.dispatch(refreshSlot(SLOT))
    const current = toolRows(store.getState().chat.messages).filter(m => m.meta?.mid === 'm-tc1')
    expect(current).toHaveLength(1)
    expect(activityLines(store, current, SLOT)).toBe(1)
  })

  it.each([['open', true], ['open', false], ['background', true], ['background', false]])('a page read before a restored call\'s frame does not take it back (%s chat, final: %s)', async (where, final) => {
    const store = createTestStore()
    store.dispatch(setActiveSlot(where === 'open' ? SLOT : 'T'))
    const read = where === 'open' ? refreshSlot : warmSlotCache
    PAGE = [userRow, toolRow('tc1', { output: 'line 1\n' })]
    await store.dispatch(read(SLOT))
    let open!: () => void
    const readOut = new Promise<void>(reached => { GATE = { reached, open: new Promise<void>(r => { open = r }) } })
    const stale = store.dispatch(read(SLOT))
    await readOut
    store.dispatch(sseToolResult({ slot: SLOT, tool_call_id: 'tc1', output: 'line 1\nline 2\n', final }))
    open()
    await stale
    const { messages, slotMessages } = store.getState().chat
    const row = (where === 'open' ? messages : slotMessages[SLOT]).find(m => m.role === 'tool')
    expect(row?.meta?.output).toBe('line 1\nline 2\n')
    expect(!!row?.meta?.done).toBe(final)
  })
})
