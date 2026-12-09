/**
 * Test: App top-bar connection dot behavior when the auth banner is shown.
 *
 * The connection indicator lives in the unified readout capsule as a small
 * glyph whose shape carries the state (plug = connected, unplugged plug =
 * disconnected, colour as a second cue); when disconnected the whole capsule
 * tints danger. There is no "Offline" text pill.
 *
 * The offline cause is carried on THREE surfaces that must agree: the button's
 * hover hint, its `aria-label` (accessible name), and the sr-only `role="status"`
 * live region. The last two are the only screen-reader carriers of the cause
 * (the session-expired banner api/client.ts injects is a plain <div> with no
 * role="alert"/aria-live, so it is never announced). So when
 * `mc-auth-required` fires (or `isAuthBannerShown()` on mount) all three must
 * announce the auth-specific "session expired, see banner above" wording, not
 * the generic "Gateway offline" that points a screen-reader user at
 * reconnection when pasting a token is the fix (issue #9692).
 */
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import type { QueryClient } from '@tanstack/react-query'
import { renderWithProviders } from './helpers'
import { namedCeiling } from './namedCeiling'
import type { RootState } from '../store'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import { relayPaneOpened, setActiveId } from '../store/instancesSlice'
import App from '../App'
import en from '../i18n/locales/en.manual.json'
import { START_HINT_AFTER_MS } from '../shell/OfflineBand'
import { isOutageCovered, setGatewayConnected } from '../utils/errorReport'

// Match the App.test.tsx mock setup. Differ only in `isAuthBannerShown`
// where each test controls it explicitly.
// A layer the page portals out of <main>, as the guide pill and a page's Modal do.
vi.mock('../pages/ChatPage', async () => {
  const { OverlayPortal } = await import('../components/overlayRoot')
  return {
    default: () => <div data-testid="chat-page">ChatPage<OverlayPortal><div data-testid="chat-page-layer"><input aria-label="layer draft" /></div></OverlayPortal></div>,
  }
})
vi.mock('../pages/SystemPage', () => ({ default: () => null }))
vi.mock('../pages/ProjectsPage', () => ({ default: () => null }))
vi.mock('../pages/LogsPage', () => ({ default: () => null }))
vi.mock('../pages/KiroCrewAgentsPage', () => ({ default: () => null }))
vi.mock('../pages/NotificationsPage', () => ({ default: () => null }))
vi.mock('../pages/SchedulePage', () => ({ default: () => null }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: vi.fn(() => ({ agents: [{ name: 'kirocrew' }], defaultAgent: 'kirocrew' })) }))
vi.mock('../providers/context', () => ({ useProvider: () => ({ id: 'acp' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span>, Lightbox: () => null }))

const { isAuthBannerShownMock } = vi.hoisted(() => ({
  isAuthBannerShownMock: vi.fn<[], boolean>(() => false),
}))
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    status: vi.fn().mockResolvedValue({ uptime: '1h', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0 }),
    sessionsUsage: vi.fn().mockResolvedValue({ usage: { credits_used: 0, credits_covered: 3044, credits_plan: 10000, resets: '2026-07-01', plan: 'KIRO POWER', cost_usd: 0, overage_rate: '0.04' } }),
    listApps: vi.fn().mockResolvedValue([]),
    system: vi.fn().mockResolvedValue({ mem_used_gb: 4.0, mem_total_gb: 16.0, cpu_pct: 25.0, disk_total_gb: 100.0, disk_free_gb: 60.0 }),
    chatSlotAgent: vi.fn().mockResolvedValue({}),
    chatSlotReasoningEffort: vi.fn().mockResolvedValue({}),
    chatSlotModel: vi.fn().mockResolvedValue({}),
    chatMode: vi.fn().mockResolvedValue({}),
    listInstances: vi.fn().mockResolvedValue({ instances: [], warm_set_cap: 5 }),
    // ThemeProvider's catalog query retries every 1s, 2s, 4s... until a read succeeds, and each failed retry notifies it.
    themes: vi.fn().mockResolvedValue({ themes: [] }),
    // The mates dock's roster read retries 1s, 2s, 4s through a failure, past SHELL_SETTLED, so it is answered.
    members: vi.fn().mockResolvedValue({ members: [] }),
  },
  isAuthBannerShown: isAuthBannerShownMock,
  ApiError: class ApiError extends Error {
    status: number
    constructor(status: number, message: string) {
      super(message)
      this.status = status
    }
  },
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((query: string) => ({
    matches: query === '(prefers-color-scheme: dark)',
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  })),
})
globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

// These tests assert on the shell's first frame, before the mount-time status read flips `connected`, so they
// cannot wait first. Everything else the shell starts at mount (apps, instances, slots, the theme boot, about ten
// queries this mock leaves unanswered, the 600ms timer that retires the entrance class) lands after that frame,
// and without a wait it lands after the test. Each test ends here: the entrance class gone and every query idle.
const SHELL_SETTLED = namedCeiling('SHELL_SETTLED', 5000)
const shellSettled = (queryClient: QueryClient) =>
  waitFor(() => {
    expect(screen.getByTestId('dashboard-shell')).not.toHaveClass('animate-rise')
    expect(queryClient.isFetching()).toBe(0)
  }, SHELL_SETTLED)

// The connection dot is the capsule's only button carrying aria-expanded;
// grab it that way so the query does not depend on the accessible name that
// these tests are asserting varies.
const connDot = () => {
  const btns = screen.getAllByRole('button')
  const dot = btns.find(b => b.hasAttribute('aria-expanded') && b.querySelector('[role="status"]'))
  if (!dot) throw new Error('connection dot button not found')
  return dot
}
const statusText = (dot: HTMLElement) => dot.querySelector('[role="status"]')?.textContent ?? ''

describe('App offline capsule — auth-required accessible name + live region', () => {
  beforeEach(() => {
    isAuthBannerShownMock.mockReset()
    isAuthBannerShownMock.mockReturnValue(false)
  })

  const offlineState = {
    dashboard: { connected: false, status: { platform: 'darwin' }, slots: [], approvalMode: 'normal' } as unknown as RootState['dashboard'],
  }

  it('announces the generic offline cause when WS is disconnected AND no auth banner', async () => {
    const { store, queryClient } = renderWithProviders(<App />, { route: '/chat', preloadedState: offlineState })
    act(() => { store.dispatch(sseDisconnected()) })
    const dot = connDot()
    // Accessible name and live region carry the reconnecting cause; the
    // dot has no "Offline" text pill (the capsule's danger tint is the
    // visual signal).
    expect(dot.getAttribute('aria-label')).toMatch(/reconnecting/i)
    expect(statusText(dot)).toMatch(/reconnecting/i)
    expect(dot).toHaveAccessibleDescription(/reconnecting/i)
    expect(dot.getAttribute('aria-label')).not.toMatch(/session expired/i)
    // The dot also collapses/expands the readouts, so its accessible name
    // names that action (matching the hint); the role="status" live region does
    // NOT -- a status region announces the connection cause, not the toggle
    // affordance (which would speak "collapse" on every reconnect).
    expect(dot.getAttribute('aria-label')).toMatch(/collapse readouts/i)
    expect(dot).toHaveAccessibleDescription(dot.getAttribute('aria-label')!)
    expect(statusText(dot)).not.toMatch(/collapse readouts/i)
    await shellSettled(queryClient)
  })

  it('announces the session-expired cause (name + live region) when the auth banner is shown on mount', async () => {
    isAuthBannerShownMock.mockReturnValue(true)
    const { queryClient } = renderWithProviders(<App />, { route: '/chat', preloadedState: offlineState })
    const dot = connDot()
    // The fix: the accessible name AND the role="status" live region — not
    // just the hover hint — say the session expired, so a screen-reader
    // user is pointed at pasting a token, not at reconnection.
    expect(dot.getAttribute('aria-label')).toMatch(/session expired, see banner above/i)
    expect(statusText(dot)).toMatch(/session expired, see banner above/i)
    expect(dot).toHaveAccessibleDescription(/session expired, see banner above/i)
    // And the generic wording is gone from the announced surfaces.
    expect(dot.getAttribute('aria-label')).not.toMatch(/reconnecting/i)
    expect(statusText(dot)).not.toMatch(/reconnecting/i)
    await shellSettled(queryClient)
  })

  it('flips name + live region live in response to mc-auth-required / mc-auth-cleared events', async () => {
    const { store, queryClient } = renderWithProviders(<App />, { route: '/chat', preloadedState: offlineState })
    act(() => { store.dispatch(sseDisconnected()) })
    expect(connDot().getAttribute('aria-label')).toMatch(/reconnecting/i)
    expect(statusText(connDot())).toMatch(/reconnecting/i)

    // Simulate api/client.ts firing mc-auth-required (e.g. 403 mid-session).
    act(() => {
      window.dispatchEvent(new CustomEvent('mc-auth-required'))
    })
    expect(connDot().getAttribute('aria-label')).toMatch(/session expired, see banner above/i)
    expect(statusText(connDot())).toMatch(/session expired, see banner above/i)

    // User pastes a fresh token, banner removes itself, fires mc-auth-cleared.
    act(() => {
      window.dispatchEvent(new CustomEvent('mc-auth-cleared'))
    })
    expect(connDot().getAttribute('aria-label')).toMatch(/reconnecting/i)
    expect(statusText(connDot())).toMatch(/reconnecting/i)
    await shellSettled(queryClient)
  })

  it('announces session-expired even when the transport is still connected (auth wins over connected)', async () => {
    // The independently-sourced state: 403 set authRequired while the socket
    // (Redux `connected`) is still up. A transport-first order would announce
    // "Gateway connected" -- a reassuring lie, uncorrected because the banner
    // has no aria-live. Auth must take precedence for the announced cause.
    // Force both signals ON explicitly (sseConnected pins connected=true so the
    // assertion does not race the mount status fetch; mc-auth-required sets the
    // local auth flag), so the ordering is what the test measures.
    const { store, queryClient } = renderWithProviders(<App />, { route: '/chat' })
    act(() => {
      store.dispatch(sseConnected())
      window.dispatchEvent(new CustomEvent('mc-auth-required'))
    })
    const dot = connDot()
    expect(dot.getAttribute('aria-label')).toMatch(/session expired, see banner above/i)
    expect(statusText(dot)).toMatch(/session expired, see banner above/i)
    // The reassuring "Gateway connected" must NOT be announced in this state.
    expect(statusText(dot)).not.toMatch(/^gateway connected/i)
    expect(dot.getAttribute('aria-label')).not.toMatch(/^gateway connected/i)
    await shellSettled(queryClient)
  })
})

describe('App connection indicator — the shape carries the state, not colour alone', () => {
  // WCAG 1.4.1: colour must not be the only visual cue. The glyph inside the
  // connection button is a plug when connected and an unplugged plug when
  // offline, so a reader who cannot tell red from green still sees the state.
  const connGlyph = () => {
    const btn = screen.getAllByRole('button').find(b => b.hasAttribute('aria-expanded') && b.querySelector('[role="status"]'))
    if (!btn) throw new Error('connection button not found')
    const glyph = btn.querySelector('svg')
    if (!glyph) throw new Error('connection glyph not found')
    return glyph
  }

  it('shows a plug icon when the gateway is connected', async () => {
    const { store, queryClient } = renderWithProviders(<App />, { route: '/chat' })
    act(() => { store.dispatch(sseConnected()) })
    const glyph = connGlyph()
    expect(glyph.getAttribute('aria-hidden')).toBe('true')
    expect(glyph.getAttribute('data-conn-state')).toBe('connected')
    expect(glyph.classList.contains('lucide-plug')).toBe(true)
    expect(glyph.classList.contains('lucide-unplug')).toBe(false)
    await shellSettled(queryClient)
  })

  it('shows an unplugged icon when offline, and its pulse stops under reduced motion', async () => {
    const { store, queryClient } = renderWithProviders(<App />, {
      route: '/chat',
      preloadedState: { dashboard: { connected: false, status: { platform: 'darwin' }, slots: [], approvalMode: 'normal' } as unknown as RootState['dashboard'] },
    })
    act(() => { store.dispatch(sseDisconnected()) })
    const glyph = connGlyph()
    expect(glyph.getAttribute('aria-hidden')).toBe('true')
    expect(glyph.getAttribute('data-conn-state')).toBe('offline')
    expect(glyph.classList.contains('lucide-unplug')).toBe(true)
    expect(glyph.classList.contains('lucide-plug')).toBe(false)
    expect(glyph.classList.contains('motion-reduce:animate-none')).toBe(true)
    await shellSettled(queryClient)
  })
})

describe('App offline band — one place says it, at every width (#34355)', () => {
  beforeEach(() => {
    isAuthBannerShownMock.mockReset()
    isAuthBannerShownMock.mockReturnValue(false)
  })

  it.each([
    [undefined, en.app.offline_band_title],
    ['session_ended', en.app.relay_session_ended],
    ['refused', en.app.relay_access_refused],
  ] as const)('shows the cause %s in the band, and nothing else says it', async (cause, text) => {
    const { store, queryClient } = renderWithProviders(<App />, { route: '/chat' })
    // Explicit transport state: the mount-time status read turns `connected`
    // on, and whether it lands first is a race.
    act(() => { store.dispatch(sseDisconnected(cause)) })
    const bands = screen.getAllByTestId('offline-band')
    expect(bands).toHaveLength(1)
    expect(bands[0]).toHaveTextContent(text)
    // Not a live region: the dot's status span speaks the change once.
    expect(bands[0]).not.toHaveAttribute('role')
    expect(bands[0]).not.toHaveAttribute('aria-live')
    // The top bar notice and the phone strip are gone.
    expect(screen.queryByTestId('topbar-offline-notice')).toBeNull()
    expect(screen.queryByTestId('mobile-offline-strip')).toBeNull()
    // The page under it stays visible and reachable, with its last data.
    const main = document.getElementById('main-content')
    expect(main).not.toHaveAttribute('inert')
    expect(screen.getByTestId('chat-page')).toBeVisible()
    // The band is a strip on <body>, above every layer; the frame and the
    // layers anchored to the top move down by its height while it shows.
    expect(screen.getByTestId('offline-top-strip').parentElement).toBe(document.body)
    expect(document.documentElement.style.getPropertyValue('--offline-band-h')).toMatch(/^\d+px$/)
    act(() => { store.dispatch(sseConnected()) })
    expect(screen.queryByTestId('offline-band')).toBeNull()
    await shellSettled(queryClient)
  })

  it('stays on screen over a remote instance tab, where the local pane is display:none (design row 2)', async () => {
    const { store, queryClient } = renderWithProviders(<App />, { route: '/chat' })
    act(() => { store.dispatch(setActiveId('remote-1')) })
    act(() => { store.dispatch(sseDisconnected()) })
    // The local pane, with the page and its notices, is hidden behind the instance...
    expect(screen.getByTestId('chat-page')).not.toBeVisible()
    // ...and the band is not inside it: it is still on screen.
    expect(screen.getByTestId('offline-band')).toBeVisible()
    act(() => { store.dispatch(setActiveId(null)) })
    act(() => { store.dispatch(sseConnected()) })
    await shellSettled(queryClient)
  })

  it('sits outside the app frame at the top z-index, so no in-frame layer covers it (design rows 4 and 7)', async () => {
    const { store, queryClient } = renderWithProviders(<App />, { route: '/chat' })
    act(() => { store.dispatch(sseDisconnected()) })
    const strip = screen.getByTestId('offline-top-strip')
    // A maximized terminal (`absolute inset-0 z-[51]`) and the phone nav drawer
    // live inside the frame; the strip is a sibling of the frame on <body>.
    expect(screen.getByTestId('app-frame').contains(strip)).toBe(false)
    expect(strip).toHaveClass('fixed', 'z-[2147483647]')
    // The frame starts below the strip: its first child is the spacer that takes
    // the strip's height (`--offline-band-h`, App.tsx; happy-dom drops a var() height).
    expect(screen.getByTestId('app-frame').firstElementChild).toHaveAttribute('aria-hidden', 'true')
    act(() => { store.dispatch(sseConnected()) })
    await shellSettled(queryClient)
  })

  it('stays hidden while the session-expired banner carries the message', async () => {
    isAuthBannerShownMock.mockReturnValue(true)
    const { store, queryClient } = renderWithProviders(<App />, { route: '/chat' })
    act(() => { store.dispatch(sseDisconnected()) })
    expect(screen.queryByTestId('offline-band')).toBeNull()
    await shellSettled(queryClient)
  })

  it('does not say "Back online." when the session-expired banner takes over a still-down page', async () => {
    const { store, queryClient } = renderWithProviders(<App />, { route: '/chat' })
    act(() => { store.dispatch(sseConnected()) })
    // Restored however the test ends: the mirror is module state.
    onTestFinished(() => { setGatewayConnected(true) })
    // The socket layer moves the store flag and its context-free mirror together.
    act(() => { store.dispatch(sseDisconnected()); setGatewayConnected(false) })
    expect(screen.getByTestId('offline-band')).toBeInTheDocument()
    expect(isOutageCovered()).toBe(true)
    act(() => { window.dispatchEvent(new CustomEvent('mc-auth-required')) })
    expect(screen.queryByTestId('offline-band')).toBeNull()
    expect(screen.queryByText(en.app.offline_band_back_online)).toBeNull()
    // No band on screen, so nothing is hidden on its account.
    expect(isOutageCovered()).toBe(false)
    act(() => { window.dispatchEvent(new CustomEvent('mc-auth-cleared')); setGatewayConnected(true) })
    await shellSettled(queryClient)
  })

  it('names the command that starts the gateway after a minute on this machine, then leaves when it is back', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    // Restored however the test ends, a timeout included: a `finally` would not run then.
    onTestFinished(() => { vi.useRealTimers() })
    const { store, queryClient } = renderWithProviders(<App />, { route: '/chat' })
    act(() => { store.dispatch(sseConnected()) })
    act(() => { store.dispatch(sseDisconnected()) })
    expect(screen.queryByTestId('offline-band-start')).toBeNull()
    act(() => { vi.advanceTimersByTime(START_HINT_AFTER_MS + 1_000) })
    expect(screen.getByTestId('offline-band-start')).toHaveTextContent('kirocrew gateway')
    act(() => { store.dispatch(sseConnected()) })
    // Its leaving is the sign: no "Back online." on screen (a desktop's top bar speaks it).
    expect(screen.queryByTestId('offline-band')).toBeNull()
    expect(screen.queryByText(en.app.offline_band_back_online)).toBeNull()
    // No strip, no offset: the frame and the top layers are back where they were.
    expect(document.documentElement.style.getPropertyValue('--offline-band-h')).toBe('')
    await shellSettled(queryClient)
  })
})

describe('App before the first socket opens — connecting, not offline (#34947)', () => {
  beforeEach(() => {
    isAuthBannerShownMock.mockReset()
    isAuthBannerShownMock.mockReturnValue(false)
  })

  it('says it is connecting, with no band or danger tint, until the first socket opens', async () => {
    const { store, queryClient } = renderWithProviders(<App />, { route: '/chat' })
    expect(statusText(connDot())).toBe(en.app.gateway_connecting)
    expect(connDot().getAttribute('aria-label')).toContain(en.app.gateway_connecting)
    expect(connDot().querySelector('svg')?.getAttribute('data-conn-state')).toBe('connecting')
    expect(connDot().closest('.tb-capsule')).not.toHaveClass('glass-danger')
    expect(screen.queryByTestId('offline-band')).toBeNull()
    act(() => { store.dispatch(sseConnected()) })
    expect(statusText(connDot())).toBe(en.app.gateway_connected)
    // A drop after that first open is a real outage, worded as one.
    act(() => { store.dispatch(sseDisconnected()) })
    expect(statusText(connDot())).toBe(en.app.gateway_offline_reconnecting)
    expect(connDot().closest('.tb-capsule')).toHaveClass('glass-danger')
    expect(screen.getByTestId('offline-band')).toHaveTextContent(en.app.offline_band_title)
    await shellSettled(queryClient)
  })

  it('reports the outage when the first socket closes without ever opening', async () => {
    const { store, queryClient } = renderWithProviders(<App />, { route: '/chat' })
    act(() => { store.dispatch(sseDisconnected()) })
    expect(statusText(connDot())).toBe(en.app.gateway_offline_reconnecting)
    expect(screen.getByTestId('offline-band')).toHaveTextContent(en.app.offline_band_title)
    await shellSettled(queryClient)
  })
})

describe('App in a relay Crew window — the band says it is reconnecting', () => {
  const RELAY_UA = 'Mozilla/5.0 (Macintosh) Electron/44 kiroCrewRelayWindow'
  beforeEach(() => {
    isAuthBannerShownMock.mockReset()
    isAuthBannerShownMock.mockReturnValue(false)
    vi.spyOn(window.navigator, 'userAgent', 'get').mockReturnValue(RELAY_UA)
  })
  afterEach(() => { vi.restoreAllMocks() })

  it('shows the band and a warn reconnecting dot, with no danger styling, while retrying', async () => {
    const { store, queryClient } = renderWithProviders(<App />, { route: '/chat' })
    act(() => { store.dispatch(sseConnected()) })
    act(() => { store.dispatch(sseDisconnected()) })
    expect(screen.getByTestId('offline-band')).toHaveTextContent(en.app.relay_crew_reconnecting)
    // The page stays reachable under the band.
    const main = document.getElementById('main-content')
    expect(main).not.toHaveAttribute('inert')
    expect(main).not.toHaveClass('isolate')
    expect(connDot().closest('.tb-capsule')).not.toHaveClass('glass-danger')
    expect(connDot().querySelector('svg')?.getAttribute('data-conn-state')).toBe('reconnecting')
    expect(screen.queryByTestId('topbar-reconnecting')).toBeNull()
    act(() => { store.dispatch(sseConnected()) })
    expect(screen.queryByTestId('offline-band')).toBeNull()
    expect(statusText(connDot())).toBe(en.app.gateway_connected)
    await shellSettled(queryClient)
  })

  it.each([
    ['refused', en.app.relay_access_refused],
    ['session_ended', en.app.relay_session_ended],
  ] as const)('keeps the danger styling for a real failure (%s)', async (cause, text) => {
    const { store, queryClient } = renderWithProviders(<App />, { route: '/chat' })
    act(() => { store.dispatch(sseDisconnected(cause)) })
    expect(screen.getByTestId('offline-band')).toHaveTextContent(text)
    expect(connDot().closest('.tb-capsule')).toHaveClass('glass-danger')
    expect(connDot().querySelector('svg')?.getAttribute('data-conn-state')).toBe('offline')
    expect(statusText(connDot())).toBe(text)
    await shellSettled(queryClient)
  })
})

describe('App in a relay Crew pane — the desktop app draws the only top bar', () => {
  const PANE_UA = 'Mozilla/5.0 (Macintosh) Electron/44 kiroCrewRelayWindow kiroCrewRelayPane'
  const WINDOW_UA = 'Mozilla/5.0 (Macintosh) Electron/44 kiroCrewRelayWindow'
  beforeEach(() => {
    isAuthBannerShownMock.mockReset()
    isAuthBannerShownMock.mockReturnValue(false)
  })
  afterEach(() => { vi.restoreAllMocks() })

  it('drops its own header and the header row, and still speaks the connection state', async () => {
    vi.spyOn(window.navigator, 'userAgent', 'get').mockReturnValue(PANE_UA)
    const { store, queryClient } = renderWithProviders(<App />, { route: '/chat' })
    expect(document.querySelector('header.topbar')).toBeNull()
    expect(screen.getByTestId('dashboard-shell').style.gridTemplateRows).toBe('0px minmax(0,1fr)')
    act(() => { store.dispatch(sseConnected()) })
    expect(screen.getByTestId('relay-pane-gateway-status')).toHaveTextContent(en.app.gateway_connected)
    await shellSettled(queryClient)
  })

  it.each([['a relay Crew window', WINDOW_UA], ['a plain dashboard', 'Mozilla/5.0 (Macintosh)']])(
    'keeps its header without the pane marker (%s)', async (_label, ua) => {
      vi.spyOn(window.navigator, 'userAgent', 'get').mockReturnValue(ua)
      const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
      expect(document.querySelector('header.topbar')).not.toBeNull()
      expect(screen.getByTestId('dashboard-shell').style.gridTemplateRows).toBe('')
      expect(screen.queryByTestId('relay-pane-gateway-status')).toBeNull()
      await shellSettled(queryClient)
    })
})

describe('App with a relay Crew tab in front — the local page and what it portals go off screen', () => {
  beforeEach(() => {
    isAuthBannerShownMock.mockReset()
    isAuthBannerShownMock.mockReturnValue(false)
  })

  it('takes the layer the page portalled out of <main> off screen, and brings the same one back with its typed text', async () => {
    const { store, queryClient } = renderWithProviders(<App />, { route: '/chat' })
    act(() => { store.dispatch(sseConnected()) })
    const layer = screen.getByTestId('chat-page-layer')
    const draft = within(layer).getByLabelText('layer draft') as HTMLInputElement
    fireEvent.change(draft, { target: { value: 'half a thought' } })
    act(() => { store.dispatch(relayPaneOpened({ id: 'r1', name: 'R1' })) })
    expect(document.getElementById('main-content')).toHaveAttribute('inert')
    expect(screen.queryByTestId('chat-page-layer')).toBeNull()
    act(() => { store.dispatch(setActiveId(null)) })
    expect(screen.getByTestId('chat-page-layer')).toBe(layer)
    expect(draft.value).toBe('half a thought')
    await shellSettled(queryClient)
  })
})
