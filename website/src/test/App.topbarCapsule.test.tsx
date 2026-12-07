/**
 * Tests for the electron-shell top-bar surfaces:
 * - readout capsule collapse/expand via the connection dot (persisted)
 * - macOS fullscreen: 'mac-fullscreen' class driven by the electron
 *   fullscreen-changed bridge (drops the 84px traffic-light inset via CSS)
 *
 * (The activity-panel open toggle lives in the ChatTitleOverlay session header, not
 * the top bar — see ChatPage.responsivePanel.test.tsx for its coverage.)
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen, fireEvent, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { safeSetItem } from '../utils/safeStorage'
import { setDesktopUpdateAvailable, sseStatus } from '../store/dashboardSlice'
import type { StatusData } from '../types'
import { MAC_FULLSCREEN_TOP_RESERVE_PX } from '../lib/electron'
import { api } from '../api/client'
import { namedCeiling } from './namedCeiling'

vi.mock('../pages/ChatPage', () => ({ default: () => <div data-testid="chat-page">ChatPage</div> }))
vi.mock('../pages/SystemPage', () => ({ default: () => null }))
vi.mock('../pages/ProjectsPage', () => ({ default: () => null }))
vi.mock('../pages/LogsPage', () => ({ default: () => null }))
vi.mock('../pages/KiroCrewAgentsPage', () => ({ default: () => null }))
vi.mock('../pages/NotificationsPage', () => ({ default: () => null }))
vi.mock('../pages/SchedulePage', () => ({ default: () => null }))
// The real hook marks the gateway connected when its socket opens; this stub's
// socket opens on mount, since a status reply alone never reads as online.
vi.mock('../hooks/useWebSocket', async () => {
  const { useEffect } = await import('react')
  const { useDispatch } = await import('react-redux')
  const { sseConnected } = await import('../store/dashboardSlice')
  return {
    useWebSocket: () => {
      const dispatch = useDispatch()
      useEffect(() => { dispatch(sseConnected()) }, [dispatch])
      return { subscribeLogs: () => {} }
    },
  }
})
vi.mock('../hooks/useAgents', () => ({ useAgents: vi.fn(() => ({ agents: [{ name: 'kirocrew' }], defaultAgent: 'kirocrew' })) }))
vi.mock('../providers/context', () => ({ useProvider: () => ({ id: 'acp' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span>, Lightbox: () => null }))
// isMacElectron is a module-level const (frozen at import) — force it true so
// the mac-fullscreen wiring is exercisable in jsdom.
vi.mock('../lib/electron', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/electron')>()),
  isMacElectron: true,
}))

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    status: vi.fn().mockResolvedValue({ uptime: '1h', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0 }),
    sessionsUsage: vi.fn().mockResolvedValue({ usage: { available: false } }),
    listApps: vi.fn().mockResolvedValue([]),
    system: vi.fn().mockResolvedValue({ mem_used_gb: 4.0, mem_total_gb: 16.0, cpu_pct: 25.0, disk_total_gb: 100.0, disk_free_gb: 60.0 }),
    chatSlotAgent: vi.fn().mockResolvedValue({}),
    chatSlotReasoningEffort: vi.fn().mockResolvedValue({}),
    chatSlotModel: vi.fn().mockResolvedValue({}),
    chatMode: vi.fn().mockResolvedValue({}),
    listInstances: vi.fn().mockResolvedValue({ instances: [], warm_set_cap: 5 }),
    // Rejecting by default keeps every other test on its unloaded-config path;
    // the sign-in pill test below answers them.
    kirocrewConfig: vi.fn(() => Promise.reject(new Error('not stubbed'))),
    kasLoginStatus: vi.fn(() => Promise.reject(new Error('not stubbed'))),
  },
  isAuthBannerShown: vi.fn(() => false),
  ApiError: class ApiError extends Error {
    status: number
    constructor(status: number, message: string) { super(message); this.status = status }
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

import App from '../App'

const setWindowWidth = (w: number) => {
  Object.defineProperty(window, 'innerWidth', { writable: true, configurable: true, value: w })
}

describe('App top bar — readout capsule collapse', () => {
  beforeEach(() => {
    localStorage.clear()
    setWindowWidth(1400)
  })

  it('clicking the connection dot collapses the readouts to just the dot and persists', async () => {
    renderWithProviders(<App />, { route: '/chat' })
    const dot = await screen.findByLabelText(/Gateway connected/i)
    expect(dot.getAttribute('aria-expanded')).toBe('true')
    // metrics segment visible while expanded (the fork capsule has no
    // enterprise-SSO segment — that SSO flow is stubbed in this fork)
    expect(screen.getByLabelText('System metrics')).toBeTruthy()

    fireEvent.click(dot)
    expect(dot.getAttribute('aria-expanded')).toBe('false')
    expect(screen.queryByLabelText('System metrics')).toBeNull()
    expect(localStorage.getItem('mc-topbar-capsule-collapsed')).toBe('1')

    // Click again: readouts return.
    fireEvent.click(dot)
    expect(dot.getAttribute('aria-expanded')).toBe('true')
    expect(screen.getByLabelText('System metrics')).toBeTruthy()
    expect(localStorage.getItem('mc-topbar-capsule-collapsed')).toBe('0')
  })

  it('starts collapsed when the persisted flag is set', async () => {
    safeSetItem('mc-topbar-capsule-collapsed', '1')
    renderWithProviders(<App />, { route: '/chat' })
    const dot = await screen.findByLabelText(/Gateway connected/i)
    expect(dot.getAttribute('aria-expanded')).toBe('false')
    expect(screen.queryByLabelText('System metrics')).toBeNull()
  })
})

describe('App top bar — update pill shifts the collapse-ladder budget', () => {
  beforeEach(() => {
    localStorage.clear()
    setWindowWidth(1400)
  })

  it('puts tb-has-update on the actions group exactly while an update exists', async () => {
    // The class is what arms the shifted @container rungs in index.css: the
    // update pill is a non-shrinking sibling of the ladder, so while it is
    // mounted the group's fixed content is wider by the pill's footprint and
    // every rung must fire earlier. Class and pill must move together — a class
    // without the pill evicts readouts for nothing, a pill without the class is
    // the two-line clipped-wrap defect this guards against — and the two
    // conditions are computed independently (App.tsx vs UpdatePill.tsx), so the
    // pill's own mount is asserted alongside the class at every step.
    const { container, store } = renderWithProviders(<App />, { route: '/chat' })
    await screen.findByLabelText(/Gateway connected/i)
    const group = container.querySelector('.tb-right') as HTMLElement
    expect(group).toBeTruthy()
    expect(group.classList.contains('tb-has-update')).toBe(false)
    expect(screen.queryByTestId('update-pill')).toBeNull()

    act(() => { store.dispatch(setDesktopUpdateAvailable(true)) })
    expect(group.classList.contains('tb-has-update')).toBe(true)
    expect(await screen.findByTestId('update-pill')).toBeTruthy()

    act(() => { store.dispatch(setDesktopUpdateAvailable(false)) })
    expect(group.classList.contains('tb-has-update')).toBe(false)
    expect(screen.queryByTestId('update-pill')).toBeNull()
  })

  describe('with "Remind me about updates" off', () => {
    const REMINDERS_OFF = { dashboard: { update_reminders: false } }
    beforeEach(() => {
      vi.mocked(api.kirocrewConfig).mockResolvedValue(REMINDERS_OFF as Awaited<ReturnType<typeof api.kirocrewConfig>>)
    })
    // Back to the file's own default, which rejects: the answer stays in this block.
    afterEach(() => { vi.mocked(api.kirocrewConfig).mockReset() })

    it('makes no room for the pill, and makes it for a required update', async () => {
      // Class and pill still move together: with reminders off (Settings > About)
      // an update that exists draws no pill, so the group must not carry the
      // class that evicts readouts for it. A required update draws both.
      const { container, store, queryClient } = renderWithProviders(<App />, { route: '/chat' })
      await screen.findByLabelText(/Gateway connected/i)
      // The shell has read the switch before the update arrives.
      await waitFor(() => expect(queryClient.getQueryData(['kirocrewConfig'])).toEqual(REMINDERS_OFF))
      const group = container.querySelector('.tb-right') as HTMLElement

      act(() => { store.dispatch(setDesktopUpdateAvailable(true)) })
      expect(group.classList.contains('tb-has-update')).toBe(false)
      expect(screen.queryByTestId('update-pill')).toBeNull()

      act(() => { store.dispatch(sseStatus({ ...store.getState().dashboard.status, update_required: true, update_min_version: '9.0.0' } as StatusData)) })
      expect(group.classList.contains('tb-has-update')).toBe(true)
      // The required status mounts ShellHeader's lazy UpdatePill chunk.
      expect(await screen.findByTestId('update-pill', {}, namedCeiling('REQUIRED_UPDATE_PILL_IN_APP', 5000))).toBeTruthy()
    })
  })

  it('keeps the nowrap backstop on the capsule segments', async () => {
    // The other half of the fix: if the group is ever narrower than its
    // contents (a locale wider than the measured budget, the dev-only
    // pseudolocale), a squeezed built-in segment must clip at the group's
    // edge, never wrap into two lines that the capsule's fixed h-7 crops.
    // The class lives on the shared `seg` string, so one rendered segment
    // pins them all.
    renderWithProviders(<App />, { route: '/chat' })
    const metrics = await screen.findByLabelText('System metrics')
    expect(metrics.className).toContain('whitespace-nowrap')
  })
})

describe('App shell — Kiro sign-in notice', () => {
  beforeEach(() => {
    localStorage.clear()
    setWindowWidth(1400)
  })

  it('shows a lapsed KAS sign-in above the page, outside the top bar, away from the sign-in card', async () => {
    // The persistent surface #11596 asked for: the sign-in card that already
    // says "Sign-in expired" sits on Settings > Kiro account, so an app-level
    // notice is the only place a user who never opens that page can learn it.
    // It is not a top-bar control: the bar's action groups are at their cap.
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { acp_backend: 'kas' } } as Awaited<ReturnType<typeof api.kirocrewConfig>>)
    vi.mocked(api.kasLoginStatus).mockResolvedValue({
      authenticated: true, provider: 'Google', identity: 'social', transport: 'device',
      expires_at: '2000-01-01T00:00:00Z', expired: true, has_refresh_token: false,
      refresh_rejected: false, usable: false,
    })
    const { container } = renderWithProviders(<App />, { route: '/chat' })
    // Behind the lazy chunk, then the config read, then the status read it enables.
    const el = await screen.findByTestId('kiro-sign-in-notice', {}, namedCeiling('KIRO_SIGN_IN_NOTICE_IN_APP', 10000))
    expect(container.querySelector('main#main-content')?.contains(el)).toBe(true)
    expect(container.querySelector('header')?.contains(el)).toBe(false)
    expect(el).toHaveTextContent('Sign-in expired.')
  })
})

describe('App shell — macOS fullscreen class', () => {
  it('toggles mac-fullscreen on the root grid from the electron bridge', async () => {
    let fsCallback: ((fs: boolean) => void) | undefined
    ;(window as { electronAPI?: { onFullScreenChanged?: (cb: (fs: boolean) => void) => () => void } }).electronAPI = {
      onFullScreenChanged: (cb: (fs: boolean) => void) => { fsCallback = cb; return () => { fsCallback = undefined } },
    }
    const { container } = renderWithProviders(<App />, { route: '/chat' })
    await screen.findByTestId('chat-page')

    const root = container.querySelector('.mac-electron') as HTMLElement
    expect(root).toBeTruthy()
    expect(root.classList.contains('mac-fullscreen')).toBe(false)

    // The frame around local and remote panes clears the fullscreen menu-bar
    // strip only while fullscreen, so the header's crew switcher stays clickable.
    const frame = screen.getByTestId('app-frame')
    expect(frame.style.paddingTop).toBe('')

    act(() => fsCallback?.(true))
    expect(root.classList.contains('mac-fullscreen')).toBe(true)
    expect(frame.style.paddingTop).toBe(`${MAC_FULLSCREEN_TOP_RESERVE_PX}px`)

    act(() => fsCallback?.(false))
    expect(root.classList.contains('mac-fullscreen')).toBe(false)
    expect(frame.style.paddingTop).toBe('')
    delete (window as { electronAPI?: { onFullScreenChanged?: (cb: (fs: boolean) => void) => () => void } }).electronAPI
  })

  it('keeps no band when the shell says the menu bar cannot overlap (notched display)', async () => {
    // A notched display already puts the fullscreen window below the menu bar,
    // so a band there is only an empty gap under it.
    let fsCallback: ((fs: boolean, menuBarOverlap?: boolean) => void) | undefined
    ;(window as { electronAPI?: { onFullScreenChanged?: (cb: (fs: boolean, menuBarOverlap?: boolean) => void) => () => void } }).electronAPI = {
      onFullScreenChanged: (cb: (fs: boolean, menuBarOverlap?: boolean) => void) => { fsCallback = cb; return () => { fsCallback = undefined } },
    }
    const { container } = renderWithProviders(<App />, { route: '/chat' })
    await screen.findByTestId('chat-page')
    const root = container.querySelector('.mac-electron') as HTMLElement
    const frame = screen.getByTestId('app-frame')

    act(() => fsCallback?.(true, false))
    expect(root.classList.contains('mac-fullscreen')).toBe(true)
    expect(frame.style.paddingTop).toBe('')

    // The same window moved to a display without a notch: the band returns.
    act(() => fsCallback?.(true, true))
    expect(frame.style.paddingTop).toBe(`${MAC_FULLSCREEN_TOP_RESERVE_PX}px`)

    act(() => fsCallback?.(false, false))
    expect(frame.style.paddingTop).toBe('')
    delete (window as { electronAPI?: { onFullScreenChanged?: (cb: (fs: boolean, menuBarOverlap?: boolean) => void) => () => void } }).electronAPI
  })

  it('scales the fullscreen reserve by native zoom so it still covers the strip', async () => {
    // The strip is in screen points; at zoom 0.5 a CSS px is half a point, so
    // the reserve doubles in CSS px to stay the same height on screen.
    let fsCallback: ((fs: boolean) => void) | undefined
    ;(window as { electronAPI?: { onFullScreenChanged?: (cb: (fs: boolean) => void) => () => void } }).electronAPI = {
      onFullScreenChanged: (cb: (fs: boolean) => void) => { fsCallback = cb; return () => { fsCallback = undefined } },
    }
    window.zoomAPI = { get: vi.fn(async () => 0.5), set: vi.fn(async (f: number) => f), step: vi.fn(async () => 1) }
    renderWithProviders(<App />, { route: '/chat' })
    await screen.findByTestId('chat-page')
    const frame = screen.getByTestId('app-frame')

    await act(async () => { fsCallback?.(true) })
    expect(frame.style.paddingTop).toBe(`${MAC_FULLSCREEN_TOP_RESERVE_PX * 2}px`)

    act(() => fsCallback?.(false))
    expect(frame.style.paddingTop).toBe('')
    delete window.zoomAPI
    delete (window as { electronAPI?: { onFullScreenChanged?: (cb: (fs: boolean) => void) => () => void } }).electronAPI
  })
})
