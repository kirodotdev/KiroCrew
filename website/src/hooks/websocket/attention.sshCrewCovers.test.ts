/** An SSH Crew's pane covers the whole local pane as a relay tab does: a local reply is badged
 *  and relays no read until Local comes forward. Relay cases: attention.test.ts. */
import { act } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { store } from '../../store'
import { setActiveSlot, switchSlot } from '../../store/chatSlice'
import { markSlotRead, markSlotUnread, sseSlots } from '../../store/dashboardSlice'
import { relayOpenStarted, relayPaneClosed, relayPaneOpened, setActiveId } from '../../store/instancesSlice'
import { addNotification } from '../../store/notificationsSlice'
import type { ChatSlot, Notification } from '../../types'
import { _resetSlotReadRelayForTest, shownHere } from '../../lib/slotReadRelay'
import { setSheetCoversTranscript } from '../../lib/sheetCover'
import { markCrewWindowShown } from '../../pages/chat/crew-window/crewWindowStore'
import { attachFocusRelay, attendArrival, isSlotOnScreen, recordShown } from './attention'
import type { SocketConnection } from './connection'
import { renderHookWithProviders } from '../../test/helpers'
import { useNotificationSheet } from '../../shell/notifications/notificationSheet'

type Frame = { type: string; slot?: string | null; read_ts?: string }

describe('an SSH Crew covering the local Crew', () => {
  let hidden: ReturnType<typeof vi.spyOn>, focus: ReturnType<typeof vi.spyOn>
  let sendIfOpen: ReturnType<typeof vi.fn>, flush: ReturnType<typeof vi.fn>
  let detach: () => void
  const oldPath = window.location.pathname
  const reads = (slot: string) => sendIfOpen.mock.calls.map(c => c[0] as Frame).filter(f => f.type === 'slot_read' && f.slot === slot)
  const arrive = (slot: string, ts: string) => {
    const offScreen = vi.fn((s: string) => { store.dispatch(markSlotUnread({ slot: s, ts })) })
    attendArrival(slot, ts, false, offScreen)
    return offScreen
  }
  /** An SSH Crew in front (and a reply badged under it), the frames so far cleared. */
  const ssh = () => { act(() => { store.dispatch(setActiveId('ssh-1')) }); sendIfOpen.mockClear() }
  const underSsh = () => { ssh(); arrive('slot-s', '2026-12-17T10:03:00Z') }

  beforeEach(() => {
    _resetSlotReadRelayForTest()
    hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
    // The SSH Crew's pane is an iframe here: a focused frame keeps hasFocus() true.
    focus = vi.spyOn(document, 'hasFocus').mockReturnValue(true)
    sendIfOpen = vi.fn()
    const socket = { sendIfOpen, reconnectingRef: { current: false } } as unknown as SocketConnection
    detach = attachFocusRelay({ socket, flushSlotActivity: (flush = vi.fn()), onActiveSlotChange: vi.fn() })
    window.history.pushState({}, '', '/chat')
    store.dispatch(sseSlots([{ key: 'slot-s', last_ts: '2026-12-17T10:00:00Z' } as unknown as ChatSlot]))
    store.dispatch(setActiveSlot('slot-s'))
  })

  afterEach(() => {
    detach()
    hidden.mockRestore()
    focus.mockRestore()
    _resetSlotReadRelayForTest()
    window.history.pushState({}, '', oldPath || '/')
    for (const a of [setActiveId(null), relayOpenStarted(undefined), relayPaneClosed('r1'), markSlotRead('slot-s'), markSlotRead('slot-r'), setActiveSlot(null), sseSlots([])]) store.dispatch(a)
  })

  it.each([
    ['an SSH Crew', 'the local active chat', true, 'slot-s'], ['the local Crew (as before)', 'the active chat', false, 'slot-s'],
    ['an SSH Crew', 'a background chat (as before)', true, 'slot-r'],
  ] as const)('with %s in front, a reply in %s is badged and relays no read only while off screen', (_front, _chat, covered, slot) => {
    if (covered) ssh(); else sendIfOpen.mockClear()
    const shown = !covered && slot === 'slot-s'
    expect(isSlotOnScreen(slot)).toBe(shown)
    const offScreen = arrive(slot, '2026-12-17T10:01:00Z')
    expect(offScreen.mock.calls).toEqual(shown ? [] : [[slot]])
    expect(store.getState().dashboard.unreadSlots?.includes(slot) ?? false).toBe(!shown)
    expect(reads(slot)).toHaveLength(shown ? 1 : 0)
  })

  it.each([
    ["the bell's detail card", () => {
      store.dispatch(addNotification({ kind: 'agent', ts: '1700000000.000002', title: 'Note', body: 'b', acked: false } as Notification))
      const { result, unmount } = renderHookWithProviders(() => useNotificationSheet(), { store: store as never })
      act(() => { result.current.openPanelOn('1700000000.000002') })
      expect(result.current.selected).not.toBeNull()
      return unmount
    }],
    ['a crew window', () => markCrewWindowShown(() => {})],
  ] as const)('with Local in front, a reply under %s is read, as on main', (_name, open) => {
    const close = open()
    try {
      sendIfOpen.mockClear()
      arrive('slot-s', '2026-12-17T10:09:00Z')
      expect(store.getState().dashboard.unreadSlots ?? []).not.toContain('slot-s')
      expect(reads('slot-s')).toHaveLength(1)
    } finally { act(() => { close() }) }
  })

  it('a window parked behind another app under an SSH Crew keeps no "shown here" read for the reply', () => {
    act(() => { store.dispatch(setActiveId('ssh-1')) })
    focus.mockReturnValue(false)
    arrive('slot-s', '2026-12-17T10:02:00Z')
    expect(shownHere('slot-s')).toBeUndefined()
    expect(store.getState().dashboard.unreadSlots).toContain('slot-s')
  })

  it.each([
    ['an SSH Crew', (on: boolean) => { store.dispatch(setActiveId(on ? 'ssh-1' : null)) }],
  ] as const)('under %s, focus, a reveal and a reply read nothing, and the cover going reads the chat once', async (_name, cover) => {
    try {
      act(() => { cover(true) }); sendIfOpen.mockClear()
      act(() => { window.dispatchEvent(new Event('focus')) })
      hidden.mockReturnValue(true)
      act(() => { document.dispatchEvent(new Event('visibilitychange')) })
      hidden.mockReturnValue(false)
      act(() => { document.dispatchEvent(new Event('visibilitychange')) })
      arrive('slot-s', '2026-12-17T10:04:00Z')
      expect(store.getState().dashboard.unreadSlots).toContain('slot-s')
      expect(reads('slot-s')).toHaveLength(0)
      act(() => { cover(false) })
      await Promise.resolve()
      expect(reads('slot-s')).toHaveLength(1)
      expect(store.getState().dashboard.unreadSlots).not.toContain('slot-s')
    } finally { act(() => { cover(false) }) }
  })

  it('coming back to the local Crew reads the chat a reply badged under the SSH Crew, at its buffered last_ts', async () => {
    underSsh()
    // The reply's recency bump is still buffered: only the flush moves last_ts.
    flush.mockImplementation(() => { store.dispatch(sseSlots([{ key: 'slot-s', last_ts: '2026-12-17T10:03:00Z' } as unknown as ChatSlot])) })
    act(() => { store.dispatch(setActiveId(null)) })
    await Promise.resolve()
    expect(store.getState().dashboard.unreadSlots).not.toContain('slot-s')
    expect(reads('slot-s')).toEqual([{ type: 'slot_read', slot: 'slot-s', read_ts: '2026-12-17T10:03:00Z' }])
  })

  it.each([
    ['a link that then leaves the chat route (the Settings link)', () => window.history.pushState({}, '', '/settings')],
    ['a Remote Crew row in the SSH pane (then the relay open query)', () => window.history.replaceState({}, '', '/chat?relay_crew=e1')],
    ['a Remote Crew row whose relay open already started (its query consumed)', () => { store.dispatch(relayOpenStarted({ id: 'r1', name: 'R1' })); return () => store.dispatch(relayOpenStarted(undefined)) }],
    ['a modal dialog still open over the chat (one a Lightbox opens from)', () => {
      const d = document.body.appendChild(document.createElement('div')); d.setAttribute('role', 'dialog'); d.setAttribute('aria-modal', 'true'); return () => d.remove()
    }],
    ['a session link onto a chat still loading, before its transcript', () => {
      store.dispatch(switchSlot.pending('req-1', 'slot-r'))
      return () => { const active = store.getState().chat.activeSlot; store.dispatch(switchSlot.rejected(new Error('offline'), 'req-1', 'slot-r')); expect(active).toBe('slot-r') }
    }],
  ] as const)('bringing Local forward with %s reads nothing', async (_name, then) => {
    underSsh()
    let settle: unknown
    act(() => { store.dispatch(setActiveId(null)); settle = then() })
    await Promise.resolve()
    try {
      expect(store.getState().dashboard.unreadSlots).toContain('slot-s')
      expect([...reads('slot-s'), ...reads('slot-r')]).toHaveLength(0)
    } finally { if (typeof settle === 'function') settle() }
  })

  it.each([
    ['a modal dialog', () => {
      const d = document.body.appendChild(document.createElement('div')); d.setAttribute('role', 'dialog'); d.setAttribute('aria-modal', 'true'); return () => d.remove()
    }],
  ] as const)('coming back to Local under %s reads nothing, and a later focus under it reads the chat, as on main', async (_name, mount) => {
    underSsh()
    const unmount = mount()
    try {
      act(() => { store.dispatch(setActiveId(null)) })
      await Promise.resolve()
      expect(reads('slot-s')).toHaveLength(0)
      act(() => { window.dispatchEvent(new Event('focus')) })
      expect(reads('slot-s')).toHaveLength(1)
    } finally { unmount() }
  })

  it("Review on an approval banner reads the chat only once the bell's detail card stops covering it", async () => {
    underSsh()
    act(() => { setSheetCoversTranscript(true, true); store.dispatch(setActiveId(null)) })
    await Promise.resolve()
    expect(reads('slot-s')).toHaveLength(0)
    setSheetCoversTranscript(false)
    await Promise.resolve()
    expect(reads('slot-s')).toHaveLength(1)
    expect(store.getState().dashboard.unreadSlots).not.toContain('slot-s')
  })

  it('a relay open a later pick superseded hides nothing: bringing Local forward reads the chat', async () => {
    act(() => { store.dispatch(relayPaneOpened({ id: 'r1', name: 'R1' })) })
    arrive('slot-s', '2026-12-17T10:06:00Z')
    sendIfOpen.mockClear()
    act(() => { store.dispatch(relayOpenStarted({ id: 'r2', name: 'R2' })); store.dispatch(setActiveId(null)) })
    await Promise.resolve()
    expect(store.getState().dashboard.unreadSlots).not.toContain('slot-s')
    expect(reads('slot-s')).toHaveLength(1)
  })

  it('Review on a note already gone from the feed sets no cover, and the next uncover reads the chat', async () => {
    underSsh()
    const { result, unmount } = renderHookWithProviders(() => useNotificationSheet(), { store: store as never })
    act(() => { result.current.openPanelOn('1700000000.000001'); store.dispatch(setActiveId(null)) })
    await Promise.resolve()
    try { expect(reads('slot-s')).toHaveLength(1) } finally { unmount() }
  })

  it('a relay Crew tab still covers the chat, and moving from it to an SSH Crew reads nothing', () => {
    act(() => { store.dispatch(relayPaneOpened({ id: 'r1', name: 'R1' })) })
    arrive('slot-s', '2026-12-17T10:05:00Z')
    expect(store.getState().dashboard.unreadSlots).toContain('slot-s')
    sendIfOpen.mockClear()
    act(() => { store.dispatch(setActiveId('ssh-1')) })
    expect(store.getState().dashboard.unreadSlots).toContain('slot-s')
    expect(reads('slot-s')).toHaveLength(0)
  })

  it('a pane re-read of a row under an SSH Crew relays no read and keeps nothing shown here', () => {
    ssh()
    recordShown('slot-s', '2026-12-17T10:07:00Z')
    focus.mockReturnValue(false)
    recordShown('slot-s', '2026-12-17T10:08:00Z')
    expect(reads('slot-s')).toHaveLength(0)
    expect(shownHere('slot-s')).toBeUndefined()
  })
})
