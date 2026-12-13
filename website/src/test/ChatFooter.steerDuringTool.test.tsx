/**
 * A turn already inside a long tool call when the view opens it (a switch, a
 * reload) reads `streaming` from the opened page unless the page says the call
 * is still running. The person's mid-turn message is then the first thing that
 * moves the transcript, which arms the stall watch for a turn the view opened
 * running, so the footer said "No new output for a while" STALL_MS after the
 * message although the call had not returned. Frames are replayed through the
 * real reducers and the real footer renders from the store, as ChatPage reads it.
 */
import { describe, it, expect, vi, beforeEach, onTestFinished } from 'vitest'
import { render, screen, act } from '@testing-library/react'
import { Provider, useSelector } from 'react-redux'
import { configureStore } from '@reduxjs/toolkit'

type Row = { role: string; content: string; cls: string; ts?: string; meta?: Record<string, unknown> }
let PAGES: Record<string, Row[]> = {}

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn((slot: string) => {
      const messages = [...(PAGES[slot] ?? [])]
      return Promise.resolve({ key: slot, messages, has_more: false, next_before: 0, total: messages.length, running: true, queue: [] })
    }),
  },
}))

import chatReducer, { appendMessage, appendSlotMessage, selectSlotToolLog, setActiveSlot, refreshSlot, sseChatMessage, sseToolActivity, sseToolResult, switchSlot } from '../store/chatSlice'
import ChatFooter, { STALL_MS, allToolCallsReturned, transcriptActivityKey, turnSentHere } from '../pages/chat/ChatFooter'

const A = 'slot-a'
const B = 'slot-b'
const TS = '2026-12-07T12:00:00.000Z'
const USER: Row = { role: 'user', content: 'run the build', cls: 'msg msg-u', ts: TS, meta: { mid: 'u1' } }
const TOOL: Row = { role: 'tool', content: 'npm run build', cls: 'msg msg-t', ts: TS, meta: { mid: 't1', tool_call_id: 'c1' } }
const TOOL_DONE: Row = { ...TOOL, meta: { ...TOOL.meta, done: true } }
/** A message the person typed into the running turn before the view opened the page. */
const STEERED: Row = { role: 'user', content: 'check the lint step too', cls: 'msg msg-u', ts: TS, meta: { mid: 'm1', steer: true, steerState: 'written' } }

const makeStore = () => configureStore({
  reducer: { chat: chatReducer },
  middleware: getDefault => getDefault({ immutableCheck: false, serializableCheck: false }),
})
type Store = ReturnType<typeof makeStore>
type State = ReturnType<Store['getState']>

/** The inputs ChatPage hands the footer, read from the store the way it reads them. */
function footerInputs(s: State) {
  const c = s.chat
  return {
    running: c.slotRunning,
    state: c.slotState,
    lastRole: c.messages.at(-1)?.role ?? '',
    activityKey: transcriptActivityKey(c.messages),
    sentHere: turnSentHere(c.messages),
    toolsReturned: allToolCallsReturned(selectSlotToolLog(s as never, c.activeSlot)),
  }
}

function Footer() {
  const p = JSON.parse(useSelector((s: State) => JSON.stringify(footerInputs(s)))) as ReturnType<typeof footerInputs>
  return <ChatFooter {...p} stopping={false} browserSessionKey={A} />
}

/** The person's mid-turn message: the optimistic row, then its `steer_push` echo. */
function steer(store: Store) {
  act(() => {
    store.dispatch(appendMessage({ role: 'user', content: 'also run the tests', cls: 'msg msg-u', ts: TS, meta: { steer: true, optimistic: true, sendId: 's1' } }))
    store.dispatch(appendSlotMessage({ slot: A, message: { role: 'user', content: 'also run the tests', cls: 'msg msg-u', ts: TS, meta: { steer: true, sendId: 's1', steerState: 'written', mid: 'm2' } } }))
  })
}

function watch(store: Store) {
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-12-07T12:05:00Z'))
  onTestFinished(() => { vi.useRealTimers() })
  render(<Provider store={store}><Footer /></Provider>)
  // The view holds still for a while before the person types.
  act(() => { vi.advanceTimersByTime(STALL_MS * 2) })
  expect(screen.queryByTestId('chat-footer-stall')).toBeNull()
}

const quietFor = (ms: number) => act(() => { vi.advanceTimersByTime(ms) })

describe('stall notice after a mid-turn message into a running tool call', () => {
  beforeEach(() => { PAGES = {} })

  it('stays off for a call still running when the view opened the session', async () => {
    const store = makeStore()
    PAGES[A] = [USER, TOOL]
    await store.dispatch(switchSlot(A))
    watch(store)
    steer(store)
    quietFor(STALL_MS + 1000)
    expect(screen.queryByTestId('chat-footer-stall')).toBeNull()
    expect(store.getState().chat.slotState).toBe('tool_running')
  })

  it('stays off after a switch back to a session whose call ran in the background', async () => {
    const store = makeStore()
    PAGES[A] = [USER]
    PAGES[B] = [{ role: 'user', content: 'b', cls: 'msg msg-u', ts: TS, meta: { mid: 'b1' } }]
    await store.dispatch(switchSlot(A))
    store.dispatch(sseChatMessage({ slot: A, role: 'user', content: USER.content, cls: USER.cls, ts: TS, meta: USER.meta }))
    await store.dispatch(switchSlot(B))
    // The call starts while A is off screen: its frames keep A's run entry and tool log.
    store.dispatch(sseToolActivity({ slot: A, tool: 'npm run build', kind: 'execute', purpose: '', input_preview: '', tool_call_id: 'c1' }))
    store.dispatch(sseChatMessage({ slot: A, role: 'tool', content: TOOL.content, cls: TOOL.cls, ts: TS, meta: TOOL.meta }))
    PAGES[A] = [USER, TOOL]
    await store.dispatch(switchSlot(A))
    watch(store)
    steer(store)
    quietFor(STALL_MS + 1000)
    expect(screen.queryByTestId('chat-footer-stall')).toBeNull()
    expect(store.getState().chat.slotState).toBe('tool_running')
  })

  it('stays off for a call watched live from its first frame', () => {
    const store = makeStore()
    store.dispatch(setActiveSlot(A))
    store.dispatch(sseChatMessage({ slot: A, role: 'user', content: USER.content, cls: USER.cls, ts: TS, meta: USER.meta }))
    store.dispatch(sseToolActivity({ slot: A, tool: 'npm run build', kind: 'execute', purpose: '', input_preview: '', tool_call_id: 'c1' }))
    store.dispatch(sseChatMessage({ slot: A, role: 'tool', content: TOOL.content, cls: TOOL.cls, ts: TS, meta: TOOL.meta }))
    watch(store)
    steer(store)
    quietFor(STALL_MS + 1000)
    expect(screen.queryByTestId('chat-footer-stall')).toBeNull()
  })

  it('still appears STALL_MS after the message when the opened call had returned', async () => {
    const store = makeStore()
    PAGES[A] = [USER, TOOL_DONE]
    await store.dispatch(switchSlot(A))
    expect(store.getState().chat.slotState).toBe('streaming')
    watch(store)
    steer(store)
    quietFor(STALL_MS - 1000)
    expect(screen.queryByTestId('chat-footer-stall')).toBeNull()
    quietFor(1000)
    expect(screen.getByTestId('chat-footer-stall')).toBeTruthy()
  })

  it('reads streaming for an opened turn whose newest row is text after the call', async () => {
    const store = makeStore()
    PAGES[A] = [USER, TOOL, { role: 'assistant', content: 'Built.', cls: 'msg msg-a', ts: TS, meta: { mid: 'a1' } }]
    await store.dispatch(switchSlot(A))
    expect(store.getState().chat.slotState).toBe('streaming')
  })

  it('hands the quiet back to the model once the opened call returns', async () => {
    const store = makeStore()
    PAGES[A] = [USER, TOOL]
    await store.dispatch(switchSlot(A))
    watch(store)
    steer(store)
    quietFor(STALL_MS + 1000)
    expect(screen.queryByTestId('chat-footer-stall')).toBeNull()
    act(() => { store.dispatch(sseToolResult({ slot: A, output: 'built', tool_call_id: 'c1' })) })
    expect(store.getState().chat.slotState).toBe('streaming')
    quietFor(STALL_MS - 1000)
    expect(screen.queryByTestId('chat-footer-stall')).toBeNull()
    quietFor(2000)
    expect(screen.getByTestId('chat-footer-stall')).toBeTruthy()
  })

  it('stays off while a second opened call still runs after the first returned', async () => {
    const store = makeStore()
    PAGES[A] = [USER, TOOL, { ...TOOL, content: 'npm run lint', meta: { mid: 't2', tool_call_id: 'c2' } }]
    await store.dispatch(switchSlot(A))
    watch(store)
    steer(store)
    act(() => { store.dispatch(sseToolResult({ slot: A, output: 'built', tool_call_id: 'c1' })) })
    quietFor(STALL_MS + 1000)
    expect(screen.queryByTestId('chat-footer-stall')).toBeNull()
    expect(store.getState().chat.slotState).toBe('tool_running')
  })

  it('stays off when the opened page already ends in a mid-turn message after the running call', async () => {
    const store = makeStore()
    PAGES[A] = [USER, TOOL, STEERED]
    await store.dispatch(switchSlot(A))
    expect(store.getState().chat.slotState).toBe('tool_running')
    watch(store)
    steer(store)
    quietFor(STALL_MS + 1000)
    expect(screen.queryByTestId('chat-footer-stall')).toBeNull()
  })

  it('hands the quiet back once the call before an opened mid-turn message returns', async () => {
    const store = makeStore()
    PAGES[A] = [USER, TOOL, STEERED]
    await store.dispatch(switchSlot(A))
    store.dispatch(sseToolResult({ slot: A, output: 'built', tool_call_id: 'c1' }))
    expect(store.getState().chat.slotState).toBe('streaming')
  })

  describe('a reconnect refresh after the call returned', () => {
    const STEER_ROW: Row = { role: 'user', content: 'also run the tests', cls: 'msg msg-u', ts: TS, meta: { mid: 'm2', steer: true, steerState: 'written' } }
    const refresh = (store: Store) => act(async () => { await store.dispatch(refreshSlot(A)) })

    it('hands the quiet back to the model when the page shows the opened call done', async () => {
      const store = makeStore()
      PAGES[A] = [USER, TOOL]
      await store.dispatch(switchSlot(A))
      watch(store)
      steer(store)
      PAGES[A] = [USER, TOOL_DONE, STEER_ROW]
      await refresh(store)
      expect(store.getState().chat.slotState).toBe('streaming')
      quietFor(STALL_MS + 1000)
      expect(screen.getByTestId('chat-footer-stall')).toBeTruthy()
    })

    it('keeps tool_running when the refreshed page still shows the call running', async () => {
      const store = makeStore()
      PAGES[A] = [USER, TOOL]
      await store.dispatch(switchSlot(A))
      watch(store)
      steer(store)
      PAGES[A] = [USER, TOOL, STEER_ROW]
      await refresh(store)
      expect(store.getState().chat.slotState).toBe('tool_running')
      quietFor(STALL_MS + 1000)
      expect(screen.queryByTestId('chat-footer-stall')).toBeNull()
    })

    it('leaves the state to the footer\'s log read for a call watched live', async () => {
      const store = makeStore()
      store.dispatch(setActiveSlot(A))
      store.dispatch(sseChatMessage({ slot: A, role: 'user', content: USER.content, cls: USER.cls, ts: TS, meta: USER.meta }))
      store.dispatch(sseToolActivity({ slot: A, tool: 'npm run build', kind: 'execute', purpose: '', input_preview: '', tool_call_id: 'c1' }))
      store.dispatch(sseChatMessage({ slot: A, role: 'tool', content: TOOL.content, cls: TOOL.cls, ts: TS, meta: TOOL.meta }))
      expect(store.getState().chat.slotState).toBe('tool_running')
      PAGES[A] = [USER, TOOL_DONE]
      await store.dispatch(refreshSlot(A))
      expect(store.getState().chat.slotState).toBe('tool_running')
    })
  })
})
