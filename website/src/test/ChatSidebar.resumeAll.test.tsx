/**
 * The sidebar's Resume-all row: absent with nothing interrupted, present with the
 * count, one press -> one POST (a confirmation first above a few sessions), the
 * outcome line, the rows that wait on a run, and the offline hold.
 *
 * Renders the whole ChatSidebar (the row is composed into the search dock's shelf,
 * and the hook reads the slots the sidebar is handed), with the same dnd / motion /
 * api stubs the folder-order test uses.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, fireEvent, waitFor, act, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { namedCeiling } from './namedCeiling'
import { ThemeProvider } from '../hooks/useTheme'

vi.mock('@dnd-kit/core', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@dnd-kit/core')>()
  return {
    ...actual,
    DndContext: (props: { children?: unknown }) => props.children as never,
  }
})
vi.mock('framer-motion', async () => {
  const React = await import('react')
  const FRAMER_PROPS = new Set([
    'layout', 'layoutId', 'layoutScroll', 'initial', 'animate', 'exit',
    'transition', 'variants', 'whileHover', 'whileTap', 'whileInView',
    'drag', 'dragConstraints', 'dragElastic', 'onAnimationComplete',
  ])
  const make = (tag: string) =>
    React.forwardRef((props: Record<string, unknown>, ref: React.Ref<unknown>) => {
      const clean: Record<string, unknown> = {}
      for (const k of Object.keys(props)) {
        if (k === 'children') continue
        if (k === 'layoutId') { clean['data-layout-id'] = props[k]; continue }
        if (FRAMER_PROPS.has(k)) continue
        clean[k] = props[k]
      }
      return React.createElement(tag, { ...clean, ref }, props.children as React.ReactNode)
    })
  // One component per tag, so `motion.div` is the same type on every render. A
  // fresh type per read remounts Modal's dialog on each sidebar commit, and a
  // dialog node a test holds goes stale before its click: the click reaches no
  // handler and the confirmation never settles.
  const byTag = new Map<string, ReturnType<typeof make>>()
  const motion = new Proxy({}, {
    get: (_t, tag: string) => {
      if (!byTag.has(tag)) byTag.set(tag, make(tag))
      return byTag.get(tag)
    },
  })
  return {
    motion,
    AnimatePresence: ({ children }: { children?: React.ReactNode }) => React.createElement(React.Fragment, null, children),
    LayoutGroup: ({ children }: { children?: React.ReactNode }) => React.createElement(React.Fragment, null, children),
  }
})
vi.mock('../components/ProjectPicker', () => ({ default: () => null }))
vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => ({ tagColumnsEnabled: false, confirmCloseSession: false }),
  saveChatConfig: vi.fn(),
}))

const resumeAll = vi.fn()
const continueSlot = vi.fn()
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, name: string) => {
      if (name === 'chatSlotsResumeAll') return resumeAll
      if (name === 'continueSlot') return continueSlot
      if (name === 'kirocrewConfig') return vi.fn().mockResolvedValue({ dashboard: {} })
      return vi.fn().mockResolvedValue([])
    },
  }),
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((q: string) => ({
    matches: false, media: q, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })),
})

import ChatSidebar from '../pages/ChatSidebar'
import { RESUME_ALL_BENIGN_SKIPS, RESUME_ALL_CONFIRM_ABOVE, RESUME_ALL_MAX_RUNNING, RESUME_ALL_NAMES_CLASS, RESUME_ALL_RESULT_MS, RESUME_ONE_BACKSTOP_MS, interruptedIdleSlots, resumeAllProblemText, resumeAllProblems, resumeAllResultText, resumeAllSkipText, resumeAllSkips, resumeOneProblem } from '../pages/chat-sidebar/resumeAll'
import type { ResumeAllBenignSkipCode } from '../pages/chat-sidebar/resumeAll'
import { MORE_BELOW_MASK } from '../components/ModelEffortDropdown'
import { RESUME_ALL_DISMISSED_KEY } from '../lib/resumeAllDismissed'
import { RESUME_ALL_DONE_EVENT } from '../lib/resumeAllEvent'
import { isChatPageSurface } from '../utils/channelOrigin'
import { crewModeView } from '../lib/crewMode'
import countFixture from '../../../test/fixtures/resume_all_candidates.json'
import type { Slot } from '../pages/chat-sidebar/types'
import type { RootState } from '../store'
import type { ChatSlot } from '../types'
import { turnOffCrewModeAsLts } from './crewModeOff'
import en from '../i18n/locales/en.manual.json'

function slot(key: string, extra: Partial<ChatSlot> = {}): ChatSlot {
  return { key, title: key, running: false, messages: 2, created: '2026-10-15T00:00:00Z', last_ts: '2026-10-15T00:00:00Z', ...extra } as ChatSlot
}

/** `firstSocketPending`: the page's first socket is still opening, the state
 *  the sidebar describes as connecting rather than offline. */
function renderSidebar(slots: ChatSlot[], connected = true, firstSocketPending = false) {
  const store = createTestStore({
    dashboard: {
      status: {}, connected, firstSocketPending, slots, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      slotsLoaded: true,
      subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: { activeSlot: null, slotStatusDetail: {}, subagents: {}, slotActivity: {}, workflowRuns: {} } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity, refetchOnMount: false }, mutations: { retry: false } } })
  qc.setQueryData(['chat-folders'], [])
  qc.setQueryData(['kirocrewConfig'], { dashboard: {} })
  const tree = (rows: ChatSlot[]) => (
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar
              slots={rows} activeSlot={null} unreadSlots={[]}
              history={[]} historyHasMore={false} defaultAgent="" installedAgents={[]}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>
  )
  const view = render(tree(slots))
  /** A slots push: the sidebar is handed new rows. */
  const setSlots = (rows: ChatSlot[]) => view.rerender(tree(rows))
  return { ...view, setSlots }
}

beforeEach(() => { localStorage.clear(); resumeAll.mockReset(); continueSlot.mockReset() })
afterEach(() => { vi.useRealTimers(); vi.clearAllMocks() })

// Drains pending promise callbacks and the React updates they schedule (the
// theme provider's boot among them), with no wall-clock wait. A test that
// asserts on the first render calls this first, so no update lands after it.
async function settle(): Promise<void> {
  await act(async () => {
    for (let i = 0; i < 10; i += 1) await Promise.resolve()
  })
}

/** Each line of a names list as it reads without its own Resume: the title,
 *  and the skip reason under it when there is one. */
function nameLines(list: HTMLElement): (string | null)[] {
  return Array.from(list.querySelectorAll('li')).map(li => li.querySelector('[data-resume-all-name]')!.textContent)
}

describe('interruptedIdleSlots', () => {
  it('counts idle interrupted local sessions and nothing else', () => {
    const rows: Slot[] = [
      { key: 'a', running: false, interrupted: true },
      { key: 'busy', running: true, interrupted: true },
      { key: 'children', running: false, interrupted: true, subagents_running: true },
      { key: 'peer', running: false, interrupted: true, peer_id: 'crew-2' },
      { key: 'remote', running: false, interrupted: true, executor: 'remote' },
      { key: 'fine', running: false, interrupted: false },
      { key: 'b', running: false, interrupted: true },
    ]
    expect(interruptedIdleSlots(rows).map(s => s.key)).toEqual(['a', 'b'])
  })
})

describe('resumeAllResultText', () => {
  it('names the full, the partial and the empty outcome', () => {
    expect(resumeAllResultText({ ok: true, total: 2, resumed: ['a', 'b'], skipped: [], failed: [] })).toBe('Resumed 2 sessions')
    expect(resumeAllResultText({ ok: true, total: 3, resumed: ['a'], skipped: [{ slot: 'b', code: 'slot_queue_pending' }], failed: [{ slot: 'c', error: 'RuntimeError' }] }))
      .toBe('Resumed 1 session · 2 not resumed')
    expect(resumeAllResultText({ ok: true, total: 0, resumed: [], skipped: [], failed: [] })).toBe('Nothing to resume')
  })
})

describe('resumeAllSkips', () => {
  it('keeps the benign skips in server order and leaves the owner-action ones to the problems notice', () => {
    expect(resumeAllSkips({
      ok: true, total: 3, resumed: [], failed: [],
      skipped: [{ slot: 'a', code: 'slot_running' }, { slot: 'b', code: 'slot_approval_pending' }, { slot: 'c', code: 'turn_not_failed' }],
    })).toEqual([{ slot: 'a', code: 'slot_running' }, { slot: 'c', code: 'turn_not_failed' }])
  })

  it('gives every benign skip code its own reason', () => {
    const texts = [...RESUME_ALL_BENIGN_SKIPS].map(code => resumeAllSkipText(code as ResumeAllBenignSkipCode))
    expect(texts.every(t => t.startsWith('Not resumed. '))).toBe(true)
    expect(new Set(texts).size).toBe(RESUME_ALL_BENIGN_SKIPS.size)
  })

  it('says only why the run left each session alone', () => {
    // One sentence, the cause, and nothing about what a later press does: the
    // server re-checks each session, so a forecast can be wrong by then.
    const texts = [...RESUME_ALL_BENIGN_SKIPS].map(code => resumeAllSkipText(code as ResumeAllBenignSkipCode))
    expect(texts.filter(t => !/^Not resumed\. [^.]+\.$/.test(t))).toEqual([])
    expect(texts.filter(t => t.slice('Not resumed. '.length).includes('Resume'))).toEqual([])
  })
})

describe('resumeAllProblems', () => {
  it('says a session with nothing to continue from needs a message, not a Resume press', () => {
    const problems = resumeAllProblems({
      ok: true, total: 1, resumed: [], failed: [], skipped: [{ slot: 'a', code: 'slot_empty' }],
    })
    expect(problems).toEqual([{ slot: 'a', reason: 'empty' }])
    expect(resumeAllProblemText(problems, () => 'Audit')).toBe(
      'Audit: It has no message to continue from. Open the session and send a message.',
    )
  })
})

describe('resumeOneProblem', () => {
  it('makes every refusal of one session\'s press a problem, a benign code with the run\'s skip reason', () => {
    for (const code of RESUME_ALL_BENIGN_SKIPS) {
      const problem = resumeOneProblem('a', code)
      expect(problem).toEqual({ slot: 'a', reason: 'skipped', code })
      expect(resumeAllProblemText([problem], () => 'Audit')).toBe(`Audit: ${resumeAllSkipText(code as ResumeAllBenignSkipCode)}`)
    }
    expect(resumeOneProblem('a', 'slot_approval_pending')).toEqual({ slot: 'a', reason: 'approval' })
    expect(resumeOneProblem('a', 'slot_empty')).toEqual({ slot: 'a', reason: 'empty' })
    expect(resumeOneProblem('a', 'session_start_repeat')).toEqual({ slot: 'a', reason: 'start_repeat' })
    expect(resumeOneProblem('a', 'some_new_code')).toEqual({ slot: 'a', reason: 'other' })
    // No code: the request itself failed.
    expect(resumeOneProblem('a', '')).toEqual({ slot: 'a', reason: 'error' })
  })
})

describe('chat sidebar — Resume all interrupted sessions', () => {
  it('draws no row when nothing is interrupted', async () => {
    const { queryByTestId } = renderSidebar([slot('a'), slot('b', { running: true })])
    await settle()
    expect(queryByTestId('resume-all-row')).toBeNull()
  })

  it('shows the count and the action while sessions are interrupted', async () => {
    const { getByTestId } = renderSidebar([
      slot('a', { interrupted: true }),
      slot('b', { interrupted: true }),
      slot('c', { interrupted: true, running: true }),
      slot('d'),
    ])
    await settle()
    expect(getByTestId('resume-all-row').getAttribute('data-resume-all-count')).toBe('2')
    expect(getByTestId('resume-all-text').textContent).toBe('2 interrupted sessions')
    const button = getByTestId('resume-all-button')
    expect(button.textContent).toBe('Resume 2 sessions')
    expect(button).not.toBeDisabled()
  })

  it('names each session a press would resume, before the press (#30846)', async () => {
    const { getByTestId } = renderSidebar([
      slot('a', { interrupted: true, title: 'Fix the login page' }),
      slot('c', { interrupted: true, running: true, title: 'Still running' }),
      slot('b', { interrupted: true, title: '' }),
      slot('d', { title: 'Not interrupted' }),
    ])
    await settle()
    const names = getByTestId('resume-all-names')
    // An untitled session falls back to its key, as the problems notice does.
    expect(nameLines(names)).toEqual(['Fix the login page', 'b'])
    expect(names.querySelector('[data-resume-all-name]')).toHaveAttribute('title', 'Fix the login page')
  })

  it('names the sessions above the confirmation threshold too, each with its own Resume', async () => {
    const many = Array.from({ length: RESUME_ALL_CONFIRM_ABOVE + 1 }, (_, i) => slot(`s${i}`, { interrupted: true }))
    const { getByTestId } = renderSidebar(many)
    await settle()
    const names = getByTestId('resume-all-names')
    expect(names.querySelectorAll('li')).toHaveLength(RESUME_ALL_CONFIRM_ABOVE + 1)
    expect(within(names).getAllByTestId('resume-one-button')).toHaveLength(RESUME_ALL_CONFIRM_ABOVE + 1)
  })

  it('one press is one POST; the row is pending until the run outcome arrives', async () => {
    resumeAll.mockResolvedValue({ ok: true, total: 2, run_id: 'run-1' })
    const { getByTestId } = renderSidebar([slot('a', { interrupted: true }), slot('b', { interrupted: true })])
    await act(async () => { fireEvent.click(getByTestId('resume-all-button')) })
    expect(resumeAll).toHaveBeenCalledTimes(1)
    expect(resumeAll).toHaveBeenCalledWith(true, ['a', 'b'])
    await waitFor(() => expect(getByTestId('resume-all-button')).toBeDisabled())
    expect(getByTestId('resume-all-button').textContent).toBe('Resuming…')
    // Another run's outcome does not end this row's wait.
    act(() => { window.dispatchEvent(new CustomEvent(RESUME_ALL_DONE_EVENT, { detail: { ok: true, run_id: 'other', total: 1, resumed: ['x'], skipped: [], failed: [] } })) })
    expect(getByTestId('resume-all-button').textContent).toBe('Resuming…')
    act(() => {
      window.dispatchEvent(new CustomEvent(RESUME_ALL_DONE_EVENT, { detail: { ok: true, run_id: 'run-1', total: 2, resumed: ['a'], skipped: [{ slot: 'b', code: 'slot_queue_pending' }], failed: [] } }))
    })
    await waitFor(() => expect(getByTestId('resume-all-text').textContent).toBe('Resumed 1 session · 1 not resumed'))
    expect(getByTestId('resume-all-button')).not.toBeDisabled()
  })

  it('nothing to resume on the server answers at once', async () => {
    resumeAll.mockResolvedValue({ ok: true, total: 0, run_id: '' })
    const { getByTestId } = renderSidebar([slot('a', { interrupted: true })])
    await act(async () => { fireEvent.click(getByTestId('resume-all-button')) })
    await waitFor(() => expect(getByTestId('resume-all-text').textContent).toBe('Nothing to resume'))
  })

  it('a press while another run is going says it is already running and follows that run', async () => {
    resumeAll.mockRejectedValue(Object.assign(new Error('a resume-all run is already in progress'), {
      status: 409, body: JSON.stringify({ code: 'resume_all_running', run_id: 'run-7' }),
    }))
    const { getByTestId, queryByTestId } = renderSidebar([slot('a', { interrupted: true })])
    await act(async () => { fireEvent.click(getByTestId('resume-all-button')) })
    await waitFor(() => expect(getByTestId('resume-all-text').textContent).toBe('A resume is already running'))
    expect(getByTestId('resume-all-button')).toBeDisabled()
    expect(queryByTestId('resume-all-error')).toBeNull()
    act(() => {
      window.dispatchEvent(new CustomEvent(RESUME_ALL_DONE_EVENT, { detail: { ok: true, run_id: 'run-7', total: 1, resumed: ['a'], skipped: [], failed: [] } }))
    })
    await waitFor(() => expect(getByTestId('resume-all-text').textContent).toBe('Resumed 1 session'))
  })

  it('a non-owner gets its own message, with the agent hand-off', async () => {
    resumeAll.mockRejectedValue(Object.assign(new Error('owner authorization required'), {
      status: 403, body: JSON.stringify({ error: 'owner authorization required', code: 'owner_only' }),
    }))
    const { getByTestId } = renderSidebar([slot('a', { interrupted: true })])
    await act(async () => { fireEvent.click(getByTestId('resume-all-button')) })
    await waitFor(() => expect(getByTestId('resume-all-error').textContent).toContain('Only the dashboard owner can resume every session'))
    expect(getByTestId('resume-all-error').textContent).not.toContain('owner authorization required')
    // Nothing on the sidebar is unsaved and the agent still runs for a
    // non-owner, so the refusal keeps the hand-off (errors-use-error-notice).
    expect(getByTestId('resume-all-error').textContent).toContain('Ask the agent')
  })

  it('reports a refused request through ErrorNotice and keeps the action', async () => {
    resumeAll.mockRejectedValue(new Error('Internal Server Error'))
    const { getByTestId } = renderSidebar([slot('a', { interrupted: true })])
    await act(async () => { fireEvent.click(getByTestId('resume-all-button')) })
    // The notice says what happened and what to do next, never the server's own text.
    await waitFor(() => expect(getByTestId('resume-all-error').textContent).toContain('Nothing was resumed. Press Resume again in a moment.'))
    expect(getByTestId('resume-all-error').textContent).not.toContain('Internal Server Error')
    expect(getByTestId('resume-all-error').getAttribute('role')).toBe('alert')
    // The notice is a sibling of the polite status row, never nested in it.
    expect(getByTestId('resume-all-row').contains(getByTestId('resume-all-error'))).toBe(false)
    expect(getByTestId('resume-all-text').textContent).toBe('1 interrupted session')
    expect(getByTestId('resume-all-button')).not.toBeDisabled()
  })

  it('asks before resuming more than RESUME_ALL_CONFIRM_ABOVE sessions, and only then', async () => {
    resumeAll.mockResolvedValue({ ok: true, total: 0, run_id: '' })
    const many = Array.from({ length: RESUME_ALL_CONFIRM_ABOVE + 1 }, (_, i) => slot(`s${i}`, { interrupted: true }))
    const { getByTestId, findByRole, queryByRole } = renderSidebar(many)
    await act(async () => { fireEvent.click(getByTestId('resume-all-button')) })
    let dialog = await findByRole('dialog')
    expect(dialog.textContent).toContain('Resume every interrupted session?')
    // What happens and what it costs, in the reader's own terms, with the real bound.
    expect(dialog.textContent).toContain('the same as pressing Resume in it')
    expect(dialog.textContent).toContain(`At most ${RESUME_ALL_MAX_RUNNING} sessions run at a time`)
    expect(resumeAll).not.toHaveBeenCalled()
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' })) })
    expect(resumeAll).not.toHaveBeenCalled()
    await act(async () => { fireEvent.click(getByTestId('resume-all-button')) })
    dialog = await findByRole('dialog')
    await act(async () => {
      fireEvent.click(within(dialog).getByRole('button', { name: `Resume ${RESUME_ALL_CONFIRM_ABOVE + 1} sessions` }))
    })
    await waitFor(() => expect(resumeAll).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(queryByRole('dialog')).toBeNull())
  })

  it('resumes only the sessions it confirmed, even when another is interrupted meanwhile', async () => {
    resumeAll.mockResolvedValue({ ok: true, total: 0, run_id: '' })
    const many = Array.from({ length: RESUME_ALL_CONFIRM_ABOVE + 1 }, (_, i) => slot(`s${i}`, { interrupted: true }))
    const { getByTestId, findByRole, setSlots, queryAllByRole } = renderSidebar(many)
    await act(async () => { fireEvent.click(getByTestId('resume-all-button')) })
    await findByRole('dialog')
    act(() => setSlots([...many, slot('late', { interrupted: true })]))
    const dialog = await findByRole('dialog')
    await act(async () => {
      fireEvent.click(within(dialog).getByRole('button', { name: `Resume ${RESUME_ALL_CONFIRM_ABOVE + 1} sessions` }))
    })
    // Diagnostic assertions that split "0 calls" into named failure modes.
    // If the dialog never settled: namedCeiling names it and appends the DOM dump.
    // If the label changed: getByRole above would have thrown "not found".
    // If two dialogs appear: the count below fails with "Expected 0, received 1".
    await waitFor(
      () => expect(queryAllByRole('dialog')).toHaveLength(0),
      namedCeiling('confirm never settled -- dialog still open', 1000),
    )
    // If the dialog closed but mutate never ran: only the spy assertion fails.
    await waitFor(() => expect(resumeAll).toHaveBeenCalledTimes(1))
    expect(resumeAll).toHaveBeenCalledWith(true, many.map(s => s.key))
  })

  it('presses at once at the threshold, with no confirmation', async () => {
    resumeAll.mockResolvedValue({ ok: true, total: 0, run_id: '' })
    const few = Array.from({ length: RESUME_ALL_CONFIRM_ABOVE }, (_, i) => slot(`s${i}`, { interrupted: true }))
    const { getByTestId, queryByRole } = renderSidebar(few)
    await act(async () => { fireEvent.click(getByTestId('resume-all-button')) })
    expect(resumeAll).toHaveBeenCalledTimes(1)
    expect(queryByRole('dialog')).toBeNull()
  })

  it('while a run is pending its sessions say they are waiting, not Resume, and the label keeps its ink', async () => {
    // The row's own day, so the list draws it among the recent sessions.
    vi.useFakeTimers({ now: Date.parse('2026-10-15T01:00:00Z'), shouldAdvanceTime: true })
    resumeAll.mockResolvedValue({ ok: true, total: 1, run_id: 'run-w' })
    const { getByTestId, getAllByTitle, queryAllByTitle } = renderSidebar([slot('a', { interrupted: true, title: 'Parser' })])
    await settle()
    expect(getAllByTitle('Turn interrupted · Resume')).toHaveLength(1)
    await act(async () => { fireEvent.click(getByTestId('resume-all-button')) })
    await waitFor(() => expect(getAllByTitle('Turn interrupted · Waiting to resume')).toHaveLength(1))
    expect(queryAllByTitle('Turn interrupted · Resume')).toHaveLength(0)
    // A state, not a dimmed action: full opacity in the muted ink.
    const button = getByTestId('resume-all-button')
    expect(button.className).toContain('text-muted')
    expect(button.className).toContain('disabled:opacity-100')
    expect(button.className).not.toContain('text-accent')
    act(() => {
      window.dispatchEvent(new CustomEvent(RESUME_ALL_DONE_EVENT, { detail: { ok: true, run_id: 'run-w', total: 1, resumed: [], skipped: [{ slot: 'a', code: 'turn_not_failed' }], failed: [] } }))
    })
    await waitFor(() => expect(getAllByTitle('Turn interrupted · Resume')).toHaveLength(1))
    vi.useRealTimers()
  })

  it('names each session the run could not resume, and why, through ErrorNotice', async () => {
    resumeAll.mockResolvedValue({ ok: true, total: 4, run_id: 'run-p' })
    const { getByTestId } = renderSidebar([
      slot('a', { interrupted: true }),
      slot('b', { interrupted: true, title: 'Parser refactor' }),
      slot('c', { interrupted: true, title: 'Release notes' }),
      slot('d', { interrupted: true }),
    ])
    await act(async () => { fireEvent.click(getByTestId('resume-all-button')) })
    act(() => {
      window.dispatchEvent(new CustomEvent(RESUME_ALL_DONE_EVENT, { detail: {
        ok: true, run_id: 'run-p', total: 4, resumed: ['a'],
        skipped: [{ slot: 'b', code: 'session_start_repeat' }, { slot: 'd', code: 'turn_not_failed' }],
        failed: [{ slot: 'c', error: 'RuntimeError' }],
      } }))
    })
    const notice = await waitFor(() => getByTestId('resume-all-problems'))
    expect(notice.getAttribute('role')).toBe('alert')
    expect(notice.textContent).toContain('Some sessions were not resumed')
    expect(notice.textContent).toContain('Parser refactor: The agent failed to start twice in a row. Restart the gateway (kirocrew restart), then send your message again.')
    expect(notice.textContent).toContain('Release notes: An error stopped it.')
    // A session that finished on its own needs nothing, so it is not named.
    expect(notice.textContent).not.toContain('d:')
    expect(notice.textContent).toContain('Ask the agent')
    expect(getByTestId('resume-all-row').contains(notice)).toBe(false)
    // The list scrolls in its own bounded box; the hand-off and Dismiss sit
    // outside it, so a long list cannot push them off the panel.
    const list = Array.from(notice.querySelectorAll('span')).find(el => el.textContent?.startsWith('Parser refactor:'))
    expect(list).toBeDefined()
    expect(list!.className).toContain('max-h-24')
    expect(list!.className).toContain('overflow-y-auto')
    const handoff = Array.from(notice.querySelectorAll('button')).find(b => b.textContent?.includes('Ask the agent'))
    expect(handoff).toBeDefined()
    expect(list!.contains(handoff!)).toBe(false)
    expect(list!.contains(notice.querySelector('button[aria-label]'))).toBe(false)
  })

  it('fades the problems list\'s bottom edge only while lines sit below it', async () => {
    resumeAll.mockResolvedValue({ ok: true, total: 3, run_id: 'run-f' })
    const { getByTestId } = renderSidebar([
      slot('a', { interrupted: true, title: 'Parser refactor' }),
      slot('b', { interrupted: true, title: 'Release notes' }),
      slot('c', { interrupted: true, title: 'Upload test' }),
    ])
    await act(async () => { fireEvent.click(getByTestId('resume-all-button')) })
    act(() => {
      window.dispatchEvent(new CustomEvent(RESUME_ALL_DONE_EVENT, { detail: {
        ok: true, run_id: 'run-f', total: 3, resumed: [],
        skipped: [{ slot: 'a', code: 'session_start_repeat' }, { slot: 'b', code: 'slot_approval_pending' }],
        failed: [{ slot: 'c', error: 'RuntimeError' }],
      } }))
    })
    const notice = await waitFor(() => getByTestId('resume-all-problems'))
    const list = Array.from(notice.querySelectorAll('span')).find(el => el.textContent?.startsWith('Parser refactor:'))!
    // Six 16px lines in a 96px box, so the box's edge falls between two lines.
    expect(list.className).toContain('leading-4')
    expect(list.className).toContain('max-h-24')
    // jsdom does no layout: the list fits (0 by 0) until its geometry is stubbed.
    expect(list.className).not.toContain(MORE_BELOW_MASK)
    const scrolledTo = (top: number) => {
      Object.defineProperty(list, 'clientHeight', { configurable: true, get: () => 96 })
      Object.defineProperty(list, 'scrollHeight', { configurable: true, get: () => 160 })
      Object.defineProperty(list, 'scrollTop', { configurable: true, get: () => top })
      act(() => { list.dispatchEvent(new Event('scroll')) })
    }
    scrolledTo(0)
    expect(list.className).toContain(MORE_BELOW_MASK)
    // At the end nothing sits below, so the last line shows at full strength.
    scrolledTo(64)
    expect(list.className).not.toContain(MORE_BELOW_MASK)
  })

  it('a run whose only skips are benign races shows no notice', async () => {
    resumeAll.mockResolvedValue({ ok: true, total: 2, run_id: 'run-b' })
    const { getByTestId, queryByTestId } = renderSidebar([slot('a', { interrupted: true }), slot('b', { interrupted: true })])
    await act(async () => { fireEvent.click(getByTestId('resume-all-button')) })
    act(() => {
      window.dispatchEvent(new CustomEvent(RESUME_ALL_DONE_EVENT, { detail: {
        ok: true, run_id: 'run-b', total: 2, resumed: ['a'], skipped: [{ slot: 'b', code: 'slot_queue_pending' }], failed: [],
      } }))
    })
    await waitFor(() => expect(getByTestId('resume-all-text').textContent).toBe('Resumed 1 session · 1 not resumed'))
    expect(queryByTestId('resume-all-problems')).toBeNull()
  })

  it('names each session a benign skip left alone under the outcome line, with the reason', async () => {
    resumeAll.mockResolvedValue({ ok: true, total: 4, run_id: 'run-s' })
    const { getByTestId, queryByTestId } = renderSidebar([
      slot('a', { interrupted: true, title: 'Parser refactor' }),
      slot('b', { interrupted: true, title: 'Release notes' }),
      slot('c', { interrupted: true, title: 'Upload test' }),
      slot('d', { interrupted: true, title: 'Login page' }),
    ])
    await act(async () => { fireEvent.click(getByTestId('resume-all-button')) })
    act(() => {
      window.dispatchEvent(new CustomEvent(RESUME_ALL_DONE_EVENT, { detail: {
        ok: true, run_id: 'run-s', total: 4, resumed: ['a'],
        skipped: [{ slot: 'b', code: 'slot_queue_pending' }, { slot: 'c', code: 'session_start_repeat' }, { slot: 'gone', code: 'slot_not_found' }],
        failed: [],
      } }))
    })
    await waitFor(() => expect(getByTestId('resume-all-text').textContent).toBe('Resumed 1 session · 3 not resumed'))
    const skipped = getByTestId('resume-all-skipped')
    const lines = Array.from(skipped.querySelectorAll('[data-resume-all-name]')).map(el => Array.from(el.children).map(c => c.textContent))
    // A closed session is no longer in the payload, so its key stands in for its title.
    expect(lines).toEqual([
      ['Release notes', 'Not resumed. It has queued messages waiting.'],
      ['gone', 'Not resumed. It was closed.'],
    ])
    // The owner-action skip is named in the problems notice, not twice.
    expect(skipped.textContent).not.toContain('Upload test')
    expect(getByTestId('resume-all-problems').textContent).toContain('Upload test:')
    // The list sits inside the polite status row, in its own bounded box.
    expect(getByTestId('resume-all-row').contains(skipped)).toBe(true)
    expect(skipped.className).toContain(RESUME_ALL_NAMES_CLASS)
    // The candidates list gives way to the outcome's list while the line shows.
    expect(queryByTestId('resume-all-names')).toBeNull()
  })

  it('keeps a skip\'s reason under a session still interrupted after the outcome line clears', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    resumeAll.mockResolvedValue({ ok: true, total: 2, run_id: 'run-k' })
    const rows = [slot('a', { interrupted: true, title: 'Parser refactor' }), slot('b', { interrupted: true, title: 'Release notes' })]
    const { getByTestId, queryByTestId, setSlots } = renderSidebar(rows)
    await act(async () => { fireEvent.click(getByTestId('resume-all-button')) })
    act(() => {
      window.dispatchEvent(new CustomEvent(RESUME_ALL_DONE_EVENT, { detail: {
        ok: true, run_id: 'run-k', total: 2, resumed: [],
        skipped: [{ slot: 'a', code: 'slot_stopping' }, { slot: 'b', code: 'slot_subagents_running' }],
        failed: [],
      } }))
    })
    await waitFor(() => expect(getByTestId('resume-all-skipped')).toBeTruthy())
    await act(async () => { vi.advanceTimersByTime(RESUME_ALL_RESULT_MS) })
    await waitFor(() => expect(getByTestId('resume-all-text').textContent).toBe('2 interrupted sessions'))
    expect(queryByTestId('resume-all-skipped')).toBeNull()
    const reasons = () => nameLines(getByTestId('resume-all-names'))
    expect(reasons()).toEqual([
      'Parser refactorNot resumed. It was stopping.',
      'Release notesNot resumed. Its sub-agents were still running.',
    ])
    // A push that shows the session running drops its reason, so a later
    // interruption of it is not explained by this run.
    act(() => setSlots([slot('a', { interrupted: true, title: 'Parser refactor' }), slot('b', { interrupted: true, running: true, title: 'Release notes' })]))
    act(() => setSlots(rows))
    await waitFor(() => expect(reasons()).toEqual(['Parser refactorNot resumed. It was stopping.', 'Release notes']))
    // The next press starts clean.
    resumeAll.mockResolvedValue({ ok: true, total: 2, run_id: 'run-k2' })
    await act(async () => { fireEvent.click(getByTestId('resume-all-button')) })
    act(() => {
      window.dispatchEvent(new CustomEvent(RESUME_ALL_DONE_EVENT, { detail: { ok: true, run_id: 'run-k2', total: 2, resumed: [], skipped: [], failed: [{ slot: 'a', error: 'RuntimeError' }, { slot: 'b', error: 'RuntimeError' }] } }))
    })
    await act(async () => { vi.advanceTimersByTime(RESUME_ALL_RESULT_MS) })
    await waitFor(() => expect(reasons()).toEqual(['Parser refactor', 'Release notes']))
    vi.useRealTimers()
  })

  it('drops a queued skip\'s reason once a slots push shows the queue empty', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    resumeAll.mockResolvedValue({ ok: true, total: 1, run_id: 'run-q' })
    const rows = (queue_depth: number) => [slot('b', { interrupted: true, queue_depth, title: 'Release notes' })]
    const { getByTestId, setSlots } = renderSidebar(rows(1))
    await act(async () => { fireEvent.click(getByTestId('resume-all-button')) })
    act(() => {
      window.dispatchEvent(new CustomEvent(RESUME_ALL_DONE_EVENT, { detail: {
        ok: true, run_id: 'run-q', total: 1, resumed: [], skipped: [{ slot: 'b', code: 'slot_queue_pending' }], failed: [],
      } }))
    })
    await waitFor(() => expect(getByTestId('resume-all-skipped')).toBeTruthy())
    await act(async () => { vi.advanceTimersByTime(RESUME_ALL_RESULT_MS) })
    await waitFor(() => expect(getByTestId('resume-all-text').textContent).toBe('1 interrupted session'))
    const reasons = () => nameLines(getByTestId('resume-all-names'))
    const queued = 'Release notesNot resumed. It has queued messages waiting.'
    expect(reasons()).toEqual([queued])
    // A push with a message still queued keeps the reason.
    act(() => setSlots(rows(1)))
    expect(reasons()).toEqual([queued])
    // An emptied queue has nothing waiting, so the reason goes.
    act(() => setSlots(rows(0)))
    await waitFor(() => expect(reasons()).toEqual(['Release notes']))
    vi.useRealTimers()
  })

  it('keeps no closed reason under a session still listed under that key', async () => {
    // A same-name replacement answers `slot_not_found` while its row stays listed.
    vi.useFakeTimers({ shouldAdvanceTime: true })
    resumeAll.mockResolvedValue({ ok: true, total: 1, run_id: 'run-r' })
    const { getByTestId } = renderSidebar([slot('a', { interrupted: true, title: 'Parser refactor' })])
    await act(async () => { fireEvent.click(getByTestId('resume-all-button')) })
    act(() => {
      window.dispatchEvent(new CustomEvent(RESUME_ALL_DONE_EVENT, { detail: {
        ok: true, run_id: 'run-r', total: 1, resumed: [], skipped: [{ slot: 'a', code: 'slot_not_found' }], failed: [],
      } }))
    })
    await waitFor(() => expect(getByTestId('resume-all-skipped').textContent).toContain('Not resumed. It was closed.'))
    await act(async () => { vi.advanceTimersByTime(RESUME_ALL_RESULT_MS) })
    await waitFor(() => expect(getByTestId('resume-all-text').textContent).toBe('1 interrupted session'))
    expect(nameLines(getByTestId('resume-all-names'))).toEqual(['Parser refactor'])
    vi.useRealTimers()
  })

  it('keeps no finished reason under a session still interrupted after the outcome line clears', async () => {
    // A row still interrupted after `turn_not_failed` is one the next press tries.
    vi.useFakeTimers({ shouldAdvanceTime: true })
    resumeAll.mockResolvedValue({ ok: true, total: 1, run_id: 'run-f' })
    const { getByTestId } = renderSidebar([slot('a', { interrupted: true, title: 'Parser refactor' })])
    await act(async () => { fireEvent.click(getByTestId('resume-all-button')) })
    act(() => {
      window.dispatchEvent(new CustomEvent(RESUME_ALL_DONE_EVENT, { detail: {
        ok: true, run_id: 'run-f', total: 1, resumed: [], skipped: [{ slot: 'a', code: 'turn_not_failed' }], failed: [],
      } }))
    })
    await waitFor(() => expect(getByTestId('resume-all-skipped').textContent).toBe('Parser refactorNot resumed. Its last turn had already ended.'))
    await act(async () => { vi.advanceTimersByTime(RESUME_ALL_RESULT_MS) })
    await waitFor(() => expect(getByTestId('resume-all-text').textContent).toBe('1 interrupted session'))
    expect(nameLines(getByTestId('resume-all-names'))).toEqual(['Parser refactor'])
    vi.useRealTimers()
  })

  it('withholds the action while the dashboard is offline', async () => {
    const { getByTestId } = renderSidebar([slot('a', { interrupted: true })], false)
    await settle()
    expect(getByTestId('resume-all-button')).toBeDisabled()
    expect(resumeAll).not.toHaveBeenCalled()
  })

  it('names the offline reason in the action\'s title and accessible name', async () => {
    const rows = [slot('a', { interrupted: true }), slot('b', { interrupted: true })]
    const online = renderSidebar(rows)
    await settle()
    const onlineButton = online.getByTestId('resume-all-button')
    expect(onlineButton.getAttribute('title')).toBe('Resume 2 sessions')
    expect(onlineButton.hasAttribute('aria-label')).toBe(false)
    online.unmount()
    const { getByTestId } = renderSidebar(rows, false)
    await settle()
    const button = getByTestId('resume-all-button')
    expect(button.getAttribute('title')).toBe('Gateway offline — reconnect to resume sessions')
    expect(button.getAttribute('aria-label')).toBe('Resume 2 sessions disabled — gateway offline')
    expect(button.getAttribute('aria-disabled')).toBe('true')
  })
})

/** A refusal as the API client throws it: the status, and the JSON body. */
function refusal(status: number, code: string): Error {
  return Object.assign(new Error(code), { status, body: JSON.stringify({ error: code, code }) })
}

describe('chat sidebar — each listed session\'s own Resume', () => {
  const two = () => [
    slot('a', { interrupted: true, title: 'Parser refactor' }),
    slot('b', { interrupted: true, title: 'Release notes' }),
  ]
  const buttonFor = (names: HTMLElement, title: string) => within(names).getByRole('button', { name: `Resume “${title}”` })

  it('gives each named session a Resume named for it, and none to a lone session', async () => {
    const first = renderSidebar(two())
    await settle()
    const names = first.getByTestId('resume-all-names')
    const buttons = within(names).getAllByTestId('resume-one-button')
    expect(buttons.map(b => b.textContent)).toEqual(['Resume', 'Resume'])
    expect(buttons.map(b => b.getAttribute('aria-label'))).toEqual(['Resume “Parser refactor”', 'Resume “Release notes”'])
    expect(buttons[0]).toHaveAttribute('title', 'Resume “Parser refactor”')
    expect(buttons[0]).not.toBeDisabled()
    first.unmount()
    // One session: the button under the list already resumes exactly that one.
    const lone = renderSidebar([slot('a', { interrupted: true, title: 'Parser refactor' })])
    await settle()
    expect(lone.queryByTestId('resume-one-button')).toBeNull()
  })

  it('posts continue for that session alone, and waits until its turn runs', async () => {
    continueSlot.mockResolvedValue({ ok: true })
    const { getByTestId, setSlots } = renderSidebar(two())
    await settle()
    const names = getByTestId('resume-all-names')
    // A second click before the turn starts posts nothing more.
    await act(async () => {
      fireEvent.click(buttonFor(names, 'Parser refactor'))
      fireEvent.click(buttonFor(names, 'Parser refactor'))
    })
    expect(continueSlot).toHaveBeenCalledTimes(1)
    expect(continueSlot).toHaveBeenCalledWith('a')
    expect(resumeAll).not.toHaveBeenCalled()
    const busy = buttonFor(names, 'Parser refactor')
    expect(busy.textContent).toBe('Resuming…')
    expect(busy).toBeDisabled()
    expect(busy.className).toContain('disabled:opacity-100')
    // The other session keeps its own Resume; the bulk press waits.
    expect(buttonFor(names, 'Release notes')).not.toBeDisabled()
    expect(getByTestId('resume-all-button')).toBeDisabled()
    // The slots push showing the turn running takes it off the list.
    act(() => setSlots([slot('a', { interrupted: true, running: true, title: 'Parser refactor' }), slot('b', { interrupted: true, title: 'Release notes' })]))
    await waitFor(() => expect(getByTestId('resume-all-text').textContent).toBe('1 interrupted session'))
    expect(nameLines(getByTestId('resume-all-names'))).toEqual(['Release notes'])
    expect(getByTestId('resume-all-button')).not.toBeDisabled()
  })

  it('keeps the last waiting session\'s Resuming… after the other session starts', async () => {
    continueSlot.mockResolvedValue({ ok: true })
    const { getByTestId, queryByTestId, setSlots } = renderSidebar(two())
    await settle()
    await act(async () => { fireEvent.click(buttonFor(getByTestId('resume-all-names'), 'Parser refactor')) })
    await act(async () => { fireEvent.click(buttonFor(getByTestId('resume-all-names'), 'Release notes')) })
    // The first turn runs; the second press is still waiting on its own.
    act(() => setSlots([slot('a', { interrupted: true, running: true, title: 'Parser refactor' }), slot('b', { interrupted: true, title: 'Release notes' })]))
    await waitFor(() => expect(getByTestId('resume-all-text').textContent).toBe('1 interrupted session'))
    const busy = buttonFor(getByTestId('resume-all-names'), 'Release notes')
    expect(busy.textContent).toBe('Resuming…')
    expect(busy).toBeDisabled()
    expect(getByTestId('resume-all-button')).toBeDisabled()
    // Its own turn running takes the row away.
    act(() => setSlots([slot('a', { interrupted: true, running: true, title: 'Parser refactor' }), slot('b', { interrupted: true, running: true, title: 'Release notes' })]))
    await waitFor(() => expect(queryByTestId('resume-all-row')).toBeNull())
  })

  it('takes the lone session\'s link away once its waiting press is refused', async () => {
    let refuseB: (e: Error) => void = () => {}
    continueSlot.mockResolvedValueOnce({ ok: true })
    continueSlot.mockImplementationOnce(() => new Promise((_r, reject) => { refuseB = reject }))
    const { getByTestId, queryByTestId, setSlots } = renderSidebar(two())
    await settle()
    await act(async () => { fireEvent.click(buttonFor(getByTestId('resume-all-names'), 'Parser refactor')) })
    await act(async () => { fireEvent.click(buttonFor(getByTestId('resume-all-names'), 'Release notes')) })
    act(() => setSlots([slot('a', { interrupted: true, running: true, title: 'Parser refactor' }), slot('b', { interrupted: true, title: 'Release notes' })]))
    await waitFor(() => expect(getByTestId('resume-all-text').textContent).toBe('1 interrupted session'))
    await act(async () => { refuseB(refusal(409, 'slot_approval_pending')) })
    await waitFor(() => expect(getByTestId('resume-all-problems').textContent).toContain('Release notes: It is waiting for an approval.'))
    expect(queryByTestId('resume-one-button')).toBeNull()
    expect(getByTestId('resume-all-button')).not.toBeDisabled()
  })

  it('reports a refusal with a benign code in the problems notice, not under the name', async () => {
    continueSlot.mockRejectedValue(refusal(409, 'slot_stopping'))
    const { getByTestId, queryByTestId } = renderSidebar(two())
    await settle()
    await act(async () => { fireEvent.click(buttonFor(getByTestId('resume-all-names'), 'Release notes')) })
    const notice = await waitFor(() => getByTestId('resume-all-problems'))
    expect(notice).toHaveAttribute('role', 'alert')
    expect(notice.textContent).toContain('Release notes: Not resumed. It was stopping.')
    expect(nameLines(getByTestId('resume-all-names'))).toEqual(['Parser refactor', 'Release notes'])
    expect(buttonFor(getByTestId('resume-all-names'), 'Release notes').textContent).toBe('Resume')
    expect(getByTestId('resume-all-button')).not.toBeDisabled()
    // Pressing it again takes its line out of the notice while the new press is out.
    continueSlot.mockResolvedValue({ ok: true })
    await act(async () => { fireEvent.click(buttonFor(getByTestId('resume-all-names'), 'Release notes')) })
    expect(queryByTestId('resume-all-problems')).toBeNull()
  })

  it('reports a session that is not found in the problems notice as closed', async () => {
    continueSlot.mockRejectedValue(refusal(404, 'slot_not_found'))
    const { getByTestId } = renderSidebar(two())
    await settle()
    await act(async () => { fireEvent.click(buttonFor(getByTestId('resume-all-names'), 'Release notes')) })
    const notice = await waitFor(() => getByTestId('resume-all-problems'))
    expect(notice.textContent).toContain('Release notes: Not resumed. It was closed.')
    expect(nameLines(getByTestId('resume-all-names'))).toEqual(['Parser refactor', 'Release notes'])
  })

  it('names the session in the problems notice for any other refusal, both presses in flight at once', async () => {
    // Both refusals land after both presses, so each in-flight press reports its own.
    let refuseA: (e: Error) => void = () => {}
    let refuseB: (e: Error) => void = () => {}
    continueSlot.mockImplementationOnce(() => new Promise((_r, reject) => { refuseA = reject }))
    continueSlot.mockImplementationOnce(() => new Promise((_r, reject) => { refuseB = reject }))
    const { getByTestId } = renderSidebar(two())
    await settle()
    await act(async () => { fireEvent.click(buttonFor(getByTestId('resume-all-names'), 'Parser refactor')) })
    await act(async () => { fireEvent.click(buttonFor(getByTestId('resume-all-names'), 'Release notes')) })
    expect(continueSlot.mock.calls).toEqual([['a'], ['b']])
    await act(async () => {
      refuseA(refusal(409, 'slot_approval_pending'))
      refuseB(new Error('Failed to fetch'))
    })
    const notice = await waitFor(() => getByTestId('resume-all-problems'))
    expect(notice.textContent).toContain('Parser refactor: It is waiting for an approval.')
    // No code: the request itself failed, never the raw error text.
    expect(notice.textContent).toContain('Release notes: An error stopped it.')
    expect(notice.textContent).not.toContain('Failed to fetch')
    expect(getByTestId('resume-all-row').contains(notice)).toBe(false)
  })

  it('gives the button back after the backstop when the press neither starts the turn nor is refused', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    continueSlot.mockResolvedValue({ ok: true })
    const { getByTestId } = renderSidebar(two())
    await settle()
    await act(async () => { fireEvent.click(buttonFor(getByTestId('resume-all-names'), 'Parser refactor')) })
    expect(buttonFor(getByTestId('resume-all-names'), 'Parser refactor').textContent).toBe('Resuming…')
    await act(async () => { vi.advanceTimersByTime(RESUME_ONE_BACKSTOP_MS) })
    await waitFor(() => expect(buttonFor(getByTestId('resume-all-names'), 'Parser refactor').textContent).toBe('Resume'))
    expect(getByTestId('resume-all-button')).not.toBeDisabled()
    vi.useRealTimers()
  })

  it('withholds each session\'s Resume while the dashboard is offline', async () => {
    const { getByTestId } = renderSidebar(two(), false)
    await settle()
    const buttons = within(getByTestId('resume-all-names')).getAllByTestId('resume-one-button')
    expect(buttons.every(b => (b as HTMLButtonElement).disabled)).toBe(true)
    expect(buttons[0].getAttribute('aria-label')).toBe('Resume “Parser refactor” disabled — gateway offline')
    fireEvent.click(buttons[0])
    expect(continueSlot).not.toHaveBeenCalled()
  })

  it('says it is connecting, not offline, while the first socket opens', async () => {
    const { getByTestId } = renderSidebar(two(), false, true)
    await settle()
    const [first] = within(getByTestId('resume-all-names')).getAllByTestId('resume-one-button')
    expect(first).toBeDisabled()
    expect(first).toHaveAttribute('title', en.app.gateway_connecting)
    expect(first).toHaveAttribute('aria-label', 'Resume “Parser refactor”')
  })

  it('offers no session\'s own Resume while a run is in flight', async () => {
    resumeAll.mockResolvedValue({ ok: true, total: 2, run_id: 'run-o' })
    const { getByTestId, queryByTestId } = renderSidebar(two())
    await act(async () => { fireEvent.click(getByTestId('resume-all-button')) })
    await waitFor(() => expect(getByTestId('resume-all-button')).toBeDisabled())
    expect(queryByTestId('resume-one-button')).toBeNull()
  })
})

describe('chat sidebar — closing the interrupted-sessions banner', () => {
  it('hides the banner for the listed sessions and keeps the choice', async () => {
    const rows = [slot('a', { interrupted: true }), slot('b', { interrupted: true })]
    const first = renderSidebar(rows)
    await settle()
    fireEvent.click(first.getByTestId('resume-all-dismiss'))
    expect(first.queryByTestId('resume-all-row')).toBeNull()
    expect(resumeAll).not.toHaveBeenCalled()
    expect(JSON.parse(localStorage.getItem(RESUME_ALL_DISMISSED_KEY) ?? '[]')).toEqual(['a', 'b'])
    first.unmount()
    // A reload reads the choice back.
    const second = renderSidebar(rows)
    await settle()
    expect(second.queryByTestId('resume-all-row')).toBeNull()
  })

  it('reports when the dismissal cannot be saved while hiding the current banner', async () => {
    const view = renderSidebar([slot('a', { interrupted: true })])
    await settle()
    const setItem = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('Storage is disabled', 'SecurityError')
    })
    try {
      fireEvent.click(view.getByTestId('resume-all-dismiss'))
      expect(view.queryByTestId('resume-all-row')).toBeNull()
      const notice = view.getByTestId('resume-all-dismiss-error')
      expect(notice.textContent).toContain('Could not save your choice')
      expect(notice.textContent).toContain('The banner is closed for now, but it will come back when you reload.')
    } finally {
      setItem.mockRestore()
    }
  })

  it('names what the close button commits to', async () => {
    const { getByTestId } = renderSidebar([slot('a', { interrupted: true })])
    await settle()
    const label = 'Dismiss: hide this notice until another session is interrupted'
    expect(getByTestId('resume-all-dismiss')).toHaveAttribute('aria-label', label)
    expect(getByTestId('resume-all-dismiss')).toHaveAttribute('title', label)
  })

  it('returns for a session that becomes interrupted later, and resumes that one alone', async () => {
    resumeAll.mockResolvedValue({ ok: true, total: 1, run_id: 'run-1' })
    const view = renderSidebar([slot('a', { interrupted: true })])
    await settle()
    fireEvent.click(view.getByTestId('resume-all-dismiss'))
    expect(view.queryByTestId('resume-all-row')).toBeNull()
    view.setSlots([slot('a', { interrupted: true }), slot('b', { interrupted: true })])
    await settle()
    expect(view.getByTestId('resume-all-row').getAttribute('data-resume-all-count')).toBe('1')
    expect(nameLines(view.getByTestId('resume-all-names'))).toEqual(['b'])
    await act(async () => { fireEvent.click(view.getByTestId('resume-all-button')) })
    expect(resumeAll).toHaveBeenCalledWith(true, ['b'])
  })

  it('forgets a closed session once it is no longer interrupted, so the next interruption shows', async () => {
    const view = renderSidebar([slot('a', { interrupted: true })])
    await settle()
    fireEvent.click(view.getByTestId('resume-all-dismiss'))
    expect(localStorage.getItem(RESUME_ALL_DISMISSED_KEY)).not.toBeNull()
    view.setSlots([slot('a')])
    await settle()
    expect(localStorage.getItem(RESUME_ALL_DISMISSED_KEY)).toBeNull()
    view.setSlots([slot('a', { interrupted: true })])
    await settle()
    expect(view.getByTestId('resume-all-row').getAttribute('data-resume-all-count')).toBe('1')
  })

  it('offers no close button while a run is in flight', async () => {
    resumeAll.mockResolvedValue({ ok: true, total: 1, run_id: 'run-1' })
    const { getByTestId, queryByTestId } = renderSidebar([slot('a', { interrupted: true })])
    await act(async () => { fireEvent.click(getByTestId('resume-all-button')) })
    await waitFor(() => expect(getByTestId('resume-all-button')).toBeDisabled())
    expect(queryByTestId('resume-all-dismiss')).toBeNull()
  })
})

type CountRow = Pick<ChatSlot, 'mode' | 'surface' | 'running' | 'interrupted' | 'interrupted_stale' | 'subagents_running' | 'subagents_running_routed' | 'executor' | 'crew_root'>
type CountCase = { name: string; crew_mode?: boolean; slots: { key: string; row: CountRow | null }[]; expected: string[] }

describe('the shared count fixture (test/fixtures/resume_all_candidates.json)', () => {
  // ONE fixture, both suites. The pytest side checks these rows against the
  // server's slots payload for the same facts, and `expected` against the run's
  // candidates and `total`. Here the same rows go through the chat page's
  // surface filter (`pageEnvironment.ts`) into the sidebar, whose count must be
  // that same `expected`.
  for (const c of (countFixture as { cases: CountCase[] }).cases) {
    it(`counts exactly what the server resumes: ${c.name}`, async () => {
      if (!c.crew_mode) turnOffCrewModeAsLts()
      const payload = c.slots.flatMap(({ key, row }) => (row ? [slot(key, row)] : []))
      const page = payload.filter(s => isChatPageSurface(s.surface ?? s.mode))
      // The sidebar counts from `crewModeView`: a worker whose root is listed is out.
      expect(interruptedIdleSlots(crewModeView(page) as Slot[]).map(s => s.key)).toEqual(c.expected)
      const { queryByTestId } = renderSidebar(page)
      await settle()
      if (c.expected.length === 0) {
        expect(queryByTestId('resume-all-row')).toBeNull()
        return
      }
      expect(queryByTestId('resume-all-row')?.getAttribute('data-resume-all-count')).toBe(String(c.expected.length))
      const noun = c.expected.length === 1 ? 'session' : 'sessions'
      expect(queryByTestId('resume-all-button')?.textContent).toBe(`Resume ${c.expected.length} ${noun}`)
      // The press tells the server which count it showed.
      resumeAll.mockResolvedValue({ ok: true, total: 0, run_id: '' })
      fireEvent.click(queryByTestId('resume-all-button')!)
      await waitFor(() => expect(resumeAll).toHaveBeenCalled())
      const [crewMode, keys] = resumeAll.mock.calls.at(-1) as [boolean, string[]]
      expect(crewMode).toBe(!!c.crew_mode)
      expect([...keys].sort()).toEqual([...c.expected].sort())
    })
  }
})
