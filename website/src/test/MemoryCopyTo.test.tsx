import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import i18next from 'i18next'
import '../i18n/all'
import { renderWithProviders } from './helpers'
import type { MemoryCopyJob } from '../types/memoryEditing'

/**
 * Copy to…: the selection toolbar's store picker and the rows of the copies it starts.
 * The gateway copies; the page sends one decision per press and renders each
 * row from the server's view (`state`, `reason`, `copy_reason`, `blocked`,
 * `pair_busy`, `actions`, `percent`, counts). So these tests hand the page fixed
 * server views, never a fake that re-implements the server's rules (those are
 * pinned in test_memory_copy_jobs.py), and check which line each view shows and
 * what each press sends. Lines are named by their catalog key, never by their wording.
 */
const { api } = vi.hoisted(() => ({ api: {
  memoryRecords: vi.fn(),
  memoryStores: vi.fn(),
  memoryRecall: vi.fn(),
  memoryRecordHistory: vi.fn(),
  memoryCopyJobs: vi.fn(),
  memoryCopyJobsOutgoing: vi.fn(),
  memoryCopyJobStart: vi.fn(),
  memoryCopyJobUndo: vi.fn(),
} }))
vi.mock('../api/client', () => ({ api }))
const { default: MemoryList } = await import('../pages/overview/memoryPage/MemoryList')
const { MemoryCopyView, MemoryStoreOpenContext, WATCH_MS, barValue, copyTargets, useMemoryCopy } = await import('../pages/overview/memoryPage/MemoryCopyTo')

/** A line of the copy as the page renders it: its catalog key and values. */
const tx = (key: string, params?: Record<string, unknown>) => i18next.t(key.includes('.') ? key : `memoryPage.${key}`, params) as string
const PAIR = { source: 'reviewer', target: 'juniper' }
const n = (key: string, value: number | string, extra: object = {}) => tx(key, { n: String(value), ...extra })
const UNDO = () => tx('copy_undo')
const OPEN = () => tx('copy_open', { store: 'juniper' })
const COPY_TO = () => tx('copy_to')

const STORE = 'member-reviewer'
const store = (name: string, extra: object = {}) => ({ name, is_default: false, lineage: 'crew', exists: true, semantic_count: 3, episodic_count: 1, lessons_count: 0, facets_supported: true, backup_count: 0, newest_backup: null, memory_version: 2, owner_member: name.replace('member-', ''), ...extra })
const STORES = [
  { ...store('default'), is_default: true, memory_version: 1, owner_member: '' },
  store(STORE),
  store('member-juniper'),
  store('member-maple', { provider_replaces: true }),
  { ...store('notes'), memory_version: 1, owner_member: '' },
]
const JUNIPER = STORES[2] as never
const LESSON = { kind: 'directive', id: 'lesson.tool', key: 'lesson.tool', value_json: JSON.stringify({ rule: 'Work in a worktree' }), text: '', importance: 0.95, source: 'user_explicit', updated_at: '2026-11-20T10:00:00Z', created_at: '2026-11-01T10:00:00Z', revision: 'a'.repeat(64) }
const SELECTION = { query: { q: 'pr', kind: 'all' as const }, exclude: [] }
const ID = 'f'.repeat(32)
const EPOCH = 'e'.repeat(32)
const SELECT_LESSON = () => tx('memoryEditing.select_record', { text: 'Work in a worktree' })
const LEFT0 = { forgot: 0, kept: 0, absent: 0, unchecked: 0, left: 0 }

/** One server view of a copy from the reviewer to juniper, as the server would send it. */
const view = (over: Partial<MemoryCopyJob> = {}): MemoryCopyJob => ({
  job_id: ID, action_id: 'a', source_store: STORE, target_store: 'member-juniper', phase: 'running', state: 'copying', actions: [],
  reason: null, copy_reason: null, blocked: null, pair_busy: false, store_epoch: EPOCH,
  version: 3, run: 1, seq: 2, revision: 4, span: 12, checked: 5, percent: 41, cutoff: true,
  copied: 5, existing: 0, kept_own: 0, deleted: 0, failed: 0,
  undo: { forgot: 0, kept: 0, absent: 0, unchecked: 0, left: 5 }, started_at: '2026-12-02T10:00:45Z', updated_at: '2026-12-02T10:00:50Z', ...over,
} as MemoryCopyJob)
const doneView = (over: Partial<MemoryCopyJob> = {}) => view({ phase: 'done', state: 'done', actions: ['undo'], checked: 12, percent: 100, ...over })
/** The source page's outgoing list holding *jobs*. */
const out = (...jobs: MemoryCopyJob[]) => ({ store: STORE, targets: jobs.length ? [{ store: 'member-juniper', jobs }] : [] })
const reply = (job: MemoryCopyJob, stale = false) => ({ store: job.target_store, job, stale, epoch: job.store_epoch })
const NO_REPLY = () => new TypeError('Failed to fetch')
const refused = (code: string, extra: object = {}) => Object.assign(new Error(code), { status: 409, body: JSON.stringify({ code, ...extra }) })
/** The server lists a copy once a press started it: the next read returns it. */
const listed = (job: MemoryCopyJob) => { api.memoryCopyJobsOutgoing.mockResolvedValue(out(job)); return reply(job) }

beforeEach(() => {
  // A reset, not a clear: an answer one test sets must not reach the next one.
  vi.resetAllMocks()
  sessionStorage.clear()
  api.memoryRecords.mockResolvedValue({ entries: [LESSON], total: 1, has_more: false, facets: { kind: { directive: 1 } } })
  api.memoryStores.mockResolvedValue({ stores: STORES, active: 'default' })
  api.memoryRecordHistory.mockResolvedValue({ entries: [], has_more: false, current_revision: 1 })
  api.memoryCopyJobs.mockResolvedValue({ jobs: [], epoch: EPOCH })
  api.memoryCopyJobsOutgoing.mockResolvedValue(out())
})
afterEach(() => { vi.useRealTimers() })

type Start = ReturnType<typeof useMemoryCopy>['start']
function Copy({ source, onStart, onCopied }: { source: string; onStart?: (start: Start) => void; onCopied?: () => void }) {
  const copy = useMemoryCopy(source, onCopied)
  onStart?.(copy.start)
  return <>{copy.status}</>
}
/** The job ids these tests use. Most tests start mid-view, as if the page had
 *  watched each job run (`saw`); the page-view tests pass `saw={[]}`. */
const SEEN = [ID, ...'abcde0123456789'.split('').map(c => c.repeat(32))]
function Harness({ source = STORE, onStart, open, onCopied, saw = SEEN }: { source?: string; onStart?: (start: Start) => void; open?: (store: string) => void; onCopied?: () => void; saw?: string[] }) {
  return <MemoryStoreOpenContext.Provider value={open ?? null}><MemoryCopyView saw={saw}><Copy source={source} onStart={onStart} onCopied={onCopied} /></MemoryCopyView></MemoryStoreOpenContext.Provider>
}
/** The row's buttons by their text, leaving out the close controls (named, no text). */
const buttons = (row: HTMLElement) => within(row).queryAllByRole('button').filter(b => b.getAttribute('aria-label') !== tx('components.errorNotice.dismiss')).map(b => b.textContent)
/** The row of the job *id* once a read has listed it. */
const rowOf = async (id = ID) => {
  let row: HTMLElement | null = null
  await waitFor(() => { row = document.querySelector(`[data-copy-job="${id}"]`); expect(row).not.toBeNull() })
  return row as unknown as HTMLElement
}
const barOf = (row: HTMLElement) => within(row).queryByRole('progressbar')

describe('the Channel filter', () => {
  it('names a copied record’s channel in words, not as its stored tag', async () => {
    const { facetLabel } = await import('../pages/overview/memoryPage/memoryListView')
    expect(facetLabel('surface', 'owner_seed')).toBe(tx('surface_copied'))
    expect(facetLabel('surface', 'slack')).toBe('slack')
  })
})

describe('copyTargets', () => {
  it('lists only other bots’ own memories, never Global or a named V1 store', () => {
    expect(copyTargets(STORES as never, STORE).map(s => s.name)).toEqual(['member-juniper', 'member-maple'])
  })
})

describe('Copy to… in the selection toolbar', () => {
  it('sends one press for the picked rows and shows the copy the server started, with no further request', async () => {
    const started = view({ checked: 0, percent: 0, span: 1, copied: 0, cutoff: false, actions: ['undo'], undo: LEFT0 })
    api.memoryCopyJobStart.mockImplementation(async () => listed(started))
    const onSelectingChange = vi.fn()
    renderWithProviders(<MemoryList store={STORE} storeName="reviewer" privateMemory selecting onSelectingChange={onSelectingChange} />)
    fireEvent.click(await screen.findByRole('checkbox', { name: SELECT_LESSON() }))
    const toolbar = screen.getByRole('toolbar')
    fireEvent.pointerDown(within(toolbar).getByRole('button', { name: COPY_TO() }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    const menu = await screen.findByRole('menu')
    expect(within(menu).getByText(tx('copy_to_title', { count: 1, formatted: '1' }))).toBeVisible()
    expect(within(menu).queryByText(tx('global_memory'))).toBeNull()
    expect(within(menu).getByRole('menuitem', { name: /maple/ })).toHaveAttribute('aria-disabled', 'true')
    // Each bot's count says what it counts: that bot's memories.
    expect(within(within(menu).getByRole('menuitem', { name: /juniper/ })).getByText(tx('copy_target_size', { count: 4, formatted: '4' }))).toBeVisible()
    fireEvent.click(within(menu).getByRole('menuitem', { name: /juniper/ }))
    expect(onSelectingChange).toHaveBeenCalledWith(false)
    const row = await rowOf()
    expect(within(row).getByText(tx('copy_job_title', PAIR))).toBeVisible()
    expect(within(row).getByText(n('copy_copied', 0))).toBeVisible()
    // Undo works while it copies, as the server offers it.
    expect(buttons(row)).toEqual([UNDO()])
    // The target's epoch is read once for the press and sent with it.
    expect(api.memoryCopyJobs).toHaveBeenCalledWith('member-juniper')
    expect(api.memoryCopyJobStart).toHaveBeenCalledWith(STORE, 'member-juniper', expect.any(String), EPOCH, { items: [{ kind: 'directive', id: 'lesson.tool' }] })
    expect(api.memoryCopyJobStart).toHaveBeenCalledTimes(1)
  })

  it('selects all past 10,000 for a copy, while the bulk edit keeps its limit', async () => {
    // Only the first page holds a row; a later page answers empty, so the list stops loading.
    api.memoryRecords.mockImplementation(async (_s: string, _q: unknown, offset: number) => offset
      ? { entries: [], total: 12000, has_more: false, facets: { kind: { directive: 12000 } } }
      : { entries: [LESSON], total: 12000, has_more: true, facets: { kind: { directive: 12000 } } })
    renderWithProviders(<MemoryList store={STORE} storeName="reviewer" privateMemory selecting onSelectingChange={() => {}} />)
    fireEvent.click(await screen.findByRole('checkbox', { name: SELECT_LESSON() }, { timeout: 5000 }))
    const toolbar = screen.getByRole('toolbar')
    fireEvent.click(within(toolbar).getByRole('button', { name: tx('memoryEditing.select_all', { count: '12,000' }) }))
    expect(within(toolbar).getByRole('button', { name: COPY_TO() })).toBeEnabled()
    expect(within(toolbar).getByRole('button', { name: tx('memoryV2.edit_action') })).toBeDisabled()
  })

  it('a search by meaning offers no Select all, so a copy of it is only the rows picked', async () => {
    // The ranking comes from an embedding the copy cannot replay: only hand picks go.
    api.memoryRecords.mockImplementation(async (_s: string, _q: unknown, offset: number) => offset
      ? { entries: [], total: 12000, has_more: false, facets: { kind: { directive: 12000 } } }
      : { entries: [LESSON], total: 12000, has_more: true, facets: { kind: { directive: 12000 } } })
    api.memoryCopyJobStart.mockImplementation(async () => listed(view()))
    const page = renderWithProviders(<MemoryList store={STORE} storeName="reviewer" privateMemory selecting={false} onSelectingChange={() => {}} />)
    fireEvent.click(await screen.findByRole('radio', { name: 'Meaning' }))
    fireEvent.change(screen.getByRole('textbox', { name: 'Search memory' }), { target: { value: 'worktree' } })
    await waitFor(() => expect(api.memoryRecords.mock.calls.at(-1)![4]).toEqual(expect.objectContaining({ meaning: true })))
    page.rerender(<MemoryList store={STORE} storeName="reviewer" privateMemory selecting onSelectingChange={() => {}} />)
    fireEvent.click(await screen.findByRole('checkbox', { name: SELECT_LESSON() }, { timeout: 5000 }))
    const toolbar = screen.getByRole('toolbar')
    expect(within(toolbar).queryByRole('button', { name: tx('memoryEditing.select_all', { count: '12,000' }) })).toBeNull()
    fireEvent.pointerDown(within(toolbar).getByRole('button', { name: COPY_TO() }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(within(await screen.findByRole('menu')).getByRole('menuitem', { name: /juniper/ }))
    await waitFor(() => expect(api.memoryCopyJobStart).toHaveBeenCalledWith(STORE, 'member-juniper', expect.any(String), EPOCH, { items: [{ kind: 'directive', id: 'lesson.tool' }] }))
  })

  it('offers Select all once every page is loaded but the matches pass the hand-selection limit', async () => {
    const rows = Array.from({ length: 600 }, (_, i) => ({ ...LESSON, id: `lesson.${i}`, key: `lesson.${i}`, value_json: JSON.stringify({ rule: `Rule ${i}` }) }))
    api.memoryRecords.mockResolvedValue({ entries: rows, total: 600, has_more: false, facets: { kind: { directive: 600 } } })
    renderWithProviders(<MemoryList store={STORE} storeName="reviewer" privateMemory selecting onSelectingChange={() => {}} />)
    fireEvent.click((await screen.findAllByRole('checkbox', { name: tx('memoryEditing.select_record', { text: 'Rule 0' }) }, { timeout: 10000 }))[0])
    expect(within(screen.getByRole('toolbar')).getByRole('button', { name: tx('memoryEditing.select_all', { count: '600' }) })).toBeVisible()
  }, 20000)

  it('keeps Cancel out of the Edit and Copy to… pair', async () => {
    renderWithProviders(<MemoryList store={STORE} storeName="reviewer" privateMemory selecting onSelectingChange={() => {}} />)
    await screen.findByRole('checkbox', { name: SELECT_LESSON() })
    const actions = screen.getByTestId('memory-selection-actions')
    expect(within(actions).getAllByRole('button').map(b => b.textContent)).toEqual([tx('memoryV2.edit_action'), COPY_TO()])
  })

  it('says the stores read failed instead of “add a bot first”', async () => {
    api.memoryStores.mockRejectedValue(Object.assign(new Error('Gateway unreachable'), { status: 403 }))
    renderWithProviders(<MemoryList store={STORE} storeName="reviewer" privateMemory selecting onSelectingChange={() => {}} />)
    fireEvent.click(await screen.findByRole('checkbox', { name: SELECT_LESSON() }))
    fireEvent.pointerDown(within(screen.getByRole('toolbar')).getByRole('button', { name: COPY_TO() }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    const menu = await screen.findByRole('menu')
    expect(await within(menu).findByText(/Gateway unreachable/)).toBeVisible()
    expect(within(menu).queryByText(tx('copy_no_targets'))).toBeNull()
    // Retry is a menu item the menu's keyboard reaches, and it reads the stores again.
    const reads = api.memoryStores.mock.calls.length
    api.memoryStores.mockResolvedValue({ stores: STORES, active: 'default' })
    fireEvent.click(within(menu).getByRole('menuitem', { name: tx('memoryV2.retry_read') }))
    await waitFor(() => expect(api.memoryStores.mock.calls.length).toBeGreaterThan(reads))
  })
})

describe('the same press sent twice', () => {
  it('retries a Start whose reply was lost with the same action id', async () => {
    api.memoryCopyJobStart.mockRejectedValueOnce(new TypeError('Failed to fetch')).mockImplementation(async () => listed(view()))
    let start: Start = async () => {}
    renderWithProviders(<Harness onStart={s => { start = s }} />)
    await act(async () => { await start(JUNIPER, { selection: SELECTION, count: 12 }) })
    const ids = api.memoryCopyJobStart.mock.calls.map(call => call[2])
    expect(ids).toHaveLength(2)
    expect(ids[1]).toBe(ids[0])
    expect(await screen.findByText(n('copy_copied', 5))).toBeVisible()
  })

  it('names the target when no reply came at all, and Try again sends the same press with the same epoch', async () => {
    api.memoryCopyJobStart.mockRejectedValueOnce(NO_REPLY()).mockRejectedValueOnce(NO_REPLY()).mockRejectedValueOnce(NO_REPLY()).mockImplementation(async () => listed(view()))
    const open = vi.fn()
    let start: Start = async () => {}
    renderWithProviders(<Harness onStart={s => { start = s }} open={open} />)
    await act(async () => { await start(JUNIPER, { items: [{ kind: 'fact', id: 'a' }, { kind: 'fact', id: 'b' }] }) })
    expect(screen.getByText(tx('copy_uncertain', { store: 'juniper' }))).toBeVisible()
    // The action row holds Try again and Ask the agent; Open has its own line above it.
    const row = document.querySelector('[data-notice-actions]') as HTMLElement
    expect(within(row).getAllByRole('button').map(b => b.textContent)).toEqual([tx('copy_retry'), expect.any(String)])
    const openButton = screen.getByRole('button', { name: OPEN() })
    expect(row.contains(openButton)).toBe(false)
    // Reading order: Open, then the row.
    expect(openButton.compareDocumentPosition(within(row).getAllByRole('button')[0]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    fireEvent.click(openButton)
    expect(open).toHaveBeenCalledWith('member-juniper')
    // The target's epoch changes meanwhile (a restore): the retry still names the one it read.
    api.memoryCopyJobs.mockResolvedValue({ jobs: [], epoch: 'd'.repeat(32) })
    fireEvent.click(screen.getByRole('button', { name: tx('copy_retry') }))
    expect(await screen.findByText(n('copy_copied', 5))).toBeVisible()
    expect(new Set(api.memoryCopyJobStart.mock.calls.map(call => call[2])).size).toBe(1)
    expect(new Set(api.memoryCopyJobStart.mock.calls.map(call => call[3]))).toEqual(new Set([EPOCH]))
  })

  it('a lost read of the target before Start says the read failed, not that the copy may have started', async () => {
    api.memoryCopyJobs.mockRejectedValueOnce(NO_REPLY()).mockRejectedValueOnce(NO_REPLY()).mockRejectedValueOnce(NO_REPLY())
    api.memoryCopyJobStart.mockImplementation(async () => listed(view()))
    let start: Start = async () => {}
    renderWithProviders(<Harness onStart={s => { start = s }} open={vi.fn()} />)
    await act(async () => { await start(JUNIPER, { selection: SELECTION, count: 12 }) })
    expect(api.memoryCopyJobStart).not.toHaveBeenCalled()
    expect(screen.getByText(tx('copy_err_try_later'))).toBeVisible()
    expect(screen.queryByText(tx('copy_uncertain', { store: 'juniper' }))).toBeNull()
    api.memoryCopyJobs.mockResolvedValue({ jobs: [], epoch: EPOCH })
    fireEvent.click(screen.getByRole('button', { name: tx('copy_retry') }))
    expect(await screen.findByText(n('copy_copied', 5))).toBeVisible()
  })

  it('a press refused because the memory changed says so, and Try again is a new press', async () => {
    api.memoryCopyJobStart.mockRejectedValueOnce(refused('copy_epoch_changed', { store: 'member-juniper', epoch: 'd'.repeat(32) })).mockImplementation(async () => listed(view()))
    let start: Start = async () => {}
    renderWithProviders(<Harness onStart={s => { start = s }} />)
    await act(async () => { await start(JUNIPER, { selection: SELECTION, count: 12 }) })
    expect(screen.getByText(tx('copy_err_reload'))).toBeVisible()
    api.memoryCopyJobs.mockResolvedValue({ jobs: [], epoch: 'd'.repeat(32) })
    fireEvent.click(screen.getByRole('button', { name: tx('copy_retry') }))
    expect(await screen.findByText(n('copy_copied', 5))).toBeVisible()
    const calls = api.memoryCopyJobStart.mock.calls
    expect(calls[1][2]).not.toBe(calls[0][2])
    expect(calls[1][3]).toBe('d'.repeat(32))
  })

  it('says nothing matched when the source holds nothing to copy', async () => {
    api.memoryCopyJobStart.mockRejectedValueOnce(Object.assign(new Error('nothing'), { status: 409, body: JSON.stringify({ code: 'copy_nothing_matched' }) }))
    let start: Start = async () => {}
    renderWithProviders(<Harness onStart={s => { start = s }} />)
    await act(async () => { await start(JUNIPER, { selection: SELECTION, count: 2 }) })
    expect(screen.getByText(tx('copy_err_nothing'))).toBeVisible()
  })

  it('shows the running copy a new press was refused for, and drops that line once it is no longer running', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const running = view()
    api.memoryCopyJobStart.mockRejectedValue(refused('copy_job_unfinished', { job: running }))
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(running))
    let start: Start = async () => {}
    renderWithProviders(<Harness onStart={s => { start = s }} />)
    await act(async () => { await start(JUNIPER, { selection: SELECTION, count: 20 }) })
    const line = tx('copy_busy', { store: 'juniper' })
    expect(await screen.findByText(line)).toBeVisible()
    // A pressed action that failed: announced as an alert, not a polite status.
    expect(screen.getByText(line).closest('[role="alert"]')).not.toBeNull()
    expect(buttons(await rowOf())).toEqual([])
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(doneView({ revision: 9 })))
    await act(async () => { await vi.advanceTimersByTimeAsync(WATCH_MS + 50) })
    await waitFor(() => expect(screen.queryByText(line)).toBeNull())
  })

  it('drops the "may have started" line once a read lists the press’s copy', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    api.memoryCopyJobStart.mockRejectedValue(NO_REPLY())
    let start: Start = async () => {}
    renderWithProviders(<Harness onStart={s => { start = s }} />)
    await act(async () => { await start(JUNIPER, { selection: SELECTION, count: 12 }) })
    const line = tx('copy_uncertain', { store: 'juniper' })
    expect(screen.getByText(line)).toBeVisible()
    const actionId = api.memoryCopyJobStart.mock.calls[0][2]
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(view({ action_id: actionId })))
    await act(async () => { await vi.advanceTimersByTimeAsync(25_000) })
    expect(await screen.findByText(n('copy_copied', 5))).toBeVisible()
    expect(screen.queryByText(line)).toBeNull()
  })
})

describe('each row says what is happening and offers only what can work now', () => {
  const ended = { phase: 'ended', state: 'ended' } as const
  const undoing = { forgot: 2, kept: 0, absent: 0, unchecked: 0, left: 3 }
  // [name, view, a line the row shows, whether it offers Undo].
  const cases: [string, Partial<MemoryCopyJob>, string, boolean][] = [
    ['copying', {}, n('copy_copied', 5), false],
    ['copying, Undo offered', { actions: ['undo'] }, n('copy_copied', 5), true],
    ['undoing', { phase: 'undoing', state: 'undoing', undo: undoing }, n('copy_undone', 2), false],
    ['ended with a reason', { ...ended, reason: 'source_gone', actions: ['undo'] }, n('copy_copied', 5), true],
    ['ended, nothing copied', { ...ended, reason: 'repeated_error', copied: 0, undo: LEFT0 }, n('copy_copied', 0), false],
    ['done', doneView(), n('copy_copied', 5), true],
  ]
  for (const [name, over, text, undo] of cases) {
    it(`${name}: offers ${undo ? 'Undo' : 'no button'}`, async () => {
      api.memoryCopyJobsOutgoing.mockResolvedValue(out(view(over)))
      renderWithProviders(<Harness open={vi.fn()} />)
      const row = await rowOf()
      expect(within(row).getByText(text)).toBeVisible()
      expect(within(row).getByText(tx('copy_job_title', PAIR))).toBeVisible()
      // On the page it was copied from, Open goes to the target's memory page.
      // A copy that ended on a failure hands it to the agent too.
      const failed = ['repeated_error', 'source_gone'].includes((over as { reason?: string }).reason ?? '')
      expect(buttons(row)).toEqual([...(failed ? [tx('components.askAgent.ask_the_agent')] : []), ...(undo ? [UNDO()] : []), OPEN()])
    })
  }

  it('an ended row says why, naming the memory that was restored', async () => {
    const reasons = ['source_gone', 'source_unavailable', 'source_restored', 'restored', 'disk_full', 'repeated_error', 'provider_active', 'target_unavailable', 'bot_deleted'] as const
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(...reasons.map((reason, i) => view({ job_id: String(i).repeat(32), ...ended, reason, actions: ['undo'] }))))
    renderWithProviders(<Harness />)
    const why: Record<string, [string, object]> = {
      source_gone: ['copy_reason_unreadable', { store: 'reviewer' }], source_unavailable: ['copy_reason_unreadable', { store: 'reviewer' }],
      source_restored: ['copy_reason_restored', { store: 'reviewer' }], restored: ['copy_reason_restored', { store: 'juniper' }],
      disk_full: ['copy_reason_disk_full', {}], repeated_error: ['copy_reason_repeated_error', {}],
      provider_active: ['copy_reason_provider_active', { target: 'juniper' }],
      target_unavailable: ['copy_reason_unreadable', { store: 'juniper' }], bot_deleted: ['copy_reason_bot_deleted', { target: 'juniper' }],
    }
    for (const [i, reason] of reasons.entries()) {
      const row = await rowOf(String(i).repeat(32))
      const [key, params] = why[reason]
      expect(within(row).getByText(tx(key, params))).toBeVisible()
    }
  })

  it('once an Undo has begun the row shows the undo only: not the copy line, its notice or why it ended', async () => {
    const copied = { copy_reason: 'source_unavailable' as const, checked: 4, span: 10, percent: 40, deleted: 3, failed: 2 }
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(
      view({ job_id: 'a'.repeat(32), phase: 'undone', state: 'undone', ...copied, undo: { ...LEFT0, forgot: 4 } }),
      view({ job_id: 'b'.repeat(32), phase: 'undoing', state: 'undoing', ...copied, undo: { ...LEFT0, forgot: 1, left: 3 } }),
    ))
    renderWithProviders(<Harness />)
    for (const [id, undone] of [['a', 4], ['b', 1]] as const) {
      const row = await rowOf(id.repeat(32))
      expect(within(row).getByText(n('copy_undone', undone))).toBeVisible()
      expect(within(row).getByText(tx('copy_job_title', PAIR))).toBeVisible()
      expect(within(row).queryByText(n('copy_copied', 5))).toBeNull()
      expect(within(row).queryByText(n('copy_deleted_source', 3))).toBeNull()
      expect(within(row).queryByText(tx('copy_failed_rows', { count: 2, formatted: '2' }))).toBeNull()
      expect(within(row).queryByText(tx('copy_reason_unreadable', { store: 'reviewer' }))).toBeNull()
    }
  })

  it('failed rows and unchecked copies each get a notice that counts only them, and none at zero', async () => {
    const failed = (count: number) => tx('copy_failed_rows', { count, formatted: String(count) })
    const unchecked = (count: number) => tx('copy_unchecked_rows', { count, formatted: String(count) })
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(
      // 3 forgotten at the source and 2 failed: "Deleted at source 3", and the notice says 2.
      doneView({ job_id: 'a'.repeat(32), deleted: 3, failed: 2 }),
      // An undo that kept 4 changed copies and could not check 1: the notice says 1.
      doneView({ job_id: 'b'.repeat(32), phase: 'undone', state: 'undone', undo: { forgot: 2, kept: 4, absent: 0, unchecked: 1, left: 0 } }),
      // Forgotten and kept rows only: no notice.
      doneView({ job_id: 'c'.repeat(32), phase: 'undone', state: 'undone', deleted: 3, undo: { forgot: 2, kept: 4, absent: 0, unchecked: 0, left: 0 } }),
      // Still copying: the copy may still reach them, so no notice yet.
      view({ job_id: 'd'.repeat(32), failed: 2 }),
    ))
    renderWithProviders(<Harness />)
    const copy = await rowOf('a'.repeat(32))
    expect(within(copy).getByText(n('copy_deleted_source', 3))).toBeVisible()
    expect(within(copy).getByText(failed(2)).closest('[role="alert"]')).not.toBeNull()
    expect(within(copy).getByRole('button', { name: /Ask the agent/ })).toBeVisible()
    const undo = await rowOf('b'.repeat(32))
    expect(within(undo).getByText(n('copy_kept_changed', 4, { store: 'juniper' }))).toBeVisible()
    expect(within(undo).getByText(unchecked(1)).closest('[role="alert"]')).not.toBeNull()
    const none = await rowOf('c'.repeat(32))
    expect(within(none).queryByRole('alert')).toBeNull()
    expect(within(await rowOf('d'.repeat(32))).queryByText(failed(2))).toBeNull()
  })

  it('the unchecked-copies notice, which asks for Undo again, shows only while the row offers Undo', async () => {
    const unchecked = tx('copy_unchecked_rows', { count: 1, formatted: '1' })
    const undone = { phase: 'undone', state: 'undone', undo: { forgot: 2, kept: 0, absent: 0, unchecked: 1, left: 0 } } as const
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(
      doneView({ job_id: 'a'.repeat(32), ...undone, actions: ['undo'] }),
      doneView({ job_id: 'b'.repeat(32), ...undone, actions: [], blocked: 'provider_active' }),
      doneView({ job_id: 'c'.repeat(32), ...undone, actions: [], pair_busy: true }),
    ))
    renderWithProviders(<Harness />)
    const offered = await rowOf('a'.repeat(32))
    expect(within(offered).getByText(unchecked)).toBeVisible()
    expect(buttons(offered)).toContain(UNDO())
    for (const id of ['b', 'c']) {
      const row = await rowOf(id.repeat(32))
      expect(buttons(row)).not.toContain(UNDO())
      expect(within(row).queryByText(unchecked)).toBeNull()
    }
  })

  it('a finished row whose Undo is off says why, and says nothing when there is nothing to undo', async () => {
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(
      doneView({ job_id: 'a'.repeat(32), actions: [], blocked: 'provider_active' }),
      doneView({ job_id: 'b'.repeat(32), actions: [], pair_busy: true }),
      doneView({ job_id: 'c'.repeat(32), actions: [], blocked: 'target_unavailable' }),
      // Only rows that were already there: nothing to undo, so no line about Undo.
      doneView({ job_id: 'd'.repeat(32), actions: [], copied: 0, existing: 12, pair_busy: true, undo: LEFT0 }),
    ))
    renderWithProviders(<Harness />)
    const provider = await rowOf('a'.repeat(32))
    expect(within(provider).getByText(tx('copy_undo_off', { target: 'juniper' }))).toBeVisible()
    expect(buttons(provider)).toEqual([])
    const busy = await rowOf('b'.repeat(32))
    expect(within(busy).getByText(tx('copy_busy', { store: 'juniper' }))).toBeVisible()
    expect(buttons(busy)).toEqual([])
    expect(within(await rowOf('c'.repeat(32))).getByText(tx('copy_undo_off', { target: 'juniper' }))).toBeVisible()
    const nothing = await rowOf('d'.repeat(32))
    expect(within(nothing).queryByText(tx('copy_busy', { store: 'juniper' }))).toBeNull()
  })

  it('Open goes to the target’s memory page, and is not offered on that page itself', async () => {
    const done = doneView()
    api.memoryCopyJobs.mockResolvedValue({ jobs: [done], epoch: EPOCH })
    api.memoryCopyJobsOutgoing.mockResolvedValue(out())
    const own = renderWithProviders(<Harness source="member-juniper" open={vi.fn()} />)
    expect(buttons(await rowOf())).toEqual([UNDO()])
    own.unmount()

    const open = vi.fn()
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(done))
    renderWithProviders(<Harness open={open} />)
    fireEvent.click(within(await rowOf()).getByRole('button', { name: OPEN() }))
    expect(open).toHaveBeenCalledWith('member-juniper')
  })

  it('a copy into a deleted bot’s kept memory shows on the page it came from, by that bot’s name, with why Undo is off', async () => {
    // The server lists it with the name the bot last showed and no action; no Open,
    // since a deleted bot's memory has no page.
    const running = view({ job_id: 'a'.repeat(32), target_store: 'member-gone', ...ended, reason: 'bot_deleted', actions: [], blocked: 'bot_deleted' })
    const done = doneView({ target_store: 'member-gone', actions: [], blocked: 'bot_deleted' })
    api.memoryCopyJobsOutgoing.mockResolvedValue({ store: STORE, targets: [{ store: 'member-gone', name: 'Rowan', jobs: [running, done] }] })
    renderWithProviders(<Harness open={vi.fn()} />)
    const endedRow = await rowOf('a'.repeat(32))
    expect(within(endedRow).getByText(tx('copy_job_title', { source: 'reviewer', target: 'Rowan' }))).toBeVisible()
    expect(within(endedRow).getByText(tx('copy_reason_bot_deleted', { target: 'Rowan' }))).toBeVisible()
    expect(buttons(endedRow)).toEqual([])
    const finished = await rowOf()
    expect(within(finished).getByText(tx('copy_reason_bot_deleted', { target: 'Rowan' }))).toBeVisible()
    expect(buttons(finished)).toEqual([])
  })

  it('keeps a finished copy with each count that is not zero, and what its undo did', async () => {
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(
      doneView({ job_id: 'a'.repeat(32), copied: 6, existing: 2, kept_own: 1, deleted: 1, failed: 3, seq: 1, undo: { ...LEFT0, left: 6 } }),
      doneView({ job_id: 'b'.repeat(32), copied: 6, existing: 0, undo: { ...LEFT0, left: 6 } }),
      view({ phase: 'undone', state: 'undone', actions: ['undo'], checked: 5, span: 5, percent: 100, copied: 5, undo: { forgot: 2, kept: 1, absent: 1, unchecked: 1, left: 0 } }),
    ))
    renderWithProviders(<Harness />)
    const done = await rowOf('a'.repeat(32))
    for (const line of [n('copy_copied', 6), n('copy_existing', 2), n('copy_kept_own', 1, { store: 'juniper' }), n('copy_deleted_source', 1)]) {
      expect(within(done).getByText(line)).toBeVisible()
    }
    // The 3 failed rows get their notice, whose Ask the agent comes before Undo.
    expect(within(done).getByText(tx('copy_failed_rows', { count: 3, formatted: '3' }))).toBeVisible()
    expect(buttons(done).slice(-1)).toEqual([UNDO()])
    // Copied always shows; the other counts only when not zero.
    const plain = await rowOf('b'.repeat(32))
    expect(within(plain).queryByText(n('copy_existing', 0))).toBeNull()
    expect(within(plain).queryByText(n('copy_deleted_source', 0))).toBeNull()
    const undone = await rowOf()
    for (const line of [n('copy_undone', 3), n('copy_kept_changed', 1, { store: 'juniper' })]) {
      expect(within(undone).getByText(line)).toBeVisible()
    }
    // Copies the undo could not check can be tried again.
    // The copy it could not check gets its notice (with Ask the agent) above Undo.
    expect(within(undone).getByText(tx('copy_unchecked_rows', { count: 1, formatted: '1' }))).toBeVisible()
    expect(buttons(undone).slice(-1)).toEqual([UNDO()])
  })
})

describe('each press sends one decision', () => {
  it('Undo names the run and epoch shown, also while the copy runs', async () => {
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(view({ actions: ['undo'], version: 11, run: 1 })))
    api.memoryCopyJobUndo.mockImplementation(async () => listed(view({ phase: 'undone', state: 'undone', actions: [], run: 2, revision: 11, undo: { ...LEFT0, forgot: 5 } })))
    renderWithProviders(<Harness />)
    fireEvent.click(within(await rowOf()).getByRole('button', { name: UNDO() }))
    await waitFor(() => expect(api.memoryCopyJobUndo).toHaveBeenCalledWith(expect.objectContaining({ job_id: ID, run: 1, store_epoch: EPOCH })))
    expect(await screen.findByText(n('copy_undone', 5))).toBeVisible()
  })

  it('an Undo another tab already began says the page was out of date', async () => {
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(doneView({ run: 1 })))
    api.memoryCopyJobUndo.mockResolvedValue(reply(doneView({ run: 3, revision: 12 }), true))
    renderWithProviders(<Harness />)
    fireEvent.click(within(await rowOf()).getByRole('button', { name: UNDO() }))
    const line = await screen.findByText(tx('copy_err_reload'))
    expect(line).toBeVisible()
    // A pressed Undo that did not start: an alert, with the agent as a way forward.
    expect(line.closest('[role="alert"]')).not.toBeNull()
  })

  it('a stale Undo that carries why Undo is off says that, not "out of date"', async () => {
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(doneView()))
    const off = doneView({ revision: 12, actions: [], blocked: 'provider_active' })
    api.memoryCopyJobUndo.mockImplementation(async () => { api.memoryCopyJobsOutgoing.mockResolvedValue(out(off)); return reply(off, true) })
    renderWithProviders(<Harness />)
    fireEvent.click(within(await rowOf()).getByRole('button', { name: UNDO() }))
    expect(await screen.findByText(tx('copy_undo_off', { target: 'juniper' }))).toBeVisible()
    expect(screen.queryByText(tx('copy_err_reload'))).toBeNull()
  })

  it('an Undo whose first reply was lost reads its own undo, not the stale line', async () => {
    const undoing = view({ phase: 'undoing', state: 'undoing', run: 2, version: 10, revision: 12, undo: { forgot: 2, kept: 0, absent: 0, unchecked: 0, left: 3 } })
    api.memoryCopyJobsOutgoing.mockResolvedValueOnce(out(doneView()))
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(undoing))
    api.memoryCopyJobUndo.mockRejectedValueOnce(NO_REPLY()).mockResolvedValue(reply(undoing, true))
    renderWithProviders(<Harness />)
    fireEvent.click(within(await rowOf()).getByRole('button', { name: UNDO() }))
    expect(await screen.findByText(n('copy_undone', 2))).toBeVisible()
    expect(api.memoryCopyJobUndo).toHaveBeenCalledTimes(2)
    expect(screen.queryByText(tx('copy_err_reload'))).toBeNull()
  })

  it('an Undo refused because the memory was restored re-renders the row from its current view', async () => {
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(doneView()))
    const current = doneView({ revision: 9, store_epoch: 'd'.repeat(32) })
    api.memoryCopyJobUndo.mockImplementation(async () => {
      api.memoryCopyJobsOutgoing.mockResolvedValue(out(current))
      throw refused('copy_epoch_changed', { store: 'member-juniper', job: current, epoch: 'd'.repeat(32) })
    })
    renderWithProviders(<Harness />)
    fireEvent.click(within(await rowOf()).getByRole('button', { name: UNDO() }))
    expect(await screen.findByText(tx('copy_err_reload'))).toBeVisible()
    expect(api.memoryCopyJobUndo).toHaveBeenCalledTimes(1)
  })

  it('an Undo refused because another copy of the pair runs says to undo when it finishes', async () => {
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(doneView()))
    api.memoryCopyJobUndo.mockRejectedValue(refused('copy_job_unfinished', { job: view({ job_id: 'b'.repeat(32) }) }))
    renderWithProviders(<Harness />)
    fireEvent.click(within(await rowOf()).getByRole('button', { name: UNDO() }))
    expect(await screen.findByText(tx('copy_busy', { store: 'juniper' }))).toBeVisible()
  })

  it('a press the scheduler would stop names a provider, and asks to try later for a moment’s gap', async () => {
    let start: Start | undefined
    const notAllowed = (reason: string) => Object.assign(new Error('x'), { status: 409, body: JSON.stringify({ code: 'copy_not_allowed', reason, store: 'member-juniper' }) })
    api.memoryCopyJobStart.mockRejectedValue(notAllowed('provider_active'))
    renderWithProviders(<Harness onStart={s => { start = s }} />)
    await waitFor(() => expect(start).toBeDefined())
    act(() => { start!(JUNIPER, { items: [{ kind: 'fact', id: 'k' }] } as never) })
    expect(await screen.findByText(tx('copy_provider_busy'))).toBeVisible()
    api.memoryCopyJobStart.mockRejectedValue(notAllowed('target_unavailable'))
    act(() => { start!(JUNIPER, { items: [{ kind: 'fact', id: 'k' }] } as never) })
    expect(await screen.findByText(tx('copy_err_try_later'))).toBeVisible()
  })

  it('a refused press says why, in the row, never naming a store by its id', async () => {
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(doneView()))
    api.memoryCopyJobUndo.mockRejectedValue(Object.assign(new Error('x'), { status: 503, body: JSON.stringify({ code: 'store_unavailable', store: 'member-juniper' }) }))
    renderWithProviders(<Harness />)
    fireEvent.click(within(await rowOf()).getByRole('button', { name: UNDO() }))
    expect(await screen.findByText(tx('copy_err_try_later'))).toBeVisible()
    expect(screen.queryByText(/member-/)).toBeNull()
  })
})

describe('the bar and the counts move only with the server’s numbers', () => {
  const nowOf = (row: HTMLElement) => barOf(row)?.getAttribute('aria-valuenow')

  it('never shows full before done', async () => {
    expect(barValue(4000, 12000)).toBe(33)
    expect(barValue(12000, 12000)).toBe(99)
    expect(barValue(0, 0)).toBe(0)
    // The last step has read everything, but the server has not said done yet.
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(view({ checked: 12, percent: 100 })))
    renderWithProviders(<Harness />)
    const row = await rowOf()
    expect(nowOf(row)).toBe('99')
  })

  it('a copying and an undoing row carry a determinate bar with the counts; finished rows carry none', async () => {
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(
      view({ job_id: 'a'.repeat(32), seq: 1, checked: 4000, span: 12000, percent: 33, copied: 3900, existing: 100 }),
      view({ job_id: 'b'.repeat(32), seq: 3, phase: 'undoing', state: 'undoing', undo: { forgot: 6, kept: 2, absent: 0, unchecked: 0, left: 8 } }),
      doneView({ job_id: 'c'.repeat(32), seq: 4 }),
      view({ job_id: 'd'.repeat(32), seq: 5, phase: 'undone', state: 'undone', undo: { ...LEFT0, forgot: 5 } }),
      view({ job_id: 'e'.repeat(32), seq: 6, phase: 'ended', state: 'ended', reason: 'source_gone' }),
    ))
    renderWithProviders(<Harness />)
    const copying = await rowOf('a'.repeat(32))
    expect(nowOf(copying)).toBe('33')
    expect(within(copying).getByText(n('copy_copied', '3,900'))).toBeVisible()
    expect(within(copying).getByText(n('copy_existing', 100))).toBeVisible()
    const undoing = await rowOf('b'.repeat(32))
    expect(nowOf(undoing)).toBe('50')
    // Removed and kept, as the payload holds them.
    expect(within(undoing).getByText(n('copy_undone', 6))).toBeVisible()
    expect(within(undoing).getByText(n('copy_kept_changed', 2, { store: 'juniper' }))).toBeVisible()
    for (const id of ['c', 'd', 'e']) expect(barOf(await rowOf(id.repeat(32)))).toBeNull()
    // The counts are not a live region that announces every poll.
    expect(copying.closest('[aria-live]')).toBeNull()
  })

  it('the bar is indeterminate while Start has not answered, and shows the whole track under reduced motion', async () => {
    let finish: (value: unknown) => void = () => {}
    api.memoryCopyJobStart.mockImplementation(() => new Promise(resolve => { finish = resolve }))
    let start: Start = async () => {}
    renderWithProviders(<Harness onStart={s => { start = s }} />)
    act(() => { void start(JUNIPER, { selection: SELECTION, count: 12 }) })
    const bar = await screen.findByRole('progressbar')
    expect(bar).not.toHaveAttribute('aria-valuenow')
    // The sweep does not run under reduced motion; a still quarter bar would read as 25 %.
    expect((bar.firstElementChild as HTMLElement).className).toMatch(/motion-reduce:w-full/)
    await act(async () => { finish(listed(view())) })
  })

  it('the counts and the bar change when a read brings new numbers, and not between reads', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(view({ checked: 3000, span: 12000, percent: 25, copied: 2970, existing: 30 })))
    renderWithProviders(<Harness />)
    const row = await rowOf()
    expect(nowOf(row)).toBe('25')
    const before = row.textContent
    await act(async () => { await vi.advanceTimersByTimeAsync(WATCH_MS / 2) })
    expect(row.textContent).toBe(before)
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(view({ checked: 6000, span: 12000, percent: 50, copied: 5900, existing: 100, revision: 5 })))
    await act(async () => { await vi.advanceTimersByTimeAsync(WATCH_MS) })
    await waitFor(() => expect(nowOf(row)).toBe('50'))
    expect(within(row).getByText(n('copy_copied', '5,900'))).toBeVisible()
  })
})

describe('both pages, and reading again', () => {
  it('shows the same row on the bot’s page and on the page it was copied from', async () => {
    const job = view()
    api.memoryCopyJobs.mockResolvedValue({ store: 'member-juniper', jobs: [job] })
    api.memoryCopyJobsOutgoing.mockImplementation(async (from: string) => from === STORE ? out(job) : { store: from, targets: [] })
    const target = renderWithProviders(<Harness source="member-juniper" />)
    const there = await rowOf()
    const seen = [within(there).getByText(n('copy_copied', 5)).textContent, buttons(there)]
    target.unmount()
    renderWithProviders(<Harness source={STORE} />)
    const here = await rowOf()
    expect([within(here).getByText(n('copy_copied', 5)).textContent, buttons(here)]).toEqual(seen)
    expect(api.memoryCopyJobs).toHaveBeenCalledWith('member-juniper')
    expect(api.memoryCopyJobsOutgoing).toHaveBeenCalledWith(STORE)
  })

  it('reads again every two seconds only while a row is being worked on, and the target once it stops', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(view()))
    const onCopied = vi.fn()
    renderWithProviders(<Harness onCopied={onCopied} />)
    await rowOf()
    const reads = api.memoryCopyJobsOutgoing.mock.calls.length
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(doneView({ copied: 12, revision: 9 })))
    await act(async () => { await vi.advanceTimersByTimeAsync(WATCH_MS + 50) })
    expect(await screen.findByText(n('copy_copied', 12))).toBeVisible()
    expect(api.memoryCopyJobsOutgoing.mock.calls.length).toBe(reads + 1)
    await waitFor(() => expect(onCopied).toHaveBeenCalled())
    await act(async () => { await vi.advanceTimersByTimeAsync(WATCH_MS * 3) })
    expect(api.memoryCopyJobsOutgoing.mock.calls.length).toBe(reads + 1)
  })

  it('an idle target page picks up a copy another browser started within the idle refresh', async () => {
    // No row is active, so the fast poll is off; the slow idle read still runs.
    // Driven by fake timers: 20 s never pass on the wall clock.
    vi.useFakeTimers({ shouldAdvanceTime: true })
    api.memoryCopyJobs.mockResolvedValue({ jobs: [] })
    api.memoryCopyJobsOutgoing.mockResolvedValue(out())
    renderWithProviders(<Harness source="member-juniper" />)
    await waitFor(() => expect(api.memoryCopyJobs).toHaveBeenCalledWith('member-juniper'))
    expect(document.querySelector(`[data-copy-job="${ID}"]`)).toBeNull()
    // Another browser starts a copy into juniper; this page sent nothing.
    api.memoryCopyJobs.mockResolvedValue({ jobs: [view()] })
    await act(async () => { await vi.advanceTimersByTimeAsync(30_000) })
    const row = await rowOf()
    expect(buttons(row)).toEqual([])
    expect(api.memoryCopyJobStart).not.toHaveBeenCalled()
  })

  it('says a failed read failed instead of showing no copies, and Retry reads again', async () => {
    api.memoryCopyJobsOutgoing.mockRejectedValue(Object.assign(new Error('down'), { status: 503 }))
    renderWithProviders(<Harness />)
    expect(await screen.findByText(tx('copy_err_try_later'))).toBeVisible()
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(view()))
    fireEvent.click(screen.getByRole('button', { name: tx('memoryV2.retry_read') }))
    expect(await screen.findByText(n('copy_copied', 5))).toBeVisible()
  })

  it('says the copies could not be read when one bot holding them could not be read', async () => {
    api.memoryCopyJobsOutgoing.mockResolvedValue({ store: STORE, targets: [{ store: 'member-juniper', jobs: [], error: 'store_unavailable' }] })
    renderWithProviders(<Harness />)
    expect(await screen.findByText(tx('copy_err_try_later'))).toBeVisible()
  })
})

describe('store names', () => {
  const named = STORES.map(row => ({ ...row, owner_display_name: ({ reviewer: 'Rita', juniper: 'June' } as Record<string, string>)[row.owner_member] ?? '' }))

  it('names each memory by its bot’s display name, and a removed source as the source memory', async () => {
    api.memoryStores.mockResolvedValue({ stores: named, active: 'default' })
    api.memoryCopyJobs.mockResolvedValue({ store: 'member-juniper', jobs: [view(), view({ job_id: 'c'.repeat(32), source_store: 'member-gone', seq: 1 })] })
    renderWithProviders(<Harness source="member-juniper" />)
    expect(within(await rowOf()).getByText(tx('copy_job_title', { source: 'Rita', target: 'June' }))).toBeVisible()
    expect(within(await rowOf('c'.repeat(32))).getByText(tx('copy_job_title', { source: tx('copy_source_memory'), target: 'June' }))).toBeVisible()
    expect(screen.queryByText(/member-|juniper|reviewer/)).toBeNull()
  })
})

describe('a person can close every notice on the copy block', () => {
  const CLOSE = () => tx('components.errorNotice.dismiss')
  const failed = (count: number) => tx('copy_failed_rows', { count, formatted: String(count) })
  const unchecked = (count: number) => tx('copy_unchecked_rows', { count, formatted: String(count) })
  const closeIn = (row: HTMLElement, line: string) => {
    const notice = within(row).getByText(line).closest('[role="alert"]') as HTMLElement
    fireEvent.click(within(notice).getByRole('button', { name: CLOSE() }))
  }

  /** The lists are read again: the idle refresh. */
  const reread = async () => { await act(async () => { await vi.advanceTimersByTimeAsync(25_000) }) }

  it('failed rows: closing hides it, more failures bring it back, and Undo stays', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(doneView({ failed: 2 })))
    renderWithProviders(<Harness />)
    closeIn(await rowOf(), failed(2))
    expect(screen.queryByText(failed(2))).toBeNull()
    expect(buttons(await rowOf())).toEqual([UNDO()])
    await reread()
    expect(screen.queryByText(failed(2))).toBeNull()
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(doneView({ failed: 3, revision: 9 })))
    await reread()
    expect(await screen.findByText(failed(3))).toBeVisible()
  })

  it('unchecked copies: closing hides it, and a new Undo run brings it back', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const undone = (run: number, count: number) => doneView({ phase: 'undone', state: 'undone', run, revision: run, undo: { forgot: 2, kept: 0, absent: 0, unchecked: count, left: 0 } })
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(undone(2, 1)))
    renderWithProviders(<Harness />)
    closeIn(await rowOf(), unchecked(1))
    expect(screen.queryByText(unchecked(1))).toBeNull()
    // Undo again is still offered for the copy it could not check.
    expect(buttons(await rowOf())).toEqual([UNDO()])
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(undone(3, 1)))
    await reread()
    expect(await screen.findByText(unchecked(1))).toBeVisible()
  })

  it('why a copy stopped: closing hides it, and Undo stays', async () => {
    const line = tx('copy_reason_disk_full')
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(view({ phase: 'ended', state: 'ended', reason: 'disk_full', actions: ['undo'] })))
    renderWithProviders(<Harness />)
    closeIn(await rowOf(), line)
    expect(screen.queryByText(line)).toBeNull()
    expect(buttons(await rowOf())).toEqual([UNDO()])
  })

  it('a closed read failure stays closed through polls that still fail, and comes back after one that works', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    // The route answers, but one target could not be read: a failed read all the same.
    const partial = { store: STORE, targets: [{ store: 'member-juniper', jobs: [], error: 'store_unavailable' }] }
    api.memoryCopyJobsOutgoing.mockResolvedValue(partial)
    renderWithProviders(<Harness />)
    const notice = (await screen.findByText(tx('copy_err_try_later'))).closest('[role="status"]') as HTMLElement
    fireEvent.click(within(notice).getByRole('button', { name: CLOSE() }))
    await reread()
    await reread()
    expect(screen.queryByText(tx('copy_err_try_later'))).toBeNull()
    api.memoryCopyJobsOutgoing.mockResolvedValue(out())
    await reread()
    api.memoryCopyJobsOutgoing.mockResolvedValue(partial)
    await reread()
    expect(await screen.findByText(tx('copy_err_try_later'))).toBeVisible()
  })

  it('no reply to Copy: closing drops the press, and a new press can still be sent', async () => {
    api.memoryCopyJobStart.mockRejectedValue(NO_REPLY())
    let start: Start = async () => {}
    renderWithProviders(<Harness onStart={s => { start = s }} />)
    await act(async () => { await start(JUNIPER, { selection: SELECTION, count: 12 }) })
    const notice = screen.getByText(tx('copy_uncertain')).closest('[role="alert"]') as HTMLElement
    fireEvent.click(within(notice).getByRole('button', { name: CLOSE() }))
    expect(screen.queryByText(tx('copy_uncertain'))).toBeNull()
    const sent = api.memoryCopyJobStart.mock.calls.length
    api.memoryCopyJobStart.mockImplementation(async () => listed(view()))
    await act(async () => { await start(JUNIPER, { selection: SELECTION, count: 12 }) })
    expect(api.memoryCopyJobStart.mock.calls.length).toBe(sent + 1)
    expect(api.memoryCopyJobStart.mock.calls[sent][2]).not.toBe(api.memoryCopyJobStart.mock.calls[0][2])
    expect(await screen.findByText(n('copy_copied', 5))).toBeVisible()
  })

  it('a press refused because a copy runs, a stale Undo and a failed read can each be closed', async () => {
    const running = view()
    api.memoryCopyJobStart.mockRejectedValue(refused('copy_job_unfinished', { job: running }))
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(running))
    let start: Start = async () => {}
    const first = renderWithProviders(<Harness onStart={s => { start = s }} />)
    await act(async () => { await start(JUNIPER, { selection: SELECTION, count: 20 }) })
    const busy = (await screen.findByText(tx('copy_busy', { store: 'juniper' }))).closest('[role="alert"]') as HTMLElement
    fireEvent.click(within(busy).getByRole('button', { name: CLOSE() }))
    expect(screen.queryByText(tx('copy_busy', { store: 'juniper' }))).toBeNull()
    first.unmount()

    api.memoryCopyJobsOutgoing.mockResolvedValue(out(doneView({ run: 1 })))
    api.memoryCopyJobUndo.mockResolvedValue(reply(doneView({ run: 3, revision: 12 }), true))
    const second = renderWithProviders(<Harness />)
    fireEvent.click(within(await rowOf()).getByRole('button', { name: UNDO() }))
    closeIn(await rowOf(), await screen.findByText(tx('copy_err_reload')).then(el => el.textContent ?? ''))
    expect(screen.queryByText(tx('copy_err_reload'))).toBeNull()
    expect(buttons(await rowOf())).toEqual([UNDO()])
    second.unmount()

    api.memoryCopyJobsOutgoing.mockRejectedValue(Object.assign(new Error('down'), { status: 503 }))
    renderWithProviders(<Harness />)
    const read = (await screen.findByText(tx('copy_err_try_later'))).closest('[role="status"]') as HTMLElement
    fireEvent.click(within(read).getByRole('button', { name: CLOSE() }))
    expect(screen.queryByText(tx('copy_err_try_later'))).toBeNull()
  })
})

describe('a page view shows the copies it saw run, until they are closed or the page is left', () => {
  const CLOSE = () => tx('components.errorNotice.dismiss')
  /** The row's own close control, in its top line (a notice's is lower down). */
  const rowClose = (row: HTMLElement) => within(row.firstElementChild as HTMLElement).queryByRole('button', { name: CLOSE() })
  const reread = async () => { await act(async () => { await vi.advanceTimersByTimeAsync(WATCH_MS + 50) }) }

  it('a copy seen running stays once it ends, with a close control; reopening the page shows it no more', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(view()))
    const first = renderWithProviders(<Harness saw={[]} />)
    const running = await rowOf()
    expect(rowClose(running)).toBeNull()
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(doneView({ revision: 9 })))
    await reread()
    expect(await screen.findByText(n('copy_copied', 5))).toBeVisible()
    expect(rowClose(await rowOf())).not.toBeNull()
    first.unmount()
    renderWithProviders(<Harness saw={[]} />)
    await waitFor(() => expect(api.memoryCopyJobsOutgoing.mock.calls.length).toBeGreaterThan(2))
    await reread()
    expect(document.querySelector(`[data-copy-job="${ID}"]`)).toBeNull()
  })

  it('a copy or an undo still running is shown when the page opens, without a close control', async () => {
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(
      view({ job_id: 'a'.repeat(32) }),
      view({ job_id: 'b'.repeat(32), phase: 'undoing', state: 'undoing' }),
      doneView({ job_id: 'c'.repeat(32) }),
    ))
    renderWithProviders(<Harness saw={[]} />)
    for (const id of ['a', 'b']) expect(rowClose(await rowOf(id.repeat(32)))).toBeNull()
    expect(document.querySelector(`[data-copy-job="${'c'.repeat(32)}"]`)).toBeNull()
  })

  it('a copy this page started stays once it ends, even if no read saw it running', async () => {
    const done = doneView()
    api.memoryCopyJobStart.mockImplementation(async () => listed(done))
    let start: Start = async () => {}
    renderWithProviders(<Harness saw={[]} onStart={s => { start = s }} />)
    await act(async () => { await start(JUNIPER, { selection: SELECTION, count: 12 }) })
    expect(rowClose(await rowOf())).not.toBeNull()
  })

  it('two finished copies in one view show two rows, and each closes on its own', async () => {
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(doneView({ job_id: 'a'.repeat(32) }), doneView({ job_id: 'b'.repeat(32), started_at: '2026-12-02T11:00:00Z' })))
    renderWithProviders(<Harness />)
    fireEvent.click(rowClose(await rowOf('a'.repeat(32)))!)
    expect(document.querySelector(`[data-copy-job="${'a'.repeat(32)}"]`)).toBeNull()
    const other = await rowOf('b'.repeat(32))
    fireEvent.click(rowClose(other)!)
    expect(document.querySelector(`[data-copy-job="${'b'.repeat(32)}"]`)).toBeNull()
    // Closing sends nothing: the job and its copies are untouched.
    expect(api.memoryCopyJobUndo).not.toHaveBeenCalled()
  })

  it('the Memories and Graph tabs of one store share one view: a row closed in one stays closed in the other', async () => {
    api.memoryCopyJobsOutgoing.mockResolvedValue(out(doneView()))
    function Tabs({ tab }: { tab: 'list' | 'graph' }) {
      return <MemoryCopyView saw={[ID]}>{tab === 'list' ? <Copy key="list" source={STORE} /> : <Copy key="graph" source={STORE} />}</MemoryCopyView>
    }
    const page = renderWithProviders(<Tabs tab="list" />)
    fireEvent.click(rowClose(await rowOf())!)
    page.rerender(<Tabs tab="graph" />)
    await waitFor(() => expect(api.memoryCopyJobsOutgoing).toHaveBeenCalled())
    expect(document.querySelector(`[data-copy-job="${ID}"]`)).toBeNull()
  })
})
