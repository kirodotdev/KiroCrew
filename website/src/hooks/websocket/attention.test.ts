import { act } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { clearMountedMemberThreadSlot, setMountedMemberThreadSlot } from '../../lib/mountedMemberThread'
import { store } from '../../store'
import { setActiveSlot } from '../../store/chatSlice'
import { markSlotRead, markSlotUnread, sseSlots } from '../../store/dashboardSlice'
import { relayPaneOpened, setActiveId } from '../../store/instancesSlice'
import type { ChatSlot } from '../../types'
import { emitComposeIntent } from '../../lib/composeIntent'
import { _resetSlotReadRelayForTest, emitSlotRead } from '../../lib/slotReadRelay'
import { attachFocusRelay, attendArrival, isSlotOnScreen, COMPOSE_INTENT_THROTTLE_MS, emitSlotFocused, endSplitPaneFocus, focusedSlotForCurrentSurface } from './attention'
import { noteRouteChange } from '../../lib/routeChange'
import { holdChatTranscriptMount } from '../../lib/mountedChatTranscript'
import { clearViewedThreadSlot, setViewedThreadSlot } from '../../lib/viewedThread'
import type { SocketConnection } from './connection'

describe('warm task brief focus signal', () => {
  let hidden: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    clearMountedMemberThreadSlot()
    hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
  })

  afterEach(() => {
    clearMountedMemberThreadSlot()
    hidden.mockRestore()
  })

  it('a non-chat route preserves focus but cannot arm a warm brief', () => {
    const oldPath = window.location.pathname
    const sendIfOpen = vi.fn()
    const detach = attachFocusRelay({
      socket: { sendIfOpen, reconnectingRef: { current: false } } as unknown as SocketConnection,
      flushSlotActivity: vi.fn(),
      onActiveSlotChange: vi.fn(),
    })
    try {
      store.dispatch(setActiveSlot('slot-a'))
      window.history.pushState({}, '', '/settings')
      expect(focusedSlotForCurrentSurface()).toBe('slot-a')
      hidden.mockReturnValue(true)
      act(() => document.dispatchEvent(new Event('visibilitychange')))
      expect(sendIfOpen).toHaveBeenLastCalledWith({ type: 'slot_focused', slot: null })
    } finally {
      detach()
      window.history.pushState({}, '', oldPath || '/')
      store.dispatch(setActiveSlot(null))
    }
  })

  it('an ordinary chat clears focus without arming a warm brief', () => {
    const oldPath = window.location.pathname
    const sendIfOpen = vi.fn()
    const detach = attachFocusRelay({
      socket: { sendIfOpen, reconnectingRef: { current: false } } as unknown as SocketConnection,
      flushSlotActivity: vi.fn(),
      onActiveSlotChange: vi.fn(),
    })
    try {
      store.dispatch(setActiveSlot('slot-a'))
      window.history.pushState({}, '', '/chat')
      hidden.mockReturnValue(true)
      act(() => document.dispatchEvent(new Event('visibilitychange')))
      expect(sendIfOpen).toHaveBeenLastCalledWith({ type: 'slot_focused', slot: null })
    } finally {
      detach()
      window.history.pushState({}, '', oldPath || '/')
      store.dispatch(setActiveSlot(null))
    }
  })

  it('a Crew Mode chat on a chat route marks its visibility leave', () => {
    const oldPath = window.location.pathname
    const sendIfOpen = vi.fn()
    const detach = attachFocusRelay({
      socket: { sendIfOpen, reconnectingRef: { current: false } } as unknown as SocketConnection,
      flushSlotActivity: vi.fn(),
      onActiveSlotChange: vi.fn(),
    })
    try {
      store.dispatch(sseSlots([{ key: 'crew-a', crew_mode_root: true } as unknown as ChatSlot]))
      store.dispatch(setActiveSlot('crew-a'))
      window.history.pushState({}, '', '/chat')
      hidden.mockReturnValue(true)
      act(() => document.dispatchEvent(new Event('visibilitychange')))
      expect(sendIfOpen).toHaveBeenLastCalledWith({ type: 'slot_focused', slot: null, hidden: true })
      // Off a chat route the same Crew Mode chat cannot arm one.
      hidden.mockReturnValue(false)
      act(() => document.dispatchEvent(new Event('visibilitychange')))
      window.history.pushState({}, '', '/settings')
      hidden.mockReturnValue(true)
      act(() => document.dispatchEvent(new Event('visibilitychange')))
      expect(sendIfOpen).toHaveBeenLastCalledWith({ type: 'slot_focused', slot: null })
    } finally {
      detach()
      window.history.pushState({}, '', oldPath || '/')
      store.dispatch(setActiveSlot(null))
      store.dispatch(sseSlots([]))
    }
  })

  it('a Crew Mode chat is not on screen off the chat routes; the route change re-announces it', () => {
    const oldPath = window.location.pathname
    const sendIfOpen = vi.fn()
    const lastFocus = () => sendIfOpen.mock.calls.map(c => c[0]).filter(f => f.type === 'slot_focused').at(-1)
    window.history.pushState({}, '', '/chat')
    const detach = attachFocusRelay({
      socket: { sendIfOpen, reconnectingRef: { current: false } } as unknown as SocketConnection,
      flushSlotActivity: vi.fn(),
      onActiveSlotChange: vi.fn(),
    })
    try {
      store.dispatch(sseSlots([{ key: 'crew-a', crew_mode_root: true } as unknown as ChatSlot]))
      act(() => { store.dispatch(setActiveSlot('crew-a')) })
      expect(lastFocus()).toEqual({ type: 'slot_focused', slot: 'crew-a' })
      // Opening Settings leaves the chat: its away time starts now.
      window.history.pushState({}, '', '/settings')
      act(() => noteRouteChange())
      expect(lastFocus()).toEqual({ type: 'slot_focused', slot: null })
      expect(focusedSlotForCurrentSurface()).toBeNull()
      // Hidden, then revealed on Settings: the reveal names no chat.
      hidden.mockReturnValue(true)
      act(() => document.dispatchEvent(new Event('visibilitychange')))
      hidden.mockReturnValue(false)
      act(() => document.dispatchEvent(new Event('visibilitychange')))
      expect(lastFocus()).toEqual({ type: 'slot_focused', slot: null })
      // Back on the chat route: that frame is the return.
      window.history.pushState({}, '', '/chat')
      act(() => noteRouteChange())
      expect(lastFocus()).toEqual({ type: 'slot_focused', slot: 'crew-a' })
      // A route change inside the chat routes sends nothing more.
      const before = sendIfOpen.mock.calls.length
      window.history.pushState({}, '', '/chat/crew-a')
      act(() => noteRouteChange())
      expect(sendIfOpen).toHaveBeenCalledTimes(before)
    } finally {
      detach()
      window.history.pushState({}, '', oldPath || '/')
      store.dispatch(setActiveSlot(null))
      store.dispatch(sseSlots([]))
    }
  })

  it('an ordinary chat keeps its retained focus off the chat routes', () => {
    const oldPath = window.location.pathname
    const sendIfOpen = vi.fn()
    const lastFocus = () => sendIfOpen.mock.calls.map(c => c[0]).filter(f => f.type === 'slot_focused').at(-1)
    window.history.pushState({}, '', '/chat')
    const detach = attachFocusRelay({
      socket: { sendIfOpen, reconnectingRef: { current: false } } as unknown as SocketConnection,
      flushSlotActivity: vi.fn(),
      onActiveSlotChange: vi.fn(),
    })
    try {
      store.dispatch(sseSlots([{ key: 'plain-a' } as unknown as ChatSlot]))
      act(() => { store.dispatch(setActiveSlot('plain-a')) })
      const before = sendIfOpen.mock.calls.length
      window.history.pushState({}, '', '/settings')
      act(() => noteRouteChange())
      expect(sendIfOpen).toHaveBeenCalledTimes(before)
      hidden.mockReturnValue(true)
      act(() => document.dispatchEvent(new Event('visibilitychange')))
      hidden.mockReturnValue(false)
      act(() => document.dispatchEvent(new Event('visibilitychange')))
      expect(lastFocus()).toEqual({ type: 'slot_focused', slot: 'plain-a' })
    } finally {
      detach()
      window.history.pushState({}, '', oldPath || '/')
      store.dispatch(setActiveSlot(null))
      store.dispatch(sseSlots([]))
    }
  })

  it('a split-view hide follows the focused pane, not the active slot', () => {
    const oldPath = window.location.pathname
    const sendIfOpen = vi.fn()
    const lastFocus = () => sendIfOpen.mock.calls.map(c => c[0]).filter(f => f.type === 'slot_focused').at(-1)
    const detach = attachFocusRelay({
      socket: { sendIfOpen, reconnectingRef: { current: false } } as unknown as SocketConnection,
      flushSlotActivity: vi.fn(),
      onActiveSlotChange: vi.fn(),
    })
    try {
      store.dispatch(sseSlots([
        { key: 'plain-a' } as unknown as ChatSlot,
        { key: 'crew-b', crew_mode_root: true } as unknown as ChatSlot,
      ]))
      store.dispatch(setActiveSlot('plain-a'))
      window.history.pushState({}, '', '/chat')
      // Pane focus moves to the Crew Mode pane: it arms the hide.
      act(() => emitSlotFocused('crew-b'))
      // The one resolver every announcement uses (reconnect catch-up included)
      // names the focused pane, not activeSlot.
      expect(focusedSlotForCurrentSurface()).toBe('crew-b')
      // A pane change while hidden sends nothing; the reveal announces it.
      hidden.mockReturnValue(true)
      const whileHidden = sendIfOpen.mock.calls.length
      act(() => emitSlotFocused('plain-a'))
      expect(sendIfOpen).toHaveBeenCalledTimes(whileHidden)
      hidden.mockReturnValue(false)
      act(() => emitSlotFocused('crew-b'))
      // An unrelated store change does not drop the pane focus.
      act(() => { store.dispatch(sseSlots([
        { key: 'plain-a' } as unknown as ChatSlot,
        { key: 'crew-b', crew_mode_root: true } as unknown as ChatSlot,
        { key: 'other' } as unknown as ChatSlot,
      ])) })
      expect(focusedSlotForCurrentSurface()).toBe('crew-b')
      hidden.mockReturnValue(true)
      act(() => document.dispatchEvent(new Event('visibilitychange')))
      expect(lastFocus()).toEqual({ type: 'slot_focused', slot: null, hidden: true })
      // The reveal names the focused pane the hide left, not activeSlot.
      hidden.mockReturnValue(false)
      act(() => document.dispatchEvent(new Event('visibilitychange')))
      expect(lastFocus()).toEqual({ type: 'slot_focused', slot: 'crew-b' })
      // A window focus beside the reveal repeats the same pane, never activeSlot.
      act(() => window.dispatchEvent(new Event('focus')))
      expect(lastFocus()).toEqual({ type: 'slot_focused', slot: 'crew-b' })
      // Pane focus on the plain chat: the Crew Mode active slot does not arm it.
      store.dispatch(setActiveSlot('crew-b'))
      act(() => emitSlotFocused('plain-a'))
      hidden.mockReturnValue(true)
      act(() => document.dispatchEvent(new Event('visibilitychange')))
      expect(lastFocus()).toEqual({ type: 'slot_focused', slot: null })
      // Leaving split view hands the reveal back to activeSlot.
      act(() => endSplitPaneFocus())
      hidden.mockReturnValue(false)
      act(() => document.dispatchEvent(new Event('visibilitychange')))
      expect(lastFocus()).toEqual({ type: 'slot_focused', slot: 'crew-b' })
      // So does a store-driven focus change after a pane reported.
      act(() => emitSlotFocused('plain-a'))
      act(() => { store.dispatch(setActiveSlot('plain-a')) })
      act(() => { store.dispatch(setActiveSlot('crew-b')) })
      hidden.mockReturnValue(true)
      act(() => document.dispatchEvent(new Event('visibilitychange')))
      hidden.mockReturnValue(false)
      act(() => document.dispatchEvent(new Event('visibilitychange')))
      expect(lastFocus()).toEqual({ type: 'slot_focused', slot: 'crew-b' })
    } finally {
      detach()
      endSplitPaneFocus()
      window.history.pushState({}, '', oldPath || '/')
      store.dispatch(setActiveSlot(null))
      store.dispatch(sseSlots([]))
    }
  })

  it('leaving split view re-announces the active Crew Mode chat so its hide arms', () => {
    const oldPath = window.location.pathname
    const sendIfOpen = vi.fn()
    const lastFocus = () => sendIfOpen.mock.calls.map(c => c[0]).filter(f => f.type === 'slot_focused').at(-1)
    const detach = attachFocusRelay({
      socket: { sendIfOpen, reconnectingRef: { current: false } } as unknown as SocketConnection,
      flushSlotActivity: vi.fn(),
      onActiveSlotChange: vi.fn(),
    })
    try {
      store.dispatch(sseSlots([
        { key: 'crew-a', crew_mode_root: true } as unknown as ChatSlot,
        { key: 'plain-b' } as unknown as ChatSlot,
      ]))
      store.dispatch(setActiveSlot('crew-a'))
      window.history.pushState({}, '', '/chat')
      act(() => emitSlotFocused('plain-b'))
      // Selecting A's sidebar row ends split view without changing activeSlot.
      act(() => endSplitPaneFocus())
      expect(lastFocus()).toEqual({ type: 'slot_focused', slot: 'crew-a' })
      hidden.mockReturnValue(true)
      act(() => document.dispatchEvent(new Event('visibilitychange')))
      expect(lastFocus()).toEqual({ type: 'slot_focused', slot: null, hidden: true })
      // Ending split view again with no pane focus sends nothing more.
      const before = sendIfOpen.mock.calls.length
      act(() => endSplitPaneFocus())
      expect(sendIfOpen).toHaveBeenCalledTimes(before)
    } finally {
      detach()
      endSplitPaneFocus()
      window.history.pushState({}, '', oldPath || '/')
      store.dispatch(setActiveSlot(null))
      store.dispatch(sseSlots([]))
    }
  })

  it('uses the visible mounted member thread and marks only visibility leave', () => {
    const sendIfOpen = vi.fn()
    const socket = {
      sendIfOpen,
      reconnectingRef: { current: false },
    } as unknown as SocketConnection
    const detach = attachFocusRelay({
      socket,
      flushSlotActivity: vi.fn(),
      onActiveSlotChange: vi.fn(),
    })

    store.dispatch(setActiveSlot('stale-chat'))
    act(() => setMountedMemberThreadSlot('member-ops'))
    expect(focusedSlotForCurrentSurface()).toBe('member-ops')
    expect(sendIfOpen).toHaveBeenLastCalledWith({ type: 'slot_focused', slot: 'member-ops' })

    act(() => emitSlotFocused(null))
    expect(sendIfOpen).toHaveBeenLastCalledWith({ type: 'slot_focused', slot: null })

    const beforeBlur = sendIfOpen.mock.calls.length
    act(() => window.dispatchEvent(new Event('blur')))
    expect(sendIfOpen).toHaveBeenCalledTimes(beforeBlur)

    hidden.mockReturnValue(true)
    act(() => document.dispatchEvent(new Event('visibilitychange')))
    expect(sendIfOpen).toHaveBeenLastCalledWith({ type: 'slot_focused', slot: null, hidden: true })

    const beforeVisible = sendIfOpen.mock.calls.length
    hidden.mockReturnValue(false)
    act(() => document.dispatchEvent(new Event('visibilitychange')))
    expect(sendIfOpen.mock.calls.slice(beforeVisible)).toContainEqual([
      { type: 'slot_focused', slot: 'member-ops' },
    ])
    detach()
    store.dispatch(setActiveSlot(null))
  })
})

describe('compose intent re-arms the resume prefetch', () => {
  let hidden: ReturnType<typeof vi.spyOn>
  let sendIfOpen: ReturnType<typeof vi.fn>
  let detach: () => void

  beforeEach(() => {
    vi.useFakeTimers()
    clearMountedMemberThreadSlot()
    hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
    sendIfOpen = vi.fn()
    detach = attachFocusRelay({
      socket: { sendIfOpen, reconnectingRef: { current: false } } as unknown as SocketConnection,
      flushSlotActivity: vi.fn(),
      onActiveSlotChange: vi.fn(),
    })
  })

  afterEach(() => {
    detach()
    store.dispatch(setActiveSlot(null))
    clearMountedMemberThreadSlot()
    hidden.mockRestore()
    vi.useRealTimers()
  })

  const focusFrames = (slot: string) =>
    sendIfOpen.mock.calls.filter(([f]) => f.type === 'slot_focused' && f.slot === slot).length

  it('re-sends slot_focused for the focused chat when the user composes', () => {
    act(() => { store.dispatch(setActiveSlot('chat-a')) })
    expect(focusFrames('chat-a')).toBe(1)
    act(() => emitComposeIntent('chat-a'))
    expect(focusFrames('chat-a')).toBe(2)
  })

  it('sends at most one compose frame per slot per throttle window', () => {
    act(() => { store.dispatch(setActiveSlot('chat-a')) })
    act(() => emitComposeIntent('chat-a'))
    act(() => emitComposeIntent('chat-a'))
    vi.advanceTimersByTime(COMPOSE_INTENT_THROTTLE_MS - 1)
    act(() => emitComposeIntent('chat-a'))
    expect(focusFrames('chat-a')).toBe(2)
    vi.advanceTimersByTime(1)
    act(() => emitComposeIntent('chat-a'))
    expect(focusFrames('chat-a')).toBe(3)
  })

  it('says once that a message is being typed, though the caret came a moment before', () => {
    const typingFrames = () => sendIfOpen.mock.calls.filter(([f]) => f.type === 'slot_focused' && f.typing === true).length
    act(() => { store.dispatch(setActiveSlot('chat-a')) })
    act(() => emitComposeIntent('chat-a'))
    expect(typingFrames()).toBe(0)
    act(() => emitComposeIntent('chat-a', true))
    act(() => emitComposeIntent('chat-a', true))
    expect(typingFrames()).toBe(1)
    // The key's frame counts for the caret's throttle too.
    vi.advanceTimersByTime(COMPOSE_INTENT_THROTTLE_MS - 1)
    act(() => emitComposeIntent('chat-a'))
    expect(focusFrames('chat-a')).toBe(3)
    vi.advanceTimersByTime(1)
    act(() => emitComposeIntent('chat-a', true))
    expect(typingFrames()).toBe(2)
  })

  it('says it again after a look at another chat, which cancelled the start', () => {
    const typed = () => sendIfOpen.mock.calls.filter(([f]) => f.type === 'slot_focused' && f.typing === true).map(([f]) => f.slot)
    act(() => { store.dispatch(setActiveSlot('chat-a')) })
    act(() => emitComposeIntent('chat-a', true))
    act(() => { store.dispatch(setActiveSlot('chat-b')) })
    act(() => { store.dispatch(setActiveSlot('chat-a')) })
    act(() => emitComposeIntent('chat-a', true))
    act(() => emitComposeIntent('chat-a', true))
    expect(typed()).toEqual(['chat-a', 'chat-a'])
  })

  it('never moves focus: a slot other than the announced one sends nothing', () => {
    act(() => { store.dispatch(setActiveSlot('chat-a')) })
    const before = sendIfOpen.mock.calls.length
    act(() => emitComposeIntent('chat-b'))
    expect(sendIfOpen).toHaveBeenCalledTimes(before)
  })

  it('sends a typed key alone for a Bot thread, and nothing for a hidden window', () => {
    act(() => setMountedMemberThreadSlot('member-ops'))
    const before = sendIfOpen.mock.calls.length
    act(() => emitComposeIntent('member-ops'))
    expect(sendIfOpen).toHaveBeenCalledTimes(before)
    act(() => emitComposeIntent('member-ops', true))
    expect(sendIfOpen).toHaveBeenLastCalledWith({ type: 'slot_focused', slot: 'member-ops', typing: true })
    act(() => clearMountedMemberThreadSlot())
    act(() => { store.dispatch(setActiveSlot('chat-a')) })
    hidden.mockReturnValue(true)
    const hiddenBefore = sendIfOpen.mock.calls.length
    act(() => emitComposeIntent('chat-a', true))
    expect(sendIfOpen).toHaveBeenCalledTimes(hiddenBefore)
  })
})

describe('the retained active slot off the chat routes', () => {
  const arrive = (slot: string) => {
    const offScreen = vi.fn((s: string) => { store.dispatch(markSlotUnread({ slot: s })) })
    attendArrival(slot, '2026-11-25T10:28:00Z', false, offScreen)
    return offScreen
  }
  const atPath = (path: string, run: () => void) => {
    const oldPath = window.location.pathname
    window.history.pushState({}, '', path)
    try { run() } finally {
      window.history.pushState({}, '', oldPath || '/')
      store.dispatch(setActiveSlot(null))
      store.dispatch(markSlotRead('slot-kept'))
    }
  }

  it('badges a reply on an app page with no transcript mounted', () => {
    atPath('/apps/notes', () => {
      store.dispatch(setActiveSlot('slot-kept'))
      expect(isSlotOnScreen('slot-kept')).toBe(false)
      expect(arrive('slot-kept')).toHaveBeenCalledWith('slot-kept')
      expect(store.getState().dashboard.unreadSlots).toContain('slot-kept')
    })
  })

  it('stays on screen on an app page while a ChatPage renders it', () => {
    atPath('/apps/notes', () => {
      store.dispatch(setActiveSlot('slot-kept'))
      const release = holdChatTranscriptMount()
      try {
        expect(isSlotOnScreen('slot-kept')).toBe(true)
        expect(arrive('slot-kept')).not.toHaveBeenCalled()
      } finally { release() }
      expect(isSlotOnScreen('slot-kept')).toBe(false)
    })
  })

  it('stays on screen on a chat route with no transcript counted', () => {
    atPath('/chat', () => {
      store.dispatch(setActiveSlot('slot-kept'))
      expect(isSlotOnScreen('slot-kept')).toBe(true)
      expect(arrive('slot-kept')).not.toHaveBeenCalled()
    })
  })

  it('keeps a viewed thread on screen on any route', () => {
    atPath('/members', () => {
      setViewedThreadSlot('slot-thread')
      try { expect(isSlotOnScreen('slot-thread')).toBe(true) } finally { clearViewedThreadSlot('slot-thread') }
    })
  })

  it('releases a transcript count once, however often release runs', () => {
    atPath('/apps/notes', () => {
      store.dispatch(setActiveSlot('slot-kept'))
      const first = holdChatTranscriptMount()
      const second = holdChatTranscriptMount()
      first()
      first()
      expect(isSlotOnScreen('slot-kept')).toBe(true)
      second()
      expect(isSlotOnScreen('slot-kept')).toBe(false)
    })
  })
})

describe('a relay Crew tab covering the local Crew', () => {
  it('a read still waiting to be sent goes out when the tab covers the chat, never later under it', () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const oldPath = window.location.pathname
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
    const focus = vi.spyOn(document, 'hasFocus').mockReturnValue(true)
    const sendIfOpen = vi.fn()
    const detach = attachFocusRelay({
      socket: { sendIfOpen, reconnectingRef: { current: false } } as unknown as SocketConnection,
      flushSlotActivity: vi.fn(),
      onActiveSlotChange: vi.fn(),
    })
    const reads = () => sendIfOpen.mock.calls.filter(([m]) => (m as { type: string }).type === 'slot_read')
    try {
      window.history.pushState({}, '', '/chat')
      store.dispatch(setActiveSlot('slot-c'))
      emitSlotRead('slot-c', '2026-11-18T10:00:00Z')
      emitSlotRead('slot-c', '2026-11-18T10:00:05Z') // waits for the trailing send
      sendIfOpen.mockClear()
      act(() => { store.dispatch(relayPaneOpened({ id: 'r1', name: 'R1' })) })
      expect(reads()).toHaveLength(1)
      sendIfOpen.mockClear()
      vi.advanceTimersByTime(60_000)
      expect(reads()).toHaveLength(0)
    } finally {
      detach()
      hidden.mockRestore()
      focus.mockRestore()
      _resetSlotReadRelayForTest()
      vi.useRealTimers()
      window.history.pushState({}, '', oldPath || '/')
      store.dispatch(setActiveId(null))
      store.dispatch(setActiveSlot(null))
    }
  })

  it('leaving the relay tab for an SSH Crew keeps a reply under it unread', () => {
    const oldPath = window.location.pathname
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
    const focus = vi.spyOn(document, 'hasFocus').mockReturnValue(true)
    const sendIfOpen = vi.fn()
    const detach = attachFocusRelay({
      socket: { sendIfOpen, reconnectingRef: { current: false } } as unknown as SocketConnection,
      flushSlotActivity: vi.fn(),
      onActiveSlotChange: vi.fn(),
    })
    try {
      window.history.pushState({}, '', '/chat')
      store.dispatch(sseSlots([{ key: 'slot-b', last_ts: '2026-11-18T10:00:00Z' } as unknown as ChatSlot]))
      store.dispatch(setActiveSlot('slot-b'))
      store.dispatch(relayPaneOpened({ id: 'r1', name: 'R1' }))
      attendArrival('slot-b', '2026-11-18T10:01:00Z', false, slot => { store.dispatch(markSlotUnread({ slot })) })
      sendIfOpen.mockClear()
      act(() => { store.dispatch(setActiveId('ssh-1')) })
      expect(store.getState().dashboard.unreadSlots).toContain('slot-b')
      expect(sendIfOpen.mock.calls.some(([m]) => (m as { type: string }).type === 'slot_read')).toBe(false)
    } finally {
      detach()
      hidden.mockRestore()
      focus.mockRestore()
      window.history.pushState({}, '', oldPath || '/')
      store.dispatch(setActiveId(null))
      store.dispatch(setActiveSlot(null))
    }
  })

  it('badges a local reply under it and relays no read; closing the tab reads the chat', async () => {
    const oldPath = window.location.pathname
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
    const focus = vi.spyOn(document, 'hasFocus').mockReturnValue(true)
    const sendIfOpen = vi.fn()
    const detach = attachFocusRelay({
      socket: { sendIfOpen, reconnectingRef: { current: false } } as unknown as SocketConnection,
      flushSlotActivity: vi.fn(),
      onActiveSlotChange: vi.fn(),
    })
    try {
      window.history.pushState({}, '', '/chat')
      store.dispatch(sseSlots([{ key: 'slot-a', last_ts: '2026-11-18T10:00:00Z' } as unknown as ChatSlot]))
      store.dispatch(setActiveSlot('slot-a'))
      expect(isSlotOnScreen('slot-a')).toBe(true)
      store.dispatch(relayPaneOpened({ id: 'r1', name: 'R1' }))
      expect(isSlotOnScreen('slot-a')).toBe(false)
      const offScreen = vi.fn((slot: string) => { store.dispatch(markSlotUnread({ slot })) })
      sendIfOpen.mockClear()
      attendArrival('slot-a', '2026-11-18T10:01:00Z', false, offScreen)
      expect(offScreen).toHaveBeenCalledWith('slot-a')
      expect(store.getState().dashboard.unreadSlots).toContain('slot-a')
      act(() => { window.dispatchEvent(new Event('focus')) })
      expect(sendIfOpen.mock.calls.some(([m]) => (m as { type: string }).type === 'slot_read')).toBe(false)
      act(() => { store.dispatch(setActiveId(null)) })
      await Promise.resolve()
      expect(store.getState().dashboard.unreadSlots).not.toContain('slot-a')
      expect(sendIfOpen.mock.calls.some(([m]) => (m as { type: string; slot?: string }).type === 'slot_read'
        && (m as { slot?: string }).slot === 'slot-a')).toBe(true)
    } finally {
      detach()
      hidden.mockRestore()
      focus.mockRestore()
      window.history.pushState({}, '', oldPath || '/')
      store.dispatch(setActiveId(null))
      store.dispatch(setActiveSlot(null))
    }
  })
})
