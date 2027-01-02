/**
 * Opening another session from the list, on the real page with the real sidebar.
 *
 * The clicked row is marked in the click's own commit, and the page keeps the chat it shows
 * until the clicked one's rows are here (`store/viewHold.ts`). What arrives in between, text
 * above all, must never reach a chat the person did not mean.
 *
 * Everything from a click to the next `await` is one task, so no timer and no answer can come
 * between them: the state asserted there is the one the click left.
 */
import { Profiler, type ComponentProps } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Provider } from 'react-redux'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn(), chatSlotDetail: vi.fn(), sendChat: vi.fn(), steerChat: vi.fn(), stopChatSlot: vi.fn(),
    chatHistory: vi.fn(), models: vi.fn(), agents: vi.fn(), agentDetail: vi.fn(), workspaces: vi.fn(),
    slackChannels: vi.fn(), spawnList: vi.fn(), uploadFiles: vi.fn(), themes: vi.fn(), spawnAdaptive: vi.fn(),
    ackNotification: vi.fn(), chatSlotEnvironment: vi.fn(),
  },
  SEARCH_MIN_CHARS: 2,
}))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
/** What the composer hands dictation: what runs at the end of a spoken sentence. */
const voice = vi.hoisted(() => ({ endOfSpeech: () => {} }))
vi.mock('../chat-core/composer/useComposerVoice', async importOriginal => {
  const actual = await importOriginal<typeof import('../chat-core/composer/useComposerVoice')>()
  return { ...actual, useComposerVoice: (host: Parameters<typeof actual.useComposerVoice>[0]) => { voice.endOfSpeech = () => { host.onAutoSubmit?.() }; return actual.useComposerVoice(host) } }
})
const viewport = vi.hoisted(() => ({ isMobile: false }))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => viewport.isMobile }))
/** The ends of the slides that were started: the phone's list leaves the page at the end of one. */
const slides: (() => void)[] = []
vi.mock('framer-motion', async importOriginal => ({
  ...await importOriginal<typeof import('framer-motion')>(),
  animate: (_value: unknown, _to: unknown, options?: { onComplete?: () => void }) => { if (options?.onComplete) slides.push(options.onComplete); return { stop: () => {} } },
}))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => { const AGENTS = { agents: [], defaultAgent: 'default' }; return { useAgents: () => AGENTS } })
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span> }))
vi.mock('../components/WelcomeView', () => ({ default: () => null }))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../pages/chat/ActivityViewer', () => ({ default: () => null }))
vi.mock('../components/DetailPanel', () => ({ default: () => null }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))
// There is no layout here: a transcript the page hands over counts as on screen.
vi.mock('../hooks/paneVisibility', async importOriginal => ({ ...await importOriginal<object>(), paneVisibleNow: (transcripts?: readonly Element[]) => !!transcripts?.length }))

const sidebar = vi.hoisted(() => ({ commits: 0 }))
vi.mock('../pages/ChatSidebar', async importOriginal => {
  const actual = await importOriginal<typeof import('../pages/ChatSidebar')>()
  const Sidebar = actual.default
  return { ...actual, default: (props: ComponentProps<typeof Sidebar>) => <Profiler id="sidebar" onRender={() => { sidebar.commits += 1 }}><Sidebar {...props} /></Profiler> }
})

import ChatPage from '../pages/ChatPage'
import { api } from '../api/client'
import { dispatchLiveNotification } from '../hooks/notificationEvent'
import { useAckCronNotesInView } from '../hooks/useAckCronNotesInView'
import { ThemeProvider } from '../hooks/useTheme'
import { setActiveSlot, switchSlot } from '../store/chatSlice'
import { setSidebarOrder, sseSlots } from '../store/dashboardSlice'
import { addNotification } from '../store/notificationsSlice'
import { HOLD_LIMIT_MS } from '../store/viewHold'
import { createConnectedTestStore } from './helpers'
// Parts the page loads on its own. The first load is a transform, which can outlast a test.
import '../components/SessionAutomationPopover'
import '../components/chat/PreparingReplyBubbleView'
import '../pages/chat/ThinkingTip'
import '../pages/chat/page/UnrestoredTabsNotice'

const KEYS = ['a', 'b', 'c']
const rowOf = (key: string, role: 'user' | 'assistant' = 'assistant') => ({ role, content: `${key} text`, cls: `msg msg-${role}`, ts: '2026-01-01T00:00:00Z', meta: { mid: `mid-${key}` } })
const pageOf = (key: string) => ({ messages: [rowOf(key)], running: false, has_more: false, total: 1 })

/** The reads of sessions in flight: each is answered by the test. */
let reads: Record<string, (body: unknown) => void> = {}
const answer = (key: string) => act(async () => { reads[key](pageOf(key)) })

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  reads = {}
  vi.mocked(api.chatSlotDetail).mockImplementation(((key: string) => new Promise(resolve => { reads[key] = resolve })) as never)
  vi.mocked(api.chatSlots).mockResolvedValue([] as never)
  vi.mocked(api.chatHistory).mockResolvedValue({ sessions: [] } as never)
  vi.mocked(api.models).mockResolvedValue([] as never)
  vi.mocked(api.slackChannels).mockResolvedValue([] as never)
  vi.mocked(api.agents).mockResolvedValue([] as never)
  vi.mocked(api.agentDetail).mockResolvedValue({} as never)
  vi.mocked(api.workspaces).mockResolvedValue({ workspaces: [] } as never)
  vi.mocked(api.spawnList).mockResolvedValue({ agents: [] } as never)
  vi.mocked(api.uploadFiles).mockResolvedValue({ paths: [] } as never)
  vi.mocked(api.themes).mockResolvedValue({ themes: [] } as never)
  vi.mocked(api.spawnAdaptive).mockResolvedValue({} as never)
  vi.mocked(api.chatSlotEnvironment).mockResolvedValue({ profile: null, profiles: [] } as never)
  for (const send of [api.sendChat, api.steerChat, api.stopChatSlot]) vi.mocked(send).mockReset().mockResolvedValue({ ok: true, json: () => Promise.resolve({ ok: true }) } as never)
})
afterEach(() => { vi.restoreAllMocks() })

/** Each commit of the page: the session it showed, and how often the list had been drawn. */
const commits: { shown: string; list: number }[] = []

/** What the app shell has beside the page: the address, and the bell that reads cron notes. */
function Shell() {
  useAckCronNotesInView()
  return <i data-testid="where">{useLocation().search}</i>
}

/** The page with session `a` open, `b` and `c` beside it in the list and not read yet. */
async function openPage({ running = false }: { running?: boolean } = {}) {
  const store = createConnectedTestStore()
  store.dispatch(sseSlots(KEYS.map(key => ({ key, title: `Session ${key}`, messages: 1, running: running && key === 'a' })) as never))
  store.dispatch(setSidebarOrder(KEYS))
  store.dispatch(setActiveSlot('a'))
  store.dispatch(switchSlot.pending('r0', 'a'))
  store.dispatch(switchSlot.fulfilled({ key: 'a', running, hasMore: false, nextBefore: 0, total: 1, queue: [], stopping: false, messages: [rowOf('a')] } as never, 'r0', 'a'))
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  await act(async () => {
    render(
      <QueryClientProvider client={client}><Provider store={store}><ThemeProvider>
        <MemoryRouter initialEntries={['/chat?sid=a']}>
          <Shell />
          <Routes>
            <Route path="/chat/:slug?" element={<Profiler id="page" onRender={() => { commits.push({ shown: shown(), list: sidebar.commits }) }}><ChatPage /></Profiler>} />
          </Routes>
        </MemoryRouter>
      </ThemeProvider></Provider></QueryClientProvider>,
    )
  })
  // The parts that it loads on its own are in before a test goes on.
  await act(() => vi.dynamicImportSettled())
  await screen.findByLabelText('Message input')
  await waitFor(() => expect(shown()).toBe('a'))
  return store
}

const listRow = (key: string) => document.querySelector(`[data-session-row="${key}"]`) as HTMLElement
/** The sessions the list marks as open. */
const marked = () => KEYS.filter(key => listRow(key).getAttribute('aria-current') === 'true')
/** The sessions whose rows are on the page. */
const shown = () => KEYS.filter(key => [...document.querySelectorAll('[data-chat-scope] [data-display-index]')].some(row => row.textContent?.includes(`${key} text`))).join()
const box = () => screen.getByLabelText('Message input') as HTMLTextAreaElement
const sends = () => [api.sendChat, api.steerChat, api.stopChatSlot].flatMap(send => vi.mocked(send).mock.calls)

/** Press a session's row. Returns what runs when the page has waited long enough for its rows. */
function pick(key: string): () => void {
  const limits: (() => void)[] = []
  const real = globalThis.setTimeout
  const spy = vi.spyOn(globalThis, 'setTimeout').mockImplementation(((run: () => void, ms?: number, ...args: unknown[]) => {
    if (ms !== HOLD_LIMIT_MS) return real(run, ms, ...args)
    limits.push(run)
    return 0
  }) as never)
  for (const press of [fireEvent.pointerDown, fireEvent.mouseDown, fireEvent.pointerUp, fireEvent.mouseUp, fireEvent.click]) press(listRow(key))
  spy.mockRestore()
  return () => { act(() => { limits.forEach(run => { run() }) }) }
}

describe('a click on a session whose rows are not in the tab', () => {
  it('marks the row at once, and changes the page once the rows are here', async () => {
    const store = await openPage()
    fireEvent.change(box(), { target: { value: 'for a' } })
    pick('b')
    expect(marked()).toEqual(['b'])
    expect(store.getState().chat.activeSlot).toBe('b')
    // All of the page is still the chat on screen: its rows, its draft and its address.
    expect(shown()).toBe('a')
    expect(box()).toHaveValue('for a')
    expect(screen.getByTestId('where')).toHaveTextContent('?sid=a')
    await answer('b')
    await waitFor(() => expect(shown()).toBe('b'))
    expect(box()).toHaveValue('')
    await waitFor(() => expect(screen.getByTestId('where')).toHaveTextContent('?sid=b'))
    // The draft stayed with its chat.
    pick('a')
    await waitFor(() => expect(shown()).toBe('a'))
    expect(box()).toHaveValue('for a')
  })

  it('a cron note for the chat being left stays unread: the page no longer draws its row', async () => {
    const store = await openPage()
    const unreadAfter = (ts: string) => {
      const note = { kind: 'cron', title: 'Nightly digest', body: 'done', ts, slot: 'a' }
      act(() => { store.dispatch(addNotification(note)); dispatchLiveNotification(note) })
      return store.getState().notifications.items.filter(item => !item.acked).map(item => item.ts)
    }
    expect(unreadAfter('2026-01-01T00:00:01Z')).toEqual([])
    pick('b')
    expect(shown()).toBe('a')
    expect(unreadAfter('2026-01-01T00:00:02Z')).toEqual(['2026-01-01T00:00:02Z'])
  })

  it('shows the loading state when the rows take longer than the limit', async () => {
    await openPage()
    const limit = pick('b')
    expect(shown()).toBe('a')
    limit()
    expect(shown()).toBe('')
    expect(marked()).toEqual(['b'])
    await answer('b')
    await waitFor(() => expect(shown()).toBe('b'))
  })

  it('a second click takes the place of the first, and a click back stays', async () => {
    const store = await openPage()
    pick('b')
    pick('c')
    expect(marked()).toEqual(['c'])
    expect(shown()).toBe('a')
    await answer('b')
    expect(shown()).toBe('a')
    pick('a')
    expect(marked()).toEqual(['a'])
    await answer('c')
    await answer('a')
    await waitFor(() => expect(store.getState().chat.slotLoading).toBe(false))
    expect(shown()).toBe('a')
    expect(store.getState().chat.activeSlot).toBe('a')
  })
})

describe('a click on a session whose rows are in the tab', () => {
  it('marks the row and shows the session with the click itself', async () => {
    await openPage()
    fireEvent.change(box(), { target: { value: 'for a' } })
    pick('b')
    await answer('b')
    await waitFor(() => expect(shown()).toBe('b'))
    pick('a')
    expect(marked()).toEqual(['a'])
    expect(shown()).toBe('a')
    expect(box()).toHaveValue('for a')
  })
})

describe('input while the page still shows the chat being left', () => {
  it('what is typed goes to the clicked session, and the old draft stays where it was', async () => {
    const store = await openPage()
    fireEvent.change(box(), { target: { value: 'for a' } })
    pick('b')
    await userEvent.keyboard('hi')
    expect(box()).toHaveValue('hi')
    expect(shown()).toBe('')
    await answer('b')
    await waitFor(() => expect(shown()).toBe('b'))
    expect(box()).toHaveValue('hi')
    pick('a')
    await waitFor(() => expect(shown()).toBe('a'))
    expect(box()).toHaveValue('for a')
    expect(store.getState().chat.activeSlot).toBe('a')
  })

  it('Enter sends nothing, and the next one sends the clicked session its own text', async () => {
    await openPage()
    fireEvent.change(box(), { target: { value: 'for a' } })
    act(() => { box().focus() })
    pick('b')
    fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Enter', code: 'Enter' })
    expect(sends()).toEqual([])
    await answer('b')
    await waitFor(() => expect(shown()).toBe('b'))
    expect(sends()).toEqual([])
    await userEvent.type(box(), 'for b{Enter}')
    await waitFor(() => expect(vi.mocked(api.sendChat)).toHaveBeenCalledTimes(1))
    expect(JSON.stringify(vi.mocked(api.sendChat).mock.calls[0])).toContain('for b')
    expect(JSON.stringify(vi.mocked(api.sendChat).mock.calls[0])).not.toContain('for a')
  })

  it('a press on Send or Stop acts on neither session', async () => {
    const store = await openPage({ running: true })
    fireEvent.change(box(), { target: { value: 'for a' } })
    const controls = [...document.querySelectorAll<HTMLElement>('[data-chat-scope] button')].filter(button => /send|stop|steer/i.test(button.getAttribute('aria-label') ?? ''))
    expect(controls.length).toBeGreaterThan(0)
    for (const control of controls) {
      pick('b')
      expect(shown()).toBe('a')
      for (const press of [fireEvent.pointerDown, fireEvent.mouseDown, fireEvent.pointerUp, fireEvent.mouseUp, fireEvent.click]) press(control)
      expect(sends()).toEqual([])
      expect(store.getState().chat.activeSlot).toBe('b')
      act(() => { store.dispatch(switchSlot.pending('back', 'a')); store.dispatch(switchSlot.fulfilled({ key: 'a', running: true, hasMore: false, nextBefore: 0, total: 1, queue: [], stopping: false, messages: [rowOf('a')] } as never, 'back', 'a')) })
      await waitFor(() => expect(shown()).toBe('a'))
    }
  })
})

describe('input that is not typed, while the page still shows the chat being left', () => {
  it('what is pasted goes to the clicked session', async () => {
    await openPage()
    fireEvent.change(box(), { target: { value: 'for a' } })
    act(() => { box().focus() })
    pick('b')
    expect(shown()).toBe('a')
    await userEvent.paste('pasted')
    expect(box()).toHaveValue('pasted')
    await answer('b')
    await waitFor(() => expect(shown()).toBe('b'))
    expect(box()).toHaveValue('pasted')
    pick('a')
    await waitFor(() => expect(shown()).toBe('a'))
    expect(box()).toHaveValue('for a')
  })

  it('a dropped file is attached to the clicked session', async () => {
    vi.mocked(api.uploadFiles).mockResolvedValue({ paths: ['/tmp/plan.txt'] } as never)
    await openPage()
    pick('b')
    expect(shown()).toBe('a')
    await act(async () => { fireEvent.drop(box(), { dataTransfer: { types: ['Files'], files: [new File(['x'], 'plan.txt')], items: [] } }) })
    expect(shown()).toBe('')
    await answer('b')
    await waitFor(() => expect(shown()).toBe('b'))
    expect(await screen.findAllByText(/plan\.txt/)).not.toHaveLength(0)
    pick('a')
    await waitFor(() => expect(shown()).toBe('a'))
    await waitFor(() => expect(screen.queryAllByText(/plan\.txt/)).toHaveLength(0))
  })

  it('the end of a spoken sentence sends nothing, and keeps the old chat its words', async () => {
    await openPage()
    fireEvent.change(box(), { target: { value: 'for a' } })
    pick('b')
    act(() => { voice.endOfSpeech() })
    expect(shown()).toBe('a')
    await answer('b')
    await waitFor(() => expect(shown()).toBe('b'))
    expect(sends()).toEqual([])
    expect(box()).toHaveValue('')
    // The same end of speech sends once the session it would reach is on the page.
    fireEvent.change(box(), { target: { value: 'for b' } })
    await act(async () => { voice.endOfSpeech() })
    await waitFor(() => expect(vi.mocked(api.sendChat)).toHaveBeenCalledTimes(1))
    expect(vi.mocked(api.sendChat).mock.calls[0].slice(0, 2)).toEqual(['for b', 'b'])
    pick('a')
    await waitFor(() => expect(shown()).toBe('a'))
    expect(box()).toHaveValue('for a')
  })
})

describe('on a phone, where the list covers the chat', () => {
  const settle = () => { act(() => { slides.splice(0).forEach(end => { end() }) }) }
  const list = () => screen.queryByTestId('sessions-backdrop')

  beforeEach(() => {
    viewport.isMobile = true
    Object.defineProperty(window, 'innerWidth', { writable: true, configurable: true, value: 390 })
  })
  afterEach(() => {
    viewport.isMobile = false
    Object.defineProperty(window, 'innerWidth', { writable: true, configurable: true, value: 1024 })
  })

  it('a pick closes the list and ends on the clicked session', async () => {
    const store = await openPage()
    fireEvent.click(screen.getAllByLabelText('Toggle sessions')[0])
    settle()
    expect(list()).not.toBeNull()
    pick('b')
    expect(shown()).toBe('a')
    await answer('b')
    await waitFor(() => expect(shown()).toBe('b'))
    settle()
    expect(list()).toBeNull()
    expect(store.getState().chat.activeSlot).toBe('b')
    await waitFor(() => expect(screen.getByTestId('where')).toHaveTextContent('?sid=b'))
  })
})

describe('what one switch costs', () => {
  const open = async (key: string) => {
    pick(key)
    await answer(key)
    await waitFor(() => expect(shown()).toBe(key))
    await waitFor(() => expect(screen.getByTestId('where')).toHaveTextContent(`?sid=${key}`))
  }
  /**
   * A switch goes on for a while by itself: a failed read tries again, the cue on the tab ends.
   * All of that happens here. Then the clock stands still, so that only the next switch is
   * counted, however long this machine takes for it.
   */
  const rest = async () => {
    await act(() => vi.advanceTimersByTimeAsync(5_000))
    vi.setTimerTickMode('manual')
    commits.length = 0
    sidebar.commits = 0
  }
  beforeEach(() => { vi.useFakeTimers({ shouldAdvanceTime: true }) })
  afterEach(() => { vi.useRealTimers() })

  it('draws the page and the list a few times before the rows are on it, not once per step of the read', async () => {
    await openPage()
    await open('b')
    await rest()
    pick('c')
    await answer('c')
    const before = commits.findIndex(commit => commit.shown === 'c')
    // The press, the mark of the row and what the click itself draws; then the rows.
    expect(before).toBeGreaterThan(0)
    expect(before).toBeLessThanOrEqual(4)
    expect(commits[before].list).toBeLessThanOrEqual(5)
  })

  it('waits for nothing when the rows are in the tab: they come with the mark of the row', async () => {
    await openPage()
    await open('b')
    await rest()
    pick('a')
    const before = commits.findIndex(commit => commit.shown === 'a')
    // The press, then the click: one commit carries the mark and the rows.
    expect(before).toBeGreaterThanOrEqual(0)
    expect(before).toBeLessThanOrEqual(1)
    expect(commits[before].list).toBeLessThanOrEqual(2)
  })
})
