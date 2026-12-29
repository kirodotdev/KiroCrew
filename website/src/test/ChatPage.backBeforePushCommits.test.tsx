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
 *
 * The same window opens when the person leaves the chat page: the address already
 * names the next page while the chat page stays mounted until that page's code has
 * loaded. The second half of this file pins that nothing the chat page does in it
 * writes the address back.
 */
import { describe, it, expect, beforeEach, vi, afterEach, onTestFinished } from 'vitest'
import { useLayoutEffect } from 'react'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { Routes, Route, UNSAFE_createBrowserHistory, unstable_HistoryRouter as HistoryRouter, useLocation } from 'react-router-dom'
import { createTestStore } from './helpers'
import { captureMockDefaults } from './mockDefaults'
import { switchSlot } from '../store/chatSlice'
import { sseSlots } from '../store/dashboardSlice'
import { api } from '../api/client'
import { ThemeProvider } from '../hooks/useTheme'
import type { RootState } from '../store'
import type { ChatSlot } from '../types'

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
vi.mock('../pages/chat/ChatSettings', () => ({ loadChatConfig: () => ({ contentWidth: 'compact' }), CONTENT_WIDTH: { compact: { messages: '900px', input: '916px' }, comfortable: { messages: '84%', input: '85%' }, full: { messages: '92%', input: '93%' } } }))
/** One test below is about the phone's sessions drawer; it sets this back itself. */
const viewport = vi.hoisted(() => ({ isMobile: false }))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => viewport.isMobile }))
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
import { landedNewChats } from '../pages/chat/useChatAddress'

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

function renderOnBrowserHistory({ listed = true } = {}) {
  const router = heldBrowserHistory()
  const store = createTestStore({
    dashboard: {
      status: { platform: 'darwin' }, connected: true, slots: listed ? [ORIGIN, NEW, THIRD] : [], slotsLoaded: listed, approvalMode: 'normal',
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
            <Routes>
              <Route path="/chat/:slug?" element={<ChatPage />} />
              <Route path="/members" element={<div data-testid="members-page" />} />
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

const restoreApiDefaults = captureMockDefaults(api)

beforeEach(() => {
  restoreApiDefaults()
  localStorage.clear()
  // Every test starts on the tab's first entry, whose key is always the same.
  landedNewChats.clear()
  committedPath = ''
  window.history.replaceState(null, '', `/chat?sid=${ORIGIN.key}`)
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

describe('leaving the chat page while the next page is still loading', () => {
  /** Go to another page and leave the router's commit pending. */
  async function leaveFor(router: ReturnType<typeof heldBrowserHistory>, to = '/members') {
    router.hold()
    await act(async () => { router.history.push(to) })
  }
  /** Let the next page render, and check the person is on it. */
  async function arriveOnMembers(router: ReturnType<typeof heldBrowserHistory>) {
    expect(window.location.pathname).toBe('/members')
    await act(async () => { router.release() })
    expect(await screen.findByTestId('members-page')).toBeTruthy()
    expect(window.location.pathname).toBe('/members')
  }

  it('stays on the other page when the session list and the open chat land late', async () => {
    window.history.replaceState(null, '', '/chat')
    localStorage.setItem('mc-active-slot', ORIGIN.key)
    const { store, router } = renderOnBrowserHistory({ listed: false })
    await leaveFor(router)
    await act(async () => { store.dispatch(sseSlots([ORIGIN, NEW, THIRD])) })
    await waitFor(() => expect(store.getState().chat.activeSlot).toBeTruthy())
    await arriveOnMembers(router)
  })

  it('stays on the other page when the open chat gets a new title', async () => {
    const { store, router } = await openOrigin()
    await leaveFor(router)
    await act(async () => { store.dispatch(sseSlots([{ ...ORIGIN, title: 'Alpha Two' }, NEW, THIRD])) })
    await arriveOnMembers(router)
  })

  it('stays on the other page when another session becomes the open one', async () => {
    const { store, router } = await openOrigin()
    await leaveFor(router)
    await act(async () => { await store.dispatch(switchSlot(NEW.key)) })
    await arriveOnMembers(router)
  })

  it('stays on the other page when a new=1 session is created late', async () => {
    window.history.replaceState(null, '', '/chat?new=1')
    let created: (row: ChatSlot) => void = () => {}
    vi.mocked(api.createChatSlot).mockReturnValueOnce(new Promise(resolve => { created = resolve }) as never)
    const { store, router } = renderOnBrowserHistory()
    await waitFor(() => expect(api.createChatSlot).toHaveBeenCalled())
    await leaveFor(router)
    await act(async () => { created(THIRD) })
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(THIRD.key))
    await arriveOnMembers(router)
  })

  /** Leave a `?new=1` link while its chat is being created, and let it land. */
  async function leaveWhileCreating() {
    window.history.replaceState(null, '', '/chat?new=1')
    let created: (row: ChatSlot) => void = () => {}
    vi.mocked(api.createChatSlot).mockReturnValueOnce(new Promise(resolve => { created = resolve }) as never)
    const env = renderOnBrowserHistory()
    await waitFor(() => expect(api.createChatSlot).toHaveBeenCalled())
    await leaveFor(env.router)
    await act(async () => { created(THIRD) })
    await waitFor(() => expect(env.store.getState().chat.activeSlot).toBe(THIRD.key))
    return env
  }
  /** The entry names the created chat and no longer asks for a new one. */
  async function expectCreatedOnce() {
    await waitFor(() => expect(liveSid()).toBe(THIRD.key))
    await waitFor(() => expect(committedPath).toBe('/chat/gamma'))
    expect(new URLSearchParams(window.location.search).get('new')).toBeNull()
    expect(api.createChatSlot).toHaveBeenCalledTimes(1)
  }

  it('Back from the other page opens the chat a new=1 link made, not a second one', async () => {
    const { store, router } = await leaveWhileCreating()
    await arriveOnMembers(router)
    // Another chat became the open one meanwhile.
    await act(async () => { await store.dispatch(switchSlot(NEW.key)) })
    await traverse('back')
    await expectCreatedOnce()
    expect(store.getState().chat.activeSlot).toBe(THIRD.key)
  })

  it('Back before the other page rendered spends the new=1 of the address', async () => {
    const { router } = await leaveWhileCreating()
    await traverse('back')
    await act(async () => { router.release() })
    await expectCreatedOnce()
  })

  it('leaves the Forward entry alone while a session switch is being walked', async () => {
    const { store, router } = await openOrigin()
    await act(async () => { await store.dispatch(switchSlot(NEW.key)) })
    await waitFor(() => expect(committedPath).toBe('/chat/beta'))
    await traverseTo(store, 'back', ORIGIN.key)
    await waitFor(() => expect(committedPath).toBe('/chat/alpha'))
    router.hold()
    await traverse('forward')
    await act(async () => { store.dispatch(sseSlots([{ ...ORIGIN, title: 'Alpha Two' }, NEW, THIRD])) })
    expect(liveSid()).toBe(NEW.key)
    await act(async () => { router.release() })
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(NEW.key))
  })

  it('opens a short-name link whose answer came while the person was away', async () => {
    window.history.replaceState(null, '', '/chat?sid=chat-2')
    let answer: (r: unknown) => void = () => {}
    vi.mocked(api.sessionsNamed).mockReturnValueOnce(new Promise(resolve => { answer = resolve }) as never)
    const { store, router } = renderOnBrowserHistory()
    await waitFor(() => expect(api.sessionsNamed).toHaveBeenCalled())
    await leaveFor(router)
    await act(async () => { answer({ sessions: [] }) })
    expect(window.location.pathname).toBe('/members')
    await traverse('back')
    await act(async () => { router.release() })
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(NEW.key))
    await waitFor(() => expect(liveSid()).toBe(NEW.key))
  })

  it('leaves the entry of a link to another chat alone', async () => {
    const { store, router } = await openOrigin()
    await leaveFor(router, `/chat?sid=${NEW.key}`)
    await act(async () => { store.dispatch(sseSlots([{ ...ORIGIN, title: 'Alpha Two' }, NEW, THIRD])) })
    expect(liveSid()).toBe(NEW.key)
    await act(async () => { router.release() })
  })

  it('writes the held address once Back returns before the other page rendered', async () => {
    const { store, router } = await openOrigin()
    await leaveFor(router)
    await act(async () => { store.dispatch(sseSlots([{ ...ORIGIN, title: 'Alpha Two' }, NEW, THIRD])) })
    expect(window.location.pathname).toBe('/members')
    await traverse('back')
    await act(async () => { router.release() })
    await waitFor(() => expect(window.location.pathname).toBe('/chat/alpha-two'))
    expect(liveSid()).toBe(ORIGIN.key)
  })

  it('does not go Back for the phone drawer when a session lands late', async () => {
    viewport.isMobile = true
    onTestFinished(() => { viewport.isMobile = false })
    const { store, router } = await openOrigin()
    await act(async () => { fireEvent.click(screen.getAllByLabelText('Toggle sessions')[0]) })
    const go = vi.spyOn(window.history, 'go')
    await leaveFor(router)
    await act(async () => { await store.dispatch(switchSlot({ key: NEW.key, gesture: true })) })
    expect(go).not.toHaveBeenCalled()
    await arriveOnMembers(router)
  })

  it('settles the phone drawer entry once Back returns before the other page rendered', async () => {
    viewport.isMobile = true
    onTestFinished(() => { viewport.isMobile = false })
    const { store, router } = await openOrigin()
    const toggle = () => fireEvent.click(screen.getAllByLabelText('Toggle sessions')[0])
    // Opened while leaving: the entry is pushed on return.
    const push = vi.spyOn(window.history, 'pushState')
    await leaveFor(router)
    push.mockClear()
    await act(async () => { toggle() })
    expect(push).not.toHaveBeenCalled()
    await traverse('back')
    await act(async () => { router.release() })
    expect(push).toHaveBeenCalledTimes(1)
    // Closed and opened again while leaving: the entry is still there.
    const go = vi.spyOn(window.history, 'go')
    await leaveFor(router)
    push.mockClear()
    await act(async () => { await store.dispatch(switchSlot({ key: THIRD.key, gesture: true })) })
    await act(async () => { toggle() })
    await traverse('back')
    await act(async () => { router.release() })
    expect(push).not.toHaveBeenCalled()
    expect(go).not.toHaveBeenCalled()
    // Closed while leaving: the entry is spent on return.
    await leaveFor(router)
    await act(async () => { await store.dispatch(switchSlot({ key: NEW.key, gesture: true })) })
    expect(go).not.toHaveBeenCalled()
    await traverse('back')
    await act(async () => { router.release() })
    await waitFor(() => expect(go).toHaveBeenCalledTimes(1))
  })
})
