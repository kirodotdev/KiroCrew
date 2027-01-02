/**
 * A closed chat picked from Older Sessions answers the click before the gateway has
 * rebuilt it: the pane is headed with its title over the skeleton every open shows.
 *
 * The chat being left is still the open one to the store, so nothing in the pane, by
 * pointer, key, voice or drop, may act on it meanwhile, and none of its message box shows.
 * It comes back, draft included, when the resume does not take the view. The box shown
 * instead belongs to the session that opens: what is typed there is its draft.
 *
 * Renders the REAL ChatPage, with the child stubs of ChatPage.waitsForPendingOpen.
 */
import { describe, it, expect, beforeEach, vi, afterEach } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { createTestStore } from './helpers'
import { resumeFromHistory, switchSlot } from '../store/chatSlice'
import { i18nT } from '../i18n/t'
import { loadDrafts } from '../utils/chatDrafts'
import { ThemeProvider } from '../hooks/useTheme'
import type { RootState } from '../store'
import type { ChatSlot } from '../types'

type PreloadState = {
  dashboard?: Partial<RootState['dashboard']>
  chat?: Partial<RootState['chat']>
}

vi.mock('react-virtuoso', () => ({ Virtuoso: () => null }))
vi.mock('../components/ChatInput', () => ({ default: ({ value, onChange }: { value: string; onChange: (v: string) => void }) => <textarea data-testid="composer" data-composer-input="" aria-label="composer" value={value} onChange={e => onChange(e.target.value)} /> }))
vi.mock('../components/WelcomeView', () => ({ default: () => null }))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../components/MarkdownRenderer', () => ({ default: () => null }))
vi.mock('../components/TypewriterText', () => ({ default: ({ text }: { text: string }) => <span>{text}</span> }))
vi.mock('../components/OverlayDrawer', () => ({ default: () => null }))
vi.mock('../components/AgentDropdownList', () => ({ default: () => null }))
vi.mock('../components/ModelDropdownList', () => ({ default: () => null }))
vi.mock('../components/InfoTip', () => ({ default: () => null }))
vi.mock('../components/SegmentedControl', () => ({ default: () => null }))
vi.mock('../pages/chat/CollapsibleToolGroup', () => ({ default: () => null }))
vi.mock('../pages/chat/ActivityViewer', () => ({ default: () => null }))
vi.mock('../pages/chat/SessionColorPicker', () => ({ default: () => null }))
vi.mock('../pages/chat', () => ({ ChatFooter: () => null, AssistantMessage: () => null, McpInfoButton: () => null, UserMessage: () => null, CronAckBar: () => null, NotificationItem: () => null, PinnedPrompt: () => null }))
/** Whether the sessions list may put a reference to a session in the message box. */
const list = vi.hoisted(() => ({ canStage: false }))
vi.mock('../pages/ChatSidebar', () => ({ default: ({ canStageSessionRef }: { canStageSessionRef: boolean }) => { list.canStage = canStageSessionRef; return null }, SIDEBAR_MIN: 200, SIDEBAR_MAX: 500 }))
vi.mock('../pages/chat/ChatSettings', () => ({ loadChatConfig: () => ({ contentWidth: 'compact' }), CONTENT_WIDTH: { compact: { messages: '900px', input: '916px' }, comfortable: { messages: '84%', input: '85%' }, full: { messages: '92%', input: '93%' } } }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: null }) }))
vi.mock('../hooks/useFilteredDropdown', () => ({ useFilteredDropdown: () => ({ filtered: [], query: '', setQuery: vi.fn(), selectedIndex: 0, setSelectedIndex: vi.fn(), onKeyDown: vi.fn() }) }))
/** What the composer hands dictation: where its text goes, and what an endpoint does. */
const voice = vi.hoisted(() => ({ host: null as null | { setInput: (text: string) => void; onAutoSubmit: () => void } }))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../chat-core/composer/useComposerVoice', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../chat-core/composer/useComposerVoice')>()
  return {
    ...actual,
    useComposerVoice: (host: Parameters<typeof actual.useComposerVoice>[0]) => {
      voice.host = { setInput: host.setInput, onAutoSubmit: () => host.onAutoSubmit?.() }
      return actual.useComposerVoice(host)
    },
  }
})
vi.mock('../api/client', () => ({
  api: Object.fromEntries(
    ['sessions', 'chatSlotDetail', 'createChatSlot', 'deleteChatSlot', 'resumeChatSlot',
     'deleteSession', 'agentDetail', 'approveChatSlot', 'chatSlotAgent', 'chatSlotModel',
     'chatSlotWorkspace', 'models', 'planFromChat', 'renameSlot',
     'resolveApproval', 'screenshot', 'slackChannels', 'slackLink', 'spawnList',
     'stopChatSlot', 'uploadFiles', 'voiceSynthesize', 'workspaces', 'chatSlots',
     'notifications', 'status', 'generateTitle', 'kirocrewConfig', 'agentResolvedModel',
     'chatSlotsUnrestored', 'sessionsNamed', 'setSlotColor', 'sendChat'].map(k => [k, vi.fn().mockResolvedValue(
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
import ChatPage from '../pages/ChatPage'
import { WORD_REST_MS } from '../pages/chat/page/OpeningSession'
import { api } from '../api/client'

const slot = (key: string, title?: string): ChatSlot => ({
  key, title: title ?? key, messages: 0, running: false, mode: '', created: '', last_ts: '',
})
const OLDEST = 'chat-1-100'
const ORIGIN = 'chat-3-300'
const CLOSED = 'chat-9-900'
const listed = [slot(OLDEST, 'Oldest'), slot('chat-2-200', 'Second'), slot(ORIGIN, 'Origin')]

function renderChatPage(activeSlot: string | null = ORIGIN) {
  const preload: PreloadState = {
    dashboard: {
      status: { platform: 'darwin' }, connected: true, slots: listed, slotsLoaded: true, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    },
    chat: {
      activeSlot, messages: [{ role: 'user', content: 'in the open chat', ts: '1', cls: '' }], slotCursorKey: null, slotRunning: false, slotStopping: false, slotState: 'idle',
      slotStatusDetail: {}, slotHasMore: false, slotOldestIndex: 0, loadingOlder: false,
      lastChunkSeq: undefined, history: [], historyHasMore: false, historyOffset: 0,
      pendingInput: null, slotContextPct: {}, voicePlaying: false, voiceAudio: null,
      subagents: {}, toolLog: [], activityOpen: false, activityTab: 'logs', slotActivity: {}, slotHistory: [],
      slotMessages: {}, slotLoading: false, slotRun: {},
    },
  }
  const store = createTestStore(preload as Partial<RootState>)
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter initialEntries={['/chat']}>
            <Routes>
              <Route path="/chat/:slug?" element={<ChatPage />} />
            </Routes>
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  return store
}

/** A resume of the closed chat, answered when the test says so. */
function deferredResume() {
  let land!: (v: unknown) => void
  let refuse!: (e: unknown) => void
  vi.mocked(api.resumeChatSlot).mockReturnValue(new Promise((resolve, reject) => { land = resolve; refuse = reject }) as never)
  return {
    land: (over: object = {}) => land({ ok: true, key: CLOSED, mode: '', surface: '', messages: [], has_more: false, total: 0, ...over }),
    refuse: () => refuse(new Error('gone')),
  }
}
const pick = { key: `dashboard_${CLOSED}`, title: 'Closed plan' }
const header = (title: string) => screen.queryAllByText(title).length > 0
const opening = () => screen.queryByTestId('session-opening') !== null
/** Whether nothing in the pane can be reached: `inert` holds the pointer, the keys and the taps. */
const paneHeld = () => screen.getByTestId('composer').closest('[inert]') !== null
const composer = () => screen.getByTestId<HTMLTextAreaElement>('composer')
/** Whether the chat's own message box, with what is written in it, is drawn. */
const boxShown = () => composer().closest('.invisible') === null
/** The message box of the session that opens. */
const openingBox = () => screen.getByTestId('session-opening').querySelector('textarea')!
const type = (box: HTMLTextAreaElement, value: string) => fireEvent.change(box, { target: { value } })

/** Pick the closed chat; `land` and `refuse` answer it. */
function pickClosed(store: ReturnType<typeof renderChatPage>) {
  const resume = deferredResume()
  let resumed: Promise<unknown> = Promise.resolve()
  act(() => { resumed = store.dispatch(resumeFromHistory(pick)) })
  return {
    land: (over?: object) => act(async () => { resume.land(over); await resumed }),
    refuse: () => act(async () => { resume.refuse(); await resumed }),
  }
}

beforeEach(() => {
  localStorage.clear()
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({}) }))
  vi.mocked(api.sendChat).mockResolvedValue(new Response(JSON.stringify({ ok: true })) as never)
  vi.mocked(api.resumeChatSlot).mockReset()
  vi.mocked(api.uploadFiles).mockResolvedValue({ paths: ['/tmp/plan.txt'] } as never)
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

describe('a closed chat the user picked', () => {
  it('has its message box in a part that a phone keyboard moves, in the pane and outside the box moved with it', async () => {
    const store = renderChatPage()
    await waitFor(() => expect(header('Origin')).toBe(true))
    const resume = pickClosed(store)
    const part = openingBox().closest('[data-keyboard-cover]')
    expect(part?.closest('[data-keyboard-chat-viewport]')).toBeTruthy()
    // In there it would be moved twice.
    expect(part!.closest('[data-keyboard-slide]')).toBeNull()
    await resume.refuse()
  })

  it('heads the pane from the click, and nothing there acts on the chat being left', async () => {
    const resume = deferredResume()
    const store = renderChatPage()
    await waitFor(() => expect(header('Origin')).toBe(true))
    expect([opening(), paneHeld()]).toEqual([false, false])

    let resumed: Promise<unknown> = Promise.resolve()
    act(() => { resumed = store.dispatch(resumeFromHistory(pick)) })
    expect([header('Closed plan'), header('Origin'), opening(), paneHeld()]).toEqual([true, false, true, true])
    // The chat being left keeps the view in the store until the answer.
    expect(store.getState().chat.activeSlot).toBe(ORIGIN)
    const menus = screen.getAllByRole('button', { hidden: true }).filter(b => b.getAttribute('aria-haspopup'))
    expect(menus.length).toBeGreaterThan(0)
    expect(menus.filter(menu => !menu.closest('[inert]'))).toEqual([])

    await act(async () => { resume.land(); await resumed })
    expect(store.getState().chat.activeSlot).toBe(CLOSED)
    expect([header('Closed plan'), opening(), paneHeld()]).toEqual([true, false, false])
  })

  it('draws the controls it holds faint, and the title as ever', async () => {
    const store = renderChatPage()
    const controls = () => [
      screen.getByLabelText(i18nT('pages.chatPage.session_options')).querySelector('svg')!,
      screen.getByLabelText(i18nT('pages.chatPage.pop_out_session_to_its_own_window')),
      screen.getByLabelText(i18nT('pages.chatPage.open_activity_panel')),
    ]
    const faint = (els: Element[]) => els.map(el => el.closest('.opacity-30') !== null)
    expect(faint(controls())).toEqual([false, false, false])
    const { refuse } = pickClosed(store)
    expect(faint([...controls(), screen.getByText('Closed plan')])).toEqual([true, true, true, false])
    await refuse()
    expect(faint(controls())).toEqual([false, false, false])
  })

  it('shows an empty box of its own instead of the draft of the chat being left', async () => {
    const store = renderChatPage()
    type(composer(), 'half a thought for the open chat')
    expect(boxShown()).toBe(true)

    const { refuse } = pickClosed(store)
    expect([boxShown(), openingBox().value, openingBox().closest('[inert]')]).toEqual([false, '', null])

    await refuse()
    expect([boxShown(), composer().value]).toEqual([true, 'half a thought for the open chat'])
  })

  it('puts what is typed meanwhile in the message box of the session once it opens', async () => {
    const store = renderChatPage()
    type(composer(), 'half a thought for the open chat')
    composer().focus()
    const { land } = pickClosed(store)
    expect(document.activeElement).toBe(openingBox())
    type(openingBox(), 'make the slides readable')
    expect(composer().value).toBe('half a thought for the open chat')

    await land()
    expect([store.getState().chat.activeSlot, composer().value]).toEqual([CLOSED, 'make the slides readable'])
    expect(document.activeElement).toBe(composer())
    expect(loadDrafts()[ORIGIN]).toBe('half a thought for the open chat')
    expect(api.sendChat).not.toHaveBeenCalled()
  })

  it('puts it there also when the session opens under a tab key of its own', async () => {
    const store = renderChatPage()
    const { land } = pickClosed(store)
    type(openingBox(), 'make the slides readable')
    await land({ key: 'cron-11aa22bb', history_key: pick.key })
    expect([store.getState().chat.activeSlot, composer().value]).toEqual(['cron-11aa22bb', 'make the slides readable'])
  })

  it('keeps it for the next pick of that session when the open is refused', async () => {
    const store = renderChatPage()
    type(composer(), 'half a thought for the open chat')
    const { refuse } = pickClosed(store)
    type(openingBox(), 'make the slides readable')

    await refuse()
    expect([composer().value, document.activeElement]).toEqual(['half a thought for the open chat', composer()])
    await pickClosed(store).land()
    expect(composer().value).toBe('make the slides readable')
  })

  it('keeps it once when the page is reloaded before the session opens', async () => {
    const store = renderChatPage()
    type(composer(), 'half a thought for the open chat')
    const { land } = pickClosed(store)
    type(openingBox(), 'make the slides readable')

    act(() => { window.dispatchEvent(new Event('pagehide')) })
    expect(loadDrafts()).toMatchObject({ [ORIGIN]: 'half a thought for the open chat', [CLOSED]: 'make the slides readable' })
    // A page the browser brings back whole goes on from there.
    await land()
    expect(composer().value).toBe('make the slides readable')
  })

  it('keeps it when the page is reloaded while an unfinished word holds the opened session back', async () => {
    const store = renderChatPage()
    const { land } = pickClosed(store)
    fireEvent.compositionStart(openingBox())
    type(openingBox(), 'make the slides readable')
    await land()
    expect(opening()).toBe(true)

    act(() => { window.dispatchEvent(new Event('pagehide')) })
    expect(loadDrafts()[CLOSED]).toBe('make the slides readable')
  })

  it('stays in its box on a page the browser keeps for the way back', () => {
    const store = renderChatPage()
    pickClosed(store)
    type(openingBox(), 'make the slides readable')

    act(() => { window.dispatchEvent(Object.assign(new Event('pagehide'), { persisted: true })) })
    expect(openingBox().value).toBe('make the slides readable')
  })

  it('leaves the caret where the user put it meanwhile', async () => {
    const store = renderChatPage()
    const search = document.body.appendChild(document.createElement('input'))
    try {
      const { refuse } = pickClosed(store)
      act(() => search.focus())
      await refuse()
      expect(document.activeElement).toBe(search)
    } finally { search.remove() }
  })

  it('waits for the word an input method is spelling before it hands the box over', async () => {
    const store = renderChatPage()
    const { land } = pickClosed(store)
    fireEvent.compositionStart(openingBox())
    type(openingBox(), 'ni')
    await land()
    expect([store.getState().chat.activeSlot, header('Closed plan'), opening(), boxShown()]).toEqual([CLOSED, true, true, false])

    type(openingBox(), '你')
    await act(async () => { fireEvent.compositionEnd(openingBox()) })
    expect([opening(), boxShown(), composer().value, document.activeElement]).toEqual([false, true, '你', composer()])
  })

  // A phone keyboard composes every word it types and ends the last one only at the next key.
  it('hands the box over with a word left open in it once no key has come for a moment', async () => {
    vi.useFakeTimers()
    const store = renderChatPage()
    const { land } = pickClosed(store)
    const wait = (ms: number) => act(async () => { vi.advanceTimersByTime(ms) })
    fireEvent.compositionStart(openingBox())
    type(openingBox(), 'fix the test')
    await wait(WORD_REST_MS - 1)
    await land()
    expect([store.getState().chat.activeSlot, opening()]).toEqual([CLOSED, true])

    // Each key starts the moment anew.
    fireEvent.compositionUpdate(openingBox())
    type(openingBox(), 'fix the tests')
    await wait(WORD_REST_MS - 1)
    expect([opening(), boxShown()]).toEqual([true, false])
    await wait(1)
    expect([opening(), boxShown(), composer().value, document.activeElement]).toEqual([false, true, 'fix the tests', composer()])
  })

  it('keeps nobody waiting for a word left open before the session was there', async () => {
    vi.useFakeTimers()
    const store = renderChatPage()
    const { land } = pickClosed(store)
    fireEvent.compositionStart(openingBox())
    type(openingBox(), 'fix the tests')
    act(() => { vi.advanceTimersByTime(WORD_REST_MS) })
    expect(opening()).toBe(true)
    await land()
    expect([opening(), composer().value]).toEqual([false, 'fix the tests'])
  })

  it('hands the box over when it loses the caret with a word left open', async () => {
    const store = renderChatPage()
    const { land } = pickClosed(store)
    fireEvent.compositionStart(openingBox())
    type(openingBox(), 'fix the tests')
    await land()
    expect(opening()).toBe(true)
    await act(async () => { fireEvent.blur(openingBox()) })
    expect([opening(), composer().value]).toEqual([false, 'fix the tests'])
  })

  it('keeps it once when the page is reloaded while that word holds the box', async () => {
    const store = renderChatPage()
    const { land } = pickClosed(store)
    type(openingBox(), 'make the slides readable')
    fireEvent.compositionStart(openingBox())
    await land()
    expect([store.getState().chat.activeSlot, boxShown()]).toEqual([CLOSED, false])

    // The page renders no more once it is on its way out.
    act(() => {
      for (const event of ['beforeunload', 'pagehide', 'pagehide']) window.dispatchEvent(new Event(event))
      expect(loadDrafts()[CLOSED]).toBe('make the slides readable')
    })
  })

  it('attaches nothing to the chat being left', async () => {
    const store = renderChatPage()
    const drop = (on: Element) => fireEvent.drop(on, { dataTransfer: { types: ['Files'], files: [new File(['x'], 'plan.txt')], items: [] } })
    expect(list.canStage).toBe(true)

    const { refuse } = pickClosed(store)
    // Taken from the browser, which would open the file in the tab, and dropped.
    expect(drop(openingBox())).toBe(false)
    expect([vi.mocked(api.uploadFiles).mock.calls.length, list.canStage]).toEqual([0, false])

    await refuse()
    await act(async () => { drop(composer()) })
    expect([vi.mocked(api.uploadFiles).mock.calls.length, list.canStage]).toEqual([1, true])
  })

  it('sends nothing dictation ends on meanwhile', async () => {
    const resume = deferredResume()
    const store = renderChatPage()
    let resumed: Promise<unknown> = Promise.resolve()
    act(() => { resumed = store.dispatch(resumeFromHistory(pick)) })
    act(() => voice.host!.setInput('for the new chat'))
    await act(async () => { voice.host!.onAutoSubmit() })
    expect(api.sendChat).not.toHaveBeenCalled()
    // The same end of speech sends once the chat is open.
    await act(async () => { resume.land(); await resumed })
    act(() => voice.host!.setInput('for the new chat'))
    await act(async () => { voice.host!.onAutoSubmit() })
    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1))
    expect(vi.mocked(api.sendChat).mock.calls[0].slice(0, 2)).toEqual(['for the new chat', CLOSED])
  })

  it('gives the open chat its pane back when the resume is refused', async () => {
    const resume = deferredResume()
    const store = renderChatPage()
    let resumed: Promise<unknown> = Promise.resolve()
    act(() => { resumed = store.dispatch(resumeFromHistory(pick)) })
    expect(opening()).toBe(true)

    await act(async () => { resume.refuse(); await resumed })
    expect([header('Origin'), opening(), paneHeld()]).toEqual([true, false, false])
    expect(store.getState().chat.unresumableResume).toMatchObject({ title: 'Closed plan', reason: 'failed' })
  })

  it('steps aside for the chat the user opens meanwhile', async () => {
    deferredResume()
    const store = renderChatPage()
    act(() => { void store.dispatch(resumeFromHistory(pick)) })
    expect(opening()).toBe(true)
    await act(async () => { await store.dispatch(switchSlot({ key: OLDEST, gesture: true })) })
    expect([header('Oldest'), opening()]).toEqual([true, false])
  })

  it('shows on a pane with no chat open, under a title that stays where it stands', async () => {
    const store = renderChatPage(null)
    const { land } = pickClosed(store)
    // Whatever the page would open by itself waits for the pick, as it does for a new chat.
    expect([header('Closed plan'), opening()]).toEqual([true, true])
    // Both lie over the pane, and the skeleton is opaque: the title is the one on top.
    const layer = (el: HTMLElement) => Number(/(?:^|\s)z-\[(\d+)\]/.exec(el.className)?.[1])
    const row = () => screen.getByText('Closed plan').closest<HTMLElement>('[data-transcript-top-overlay]')!
    expect(layer(row())).toBeGreaterThan(layer(screen.getByTestId('session-opening')))
    // What stands before the title and beside it is what the open session has, held.
    const controls = () => within(row()).getAllByRole('button').map(b => b.getAttribute('aria-label'))
    const held = controls()
    expect(held).toContain(i18nT('pages.chatPage.session_options'))
    expect(row().closest('[inert]')).not.toBeNull()
    await land()
    expect([opening(), row().closest('[inert]'), controls()]).toEqual([false, null, held])
  })

  it.each([
    ['a chat is open', ORIGIN],
    ['none is', null],
  ])('without a title of its own is headed as every untitled session is, while %s', (_which, activeSlot) => {
    deferredResume()
    const store = renderChatPage(activeSlot)
    // What a row of Older Sessions and a notification hand over for it.
    for (const untitled of [{ key: pick.key, title: pick.key }, { key: 'dashboard:chat-8-800', slot: 'chat-8-800', title: '' }]) {
      act(() => { void store.dispatch(resumeFromHistory(untitled)) })
      expect([header('Untitled session'), header(untitled.key), opening()]).toEqual([true, false, true])
    }
  })

  it('keeps its title however long the answer takes, and opens there', async () => {
    vi.useFakeTimers()
    const resume = deferredResume()
    const store = renderChatPage()
    let resumed: Promise<unknown> = Promise.resolve()
    act(() => { resumed = store.dispatch(resumeFromHistory(pick)) })
    act(() => { vi.advanceTimersByTime(60_000) })
    expect([header('Closed plan'), header('Origin'), opening(), paneHeld()]).toEqual([true, false, true, true])
    await act(async () => { resume.land(); await resumed })
    expect([store.getState().chat.activeSlot, header('Closed plan'), opening()]).toEqual([CLOSED, true, false])
  })

  it('gives way to the chat being left when the user picks that one again', async () => {
    const resume = deferredResume()
    const store = renderChatPage()
    let resumed: Promise<unknown> = Promise.resolve()
    act(() => { resumed = store.dispatch(resumeFromHistory(pick)) })
    // A load of that chat the page starts by itself is no pick.
    await act(async () => { await store.dispatch(switchSlot(ORIGIN)) })
    expect(opening()).toBe(true)
    await act(async () => { await store.dispatch(switchSlot({ key: ORIGIN, gesture: true })) })
    expect([header('Origin'), opening(), paneHeld(), boxShown()]).toEqual([true, false, false, true])
    // The late answer lists its session and leaves the pane alone.
    await act(async () => { resume.land(); await resumed })
    expect(store.getState().chat.activeSlot).toBe(ORIGIN)
    expect(store.getState().dashboard.slots.map(s => s.key)).toContain(CLOSED)
  })
})
