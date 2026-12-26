import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

// The tool-row registry builds its IntersectionObserver when it is imported, and
// the shared setup's stub reports every row in view the moment it is observed. This
// file's observer reports nothing by itself, so each test says when the row crosses
// the line, the way scrolling does in a browser.
const io = vi.hoisted(() => {
  const callbacks: IntersectionObserverCallback[] = []
  class ControlledIntersectionObserver {
    constructor(cb: IntersectionObserverCallback) { callbacks.push(cb) }
    observe() {}
    unobserve() {}
    disconnect() {}
    takeRecords(): IntersectionObserverEntry[] { return [] }
  }
  ;(globalThis as unknown as { IntersectionObserver: unknown }).IntersectionObserver = ControlledIntersectionObserver
  if (typeof window !== 'undefined') {
    ;(window as unknown as { IntersectionObserver: unknown }).IntersectionObserver = ControlledIntersectionObserver
  }
  return {
    cross(target: Element, isIntersecting: boolean) {
      const entry = { target, isIntersecting } as unknown as IntersectionObserverEntry
      for (const cb of callbacks) cb([entry], {} as IntersectionObserver)
    },
  }
})

vi.mock('@radix-ui/react-dropdown-menu', async () => await import('./__mocks__/@radix-ui/react-dropdown-menu'))
vi.mock('@radix-ui/react-popover', async () => await import('./__mocks__/@radix-ui/react-popover'))
vi.mock('../pierre', async () => {
  const actual = await vi.importActual<typeof import('../pierre')>('../pierre')
  const { PlainCodeFallback } = await vi.importActual<typeof import('../pierre/PlainCodeFallback')>('../pierre/PlainCodeFallback')
  return { ...actual, PierreCode: ({ file }: { file: { contents: string } }) => <PlainCodeFallback text={file.contents} /> }
})
vi.mock('../api/client', () => {
  class MockApiError extends Error {
    readonly status: number
    constructor(status: number, message: string) {
      super(message)
      this.name = 'ApiError'
      this.status = status
    }
  }
  return {
    api: {
      resolveApproval: vi.fn(() => Promise.resolve({})),
      approveChatSlot: vi.fn(() => Promise.resolve({})),
      decideApproval: vi.fn(() => Promise.resolve({})),
      spawnList: vi.fn(() => Promise.resolve({ agents: [] })),
      sharedCrewCapabilities: vi.fn(() => Promise.resolve(null)),
      sharedCrewMode: vi.fn(() => Promise.resolve(null)),
      sharedCrewPeople: vi.fn(() => Promise.resolve(null)),
      sharedCrewViewer: vi.fn(() => Promise.resolve(null)),
    },
    ApiError: MockApiError,
  }
})

import { act, screen } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import ChatInput from '../components/ChatInput'
import { registerToolPill } from '../store/toolPillRegistry'
import type { RootState } from '../store'

const defaultProps = { value: '', onChange: vi.fn(), onSend: vi.fn() }

// A security-rule override card whose tool row is `tc-1`.
function stateWithOverrideCard(meta: Record<string, unknown> = {}): Partial<RootState> {
  return {
    chat: {
      activeSlot: 'slot-1',
      messages: [
        { role: 'user', content: 'prepare the build output' },
        { role: 'tool', content: 'Tool: Running: chmod -R 777 build/output', meta: { tool_call_id: 'tc-1' } },
        {
          role: 'permission',
          content: 'Running: chmod -R 777 build/output',
          meta: {
            approval_id: 'ap-1',
            mid: 'mid-1',
            request_id: 'req-1',
            tool_input: '{"command":"chmod -R 777 build/output"}',
            tool_title: 'Running: chmod -R 777 build/output',
            is_shell: '1',
            tool_call_id: 'tc-1',
            deny_override_rule: 'chmod 777.*',
            deny_override_reason: 'Blocked by security policy: chmod 777.*',
            deny_override_command: 'chmod -R 777 build/output',
            ...meta,
          },
        },
      ],
      toolLog: [],
      slotStatusDetail: {},
    } as unknown as RootState['chat'],
    dashboard: {
      slots: [{ key: 'slot-1', messages: 2, running: true, pending_approval: true, waiting_for_input: false, last_activity_ts: undefined }],
      approvalMode: 'yolo',
      connected: true,
      channelTrusted: false,
      refreshTrigger: 0,
      unreadSlots: [],
      updateProgress: null,
    } as unknown as RootState['dashboard'],
  }
}

/** The dock's ghost state: the bar offers to show the pending call in the chat. */
const ghostShown = () => screen.queryByRole('button', { name: 'Show pending tool call in chat' }) !== null

/** A chat pane as the page lays it out: the transcript scroller with the composer
 *  dock (where ChatInput renders) beside it. The scroller is 500 px wide with a
 *  15 px scrollbar on its right edge, keeps 336 px of bottom padding for the dock
 *  and shows 400 px of 2000 px of rows, at the bottom unless told otherwise. */
function mountPane(scrollTop = 1600) {
  const pane = document.createElement('div')
  const scroller = document.createElement('div')
  scroller.className = 'chat-container'
  scroller.style.paddingBottom = '336px'
  scroller.getBoundingClientRect = () => ({ left: 0, top: 0, width: 500, height: 400, right: 500, bottom: 400 }) as DOMRect
  Object.defineProperty(scroller, 'clientWidth', { value: 485 })
  Object.defineProperty(scroller, 'clientHeight', { value: 400 })
  Object.defineProperty(scroller, 'scrollHeight', { value: 2000 })
  Object.defineProperty(scroller, 'scrollTop', { value: scrollTop, writable: true })
  const host = document.createElement('div')
  pane.append(scroller, host)
  document.body.appendChild(pane)
  return { pane, scroller, host }
}

/** The tool row, registered above the top of the window. */
function offscreenPill() {
  const pill = document.createElement('button')
  pill.getBoundingClientRect = () => ({ top: -100, bottom: -60 }) as DOMRect
  return { pill, unregister: registerToolPill('tc-1', pill) }
}

const wheel = (el: EventTarget, deltaY: number) => act(() => { el.dispatchEvent(new WheelEvent('wheel', { deltaY, bubbles: true })) })
const press = (el: EventTarget, clientX = 0) => act(() => {
  el.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true, clientX }))
  el.dispatchEvent(new MouseEvent('pointerup', { bubbles: true, clientX }))
})

beforeEach(() => {
  vi.clearAllMocks()
  // Only the ghost's settle guard runs on a timer here; animation frames stay real.
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
})

afterEach(() => {
  vi.useRealTimers()
})

describe('ChatInput approval ghost at the bottom of a short transcript', () => {
  it('keeps the message box beside a card that outlives its turn', () => {
    const { unregister } = offscreenPill()
    const { pane, host } = mountPane()
    try {
      renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(stateWithOverrideCard({ outlives_turn: '1' })), container: host })
      act(() => { vi.advanceTimersByTime(200) })
      // The row is out of view, so the card still offers the way back to it.
      expect(ghostShown()).toBe(true)
      expect(screen.getByRole('textbox')).toBeInTheDocument()
    } finally {
      pane.remove()
      unregister()
    }
  })

  it('offers no way to a tool row older than the loaded page', () => {
    const { unregister } = offscreenPill()
    const { pane, host } = mountPane()
    try {
      const state = stateWithOverrideCard({ outlives_turn: '1' })
      const messages = state.chat!.messages!.filter(m => m.role !== 'tool')
      renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore({ ...state, chat: { ...state.chat!, messages } }), container: host })
      act(() => { vi.advanceTimersByTime(200) })
      expect(screen.getByTestId('approval-card')).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Show pending tool call in chat' })).toBeNull()
    } finally {
      pane.remove()
      unregister()
    }
  })

  it('keeps the ghost when its own fold brings the tool row into view, and drops it once the reader scrolls the transcript', () => {
    const { pill, unregister } = offscreenPill()
    const { pane, scroller, host } = mountPane()
    const other = mountPane()
    try {
      renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(stateWithOverrideCard()), container: host })
      expect(ghostShown()).toBe(false)
      act(() => { vi.advanceTimersByTime(200) })
      expect(ghostShown()).toBe(true)

      // The ghost folded the composer away; the transcript followed the dock down
      // and the row crossed into view with nobody scrolling. Hiding the ghost at
      // this point would unfold the composer and lift the row out again.
      act(() => { io.cross(pill, true) })
      expect(ghostShown()).toBe(true)

      // Input that moves nothing in this transcript keeps it: a press or a wheel
      // on the card, a wheel in another pane, a wheel down at the bottom.
      const card = screen.getByTestId('approval-card')
      press(card)
      expect(ghostShown()).toBe(true)
      wheel(card, 120)
      expect(ghostShown()).toBe(true)
      wheel(other.scroller, -120)
      expect(ghostShown()).toBe(true)
      wheel(scroller, 120)
      expect(ghostShown()).toBe(true)

      // The reader scrolls the transcript up: from here the row in view is the
      // reader's doing, and the ghost gives way to the composer.
      wheel(scroller, -120)
      expect(ghostShown()).toBe(false)

      // The row leaving view again brings the ghost back.
      act(() => { io.cross(pill, false) })
      expect(ghostShown()).toBe(true)
    } finally {
      pane.remove()
      other.pane.remove()
      unregister()
    }
  })

  it('drops the held ghost on a grab of the transcript scrollbar, not on a press in the transcript', () => {
    const { pill, unregister } = offscreenPill()
    const { pane, scroller, host } = mountPane()
    try {
      renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(stateWithOverrideCard()), container: host })
      act(() => { vi.advanceTimersByTime(200) })
      act(() => { io.cross(pill, true) })
      expect(ghostShown()).toBe(true)

      // A press on the transcript's text moves nothing, so the ghost stays.
      press(scroller, 200)
      expect(ghostShown()).toBe(true)

      // A grab on its scrollbar is the reader scrolling.
      press(scroller, 495)
      expect(ghostShown()).toBe(false)
    } finally {
      pane.remove()
      unregister()
    }
  })

  it('drops the held ghost when "Show in chat" brings the tool row into view', () => {
    const { pill, unregister } = offscreenPill()
    const { pane, host } = mountPane()
    try {
      const store = createTestStore(stateWithOverrideCard())
      renderWithProviders(<ChatInput {...defaultProps} />, { store, container: host })
      act(() => { vi.advanceTimersByTime(200) })
      expect(ghostShown()).toBe(true)

      act(() => { screen.getByRole('button', { name: 'Show pending tool call in chat' }).click() })
      expect(store.getState().chat.focusToolCallId).toBe('tc-1')
      // The transcript scrolls the row into view for the reader, so the ghost goes.
      act(() => { io.cross(pill, true) })
      expect(ghostShown()).toBe(false)
    } finally {
      pane.remove()
      unregister()
    }
  })

  it('does not hold a ghost that shows while the reader is scrolled up, where the fold moves no rows', () => {
    const { pill, unregister } = offscreenPill()
    const { pane, host } = mountPane(0)
    try {
      renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(stateWithOverrideCard()), container: host })
      act(() => { vi.advanceTimersByTime(200) })
      expect(ghostShown()).toBe(true)

      // A jump (to the bottom, to a search match) brings the row into view with no
      // reader scroll; nothing holds the ghost, so the composer comes back.
      act(() => { io.cross(pill, true) })
      expect(ghostShown()).toBe(false)
    } finally {
      pane.remove()
      unregister()
    }
  })
})
