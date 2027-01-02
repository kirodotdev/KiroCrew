/**
 * Regression test: the global sidebar asks the page on screen before it
 * navigates away from it.
 *
 * This is the exit that discarded a prompt draft in silence. The pane's own
 * guard covers the exits SidePanelLayout owns and `beforeunload` covers a real
 * document unload; a sidebar click is neither — it swaps the whole page without
 * unloading the document, so the only thing that can defend the draft is the row
 * itself asking first.
 *
 * Pinned against the REAL NavItem rather than a stand-in, because the whole
 * defect was that this specific row did not ask. NavigationLeaveGuard.test.tsx
 * pins the other half of the chain (a pane's guard reaching the channel through
 * SidePanelLayout); this pins that the row consults the channel, and that it
 * stays quiet for a row that navigates nowhere.
 */
import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, waitFor, fireEvent, cleanup, act } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import { LAZY_ROUTE_CHUNK } from './lazyRouteChunk'
import { useAppSelector } from '../store'
import { useLocation, useNavigate } from 'react-router-dom'
import { setActiveSlot, type ChatState } from '../store/chatSlice'
import { crewWindowCalls, currentCrewWindow, openCrewWindow } from '../pages/chat/crew-window/crewWindowStore'
import { resumeLandedActions } from './resumeLanded'
import { filePopoutSlot } from '../utils/filePopout'
import { noLaterPick } from '../lib/openClosedSession'
import { relayOpenStarted, relayPaneOpened, setActiveId } from '../store/instancesSlice'
import { PREFILL_STORAGE_KEY } from '../utils/navIntent'
import type { NavIntent } from '../utils/popoutController'
import { api } from '../api/client'
import { i18nT } from '../i18n/t'
import App from '../App'
import SidePanelLayout, { useSidePanelLeaveGuard } from '../components/SidePanelLayout'
import { NavigationLeaveGuardProvider } from '../components/NavigationLeaveGuard'

// Same isolation as the other App nav tests: stub the routed pages and the api
// client so App mounts without real network. The test only cares about the nav
// ROW, not about any page's content.
vi.mock('../pages/ChatPage', () => ({ default: () => <div data-testid="chat-page">ChatPage</div> }))
vi.mock('../pages/SystemPage', () => ({ default: () => null }))
vi.mock('../pages/ProjectsPage', () => ({ default: () => null }))
vi.mock('../pages/LogsPage', () => ({ default: () => null }))
vi.mock('../pages/KiroCrewAgentsPage', () => ({ default: () => null }))
vi.mock('../pages/NotificationsPage', () => ({ default: () => null }))
vi.mock('../pages/SchedulePage', () => ({ default: () => null }))
vi.mock('../pages/AppDetailPage', () => ({ default: () => <div data-testid="app-detail-page">AppDetailPage</div> }))
vi.mock('../pages/members/MembersPage', () => ({ default: () => <div data-testid="members-page">MembersPage</div> }))
vi.mock('../pages/SettingsPage', () => ({ default: () => <div data-testid="settings-page">SettingsPage</div> }))
// The page at risk, with the REAL SidePanelLayout inside it: the pane is mounted
// conditionally on `?tab=`, which is what makes a dropped query string an
// unmount rather than a no-op. The draft lives in component-local state, as
// PromptsTab's does.
vi.mock('../pages/CapabilitiesPage', () => {
  function DraftPane() {
    const [draft, setDraft] = React.useState('')
    useSidePanelLeaveGuard(() => !draft || confirm('Discard unsaved changes?'))
    return (
      <input
        aria-label="draft"
        value={draft}
        onChange={e => setDraft((e.target as HTMLInputElement).value)}
      />
    )
  }
  function CapabilitiesPageStub() {
    return (
      <SidePanelLayout
        title="Customize"
        tabs={[
          { key: 'drafts', label: 'Drafts', icon: null },
          { key: 'other', label: 'Other', icon: null },
        ]}
        rememberKey="capabilities"
      >
        {(tab: string) => <>
          {tab === 'drafts' && <DraftPane />}
          {tab !== 'drafts' && <div data-testid="capabilities-other">{tab}</div>}
        </>}
      </SidePanelLayout>
    )
  }
  return { default: CapabilitiesPageStub }
})
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))
// Capture both main-window nav-intent handlers App registers, so tests can
// deliver the intent through the same channel as each popout kind.
const navIntent = vi.hoisted(() => ({
  artifactHandler: null as ((intent: NavIntent) => void) | null,
  appHandler: null as ((intent: NavIntent) => void) | null,
  fromFile: vi.fn(),
  files: new Set<string>(),
}))
// The module reads the address the window was loaded with when it is imported, before the
// sign-in token of a Remote Crew's pop-out is taken out of it.
vi.mock('../utils/filePopout', async (importOriginal) => {
  window.history.replaceState(null, '', '/popout/file?path=%2Fw%2Fnotes.md&sid=alpha&token=planted')
  const loaded = await importOriginal<typeof import('../utils/filePopout')>()
  window.history.replaceState(null, '', '/')
  return { ...loaded, forwardToMain: navIntent.fromFile }
})
// The file window's own two parts, its first read and its viewer, as small as its buffer needs.
vi.mock('../pages/chat/SidePanel', () => ({
  HydratingFileTab: ({ onDiskContent }: { onDiskContent: (text: string) => void }) => <button onClick={() => onDiskContent('on disk')}>read</button>,
}))
vi.mock('../components/MarkdownPanel', () => ({
  hasUnaddedCommentDraft: () => false,
  default: ({ content, onContentChange, filePath }: { content: string; onContentChange: (text: string) => void; filePath: string }) =>
    navIntent.files.add(filePath) && <textarea aria-label="file text" value={content} onChange={e => onContentChange(e.target.value)} />,
}))
vi.mock('../utils/artifactPopout', async (importOriginal) => {
  const real = await importOriginal<typeof import('../utils/artifactPopout')>()
  return {
    ...real,
    setNavIntentHandler: (fn: (intent: NavIntent) => void) => {
      navIntent.artifactHandler = fn
      return () => { if (navIntent.artifactHandler === fn) navIntent.artifactHandler = null }
    },
  }
})
vi.mock('../utils/appPopout', async (importOriginal) => {
  const real = await importOriginal<typeof import('../utils/appPopout')>()
  return {
    ...real,
    setNavIntentHandler: (fn: (intent: NavIntent) => void) => {
      navIntent.appHandler = fn
      return () => { if (navIntent.appHandler === fn) navIntent.appHandler = null }
    },
  }
})
vi.mock('../hooks/useAgents', () => ({ useAgents: vi.fn(() => ({ agents: [{ name: 'kirocrew' }], defaultAgent: 'kirocrew' })) }))
vi.mock('../providers/context', () => ({ useProvider: () => ({ id: 'acp' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span>, Lightbox: () => null }))
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    status: vi.fn().mockResolvedValue({ uptime: '1h', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0 }),
    sessionsUsage: vi.fn().mockResolvedValue({ usage: { credits_used: 0, credits_covered: 0, credits_plan: 10000, resets: '2026-07-01', plan: 'KIRO POWER', cost_usd: 0, overage_rate: '0.04' } }),
    listApps: vi.fn().mockResolvedValue([]),
    system: vi.fn().mockResolvedValue({ mem_used_gb: 4.0, mem_total_gb: 16.0, cpu_pct: 25.0, disk_total_gb: 100.0, disk_free_gb: 60.0 }),
    chatSlotAgent: vi.fn().mockResolvedValue({}),
    chatSlotReasoningEffort: vi.fn().mockResolvedValue({}),
    chatSlotModel: vi.fn().mockResolvedValue({}),
    chatMode: vi.fn().mockResolvedValue({}),
    listInstances: vi.fn().mockResolvedValue({ instances: [], warm_set_cap: 5 }),
  },
  isAuthBannerShown: vi.fn(() => false),
  ApiError: class ApiError extends Error {
    status: number
    constructor(status: number, message: string) {
      super(message)
      this.status = status
    }
  },
}))

/** Provider on the outside, as main.tsx mounts it around the router. */
let navigateInTest: ReturnType<typeof useNavigate>
const routeCommits: string[] = []
function RouterProbe() {
  const location = useLocation()
  navigateInTest = useNavigate()
  const route = `${location.pathname}${location.search}`
  React.useEffect(() => { routeCommits.push(route) }, [location.key, route])
  return <div data-testid="router-location">{route}</div>
}

/** Stand-in for ChatPage's active-slot → `?sid=` URL synchronization. */
function ChatSessionUrlProbe() {
  const activeSlot = useAppSelector(s => s.chat.activeSlot)
  const location = useLocation()
  const navigate = useNavigate()
  React.useEffect(() => {
    if (!activeSlot || new URLSearchParams(location.search).get('sid') === activeSlot) return
    navigate(`/chat?sid=${activeSlot}`)
  }, [activeSlot, location.search, navigate])
  return null
}

const renderDashboard = (route = '/capabilities?tab=drafts', syncChatSessionUrl = false) =>
  renderWithProviders(
    <NavigationLeaveGuardProvider>
      <RouterProbe />
      {syncChatSessionUrl && <ChatSessionUrlProbe />}
      <App />
    </NavigationLeaveGuardProvider>,
    { route },
  )

const navRow = (name: RegExp) => screen.getByRole('button', { name })
const typeDraft = (value: string) =>
  fireEvent.change(screen.getByLabelText('draft'), { target: { value } })
const draftValue = () => (screen.getByLabelText('draft') as HTMLInputElement).value
const paneReady = () => waitFor(() => expect(screen.getByLabelText('draft')).toBeInTheDocument(), LAZY_ROUTE_CHUNK)
const LAZY_PAGE_TIMEOUT_MS = 5000

describe('sidebar navigation leave guard', () => {
  beforeEach(() => { localStorage.clear(); sessionStorage.clear() })
  afterEach(() => { vi.restoreAllMocks(); cleanup() })

  it('does not ask when the page has nothing at stake', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false)
    renderDashboard()
    await paneReady()
    fireEvent.click(navRow(/^Schedule$/))
    expect(confirmSpy).not.toHaveBeenCalled()
    await waitFor(() => expect(screen.queryByLabelText('draft')).toBeNull())
  })

  it('keeps the page on screen when the confirm is declined', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false)
    renderDashboard()
    await paneReady()
    typeDraft('half-written prompt')
    fireEvent.click(navRow(/^Schedule$/))
    expect(confirmSpy).toHaveBeenCalled()
    // The pane is still mounted, which is what saves the draft inside it. An
    // assertion on the URL alone would pass even if the row navigated anyway.
    expect(draftValue()).toBe('half-written prompt')
  })

  it('navigates once the confirm is accepted', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    renderDashboard()
    await paneReady()
    typeDraft('half-written prompt')
    fireEvent.click(navRow(/^Schedule$/))
    await waitFor(() => expect(screen.queryByLabelText('draft')).toBeNull())
  })

  it('asks when the ACTIVE row would drop the query that keeps the pane mounted', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false)
    renderDashboard('/capabilities?tab=drafts')
    await paneReady()
    typeDraft('half-written prompt')
    // The Customize row is `active` here: `active` is a PATHNAME match, and
    // the pathname is already /capabilities. But the row navigates to a bare
    // `/capabilities`, dropping `?tab=drafts` — and the pane is mounted on that
    // query, so the click unmounts it. Skipping the ask for any active row lost
    // the draft in silence; the ask has to be skipped only when the WHOLE
    // current URL already equals the row's target.
    fireEvent.click(navRow(/^Customize$/))
    expect(confirmSpy).toHaveBeenCalled()
    expect(draftValue()).toBe('half-written prompt')
  })

  it('never asks for a row whose whole URL is already where we are', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false)
    renderDashboard('/capabilities')
    await paneReady()
    typeDraft('half-written prompt')
    // No query to drop, so this click navigates to exactly where we already
    // are and unmounts nothing. A confirm the user did not earn is what teaches
    // them to click through the one that matters.
    fireEvent.click(navRow(/^Customize$/))
    expect(confirmSpy).not.toHaveBeenCalled()
    expect(draftValue()).toBe('half-written prompt')
  })
})

describe('popout-forwarded navigation leave guard', () => {
  beforeEach(() => { localStorage.clear(); sessionStorage.clear() })
  afterEach(() => { vi.restoreAllMocks(); cleanup() })

  // A popout forwards its navigation to this window, which then replaces the
  // page on screen here. The popout cannot see this window's draft, so the
  // main window has to ask before it carries the intent out.
  it('keeps the page on screen when the confirm is declined', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false)
    renderDashboard()
    await paneReady()
    typeDraft('half-written prompt')
    await waitFor(() => expect(navIntent.artifactHandler).not.toBeNull())
    act(() => { navIntent.artifactHandler!({ path: '/schedule' }) })
    expect(confirmSpy).toHaveBeenCalled()
    expect(draftValue()).toBe('half-written prompt')
  })

  it('carries the intent out once the confirm is accepted', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    renderDashboard()
    await paneReady()
    typeDraft('half-written prompt')
    await waitFor(() => expect(navIntent.artifactHandler).not.toBeNull())
    act(() => { navIntent.artifactHandler!({ path: '/schedule' }) })
    await waitFor(() => expect(screen.queryByLabelText('draft')).toBeNull())
  })
})

describe('popout pending-input navigation hand-off', () => {
  beforeEach(() => {
    localStorage.clear(); sessionStorage.clear(); routeCommits.splice(0)
  })
  afterEach(() => { vi.restoreAllMocks(); cleanup() })

  it('publishes pendingInput only after the destination query commits', async () => {
    const { store } = renderDashboard('/capabilities')
    await waitFor(() => expect(navIntent.appHandler).not.toBeNull())
    expect(store.getState().chat.pendingInput).toBeNull()

    const publishedAt: string[] = []
    let previous = store.getState().chat.pendingInput
    const unsubscribe = store.subscribe(() => {
      const next = store.getState().chat.pendingInput
      if (previous === null && next !== null) {
        publishedAt.push(screen.getByTestId('router-location').textContent ?? '')
      }
      previous = next
    })

    act(() => {
      navIntent.appHandler!({
        path: '/chat',
        search: '?autoSend=1&newSession=1',
        pendingInput: 'QA prompt',
      })
    })

    await waitFor(() => expect(screen.getByTestId('router-location')).toHaveTextContent('/chat?autoSend=1&newSession=1'))
    await waitFor(() => expect(store.getState().chat.pendingInput).toBe('QA prompt'))
    expect(publishedAt).toEqual(['/chat?autoSend=1&newSession=1'])
    unsubscribe()
  })

  it('drops pendingInput when a second forwarded destination commits first', async () => {
    const { store } = renderDashboard('/capabilities')
    await waitFor(() => {
      expect(navIntent.appHandler).not.toBeNull()
      expect(navIntent.artifactHandler).not.toBeNull()
    })

    act(() => {
      navIntent.appHandler!({
        path: '/chat',
        search: '?autoSend=1&newSession=1',
        pendingInput: 'QA prompt',
      })
      navIntent.artifactHandler!({ path: '/chat', slotKey: 'chat-2' })
    })

    await waitFor(() => expect(screen.getByTestId('router-location')).toHaveTextContent('/chat'))
    expect(screen.getByTestId('router-location')).toHaveTextContent(/^\/chat$/)
    expect(store.getState().chat.pendingInput).toBeNull()
  })

  it('drops pendingInput when a second forwarded intent switches to another session first', async () => {
    const { store } = renderDashboard('/capabilities')
    await waitFor(() => {
      expect(navIntent.appHandler).not.toBeNull()
      expect(navIntent.artifactHandler).not.toBeNull()
    })

    act(() => {
      navIntent.appHandler!({
        path: '/chat',
        slotKey: 'chat-1',
        pendingInput: 'p',
      })
      navIntent.artifactHandler!({ path: '/chat', slotKey: 'chat-2' })
    })

    await waitFor(() => expect(screen.getByTestId('router-location')).toHaveTextContent(/^\/chat$/))
    expect(store.getState().chat.activeSlot).toBe('chat-2')
    expect(store.getState().chat.pendingInput).toBeNull()
  })

  it('publishes session-bound pendingInput after its own slot switch commits', async () => {
    const { store } = renderDashboard('/capabilities')
    await waitFor(() => expect(navIntent.appHandler).not.toBeNull())

    act(() => {
      navIntent.appHandler!({
        path: '/chat',
        slotKey: 'chat-1',
        pendingInput: 'p',
      })
    })

    await waitFor(() => expect(screen.getByTestId('router-location')).toHaveTextContent(/^\/chat$/))
    expect(store.getState().chat.activeSlot).toBe('chat-1')
    await waitFor(() => expect(store.getState().chat.pendingInput).toBe('p'))
  })

  it('publishes pendingInput when the chat page rewrites its own destination in the same commit', async () => {
    const { store } = renderDashboard('/chat?sid=chat-1', true)
    await waitFor(() => expect(navIntent.appHandler).not.toBeNull())

    act(() => { store.dispatch(setActiveSlot('chat-1')) })
    expect(screen.getByTestId('router-location')).toHaveTextContent(/^\/chat\?sid=chat-1$/)

    act(() => {
      navIntent.appHandler!({
        path: '/chat',
        slotKey: 'chat-2',
        pendingInput: 'p',
      })
    })

    await waitFor(() => expect(screen.getByTestId('router-location')).toHaveTextContent(/^\/chat\?sid=chat-2$/))
    await waitFor(() => expect(store.getState().chat.pendingInput).toBe('p'))
  })

  it('drops pendingInput when an unrelated navigation commits instead', async () => {
    const { store } = renderDashboard('/capabilities')
    await waitFor(() => expect(navIntent.appHandler).not.toBeNull())

    act(() => {
      navIntent.appHandler!({
        path: '/chat',
        search: '?autoSend=1&newSession=1',
        pendingInput: 'QA prompt',
      })
      navigateInTest('/schedule')
    })

    await waitFor(() => expect(screen.getByTestId('router-location')).toHaveTextContent('/schedule'))
    expect(routeCommits).not.toContain('/chat?autoSend=1&newSession=1')
    expect(store.getState().chat.pendingInput).toBeNull()
  })

  it('drops the prompt on a user navigation and publishes it on ChatPage’s own session rewrite', async () => {
    const { store } = renderDashboard('/capabilities', true)
    await waitFor(() => expect(navIntent.appHandler).not.toBeNull())

    const published: Array<[string, string]> = []
    let previous = store.getState().chat.pendingInput
    const unsubscribe = store.subscribe(() => {
      const next = store.getState().chat.pendingInput
      if (previous === null && next !== null) {
        published.push([screen.getByTestId('router-location').textContent ?? '', next])
      }
      previous = next
    })

    act(() => {
      navIntent.appHandler!({
        path: '/chat',
        search: '?autoSend=1&newSession=1',
        pendingInput: 'QA',
      })
      navigateInTest('/chat')
    })

    await waitFor(() => expect(screen.getByTestId('router-location')).toHaveTextContent(/^\/chat$/))
    expect(published).toEqual([])

    act(() => { store.dispatch(setActiveSlot('chat-1')) })
    await waitFor(() => expect(screen.getByTestId('router-location')).toHaveTextContent(/^\/chat\?sid=chat-1$/))

    act(() => {
      navIntent.appHandler!({ path: '/chat', slotKey: 'chat-2', pendingInput: 'p' })
    })

    await waitFor(() => expect(screen.getByTestId('router-location')).toHaveTextContent(/^\/chat\?sid=chat-2$/))
    expect(published).toEqual([['/chat?sid=chat-2', 'p']])
    unsubscribe()
  })

  it('drops pendingInput when a sidebar session navigation commits first', async () => {
    const { store } = renderDashboard('/capabilities', true)
    await waitFor(() => expect(navIntent.appHandler).not.toBeNull())

    act(() => {
      navIntent.appHandler!({
        path: '/chat',
        search: '?autoSend=1&newSession=1',
        pendingInput: 'QA',
      })
      navigateInTest('/chat?sid=chat-9')
    })

    await waitFor(() => expect(screen.getByTestId('router-location')).toHaveTextContent(/^\/chat\?sid=chat-9$/))
    expect(store.getState().chat.pendingInput).toBeNull()
  })
})

describe('native app-menu navigation leave guard', () => {
  // The desktop app's menu (Settings…, About) and the Companion's "Open
  // session" hand this window an in-app path; following it replaces the page
  // on screen exactly like a sidebar click.
  let nativeHandler: ((path: string) => void) | null = null
  beforeEach(() => {
    localStorage.clear(); sessionStorage.clear()
    nativeHandler = null
    ;(window as unknown as { electronAPI?: unknown }).electronAPI = {
      onNavigate: (fn: (path: string) => void) => { nativeHandler = fn; return () => { nativeHandler = null } },
    }
  })
  afterEach(() => {
    delete (window as unknown as { electronAPI?: unknown }).electronAPI
    vi.restoreAllMocks(); cleanup()
  })

  it('keeps the page on screen when the confirm is declined', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false)
    renderDashboard()
    await paneReady()
    typeDraft('half-written prompt')
    await waitFor(() => expect(nativeHandler).not.toBeNull())
    act(() => { nativeHandler!('/schedule') })
    expect(confirmSpy).toHaveBeenCalled()
    expect(draftValue()).toBe('half-written prompt')
  })

  it('keeps the page on screen for a declined session deep link', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false)
    renderDashboard()
    await paneReady()
    typeDraft('half-written prompt')
    await waitFor(() => expect(nativeHandler).not.toBeNull())
    act(() => { nativeHandler!('/chat?sid=other') })
    expect(confirmSpy).toHaveBeenCalled()
    expect(draftValue()).toBe('half-written prompt')
  })

  it('brings the local Crew forward over a Remote Crew pane for a session deep link', async () => {
    const store = createTestStore()
    store.dispatch(setActiveId('remote-1'))
    renderWithProviders(
      <NavigationLeaveGuardProvider><App /></NavigationLeaveGuardProvider>,
      { route: '/capabilities?tab=drafts', store },
    )
    await paneReady()
    await waitFor(() => expect(nativeHandler).not.toBeNull())
    expect(store.getState().instances.activeId).toBe('remote-1')
    act(() => { nativeHandler!('/chat?sid=other') })
    expect(store.getState().instances.activeId).toBeNull()
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('other'))
    await waitFor(() => expect(screen.queryByLabelText('draft')).toBeNull())
  })

  it('shows the leave prompt on the local Crew and keeps the session when declined', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(false)
    const store = createTestStore()
    store.dispatch(setActiveId('remote-1'))
    renderWithProviders(
      <NavigationLeaveGuardProvider><App /></NavigationLeaveGuardProvider>,
      { route: '/capabilities?tab=drafts', store },
    )
    await paneReady()
    typeDraft('half-written prompt')
    await waitFor(() => expect(nativeHandler).not.toBeNull())
    const slotBefore = store.getState().chat.activeSlot
    act(() => { nativeHandler!('/chat?sid=other') })
    expect(store.getState().instances.activeId).toBeNull()
    expect(store.getState().chat.activeSlot).toBe(slotBefore)
    expect(draftValue()).toBe('half-written prompt')
  })

  it('brings the local Crew forward over a Remote Crew pane for an app detail link', async () => {
    // `kirocrew://apps/detail/<name>` names an app in the local Crew. A bare
    // navigate would route the local pane while it stays hidden behind the
    // Remote Crew, so the link would appear to open nothing.
    const store = createTestStore()
    store.dispatch(setActiveId('remote-1'))
    renderWithProviders(
      <NavigationLeaveGuardProvider><RouterProbe /><App /></NavigationLeaveGuardProvider>,
      { route: '/capabilities?tab=drafts', store },
    )
    await paneReady()
    await waitFor(() => expect(nativeHandler).not.toBeNull())
    act(() => { nativeHandler!('/apps/detail/demo-app') })
    expect(store.getState().instances.activeId).toBeNull()
    await waitFor(() => expect(screen.getByTestId('router-location').textContent).toBe('/apps/detail/demo-app'))
  })

  it('shows an app detail link\'s leave prompt on the local Crew and keeps the page when declined', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false)
    const store = createTestStore()
    store.dispatch(setActiveId('remote-1'))
    renderWithProviders(
      <NavigationLeaveGuardProvider><RouterProbe /><App /></NavigationLeaveGuardProvider>,
      { route: '/capabilities?tab=drafts', store },
    )
    await paneReady()
    typeDraft('half-written prompt')
    await waitFor(() => expect(nativeHandler).not.toBeNull())
    act(() => { nativeHandler!('/apps/detail/demo-app') })
    expect(confirmSpy).toHaveBeenCalled()
    expect(store.getState().instances.activeId).toBeNull()
    expect(screen.getByTestId('router-location').textContent).toBe('/capabilities?tab=drafts')
    expect(draftValue()).toBe('half-written prompt')
  })

  it('brings the local Crew forward over a Remote Crew pane for a Bots page link', async () => {
    const store = createTestStore()
    store.dispatch(setActiveId('remote-1'))
    renderWithProviders(
      <NavigationLeaveGuardProvider><RouterProbe /><App /></NavigationLeaveGuardProvider>,
      { route: '/capabilities?tab=drafts', store },
    )
    await paneReady()
    await waitFor(() => expect(nativeHandler).not.toBeNull())
    act(() => { nativeHandler!('/members?member=code-reviewer') })
    expect(store.getState().instances.activeId).toBeNull()
    await waitFor(() => expect(screen.getByTestId('router-location').textContent).toBe('/members?member=code-reviewer'))
    // The /members route renders MembersPage through React.lazy behind Suspense.
    expect(await screen.findByTestId('members-page', undefined, { timeout: LAZY_PAGE_TIMEOUT_MS })).toBeInTheDocument()
  })

  it('shows a Bots page link\'s leave prompt on the local Crew and keeps the page when declined', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false)
    const store = createTestStore()
    store.dispatch(setActiveId('remote-1'))
    renderWithProviders(
      <NavigationLeaveGuardProvider><RouterProbe /><App /></NavigationLeaveGuardProvider>,
      { route: '/capabilities?tab=drafts', store },
    )
    await paneReady()
    typeDraft('half-written prompt')
    await waitFor(() => expect(nativeHandler).not.toBeNull())
    act(() => { nativeHandler!('/members?member=fixer') })
    expect(confirmSpy).toHaveBeenCalled()
    expect(store.getState().instances.activeId).toBeNull()
    expect(screen.getByTestId('router-location').textContent).toBe('/capabilities?tab=drafts')
    expect(draftValue()).toBe('half-written prompt')
  })

  it('follows the menu path once the confirm is accepted', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    renderDashboard()
    await paneReady()
    typeDraft('half-written prompt')
    await waitFor(() => expect(nativeHandler).not.toBeNull())
    act(() => { nativeHandler!('/schedule') })
    await waitFor(() => expect(screen.queryByLabelText('draft')).toBeNull())
  })

  // `kirocrew://remote-crew/add` arrives as the route the desktop resolver
  // built. Its values go to the add form through the store, never into the
  // dashboard's own URL, and Remote Crew is the local Crew's page.
  const addLinkRoute = '/settings/instances?host=me%40devbox.example.com&port=5476&name=Dev%20box'

  it('fills in the Remote Crew add form for an add link, on the local Crew, at the bare page', async () => {
    const store = createTestStore()
    store.dispatch(setActiveId('remote-1'))
    renderWithProviders(
      <NavigationLeaveGuardProvider><RouterProbe /><App /></NavigationLeaveGuardProvider>,
      { route: '/capabilities?tab=drafts', store },
    )
    await paneReady()
    await waitFor(() => expect(nativeHandler).not.toBeNull())
    act(() => { nativeHandler!(addLinkRoute) })
    expect(store.getState().instances.activeId).toBeNull()
    expect(store.getState().instances.crewForms.addLink).toEqual({ host: 'me@devbox.example.com', port: '5476', name: 'Dev box' })
    expect(store.getState().instances.crewForms.addLinkSeq).toBe(1)
    await waitFor(() => expect(screen.getByTestId('router-location').textContent).toBe('/settings/instances'))
  })

  it('leaves the add form and the page alone when an add link\'s leave prompt is declined', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false)
    const store = createTestStore()
    renderWithProviders(
      <NavigationLeaveGuardProvider><RouterProbe /><App /></NavigationLeaveGuardProvider>,
      { route: '/capabilities?tab=drafts', store },
    )
    await paneReady()
    typeDraft('half-written prompt')
    await waitFor(() => expect(nativeHandler).not.toBeNull())
    act(() => { nativeHandler!(addLinkRoute) })
    expect(confirmSpy).toHaveBeenCalled()
    expect(store.getState().instances.crewForms).toEqual({ add: null, edit: null })
    expect(screen.getByTestId('router-location').textContent).toBe('/capabilities?tab=drafts')
    expect(draftValue()).toBe('half-written prompt')
  })

  it('treats a plain Remote Crew path from the menu as an ordinary navigation', async () => {
    const store = createTestStore()
    renderWithProviders(
      <NavigationLeaveGuardProvider><RouterProbe /><App /></NavigationLeaveGuardProvider>,
      { route: '/capabilities?tab=drafts', store },
    )
    await paneReady()
    await waitFor(() => expect(nativeHandler).not.toBeNull())
    act(() => { nativeHandler!('/settings/instances') })
    await waitFor(() => expect(screen.getByTestId('router-location').textContent).toBe('/settings/instances'))
    expect(store.getState().instances.crewForms).toEqual({ add: null, edit: null })
  })
})

describe("a jump inside a file's own window", () => {
  const address = '/popout/file?path=%2Fw%2Fnotes.md&sid=alpha'
  beforeEach(() => { navIntent.fromFile.mockClear(); navIntent.files.clear(); window.history.replaceState(null, '', address) })
  afterEach(() => { window.history.replaceState(null, '', '/'); cleanup() })

  const openBeta = (chat: ChatState, ok = true) => resumeLandedActions(chat, { ok, key: 'beta', messages: [] }, 'r', { key: 'beta', title: 'Beta' })
  const editFile = async () => {
    // The frame is a lazy route: its chunk loads before the first read shows.
    fireEvent.click(await screen.findByText('read', {}, LAZY_ROUTE_CHUNK))
    fireEvent.change(screen.getByLabelText('file text'), { target: { value: 'my edit' } })
  }

  it.each([
    ['a page', '/schedule?tab=runs', () => [], { path: '/schedule', search: '?tab=runs' }],
    ['a chat', '/chat', () => [setActiveSlot('beta')], { path: '/chat', slotKey: 'beta', leaveSplit: true }],
    ['a chat that the gateway opens first', '/chat', openBeta, { path: '/chat', slotKey: 'beta', leaveSplit: true }],
    ['its chat page for a chat that cannot be opened', '/chat', (chat: ChatState) => openBeta(chat, false), { path: '/chat' }],
  ])('keeps the unsaved edit, and the main window shows %s', async (_what, to, opens, handed) => {
    const { store } = renderDashboard(address)
    await editFile()
    const [opened, landed] = opens(store.getState().chat)
    act(() => { if (opened) store.dispatch(opened); navigateInTest(to) })
    if (landed) {
      await waitFor(() => expect(routeCommits.at(-1)).toBe(to))
      expect(navIntent.fromFile).not.toHaveBeenCalled()
      window.history.replaceState(null, '', to)
      expect(filePopoutSlot()).toBe('alpha') // what is kept from the file now is still its own chat's
      act(() => { store.dispatch(landed) })
    }
    await waitFor(() => expect(navIntent.fromFile.mock.calls).toEqual([[handed]]))
    await waitFor(() => expect(screen.getByTestId('router-location').textContent).toBe(address)) // the token stays out
    expect(screen.getByLabelText('file text')).toHaveValue('my edit')
    expect(store.getState().chat.activeSlot).toBeNull() // the next jump carries no chat of this one
    expect([...navIntent.files]).toEqual(['/w/notes.md'])
    act(() => { navigateInTest(-1) }) // Back in the window: no second jump
    expect(navIntent.fromFile).toHaveBeenCalledTimes(1)
  })

  it('hands over the newer jump when the chat of an older one opens before it renders', async () => {
    const { store } = renderDashboard(address)
    await editFile()
    const [opened, landed] = openBeta(store.getState().chat)
    act(() => { store.dispatch(opened); navigateInTest('/chat') })
    await waitFor(() => expect(routeCommits.at(-1)).toBe('/chat'))
    act(() => { navigateInTest('/schedule'); store.dispatch(landed) })
    await waitFor(() => expect(navIntent.fromFile.mock.calls).toEqual([[{ path: '/schedule' }]]))
    expect(screen.getByLabelText('file text')).toHaveValue('my edit')
  })

  it('hands an open chat over at once while a chat picked before it is still being opened', async () => {
    const { store } = renderDashboard(address)
    await editFile()
    const [opened, landed] = openBeta(store.getState().chat)
    act(() => { store.dispatch(opened); navigateInTest('/chat') })
    await waitFor(() => expect(routeCommits.at(-1)).toBe('/chat'))
    act(() => { store.dispatch(setActiveSlot('gamma')); navigateInTest('/chat') })
    const gamma = [[{ path: '/chat', slotKey: 'gamma', leaveSplit: true }]]
    await waitFor(() => expect(navIntent.fromFile.mock.calls).toEqual(gamma))
    act(() => { store.dispatch(landed) })
    expect(navIntent.fromFile.mock.calls).toEqual(gamma)
    expect(screen.getByLabelText('file text')).toHaveValue('my edit')
  })

  it('shows its file and hands the jump over when the jump was quicker than the file', async () => {
    renderDashboard('/schedule?tab=runs') // the window was loaded with the file, and is here already
    // The frame is a lazy route: its chunk loads before it can hand the jump over.
    await waitFor(() => expect(navIntent.fromFile.mock.calls).toEqual([[{ path: '/schedule', search: '?tab=runs' }]]), LAZY_ROUTE_CHUNK)
    await waitFor(() => expect(screen.getByTestId('router-location')).toHaveTextContent(address))
    await editFile()
    expect([...navIntent.files]).toEqual(['/w/notes.md'])
  })

  it('leaves the other pop-outs as they are', async () => {
    window.history.replaceState(null, '', '/popout/terminal')
    renderDashboard('/popout/terminal')
    act(() => { navigateInTest('/schedule') })
    await waitFor(() => expect(screen.getByTestId('router-location')).toHaveTextContent('/popout/terminal'))
    expect(navIntent.fromFile).not.toHaveBeenCalled()
  })
})

describe('native history step relayed from a macOS swipe', () => {
  // The desktop shell relays a swipe (how a mouse's Back/Forward buttons reach
  // the macOS app under Logitech's Options software) as one history step. The
  // step's own behaviour is pinned in nativeHistoryStep.test; this pins that
  // the dashboard actually listens, for as long as it is mounted.
  afterEach(() => {
    delete (window as unknown as { electronAPI?: unknown }).electronAPI
    vi.restoreAllMocks(); cleanup()
  })

  it('subscribes once the dashboard mounts and lets go on unmount', async () => {
    const unsubscribe = vi.fn()
    const onHistoryStep = vi.fn(() => unsubscribe)
    ;(window as unknown as { electronAPI?: unknown }).electronAPI = { onHistoryStep }
    const { unmount } = renderDashboard()
    await paneReady()
    expect(onHistoryStep).toHaveBeenCalled()
    unmount()
    expect(unsubscribe).toHaveBeenCalledTimes(onHistoryStep.mock.calls.length)
  })
})

describe('popout hand-off to the session already on screen', () => {
  beforeEach(() => { localStorage.clear(); sessionStorage.clear() })
  afterEach(() => { vi.restoreAllMocks(); cleanup() })

  const deliver = (store: ReturnType<typeof createTestStore>, activeSlot: string) => {
    act(() => { store.dispatch(setActiveSlot(activeSlot)) })
    act(() => {
      navIntent.artifactHandler!({
        path: '/chat', slotKey: 'chat-1', prefill: { slotKey: 'chat-1', prompt: 'ref', append: 'ref' },
      } as Parameters<NonNullable<typeof navIntent.artifactHandler>>[0])
    })
  }

  // Staging on mainComposerAppend is what lets the split-view grid pane for
  // that slot pick it up as well as the single-session ChatPage.
  it('stages the append for the composer consumers when /chat shows the target slot', async () => {
    const store = createTestStore()
    renderWithProviders(<NavigationLeaveGuardProvider><App /></NavigationLeaveGuardProvider>, { route: '/chat', store })
    await waitFor(() => expect(navIntent.artifactHandler).not.toBeNull())
    const windowCalls = crewWindowCalls()
    deliver(store, 'chat-1')
    expect(store.getState().chat.mainComposerAppend).toEqual({ slot: 'chat-1', text: 'ref' })
    expect(crewWindowCalls()).toBe(windowCalls) // a session still being created may open
    expect(sessionStorage.getItem(PREFILL_STORAGE_KEY)).toBeNull()
  })

  it('brings the local Crew forward when a Remote Crew, or the window of its chat, covers the target slot', async () => {
    const store = createTestStore()
    store.dispatch(setActiveId('remote-1'))
    openCrewWindow({ instanceId: 'remote-1', key: 'k1' })
    renderWithProviders(<NavigationLeaveGuardProvider><App /></NavigationLeaveGuardProvider>, { route: '/chat', store })
    await waitFor(() => expect(navIntent.artifactHandler).not.toBeNull())
    deliver(store, 'chat-1')
    expect(store.getState().chat.mainComposerAppend).toEqual({ slot: 'chat-1', text: 'ref' })
    expect(store.getState().instances.activeId).toBeNull()
    expect(currentCrewWindow()).toBeNull()
  })

  it('keeps the target slot in front when a relay Crew was still connecting over it', async () => {
    const store = createTestStore()
    renderWithProviders(<NavigationLeaveGuardProvider><App /></NavigationLeaveGuardProvider>, { route: '/chat', store })
    await waitFor(() => expect(navIntent.artifactHandler).not.toBeNull())
    act(() => { store.dispatch(relayOpenStarted({ id: 'r1', name: 'R1' })) })
    const gen = store.getState().instances.relayOpening!.gen
    deliver(store, 'chat-1')
    expect(store.getState().instances.pickSeq).not.toBe(gen) // the "Connecting…" cover is gone
    const wanted = noLaterPick(store.getState) // as a click on a closed session's chip asks once its lookup answers
    deliver(store, 'chat-1')
    expect(wanted()).toBe(true)
    act(() => { store.dispatch(relayPaneOpened({ id: 'r1', name: 'R1', gen })) })
    expect(store.getState().instances.relayActive ?? null).toBeNull()
    expect(store.getState().instances.relayTabs).toEqual([{ id: 'r1', name: 'R1' }])
  })

  it('seeds the prefill instead when /chat shows another slot', async () => {
    const store = createTestStore()
    renderWithProviders(<NavigationLeaveGuardProvider><App /></NavigationLeaveGuardProvider>, { route: '/chat', store })
    await waitFor(() => expect(navIntent.artifactHandler).not.toBeNull())
    deliver(store, 'chat-2')
    expect(store.getState().chat.mainComposerAppend).toBeNull()
    expect(sessionStorage.getItem(PREFILL_STORAGE_KEY)).toContain('"prompt":"ref"')
  })

  const messageBox = <textarea aria-label="Message" data-composer-input="" />
  it.each([
    ['a pane of another session', <div data-chat-pane="" data-pane-slot="chat-2">{messageBox}</div>, 1],
    ['its own pane', <div data-chat-pane="" data-pane-slot="chat-1">{messageBox}</div>, 0],
    ['its own pane, whose box an approval card put away', <div data-chat-pane="" data-pane-slot="chat-1" />, 0],
    ['no pane and no box', null, 1],
    ['the single chat', messageBox, 0],
  ])('leaves Split View for the open session only when nothing shows it: %s', async (_what, shown, times) => {
    const store = createTestStore()
    renderWithProviders(<NavigationLeaveGuardProvider><App />{shown}</NavigationLeaveGuardProvider>, { route: '/chat', store })
    await waitFor(() => expect(navIntent.artifactHandler).not.toBeNull())
    act(() => { store.dispatch(setActiveSlot('chat-1')) })
    act(() => { navIntent.artifactHandler!({ path: '/chat', slotKey: 'chat-1', leaveSplit: true, prefill: { slotKey: 'chat-1', prompt: 'ref', append: 'ref' } }) })
    expect(store.getState().chat.mainComposerAppend).toEqual({ slot: 'chat-1', text: 'ref' })
    expect(store.getState().chat.leaveSplitSeq ?? 0).toBe(times)
  })

  it.each([[true, 1], [undefined, 0]])('leaves Split View only when the hand-off says so: %s', async (leaveSplit, times) => {
    const store = createTestStore()
    renderWithProviders(<NavigationLeaveGuardProvider><App /></NavigationLeaveGuardProvider>, { route: '/chat', store })
    await waitFor(() => expect(navIntent.artifactHandler).not.toBeNull())
    act(() => { navIntent.artifactHandler!({ path: '/chat', slotKey: 'chat-1', leaveSplit }) })
    expect(store.getState().chat.leaveSplitSeq ?? 0).toBe(times)
  })

  it('opens a slot only while it still shows the conversation the hand-off names', async () => {
    const store = createTestStore()
    const asked = vi.fn().mockRejectedValue(Object.assign(new Error('gone'), { status: 404 }))
    Object.assign(api, { chatSlotDetail: asked })
    renderWithProviders(<NavigationLeaveGuardProvider><App /></NavigationLeaveGuardProvider>, { route: '/chat', store })
    await waitFor(() => expect(navIntent.artifactHandler).not.toBeNull())
    await act(async () => { navIntent.artifactHandler!({ path: '/chat', slotKey: 'chat-1', slotIdentity: 'its-chat', leaveSplit: true }) })
    expect(JSON.stringify(asked.mock.calls)).toContain('its-chat')
    delete (api as { chatSlotDetail?: unknown }).chatSlotDetail
    await waitFor(() => expect(store.getState().chat.agentSwitchNotice?.message).toBe(i18nT('store.chatSlice.session_closed_find_in_older_sessions')))
  })

  it('brings the local Crew forward over a Remote Crew pane, once the page may be left', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false)
    const store = createTestStore()
    store.dispatch(setActiveId('remote-1'))
    renderWithProviders(<NavigationLeaveGuardProvider><RouterProbe /><App /></NavigationLeaveGuardProvider>, { route: '/capabilities?tab=drafts', store })
    await paneReady()
    typeDraft('half-written prompt')
    await waitFor(() => expect(navIntent.artifactHandler).not.toBeNull())
    const handOff = () => act(() => { navIntent.artifactHandler!({ path: '/chat', slotKey: 'chat-1' }) })
    handOff()
    expect(confirmSpy).toHaveBeenCalled()
    expect(store.getState().instances.activeId).toBe('remote-1')
    confirmSpy.mockReturnValue(true)
    handOff()
    expect(store.getState().instances.activeId).toBeNull()
    await waitFor(() => expect(screen.getByTestId('router-location').textContent).toBe('/chat'))
  })
})
