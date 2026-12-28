/**
 * A crewmate's Sessions list: the mate's sessions in the Crew panel's groups, and a
 * row click handed to the host (`onOpen`), which opens the session in the side
 * panel. The recap is records-only, with no model-written summary.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, cleanup, render, renderHook, screen, fireEvent, within, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { createTestStore } from '../../test/helpers'
import type { ChatSlot, CrewWorker, CrewWorkerRecap } from '../../types'

const crewWorkers = vi.fn()
const crewWorkerRecap = vi.fn()
const sessionSummary = vi.fn()
const generateSessionSummary = vi.fn()
const backgroundTasks = vi.fn()
const backgroundTaskCancel = vi.fn()
vi.mock('../../api/client', () => ({
  api: {
    crewWorkers: (root: string) => crewWorkers(root),
    crewWorkerRecap: (root: string, worker: string) => crewWorkerRecap(root, worker),
    sessionSummary: (slot: string) => sessionSummary(slot),
    generateSessionSummary: (slot: string) => generateSessionSummary(slot),
    backgroundTasks: (slot: string) => backgroundTasks(slot),
    backgroundTaskCancel: (slot: string, id: string) => backgroundTaskCancel(slot, id),
    crewWorkerSearch: () => Promise.resolve({ sessions: [] }),
  },
}))

import MateSessionsList, { MateSessionRecap, RecapBody, mateSessionsQueryKey } from './MateSessionsList'
import { ApiError } from '../../api/apiError'
import { appendSlotMessage } from '../../store/chatSlice'
import { browserLiveStore } from '../../hooks/useBrowserLive'
import { useStopTask } from '../chat/backgroundTasks/BackgroundTaskParts'
import { backgroundTasksKey } from '../chat/backgroundTasks/backgroundTasksData'

const MATE = 'dm-ada'

function worker(key: string, over: Partial<CrewWorker> = {}): CrewWorker {
  return { key, title: key, agent: 'kirocrew', status: 'idle', group: 'waiting', last_activity: '', ledger_item: '', created_by: MATE, ...over }
}

const RECAP: CrewWorkerRecap = {
  key: 'm1', root: MATE, title: 'Write the release notes', ledger_item: 'it_1',
  status: 'blocked', reason: 'needs_human', state: 'open',
  summary: 'Draft done; waiting on the changelog owner.', decision: 'Ship the short version first.',
  pr: 42, pr_url: 'https://github.com/kirodotdev/KiroCrew/pull/42', artifacts: {},
  last_update: '2026-11-03T05:00:00Z',
  open_approvals: 1, approvals: [{ tool: 'Shell', requested_at: '' }], open_questions: 2, task: '', task_at: '', live: true,
}

function mount(live: Partial<ChatSlot>[] = [], onOpen: (w: CrewWorker) => void = () => {}, onWatch?: (w: CrewWorker) => void) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <Provider store={createTestStore()}>
        <MateSessionsList root={MATE} mateName="Ada" liveSlots={live as ChatSlot[]} slotsLoaded
          empty={<p data-testid="empty">empty</p>} onOpen={onOpen} onOpenKey={() => {}} onWatch={onWatch} />
      </Provider>
    </QueryClientProvider>,
  )
}

function mountRecap() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MateSessionRecap root={MATE} worker="m1" rowTitle="Release notes" />
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  crewWorkers.mockReset()
  crewWorkerRecap.mockReset()
  sessionSummary.mockReset()
  generateSessionSummary.mockReset()
  backgroundTasks.mockReset()
  backgroundTaskCancel.mockReset()
})

describe('MateSessionsList', () => {
  it('groups the mate\'s sessions the way the Crew panel does and folds Done', async () => {
    crewWorkers.mockResolvedValue({
      root: MATE, root_kind: 'mate', workers: [
        worker('m1', { title: 'Release notes', group: 'working', status: 'working' }),
        worker('m2', { title: 'Check links', group: 'with_conductor' }),
        worker('m3', { title: 'Old task', group: 'done', status: 'closed' }),
      ],
    })
    mount()
    await screen.findByText('Release notes')
    expect(crewWorkers).toHaveBeenCalledWith(MATE)
    expect(screen.getByTestId('mate-sessions-group-working')).toBeTruthy()
    // "Waiting on the main chat" reads as waiting on the mate here.
    expect(screen.getByTestId('mate-sessions-group-with_conductor').textContent).toContain('Waiting on Ada')
    const done = screen.getByTestId('mate-sessions-done') as HTMLDetailsElement
    expect(done.open).toBe(false)
  })

  it('shows the open sessions from the store before, or without, the route', async () => {
    crewWorkers.mockRejectedValue(Object.assign(new Error('not found'), { status: 404 }))
    mount([
      { key: 'g1', title: 'Grandchild', mate_root: MATE, created_by: 'm1', running: true },
      // Created by the mate, then adopted elsewhere: no longer stamped, so not listed.
      { key: 'moved', title: 'Adopted away', created_by: MATE, crew_root: 'croot' },
    ])
    expect(await screen.findByText('Grandchild')).toBeTruthy()
    expect(screen.queryByText('Adopted away')).toBeNull()
  })

  it('shows the empty state when the mate has no session', async () => {
    crewWorkers.mockResolvedValue({ root: MATE, workers: [] })
    mount()
    expect(await screen.findByTestId('empty')).toBeTruthy()
  })

  it('shows the empty state, not a skeleton, while no root is known', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <Provider store={createTestStore()}>
          <MateSessionsList root="" mateName="Ada" liveSlots={[]} slotsLoaded empty={<p data-testid="empty">empty</p>} onOpen={() => {}} onOpenKey={() => {}} />
        </Provider>
      </QueryClientProvider>,
    )
    expect(screen.getByTestId('empty')).toBeTruthy()
    expect(screen.queryByTestId('mate-sessions-loading')).toBeNull()
    expect(crewWorkers).not.toHaveBeenCalled()
  })

  it('hands a row click to the host, never navigates, and reads no recap', async () => {
    crewWorkers.mockResolvedValue({ root: MATE, workers: [worker('m1', { title: 'Release notes' })] })
    const onOpen = vi.fn()
    const before = window.location.href
    const pushState = vi.spyOn(window.history, 'pushState')
    mount([], onOpen)
    fireEvent.click(await screen.findByTestId('mate-session-open'))
    expect(onOpen).toHaveBeenCalledWith(expect.objectContaining({ key: 'm1' }))
    expect(screen.queryByTestId('mate-recap')).toBeNull()
    expect(crewWorkerRecap).not.toHaveBeenCalled()
    expect(window.location.href).toBe(before)
    expect(pushState).not.toHaveBeenCalled()
    pushState.mockRestore()
  })

  it('reads the recap from records only, as plain text behind a left rule', async () => {
    crewWorkerRecap.mockResolvedValue(RECAP)
    mountRecap()
    const recap = await screen.findByTestId('mate-recap')
    expect(crewWorkerRecap).toHaveBeenCalledWith(MATE, 'm1')
    expect(sessionSummary).not.toHaveBeenCalled()
    expect(generateSessionSummary).not.toHaveBeenCalled()
    const recapClasses = recap.className.split(/\s+/)
    expect(recapClasses.filter(c => /^(bg-|rounded)/.test(c))).toEqual([])
    expect(recapClasses).toContain('border-l-2')
  })
})

describe('MateSessionsList Live', () => {
  const browse = (key: string, state: string) => act(() => {
    browserLiveStore.applyEvent({ session_key: key, turn_id: `t-${key}`, state, url: 'https://example.com/docs' })
  })
  const rowOf = (title: string) => screen.getByText(title).closest('li') as HTMLElement
  // Unmount first: a reset's notify() would re-render the mounted rows outside act().
  afterEach(() => { cleanup(); browserLiveStore.__resetForTests() })

  it('offers Live on a row whose session is browsing now, named after that row, and hands it to the host', async () => {
    crewWorkers.mockResolvedValue({ root: MATE, workers: [
      worker('m1', { title: 'Read the docs', group: 'working', status: 'working' }),
      worker('m2', { title: 'Check the links', group: 'working', status: 'working' }),
    ] })
    browse('m1', 'live')
    browse('m2', 'live')
    browse('m2', 'done')
    const onOpen = vi.fn()
    const onWatch = vi.fn()
    mount([], onOpen, onWatch)
    await screen.findByText('Read the docs')
    const live = within(rowOf('Read the docs')).getByTestId('mate-session-watch')
    expect(live).toHaveTextContent('Live')
    // The visible word first, then the row's title.
    expect(live).toHaveAccessibleName('Live Read the docs')
    expect(live).toHaveAccessibleDescription('Expand the live view')
    // A finished turn offers nothing.
    expect(within(rowOf('Check the links')).queryByTestId('mate-session-watch')).toBeNull()
    fireEvent.click(live)
    expect(onWatch).toHaveBeenCalledWith(expect.objectContaining({ key: 'm1' }))
    expect(onOpen).not.toHaveBeenCalled()
    // The turn ends: Live goes.
    browse('m1', 'done')
    expect(screen.queryByTestId('mate-session-watch')).toBeNull()
  })

  it('offers no Live where the host passes no onWatch (the Profile card)', async () => {
    crewWorkers.mockResolvedValue({ root: MATE, workers: [worker('m1', { title: 'Read the docs', group: 'working', status: 'working' })] })
    browse('m1', 'live')
    mount()
    await screen.findByText('Read the docs')
    expect(screen.queryByTestId('mate-session-watch')).toBeNull()
  })
})

describe('MateSessionsList polling', () => {
  it('keeps reading a mate that is not a root yet, and stops on a route that is not served', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    crewWorkers.mockRejectedValue(new ApiError(404, 'not a root', '{"code":"not_crew_mode_root"}'))
    mount([{ key: 'g1', title: 'Grandchild', mate_root: MATE, created_by: 'm1' }])
    await screen.findByText('Grandchild')
    const first = crewWorkers.mock.calls.length
    await vi.advanceTimersByTimeAsync(10_500)
    expect(crewWorkers.mock.calls.length).toBeGreaterThan(first)
  })
  it('keeps a loaded recap on screen and polling while the mate thread restores', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    crewWorkerRecap.mockResolvedValueOnce(RECAP)
    mountRecap()
    await screen.findByTestId('mate-recap')
    crewWorkerRecap.mockRejectedValue(new ApiError(404, 'not a root', '{"code":"not_crew_mode_root"}'))
    await vi.advanceTimersByTimeAsync(10_500)
    await vi.advanceTimersByTimeAsync(10_500)
    const calls = crewWorkerRecap.mock.calls.length
    expect(screen.getByTestId('mate-recap')).toBeTruthy()
    await vi.advanceTimersByTimeAsync(10_500)
    expect(crewWorkerRecap.mock.calls.length).toBeGreaterThan(calls)
  })
  afterEach(() => vi.useRealTimers())
})

describe('RecapBody', () => {
  function body(recap: CrewWorkerRecap, rowTitle = 'Release notes') {
    const qc = new QueryClient()
    return render(<QueryClientProvider client={qc}><RecapBody recap={recap} rowTitle={rowTitle} /></QueryClientProvider>)
  }

  it('shows the task the Bot last gave a session with no report, never "No report yet"', () => {
    const empty = { ...RECAP, status: '', reason: '', state: '', summary: '', decision: '', pr: null, pr_url: '', last_update: '', open_approvals: 0, approvals: [], open_questions: 0 }
    body({ ...empty, task: 'Fix the flaky test', task_at: '2026-11-06T02:00:00Z' })
    const r = screen.getByTestId('mate-recap')
    expect(r.textContent).toContain('Last task givenFix the flaky test')
    expect(within(r).queryByTestId('mate-recap-empty')).toBeNull()
  })

  it('renders exactly the RFC table\'s lines', () => {
    body(RECAP)
    const r = screen.getByTestId('mate-recap')
    expect(within(r).getByTestId('mate-recap-title').textContent).toBe('Write the release notes')
    expect(r.textContent).toContain('Blocked · needs a person')
    expect(r.textContent).toContain('Draft done; waiting on the changelog owner.')
    expect(r.textContent).toContain('Ship the short version first.')
    const link = within(r).getByRole('link', { name: '#42' })
    expect(link.getAttribute('href')).toBe('https://github.com/kirodotdev/KiroCrew/pull/42')
    expect(link.getAttribute('rel')).toContain('noopener')
    expect(r.textContent).toContain("Waiting for approval1 · open that session from the sidebar to answer it")
    expect(r.textContent).toContain("Open questions2 · open that session from the sidebar to answer it")
    expect(r.textContent).toContain('Updated')
    expect(within(r).queryByTestId('mate-recap-empty')).toBeNull()
  })

  it('labels a PR link by the PR it opens, never by a different number', () => {
    body({ ...RECAP, pr: 9, pr_url: 'https://github.com/o/n/pull/7' })
    const link = within(screen.getByTestId('mate-recap')).getByRole('link')
    expect(link.textContent).toBe('#7')
    expect(link.getAttribute('href')).toBe('https://github.com/o/n/pull/7')
  })

  it.each([
    'https://github.com/o/n/pull/7/other',
    'https://github.com//n/pull/7',
    'https://github.com/o/n/pull/7?x=1',
    'http://github.com/o/n/pull/7',
    'https://github.com.evil/o/n/pull/7',
    'https://user@github.com/o/n/pull/7',
    'https://github.com:8443/o/n/pull/7',
    'https://github.com/o/x/../n/pull/7',
    'https://github.com/o/n/pull/7/files/more',
    'https://github.com/o/n/pull/7/files',
    'https://github.com/o/n/pull/7/commits',
  ])('never labels %s as a pull request number', (url) => {
    body({ ...RECAP, pr: null, pr_url: url })
    expect(within(screen.getByTestId('mate-recap')).getByRole('link').textContent).toBe(url)
  })

  it('never labels a branch link as a pull request number', () => {
    body({ ...RECAP, pr: null, pr_url: 'https://github.com/o/n/tree/pull/7' })
    expect(within(screen.getByTestId('mate-recap')).getByRole('link').textContent).toBe('https://github.com/o/n/tree/pull/7')
  })

  it('says "No report yet" when the record holds nothing', () => {
    body({ ...RECAP, title: 'Release notes', ledger_item: '', status: '', reason: '', state: '', summary: '', decision: '', pr: null, pr_url: '', last_update: '', open_approvals: 0, approvals: [], open_questions: 0 })
    const r = screen.getByTestId('mate-recap')
    expect(within(r).getByTestId('mate-recap-empty').textContent).toBe('No report yet')
    // The title is the row's own, so it is not repeated.
    expect(within(r).queryByTestId('mate-recap-title')).toBeNull()
    expect(r.querySelector('dl')).toBeNull()
  })

  it('still shows open approvals when there is no report', () => {
    body({ ...RECAP, status: '', reason: '', state: '', summary: '', decision: '', pr: null, pr_url: '', last_update: '', open_questions: 0 })
    const r = screen.getByTestId('mate-recap')
    expect(within(r).getByTestId('mate-recap-empty')).toBeTruthy()
    expect(r.textContent).toContain('Waiting for approval')
  })
})

describe('MateSessionsList background tasks', () => {
  const COMMAND = 'cd /work/site && npm run test -- --run'
  const job = (id: string, over: Record<string, unknown> = {}) => ({
    id, slot: MATE, backend: 'kas', kind: 'shell', description: 'Run the site tests', status: 'running', stop_reason: null,
    started_at: '2026-12-20T19:00:00Z', ended_at: null, duration_ms: null, exit_code: null,
    tool_call_id: null, can_cancel: true, can_read_output: true, updated_at: '', ...over,
  })
  const answer = (...tasks: unknown[]) => backgroundTasks.mockResolvedValue({ slot: MATE, enabled: true, backend: 'kas', actions: { cancel: true }, tasks, wake_paused_until: null })

  function mountTasks(onStopFailed = vi.fn()) {
    const store = createTestStore()
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const ui = (hidden = false) => (
      <QueryClientProvider client={qc}>
        <Provider store={store}>
          <MateSessionsList root={MATE} taskSlot={MATE} mateName="Ada" liveSlots={[]} slotsLoaded hidden={hidden} onStopFailed={onStopFailed}
            empty={<p data-testid="empty">empty</p>} onOpen={() => {}} onOpenKey={() => {}} />
        </Provider>
      </QueryClientProvider>
    )
    const view = render(ui())
    return { store, queryClient: qc, view, hide: () => view.rerender(ui(true)), onStopFailed }
  }

  beforeEach(() => {
    // 200 seconds after the tasks started. Only the clock: timers stay real.
    vi.useFakeTimers({ toFake: ['Date'], now: Date.parse('2026-12-20T19:03:20Z') })
  })
  afterEach(() => { vi.useRealTimers() })

  it('adds the running ones to Working after the sessions, and leaves ended ones out', async () => {
    crewWorkers.mockResolvedValue({ workers: [worker('m1', { status: 'working', group: 'working' })] })
    answer(job('a'), job('b', { status: 'failed', exit_code: 1, can_cancel: false, description: 'Build the site' }))
    mountTasks()
    const row = await screen.findByTestId('bot-task-row')
    const working = screen.getByTestId('mate-sessions-group-working')
    await within(working).findByTestId('mate-session-row')
    expect(working).toContainElement(row)
    expect(working.textContent).toContain('Working · 2')
    expect(row.textContent).toContain('Run the site tests')
    // Whole minutes: no seconds that move.
    expect(row.textContent).toMatch(/task3\s?mStop$/)
    expect(screen.queryByText('Build the site')).toBeNull()
  })

  it('shows Working for a task alone, with no session', async () => {
    crewWorkers.mockResolvedValue({ workers: [] })
    answer(job('a'))
    mountTasks()
    expect(await screen.findByTestId('mate-sessions-group-working')).toContainElement(screen.getByTestId('bot-task-row'))
    expect(screen.queryByTestId('empty')).toBeNull()
  })

  it('calls a task the agent did not name "Shell command", with the command under it', async () => {
    crewWorkers.mockResolvedValue({ workers: [] })
    answer(job('a', { description: COMMAND, tool_call_id: 'tc1' }))
    const { store } = mountTasks()
    act(() => { store.dispatch(appendSlotMessage({ slot: MATE, message: { role: 'tool', content: 'shell', cls: '', meta: { tool_call_id: 'tc1', input: JSON.stringify({ command: COMMAND }) } } })) })
    expect(await screen.findByText('Shell command')).toBeTruthy()
    expect(screen.getByText(COMMAND)).toBeTruthy()
  })

  it.each([
    ['pytest', 'pytest tests/unit', 'pytest'],
    ['pytest tests/unit', '  pytest\t  tests/unit  ', 'Shell command'],
    [`${'x'.repeat(199)}…`, 'x'.repeat(240), 'Shell command'],
    ['pytest tests/unit…', 'pytest tests/unit\necho done', 'Shell command'],
  ])('keeps explicit names and recognizes engine fallback %s', async (description, command, expected) => {
    crewWorkers.mockResolvedValue({ workers: [] })
    answer(job('a', { description, tool_call_id: 'tc1' }))
    const { store } = mountTasks()
    act(() => { store.dispatch(appendSlotMessage({ slot: MATE, message: { role: 'tool', content: 'shell', cls: '', meta: { tool_call_id: 'tc1', input: JSON.stringify({ command }) } } })) })
    const row = await screen.findByTestId('bot-task-row')
    expect(within(row).getByText(expected)).toBeTruthy()
    if (expected !== 'Shell command') expect(within(row).queryByText('Shell command')).toBeNull()
  })

  it('identifies an unnamed task in a Stop failure with the label captured on press', async () => {
    crewWorkers.mockResolvedValue({ workers: [] })
    answer(job('a', { description: COMMAND, tool_call_id: 'tc1' }))
    let answerStop: (v: unknown) => void = () => {}
    backgroundTaskCancel.mockReturnValue(new Promise(r => { answerStop = r }))
    const { store, queryClient } = mountTasks()
    act(() => { store.dispatch(appendSlotMessage({ slot: MATE, message: { role: 'tool', content: 'shell', cls: '', meta: { tool_call_id: 'tc1', input: JSON.stringify({ command: COMMAND }) } } })) })
    await screen.findByText('Shell command')
    fireEvent.click(screen.getByRole('button', { name: `Stop ${COMMAND}` }))
    await waitFor(() => expect(backgroundTaskCancel).toHaveBeenCalledWith(MATE, 'a'))
    act(() => { queryClient.setQueryData(backgroundTasksKey(MATE), { slot: MATE, enabled: true, backend: 'kas', actions: { cancel: true }, tasks: [job('a', { description: 'Renamed task' })], wake_paused_until: null }) })
    await screen.findByText('Renamed task')
    await act(async () => { answerStop({ timed_out: true }) })
    expect(await screen.findByTestId('bot-task-stop-error')).toHaveTextContent(`Couldn't stop "${COMMAND}"`)
  })

  it('keeps both Stop buttons busy until their own request settles', async () => {
    crewWorkers.mockResolvedValue({ workers: [] })
    answer(job('a'), job('b', { description: 'Build the site' }))
    const answers: Record<string, (v: unknown) => void> = {}
    backgroundTaskCancel.mockImplementation((_slot, id) => new Promise(r => { answers[id] = r }))
    mountTasks()
    const a = await screen.findByRole('button', { name: 'Stop Run the site tests' })
    const b = screen.getByRole('button', { name: 'Stop Build the site' })
    fireEvent.click(a)
    fireEvent.click(b)
    await waitFor(() => expect(backgroundTaskCancel).toHaveBeenCalledTimes(2))
    expect(a).toHaveAttribute('data-busy', 'true')
    expect(b).toHaveAttribute('data-busy', 'true')
    fireEvent.click(a)
    expect(backgroundTaskCancel).toHaveBeenCalledTimes(2)
    await act(async () => { answers.b({ ok: true }) })
    await waitFor(() => expect(b).not.toHaveAttribute('data-busy'))
    expect(a).toHaveAttribute('data-busy', 'true')
    await act(async () => { answers.a({ ok: true }) })
    await waitFor(() => expect(a).not.toHaveAttribute('data-busy'))
  })

  it('deduplicates a pending task even before the Stop button rerenders', async () => {
    const answers: Record<string, (v: unknown) => void> = {}
    backgroundTaskCancel.mockImplementation((_slot, id) => new Promise(r => { answers[id] = r }))
    const queryClient = new QueryClient()
    const { result } = renderHook(() => useStopTask(MATE), {
      wrapper: ({ children }) => <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>,
    })
    act(() => { result.current.stop('a'); result.current.stop('b'); result.current.stop('a') })
    await waitFor(() => expect(backgroundTaskCancel).toHaveBeenCalled())
    expect(backgroundTaskCancel.mock.calls).toEqual([[MATE, 'a'], [MATE, 'b']])
    await act(async () => { answers.a({ ok: true }); answers.b({ ok: true }) })
  })

  it('keeps both Stop failures and dismisses or retries only the chosen task', async () => {
    crewWorkers.mockResolvedValue({ workers: [] })
    answer(job('a'), job('b', { description: 'Build the site' }))
    const answers: Record<string, (v: unknown) => void> = {}
    backgroundTaskCancel.mockImplementation((_slot, id) => new Promise(r => { answers[id] = r }))
    mountTasks()
    const a = await screen.findByRole('button', { name: 'Stop Run the site tests' })
    const b = screen.getByRole('button', { name: 'Stop Build the site' })
    fireEvent.click(a)
    fireEvent.click(b)
    await waitFor(() => expect(backgroundTaskCancel).toHaveBeenCalledTimes(2))
    await act(async () => { answers.a({ timed_out: true }); answers.b({ timed_out: true }) })
    await waitFor(() => expect(screen.getAllByTestId('bot-task-stop-error')).toHaveLength(2))
    const noticeA = screen.getAllByTestId('bot-task-stop-error').find(n => n.textContent?.includes('Run the site tests'))!
    fireEvent.click(within(noticeA).getByRole('button', { name: 'Dismiss' }))
    expect(screen.getAllByTestId('bot-task-stop-error')).toHaveLength(1)
    expect(screen.getByTestId('bot-task-stop-error')).toHaveTextContent('Build the site')
    fireEvent.click(a)
    await waitFor(() => expect(backgroundTaskCancel).toHaveBeenCalledTimes(3))
    expect(screen.getByTestId('bot-task-stop-error')).toHaveTextContent('Build the site')
    await act(async () => { answers.a({ timed_out: true }) })
    await waitFor(() => expect(screen.getAllByTestId('bot-task-stop-error')).toHaveLength(2))
    fireEvent.click(a)
    expect(screen.getAllByTestId('bot-task-stop-error')).toHaveLength(1)
    expect(screen.getByTestId('bot-task-stop-error')).toHaveTextContent('Build the site')
    await waitFor(() => expect(backgroundTaskCancel).toHaveBeenCalledTimes(4))
    await act(async () => { answers.a({ ok: true }) })
  })

  it('Stop asks for that task alone, and a failure is said above the list', async () => {
    crewWorkers.mockResolvedValue({ workers: [] })
    answer(job('a'), job('b', { description: 'Build the site' }))
    backgroundTaskCancel.mockResolvedValue({ timed_out: true })
    const { onStopFailed } = mountTasks()
    fireEvent.click(await screen.findByRole('button', { name: 'Stop Build the site' }))
    expect(await screen.findByTestId('bot-task-stop-error')).toHaveTextContent('Couldn\'t stop "Build the site"')
    expect(backgroundTaskCancel.mock.calls).toEqual([[MATE, 'b']])
    expect(onStopFailed).not.toHaveBeenCalled()
  })

  it.each(['closed', 'hidden'] as const)('hands a failure to the page once the list is %s', async how => {
    crewWorkers.mockResolvedValue({ workers: [] })
    answer(job('a'))
    let fail: (e: Error) => void = () => {}
    backgroundTaskCancel.mockReturnValue(new Promise((_r, reject) => { fail = reject }))
    const { view, hide, onStopFailed } = mountTasks()
    fireEvent.click(await screen.findByTestId('background-task-stop'))
    await vi.waitFor(() => expect(backgroundTaskCancel).toHaveBeenCalled())
    if (how === 'closed') view.unmount()
    else hide()
    await act(async () => { fail(new Error('offline')) })
    expect(onStopFailed.mock.calls).toEqual([['Couldn\'t stop "Run the site tests"', MATE]])
  })

  it('says a task list that could not be read, with Try again', async () => {
    crewWorkers.mockResolvedValue({ workers: [] })
    backgroundTasks.mockRejectedValueOnce(new Error('offline'))
    answer(job('a'))
    mountTasks()
    fireEvent.click(within(await screen.findByTestId('bot-task-list-error')).getByRole('button', { name: 'Try again' }))
    expect(await screen.findByTestId('bot-task-row')).toBeTruthy()
  })

  it('filters running tasks by the name their row shows, with the sessions', async () => {
    sessionStorage.setItem(mateSessionsQueryKey(MATE), 'site')
    crewWorkers.mockResolvedValue({ workers: [
      worker('m1', { title: 'Site build', status: 'working', group: 'working' }),
      worker('m2', { title: 'Release notes', status: 'working', group: 'working' }),
    ] })
    answer(job('a'), job('b', { description: 'Lint the docs' }))
    mountTasks()
    const working = await screen.findByTestId('mate-sessions-group-working')
    await within(working).findByTestId('bot-task-row')
    expect(within(working).getAllByTestId('bot-task-row').map(r => r.textContent)).toEqual([expect.stringContaining('Run the site tests')])
    expect(within(working).getAllByTestId('mate-session-row').map(r => r.textContent)).toEqual([expect.stringContaining('Site build')])
    // The count is the matches, tasks included.
    expect(within(working).getByRole('heading').textContent).toMatch(/· 2$/)
    sessionStorage.clear()
  })
})
