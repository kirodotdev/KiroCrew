/**
 * Test: the sidebar PR / issue chip opens the pull request IN THE APP.
 *
 * The chip used to leave for the provider's website in a new tab. It now
 * switches to the session it belongs to and asks the consumer to reveal the link
 * in that session's side panel (`onOpenSource`), so a PR is read without leaving
 * the dashboard.
 *
 * The chip is still a real anchor with a real href, and four cases deliberately
 * fall through to plain link navigation instead — each pinned below:
 *   - no `onOpenSource` (a surface with no side panel: the sessions embed)
 *   - a modifier click (the user explicitly asked for a new tab)
 *   - offline (the panel loads a PR through the LOCAL provider CLI)
 * plus the row-switch it must never trigger by bubbling.
 *
 * Mock setup mirrors ChatSidebar.offline.test.tsx: the chat slice's switchSlot
 * thunk is mocked so we can assert whether a click reached the row handler.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, createEvent, within, act, cleanup } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'

const { switchSlotMock } = vi.hoisted(() => ({
  switchSlotMock: vi.fn(() => ({ type: 'chat/switchSlot/pending', meta: {} })),
}))

// The guide view ChatSidebar reads; null (no guide) unless a test sets one.
const { guideView } = vi.hoisted(() => ({ guideView: { current: null as unknown } }))
vi.mock('../guide/GuideContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../guide/GuideContext')>()
  return { ...actual, useGuide: () => (guideView.current ? { view: guideView.current } as unknown as ReturnType<typeof actual.useGuide> : null) }
})

// The sessions open in a popout window; empty unless a test sets some.
const { poppedOut } = vi.hoisted(() => ({ poppedOut: { current: new Set<string>() } }))
vi.mock('../hooks/useChatPopouts', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../hooks/useChatPopouts')>()
  return { useChatPopouts: () => ({ ...actual.useChatPopouts(), poppedOut: poppedOut.current }) }
})

vi.mock('../store/chatSlice', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../store/chatSlice')>()
  return { ...actual, switchSlot: (...args: unknown[]) => switchSlotMock(...args) }
})

vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: Object.fromEntries([
      ...[
        'sessions', 'chatSlots', 'chatSlotDetail', 'createChatSlot', 'deleteChatSlot',
        'resumeChatSlot', 'deleteSession', 'agentDetail', 'spawnList', 'fetchHistory',
        'renameSlot', 'forkSession', 'crewWorkers',
      ].map(k => [k, vi.fn().mockResolvedValue({})]),
      // Lists, as the real calls return: a mounted async test lets these resolve.
      ...['chatTags', 'chatFolders'].map(k => [k, vi.fn().mockResolvedValue([])]),
    ]),
  }
})

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((q: string) => ({
    matches: false, media: q, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })),
})
globalThis.fetch = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({}) }) as unknown as typeof fetch

import ChatSidebar from '../pages/ChatSidebar'
import { api } from '../api/client'
import type { ChatSlot } from '../types'
import type { RootState } from '../store'
import { expandSessionLinks } from './SessionLinksTestUtils'
import { i18nT } from '../i18n/t'
import { COMPACT_WIDE_ACTION_CLS } from '../pages/chat-sidebar/compactTitleMarks'
import type { GuideStepPlan } from '../guide/guideActions'

const PR_URL = 'https://github.com/kirodotdev/KiroCrew/pull/634'
const ISSUE_URL = 'https://github.com/kirodotdev/KiroCrew/issues/701'
/** The chip on the session that is ALREADY active. */
const ACTIVE_PR_URL = 'https://github.com/kirodotdev/KiroCrew/pull/12'

const slots = [
  {
    key: 's1', title: 'Active', messages: 1, running: false, mode: '', created: '', last_ts: '2026-01-01T00:00:00Z',
    source_links: [{ provider: 'github', number: 12, label: '#12', url: ACTIVE_PR_URL, state: 'open', kind: 'change' }],
    source_links_total: 1,
  },
  {
    key: 's2', title: 'PR session', messages: 1, running: false, mode: '', created: '', last_ts: '2026-01-01T00:00:00Z',
    source_links: [
      { provider: 'github', number: 634, label: '#634', url: PR_URL, state: 'open', ci: 'passed' },
      { provider: 'github', number: 701, label: '#701', url: ISSUE_URL, kind: 'issue' },
    ],
    source_links_total: 2,
  },
] as unknown as ChatSlot[]

function renderSidebar(opts: {
  onOpenSource?: (slot: string, link: { url: string; kind: 'change' | 'issue' }) => boolean
  connected?: boolean
  rows?: ChatSlot[]
  unread?: string[]
  /** Extra chat-slice state, e.g. `workflowRuns` or `automations`. */
  chat?: Record<string, unknown>
} = {}) {
  const rows = opts.rows ?? slots
  const unread = opts.unread ?? []
  const store = createTestStore({
    dashboard: {
      status: { platform: 'darwin' },
      connected: opts.connected ?? true,
      slots: rows,
      approvalMode: 'normal', channelTrusted: false, refreshTrigger: 0, unreadSlots: unread, updateProgress: null,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
      slotsLoaded: true,
    } as unknown as RootState['dashboard'],
    chat: {
      activeSlot: 's1',
      messages: [], slotRunning: false, slotStopping: false, slotState: 'idle',
      slotStatusDetail: {}, slotHasMore: false, slotOldestIndex: 0, loadingOlder: false,
      history: [], historyHasMore: false, historyOffset: 0,
      pendingInput: null, slotContextPct: {}, voicePlaying: false, voiceAudio: null,
      subagents: {}, toolLog: [], activityOpen: false, activityTab: 'tools', slotActivity: {}, slotHistory: [],
      slotMessages: {}, slotLoading: false,
      ...opts.chat,
    } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  qc.setQueryData(['chat-folders'], [])
  render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar
              slots={rows} activeSlot={'s1'} unreadSlots={unread}
              history={[]} historyHasMore={false} defaultAgent={'default'} installedAgents={[]}
              onOpenSource={opts.onOpenSource}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  expandSessionLinks()
}

/** The chip's title now names the panel and the modifier escape hatch. Built
 *  here rather than matched loosely, so the tooltip's promise is asserted too.
 *  `platformShortcut` is deterministic under jsdom: navigator.platform is '',
 *  so the non-mac branch yields 'Ctrl+click'. */
const chipTitle = (url: string) => `Open ${url} in the side panel (Ctrl+click to open it in the browser)`
const chip = (url = PR_URL) => screen.getByTitle(chipTitle(url))
/** Click and report whether the anchor's own navigation was suppressed. */
const clickChip = (el: HTMLElement, init?: MouseEventInit): boolean => {
  const event = createEvent.click(el, init)
  fireEvent(el, event)
  return event.defaultPrevented
}
/** The consumer took the link (the normal case). */
const took = () => vi.fn(() => true)

// Each describe below owns its stored state, so it passes alone and in any order.
// The fixture rows carry fixed old timestamps, so every block turns the stale-session
// collapse off itself; otherwise every row but the active one folds behind the dormant
// expander and its chips never render. Clearing storage before the seed is what
// isolates a block; the clear after each test is a backstop so nothing lingers.

describe('ChatSidebar – PR chip', () => {
  beforeEach(() => {
    switchSlotMock.mockClear()
    localStorage.clear()
    sessionStorage.clear()
    localStorage.setItem('mc-session-stale-collapse-ms', '0')
  })
  afterEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    vi.clearAllMocks()
    guideView.current = null
    poppedOut.current = new Set()
  })

  it('keeps the button a guide step points at on the open row of a narrow title-only card, with the strip reserved', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    const show: GuideStepPlan['target'] = { kind: 'find', key: 'k', query: { label: 'Close session', location: 'sessions.row-close' } }
    const narrowHidden = (slot: string) => ['sessions.row-duplicate', 'sessions.row-close'].map(id =>
      document.querySelector(`[data-slot-key="${slot}"] [data-ui-location="${id}"]`)!.classList.contains(COMPACT_WIDE_ACTION_CLS))
    // The title line's reserve: [unprefixed pr-20, the title's floor kept in every state, narrow hover pr-7, the marks clipped at the line's end].
    const reserve = (slot: string) => {
      const marks = document.querySelector(`[data-slot-key="${slot}"] [data-testid="session-compact-marks"]`)!
      const line = marks.parentElement!.classList
      const floor = line.contains('[&>[data-session-title]]:min-w-[50%]') && ![...line].some(c => c.endsWith('[&>[data-session-title]]:min-w-0'))
      return [line.contains('pr-20'), floor, line.contains('@max-[192px]/sessionrow:group-hover:pr-7'), marks.classList.contains('overflow-x-clip')]
    }
    const narrowForced = (slot: string) => document.querySelector(`[data-slot-key="${slot}"] [data-testid="session-compact-marks"]`)!
      .parentElement!.classList.contains('[@media(hover:hover)]:@max-[192px]/sessionrow:pr-14')
    // A ui.find's two steps: open (the container search) and show (the control).
    for (const step of [
      { target: { kind: 'find-container', key: 'k' }, complete: { kind: 'reach', targets: [show] }, textKey: 'k' },
      { target: show, complete: { kind: 'ack' }, textKey: 'k' },
    ] satisfies GuideStepPlan[]) {
      guideView.current = { ownedHere: true, needsEnter: false, step }
      renderSidebar({ onOpenSource: took() })
      // Under 192px the open row keeps More options and the button the step points at.
      expect(narrowHidden('s1')).toEqual([true, false])
      expect(narrowHidden('s2')).toEqual([true, true])
      // The forced strip is reserved at rest, hover and focus alike: three buttons, two under 192px.
      expect(reserve('s1')).toEqual([true, true, false, true])
      expect(narrowForced('s1')).toBe(true)
      expect(reserve('s2')).toEqual([false, true, true, true])
      expect(narrowForced('s2')).toBe(false)
      cleanup()
    }
    // A step on the row menu keeps More options alone under 192px, and reserves that.
    guideView.current = { ownedHere: true, needsEnter: false, step: { target: { kind: 'location', id: 'sessions.row-menu' }, complete: { kind: 'ack' }, textKey: 'k' } }
    renderSidebar({ onOpenSource: took() })
    expect(narrowHidden('s1')).toEqual([true, true])
    expect(reserve('s1')).toEqual([true, true, false, true])
    expect(document.querySelector('[data-slot-key="s1"] [data-testid="session-compact-marks"]')!.parentElement!.classList
      .contains('[@media(hover:hover)]:@max-[192px]/sessionrow:pr-7')).toBe(true)
    cleanup()
    guideView.current = null
    renderSidebar({ onOpenSource: took() })
    expect(narrowHidden('s1')).toEqual([true, true])
    expect(reserve('s1')).toEqual([false, true, true, true])
    expect(narrowForced('s1')).toBe(false)
  })

  it('shows only the title when title-only session cards are enabled', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    const compactRows = [{ ...slots[1], last_message: 'Latest review update' }] as ChatSlot[]

    renderSidebar({ onOpenSource: took(), rows: compactRows })

    expect(screen.getByText('PR session')).toBeTruthy()
    expect(screen.queryByText('Latest review update')).toBeNull()
    expect(screen.queryByText('#634')).toBeNull()
    expect(screen.queryByTestId('session-row-time')).toBeNull()
    expect(screen.queryByTestId('session-compact-attention')).toBeNull()
  })

  it('follows title-only cards turned on in another tab', () => {
    const compactRows = [{ ...slots[1], last_message: 'Latest review update' }] as ChatSlot[]
    renderSidebar({ onOpenSource: took(), rows: compactRows })
    expect(screen.getByText('Latest review update')).toBeTruthy()

    // Another tab's save reaches this one only as a `storage` event.
    act(() => {
      localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
      window.dispatchEvent(new StorageEvent('storage', { key: 'mc-chat-config' }))
    })

    expect(screen.getByText('PR session')).toBeTruthy()
    expect(screen.queryByText('Latest review update')).toBeNull()
  })

  it('keeps an owed approval visible on a title-only card', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    const compactRows = [{ ...slots[1], pending_approval: true, last_message: 'Latest review update' }] as ChatSlot[]

    renderSidebar({ onOpenSource: took(), rows: compactRows })

    const marker = screen.getByTestId('session-compact-attention')
    expect(marker.getAttribute('data-state')).toBe('pending_approval')
    expect(marker.getAttribute('role')).toBe('img')
    expect(marker.getAttribute('aria-label')).toBe('Needs approval')
    expect(marker.querySelector('svg.lucide-shield-alert')).toBeTruthy()
    expect(marker.closest('[data-testid="session-compact-marks"]')).toBeTruthy()
    expect(screen.queryByText('Needs approval')).toBeNull()
    expect(screen.queryByText('Latest review update')).toBeNull()
    expect(screen.queryByText('#634')).toBeNull()
  })

  it('keeps the App that opened a chat on a title-only card', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    const compactRows = [{ ...slots[1], app: 'local-grant:g1', app_label: 'Notes Helper' }] as ChatSlot[]

    renderSidebar({ onOpenSource: took(), rows: compactRows })

    const mark = screen.getByTestId('session-app-mark')
    expect(mark.closest('[data-testid="session-compact-marks"]')).toBeTruthy()
    expect(mark).toHaveTextContent('Notes Helper')
  })

  it('keeps an unanswered question visible on a title-only card', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    const compactRows = [{ ...slots[1], needs_input: true, last_message: 'Latest review update' }] as ChatSlot[]

    renderSidebar({ onOpenSource: took(), rows: compactRows })

    const marker = screen.getByTestId('session-compact-attention')
    expect(marker.getAttribute('data-state')).toBe('needs_input')
    expect(marker.getAttribute('role')).toBe('img')
    expect(marker.getAttribute('aria-label')).toBe('Needs your answer')
    expect(marker.querySelector('svg.lucide-message-circle-question-mark')).toBeTruthy()
    expect(marker.closest('[data-testid="session-compact-marks"]')).toBeTruthy()
    expect(screen.queryByText('Latest review update')).toBeNull()
  })

  it('keeps an unread result visible on a title-only card', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    const compactRows = [{ ...slots[1], last_message: 'Latest review update' }] as ChatSlot[]

    renderSidebar({ onOpenSource: took(), rows: compactRows, unread: ['s2'] })

    const marker = screen.getByTestId('session-compact-attention')
    expect(marker.getAttribute('data-state')).toBe('unread')
    expect(marker.getAttribute('aria-label')).toBe('Agent finished — your turn')
    expect(marker.closest('[data-testid="session-compact-marks"]')).toBeTruthy()
    expect(screen.queryByText('Latest review update')).toBeNull()
    expect(screen.queryByText('#634')).toBeNull()
  })

  it('keeps the mute marker on a title-only card', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    const compactRows = [{ ...slots[1], muted: true }] as ChatSlot[]

    renderSidebar({ onOpenSource: took(), rows: compactRows })

    const marker = screen.getByTestId('session-row-muted')
    expect(marker.getAttribute('role')).toBe('img')
    expect(marker.getAttribute('aria-label')).toBe('Muted: no chime, toast or badge')
    expect(marker.closest('[data-testid="session-compact-marks"]')).toBeTruthy()
  })

  it.each([
    ['popped-out', {}, 'pages.chatSidebar.popped_out_to_a_separate_window'],
    ['incognito', { memory_mode: 'incognito' }, 'pages.chatSidebar.incognito_no_memory_writes'],
    ['temporary', { memory_mode: 'temporary' }, 'pages.chatSidebar.temporary_no_memory_reads_or_writes'],
    ['released', { process: 'released' }, 'pages.chatSidebar.process_released'],
    ['pinned', { pinned: true }, 'pages.chatSidebar.pinned'],
  ] as const)('keeps the %s marker, with the full card\'s label, on the title line of a title-only card', (state, extra, labelKey) => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    if (state === 'popped-out') poppedOut.current = new Set(['s2'])
    const compactRows = [{ ...slots[1], ...extra }] as ChatSlot[]

    renderSidebar({ onOpenSource: took(), rows: compactRows })

    const marker = screen.getByTestId(`session-row-${state}`)
    expect([marker.getAttribute('role'), marker.getAttribute('aria-label'), marker.getAttribute('title'), !!marker.closest('[data-testid="session-compact-marks"]')])
      .toEqual(['img', i18nT(labelKey), i18nT(labelKey), true])
  })

  it('puts the session-state markers after every other title-line mark, in the full card\'s order', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    poppedOut.current = new Set(['s2'])
    const compactRows = [{ ...slots[1], pending_approval: true, muted: true, memory_mode: 'incognito', process: 'released', pinned: true }] as ChatSlot[]

    renderSidebar({ onOpenSource: took(), rows: compactRows })

    const marks = document.querySelector('[data-slot-key="s2"] [data-testid="session-compact-marks"]')!
    expect([...marks.querySelectorAll('[role="img"]')].map(el => el.getAttribute('data-testid'))).toEqual([
      'session-compact-attention', 'session-row-muted', 'session-row-popped-out', 'session-row-incognito', 'session-row-released', 'session-row-pinned',
    ])
  })

  it('keeps the sign-in advice in an interrupted mark on a title-only card', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    const compactRows = [{ ...slots[1], interrupted: true, interrupted_by_sign_in: true }] as ChatSlot[]

    renderSidebar({ onOpenSource: took(), rows: compactRows })

    const marker = screen.getByTestId('session-compact-attention')
    expect(marker.getAttribute('data-state')).toBe('interrupted')
    expect(marker.getAttribute('aria-label')).toBe('Turn interrupted · Sign in, then Resume')
  })

  it('keeps the runs-elsewhere chip on the title line of a title-only card', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    const compactRows = [{ ...slots[1], executor: 'remote', instance_id: 'build-box' }] as ChatSlot[]

    renderSidebar({ onOpenSource: took(), rows: compactRows })

    const chip = screen.getByTestId('remote-crew-chip')
    expect(chip.textContent).toBe('On build-box')
    expect(chip.closest('[data-testid="session-compact-marks"]')).toBeTruthy()
  })

  it('adds no title marker to full cards', () => {
    const fullRows = [{ ...slots[1], pending_approval: true }] as ChatSlot[]

    renderSidebar({ onOpenSource: took(), rows: fullRows, unread: ['s2'] })

    expect(screen.queryByTestId('session-compact-attention')).toBeNull()
    expect(screen.getByText('Needs approval')).toBeTruthy()
  })

  // A collapsed conductor whose only hidden child owes an approval.
  const conductorRows = [
    { key: 'k-conductor', title: 'Conductor', messages: 1, running: false, mode: '', created: '', last_ts: '2026-01-01T00:00:00Z' },
    { key: 'k-worker', title: 'Worker', messages: 1, running: false, pending_approval: true, mode: '', created: '', last_ts: '2026-01-01T00:00:00Z', parent: { slot: 'k-conductor', key: 'k-conductor' } },
  ] as unknown as ChatSlot[]
  const workflowChat = { workflowRuns: { 'r-1': { run_id: 'r-1', name: 'build', status: 'running', sessionKey: 's2', phase: '' } } }
  const goalLoopChat = {
    automations: {
      s2: {
        kind: 'legacy_goal_loop', id: 'loop-s2', slotKey: 's2', message: '', idleSecs: 60,
        maxCycles: 10, cycleCount: 3, active: true, lastFireAt: 0, stoppedReason: '',
      },
    },
  }

  it.each([
    ['a running workflow', workflowChat],
    ['an active goal loop', goalLoopChat],
  ])('lights the live dot for %s on a title-only card', (_label, chat) => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    renderSidebar({ onOpenSource: took(), rows: [slots[1]], chat })

    const dot = screen.getByTestId('session-live-dot')
    expect(dot.closest('[data-session-title]')).toBeTruthy()
    expect(screen.queryByTestId('session-compact-attention')).toBeNull()
  })

  it.each([
    ['a running workflow', workflowChat],
    ['an active goal loop', goalLoopChat],
  ])('keeps the title bare for %s on a full card', (_label, chat) => {
    renderSidebar({ onOpenSource: took(), rows: [slots[1]], chat })

    expect(screen.queryByTestId('session-live-dot')).toBeNull()
  })

  it('marks a stalled goal loop with a static interrupted marker instead of the live dot on a title-only card', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    const stalledRows = [{ ...slots[1], interrupted: true }] as ChatSlot[]
    renderSidebar({ onOpenSource: took(), rows: stalledRows, chat: goalLoopChat })

    expect(screen.queryByTestId('session-live-dot')).toBeNull()
    const marker = screen.getByTestId('session-compact-attention')
    expect(marker.getAttribute('data-state')).toBe('goal_loop_stalled')
    expect(marker.getAttribute('aria-label')).toBe('Goal loop armed — last turn was interrupted; resume the chat or wait for the next cycle')
    expect(marker.closest('[data-testid="session-compact-marks"]')).toBeTruthy()
  })

  it('labels a waiting goal loop\'s mark with the full card\'s sentence, cycle included, on a title-only card', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    renderSidebar({ onOpenSource: took(), rows: [{ ...slots[1], has_options: true }] as ChatSlot[], chat: goalLoopChat })

    const marker = screen.getByTestId('session-compact-attention')
    const sentence = `${i18nT('pages.chatSidebar.loop_waiting_on_you')} · ${i18nT('pages.chatSidebar.loop_waiting_cycle', { count: 3, total: 10 })}`
    expect(marker.getAttribute('data-state')).toBe('loop_waiting')
    expect(marker.getAttribute('aria-label')).toBe(sentence)
    expect(marker.getAttribute('title')).toBe(sentence)
  })

  it('marks a collapsed conductor whose hidden child needs you on a title-only card', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    localStorage.setItem('mc-sidebar-lane', 'conductor')
    renderSidebar({ onOpenSource: took(), rows: conductorRows })

    expect(screen.queryByText('Worker')).toBeNull()
    const marker = screen.getByTestId('session-compact-attention')
    expect(marker.getAttribute('data-state')).toBe('subtree_needs_you')
    expect(marker.getAttribute('aria-label')).toBe('Needs your answer')
    expect(marker.closest('[data-slot-key]')?.getAttribute('data-slot-key')).toBe('k-conductor')
  })

  it('shows both the live dot and the subtree ask on a running collapsed conductor', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    localStorage.setItem('mc-sidebar-lane', 'conductor')
    const chat = { workflowRuns: { 'r-1': { run_id: 'r-1', name: 'build', status: 'running', sessionKey: 'k-conductor', phase: '' } } }
    renderSidebar({ onOpenSource: took(), rows: conductorRows, chat })

    const row = (id: string) => screen.getByTestId(id).closest('[data-slot-key]')?.getAttribute('data-slot-key')
    expect(row('session-live-dot')).toBe('k-conductor')
    const marker = screen.getByTestId('session-compact-attention')
    expect(marker.getAttribute('data-state')).toBe('subtree_needs_you')
    expect(row('session-compact-attention')).toBe('k-conductor')
  })

  it('leaves the collapsed conductor title bare on a full card', () => {
    localStorage.setItem('mc-sidebar-lane', 'conductor')
    renderSidebar({ onOpenSource: took(), rows: conductorRows })

    expect(screen.queryByTestId('session-compact-attention')).toBeNull()
    expect(screen.getByTestId('conductor-needs-you-k-conductor').textContent).toBe('1')
  })

  // A Conductor mode root whose crew member waits on a tool approval.
  const crewRows = [
    { key: 'k-root', title: 'Crew root', agent: 'kirocrew-conductor', messages: 1, running: false, mode: '', created: '', last_ts: '2026-01-01T00:00:00Z', crew_mode_root: true },
    { key: 'k-member', title: 'Member', messages: 1, running: false, pending_approval: true, mode: '', created: '', last_ts: '2026-01-01T00:00:00Z', created_by: 'k-root', crew_root: 'k-root' },
  ] as unknown as ChatSlot[]

  it('keeps a crew member approval wait and the Conductor mode mark on a title-only card', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    renderSidebar({ onOpenSource: took(), rows: crewRows })

    const root = document.querySelector('[data-slot-key="k-root"]') as HTMLElement
    const marker = within(root).getByTestId('session-compact-attention')
    expect(marker.getAttribute('data-state')).toBe('crew_needs_you')
    expect(marker.getAttribute('aria-label')).toBe('1 needs you')
    expect(marker.closest('[data-testid="session-compact-marks"]')).toBeTruthy()
    const crew = within(root).getByTestId('session-compact-crew')
    expect(crew.getAttribute('aria-label')).toBe('Conductor mode')
    expect(crew.closest('[data-testid="session-compact-marks"]')).toBeTruthy()
    // One bolt only: the full card's title mark gives way to the compact one.
    expect(within(root).queryByTestId('conductor-mode-title-mark')).toBeNull()
  })

  it('keeps a remote crew worker\'s approval on a title-only card', async () => {
    vi.mocked(api.crewWorkers).mockResolvedValueOnce({ workers: [
      { key: 'r1', title: 'Remote', agent: 'kirocrew-worker', status: 'needs_approval', group: 'approval', last_activity: '', ledger_item: '', created_by: 'k-root', remote_crew: 'Peer' },
    ] } as never)
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    renderSidebar({ onOpenSource: took(), rows: [crewRows[0]] })

    const root = document.querySelector('[data-slot-key="k-root"]') as HTMLElement
    const marker = await within(root).findByTestId('session-compact-attention')
    expect(marker.getAttribute('data-state')).toBe('crew_needs_you')
    expect(marker.getAttribute('aria-label')).toBe('1 needs you')
    // A healthy read keeps the card one line: no crew line under the title.
    expect(within(root).queryByTestId('crew-root-summary')).toBeNull()
  })

  it('keeps a crew ledger item waiting on the person on a running root\'s title-only card', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    const root = { ...crewRows[0], running: true, crew_work: { open: 1, person: 1, items: [] } } as ChatSlot
    renderSidebar({ onOpenSource: took(), rows: [root] })

    const row = document.querySelector('[data-slot-key="k-root"]') as HTMLElement
    const marker = within(row).getByTestId('session-compact-attention')
    expect(marker.getAttribute('data-state')).toBe('crew_needs_you')
    expect(marker.getAttribute('aria-label')).toBe('1 needs you')
  })

  it('lights the live dot on a title-only card while a crew member of an idle root works', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    const member = { ...crewRows[1], pending_approval: false, running: true } as ChatSlot
    renderSidebar({ onOpenSource: took(), rows: [crewRows[0], member] })

    const row = document.querySelector('[data-slot-key="k-root"]') as HTMLElement
    expect(within(row).getByTestId('session-live-dot').closest('[data-testid="session-compact-marks"]')).toBeTruthy()
    expect(within(row).queryByTestId('session-compact-attention')).toBeNull()
  })

  it('shows a failed crew read\'s notice and its hand-off at rest on a title-only card, with no stale count', async () => {
    vi.mocked(api.crewWorkers).mockRejectedValue(new Error('boom'))
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    // The member's live approval wait would count "1 needs you" if the failed read were ignored.
    renderSidebar({ onOpenSource: took(), rows: crewRows })

    const root = document.querySelector('[data-slot-key="k-root"]') as HTMLElement
    const line = await within(root).findByTestId('crew-root-summary')
    expect(within(line).getByText('Could not load the crew.')).toBeTruthy()
    expect(within(line).getByRole('button', { name: /Ask the agent/ })).toBeTruthy()
    // The notice is the line under the title, not a mark on the title line.
    expect(line.closest('[data-testid="session-compact-marks"]')).toBeNull()
    expect(root.querySelector('[data-session-title]')!.textContent).toBe('Crew root')
    expect(within(root).queryByTestId('session-compact-crew-error')).toBeNull()
    expect(within(root).queryByText('1 needs you')).toBeNull()
    expect(within(root).queryByLabelText('1 needs you')).toBeNull()
    expect(within(root).queryByTestId('session-live-dot')).toBeNull()
    vi.mocked(api.crewWorkers).mockReset()
    vi.mocked(api.crewWorkers).mockResolvedValue({} as never)
  })

  it('says Needs you before a failed crew read\'s notice on a running title-only root whose crew member waits on an approval', async () => {
    vi.mocked(api.crewWorkers).mockRejectedValue(new Error('boom'))
    try {
      localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
      // Running, so the member's wait wins the row state (`crew_approval`): the full card's line says Needs you before the notice.
      renderSidebar({ onOpenSource: took(), rows: [{ ...crewRows[0], running: true } as ChatSlot, crewRows[1]] })

      const root = document.querySelector('[data-slot-key="k-root"]') as HTMLElement
      const line = await within(root).findByTestId('crew-root-summary')
      const word = within(line).getByTestId('crew-root-state')
      expect(word.getAttribute('data-state')).toBe('needs_you')
      expect(word.textContent).toBe('Needs you')
      const notice = within(line).getByText('Could not load the crew.')
      expect(word.compareDocumentPosition(notice) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
      expect(within(line).getByRole('button', { name: /Ask the agent/ })).toBeTruthy()
    } finally {
      vi.mocked(api.crewWorkers).mockReset()
      vi.mocked(api.crewWorkers).mockResolvedValue({} as never)
    }
  })

  it('lights the live dot on a title-only card while only a remote crew worker works', async () => {
    vi.mocked(api.crewWorkers).mockResolvedValueOnce({ workers: [
      { key: 'r1', title: 'Remote', agent: 'kirocrew-worker', status: 'working', group: 'working', last_activity: '', ledger_item: '', created_by: 'k-root', remote_crew: 'Peer' },
    ] } as never)
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    renderSidebar({ onOpenSource: took(), rows: [crewRows[0]] })

    const root = document.querySelector('[data-slot-key="k-root"]') as HTMLElement
    expect((await within(root).findByTestId('session-live-dot')).closest('[data-testid="session-compact-marks"]')).toBeTruthy()
    expect(within(root).queryByTestId('session-compact-attention')).toBeNull()
  })

  it('keeps the Paused mark of a paused conductor mode crew on a title-only card', async () => {
    vi.mocked(api.crewWorkers).mockResolvedValueOnce({ workers: [], paused: true } as never)
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    renderSidebar({ onOpenSource: took(), rows: crewRows })

    const root = document.querySelector('[data-slot-key="k-root"]') as HTMLElement
    const paused = await within(root).findByTestId('session-compact-crew-paused')
    expect(paused.getAttribute('aria-label')).toBe('Paused')
    expect(paused.closest('[data-testid="session-compact-marks"]')).toBeTruthy()
  })

  it('keeps a running crew on the title line of a title-only card', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ compactSessionCards: true }))
    const rows = [
      { key: 'k-cond', title: 'Conductor', running: false, messages: 5, mode: '', created: '', last_ts: '2026-01-01T00:00:00Z', has_options: true,
        crew_work: { open: 1, person: 0, items: [{ worker: 'k-w', stale_at_ms: 0, looping: true }] } },
      { key: 'k-w', title: 'Worker', running: false, messages: 3, mode: '', created: '', last_ts: '2026-01-01T00:00:00Z', created_by: 'k-cond' },
    ] as unknown as ChatSlot[]
    renderSidebar({ onOpenSource: took(), rows })

    const row = document.querySelector('[data-slot-key="k-cond"]') as HTMLElement
    expect(within(row).queryByTestId('crew-work-running')).toBeNull()
    const marker = within(row).getByTestId('session-compact-attention')
    expect(marker.getAttribute('data-state')).toBe('crew_running')
    expect(marker.getAttribute('aria-label')).toBe('1 running')
  })

  it('adds no crew title marker to a full card', () => {
    renderSidebar({ onOpenSource: took(), rows: crewRows })

    const root = document.querySelector('[data-slot-key="k-root"]') as HTMLElement
    expect(within(root).queryByTestId('session-compact-attention')).toBeNull()
    expect(within(root).queryByTestId('session-compact-crew')).toBeNull()
    expect(within(root).getByTestId('conductor-mode-title-mark')).toBeTruthy()
  })

  it('is still an anchor carrying the provider url', () => {
    // Link semantics are load-bearing for the fall-through cases below, for
    // "Copy link address", and for assistive tech.
    renderSidebar({ onOpenSource: took() })
    const a = chip()
    expect(a.tagName).toBe('A')
    expect(a).toHaveAttribute('href', PR_URL)
    expect(a).toHaveAttribute('target', '_blank')
    expect(a.getAttribute('rel')).toContain('noopener')
    expect(a).toHaveTextContent('#634')
  })

  it('switches to the chip\'s session and reveals the pull request in the panel', () => {
    const onOpenSource = took()
    renderSidebar({ onOpenSource })
    expect(clickChip(chip())).toBe(true) // no navigation to github.com
    expect(switchSlotMock).toHaveBeenCalledWith({ key: 's2', announceOnMissing: true, gesture: true })
    expect(onOpenSource).toHaveBeenCalledWith('s2', { url: PR_URL, kind: 'change' })
  })

  it('reports an issue chip as kind "issue" so the Issues tab is opened', () => {
    const onOpenSource = took()
    renderSidebar({ onOpenSource })
    expect(clickChip(chip(ISSUE_URL))).toBe(true)
    expect(onOpenSource).toHaveBeenCalledWith('s2', { url: ISSUE_URL, kind: 'issue' })
  })

  it('does not re-switch when the chip is on the session already open', () => {
    // Re-dispatching switchSlot for the active slot refetches the transcript and
    // flashes the loading state for nothing.
    const onOpenSource = took()
    renderSidebar({ onOpenSource })
    expect(clickChip(chip(ACTIVE_PR_URL))).toBe(true)
    expect(switchSlotMock).not.toHaveBeenCalled()
    expect(onOpenSource).toHaveBeenCalledWith('s1', { url: ACTIVE_PR_URL, kind: 'change' })
  })

  it('never lets a chip click reach the row underneath', () => {
    renderSidebar({ onOpenSource: took() })
    // Positive control first: the row handler IS reachable in this harness, so
    // the negative assertion below is meaningful and not vacuous.
    const row = chip().closest('.session-row') as HTMLElement
    fireEvent.click(row)
    expect(switchSlotMock).toHaveBeenCalledWith({ key: 's2', announceOnMissing: true, gesture: true })

    // A chip click switches to s2 exactly once — via the chip, not by bubbling
    // (which would fire the row handler on top of it).
    switchSlotMock.mockClear()
    clickChip(chip())
    expect(switchSlotMock).toHaveBeenCalledTimes(1)
  })

  it('releases focus on a pointer click so the row action strip can hide', () => {
    // The action strip reveals on `:focus-visible` inside the row; a chip left
    // focused after a click must not be able to keep it showing.
    renderSidebar({ onOpenSource: took() })
    const a = chip()
    a.focus()
    expect(a).toHaveFocus()
    clickChip(a, { detail: 1 })
    expect(a).not.toHaveFocus()
  })

  it('the row action strip reveals on hover and keyboard focus, not after a click', () => {
    // A click focuses the row's own button; a `focus-within` reveal pinned the
    // strip open once the pointer left. `:focus-visible` keeps it for keyboard.
    renderSidebar()
    const bar = screen.getAllByRole('button', { name: 'More options' })
      .map(b => b.parentElement as HTMLElement)
      .find(p => p.className.includes('right-1.5')) as HTMLElement
    expect(bar.className).toContain('opacity-0')
    expect(bar.className).toContain('group-hover:opacity-100')
    expect(bar.className).toContain('group-focus-visible:opacity-100')
    expect(bar.className).toContain('group-has-[:focus-visible]:opacity-100')
    expect(bar.className).toContain('has-[[data-state=open]]:opacity-100')
    expect(bar.className).not.toContain('focus-within')
    // Top-anchored, so it never covers the status line's links count (#38200).
    expect(bar.className).toContain('top-1.5')
    expect(bar.className).not.toContain('top-1/2')
  })

  it('keeps focus on the chip when it is activated from the keyboard', () => {
    // Enter on a focused anchor dispatches a click with detail 0.
    renderSidebar({ onOpenSource: took() })
    const a = chip()
    a.focus()
    clickChip(a, { detail: 0 })
    expect(a).toHaveFocus()
  })

  it('lets a modifier click through to the provider in a new tab', () => {
    const onOpenSource = took()
    renderSidebar({ onOpenSource })
    for (const modifier of ['metaKey', 'ctrlKey', 'shiftKey', 'altKey'] as const) {
      expect(clickChip(chip(), { [modifier]: true })).toBe(false)
    }
    expect(onOpenSource).not.toHaveBeenCalled()
    expect(switchSlotMock).not.toHaveBeenCalled()
  })

  it('falls back to the provider link on a surface with no side panel', () => {
    // `onOpenSource` omitted — the /embed/sessions list has no panel to reveal into.
    renderSidebar()
    expect(clickChip(chip())).toBe(false)
    expect(switchSlotMock).not.toHaveBeenCalled()
  })

  it('falls back to the provider link while the gateway is offline', () => {
    // The panel loads a PR through the local provider CLI, so with the gateway
    // down the provider's own page is the only thing that can answer.
    const onOpenSource = took()
    renderSidebar({ onOpenSource, connected: false })
    expect(clickChip(chip())).toBe(false)
    expect(onOpenSource).not.toHaveBeenCalled()
    expect(switchSlotMock).not.toHaveBeenCalled()
  })

  it('falls back to the provider link when the panel cannot resolve the url', () => {
    // The panel re-parses the url against ITS OWN host allowlist, which is loaded
    // from dashboard config and is empty until that query resolves — so a
    // self-hosted chip the backend scan accepted can still be unresolvable here.
    // Suppressing navigation on that path would make the click do nothing at all.
    const onOpenSource = vi.fn(() => false)
    renderSidebar({ onOpenSource })
    expect(clickChip(chip())).toBe(false)
    // Asked, declined, and handed back to the anchor — not skipped like the
    // offline/no-panel cases above.
    expect(onOpenSource).toHaveBeenCalledWith('s2', { url: PR_URL, kind: 'change' })
  })
})

/**
 * A terminal pull request can never merge, so its CI rollup is moot and only the
 * lifecycle glyph is meaningful. `closed` is the case that actually hangs: a PR
 * closed before its checks were approved to run keeps a PENDING rollup forever,
 * which the backend faithfully projects as `ci: "running"` — so a chip gated
 * only on `merged` spins its spinner indefinitely on work nobody is waiting for.
 *
 * The `merged` half is asserted here too. Both terminal states plus a live
 * control live in one table.
 */
describe('ChatSidebar – terminal PR chips suppress CI', () => {
  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    localStorage.setItem('mc-session-stale-collapse-ms', '0')
  })
  afterEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    vi.clearAllMocks()
  })

  const url = (n: number) => `https://github.com/kirodotdev/KiroCrew/pull/${n}`

  function stateRows(): ChatSlot[] {
    return [
      { key: 's1', title: 'Other', messages: 1, running: false, mode: '', created: '', last_ts: '2026-01-01T00:00:00Z' },
      {
        key: 's2', title: 'PR states', messages: 1, running: false, mode: '', created: '', last_ts: '2026-01-01T00:00:00Z',
        source_links: [
          // Every chip carries ci: 'running' so the ONLY variable is `state`.
          { provider: 'github', number: 993, label: '#993', url: url(993), state: 'closed', ci: 'running' },
          { provider: 'github', number: 994, label: '#994', url: url(994), state: 'merged', ci: 'running' },
          { provider: 'github', number: 995, label: '#995', url: url(995), state: 'open', ci: 'running' },
          // No `state` at all: the provider status has not been read yet, which
          // is NOT terminal — CI must still render.
          { provider: 'github', number: 996, label: '#996', url: url(996), ci: 'running' },
        ],
        source_links_total: 4,
      },
    ] as unknown as ChatSlot[]
  }

  const spinner = (n: number) =>
    chip(url(n)).querySelector('[aria-label="Checks running"]')

  it.each([
    ['closed', 993],
    ['merged', 994],
  ])('hides the running-checks spinner on a %s chip', (_state, number) => {
    renderSidebar({ rows: stateRows() })
    expect(spinner(number as number)).toBeNull()
  })

  it('still shows the spinner while the PR is live or its state is unknown', () => {
    renderSidebar({ rows: stateRows() })
    // Positive control: proves the fixture really does carry ci: 'running' and
    // the assertions above are not passing because nothing rendered.
    expect(spinner(995)).not.toBeNull()
    expect(spinner(996)).not.toBeNull()
  })

  it('keeps the closed chip\'s own lifecycle label', () => {
    renderSidebar({ rows: stateRows() })
    // The spinner goes away; the terminal signal must not.
    expect(chip(url(993))).toHaveTextContent('Closed')
    expect(chip(url(994)).querySelector('[aria-label="Merged"]')).not.toBeNull()
  })

  it('renders the closed label from the catalog, not the raw wire value', () => {
    // The chip used to print the raw wire value `link.state` ("closed"),
    // untranslated in every locale, cased by a CSS `capitalize`, and invisible
    // to assistive tech under any other language. It now renders the catalog
    // string as real text, so the anchor's accessible name carries the
    // translated label with no extra ARIA. The span deliberately has no
    // `title`: a child title would shadow the anchor's own tooltip (the URL
    // and the modifier escape hatch) for the region the word covers.
    renderSidebar({ rows: stateRows() })
    const chipEl = chip(url(993))
    const label = Array.from(chipEl.querySelectorAll('span'))
      .find(s => s.textContent === 'Closed') as HTMLElement
    expect(label).toBeDefined()
    // The catalog, not a CSS `capitalize` over the wire value, decides casing.
    expect(label.classList.contains('capitalize')).toBe(false)
    expect(label).not.toHaveAttribute('title')
    // The anchor's accessible name (its text content) includes the label.
    expect(chipEl).toHaveAccessibleName(/Closed/)
  })

  it.each(['passed', 'failed'] as const)('hides a %s CI glyph on a closed chip too', (ci) => {
    const rows = [
      { key: 's1', title: 'Other', messages: 1, running: false, mode: '', created: '', last_ts: '2026-01-01T00:00:00Z' },
      {
        key: 's2', title: 'PR states', messages: 1, running: false, mode: '', created: '', last_ts: '2026-01-01T00:00:00Z',
        source_links: [{ provider: 'github', number: 993, label: '#993', url: url(993), state: 'closed', ci }],
        source_links_total: 1,
      },
    ] as unknown as ChatSlot[]
    renderSidebar({ rows })
    const chipEl = chip(url(993))
    expect(chipEl.querySelector('[aria-label="Checks passed"]')).toBeNull()
    expect(chipEl.querySelector('[aria-label="Checks failed"]')).toBeNull()
  })

  /**
   * The pending-CI glyph must be STATIC. An animated spinner on a session card
   * reads as "the agent is working on this session" — users conflated PR check
   * status with session activity. Motion on the card is reserved for session
   * activity; PR-pending is a still amber dot (the provider's own convention).
   */
  it('renders pending CI as a static glyph, not a spinner', () => {
    renderSidebar({ rows: stateRows() })
    const glyph = spinner(995)
    expect(glyph).not.toBeNull()
    expect(glyph!.classList.contains('animate-spin')).toBe(false)
    expect(glyph!.className.baseVal ?? glyph!.className).not.toMatch(/animate/)
  })
})

/**
 * A chip whose branch cannot merge must not read as "ready".
 *
 * The green check answers "did the checks pass", which a conflicted pull request
 * can satisfy while being unmergeable — so a chip gated on the rollup alone reads
 * "ready" on work that needs a rebase. The merge pair the backend already ships
 * (`mergeable` / `mergeStateStatus`, owner-gated like `ci`) is what settles it.
 *
 * These cases pin the PRECEDENCE, which is the whole design: exactly one glyph
 * renders, and a failed rollup outranks a conflict — with both blockers live the
 * worse outcome is the one worth showing.
 */
describe('ChatSidebar – conflicted PR chips', () => {
  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    localStorage.setItem('mc-session-stale-collapse-ms', '0')
  })
  afterEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    vi.clearAllMocks()
  })

  const url = (n: number) => `https://github.com/kirodotdev/KiroCrew/pull/${n}`

  /** One chip carrying exactly the merge/CI combination under test. */
  function chipRows(link: Record<string, unknown>): ChatSlot[] {
    return [
      { key: 's1', title: 'Other', messages: 1, running: false, mode: '', created: '', last_ts: '2026-01-01T00:00:00Z' },
      {
        key: 's2', title: 'PR', messages: 1, running: false, mode: '', created: '', last_ts: '2026-01-01T00:00:00Z',
        source_links: [{ provider: 'github', number: 700, label: '#700', url: url(700), state: 'open', ...link }],
        source_links_total: 1,
      },
    ] as unknown as ChatSlot[]
  }

  const glyph = (label: string) => chip(url(700)).querySelector(`[aria-label="${label}"]`)

  it.each([
    // GitHub settles the two fields independently, so either one alone is a real
    // conflict answer: a poll can land `dirty` while `mergeable` is still unknown.
    ['both merge fields', { mergeable: 'conflicting', mergeStateStatus: 'dirty' }],
    ['mergeable alone', { mergeable: 'conflicting' }],
    ['mergeStateStatus alone', { mergeable: 'unknown', mergeStateStatus: 'dirty' }],
  ])('replaces the passing check with a conflict glyph — %s', (_case, merge) => {
    renderSidebar({ rows: chipRows({ ci: 'passed', ...merge }) })
    expect(glyph('Merge conflicts')).not.toBeNull()
    // The defect itself: a green check on a branch that cannot land.
    expect(glyph('Checks passed')).toBeNull()
  })

  it('shows the failed rollup, not the conflict, when both are live', () => {
    renderSidebar({ rows: chipRows({ ci: 'failed', mergeable: 'conflicting', mergeStateStatus: 'dirty' }) })
    expect(glyph('Checks failed')).not.toBeNull()
    expect(glyph('Merge conflicts')).toBeNull()
  })

  it('keeps a failed chip visibly in flight while other checks still run', () => {
    renderSidebar({ rows: chipRows({ ci: 'failed', ciPending: '1' }) })
    const group = glyph('Checks failed; others still running')
    expect(group).not.toBeNull()
    // The group is icon-only, so its tooltip carries the same words.
    expect(group!.getAttribute('title')).toBe(group!.getAttribute('aria-label'))
    // The failure glyph plus the static pending dot — never a spinner, which
    // on a session card reads as agent activity.
    expect(group!.querySelectorAll('svg')).toHaveLength(2)
    expect(group!.innerHTML).not.toMatch(/animate/)
    expect(glyph('Checks failed')).toBeNull()
  })

  it('drops the in-flight dot once the failed run has finished', () => {
    renderSidebar({ rows: chipRows({ ci: 'failed' }) })
    expect(glyph('Checks failed')).not.toBeNull()
    expect(glyph('Checks failed; others still running')).toBeNull()
  })

  it('outranks a pending rollup', () => {
    // Pending is not a verdict; a settled conflict is.
    renderSidebar({ rows: chipRows({ ci: 'running', mergeable: 'conflicting' }) })
    expect(glyph('Merge conflicts')).not.toBeNull()
    expect(glyph('Checks running')).toBeNull()
  })

  it('renders on a chip with no rollup at all', () => {
    // The backend records the merge pair independently of `ci` (each field lands
    // only once the provider settles it), so a conflict can arrive before any
    // rollup does. That chip carried no status glyph, which is the same thing it
    // showed while genuinely mergeable.
    renderSidebar({ rows: chipRows({ mergeable: 'conflicting', mergeStateStatus: 'dirty' }) })
    expect(glyph('Merge conflicts')).not.toBeNull()
  })

  it.each([
    // Positive control: proves the fixture and selector work, so the negative
    // cases below are not passing because nothing rendered.
    ['a clean branch', { mergeable: 'mergeable', mergeStateStatus: 'clean' }],
    // `blocked` is the normal state of every open PR on a repo with required
    // reviews — flagging it would decorate the whole session list and mean nothing.
    ['a branch blocked on required reviews', { mergeable: 'mergeable', mergeStateStatus: 'blocked' }],
    // A branch merely behind base still merges; only conflicts are flagged here.
    ['a behind-base branch', { mergeable: 'mergeable', mergeStateStatus: 'behind' }],
    // Non-owner clients and payloads predating the merge pair send neither field.
    ['a payload with no merge fields', {}],
  ])('keeps the passing check on %s', (_case, merge) => {
    renderSidebar({ rows: chipRows({ ci: 'passed', ...merge }) })
    expect(glyph('Checks passed')).not.toBeNull()
    expect(glyph('Merge conflicts')).toBeNull()
  })

  it.each(['merged', 'closed'])('suppresses the conflict glyph on a %s chip', (state) => {
    // Terminal states share the CI gate: the providers stop answering the merge
    // pair, so a carried-forward value must not outlive the lifecycle glyph.
    renderSidebar({ rows: chipRows({ state, ci: 'passed', mergeable: 'conflicting', mergeStateStatus: 'dirty' }) })
    expect(glyph('Merge conflicts')).toBeNull()
  })
})

describe('ChatSidebar – chip label and provider mark', () => {
  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    localStorage.setItem('mc-session-stale-collapse-ms', '0')
  })
  afterEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    vi.clearAllMocks()
  })

  /** A payload naming a provider this build does not know.
   *
   *  Cast because `provider` is typed as the three the serializer produces
   *  today — which is the point: the type is an assertion about the server, not
   *  a guarantee about the bytes, and the chip has to stay honest when the two
   *  disagree. */
  const foreignRows = [
    {
      key: 's1', title: 'Foreign review', messages: 1, running: false, mode: '', created: '', last_ts: '2026-01-01T00:00:00Z',
      source_links: [
        { provider: 'acme-review', number: 4821, label: 'CR-4821', url: 'https://review.acme.internal/c/4821', state: 'open', kind: 'change' },
      ],
      source_links_total: 1,
    },
  ] as unknown as ChatSlot[]

  it('renders an unknown provider with a neutral mark, never a vendor logo', () => {
    // The regression this pins: both mark and label used GitLab as their
    // implicit `else`, so a chip from any other review system wore GitLab's
    // tanuki and GitLab's `!` numbering. Misattributing one vendor's work to
    // another is the one thing a wayfinding chip must not do.
    renderSidebar({ rows: foreignRows })
    // No mark of its own, so the tooltip names the provider (here only its id is
    // known) and the chip's own label, never a `#4821` the chip does not show.
    const el = screen.getByTitle(`acme-review CR-4821: ${chipTitle('https://review.acme.internal/c/4821').replace(/^Open/, 'open')}`)
    expect(el.querySelector('[data-provider-mark="gitlab"]')).toBeNull()
    expect(el.querySelector('[data-provider-mark="github"]')).toBeNull()
    expect(el.querySelector('[data-testid="jira-provider-mark"]')).toBeNull()
    expect(el.querySelector('[data-provider-mark="neutral"]')).not.toBeNull()
    expect(el).toHaveTextContent('CR-4821')
    expect(el).not.toHaveTextContent('!4821')
  })

  /** Bitbucket Server ships no logo: the first built-in drawn with the neutral
   *  glyph. Its chip number reads like GitHub's, so nothing but the tooltip can
   *  say which provider it is. */
  const bitbucketUrl = 'https://bitbucket.example.test/projects/PROJ/repos/svc/pull-requests/42'
  const bitbucketRows = [
    {
      key: 's1', title: 'Bitbucket review', messages: 1, running: false, mode: '', created: '', last_ts: '2026-01-01T00:00:00Z',
      source_links: [
        { provider: 'bitbucket_server', number: 42, label: '#42', url: bitbucketUrl, state: 'open', kind: 'change' },
      ],
      source_links_total: 1,
    },
  ] as unknown as ChatSlot[]

  it('names a logo-less provider in the chip tooltip and draws the shared neutral mark', () => {
    renderSidebar({ rows: bitbucketRows })
    const el = screen.getByTitle(`Bitbucket Server PR #42: ${chipTitle(bitbucketUrl).replace(/^Open/, 'open')}`)
    expect(el).toHaveTextContent('#42')
    // The same neutral glyph the Changes panel tab draws for this provider
    // (PullRequestPanel.test.tsx), so the chip and its tab read as one item.
    const mark = el.querySelector('[data-provider-mark="neutral"]')
    expect(mark).not.toBeNull()
    expect(mark!.getAttribute('class')).toContain('lucide-link-2')
    expect(mark!.getAttribute('width')).toBe('10')
  })

  it('leaves the tooltip of a chip that wears its provider logo as it was', () => {
    renderSidebar()
    // `chip()` finds the GitHub chip by the plain tooltip: a provider named by
    // its logo is not named again in words.
    expect(chip().querySelector('[data-provider-mark="github"]')).not.toBeNull()
    expect(chip().getAttribute('title')).not.toMatch(/^GitHub/)
  })

  it('keeps each known provider on its own mark', () => {
    renderSidebar()
    expect(chip().querySelector('[data-provider-mark="github"]')).not.toBeNull()
    expect(chip().querySelector('[data-provider-mark="gitlab"]')).toBeNull()
  })

  /** A payload with no `label` at all: this bundle talking to a gateway that
   *  predates the field. The chip must still name the object rather than
   *  printing `undefined`, which is the failure mode that made `kind` optional
   *  on the wire in the first place. */
  const unlabelledRows = [
    {
      key: 's1', title: 'Older gateway', messages: 1, running: false, mode: '', created: '', last_ts: '2026-01-01T00:00:00Z',
      source_links: [
        { provider: 'jira', number: 123, repo: 'PROJ', url: 'https://acme.atlassian.net/browse/PROJ-123', kind: 'issue' },
      ],
      source_links_total: 1,
    },
  ] as unknown as ChatSlot[]

  it('falls back to #number when the payload carries no label', () => {
    renderSidebar({ rows: unlabelledRows })
    const el = screen.getByTestId('session-issue-chip-123')
    expect(el).toHaveTextContent('#123')
    expect(el.textContent).not.toContain('undefined')
    // The fallback stays generic on purpose: reaching for `repo` here would be
    // a second copy of the naming rule, which is what this change removes.
    expect(el).not.toHaveTextContent('PROJ-123')
  })
})

describe('ChatSidebar – a session with its chips switched off', () => {
  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    localStorage.setItem('mc-session-stale-collapse-ms', '0')
  })
  afterEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    vi.clearAllMocks()
  })

  it('draws no chip for it, even from links still on the row, and keeps the others', () => {
    // The optimistic flip lands before the gateway's frame empties the row's
    // links, so the row itself must hide what it still carries.
    const rows = slots.map(s => (s.key === 's2' ? { ...s, source_links_off: true } : s)) as ChatSlot[]
    renderSidebar({ onOpenSource: took(), rows })
    expect(screen.queryByTitle(chipTitle(PR_URL))).toBeNull()
    expect(screen.queryByTitle(chipTitle(ISSUE_URL))).toBeNull()
    expect(chip(ACTIVE_PR_URL)).toHaveTextContent('#12')
  })
})
