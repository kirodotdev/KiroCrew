// A link that opens a Bot's chat at one message does not read the messages after it.
// The pane stands at its bottom, where every chat opens, until the jump moves it: the
// caught-up marker waits for the place where the jump ends.
//
// happy-dom has no layout, so rects are hand-set on the rows the pane renders,
// and frames are queued by hand (as ChatPane.quoteJump.test.tsx does).

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, act, waitFor } from '@testing-library/react'
import type { RootState } from '../store'
import { useState } from 'react'
import { flushSync } from 'react-dom'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0 }),
    chatHistory: vi.fn().mockResolvedValue({ sessions: [] }),
    models: vi.fn().mockResolvedValue([]),
    agents: vi.fn().mockResolvedValue([]),
    agentDetail: vi.fn().mockResolvedValue({}),
    workspaces: vi.fn().mockResolvedValue({ workspaces: [] }),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
  },
  SEARCH_MIN_CHARS: 2,
}))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: 'default' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span> }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import ChatPane from '../components/ChatPane'
import { api } from '../api/client'
import { captureMockDefaults } from './mockDefaults'
import { modelsDegraded } from '../providers/modelListHealth'
import { requestMessageJump } from '../lib/pendingMessageJump'
import { loadSeenTail, saveSeenTail } from '../chat-core/transcript/caughtUpMarker'
import type { ChatMessage } from '../types'

const SLOT = 'member-radar'
const at = (s: number) => `2026-10-10T06:00:0${s}+00:00`
const row = (n: number, role = 'assistant'): ChatMessage => ({ role, content: `row ${n}`, cls: '', ts: at(n), meta: { mid: `m${n}` } })
/** Read up to row 2; rows 3 and 4 came while nobody looked. */
const ROWS = [row(0, 'user'), row(1), row(2, 'user'), row(3), row(4)]
const SEEN = 'm:m2', NEWEST = 'm:m4'

function renderPane(messages: ChatMessage[], foldBefore?: string, older = false, covered = false) {
  const page = { messages, running: false, has_more: older, next_before: older ? 50 : 0, total: messages.length }
  // An older page stays on its way.
  vi.mocked(api.chatSlotDetail).mockImplementation(((_slot: string, _limit: number, before?: number) => (before ? new Promise(() => {}) : Promise.resolve(page))) as never)
  const store = configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        status: null, connected: true,
        slots: [{ key: SLOT, messages: 0, running: false, mode: '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined }],
        slotsLoaded: true,
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
    } as Partial<RootState>,
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  let show = (_: boolean) => {}
  const Pane = () => {
    const [shown, setShown] = useState(!covered)
    show = setShown
    return <ChatPane slotKey={SLOT} foldBefore={foldBefore} crewmate={{ name: 'Radar' }} crewmateShown={shown} />
  }
  const view = render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <ThemeProvider>
          <MemoryRouter>
            <Pane />
          </MemoryRouter>
        </ThemeProvider>
      </QueryClientProvider>
    </Provider>,
  )
  return { ...view, uncover: () => show(true) }
}

/** The pane's first mount reads the model list; the mocked empty answer flips
 *  the module-level degraded flag and re-renders the pane. Wait for it, and for
 *  the reads queued behind it, so no update lands outside act. */
async function renderSettledPane(messages: ChatMessage[], foldBefore?: string, older = false, covered = false) {
  const view = renderPane(messages, foldBefore, older, covered)
  await waitFor(() => expect(modelsDegraded('acp')).toBe(true))
  await act(async () => { await Promise.resolve() })
  return view
}

const rect = (top: number, height: number): DOMRect => ({
  top, bottom: top + height, left: 0, right: 0, width: 0, height, x: 0, y: top, toJSON: () => ({}),
}) as DOMRect

function setRect(el: Element, top: number, height: number) {
  Object.defineProperty(el, 'getBoundingClientRect', { configurable: true, value: () => rect(top, height) })
}

const VIEW_H = 400, CONTENT_H = 3000, BOTTOM = CONTENT_H - VIEW_H

/** Rows 100 px tall, the newest at the end of the content, the pane at its bottom. */
function layOut(container: HTMLElement) {
  const scroller = container.querySelector('.chat-container') as HTMLElement
  setRect(scroller, 0, VIEW_H)
  let scrollTop = BOTTOM
  Object.defineProperties(scroller, {
    clientHeight: { configurable: true, get: () => VIEW_H },
    scrollHeight: { configurable: true, get: () => CONTENT_H },
    scrollTop: { configurable: true, get: () => scrollTop, set: (v: number) => { scrollTop = Math.max(0, Math.min(BOTTOM, v)) } },
  })
  const rows = Array.from(container.querySelectorAll('[data-display-index]'))
  rows.forEach((el, i) => {
    const top = i === rows.length - 1 ? CONTENT_H - 100 : i * 500
    Object.defineProperty(el, 'getBoundingClientRect', { configurable: true, value: () => rect(top - scrollTop, 100) })
  })
  return { scroller, get scrollTop() { return scrollTop } }
}

interface QueuedFrame { id: number; cb: FrameRequestCallback }
let frames: QueuedFrame[] = []
let nextId = 1
let clock = 0
let originalRaf: typeof requestAnimationFrame
let originalCancel: typeof cancelAnimationFrame
let nowSpy: ReturnType<typeof vi.spyOn>

/** Run every queued frame at `at` ms, and any frame those queue, up to a bound. */
function flushFrames(at: number) {
  clock = at
  for (let round = 0; round < 50 && frames.length; round++) {
    const pending = frames.splice(0)
    act(() => { pending.forEach(f => f.cb(at)) })
  }
}

/** The glide travels, then its place holds still for its quiet window: it is over. */
const settle = () => { flushFrames(5000); flushFrames(6000); expect(frames).toHaveLength(0) }

const restoreApiDefaults = captureMockDefaults(api)

beforeEach(() => {
  vi.clearAllMocks()
  restoreApiDefaults()
  localStorage.clear()
  frames = []
  nextId = 1
  clock = 0
  originalRaf = globalThis.requestAnimationFrame
  originalCancel = globalThis.cancelAnimationFrame
  globalThis.requestAnimationFrame = ((cb: FrameRequestCallback) => { const id = nextId++; frames.push({ id, cb }); return id }) as typeof requestAnimationFrame
  globalThis.cancelAnimationFrame = ((id: number) => { frames = frames.filter(f => f.id !== id) }) as typeof cancelAnimationFrame
  nowSpy = vi.spyOn(performance, 'now').mockImplementation(() => clock)
})

afterEach(() => {
  nowSpy.mockRestore()
  globalThis.requestAnimationFrame = originalRaf
  globalThis.cancelAnimationFrame = originalCancel
})

describe("a jump to one message and the Bot chat's caught-up marker", () => {
  it.each([
    ['a row on hand', undefined],
    ['a row in the closed fold of the earlier conversation', at(2)],
  ])('keeps the newer replies unread: %s', async (_, foldBefore) => {
    saveSeenTail(SLOT, SEEN)
    requestMessageJump({ slotKey: SLOT, ts: at(1), mid: 'm1' })
    const { container } = await renderSettledPane(ROWS, foldBefore)
    const geom = layOut(container)
    expect(loadSeenTail(SLOT)).toBe(SEEN)
    settle()
    expect(geom.scrollTop).toBeLessThan(BOTTOM - 1000)
    expect(loadSeenTail(SLOT)).toBe(SEEN)
  })

  it.each([
    ['ends at the bottom all the same', { ts: at(4), mid: 'm4' }],
    ['finds no such row', { ts: at(9), mid: 'gone' }],
  ])('reads them when the jump %s', async (_, to) => {
    saveSeenTail(SLOT, SEEN)
    requestMessageJump({ slotKey: SLOT, ...to })
    const { container } = await renderSettledPane(ROWS)
    const geom = layOut(container)
    settle()
    expect(geom.scrollTop).toBe(BOTTOM)
    expect(loadSeenTail(SLOT)).toBe(NEWEST)
  })

  it('keeps them unread while older pages load for the row, and until it lands', async () => {
    saveSeenTail(SLOT, SEEN)
    requestMessageJump({ slotKey: SLOT, ts: at(1), mid: 'm1' })
    const { container } = await renderSettledPane(ROWS.slice(2), undefined, true)
    const detail = vi.mocked(api.chatSlotDetail)
    expect(detail.mock.calls.map((c) => c[2])).toContain(50)
    layOut(container)
    expect(loadSeenTail(SLOT)).toBe(SEEN)
  })

  it.each([['with a jump', true, SEEN], ['alone', false, NEWEST]])('a covered chat that comes back %s', async (_, jumps, marker) => {
    saveSeenTail(SLOT, SEEN)
    const pane = await renderSettledPane(ROWS, undefined, false, true)
    expect(loadSeenTail(SLOT)).toBe(SEEN)
    // One press closes what covers the chat and asks for the jump: one commit.
    act(() => { flushSync(() => { if (jumps) requestMessageJump({ slotKey: SLOT, ts: at(1), mid: 'm1' }); pane.uncover() }) })
    layOut(pane.container)
    settle()
    expect(loadSeenTail(SLOT)).toBe(marker)
  })

  it("reads them for a jump to the chat's end", async () => {
    saveSeenTail(SLOT, SEEN)
    requestMessageJump({ slotKey: SLOT, ts: '' })
    await renderSettledPane(ROWS)
    expect(loadSeenTail(SLOT)).toBe(NEWEST)
  })
})
