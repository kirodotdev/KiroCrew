/** The banner under an SSH Crew, which hides the whole local pane (App.tsx): each case counts
 *  the real banner's cards for one arrival; covers go to both stores, as the gate reads the app store. */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, screen } from '@testing-library/react'
import { createRef, type ReactNode } from 'react'
import { useNavigate, type NavigateFunction } from 'react-router-dom'
import { renderWithProviders, createTestStore } from './helpers'
import NotificationBanner from '../components/notifications/NotificationBanner'
import { dispatchLiveNotification } from '../hooks/notificationEvent'
import { MEMBER_MESSAGE_CHANNEL, STOPPED_CHAT_CHANNEL } from '../hooks/notificationBanner'
import { _resetViewedThreadForTests, setViewedThreadSlot } from '../lib/viewedThread'
import { store as appStore, useAppSelector, type RootState } from '../store'
import { relayPaneClosed, relayPaneOpened, setActiveId } from '../store/instancesSlice'
import { LocalOverlayRoot } from '../components/overlayRoot'
import type { Notification } from '../types'

vi.mock('../api/client', () => ({ api: { notifications: vi.fn().mockResolvedValue({ notifications: [] }), ackNotification: vi.fn().mockResolvedValue({}) } }))

vi.mock('framer-motion', async () => {
  const React = await import('react')
  const SKIP = new Set(['children', 'layout', 'layoutId', 'initial', 'animate', 'exit', 'transition', 'variants', 'custom'])
  const div = React.forwardRef<HTMLElement, Record<string, unknown>>((props, ref) =>
    React.createElement('div', { ...Object.fromEntries(Object.entries(props).filter(([k]) => !SKIP.has(k))), ref }, props.children as React.ReactNode))
  const AnimatePresence = ({ children }: { children: React.ReactNode }) => React.createElement(React.Fragment, null, children)
  return { motion: { div }, AnimatePresence, useReducedMotion: () => false }
})

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

let seq = 0
const mkN = (over: Partial<Notification> = {}): Notification => ({
  kind: 'agent', ts: `2026-12-17T10:00:${String(seq++).padStart(2, '0')}.000Z`, title: `Note ${seq}`, body: 'body text', acked: false, ...over,
})

type Front = 'local' | 'ssh' | 'relay'

/** The local overlay root as App.tsx mounts it: hidden while an SSH Crew is in front. */
function CoveredRoot({ children }: { children: ReactNode }) {
  return <LocalOverlayRoot hidden={useAppSelector(s => s.instances.activeId != null)}>{children}</LocalOverlayRoot>
}
let navigate: NavigateFunction = () => {}
function NavProbe() { navigate = useNavigate(); return null }

/** Render the real banner on `route` with `s1` as the active chat and `front` in front. */
function renderUnder(front: Front, route: string, popoverOpen = false) {
  const store = createTestStore({ chat: { activeSlot: 's1' } as RootState['chat'] })
  for (const s of [store, appStore]) {
    if (front === 'ssh') s.dispatch(setActiveId('ssh-crew'))
    if (front === 'relay') s.dispatch(relayPaneOpened({ id: 'r1', name: 'Team One' }))
  }
  const bellRef = createRef<HTMLButtonElement>()
  renderWithProviders(
    <CoveredRoot>
      <NavProbe />
      <button ref={bellRef}>bell</button>
      <NotificationBanner bellRef={bellRef} popoverOpen={popoverOpen} onOpenNote={vi.fn()} />
    </CoveredRoot>,
    { store, route },
  )
  return store
}

const arrive = (n: Notification) => act(() => { dispatchLiveNotification(n) })
const cards = () => screen.queryAllByTestId('notification-banner-card')

beforeEach(() => { localStorage.clear(); seq = 0; _resetViewedThreadForTests(); vi.spyOn(document, 'hasFocus').mockReturnValue(true) })
afterEach(() => { appStore.dispatch(setActiveId(null)); appStore.dispatch(relayPaneClosed('r1')); _resetViewedThreadForTests(); vi.restoreAllMocks() })

describe('banner under an SSH Crew: no local view is on screen', () => {
  it.each([
    ['a note for the local active chat', '/chat', { slot: 's1' }],
    ['a tool approval the local active chat waits on', '/chat', { kind: 'approval', slot: 's1', approval_id: 'req-1', _local: true }],
    ['a stopped-chat alert for the local active chat', '/chat', { slot: 's1', channel: STOPPED_CHAT_CHANNEL, url: '/chat?sid=s1' }],
    ['a note arriving while the hidden local route is the inbox', '/notifications', {}],
    ['a note whose link is the hidden local route', '/schedule', { kind: 'cron', url: '/schedule' }],
    ['a local approval while a bell sheet slides shut in the hidden overlay root', '/chat', { kind: 'approval', slot: 's1', approval_id: 'req-3', _local: true }, true],
  ] as const)('%s banners while an SSH Crew fills the page', (_name, route, over, sheetClosing = false) => {
    renderUnder('ssh', route, sheetClosing)
    arrive(mkN(over as Partial<Notification>))
    expect(cards()).toHaveLength(1)
  })

  it('a hidden local route turning into the inbox keeps the card until Local comes forward there', () => {
    const store = renderUnder('ssh', '/chat')
    arrive(mkN({ slot: 's1' }))
    act(() => { navigate('/notifications') })
    expect(cards()).toHaveLength(1)
    act(() => { store.dispatch(setActiveId(null)) })
    expect(cards()).toHaveLength(0)
  })

  it('picking an open relay tab from the SSH switcher keeps the card for the inbox the tab still covers', () => {
    const store = renderUnder('ssh', '/notifications')
    arrive(mkN({ kind: 'approval', approval_id: 'req-2', _local: true } as Partial<Notification>))
    act(() => { for (const s of [store, appStore]) s.dispatch(relayPaneOpened({ id: 'r1', name: 'Team One' })) })
    expect(cards()).toHaveLength(1)
  })

  it("a Bot's message whose thread is registered as viewed banners while an SSH Crew covers the Members page", () => {
    renderUnder('ssh', '/members')
    setViewedThreadSlot('mate-1')
    arrive(mkN({ slot: 'mate-1', channel: MEMBER_MESSAGE_CHANNEL, url: '/members?member=mate' }))
    expect(cards()).toHaveLength(1)
  })
})

describe('kinds that behave as before', () => {
  it.each([
    ['Local', 'a note for the active chat on a chat route stays off the banner', '/chat', { slot: 's1' }, 0],
    ['Local', 'a note on the inbox route stays off the banner', '/notifications', {}, 0],
    ['Local', 'a note whose link is the current route stays off the banner', '/schedule', { kind: 'cron', url: '/schedule' }, 0],
    ['Local', 'a note for another chat banners', '/chat', { slot: 's2' }, 1],
    ['A relay Crew tab', 'a note for the local active chat banners', '/chat', { slot: 's1' }, 1],
    ['An SSH Crew', 'a passive note never banners', '/chat', { slot: 's1', priority: 'passive' }, 0],
  ] as const)('%s in front: %s', (front, _name, route, over, count) => {
    renderUnder(front === 'Local' ? 'local' : front === 'An SSH Crew' ? 'ssh' : 'relay', route)
    arrive(mkN(over as Partial<Notification>))
    expect(cards()).toHaveLength(count)
  })
})
