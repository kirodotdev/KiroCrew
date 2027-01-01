/**
 * In-app notification banner: arrival, the suppression list, the shared
 * auto-hide timer, the deck, keyboard dismissal, and the reduced-motion exit.
 *
 * framer-motion is mocked to plain elements: the assertions here are about
 * WHICH cards exist and what their attributes say, not about interpolated
 * transforms. The exit geometry is unit-tested through the exported
 * `exitTarget` / `computeExitDelta` helpers instead, which is where the
 * reduced-motion "no travel" rule actually lives.
 */
import { describe, it, expect, beforeEach, afterEach, vi, onTestFinished } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { createRef, useEffect, useState, type ReactNode } from 'react'
import { renderWithProviders, createTestStore } from './helpers'
import NotificationBanner, { computeExitDelta, exitTarget } from '../components/notifications/NotificationBanner'
import { SWIPE_CLICK_SWALLOW_MS } from '../components/notifications/SwipeToDismiss'
import { MC_LIVE_NOTIFICATION_EVENT, dispatchLiveNotification } from '../hooks/notificationEvent'
import { SMART_NOTIFICATION_CACHE_KEY, keepSmartNotification } from '../utils/smartNotification'
import { BANNER_AUTO_HIDE_MS, BANNER_ENABLED_KEY, MEMBER_MESSAGE_CHANNEL, STOPPED_CHAT_CHANNEL, saveBannerEnabled, shouldBannerNote, targetsCurrentView } from '../hooks/notificationBanner'
import { setHostDndReader } from '../hooks/hostDnd'
import { _resetViewedThreadForTests, setViewedThreadSlot } from '../lib/viewedThread'
import { addNotification, dismissNotificationByTs } from '../store/notificationsSlice'
import type { RootState } from '../store'
import { setActiveId } from '../store/instancesSlice'
import { LocalOverlayRoot } from '../components/overlayRoot'
import { NoteFeedbackGateProbe, noteFeedbackGateSettled } from './noteFeedbackProbe'
import type { Notification } from '../types'

const mockAck = vi.fn().mockResolvedValue({})
vi.mock('../api/client', () => ({
  api: {
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    ackNotification: (...args: unknown[]) => mockAck(...args),
    // What the answer control reads, so the probe can say it would show.
    kirocrewConfig: vi.fn(async () => ({ dashboard: { note_feedback: true } })),
    viewerOwnerOk: vi.fn(async () => true),
  },
}))

// The leave guard: `true` lets a navigation through, `false` is the user
// answering "stay" to an unsaved-draft prompt.
let mayLeaveMock = true
const mockNavigate = vi.fn()
vi.mock('react-router-dom', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react-router-dom')>()
  return { ...actual, useNavigate: () => mockNavigate }
})
vi.mock('../components/NavigationLeaveGuard', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../components/NavigationLeaveGuard')>()
  return {
    ...actual,
    useGuardedLeave: () => (perform: () => void | Promise<void>) => { if (mayLeaveMock) void perform() },
  }
})

let isMobileMock = false
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => isMobileMock }))

let reducedMotionMock = false
let presenceModeMock: string | undefined
vi.mock('framer-motion', async () => {
  const React = await import('react')
  const FRAMER_PROPS = new Set(['layout', 'layoutId', 'initial', 'animate', 'exit', 'transition', 'variants', 'custom'])
  const make = (tag: string) =>
    React.forwardRef<HTMLElement, Record<string, unknown> & { children?: React.ReactNode }>((props, ref) => {
      const clean: Record<string, unknown> = {}
      for (const k of Object.keys(props)) {
        if (k === 'children' || FRAMER_PROPS.has(k)) continue
        clean[k] = props[k]
      }
      return React.createElement(tag, { ...clean, ref }, props.children)
    })
  return {
    motion: { div: make('div') },
    AnimatePresence: ({ children, mode }: { children: React.ReactNode; mode?: string }) => {
      presenceModeMock = mode
      return React.createElement(React.Fragment, null, children)
    },
    useReducedMotion: () => reducedMotionMock,
  }
})

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

let seq = 0
const mkN = (over: Partial<Notification> = {}): Notification => ({
  kind: 'cron', source: 'system', ts: `2026-09-21T10:00:0${seq++}.000Z`, title: `Note ${seq}`, body: 'body text', acked: false, ...over,
})

function renderBanner(opts: { popoverOpen?: boolean; route?: string; activeSlot?: string | null; items?: Notification[]; after?: ReactNode } = {}) {
  const store = createTestStore({
    notifications: { items: opts.items ?? [] } as RootState['notifications'],
    ...(opts.activeSlot !== undefined ? { chat: { activeSlot: opts.activeSlot } as RootState['chat'] } : {}),
  })
  const bellRef = createRef<HTMLButtonElement>()
  const onOpenNote = vi.fn()
  const utils = renderWithProviders(
    <>
      <button ref={bellRef}>bell</button>
      <NotificationBanner bellRef={bellRef} popoverOpen={opts.popoverOpen ?? false} onOpenNote={onOpenNote} after={opts.after} />
    </>,
    { store, route: opts.route ?? '/settings' },
  )
  return { ...utils, store, onOpenNote }
}

const arrive = (n: Notification) => act(() => { dispatchLiveNotification(n) })
const cards = () => screen.queryAllByTestId('notification-banner-card')

beforeEach(() => {
  localStorage.clear()
  mockAck.mockReset().mockResolvedValue({})
  mockNavigate.mockReset()
  mayLeaveMock = true
  isMobileMock = false
  reducedMotionMock = false
  seq = 0
  vi.spyOn(document, 'hasFocus').mockReturnValue(true)
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe("the hub's Do Not Disturb in a crew pane", () => {
  it('holds a routine card, and shows one its own gateway would spare', async () => {
    setHostDndReader(() => ({ until: null, manual: true }))
    onTestFinished(() => setHostDndReader(null))
    renderBanner()
    act(() => { dispatchLiveNotification(mkN({ title: 'Routine report' })) })
    act(() => { dispatchLiveNotification(mkN({ title: 'Pick a color', asks_now: true })) })
    expect(await screen.findByText('Pick a color')).toBeInTheDocument()
    expect(screen.queryByText('Routine report')).toBeNull()
  })
})

describe('NotificationBanner: arrival', () => {
  it('renders a card for a live default-priority note, in a polite live region', () => {
    renderBanner()
    const region = screen.getByTestId('notification-banner-region')
    expect(region.getAttribute('role')).toBe('status')
    expect(cards()).toHaveLength(0)
    arrive(mkN({ title: 'Digest ready' }))
    expect(cards()).toHaveLength(1)
    expect(screen.getByText('Digest ready')).toBeTruthy()
    expect(region.getAttribute('aria-live')).toBe('polite')
  })

  it('a card waiting when Smart notification turns on leaves unless the inbox lists its note', () => {
    renderBanner()
    arrive(mkN({ title: 'Digest ready' }))
    arrive(mkN({ title: 'Pick one', inbox: 'waiting' }))
    expect(cards()).toHaveLength(2)
    try {
      act(() => { keepSmartNotification(true) })
      expect(cards()).toHaveLength(1)
      expect(screen.getByText('Pick one')).toBeTruthy()
    } finally {
      act(() => { keepSmartNotification(false) })
    }
  })

  it('stacks host `after` content in flow below a live card, in the same fixed region', () => {
    // The file-menu result toast shares this corner; rendering it inside the region
    // (not as a second fixed overlay) is what keeps it from covering a feed card.
    renderBanner({ after: <div data-testid="after-slot">Uploaded</div> })
    arrive(mkN({ title: 'Digest ready' }))
    const region = screen.getByTestId('notification-banner-region')
    const after = screen.getByTestId('after-slot')
    expect(region.contains(after)).toBe(true)
    expect(region.lastElementChild).toBe(after)
    const card = cards()[0]
    expect(card.compareDocumentPosition(after) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('never renders passive or silenced notes', () => {
    renderBanner()
    arrive(mkN({ priority: 'passive' }))
    arrive(mkN({ silenced: true, priority: 'passive' }))
    arrive(mkN({ silenced: true }))
    expect(cards()).toHaveLength(0)
  })

  it('does not banner a note added through the store (boot replay path)', () => {
    const { store } = renderBanner()
    act(() => {
      store.dispatch({ type: 'notifications/addNotification', payload: mkN({ title: 'From snapshot' }) })
    })
    expect(cards()).toHaveLength(0)
  })

  it('does not steal focus from the composer on arrival', () => {
    renderBanner()
    const input = document.createElement('input')
    document.body.appendChild(input)
    input.focus()
    arrive(mkN())
    expect(document.activeElement).toBe(input)
    input.remove()
  })

  it('only a critical card hides a relay Crew pane; a passing note leaves the Crew on screen', () => {
    renderBanner()
    arrive(mkN())
    expect(cards()[0].hasAttribute('data-relay-pane-overlay')).toBe(false)
    arrive(mkN({ priority: 'critical', kind: 'approval' }))
    const critical = cards().find(c => c.getAttribute('data-priority') === 'critical')
    expect(critical?.hasAttribute('data-relay-pane-overlay')).toBe(true)
  })

  it('switches to an alert region while a critical card is pending', () => {
    renderBanner()
    arrive(mkN({ priority: 'critical', kind: 'approval' }))
    const region = screen.getByTestId('notification-banner-region')
    expect(region.getAttribute('role')).toBe('alert')
    expect(cards()[0].getAttribute('data-priority')).toBe('critical')
  })

  it('offers no Alert me, Show quietly or Hide on a note that can teach: answers are the bell feed\'s', async () => {
    renderBanner({ after: <NoteFeedbackGateProbe /> })
    arrive(mkN({ title: 'PR merged', learn_bot: 'helper', channel: 'system.monitor' }))
    expect(cards()).toHaveLength(1)
    // The owner, with the switch on: the feed row would show the control now.
    expect((await noteFeedbackGateSettled()).dataset.on).toBe('true')
    expect(within(cards()[0]).queryByRole('radiogroup')).toBeNull()
  })
})

describe('NotificationBanner: publisher withdrawal', () => {
  it('retires withdrawn keyed cards without retiring an unrelated unkeyed card', () => {
    const replaced = mkN({ key: 'poller:ci', priority: 'critical', title: 'Poller down' })
    const replacementView = renderBanner({ items: [replaced] })
    arrive(replaced)
    expect(cards()).toHaveLength(1)
    act(() => {
      replacementView.store.dispatch(addNotification(mkN({
        key: 'poller:ci', priority: 'critical', quiet: true, title: 'Poller recovered',
      })))
    })
    expect(cards()).toHaveLength(0)
    replacementView.unmount()

    const dismissed = mkN({ key: 'poller:build', priority: 'critical', title: 'Build down' })
    const dismissalView = renderBanner({ items: [dismissed] })
    arrive(dismissed)
    act(() => { dismissalView.store.dispatch(dismissNotificationByTs(dismissed.ts)) })
    expect(cards()).toHaveLength(0)
    dismissalView.unmount()

    const unkeyed = mkN({ priority: 'critical', title: 'Approval needed' })
    const unrelatedView = renderBanner({ items: [unkeyed] })
    arrive(unkeyed)
    act(() => { unrelatedView.store.dispatch(dismissNotificationByTs('unrelated-ts')) })
    expect(cards()).toHaveLength(1)
    expect(screen.getByText('Approval needed')).toBeTruthy()
  })
})

describe('NotificationBanner: suppression', () => {
  it('suppresses while the bell popover is open', () => {
    renderBanner({ popoverOpen: true })
    arrive(mkN())
    expect(cards()).toHaveLength(0)
  })

  it('suppresses on the /notifications page', () => {
    renderBanner({ route: '/notifications' })
    arrive(mkN())
    expect(cards()).toHaveLength(0)
  })

  it('suppresses when the setting is OFF, and honours a live flip', () => {
    localStorage.setItem(BANNER_ENABLED_KEY, '0')
    renderBanner()
    arrive(mkN())
    expect(cards()).toHaveLength(0)
    act(() => { saveBannerEnabled(true) })
    arrive(mkN())
    expect(cards()).toHaveLength(1)
    act(() => { saveBannerEnabled(false) })
    expect(cards()).toHaveLength(0)
  })

  it('suppresses a note about the chat on screen while the window is focused', () => {
    renderBanner({ route: '/chat/abc', activeSlot: 'chat-1' })
    arrive(mkN({ slot: 'chat-1' }))
    expect(cards()).toHaveLength(0)
    arrive(mkN({ slot: 'chat-2' }))
    expect(cards()).toHaveLength(1)
  })

  it('banners the active chat when the window is NOT focused', () => {
    vi.spyOn(document, 'hasFocus').mockReturnValue(false)
    renderBanner({ route: '/chat/abc', activeSlot: 'chat-1' })
    arrive(mkN({ slot: 'chat-1' }))
    expect(cards()).toHaveLength(1)
  })

  it('retires pending cards when the popover opens', () => {
    const { rerender, store } = renderBanner()
    arrive(mkN())
    expect(cards()).toHaveLength(1)
    const bellRef = createRef<HTMLButtonElement>()
    rerender(
      <>
        <button ref={bellRef}>bell</button>
        <NotificationBanner bellRef={bellRef} popoverOpen onOpenNote={() => {}} />
      </>,
    )
    void store
    expect(cards()).toHaveLength(0)
  })
})

describe('shouldBannerNote / targetsCurrentView (pure)', () => {
  const base = { enabled: true, popoverOpen: false, pathname: '/settings', activeSlot: null, windowFocused: true }
  it('refuses each suppression case independently', () => {
    const n = mkN()
    expect(shouldBannerNote(n, base)).toBe(true)
    expect(shouldBannerNote(n, { ...base, enabled: false })).toBe(false)
    expect(shouldBannerNote(n, { ...base, popoverOpen: true })).toBe(false)
    expect(shouldBannerNote(n, { ...base, pathname: '/notifications' })).toBe(false)
    expect(shouldBannerNote(mkN({ priority: 'passive' }), base)).toBe(false)
    expect(shouldBannerNote(mkN({ silenced: true }), base)).toBe(false)
  })
  it('with Smart notification on, banners only a note that waits; off, every note as before', () => {
    const held = mkN({ inbox: 'held' })
    const unstamped = mkN()
    const waiting = mkN({ inbox: 'waiting' })
    expect([held, unstamped, waiting].map(n => shouldBannerNote(n, base))).toEqual([true, true, true])
    localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, '1')
    try {
      expect([held, unstamped, waiting].map(n => shouldBannerNote(n, base))).toEqual([false, false, true])
    } finally {
      localStorage.removeItem(SMART_NOTIFICATION_CACHE_KEY)
    }
  })
  it('treats a deep link to the current route as already on screen', () => {
    expect(targetsCurrentView(mkN({ url: '/schedule?job=1' }), { pathname: '/schedule', activeSlot: null, windowFocused: true })).toBe(true)
    expect(targetsCurrentView(mkN({ url: '/schedule' }), { pathname: '/schedule', activeSlot: null, windowFocused: false })).toBe(false)
    expect(targetsCurrentView(mkN({ url: '/schedule' }), { pathname: '/settings', activeSlot: null, windowFocused: true })).toBe(false)
  })
  it('a relay Crew tab over the Notifications page lets a note banner', () => {
    const onFeed = { enabled: true, popoverOpen: false, pathname: '/notifications', activeSlot: null, windowFocused: true }
    expect(shouldBannerNote(mkN(), onFeed)).toBe(false)
    expect(shouldBannerNote(mkN(), { ...onFeed, relayCovered: true })).toBe(true)
  })
  it('a relay Crew tab in front means no local view is on screen, so the note banners', () => {
    expect(targetsCurrentView(mkN({ url: '/schedule' }), { pathname: '/schedule', activeSlot: null, windowFocused: true, relayCovered: true })).toBe(false)
    expect(targetsCurrentView(mkN({ slot: 's1' }), { pathname: '/chat', activeSlot: 's1', windowFocused: true, relayCovered: true })).toBe(false)
    expect(targetsCurrentView(mkN({ slot: 's1' }), { pathname: '/chat', activeSlot: 's1', windowFocused: true, relayCovered: false })).toBe(true)
  })
  it("treats a mate's message as on screen only while its own thread is", () => {
    const ada = mkN({ channel: MEMBER_MESSAGE_CHANNEL, kind: 'agent', slot: 'member-ada', url: '/members?member=Ada', member: { slug: 'ada', name: 'Ada' } })
    const onMembers = { pathname: '/members', activeSlot: null, windowFocused: true }
    expect(targetsCurrentView(ada, { ...onMembers, viewedThread: 'member-ada' })).toBe(true)
    // Another crewmate's thread, or the page with no thread open: the route
    // alone is not this message's view, so it still banners.
    expect(targetsCurrentView(ada, { ...onMembers, viewedThread: 'member-bo' })).toBe(false)
    expect(targetsCurrentView(ada, { ...onMembers, viewedThread: null })).toBe(false)
    expect(targetsCurrentView(ada, { ...onMembers, viewedThread: 'member-ada', windowFocused: false })).toBe(false)
    // The same thread open as a chat is on screen through the chat rule.
    expect(targetsCurrentView(ada, { pathname: '/chat', activeSlot: 'member-ada', windowFocused: true })).toBe(true)
    // Any other note keeps the route rule.
    expect(targetsCurrentView(mkN({ url: '/members?member=Ada' }), { ...onMembers, viewedThread: 'member-bo' })).toBe(true)
  })
  it('treats a stopped-chat alert as on screen only while its own chat is active', () => {
    // Deep link is /chat?sid=<dying slot>; the generic url-path branch would
    // strip the query and match the bare /chat route, so the channel is
    // view-targeted by slot alone.
    const died = mkN({ channel: STOPPED_CHAT_CHANNEL, kind: 'agent', slot: 'chat-A', url: '/chat?sid=chat-A' })
    // Viewing the dying chat: on screen, no banner.
    expect(targetsCurrentView(died, { pathname: '/chat', activeSlot: 'chat-A', windowFocused: true })).toBe(true)
    // On a DIFFERENT chat: the death is elsewhere, so it still banners.
    expect(targetsCurrentView(died, { pathname: '/chat', activeSlot: 'chat-B', windowFocused: true })).toBe(false)
    // On a chat page with no active slot: still banners (not suppressed by the bare /chat path).
    expect(targetsCurrentView(died, { pathname: '/chat', activeSlot: null, windowFocused: true })).toBe(false)
    // Away from the window: nothing is on screen.
    expect(targetsCurrentView(died, { pathname: '/chat', activeSlot: 'chat-A', windowFocused: false })).toBe(false)
  })
  it("treats a Bot's stopped-chat alert as on screen while its DM thread is open", () => {
    const died = mkN({ channel: STOPPED_CHAT_CHANNEL, kind: 'agent', slot: 'member-ada', url: '/members?member=Ada' })
    const onMembers = { pathname: '/members', activeSlot: null, windowFocused: true }
    expect(targetsCurrentView(died, { ...onMembers, viewedThread: 'member-ada' })).toBe(true)
    // Another Bot's thread, or no thread open: the stop is elsewhere.
    expect(targetsCurrentView(died, { ...onMembers, viewedThread: 'member-bo' })).toBe(false)
    expect(targetsCurrentView(died, { ...onMembers, viewedThread: null })).toBe(false)
    expect(targetsCurrentView(died, { ...onMembers, viewedThread: 'member-ada', windowFocused: false })).toBe(false)
  })
})

describe("NotificationBanner: a mate's message", () => {
  afterEach(() => { _resetViewedThreadForTests() })
  const adaNote = () => mkN({ channel: MEMBER_MESSAGE_CHANNEL, kind: 'agent', slot: 'member-ada', url: '/members?member=Ada', title: 'Ada' })

  it('banners on the Members page while another thread is open', () => {
    renderBanner({ route: '/members' })
    setViewedThreadSlot('member-bo')
    arrive(adaNote())
    expect(cards()).toHaveLength(1)
  })

  it('stays in the bell while its own thread is open', () => {
    renderBanner({ route: '/members' })
    setViewedThreadSlot('member-ada')
    arrive(adaNote())
    expect(cards()).toHaveLength(0)
  })
})

describe('NotificationBanner: auto-hide', () => {
  it('removes a default card after the delay without acking it, and pauses while hovered', () => {
    const n = mkN()
    const { store } = renderBanner({ items: [n] })
    vi.useFakeTimers()
    arrive(n)
    expect(cards()).toHaveLength(1)
    // Hover pauses the clock: well past the delay, the card is still there.
    const stack = cards()[0].parentElement!
    fireEvent.pointerEnter(stack)
    act(() => { vi.advanceTimersByTime(BANNER_AUTO_HIDE_MS * 2) })
    expect(cards()).toHaveLength(1)
    fireEvent.pointerLeave(stack)
    act(() => { vi.advanceTimersByTime(BANNER_AUTO_HIDE_MS - 1) })
    expect(cards()).toHaveLength(1)
    act(() => { vi.advanceTimersByTime(2) })
    expect(cards()).toHaveLength(0)
    // Auto-hide is not a read: the bell's unread dot must stay lit.
    expect(store.getState().notifications.items[0].acked).toBe(false)
  })

  it('keeps a critical card past the delay and lets it be dismissed', () => {
    renderBanner()
    vi.useFakeTimers()
    arrive(mkN({ priority: 'critical', title: 'Approve tool' }))
    act(() => { vi.advanceTimersByTime(BANNER_AUTO_HIDE_MS * 3) })
    expect(cards()).toHaveLength(1)
    fireEvent.click(screen.getByTestId('notification-banner-dismiss'))
    expect(cards()).toHaveLength(0)
  })

  it('shares one timer across default cards, restarted by each arrival', () => {
    renderBanner()
    vi.useFakeTimers()
    arrive(mkN())
    act(() => { vi.advanceTimersByTime(BANNER_AUTO_HIDE_MS - 500) })
    arrive(mkN())
    act(() => { vi.advanceTimersByTime(1000) })
    // The first card would have hidden by now on its own clock; the second
    // arrival restarted the shared one.
    expect(cards()).toHaveLength(2)
    act(() => { vi.advanceTimersByTime(BANNER_AUTO_HIDE_MS) })
    expect(cards()).toHaveLength(0)
  })

  it('keeps the card while focus is inside it after the pointer leaves', () => {
    const n = mkN()
    renderBanner({ items: [n] })
    vi.useFakeTimers()
    arrive(n)
    const stack = cards()[0].parentElement!
    const x = screen.getByTestId('notification-banner-dismiss')
    // Keyboard first, pointer second: two independent holds on the same card.
    act(() => { x.focus() })
    fireEvent.pointerEnter(stack)
    // The pointer goes; focus stays. The hold the keyboard took is still on.
    fireEvent.pointerLeave(stack)
    act(() => { vi.advanceTimersByTime(BANNER_AUTO_HIDE_MS * 2) })
    expect(cards()).toHaveLength(1)
    expect(document.activeElement).toBe(x)
  })

  it('keeps the card while the pointer is over it after focus leaves', () => {
    const n = mkN()
    renderBanner({ items: [n] })
    vi.useFakeTimers()
    const outside = document.createElement('button')
    document.body.appendChild(outside)
    arrive(n)
    const stack = cards()[0].parentElement!
    fireEvent.pointerEnter(stack)
    act(() => { screen.getByTestId('notification-banner-dismiss').focus() })
    // Focus leaves the card; the pointer is still resting on it.
    act(() => { outside.focus() })
    act(() => { vi.advanceTimersByTime(BANNER_AUTO_HIDE_MS * 2) })
    expect(cards()).toHaveLength(1)
    // And it still hides once that last hold is released.
    fireEvent.pointerLeave(stack)
    act(() => { vi.advanceTimersByTime(BANNER_AUTO_HIDE_MS + 1) })
    expect(cards()).toHaveLength(0)
  })

  it('starts the clock for the next card after a FOCUSED one was dismissed', () => {
    renderBanner()
    vi.useFakeTimers()
    arrive(mkN())
    // Dismissing the focused button removes it; no blur follows, so the hold
    // it took has to be released by the emptying deck or it outlives the card.
    act(() => { screen.getByTestId('notification-banner-dismiss').focus() })
    fireEvent.click(screen.getByTestId('notification-banner-dismiss'))
    expect(cards()).toHaveLength(0)
    arrive(mkN())
    act(() => { vi.advanceTimersByTime(BANNER_AUTO_HIDE_MS + 1) })
    expect(cards()).toHaveLength(0)
  })

  it('resumes the SURVIVING card after a focused one is dismissed out of a deck', () => {
    renderBanner()
    vi.useFakeTimers()
    arrive(mkN({ title: 'Older' }))
    arrive(mkN({ title: 'Newest' }))
    expect(cards()).toHaveLength(2)
    // Only the top card renders a real card (the rest are blank deck shells),
    // so this is the focus INSIDE the card that is about to be dismissed.
    act(() => { screen.getByTestId('notification-banner-dismiss').focus() })
    fireEvent.click(screen.getByTestId('notification-banner-dismiss'))
    // The deck is NOT empty, so an empty-deck reset never runs — and the
    // unmounted button fired no blur. The hold has no owner left.
    expect(cards()).toHaveLength(1)
    act(() => { vi.advanceTimersByTime(BANNER_AUTO_HIDE_MS * 2) })
    expect(cards()).toHaveLength(0)
  })

  it('keeps a focus hold a SURVIVING card still owns', () => {
    renderBanner()
    vi.useFakeTimers()
    arrive(mkN({ title: 'Older' }))
    arrive(mkN({ title: 'Newest' }))
    // Expanded, both render real cards, so focus can sit in the one that lives.
    fireEvent.click(screen.getByTestId('notification-banner-count'))
    const dismissals = screen.getAllByTestId('notification-banner-dismiss')
    expect(dismissals).toHaveLength(2)
    act(() => { dismissals[1].focus() })
    // The TOP card's close goes; focus is in the second one, which stays.
    fireEvent.click(dismissals[0])
    expect(cards()).toHaveLength(1)
    act(() => { vi.advanceTimersByTime(BANNER_AUTO_HIDE_MS * 2) })
    expect(cards()).toHaveLength(1)
  })

  it('keeps the pointer hold when a card is removed under the cursor', () => {
    renderBanner()
    vi.useFakeTimers()
    arrive(mkN({ title: 'Older' }))
    arrive(mkN({ title: 'Newest' }))
    const stack = cards()[0].parentElement!
    fireEvent.pointerEnter(stack)
    fireEvent.click(screen.getByTestId('notification-banner-dismiss'))
    // The container's box did not move, so the pointer still rests on it and
    // its hold is still owned. Only a real pointerleave releases it.
    expect(cards()).toHaveLength(1)
    act(() => { vi.advanceTimersByTime(BANNER_AUTO_HIDE_MS * 2) })
    expect(cards()).toHaveLength(1)
    fireEvent.pointerLeave(stack)
    act(() => { vi.advanceTimersByTime(BANNER_AUTO_HIDE_MS + 1) })
    expect(cards()).toHaveLength(0)
  })
})

describe('NotificationBanner: stack and interaction', () => {
  it('shows a deck of BLANK shells behind the top card, and expands on the deck edge', () => {
    renderBanner()
    arrive(mkN({ title: 'First', body: 'first body' }))
    arrive(mkN({ title: 'Second', body: 'second body' }))
    arrive(mkN({ title: 'Third', body: 'third body' }))
    const all = cards()
    expect(all).toHaveLength(3)
    // Newest on top, in full; the two older ones peek as the deck.
    expect(all[0].getAttribute('data-deck')).toBeNull()
    expect(all[0].textContent).toContain('Third')
    expect(all[1].getAttribute('data-deck')).toBe('true')
    expect(all[2].getAttribute('data-deck')).toBe('true')
    // The deck cards are material only: no title, body, icon or time can
    // print through the translucent top card.
    for (const shell of all.slice(1)) {
      expect(shell.textContent).toBe('')
      expect(shell.querySelector('svg')).toBeNull()
      expect(shell.querySelector('[data-notification-card]')).toBeNull()
    }
    expect(screen.queryByText('First')).toBeNull()
    expect(screen.queryByText('Second')).toBeNull()
    // The pill reads "N more" and is the finger-sized expand control; each
    // shell is the same control under the same name.
    const pill = screen.getByTestId('notification-banner-count')
    expect(pill.textContent).toBe('Show 2 more')
    expect(screen.getAllByRole('button', { name: 'Show 2 more notifications' })).toHaveLength(3)
    fireEvent.click(pill)
    expect(cards().every(c => c.getAttribute('data-deck') === null)).toBe(true)
    expect(screen.getByText('First')).toBeTruthy()
    expect(screen.queryByTestId('notification-banner-count')).toBeNull()
  })

  it('the pill uses the singular form for one hidden card', () => {
    renderBanner()
    arrive(mkN())
    arrive(mkN())
    expect(screen.getByTestId('notification-banner-count').textContent).toBe('Show 1 more')
    expect(screen.getAllByRole('button', { name: 'Show 1 more notification' })).toHaveLength(2)
  })

  it('a single pending card shows no count pill', () => {
    renderBanner()
    arrive(mkN())
    expect(screen.queryByTestId('notification-banner-count')).toBeNull()
  })

  it('folds the expanded list past four cards into a "+N more in your inbox" line that goes to the inbox page', () => {
    renderBanner()
    for (let i = 0; i < 6; i++) arrive(mkN())
    fireEvent.click(screen.getByTestId('notification-banner-count'))
    expect(cards()).toHaveLength(4)
    fireEvent.click(screen.getByText('+2 more in your inbox'))
    // The same place the popover's "Open inbox" goes, so the word names one place.
    expect(mockNavigate).toHaveBeenCalledWith('/notifications')
    expect(cards()).toHaveLength(0)
  })

  it('over a remote Crew, the inbox line brings the local Crew forward before it navigates', () => {
    const store = createTestStore()
    store.dispatch(setActiveId('remote-crew'))
    const bellRef = createRef<HTMLButtonElement>()
    renderWithProviders(
      <LocalOverlayRoot hidden>
        <NotificationBanner bellRef={bellRef} popoverOpen={false} onOpenNote={vi.fn()} />
      </LocalOverlayRoot>,
      { store, route: '/settings' },
    )
    for (let i = 0; i < 6; i++) arrive(mkN())
    fireEvent.click(screen.getByTestId('notification-banner-count'))
    fireEvent.click(screen.getByText('+2 more in your inbox'))
    expect(store.getState().instances.activeId).toBeNull()
    expect(mockNavigate).toHaveBeenCalledWith('/notifications')
  })

  it('the inbox line is refused by the leave guard like any other navigation', () => {
    mayLeaveMock = false
    renderBanner()
    for (let i = 0; i < 6; i++) arrive(mkN())
    fireEvent.click(screen.getByTestId('notification-banner-count'))
    fireEvent.click(screen.getByText('+2 more in your inbox'))
    expect(mockNavigate).not.toHaveBeenCalled()
    expect(cards()).toHaveLength(4)
  })

  it('shows the newest card alone on mobile, with the close visible at rest', () => {
    isMobileMock = true
    renderBanner()
    arrive(mkN({ title: 'Older' }))
    arrive(mkN({ title: 'Newest' }))
    expect(cards()).toHaveLength(1)
    expect(cards()[0].textContent).toContain('Newest')
    // A touch screen has no hover, so the X cannot be hover-only there.
    const x = screen.getByTestId('notification-banner-dismiss')
    expect(x.className).not.toContain('opacity-0')
    expect(x.className).not.toContain('group-hover')
  })

  it('keeps the close hover-revealed on desktop', () => {
    renderBanner()
    arrive(mkN())
    const x = screen.getByTestId('notification-banner-dismiss')
    expect(x.className).toContain('opacity-0')
    expect(x.className).toContain('group-hover:opacity-50')
  })

  it('pops a dismissed card out of flow and out of hit-testing so the next close lands under the pointer', () => {
    renderBanner()
    arrive(mkN({ priority: 'critical', title: 'First' }))
    arrive(mkN({ priority: 'critical', title: 'Second' }))
    // popLayout: the leaving card stops occupying its slot at once, so the
    // card behind it takes that slot instead of waiting out the exit.
    expect(presenceModeMock).toBe('popLayout')
    const leaving = cards()[0]
    // The top card must be positioned, or its zIndex is ignored and the
    // absolute deck shells paint over it and take its close click.
    expect(leaving.style.position).toBe('relative')
    fireEvent.click(screen.getByTestId('notification-banner-dismiss'))
    expect(cards()).toHaveLength(1)
    expect(cards()[0].textContent).toContain('First')
    expect(screen.getByTestId('notification-banner-dismiss')).toBeTruthy()
    expect(exitTarget({ dx: 24, dy: -38 }, false).pointerEvents).toBe('none')
    expect(exitTarget({ dx: 24, dy: -38 }, true).pointerEvents).toBe('none')
  })

  it('lets a note that re-arrives with the same timestamp be dismissed again', () => {
    renderBanner()
    const note = mkN({ priority: 'critical', title: 'Same note' })
    arrive(note)
    fireEvent.click(screen.getByTestId('notification-banner-dismiss'))
    expect(cards()).toHaveLength(0)
    arrive(note)
    expect(cards()).toHaveLength(1)
    fireEvent.click(screen.getByTestId('notification-banner-dismiss'))
    expect(cards()).toHaveLength(0)
  })

  it('Escape dismisses the whole stack, so the page under it is reachable at once', () => {
    // Dismissing only the top card would let the next one take its place over
    // the page's own controls; one press clears every card, critical included.
    renderBanner()
    arrive(mkN({ title: 'First', priority: 'critical' }))
    arrive(mkN({ title: 'Second' }))
    arrive(mkN({ title: 'Third' }))
    arrive(mkN({ title: 'Fourth' }))
    const region = screen.getByTestId('notification-banner-region')
    expect(region.getAttribute('data-banner-count')).toBe('4')
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(region.getAttribute('data-banner-count')).toBe('0')
  })

  it('an Escape pressed the moment a card appears still dismisses it', async () => {
    // A live note lands from a window event, a default-priority update. When
    // that render runs past the scheduler's 5 ms slice React yields before it
    // runs passive effects, so a listener attached there would miss a press in
    // that gap. A sibling that renders slowly on the same arrival forces it.
    function SlowOnArrival() {
      const [arrived, setArrived] = useState(false)
      useEffect(() => {
        const onLive = () => setArrived(true)
        window.addEventListener(MC_LIVE_NOTIFICATION_EVENT, onLive)
        return () => window.removeEventListener(MC_LIVE_NOTIFICATION_EVENT, onLive)
      }, [])
      if (arrived) {
        const end = performance.now() + 20
        while (performance.now() < end) { /* outlast the scheduler slice */ }
      }
      return null
    }
    renderBanner({ after: <SlowOnArrival /> })

    const g = globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
    const prior = g.IS_REACT_ACT_ENVIRONMENT
    let pressedEscape!: () => void
    const pressed = new Promise<void>(resolve => { pressedEscape = resolve })
    const watch = new MutationObserver(() => {
      if (!document.querySelector('[data-testid="notification-banner-card"]')) return
      watch.disconnect()
      fireEvent.keyDown(document, { key: 'Escape' })
      pressedEscape()
    })
    // Undone even when the test times out, so a failure cannot leak into the next test.
    const restore = () => { watch.disconnect(); g.IS_REACT_ACT_ENVIRONMENT = prior }
    onTestFinished(restore)
    // Let React schedule the arrival as it does in the app, not flush it in act().
    g.IS_REACT_ACT_ENVIRONMENT = false
    watch.observe(document.body, { childList: true, subtree: true })
    dispatchLiveNotification(mkN({ title: 'First' }))
    await pressed
    restore()
    await waitFor(() => expect(cards()).toHaveLength(0))
  })

  it('leaves the cards alone when a focused surface already handled the Escape', () => {
    // The composer's optimize-cancel and dictation-discard both preventDefault
    // the Escape they claim, before it bubbles to document. The banner must
    // read that and keep its card, so one Escape in the composer cancels the
    // optimize (or discards the dictation) without also dismissing a card.
    renderBanner()
    arrive(mkN({ title: 'First' }))
    const handled = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    handled.preventDefault()
    act(() => { document.body.dispatchEvent(handled) })
    expect(cards()).toHaveLength(1)
  })

  it('a body click opens the bell on that note and removes the card', () => {
    const n = mkN({ title: 'Open me' })
    const { onOpenNote } = renderBanner()
    arrive(n)
    fireEvent.click(screen.getByRole('button', { name: 'Open notification: Open me' }))
    expect(onOpenNote).toHaveBeenCalledWith(n.ts)
    expect(cards()).toHaveLength(0)
  })

  it('renders at most two safe url actions and acks on action click', async () => {
    const n = mkN({
      actions: [
        { id: 'a', label: 'Open run', url: '/schedule' },
        { id: 'b', label: 'Bad', url: 'https://evil.example' },
        { id: 'c', label: 'Details', url: '/system' },
        { id: 'd', label: 'Fourth', url: '/apps' },
      ],
    })
    const { store } = renderBanner({ items: [n] })
    arrive(n)
    expect(screen.getByText('Open run')).toBeTruthy()
    expect(screen.getByText('Details')).toBeTruthy()
    expect(screen.queryByText('Bad')).toBeNull()
    expect(screen.queryByText('Fourth')).toBeNull()
    fireEvent.click(screen.getByText('Details'))
    await waitFor(() => expect(cards()).toHaveLength(0))
    expect(store.getState().notifications.items[0].acked).toBe(true)
    expect(mockAck).toHaveBeenCalledWith(n.ts)
  })

  it('over a remote Crew, an action brings the local Crew forward before it navigates', async () => {
    const n = mkN({ actions: [{ id: 'a', label: 'Open run', url: '/schedule' }] })
    const store = createTestStore({ notifications: { items: [n] } as RootState['notifications'] })
    store.dispatch(setActiveId('remote-crew'))
    const bellRef = createRef<HTMLButtonElement>()
    renderWithProviders(
      <LocalOverlayRoot hidden>
        <NotificationBanner bellRef={bellRef} popoverOpen={false} onOpenNote={vi.fn()} />
      </LocalOverlayRoot>,
      { store, route: '/settings' },
    )
    arrive(n)
    fireEvent.click(screen.getByText('Open run'))
    expect(store.getState().instances.activeId).toBeNull()
    await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith('/schedule'))
  })

  it('an action refused by the leave guard acks nothing and keeps the card', async () => {
    mayLeaveMock = false
    const n = mkN({ actions: [{ id: 'a', label: 'Open run', url: '/schedule' }] })
    const { store } = renderBanner({ items: [n] })
    arrive(n)
    fireEvent.click(screen.getByText('Open run'))
    await act(async () => { await Promise.resolve() })
    expect(mockAck).not.toHaveBeenCalled()
    expect(store.getState().notifications.items[0].acked).toBe(false)
    expect(cards()).toHaveLength(1)
  })

  it('a rejected ack restores unread, keeps the card and shows a notice; a retry clears it', async () => {
    mockAck.mockRejectedValueOnce(new Error('network'))
    const n = mkN({ actions: [{ id: 'a', label: 'Open run', url: '/schedule' }] })
    const { store } = renderBanner({ items: [n] })
    arrive(n)
    fireEvent.click(screen.getByText('Open run'))
    const notice = await screen.findByTestId('notification-banner-ack-failed')
    expect(notice.textContent).toContain("Couldn't mark this as read. Try the action again.")
    // The optimistic flip was undone: the server still holds it unread.
    expect(store.getState().notifications.items[0].acked).toBe(false)
    expect(cards()).toHaveLength(1)
    // The action itself is the retry.
    fireEvent.click(screen.getByText('Open run'))
    await waitFor(() => expect(cards()).toHaveLength(0))
    expect(store.getState().notifications.items[0].acked).toBe(true)
  })

  it('an approval card offers a single Review action that opens the bell on it', () => {
    const n = mkN({ kind: 'approval', priority: 'critical' })
    const { onOpenNote } = renderBanner()
    arrive(n)
    fireEvent.click(screen.getByRole('button', { name: 'Review' }))
    expect(onOpenNote).toHaveBeenCalledWith(n.ts)
  })
})

describe('NotificationBanner: swipe to dismiss (mobile)', () => {
  const swipeEl = () => screen.getByTestId('notification-banner-swipe')
  const touch = (x: number, y: number) => ({ pointerId: 7, pointerType: 'touch', clientX: x, clientY: y })
  /** One finger: down at (x0, 100), through each `xs` step, then lifted at the last. */
  const swipe = (steps: Array<[number, number]>) => {
    const el = swipeEl()
    fireEvent.pointerDown(el, touch(...steps[0]))
    for (const s of steps.slice(1)) fireEvent.pointerMove(el, touch(...s))
    fireEvent.pointerUp(el, touch(...steps[steps.length - 1]))
  }

  it('a horizontal swipe past the threshold dismisses the card the way the X does: gone, still unread', () => {
    isMobileMock = true
    const n = mkN()
    const { store } = renderBanner({ items: [n] })
    arrive(n)
    expect(cards()).toHaveLength(1)
    swipe([[200, 100], [230, 102], [300, 104]])
    expect(cards()).toHaveLength(0)
    // Same persistence as the close control: the note is not acked, it waits in the bell.
    expect(mockAck).not.toHaveBeenCalled()
    expect(store.getState().notifications.items[0].acked).toBe(false)
  })

  it('a leftward swipe dismisses too', () => {
    isMobileMock = true
    const n = mkN()
    renderBanner()
    arrive(n)
    swipe([[300, 100], [270, 100], [180, 100]])
    expect(cards()).toHaveLength(0)
  })

  it('a short swipe follows the finger and then snaps back, dismissing nothing', () => {
    isMobileMock = true
    const n = mkN()
    renderBanner()
    arrive(n)
    const el = swipeEl()
    fireEvent.pointerDown(el, touch(200, 100))
    fireEvent.pointerMove(el, touch(215, 100))
    fireEvent.pointerMove(el, touch(240, 100))
    expect(el.style.transform).toBe('translateX(40.0px)')
    expect(el.getAttribute('data-swiping')).toBe('true')
    fireEvent.pointerUp(el, touch(240, 100))
    expect(cards()).toHaveLength(1)
    expect(el.style.transform).toBe('')
    expect(el.getAttribute('data-swiping')).toBeNull()
  })

  it('a downward drag is declined: the card never moves, even if the finger turns sideways later', () => {
    isMobileMock = true
    const n = mkN()
    renderBanner()
    arrive(n)
    const el = swipeEl()
    expect(el.className).toContain('touch-none')
    fireEvent.pointerDown(el, touch(200, 100))
    fireEvent.pointerMove(el, touch(202, 130))
    fireEvent.pointerMove(el, touch(320, 160))
    expect(el.style.transform).toBe('')
    fireEvent.pointerUp(el, touch(320, 160))
    expect(cards()).toHaveLength(1)
  })

  it('an upward swipe past the threshold dismisses the card the way the X does: gone, still unread', () => {
    isMobileMock = true
    const n = mkN()
    const { store } = renderBanner({ items: [n] })
    arrive(n)
    const el = swipeEl()
    // The wrapper must not hand the vertical axis to the browser, or a real
    // engine cancels the upward swipe as a scroll before it can dismiss.
    expect(el.className).toContain('touch-none')
    expect(el.className).not.toContain('touch-pan-y')
    fireEvent.pointerDown(el, touch(200, 200))
    fireEvent.pointerMove(el, touch(202, 185))
    fireEvent.pointerMove(el, touch(204, 150))
    expect(el.style.transform).toBe('translateY(-50.0px)')
    fireEvent.pointerUp(el, touch(205, 110))
    expect(cards()).toHaveLength(0)
    expect(mockAck).not.toHaveBeenCalled()
    expect(store.getState().notifications.items[0].acked).toBe(false)
  })

  it('a short upward swipe follows the finger and then springs back, dismissing nothing', () => {
    isMobileMock = true
    const n = mkN()
    const { onOpenNote } = renderBanner()
    arrive(n)
    vi.useFakeTimers()
    const el = swipeEl()
    fireEvent.pointerDown(el, touch(200, 200))
    fireEvent.pointerMove(el, touch(200, 188))
    fireEvent.pointerMove(el, touch(200, 160))
    expect(el.style.transform).toBe('translateY(-40.0px)')
    // Back down past the rest position: the card stops at rest, it is not pulled down.
    fireEvent.pointerMove(el, touch(200, 230))
    expect(el.style.transform).toBe('')
    fireEvent.pointerMove(el, touch(200, 170))
    fireEvent.pointerUp(el, touch(200, 170))
    expect(cards()).toHaveLength(1)
    expect(el.style.transform).toBe('')
    expect(el.getAttribute('data-swiping')).toBeNull()
    // The release's click is swallowed, as for a sideways snap-back.
    fireEvent.click(screen.getByRole('button', { name: `Open notification: ${n.title}` }))
    expect(onOpenNote).not.toHaveBeenCalled()
  })

  it('an upward swipe the browser cancels springs back', () => {
    isMobileMock = true
    const n = mkN()
    renderBanner()
    arrive(n)
    const el = swipeEl()
    fireEvent.pointerDown(el, touch(200, 200))
    fireEvent.pointerMove(el, touch(200, 185))
    fireEvent.pointerMove(el, touch(200, 90))
    fireEvent.pointerCancel(el, touch(200, 90))
    expect(el.style.transform).toBe('')
    expect(cards()).toHaveLength(1)
  })

  it('a drag that locks sideways stays sideways: turning upward later does not dismiss', () => {
    isMobileMock = true
    const n = mkN()
    renderBanner()
    arrive(n)
    const el = swipeEl()
    fireEvent.pointerDown(el, touch(200, 200))
    fireEvent.pointerMove(el, touch(215, 198))
    fireEvent.pointerMove(el, touch(230, 100))
    expect(el.style.transform).toBe('translateX(30.0px)')
    fireEvent.pointerUp(el, touch(230, 100))
    expect(cards()).toHaveLength(1)
  })

  it('a diagonal drag that crosses the scroll slop before the horizontal lock is declined', () => {
    isMobileMock = true
    const n = mkN()
    renderBanner()
    arrive(n)
    const el = swipeEl()
    fireEvent.pointerDown(el, touch(200, 100))
    fireEvent.pointerMove(el, touch(209, 109))
    fireEvent.pointerMove(el, touch(320, 110))
    expect(el.style.transform).toBe('')
    fireEvent.pointerUp(el, touch(320, 108))
    expect(cards()).toHaveLength(1)
  })

  it('the click a snapped-back swipe releases does not open the note', () => {
    isMobileMock = true
    const n = mkN()
    const { onOpenNote } = renderBanner()
    arrive(n)
    // The swallow is a wall-clock deadline; pin the clock so the release and
    // the click below are measured on the same instant, not on a loaded runner.
    vi.useFakeTimers()
    swipe([[200, 100], [215, 100], [240, 100]])
    fireEvent.click(screen.getByRole('button', { name: `Open notification: ${n.title}` }))
    expect(onOpenNote).not.toHaveBeenCalled()
    // The NEXT tap is an ordinary tap again.
    fireEvent.click(screen.getByRole('button', { name: `Open notification: ${n.title}` }))
    expect(onOpenNote).toHaveBeenCalledWith(n.ts)
  })

  it('a touch that the browser cancels (it took the scroll) snaps back', () => {
    isMobileMock = true
    const n = mkN()
    renderBanner()
    arrive(n)
    const el = swipeEl()
    fireEvent.pointerDown(el, touch(200, 100))
    fireEvent.pointerMove(el, touch(215, 100))
    fireEvent.pointerMove(el, touch(320, 100))
    expect(el.style.transform).toBe('translateX(120.0px)')
    fireEvent.pointerCancel(el, touch(320, 100))
    expect(el.style.transform).toBe('')
    expect(cards()).toHaveLength(1)
  })

  it('the click swallow after a snapped-back swipe expires: a keyboard activation 350ms later opens the note', () => {
    vi.useFakeTimers()
    isMobileMock = true
    const n = mkN()
    const { onOpenNote } = renderBanner()
    arrive(n)
    swipe([[200, 100], [215, 100], [240, 100]])
    // A touch that moved past the browser's tap slop may fire no click at all,
    // so nothing clears the swallow but time. An Enter on the card body (a
    // click with no pointerdown) after the window must go through.
    act(() => { vi.advanceTimersByTime(SWIPE_CLICK_SWALLOW_MS) })
    fireEvent.click(screen.getByRole('button', { name: `Open notification: ${n.title}` }))
    expect(onOpenNote).toHaveBeenCalledWith(n.ts)
  })

  it('a cancelled swipe arms no click swallow: the next keyboard activation still opens the note', () => {
    isMobileMock = true
    const n = mkN()
    const { onOpenNote } = renderBanner()
    arrive(n)
    const el = swipeEl()
    fireEvent.pointerDown(el, touch(200, 100))
    fireEvent.pointerMove(el, touch(215, 100))
    fireEvent.pointerMove(el, touch(260, 100))
    fireEvent.pointerCancel(el, touch(260, 100))
    // A cancel fires no click of its own, so there is nothing to swallow; an
    // Enter on the card body (a click with no pointerdown) must go through.
    fireEvent.click(screen.getByRole('button', { name: `Open notification: ${n.title}` }))
    expect(onOpenNote).toHaveBeenCalledWith(n.ts)
  })

  it('keeps the visible close button beside the swipe on mobile', () => {
    isMobileMock = true
    const n = mkN()
    renderBanner()
    arrive(n)
    expect(screen.getByTestId('notification-banner-dismiss')).toBeTruthy()
  })

  it('does nothing on the desktop layout or for a mouse', () => {
    const n = mkN()
    renderBanner()
    arrive(n)
    swipe([[200, 100], [230, 100], [400, 100]])
    expect(cards()).toHaveLength(1)
    expect(swipeEl().className).not.toContain('touch-none')
    isMobileMock = true
    const m = mkN()
    renderBanner()
    arrive(m)
    const el = screen.getAllByTestId('notification-banner-swipe')[1]
    const mouse = (x: number) => ({ pointerId: 1, pointerType: 'mouse', clientX: x, clientY: 100 })
    fireEvent.pointerDown(el, mouse(200))
    fireEvent.pointerMove(el, mouse(230))
    fireEvent.pointerMove(el, mouse(400))
    fireEvent.pointerUp(el, mouse(400))
    expect(cards()).toHaveLength(2)
  })

  it('snaps back without a transition under reduced motion, with one otherwise', () => {
    isMobileMock = true
    reducedMotionMock = true
    renderBanner()
    arrive(mkN())
    expect(swipeEl().className).not.toContain('transition-transform')
    reducedMotionMock = false
    renderBanner()
    arrive(mkN())
    expect(screen.getAllByTestId('notification-banner-swipe')[1].className).toContain('transition-transform')
  })
})

describe('exit geometry', () => {
  const card = { left: 900, right: 1240, top: 60, bottom: 130, width: 340, height: 70 } as DOMRect
  const bell = { left: 1250, right: 1278, top: 8, bottom: 36, width: 28, height: 28 } as DOMRect

  it('aims the top-right corner of the card at the bell centre', () => {
    expect(computeExitDelta(card, bell)).toEqual({ dx: 1264 - 1240, dy: 22 - 60 })
  })

  it('travels and shrinks with motion, fades only under reduced motion or without a measured bell', () => {
    const full = exitTarget({ dx: 24, dy: -38 }, false)
    expect(full).toMatchObject({ x: 24, y: -38, opacity: 0 })
    expect(full.scale).toBeLessThan(1)
    const reduced = exitTarget({ dx: 24, dy: -38 }, true)
    expect(reduced).toEqual({ opacity: 0, pointerEvents: 'none', transition: { duration: 0.18 } })
    expect(Object.keys(reduced)).not.toContain('x')
    expect(Object.keys(reduced)).not.toContain('scale')
    expect(exitTarget(undefined, false)).toEqual({ opacity: 0, pointerEvents: 'none', transition: { duration: 0.18 } })
  })
})
