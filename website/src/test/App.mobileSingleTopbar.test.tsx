/**
 * Phone chat page: ONE top bar.
 *
 * Below the breakpoint the chat route used to stack two bars — the shell's
 * (logo, search square, readout capsule, bell) over the chat page's own title
 * row (sessions toggle, title, pop-out, activity panel). This pins the merged
 * shape at the SHELL end of the hand-off:
 *
 *  - on /chat the header is the `topbar-single` variant with the chat page's
 *    two portal targets, and without the nav-drawer logo, the search square or
 *    the readout capsule;
 *  - the shell hands the chat page its main-navigation RAIL through
 *    `MobileNavRailContext`, built from the same registry the desktop rail
 *    uses (the Chat row is the active one, Settings is there, Search is pinned);
 *  - every other phone page keeps the logo -> nav drawer, loses the search
 *    square and the capsule, and still has THREE in-flow header children, so
 *    the actions group cannot be auto-placed into the `auto` centre track.
 *
 * The ChatPage stub stands in for the real page's consumer side (covered in
 * ChatPage.mobileSingleTopbar.test.tsx) and renders whatever rail it is handed.
 */
import { useLayoutEffect, useState } from 'react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { captureMockDefaults } from './mockDefaults'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { useLocation } from 'react-router-dom'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import { relayPaneOpened } from '../store/instancesSlice'
import { noteTransportRejection } from '../api/transportHealth'
import { renderWithProviders } from './helpers'
import { LAZY_ROUTE_CHUNK } from './lazyRouteChunk'
import App from '../App'
import { api } from '../api/client'
import { useMobileNavRail, useMobileRosterBar } from '../components/MobileNavRailContext'
import { NavigationLeaveGuardProvider, useRegisterNavigationLeaveGuard } from '../components/NavigationLeaveGuard'

function ChatPageStub() {
  const rail = useMobileNavRail()
  return (
    <div data-testid="chat-page">
      {rail ? rail({ onActivate: () => {} }) : <span data-testid="no-rail" />}
    </div>
  )
}
vi.mock('../pages/ChatPage', () => ({
  default: ChatPageStub,
}))
vi.mock('../pages/SettingsPage', () => ({ default: () => <div data-testid="settings-page">SettingsPage</div> }))
/** Records the host drawer's close, so a case can tell a close from a navigation. */
const membersRailActivate = vi.hoisted(() => ({ calls: 0, mayLeave: true, bar: 'open' as 'open' | 'pending' | 'roster' | 'silent', crash: false }))
function MembersPageStub() {
  const rail = useMobileNavRail()
  // Stands in for the page reporting which bar it needs, and `gone` on unmount.
  const reportRosterBar = useMobileRosterBar()
  useLayoutEffect(() => {
    const bar = membersRailActivate.bar
    if (bar !== 'silent') reportRosterBar?.(bar)
  }, [reportRosterBar])
  useLayoutEffect(() => (reportRosterBar ? () => reportRosterBar('roster') : undefined), [reportRosterBar])
  // A throw after mount, which the route's error boundary catches.
  const [crashed, setCrashed] = useState(false)
  if (crashed) throw new Error('mates page crashed')
  // Stands in for the page's unsaved-draft guard (a Profile schedule form).
  useRegisterNavigationLeaveGuard(() => membersRailActivate.mayLeave)
  const loc = useLocation()
  return (
    <div data-testid="members-page-stub" data-path={loc.pathname}>
      {rail ? rail({ onActivate: () => { membersRailActivate.calls += 1 } }) : <span data-testid="no-rail" />}
      <button type="button" data-testid="members-stub-crash" onClick={() => setCrashed(true)}>crash</button>
    </div>
  )
}
vi.mock('../pages/members/MembersPage', () => ({ default: MembersPageStub }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: vi.fn(() => ({ agents: [{ name: 'kirocrew' }], defaultAgent: 'kirocrew' })) }))
vi.mock('../providers/context', () => ({ useProvider: () => ({ id: 'acp' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span>, Lightbox: () => null }))
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    status: vi.fn().mockResolvedValue({ uptime: '1h', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0 }),
    sessionsUsage: vi.fn().mockResolvedValue({ usage: null }),
    // The owner's tab: with no answer here the owner check fails, and the nav avatar drops the account's initials.
    viewerOwnerOk: vi.fn().mockResolvedValue(true),
    listApps: vi.fn().mockResolvedValue([]),
    // Command Bar off, so the Search labels and the dialog below are the palette's;
    // the launcher's own labels are pinned in QuickSearchSurface.test.tsx.
    kirocrewConfig: vi.fn().mockResolvedValue({ agent: { acp_backend: 'claude' }, dashboard: { command_bar_enabled: false } }),
    system: vi.fn().mockResolvedValue({ mem_used_gb: 4.0, mem_total_gb: 16.0, cpu_pct: 25.0, disk_total_gb: 100.0, disk_free_gb: 60.0 }),
    chatSlotAgent: vi.fn().mockResolvedValue({}),
    chatSlotReasoningEffort: vi.fn().mockResolvedValue({}),
    chatSlotModel: vi.fn().mockResolvedValue({}),
    chatMode: vi.fn().mockResolvedValue({}),
    listInstances: vi.fn().mockResolvedValue({ instances: [], warm_set_cap: 5 }),
    themes: vi.fn().mockResolvedValue({ themes: [] }),
    themeDetail: vi.fn().mockResolvedValue({}),
    themeBoot: vi.fn().mockResolvedValue({ mode: '', color: '', onboarded: true, import_onboarded: true }),
    updateThemeConfig: vi.fn().mockResolvedValue({}),
    onboardingImportScan: vi.fn().mockResolvedValue({ sources: [], skipped: [], merge_only: true }),
    onboardingImportState: vi.fn().mockResolvedValue({}),
    beaconStatus: vi.fn().mockResolvedValue({ enabled: true, would_send: true, reason: 'ready', endpoint_configured: true, env_override: false, env_var: 'KIROCREW_TELEMETRY_DISABLED' }),
    patchConfig: vi.fn().mockResolvedValue({}),
    createChatSlot: vi.fn().mockResolvedValue({ key: 's', title: 's', messages: 0, running: false }),
    chatSlotContext: vi.fn().mockResolvedValue({ ok: true }),
    sendChat: vi.fn().mockResolvedValue({ ok: true }),
  },
  isAuthBannerShown: vi.fn(() => false),
  ApiError: class ApiError extends Error {
    status: number
    constructor(status: number, message: string) { super(message); this.status = status }
  },
}))

// Phone: the mobile media query matches. useIsMobile subscribes to exactly this
// query, so every consumer in the shell sees the narrow layout.
Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((query: string) => ({
    matches: query === '(max-width: 767px)',
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  })),
})
globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as typeof ResizeObserver

const header = () => document.querySelector('header.topbar') as HTMLElement
/** Ceiling for a wait behind App's React.lazy route boundary. */
const LAZY_ROUTE = { timeout: 5000 }
const flowChildren = (el: HTMLElement) => [...el.children].filter(c => !c.className.includes('absolute'))

// Each test starts from these mocks' own answers: a cleared mock keeps the answer
// an earlier test set, and the next test would read it.
const restoreApiDefaults = captureMockDefaults(api)
beforeEach(restoreApiDefaults)

describe('phone chat page: one top bar', () => {
  it('renders the single-bar variant with the chat page portal targets and none of the old shell controls', async () => {
    localStorage.setItem('mc-onboarded', '1')
    renderWithProviders(<App />, { route: '/chat' })
    await screen.findByTestId('chat-page')
    const h = header()
    expect(h).toHaveClass('topbar-single')
    // The two hand-off points the chat page fills: title slot in the centre
    // cell, overflow-menu slot after the bell.
    expect(within(h).getByTestId('mobile-topbar-slot')).toBeInTheDocument()
    const trail = within(h).getByTestId('mobile-topbar-trail-slot')
    const bell = within(h).getByRole('button', { name: 'Notifications' })
    expect(bell.compareDocumentPosition(trail) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    // The trailing cell holds exactly two things: the bell and the page's
    // menu slot. The update pill and extension widgets live in the leading
    // cell, so a pending update cannot make this a three-control group.
    expect([...trail.parentElement!.children]).toHaveLength(2)
    expect(trail.parentElement).toHaveClass('tb-trail')
    // Gone from the bar: the nav-drawer logo (the rail is the page's nav now),
    // the search square (Search is pinned in the rail) and the readout capsule.
    expect(within(h).queryByRole('button', { name: 'Open menu' })).toBeNull()
    expect(within(h).queryByRole('button', { name: 'Search sessions, files, and commands' })).toBeNull()
    expect(h.querySelector('.tb-capsule')).toBeNull()
    // Three in-flow cells — and NOT the inline-size-contained groups: a size
    // container in the variant's `auto` side tracks would collapse to its
    // padding (topbarMenuButtonNarrow.test.ts records the measurement).
    const flow = flowChildren(h)
    expect(flow).toHaveLength(3)
    for (const cell of flow) {
      expect(cell).not.toHaveClass('tb-left')
      expect(cell).not.toHaveClass('tb-right')
    }
    expect(flow[1]).toHaveAttribute('id', 'mobile-topbar-slot')
  })

  it('hands the chat page a rail built from the nav registry, with Search pinned', async () => {
    localStorage.setItem('mc-onboarded', '1')
    renderWithProviders(<App />, { route: '/chat' })
    const rail = await screen.findByTestId('mobile-nav-rail')
    expect(screen.queryByTestId('no-rail')).toBeNull()
    // Rows come from the same registry the desktop rail renders: the surface
    // labels are the accessible names, and the current page's row is active.
    const chat = within(rail).getByRole('button', { name: 'Sessions' })
    expect(chat).toHaveClass('nav-active')
    expect(chat).toHaveClass('rounded-xl')
    // Each tile carries a visible caption: a finger cannot summon the desktop
    // rail's hover tip, and an icon-only Artifacts glyph was unreadable cold.
    expect(chat).toHaveTextContent('Sessions')
    expect(within(rail).getByRole('button', { name: 'Account & Settings' })).not.toHaveClass('nav-active')
    // Search moved here from the bar, same label, same command palette.
    expect(within(rail).getByTestId('mobile-nav-rail-search')).toHaveAccessibleName('Search sessions, files, and commands')
    // The brand mark is a control (home = chat root), not an inert picture in
    // the position every other app puts a tappable logo.
    expect(within(rail).getByTestId('mobile-nav-rail-home')).toHaveAccessibleName()
    // Every tile carries a visible caption: a finger cannot summon the desktop
    // rail's hover tip, so the full Customize name stays visible.
    const customize = within(rail).getByRole('button', { name: 'Customize' })
    expect(customize).toHaveTextContent('Customize')
    expect(within(rail).getByRole('button', { name: 'Account & Settings' })).toHaveTextContent('Account & Settings')
    // The rail is the last row-set before Search; nothing in it is a text label
    // (icon-only, 56px wide), so every row must be named.
    for (const row of within(rail).getAllByRole('button')) expect(row).toHaveAccessibleName()
    // Like the desktop rail, everything above Account & Settings and Search scrolls as
    // ONE region, so 14 installed apps cannot push Account & Settings off the bottom of
    // the screen and no group scrolls in a frame of its own.
    expect(rail).toHaveClass('overflow-hidden')
    expect(rail).not.toHaveClass('overflow-y-auto')
    const scroller = within(rail).getByTestId('mobile-nav-rail-scroller')
    expect(scroller).toHaveClass('overflow-y-auto', 'flex-1', 'min-h-0')
    expect(scroller.querySelectorAll('.overflow-y-auto')).toHaveLength(0)
    expect(scroller).toContainElement(within(rail).getByTestId('mobile-nav-rail-home'))
    expect(scroller).toContainElement(customize)
    expect(scroller).not.toContainElement(within(rail).getByTestId('mobile-nav-rail-search'))
    expect(scroller).not.toContainElement(within(rail).getByRole('button', { name: 'Account & Settings' }))
  })

  it('carries Library and Terminal on the rail, and leaves out Developer and Connect-your-phone', async () => {
    localStorage.setItem('mc-onboarded', '1')
    localStorage.setItem('mc-dev-mode', '1')
    try {
      renderWithProviders(<App />, { route: '/chat' })
      const rail = await screen.findByTestId('mobile-nav-rail')
      expect(within(rail).getByRole('button', { name: 'Library' })).toBeInTheDocument()
      // Developer lives in Settings > Developer; the old dev-mode key adds nothing.
      expect(within(rail).queryByRole('button', { name: 'Developer' })).toBeNull()
      // Terminal toggles the docked panel from the chat page itself, without a
      // detour through another page's nav drawer. It sits after the apps, with
      // Capabilities, behind the divider.
      const terminal = within(rail).getByRole('button', { name: 'Terminal' })
      expect(terminal).toHaveAttribute('aria-pressed', 'false')
      expect(within(rail).queryByRole('button', { name: /connect your phone/i })).toBeNull()
      expect(within(rail).getByTestId('mobile-nav-rail-secondary')).toContainElement(terminal)
    } finally {
      localStorage.removeItem('mc-dev-mode')
    }
  })

  it('keeps the logo -> nav drawer on other phone pages and still has three in-flow header cells', async () => {
    localStorage.setItem('mc-onboarded', '1')
    renderWithProviders(<App />, { route: '/settings' })
    await screen.findByTestId('settings-page', undefined, LAZY_ROUTE_CHUNK)
    const h = header()
    expect(h).not.toHaveClass('topbar-single')
    expect(within(h).getByRole('button', { name: 'Open menu' })).toBeInTheDocument()
    expect(within(h).queryByTestId('mobile-topbar-slot')).toBeNull()
    expect(within(h).queryByRole('button', { name: 'Search sessions, files, and commands' })).toBeNull()
    expect(h.querySelector('.tb-capsule')).toBeNull()
    expect(within(h).getByRole('button', { name: 'Notifications' })).toBeInTheDocument()
    // The empty centre spacer keeps the third in-flow child, so the actions
    // group is not auto-placed into the `auto` centre track.
    const flow = flowChildren(h)
    expect(flow).toHaveLength(3)
    expect(flow[0]).toHaveClass('tb-left')
    expect(flow[1]).toHaveAttribute('data-testid', 'topbar-centre-spacer')
    expect(flow[2]).toHaveClass('tb-right')
    // No rail off the chat route.
    expect(screen.queryByTestId('mobile-nav-rail')).toBeNull()
  })

  it('hands the Mates page the same rail for its roster drawer; Home asks the page before leaving', async () => {
    localStorage.setItem('mc-onboarded', '1')
    membersRailActivate.calls = 0
    membersRailActivate.mayLeave = false
    renderWithProviders(<NavigationLeaveGuardProvider><App /></NavigationLeaveGuardProvider>, { route: '/members?member=alpha' })
    // `/members` is a React.lazy route: the stub (and the rail it renders) only
    // appears once that chunk resolves, so the wait names its own ceiling.
    const rail = await screen.findByTestId('mobile-nav-rail', undefined, LAZY_ROUTE)
    expect(screen.getByTestId('members-page-stub')).toContainElement(rail)
    // With a crewmate open the page shares the chat page's single bar: its
    // header moves into the centre slot, and the logo trigger is gone.
    expect(header()).toHaveClass('topbar-single')
    expect(within(header()).getByTestId('mobile-topbar-slot')).toBeInTheDocument()
    expect(within(header()).queryByRole('button', { name: 'Open menu' })).toBeNull()
    expect(within(header()).getByRole('button', { name: 'Notifications' })).toBeInTheDocument()
    // Home leaves for the chat root WITHOUT closing the host drawer first: that
    // close pops the drawer's duplicate entry, which would land after the
    // replace and carry the user back to the crewmate.
    // A draft the page's leave guard refuses to drop keeps the user on the page.
    fireEvent.click(within(rail).getByTestId('mobile-nav-rail-home'))
    expect(screen.getByTestId('members-page-stub')).toBeInTheDocument()
    membersRailActivate.mayLeave = true
    fireEvent.click(within(rail).getByTestId('mobile-nav-rail-home'))
    // Leaving swaps in the lazy `/chat` route, behind the same boundary.
    await waitFor(() => expect(screen.queryByTestId('members-page-stub')).toBeNull(), LAZY_ROUTE)
    expect(membersRailActivate.calls).toBe(0)
  })

  it('keeps the regular bar on the bare Mates roster, which has no drawer to reach the navigation from', async () => {
    localStorage.setItem('mc-onboarded', '1')
    membersRailActivate.bar = 'roster'
    try {
      renderWithProviders(<NavigationLeaveGuardProvider><App /></NavigationLeaveGuardProvider>, { route: '/members' })
      await screen.findByTestId('members-page-stub', undefined, LAZY_ROUTE)
      expect(header()).not.toHaveClass('topbar-single')
      expect(within(header()).getByRole('button', { name: 'Open menu' })).toBeInTheDocument()
    } finally {
      membersRailActivate.bar = 'open'
    }
  })

  it('keeps the regular bar for a ?member= link the page cannot open, since the page report wins over the URL', async () => {
    localStorage.setItem('mc-onboarded', '1')
    membersRailActivate.bar = 'roster'
    try {
      renderWithProviders(<NavigationLeaveGuardProvider><App /></NavigationLeaveGuardProvider>, { route: '/members?member=ghost' })
      await screen.findByTestId('members-page-stub', undefined, LAZY_ROUTE)
      expect(header()).not.toHaveClass('topbar-single')
      expect(within(header()).getByRole('button', { name: 'Open menu' })).toBeInTheDocument()
    } finally {
      membersRailActivate.bar = 'open'
    }
  })

  it('gives a bare /members the single bar before the page reports, so a landing does not flash the logo row', async () => {
    localStorage.setItem('mc-onboarded', '1')
    membersRailActivate.bar = 'silent'
    try {
      renderWithProviders(<NavigationLeaveGuardProvider><App /></NavigationLeaveGuardProvider>, { route: '/members' })
      await screen.findByTestId('members-page-stub', undefined, LAZY_ROUTE)
      expect(header()).toHaveClass('topbar-single')
      // No logo row: the bar's one way to the navigation is the slot's toggle.
      expect(within(header()).getAllByRole('button', { name: 'Open menu' })).toEqual([screen.getByTestId('mobile-topbar-nav-toggle')])
    } finally {
      membersRailActivate.bar = 'open'
    }
  })

  it('keeps the single bar while the page is still reading, so the bar does not change under a slow read', async () => {
    localStorage.setItem('mc-onboarded', '1')
    membersRailActivate.bar = 'pending'
    try {
      renderWithProviders(<NavigationLeaveGuardProvider><App /></NavigationLeaveGuardProvider>, { route: '/members' })
      await screen.findByTestId('members-page-stub', undefined, LAZY_ROUTE)
      expect(header()).toHaveClass('topbar-single')
      // The bar is never empty while it reads: its first control is a toggle
      // for the nav drawer, and it opens it.
      const toggle = within(screen.getByTestId('mobile-topbar-slot')).getByTestId('mobile-topbar-nav-toggle')
      expect(within(header()).getAllByRole('button', { name: 'Open menu' })).toEqual([toggle])
      expect(toggle).toHaveAttribute('aria-expanded', 'false')
      fireEvent.click(toggle)
      await waitFor(() => expect(toggle).toHaveAttribute('aria-expanded', 'true'))
    } finally {
      membersRailActivate.bar = 'open'
    }
  })

  it('drops the nav toggle once the page has a crewmate open, whose header carries its own drawer toggle', async () => {
    localStorage.setItem('mc-onboarded', '1')
    renderWithProviders(<NavigationLeaveGuardProvider><App /></NavigationLeaveGuardProvider>, { route: '/members?member=alpha' })
    await screen.findByTestId('members-page-stub', undefined, LAZY_ROUTE)
    expect(header()).toHaveClass('topbar-single')
    expect(screen.queryByTestId('mobile-topbar-nav-toggle')).toBeNull()
  })

  it('shows the update pill, with its text, beside the bell on the Mates single bar, which has no overflow menu', async () => {
    localStorage.setItem('mc-onboarded', '1')
    const status = vi.mocked(api.status)
    status.mockResolvedValue({ uptime: '1h', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0, update_available: true } as Awaited<ReturnType<typeof api.status>>)
    try {
      renderWithProviders(<NavigationLeaveGuardProvider><App /></NavigationLeaveGuardProvider>, { route: '/members?member=alpha' })
      await screen.findByTestId('members-page-stub', undefined, LAZY_ROUTE)
      expect(header()).toHaveClass('topbar-single')
      const pill = await within(header()).findByTestId('update-pill', undefined, LAZY_ROUTE)
      // In the trailing cell, before the bell: two controls, not three.
      const trail = pill.closest('.tb-trail') as HTMLElement
      expect(trail).not.toBeNull()
      expect(within(trail).getByRole('button', { name: 'Notifications' })).toBeInTheDocument()
      // A bare download glyph did not say "update": the label stays visible.
      const label = within(pill).getByText('Update available')
      expect(label.className).not.toMatch(/(^|\s)hidden(\s|$)/)
    } finally {
      status.mockResolvedValue({ uptime: '1h', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0 } as Awaited<ReturnType<typeof api.status>>)
    }
  })

  it('gives the regular bar back when the Mates page is taken down by its error boundary', async () => {
    localStorage.setItem('mc-onboarded', '1')
    const quiet = vi.spyOn(console, 'error').mockImplementation(() => {})
    try {
      renderWithProviders(<NavigationLeaveGuardProvider><App /></NavigationLeaveGuardProvider>, { route: '/members?member=alpha' })
      await screen.findByTestId('members-page-stub', undefined, LAZY_ROUTE)
      expect(header()).toHaveClass('topbar-single')
      fireEvent.click(screen.getByTestId('members-stub-crash'))
      await waitFor(() => expect(screen.queryByTestId('members-page-stub')).toBeNull())
      expect(header()).not.toHaveClass('topbar-single')
      expect(within(header()).getByRole('button', { name: 'Open menu' })).toBeInTheDocument()
    } finally {
      quiet.mockRestore()
    }
  })

  it('shows a reconnecting strip under the bar while the socket is down, since the phone has no capsule dot', async () => {
    localStorage.setItem('mc-onboarded', '1')
    const { store } = renderWithProviders(<App />, { route: '/settings' })
    await screen.findByTestId('settings-page', undefined, LAZY_ROUTE_CHUNK)
    // The page's first socket is still opening: nothing has failed yet (#34947).
    expect(screen.queryByTestId('mobile-offline-strip')).toBeNull()
    // Drive the transport state explicitly rather than resting on the store's
    // initial value. The strip is the only generic
    // offline signal below the breakpoint, and it hangs off the bar out of
    // its grid flow.
    act(() => { store.dispatch(sseDisconnected()) })
    const strip = screen.getByTestId('mobile-offline-strip')
    expect(strip).toHaveTextContent('Gateway offline')
    // An ErrorNotice that announces itself: nothing else on the phone speaks the outage.
    expect(strip).toHaveAttribute('role', 'alert')
    // Its words sit on the danger tint, so they take the tint's contrast-safe text token.
    expect(within(strip).getByText(/Gateway offline/)).toHaveClass('text-danger-text')
    expect(strip.parentElement).toBe(header())
    expect(strip).toHaveClass('absolute')
    // It hangs over the top of <main>: a readout must not swallow the taps
    // and scroll starts that land there.
    expect(strip).toHaveClass('pointer-events-none')
    // Above the Crewmates identity stack (fixed, z-30, same stacking context),
    // whose hanging name chip would otherwise hide the centred message.
    expect(strip).toHaveClass('z-40')
    expect(strip).not.toHaveClass('z-[1]')
    await act(async () => { store.dispatch(sseConnected()) })
    expect(screen.queryByTestId('mobile-offline-strip')).toBeNull()
  })

  it('gives way to the connection banner, so a phone shows one offline sign, and comes back without it', async () => {
    localStorage.setItem('mc-onboarded', '1')
    const { store } = renderWithProviders(<App />, { route: '/settings' })
    await screen.findByTestId('settings-page', undefined, LAZY_ROUTE_CHUNK)
    act(() => { store.dispatch(sseDisconnected()) })
    expect(screen.getByTestId('mobile-offline-strip')).toBeInTheDocument()
    act(() => { noteTransportRejection('/api/teams', new TypeError('Failed to fetch'), Date.now()) }) // flake-ok: a send time; only its order with the module's own Date.now() counts
    expect(screen.getByTestId('connection-banner')).toBeInTheDocument()
    expect(screen.queryByTestId('mobile-offline-strip')).toBeNull()
    // A remote crew's pane covers the page and its banner: the strip speaks again.
    act(() => { store.dispatch(relayPaneOpened({ id: 'crew-a', name: 'A' })) })
    expect(screen.queryByTestId('connection-banner')).toBeNull()
    expect(screen.getByTestId('mobile-offline-strip')).toBeInTheDocument()
  })

  it('announces not signed in, with no gateway or expiry claim, to a browser that never signed in', async () => {
    localStorage.setItem('mc-onboarded', '1')
    const { isAuthBannerShown } = await import('../api/client')
    const { noteNotSignedIn } = await import('../api/signInState')
    vi.mocked(isAuthBannerShown).mockReturnValue(true)
    noteNotSignedIn(true)
    try {
      const { store } = renderWithProviders(<App />, { route: '/settings' })
      await screen.findByTestId('settings-page', undefined, LAZY_ROUTE_CHUNK)
      act(() => { store.dispatch(sseDisconnected()) })
      const status = screen.getByTestId('mobile-offline-sr')
      expect(status).toHaveTextContent(/not signed in/i)
      expect(status.textContent).not.toMatch(/gateway|offline|expired/i)
    } finally {
      vi.mocked(isAuthBannerShown).mockReturnValue(false)
    }
  })

  it('stays quiet while the socket is down for an expired session, which has its own banner', async () => {
    localStorage.setItem('mc-onboarded', '1')
    const { isAuthBannerShown } = await import('../api/client')
    vi.mocked(isAuthBannerShown).mockReturnValue(true)
    try {
      const { store } = renderWithProviders(<App />, { route: '/settings' })
      await screen.findByTestId('settings-page', undefined, LAZY_ROUTE_CHUNK)
      // Same explicit transport state as above, or `connected` may already be
      // on and the absence below would prove nothing about the auth gate.
      act(() => { store.dispatch(sseDisconnected()) })
      // "Reconnecting" would point the user at the transport when pasting a
      // token is the fix; the auth banner carries that message.
      expect(screen.queryByTestId('mobile-offline-strip')).toBeNull()
      // ...visibly. The banner has no live region, so the phone keeps the
      // capsule's sr-only announcement of the auth-specific cause.
      expect(screen.getByTestId('mobile-offline-sr')).toHaveAttribute('role', 'status')
      expect(screen.getByTestId('mobile-offline-sr')).toHaveTextContent(/session expired/i)
    } finally {
      vi.mocked(isAuthBannerShown).mockReturnValue(false)
    }
    // Search left the bar, so the nav drawer -- the one surface every non-chat
    // phone page opens -- carries it as a row, same label, same palette.
    const h = header()
    fireEvent.click(within(h).getByRole('button', { name: 'Open menu' }))
    const nav = await screen.findByRole('navigation', { name: 'Main navigation' })
    fireEvent.click(within(nav).getByRole('button', { name: 'Search sessions, files, and commands' }))
    expect(await screen.findByRole('dialog', { name: 'Search everywhere' })).toBeInTheDocument()
  })

  // The desktop opens the account modal (balance, sign-in state) from the
  // readout capsule's credits segment; the phone renders no capsule and no
  // account row: its Account & Settings tile carries the account's initials and
  // leads to Settings -> Kiro account, whose Credits section shows the balance.
  it('draws an empty person avatar on the Account & Settings tile with no reading', async () => {
    localStorage.setItem('mc-onboarded', '1')
    renderWithProviders(<App />, { route: '/chat' })
    const rail = await screen.findByTestId('mobile-nav-rail')
    const tile = await within(rail).findByRole('button', { name: 'Account & Settings' })
    expect(within(tile).getByTestId('account-avatar-empty')).toBeInTheDocument()
    expect(within(rail).queryByRole('button', { name: 'Kiro Account' })).toBeNull()
  })

  it("draws the account's initials on the tile and offers no Kiro Account entry in either drawer", async () => {
    localStorage.setItem('mc-onboarded', '1')
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { acp_backend: 'kiro' } })
    vi.mocked(api.sessionsUsage).mockResolvedValue({
      usage: { credits_plan: 1000, credits_used: 250, email: 'zezhen.xu@example.com', account_type: 'IamIdentityCenter' },
    } as never)
    try {
      const { unmount } = renderWithProviders(<App />, { route: '/chat' })
      const rail = await screen.findByTestId('mobile-nav-rail')
      const tile = await within(rail).findByRole('button', { name: 'Account & Settings' })
      expect(await within(tile).findByTestId('account-avatar-initials')).toHaveTextContent('ZX')
      expect(within(rail).queryByRole('button', { name: 'Kiro Account' })).toBeNull()
      unmount()

      // Every other phone page: the nav drawer has no account row either.
      renderWithProviders(<App />, { route: '/settings' })
      await screen.findByTestId('settings-page', undefined, LAZY_ROUTE_CHUNK)
      fireEvent.click(within(header()).getByRole('button', { name: 'Open menu' }))
      const nav = await screen.findByRole('navigation', { name: 'Main navigation' })
      const row = await within(nav).findByRole('button', { name: 'Account & Settings' })
      expect(await within(row).findByTestId('account-avatar-initials')).toHaveTextContent('ZX')
      expect(within(nav).queryByRole('button', { name: 'Kiro Account' })).toBeNull()
    } finally {
      vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { acp_backend: 'claude' } })
      vi.mocked(api.sessionsUsage).mockResolvedValue({ usage: null } as never)
    }
  })

  it('sizes the brand-mark glyphs on the Mates drawer rail like every other 20px tile', async () => {
    localStorage.setItem('mc-onboarded', '1')
    renderWithProviders(<App />, { route: '/members?member=alpha' })
    const rail = await screen.findByTestId('mobile-nav-rail', undefined, LAZY_ROUTE)
    // The two-ghost Crewmates mark and Customize's ghost are BrandGlyph spans
    // with an inline 16px width/height. Only an `!important` rule on the
    // glyph slot beats that, so the tile must size every child of the slot
    // that way -- a `>svg` rule reaches the Lucide glyphs only, which left
    // these two at 16px beside 20px neighbours.
    const marks = [
      within(rail).getByTestId('crew-member-mark'),
      within(rail).getByTestId('kiro-ghost-mark'),
    ]
    for (const mark of marks) {
      expect(mark.style.width).toBe('16px')
      expect(mark.parentElement).toHaveClass('app-icon-nav')
      const tile = mark.closest('.nav-item') as HTMLElement
      expect(tile).toHaveClass('[&_.app-icon-nav>*]:!w-5', '[&_.app-icon-nav>*]:!h-5')
    }
  })
})
