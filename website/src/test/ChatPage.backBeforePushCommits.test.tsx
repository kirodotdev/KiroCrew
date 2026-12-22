/**
 * Back pressed while a session switch's URL push is still uncommitted.
 *
 * The dashboard mounts `<BrowserRouter>`, which commits every location change
 * inside `React.startTransition`. A push therefore moves `window.history` at
 * once, while the rendered location (key, search) keeps naming the entry it
 * left until the transition commits. MemoryRouter settles in the same act()
 * and cannot show that window, so these tests drive a real browser history
 * through `unstable_HistoryRouter` and hold its listener notifications: the
 * held updates are exactly the router's pending transition. Releasing them in
 * order reproduces what React commits when Back lands before the push does.
 */
import { describe, it, expect, beforeEach, vi, afterEach } from 'vitest'
import { useLayoutEffect } from 'react'
import { act, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { Routes, Route, UNSAFE_createBrowserHistory, unstable_HistoryRouter as HistoryRouter, useLocation } from 'react-router-dom'
import { createTestStore } from './helpers'
import { deleteSlot, resumeFromHistory, switchSlot } from '../store/chatSlice'
import { api } from '../api/client'
import { sessionEntryState } from '../utils/sessionUrlHistory'
import { RouteHistoryTracker } from '../components/NavHistoryArrows'
import { _resetRouteHistoryPositionForTest, canGoForward } from '../lib/routeHistoryPosition'
import { sseSlots } from '../store/dashboardSlice'
import { ThemeProvider } from '../hooks/useTheme'
import type { RootState } from '../store'
import type { ChatSlot } from '../types'

const framed = vi.hoisted(() => ({ value: false }))
const ownTabs = vi.hoisted(() => ({ value: false }))
const narrow = vi.hoisted(() => ({ value: false, subs: new Set<() => void>() }))
vi.mock('../hooks/useIsMobile', async importOriginal => {
  const { useSyncExternalStore } = await import('react')
  const subscribe = (cb: () => void) => { narrow.subs.add(cb); return () => { narrow.subs.delete(cb) } }
  return {
    ...await importOriginal<typeof import('../hooks/useIsMobile')>(),
    useIsMobile: () => useSyncExternalStore(subscribe, () => narrow.value),
  }
})
vi.mock('../utils/sessionUrlHistory', async importOriginal => ({
  ...await importOriginal<typeof import('../utils/sessionUrlHistory')>(),
  isTopLevelDocument: () => !framed.value,
}))
vi.mock('react-virtuoso', () => ({ Virtuoso: () => null }))
vi.mock('../components/ChatInput', () => ({ default: () => null }))
vi.mock('../components/WelcomeView', () => ({ default: () => null }))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../components/MarkdownRenderer', () => ({ default: () => null }))
vi.mock('../components/TypewriterText', () => ({ default: () => null }))
vi.mock('../components/OverlayDrawer', () => ({ default: () => null }))
vi.mock('../components/AgentDropdownList', () => ({ default: () => null }))
vi.mock('../components/ModelDropdownList', () => ({ default: () => null }))
vi.mock('../components/InfoTip', () => ({ default: () => null }))
vi.mock('../components/SegmentedControl', () => ({ default: () => null }))
vi.mock('../pages/chat/CollapsibleToolGroup', () => ({ default: () => null }))
vi.mock('../pages/chat/ActivityViewer', () => ({ default: () => null }))
vi.mock('../pages/chat/SessionColorPicker', () => ({ default: () => null }))
vi.mock('../pages/chat', () => ({ ChatFooter: () => null, AssistantMessage: () => null, McpInfoButton: () => null, UserMessage: () => null, CronAckBar: () => null, NotificationItem: () => null, PinnedPrompt: () => null }))
vi.mock('../pages/ChatSidebar', () => ({ default: () => null, SIDEBAR_MIN: 200, SIDEBAR_MAX: 500 }))
vi.mock('../pages/chat/ChatSettings', () => ({ loadChatConfig: () => ({ contentWidth: 'compact', sidebarClickOpensTab: ownTabs.value }), CONTENT_WIDTH: { compact: { messages: '900px', input: '916px' }, comfortable: { messages: '84%', input: '85%' }, full: { messages: '92%', input: '93%' } } }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: null }) }))
vi.mock('../hooks/useFilteredDropdown', () => ({ useFilteredDropdown: () => ({ filtered: [], query: '', setQuery: vi.fn(), selectedIndex: 0, setSelectedIndex: vi.fn(), onKeyDown: vi.fn() }) }))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../api/client', () => ({
  api: Object.fromEntries(
    ['sessions', 'chatSlotDetail', 'createChatSlot', 'deleteChatSlot', 'resumeChatSlot',
     'deleteSession', 'agentDetail', 'approveChatSlot', 'chatSlotAgent', 'chatSlotModel',
     'chatSlotWorkspace', 'models', 'planFromChat', 'renameSlot',
     'resolveApproval', 'screenshot', 'slackChannels', 'slackLink', 'spawnList',
     'stopChatSlot', 'uploadFiles', 'voiceSynthesize', 'workspaces', 'chatSlots',
     'notifications', 'status', 'generateTitle', 'kirocrewConfig', 'agentResolvedModel',
     'chatSlotsUnrestored', 'sessionsNamed'].map(k => [k, vi.fn().mockResolvedValue(
      k === 'chatSlotDetail' ? { messages: [], has_more: false, total: 0 } : {}
    )])
  ),
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((q: string) => ({
    matches: false, media: q, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })),
})
globalThis.fetch = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({}) }) as unknown as typeof fetch

import ChatPage from '../pages/ChatPage'

const slot = (key: string, title: string): ChatSlot => ({
  key, title, messages: 0, running: false, mode: '', created: '', last_ts: '',
})
const ORIGIN = slot('chat-1-100', 'Alpha')
const NEW = slot('chat-2-200', 'Beta')
const THIRD = slot('chat-3-300', 'Gamma')

type BrowserHistory = ReturnType<typeof UNSAFE_createBrowserHistory>

/** The path of the location the router has COMMITTED. `window.location` moves
 *  the moment a write is issued; this moves when React commits it, which is the
 *  only point from which a later write is not "on top of an uncommitted one".
 *  Written in an effect: a render that is thrown away commits nothing. */
let committedPath = ''
function CommittedLocation() {
  const { pathname } = useLocation()
  useLayoutEffect(() => { committedPath = pathname }, [pathname])
  return null
}

/** A real browser history whose listener calls can be held back, standing in
 *  for the router's not-yet-committed transition. */
function heldBrowserHistory() {
  const inner = UNSAFE_createBrowserHistory({ window, v5Compat: true })
  const held: Array<() => void> = []
  let holding = false
  const history = Object.create(inner) as BrowserHistory
  history.listen = fn => inner.listen(update => {
    if (holding) held.push(() => fn(update))
    else fn(update)
  })
  return {
    history,
    hold() { holding = true },
    release() {
      holding = false
      for (const notify of held.splice(0)) notify()
    },
  }
}

function renderOnBrowserHistory() {
  const router = heldBrowserHistory()
  const store = createTestStore({
    dashboard: {
      status: { platform: 'darwin' }, connected: true, slots: [ORIGIN, NEW, THIRD], slotsLoaded: true, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    },
    chat: {
      activeSlot: null, messages: [], slotRunning: false, slotStopping: false, slotState: 'idle',
      slotStatusDetail: {}, slotHasMore: false, slotOldestIndex: 0, loadingOlder: false,
      lastChunkSeq: undefined, history: [], historyHasMore: false, historyOffset: 0,
      pendingInput: null, slotContextPct: {}, voicePlaying: false, voiceAudio: null,
      subagents: {}, toolLog: [], activityOpen: false, activityTab: 'logs', slotActivity: {}, slotHistory: [],
      slotMessages: {}, slotLoading: false,
    },
  } as unknown as Partial<RootState>)
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <HistoryRouter history={router.history}>
            <CommittedLocation />
            <RouteHistoryTracker />
            <Routes>
              <Route path="/chat/:slug?" element={<ChatPage />} />
            </Routes>
          </HistoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  return { store, router }
}

const liveSid = () => new URLSearchParams(window.location.search).get('sid')

function nextPopstate(): Promise<void> {
  return new Promise(resolve => window.addEventListener('popstate', () => resolve(), { once: true }))
}

/** Back or Forward, with the popstate and every update it starts inside one act. */
async function traverse(step: 'back' | 'forward') {
  await act(async () => {
    const popped = nextPopstate()
    window.history[step]()
    await popped
  })
}

/** Traverse once the router has committed, and wait for the view to follow. */
async function traverseTo(store: ReturnType<typeof createTestStore>, step: 'back' | 'forward', key: string) {
  await traverse(step)
  await waitFor(() => expect(store.getState().chat.activeSlot).toBe(key))
  expect(liveSid()).toBe(key)
}

/** Open the origin session and let its URL settle on a committed entry. The
 *  open takes a turn of its own after the list is known, so its slug replace is
 *  issued outside the mount's act: the address bar shows it before the router
 *  has committed it, and each test below starts from the committed entry. */
async function openOrigin() {
  const env = renderOnBrowserHistory()
  await waitFor(() => expect(env.store.getState().chat.activeSlot).toBe(ORIGIN.key))
  await waitFor(() => expect(window.location.pathname).toBe('/chat/alpha'))
  await waitFor(() => expect(committedPath).toBe('/chat/alpha'))
  return env
}

beforeEach(() => {
  localStorage.clear()
  committedPath = ''
  ownTabs.value = false
  narrow.value = false
  _resetRouteHistoryPositionForTest()
  window.history.replaceState(null, '', `/chat?sid=${ORIGIN.key}`)
  vi.mocked(api.resumeChatSlot).mockReset().mockResolvedValue({} as never)
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.clearAllMocks()
})

describe('Back while a session switch push is uncommitted', () => {
  it('returns the view to the session the URL names', async () => {
    const { store, router } = await openOrigin()

    router.hold()
    await act(async () => { await store.dispatch(switchSlot(NEW.key)) })
    // The push reached the browser; the router has not committed it.
    expect(liveSid()).toBe(NEW.key)

    await traverse('back')
    expect(liveSid()).toBe(ORIGIN.key)

    await act(async () => { router.release() })

    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(ORIGIN.key))
    expect(liveSid()).toBe(ORIGIN.key)
  })

  it('still honours Back when a slot frame re-renders before the router commits', async () => {
    const { store, router } = await openOrigin()

    router.hold()
    await act(async () => { await store.dispatch(switchSlot(NEW.key)) })
    await traverse('back')
    // A frame between the pop and its commit re-runs URL sync on the stale
    // rendered location; it must not push the URL forward over the Back.
    await act(async () => { store.dispatch(sseSlots([ORIGIN, { ...NEW, messages: 1 }])) })
    await act(async () => { router.release() })

    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(ORIGIN.key))
    expect(liveSid()).toBe(ORIGIN.key)
  })

  it('pushes one history entry per switch when a slot frame lands before the commit', async () => {
    const { store, router } = await openOrigin()
    const push = vi.spyOn(window.history, 'pushState')

    router.hold()
    await act(async () => { await store.dispatch(switchSlot(NEW.key)) })
    await act(async () => { store.dispatch(sseSlots([ORIGIN, { ...NEW, messages: 1 }])) })
    await act(async () => { router.release() })

    await waitFor(() => expect(liveSid()).toBe(NEW.key))
    expect(push).toHaveBeenCalledTimes(1)
    expect(store.getState().chat.activeSlot).toBe(NEW.key)
  })

  it('keeps an entry for each session when a second switch lands before the first commits', async () => {
    const { store, router } = await openOrigin()
    const push = vi.spyOn(window.history, 'pushState')

    router.hold()
    await act(async () => { await store.dispatch(switchSlot(NEW.key)) })
    await act(async () => { await store.dispatch(switchSlot(THIRD.key)) })
    // The second switch must push on top of the first, not replace it.
    expect(push).toHaveBeenCalledTimes(2)
    expect(liveSid()).toBe(THIRD.key)
    await act(async () => { router.release() })

    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(THIRD.key))
    expect(liveSid()).toBe(THIRD.key)
    await traverseTo(store, 'back', NEW.key)
    await traverseTo(store, 'back', ORIGIN.key)
    await traverseTo(store, 'forward', NEW.key)
    await traverseTo(store, 'forward', THIRD.key)
    expect(push).toHaveBeenCalledTimes(2)
  })

  it('pushes a switch that lands while a same-session slug replace is uncommitted', async () => {
    const { store, router } = await openOrigin()
    const push = vi.spyOn(window.history, 'pushState')
    const replace = vi.spyOn(window.history, 'replaceState')

    router.hold()
    // The title changes, so URL sync replaces the origin entry's slug.
    await act(async () => { store.dispatch(sseSlots([{ ...ORIGIN, title: 'Alpha Two' }, NEW, THIRD])) })
    expect(replace).toHaveBeenCalledTimes(1)
    expect(window.location.pathname).toBe('/chat/alpha-two')
    await act(async () => { await store.dispatch(switchSlot(NEW.key)) })
    expect(push).toHaveBeenCalledTimes(1)
    await act(async () => { router.release() })

    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(NEW.key))
    await traverseTo(store, 'back', ORIGIN.key)
    expect(window.location.pathname).toBe('/chat/alpha-two')
  })
})

describe('one Back entry per session open, none per close', () => {
  const idx = () => (window.history.state as { idx?: number } | null)?.idx

  it('adds one entry when an open also navigates to the chat route itself', async () => {
    // The Command Bar's session rows switch, then call navigate('/chat'). That
    // push is still uncommitted when URL sync runs, so the rendered `?sid=`
    // names the session being left.
    const { store, router } = await openOrigin()
    const push = vi.spyOn(window.history, 'pushState')

    router.hold()
    await act(async () => {
      void store.dispatch(switchSlot({ key: NEW.key, announceOnMissing: true, gesture: true }))
      router.history.push('/chat')
    })
    await act(async () => { router.release() })

    await waitFor(() => expect(liveSid()).toBe(NEW.key))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(NEW.key))
    expect(push).toHaveBeenCalledTimes(1)
    await traverseTo(store, 'back', ORIGIN.key)
  })

  it('adds one entry when an open of an older session navigates before its resume lands', async () => {
    // A Command Bar row for a session that is not open resumes it, then calls
    // navigate('/chat'). The resume leaves `activeSlot` on the session being
    // left until it answers.
    const OLD = { key: 'chat-9-900', title: 'Older' }
    let answer!: (v: unknown) => void
    vi.mocked(api.resumeChatSlot).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    const { store, router } = await openOrigin()
    const push = vi.spyOn(window.history, 'pushState')

    await act(async () => {
      void store.dispatch(resumeFromHistory(OLD))
      router.history.push('/chat')
    })
    expect(store.getState().chat.activeSlot).toBe(ORIGIN.key)
    await act(async () => { answer({ ok: true, key: OLD.key, messages: [], total: 0, has_more: false, next_before: 0, mode: '', surface: '' }) })

    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(OLD.key))
    await waitFor(() => expect(liveSid()).toBe(OLD.key))
    expect(push).toHaveBeenCalledTimes(1)
    expect(idx()).toBe(1)
    await traverseTo(store, 'back', ORIGIN.key)
  })

  it('adds one entry when an open navigates while a same-session slug replace is uncommitted', async () => {
    const OLD = { key: 'chat-9-900', title: 'Older' }
    let answer!: (v: unknown) => void
    vi.mocked(api.resumeChatSlot).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    const { store, router } = await openOrigin()
    const push = vi.spyOn(window.history, 'pushState')

    router.hold()
    await act(async () => { store.dispatch(sseSlots([{ ...ORIGIN, title: 'Alpha Two' }, NEW, THIRD])) })
    expect(window.location.pathname).toBe('/chat/alpha-two')
    await act(async () => {
      void store.dispatch(resumeFromHistory(OLD))
      router.history.push('/chat')
    })
    await act(async () => { answer({ ok: true, key: OLD.key, messages: [], total: 0, has_more: false, next_before: 0, mode: '', surface: '' }) })
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(OLD.key))
    await act(async () => { router.release() })

    await waitFor(() => expect(liveSid()).toBe(OLD.key))
    expect(push).toHaveBeenCalledTimes(1)
    expect(idx()).toBe(1)
    await traverseTo(store, 'back', ORIGIN.key)
  })

  it('names the session still on screen once a resume that navigated fails', async () => {
    let answer!: (v: unknown) => void
    vi.mocked(api.resumeChatSlot).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    const { store, router } = await openOrigin()

    await act(async () => {
      void store.dispatch(resumeFromHistory({ key: 'chat-9-900', title: 'Older' }))
      router.history.push('/chat')
    })
    await act(async () => { answer({ ok: false, key: 'chat-9-900' }) })

    await waitFor(() => expect(liveSid()).toBe(ORIGIN.key))
    expect(store.getState().chat.activeSlot).toBe(ORIGIN.key)
  })

  it('steps Back when closing the active tab lands on the session the entry under it names', async () => {
    localStorage.setItem('mc-session-tabs-chat', JSON.stringify([ORIGIN.key, NEW.key]))
    const { store } = await openOrigin()
    await act(async () => { await store.dispatch(switchSlot(NEW.key)) })
    await waitFor(() => expect(committedPath).toBe('/chat/beta'))
    expect(idx()).toBe(1)
    const push = vi.spyOn(window.history, 'pushState')

    await act(async () => { (await screen.findByLabelText('Close tab Beta')).click() })

    await waitFor(() => expect(idx()).toBe(0))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(ORIGIN.key))
    expect(liveSid()).toBe(ORIGIN.key)
    expect(push).not.toHaveBeenCalled()
  })

  it('steps Back on a tab close after an older session opened whose navigate committed before its resume', async () => {
    const OLD = slot('chat-9-900', 'Older')
    ownTabs.value = true
    localStorage.setItem('mc-session-tabs-chat', JSON.stringify([ORIGIN.key]))
    let answer!: (v: unknown) => void
    vi.mocked(api.resumeChatSlot).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    const { store, router } = await openOrigin()

    await act(async () => {
      void store.dispatch(resumeFromHistory({ ...OLD, opensTab: true }))
      router.history.push('/chat')
    })
    await waitFor(() => expect(committedPath).toBe('/chat'))
    await act(async () => { answer({ ok: true, key: OLD.key, messages: [], total: 0, has_more: false, next_before: 0, mode: '', surface: '' }) })
    await act(async () => { store.dispatch(sseSlots([ORIGIN, OLD, NEW, THIRD])) })
    await waitFor(() => expect(liveSid()).toBe(OLD.key))
    expect(idx()).toBe(1)

    await act(async () => { (await screen.findByLabelText('Close tab Older')).click() })

    await waitFor(() => expect(idx()).toBe(0))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(ORIGIN.key))
    expect(liveSid()).toBe(ORIGIN.key)
  })

  it('replaces instead of stepping Back in a framed document, whose Back is its parent\'s', async () => {
    framed.value = true
    try {
      localStorage.setItem('mc-session-tabs-chat', JSON.stringify([ORIGIN.key, NEW.key]))
      const { store } = await openOrigin()
      await act(async () => { await store.dispatch(switchSlot(NEW.key)) })
      await waitFor(() => expect(committedPath).toBe('/chat/beta'))
      const back = vi.spyOn(window.history, 'back')
      const go = vi.spyOn(window.history, 'go')

      await act(async () => { (await screen.findByLabelText('Close tab Beta')).click() })

      await waitFor(() => expect(liveSid()).toBe(ORIGIN.key))
      expect(idx()).toBe(1)
      expect(back).not.toHaveBeenCalled()
      expect(go).not.toHaveBeenCalled()
    } finally {
      framed.value = false
    }
  })

  it('replaces instead of stepping Back when a tab closes in the narrow layout', async () => {
    localStorage.setItem('mc-session-tabs-chat', JSON.stringify([ORIGIN.key, NEW.key]))
    const { store } = await openOrigin()
    await act(async () => { await store.dispatch(switchSlot(NEW.key)) })
    await waitFor(() => expect(committedPath).toBe('/chat/beta'))
    expect(idx()).toBe(1)
    await act(async () => {
      narrow.value = true
      for (const notify of narrow.subs) notify()
    })
    const back = vi.spyOn(window.history, 'back')
    const go = vi.spyOn(window.history, 'go')

    await act(async () => { (await screen.findByLabelText('Close tab Beta')).click() })

    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(ORIGIN.key))
    await waitFor(() => expect(liveSid()).toBe(ORIGIN.key))
    expect(idx()).toBe(1)
    expect(back).not.toHaveBeenCalled()
    expect(go).not.toHaveBeenCalled()
  })

  it('replaces instead of pushing when closing the active tab lands elsewhere', async () => {
    localStorage.setItem('mc-session-tabs-chat', JSON.stringify([ORIGIN.key, NEW.key, THIRD.key]))
    const { store } = await openOrigin()
    await act(async () => { await store.dispatch(switchSlot(NEW.key)) })
    await waitFor(() => expect(committedPath).toBe('/chat/beta'))
    const push = vi.spyOn(window.history, 'pushState')

    // The right neighbour takes the selection.
    await act(async () => { (await screen.findByLabelText('Close tab Beta')).click() })

    await waitFor(() => expect(liveSid()).toBe(THIRD.key))
    expect(idx()).toBe(1)
    expect(push).not.toHaveBeenCalled()
    await traverseTo(store, 'back', ORIGIN.key)
  })

  it('steps Back when closing the session on screen lands on the session the entry under it names', async () => {
    const { store } = await openOrigin()
    await act(async () => { await store.dispatch(switchSlot(NEW.key)) })
    await waitFor(() => expect(committedPath).toBe('/chat/beta'))
    const push = vi.spyOn(window.history, 'pushState')

    await act(async () => { await store.dispatch(deleteSlot(NEW.key)) })
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(ORIGIN.key))
    // The close's hold spends and retires over the next authoritative lists.
    for (let i = 0; i < 4; i++) await act(async () => { store.dispatch(sseSlots([ORIGIN, THIRD])) })

    await waitFor(() => expect(idx()).toBe(0))
    expect(liveSid()).toBe(ORIGIN.key)
    expect(store.getState().chat.activeSlot).toBe(ORIGIN.key)
    expect(push).not.toHaveBeenCalled()
  })

  it('reopens the closed tab\'s session on Forward after the close stepped Back', async () => {
    localStorage.setItem('mc-session-tabs-chat', JSON.stringify([ORIGIN.key, NEW.key]))
    const { store } = await openOrigin()
    await act(async () => { await store.dispatch(switchSlot(NEW.key)) })
    await waitFor(() => expect(committedPath).toBe('/chat/beta'))
    await act(async () => { (await screen.findByLabelText('Close tab Beta')).click() })
    await waitFor(() => expect(idx()).toBe(0))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(ORIGIN.key))

    await traverseTo(store, 'forward', NEW.key)
    expect(idx()).toBe(1)
  })

  it('stays on the landing on Forward after closing the session on screen stepped Back', async () => {
    const { store } = await openOrigin()
    await act(async () => { await store.dispatch(switchSlot(NEW.key)) })
    await waitFor(() => expect(committedPath).toBe('/chat/beta'))
    await act(async () => { await store.dispatch(deleteSlot(NEW.key)) })
    for (let i = 0; i < 4; i++) await act(async () => { store.dispatch(sseSlots([ORIGIN, THIRD])) })
    await waitFor(() => expect(idx()).toBe(0))

    await traverse('forward')

    await waitFor(() => expect(idx()).toBe(1))
    expect(store.getState().chat.activeSlot).toBe(ORIGIN.key)
  })

  it('steps Back when closing the session on screen before its switch push commits', async () => {
    const { store, router } = await openOrigin()
    router.hold()
    await act(async () => { await store.dispatch(switchSlot(NEW.key)) })
    expect(idx()).toBe(1)

    await act(async () => { await store.dispatch(deleteSlot(NEW.key)) })
    await act(async () => { router.release() })
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(ORIGIN.key))
    for (let i = 0; i < 4; i++) await act(async () => { store.dispatch(sseSlots([ORIGIN, THIRD])) })

    await waitFor(() => expect(idx()).toBe(0))
    expect(liveSid()).toBe(ORIGIN.key)
    expect(store.getState().chat.activeSlot).toBe(ORIGIN.key)
  })

  it('still steps Back on a tab close after the title changed the entry in place', async () => {
    localStorage.setItem('mc-session-tabs-chat', JSON.stringify([ORIGIN.key, NEW.key]))
    const { store } = await openOrigin()
    await act(async () => { await store.dispatch(switchSlot(NEW.key)) })
    await waitFor(() => expect(committedPath).toBe('/chat/beta'))
    // The title lands, so URL sync replaces the entry with the new slug.
    await act(async () => { store.dispatch(sseSlots([ORIGIN, { ...NEW, title: 'Beta Two' }, THIRD])) })
    await waitFor(() => expect(committedPath).toBe('/chat/beta-two'))
    const push = vi.spyOn(window.history, 'pushState')

    await act(async () => { (await screen.findByLabelText('Close tab Beta Two')).click() })

    await waitFor(() => expect(idx()).toBe(0))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(ORIGIN.key))
    expect(liveSid()).toBe(ORIGIN.key)
    expect(push).not.toHaveBeenCalled()
  })

  it('steps Back on each close after two switches that landed before either committed', async () => {
    localStorage.setItem('mc-session-tabs-chat', JSON.stringify([ORIGIN.key, NEW.key, THIRD.key]))
    const { store, router } = await openOrigin()
    router.hold()
    await act(async () => { await store.dispatch(switchSlot(NEW.key)) })
    await act(async () => { await store.dispatch(switchSlot(THIRD.key)) })
    await act(async () => { router.release() })
    await waitFor(() => expect(committedPath).toBe('/chat/gamma'))
    expect(idx()).toBe(2)

    // Closing the last tab lands on its left neighbour, Beta, one entry down.
    await act(async () => { (await screen.findByLabelText('Close tab Gamma')).click() })
    await waitFor(() => expect(idx()).toBe(1))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(NEW.key))
    await waitFor(() => expect(committedPath).toBe('/chat/beta'))

    await act(async () => { (await screen.findByLabelText('Close tab Beta')).click() })
    await waitFor(() => expect(idx()).toBe(0))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(ORIGIN.key))
    expect(liveSid()).toBe(ORIGIN.key)
  })

  it('steps Back when closing a tab whose switch push has not committed', async () => {
    localStorage.setItem('mc-session-tabs-chat', JSON.stringify([ORIGIN.key, NEW.key]))
    const { store, router } = await openOrigin()
    router.hold()
    await act(async () => { await store.dispatch(switchSlot(NEW.key)) })
    expect(idx()).toBe(1)

    await act(async () => { (await screen.findByLabelText('Close tab Beta')).click() })
    await act(async () => { router.release() })

    await waitFor(() => expect(idx()).toBe(0))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(ORIGIN.key))
    expect(liveSid()).toBe(ORIGIN.key)
  })

  it('replaces instead of stepping Back when the entry under it was written by an earlier document', async () => {
    // A reload or a duplicated tab keeps every entry's state, but the entries
    // under the current one now belong to the earlier document, so a Back onto
    // one reloads the whole page.
    localStorage.setItem('mc-session-tabs-chat', JSON.stringify([ORIGIN.key, NEW.key]))
    window.history.replaceState({ usr: null, key: 'earlier-0', idx: 0 }, '', `/chat/alpha?sid=${ORIGIN.key}`)
    window.history.pushState(
      { usr: { sessionBelow: ORIGIN.key, doc: 'earlier-document' }, key: 'earlier-1', idx: 1 },
      '', `/chat/beta?sid=${NEW.key}`,
    )
    const { store } = renderOnBrowserHistory()
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(NEW.key))
    await waitFor(() => expect(committedPath).toBe('/chat/beta'))
    const back = vi.spyOn(window.history, 'back')
    const go = vi.spyOn(window.history, 'go')

    await act(async () => { (await screen.findByLabelText('Close tab Beta')).click() })

    await waitFor(() => expect(liveSid()).toBe(ORIGIN.key))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(ORIGIN.key))
    expect(idx()).toBe(1)
    expect(back).not.toHaveBeenCalled()
    expect(go).not.toHaveBeenCalled()
  })

  it('steps Back onto the entry under it even after a close rewrote that entry to another session', async () => {
    // Pins a known limit. The record is written with each entry and the browser
    // shows no other entry's state, so after Gamma, Back to Beta, a close of
    // Beta that rewrote that entry to Gamma, and Forward, the entry on screen
    // still records Beta under it. Built directly here: the test DOM's
    // replaceState drops the Forward entries, which a browser does not.
    // Closing Gamma then selects Beta, steps Back, and the entry there brings
    // Gamma back.
    localStorage.setItem('mc-session-tabs-chat', JSON.stringify([ORIGIN.key, THIRD.key, NEW.key]))
    window.history.replaceState({ usr: null, key: 'e0', idx: 0 }, '', `/chat/alpha?sid=${ORIGIN.key}`)
    window.history.pushState({ usr: sessionEntryState(ORIGIN.key), key: 'e1', idx: 1 }, '', `/chat/gamma?sid=${THIRD.key}`)
    window.history.pushState({ usr: sessionEntryState(NEW.key), key: 'e2', idx: 2 }, '', `/chat/gamma?sid=${THIRD.key}`)
    const { store } = renderOnBrowserHistory()
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(THIRD.key))
    await waitFor(() => expect(committedPath).toBe('/chat/gamma'))

    await act(async () => { (await screen.findByLabelText('Close tab Gamma')).click() })

    await waitFor(() => expect(idx()).toBe(1))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(THIRD.key))
    expect(liveSid()).toBe(THIRD.key)
  })

  it('returns to the origin when Back lands before an open that navigated itself commits', async () => {
    const { store, router } = await openOrigin()

    router.hold()
    await act(async () => {
      void store.dispatch(switchSlot({ key: NEW.key, announceOnMissing: true, gesture: true }))
      router.history.push('/chat')
    })
    await waitFor(() => expect(liveSid()).toBe(NEW.key))
    await traverse('back')
    expect(liveSid()).toBe(ORIGIN.key)
    await act(async () => { router.release() })

    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(ORIGIN.key))
    expect(liveSid()).toBe(ORIGIN.key)
  })

  it('leaves nothing to go Forward to after an open that navigated itself lands below the top', async () => {
    const { store, router } = await openOrigin()
    await act(async () => { await store.dispatch(switchSlot(NEW.key)) })
    await waitFor(() => expect(committedPath).toBe('/chat/beta'))
    await act(async () => { await store.dispatch(switchSlot(THIRD.key)) })
    await waitFor(() => expect(committedPath).toBe('/chat/gamma'))
    await traverseTo(store, 'back', NEW.key)
    await traverseTo(store, 'back', ORIGIN.key)
    expect(canGoForward()).toBe(true)

    router.hold()
    await act(async () => {
      void store.dispatch(switchSlot({ key: NEW.key, announceOnMissing: true, gesture: true }))
      router.history.push('/chat')
    })
    await act(async () => { router.release() })

    await waitFor(() => expect(liveSid()).toBe(NEW.key))
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(NEW.key))
    expect(idx()).toBe(1)
    expect(canGoForward()).toBe(false)
  })
})
