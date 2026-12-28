// The header ⋮ → "Clean up empty folders" dialog.
//
// Pinned here:
// - it opens on a dry run and lists each removable folder by its full path
// - a cut-off folder or session path reads in full in the tip on keyboard
//   focus, never in a native title
// - the top-level box re-runs the dry run asking for top-level folders
// - Delete sends the real (non-dry) call with the same top-level choice and
//   the ids the preview showed
// - an archived-session count carries a readable label
// - a delete that kept some previewed folders stays open and says so
// - nothing to remove offers no Delete
// - on one folder's tree (folder ⋮ → "Close sessions and delete…") it lists
//   every open session in the tree from the whole slot list (a Bot's session
//   the sidebar hides included) with the live work their ✕ would ask about,
//   and sends their keys (the open chat last) with the previewed ids in ONE
//   request: the server closes them and deletes the folders. A session the
//   server could not close is named.
// - a channel's folder it keeps names Delete folder as the way to remove it
import { describe, it, expect, vi, afterEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor, cleanup } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { StrictMode, type ComponentProps } from 'react'
import FolderCleanupPanel, { folderPath } from '../pages/chat-sidebar/FolderCleanupPanel'
import { api } from '../api/client'
import dashboardReducer, { sseSlots } from '../store/dashboardSlice'
import chatReducer from '../store/chatSlice'
import { createTestStore } from './helpers'
import type { ChatFolder, ChatSlot, CronJob } from '../types'
import type { Slot } from '../pages/chat-sidebar/types'

const FOLDERS = [
  { id: 'a', name: 'oss', parent_id: null },
  { id: 'b', name: 'ci-blockers', parent_id: 'a' },
  { id: 'c', name: 'kirocrew-worker', parent_id: 'b' },
] as unknown as ChatFolder[]

type Props = Partial<ComponentProps<typeof FolderCleanupPanel>>

function mount(onClose = vi.fn(), props: Props = {}, state: { activeSlot?: string; strict?: boolean; jobs?: CronJob[]; slots?: Slot[] } = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  // The job list the dashboard has cached; the panel never fetches it.
  if (state.jobs) client.setQueryData(['cron-jobs'], state.jobs)
  // A fresh store per mount: a close leaves holds behind that must not reach the next test.
  const store = createTestStore({
    dashboard: { ...dashboardReducer(undefined, { type: '@@init' }), slots: (state.slots ?? []) as ChatSlot[] },
    chat: { ...chatReducer(undefined, { type: '@@init' }), activeSlot: state.activeSlot ?? null },
  })
  const tree = (
    <Provider store={store}>
      <QueryClientProvider client={client}>
        <FolderCleanupPanel folders={FOLDERS} onClose={onClose} {...props} />
      </QueryClientProvider>
    </Provider>
  )
  // `main.tsx` mounts the dashboard under StrictMode, which runs each effect's setup twice.
  render(state.strict ? <StrictMode>{tree}</StrictMode> : tree)
  return onClose
}

/** `mount`, handing back the store so a test can change the live slot list. */
function mountWithStore(props: Props, slots: Slot[]) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const store = createTestStore({
    dashboard: { ...dashboardReducer(undefined, { type: '@@init' }), slots: slots as ChatSlot[] },
    chat: { ...chatReducer(undefined, { type: '@@init' }), activeSlot: null },
  })
  render(
    <Provider store={store}>
      <QueryClientProvider client={client}>
        <FolderCleanupPanel folders={FOLDERS} onClose={vi.fn()} {...props} />
      </QueryClientProvider>
    </Provider>,
  )
  return store
}

/** The keys the real (non-dry) cleanup call asked the server to close. */
function closedKeys(spy: { mock: { calls: unknown[][] } }): string[][] {
  return spy.mock.calls
    .map(([opts]) => opts as { dryRun?: boolean; close?: string[] })
    .filter(opts => !opts.dryRun)
    .map(opts => opts.close ?? [])
}

afterEach(() => { cleanup(); vi.restoreAllMocks() })

describe('folderPath', () => {
  it('joins the parent chain and survives a cycle', () => {
    expect(folderPath(FOLDERS, 'c')).toBe('oss / ci-blockers / kirocrew-worker')
    const loop = [
      { id: 'x', name: 'x', parent_id: 'y' },
      { id: 'y', name: 'y', parent_id: 'x' },
    ] as unknown as ChatFolder[]
    expect(folderPath(loop, 'x')).toBe('y / x')
  })
})

describe('FolderCleanupPanel', () => {
  it('previews by full path, then deletes with the same scope', async () => {
    const spy = vi.spyOn(api, 'cleanupChatFolders').mockImplementation(async (opts) => (
      opts.dryRun ? { ids: ['b', 'c'], archived: { c: 2 } } : { deleted: ['b', 'c'] }
    ) as Awaited<ReturnType<typeof api.cleanupChatFolders>>)
    const onClose = mount()
    expect(await screen.findByText('oss / ci-blockers / kirocrew-worker')).toBeTruthy()
    // A dialog, not an inline sidebar panel.
    expect(screen.getByRole('dialog', { name: 'Clean up empty folders' })).toBeTruthy()
    expect(spy).toHaveBeenCalledWith({ dryRun: true, includeTopLevel: false })
    expect(screen.getByTestId('folder-cleanup-archived').getAttribute('aria-label')).toBe('2 archived sessions stay in Older Sessions')
    // The count reads as words, not a bare number beside a clock icon.
    expect(screen.getByTestId('folder-cleanup-archived').textContent).toBe('2 archived')
    // A truncated deep path can still be read in full: in the tip on keyboard
    // focus, never in a native title.
    const deep = screen.getByText('oss / ci-blockers / kirocrew-worker')
    expect(deep).toHaveAttribute('title', '')
    expect(deep).toHaveAttribute('tabindex', '0')
    fireEvent.focus(deep)
    expect(screen.getByRole('tooltip')).toHaveTextContent('oss / ci-blockers / kirocrew-worker')
    fireEvent.blur(deep)
    expect(screen.getByTestId('folder-cleanup-confirm').textContent).toBe('Delete 2 empty folders')

    fireEvent.click(screen.getByTestId('folder-cleanup-top-level'))
    await waitFor(() => expect(spy).toHaveBeenCalledWith({ dryRun: true, includeTopLevel: true }))
    await waitFor(() => expect((screen.getByTestId('folder-cleanup-confirm') as HTMLButtonElement).disabled).toBe(false))

    fireEvent.click(screen.getByTestId('folder-cleanup-confirm'))
    await waitFor(() => expect(spy).toHaveBeenCalledWith({ includeTopLevel: true, ids: ['b', 'c'] }))
    await waitFor(() => expect(onClose).toHaveBeenCalled())
  })

  it('stays open and says so when the server kept some previewed folders', async () => {
    let previews = 0
    vi.spyOn(api, 'cleanupChatFolders').mockImplementation(async (opts) => {
      if (!opts.dryRun) return { deleted: ['c'] } as Awaited<ReturnType<typeof api.cleanupChatFolders>>
      previews += 1
      return { ids: previews === 1 ? ['b', 'c'] : ['b'], archived: {} } as Awaited<ReturnType<typeof api.cleanupChatFolders>>
    })
    const onClose = mount()
    expect(await screen.findByText('oss / ci-blockers / kirocrew-worker')).toBeTruthy()
    fireEvent.click(screen.getByTestId('folder-cleanup-confirm'))
    expect(await screen.findByTestId('folder-cleanup-notice')).toBeTruthy()
    expect(screen.getByTestId('folder-cleanup-notice').textContent).toBe('Some folders were kept: they are no longer empty.')
    await waitFor(() => expect(screen.getByTestId('folder-cleanup-confirm').textContent).toBe('Delete 1 empty folder'))
    expect(onClose).not.toHaveBeenCalled()
  })

  it('offers no Delete when nothing is removable', async () => {
    vi.spyOn(api, 'cleanupChatFolders').mockResolvedValue(
      { ids: [], archived: {} } as Awaited<ReturnType<typeof api.cleanupChatFolders>>,
    )
    mount()
    expect(await screen.findByText('No empty folders to delete.')).toBeTruthy()
    expect(screen.queryByTestId('folder-cleanup-confirm')).toBeNull()
    expect(screen.queryByTestId('folder-cleanup-list')).toBeNull()
  })
})

describe('FolderCleanupPanel on one folder', () => {
  // oss (2 sub-folders) holds three sessions; `elsewhere` sits outside its tree.
  const SLOTS: Slot[] = [
    { key: 's1', title: 'Plan', running: true, folder_id: 'a' },
    { key: 's2', title: 'Fix', running: false, folder_id: 'b' },
    { key: 's3', title: 'Ship', running: false, folder_id: 'c' },
    { key: 'elsewhere', title: 'Other', running: false, folder_id: 'z' },
  ]
  type Cleanup = Awaited<ReturnType<typeof api.cleanupChatFolders>>

  it('sends each session\'s incarnation so the server never closes a replacement', async () => {
    const spy = vi.spyOn(api, 'cleanupChatFolders').mockImplementation(async (opts) => (
      opts.dryRun ? { ids: ['a'], archived: {} } : { deleted: ['a'], closed: ['s1'], stayed_open: [] }
    ) as Cleanup)
    mount(vi.fn(), { root: FOLDERS[0] }, { slots: [{ ...SLOTS[0], incarnation: 'inc-1' }, SLOTS[3]] as Slot[] })
    fireEvent.click(await screen.findByTestId('folder-cleanup-confirm'))
    await waitFor(() => expect(spy).toHaveBeenCalledWith(expect.objectContaining({ close: ['s1'], incarnations: { s1: 'inc-1' } })))
  })

  it('asks the server, in one request, to close every session in the tree and delete the previewed folders', async () => {
    const close = vi.spyOn(api, 'deleteChatSlot')
    const spy = vi.spyOn(api, 'cleanupChatFolders').mockImplementation(async (opts) => (
      opts.dryRun ? { ids: ['a', 'b', 'c'], archived: {} } : { deleted: ['a', 'b', 'c'], closed: ['s1', 's2', 's3'], stayed_open: [] }
    ) as Cleanup)
    const onClose = mount(vi.fn(), { root: FOLDERS[0] }, { slots: SLOTS })
    expect(await screen.findByText('oss / ci-blockers / kirocrew-worker')).toBeTruthy()
    expect(screen.getByRole('dialog', { name: 'Close sessions and delete oss' })).toBeTruthy()
    expect(spy).toHaveBeenCalledWith({ dryRun: true, includeTopLevel: false, root: 'a' })
    expect(screen.getByTestId('folder-cleanup-sessions').textContent).toContain('oss / ci-blockers / Fix')
    expect(screen.getByTestId('folder-cleanup-sessions').textContent).not.toContain('Other')
    // The running turn is named in the ✕ prompt's own words; idle rows say nothing.
    expect(screen.getAllByTestId('folder-cleanup-busy').map(n => n.textContent)).toEqual(['It is still working on a reply. Closing stops that reply.'])
    expect(screen.queryByTestId('folder-cleanup-top-level')).toBeNull()
    expect(screen.getByTestId('folder-cleanup-confirm').textContent).toBe('Close and delete')

    fireEvent.click(screen.getByTestId('folder-cleanup-confirm'))
    await waitFor(() => expect(spy).toHaveBeenCalledWith({ includeTopLevel: false, root: 'a', ids: ['a', 'b', 'c'], close: ['s1', 's2', 's3'], incarnations: {} }))
    // The dialog closes no session itself.
    expect(close).not.toHaveBeenCalled()
    await waitFor(() => expect(onClose).toHaveBeenCalled())
  })

  it('holds each close as this window\'s own while the request runs, and releases the ones that stayed open', async () => {
    let answer: (v: Cleanup) => void = () => undefined
    vi.spyOn(api, 'chatSlots').mockResolvedValue(SLOTS as unknown as Awaited<ReturnType<typeof api.chatSlots>>)
    vi.spyOn(api, 'cleanupChatFolders').mockImplementation((opts) => (
      opts.dryRun ? Promise.resolve({ ids: ['a', 'b', 'c'], archived: {} } as Cleanup) : new Promise(resolve => { answer = resolve })
    ))
    const store = mountWithStore({ root: FOLDERS[0] }, SLOTS)
    fireEvent.click(await screen.findByTestId('folder-cleanup-confirm'))
    // While the server closes them, a removal it pushes reads as this window's close.
    await waitFor(() => expect(Object.keys(store.getState().dashboard.closingSlots ?? {}).sort()).toEqual(['s1', 's2', 's3']))
    // In flight, as the row ✕'s DELETE holds it: list frames do not spend it.
    const inFlight = store.getState().dashboard.closingSlots ?? {}
    expect(Object.values(inFlight).every(h => h.inFlightUntil !== null && h.confirmedUntil === null)).toBe(true)
    act(() => { for (let i = 0; i < 5; i++) store.dispatch(sseSlots(SLOTS as ChatSlot[])) })
    expect(Object.keys(store.getState().dashboard.closingSlots ?? {}).sort()).toEqual(['s1', 's2', 's3'])
    await act(async () => { answer({ deleted: [], closed: ['s1', 's2'], stayed_open: ['s3'] } as Cleanup) })
    await waitFor(() => expect(Object.keys(store.getState().dashboard.closingSlots ?? {}).sort()).toEqual(['s1', 's2']))
    // The closed ones are now confirmed holds.
    expect(Object.values(store.getState().dashboard.closingSlots ?? {}).every(h => h.confirmedUntil !== null)).toBe(true)
  })

  it('keeps its holds alive past one in-flight deadline while a long close runs', async () => {
    let answer: (v: Cleanup) => void = () => undefined
    vi.spyOn(api, 'chatSlots').mockResolvedValue(SLOTS as unknown as Awaited<ReturnType<typeof api.chatSlots>>)
    vi.spyOn(api, 'cleanupChatFolders').mockImplementation((opts) => (
      opts.dryRun ? Promise.resolve({ ids: ['a', 'b', 'c'], archived: {} } as Cleanup) : new Promise(resolve => { answer = resolve })
    ))
    const store = mountWithStore({ root: FOLDERS[0] }, SLOTS)
    const confirm = await screen.findByTestId('folder-cleanup-confirm')
    const start = 1_800_000_000_000
    const now = vi.spyOn(Date, 'now').mockReturnValue(start)
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
      fireEvent.click(confirm)
      await waitFor(() => expect(Object.keys(store.getState().dashboard.closingSlots ?? {}).length).toBe(3))
      // 40 s later the first deadline (30 s) has passed; the keep-alive moved it.
      now.mockReturnValue(start + 40_000)
      act(() => { vi.advanceTimersByTime(40_000) })
      const holds = Object.values(store.getState().dashboard.closingSlots ?? {})
      expect(holds.every(h => (h.inFlightUntil ?? 0) > start + 40_000)).toBe(true)
      await act(async () => { answer({ deleted: [], closed: ['s1', 's2', 's3'], stayed_open: [] } as Cleanup) })
      // Answered: no more extensions.
      const confirmed = { ...store.getState().dashboard.closingSlots }
      act(() => { vi.advanceTimersByTime(30_000) })
      expect(store.getState().dashboard.closingSlots).toEqual(confirmed)
    } finally {
      vi.useRealTimers()
    }
  })

  it('names a session that stayed open by its title even after a close removed rows from the live list', async () => {
    let answer: (v: Cleanup) => void = () => undefined
    vi.spyOn(api, 'chatSlots').mockResolvedValue([SLOTS[3]] as unknown as Awaited<ReturnType<typeof api.chatSlots>>)
    vi.spyOn(api, 'cleanupChatFolders').mockImplementation((opts) => (
      opts.dryRun ? Promise.resolve({ ids: ['a', 'b', 'c'], archived: {} } as Cleanup) : new Promise(resolve => { answer = resolve })
    ))
    const store = mountWithStore({ root: FOLDERS[0] }, SLOTS)
    fireEvent.click(await screen.findByTestId('folder-cleanup-confirm'))
    await waitFor(() => expect(Object.keys(store.getState().dashboard.closingSlots ?? {}).length).toBe(3))
    // The server's pushes take the tree's rows out before the answer arrives.
    act(() => { store.dispatch(sseSlots([SLOTS[3]] as ChatSlot[])) })
    await act(async () => { answer({ deleted: [], closed: ['s1', 's2'], stayed_open: ['s3'] } as Cleanup) })
    expect((await screen.findByTestId('folder-cleanup-error')).textContent).toContain('Try again to close Ship.')
  })

  it('lists and closes a session the sidebar hides, such as a Bot worker filed in the tree', async () => {
    const spy = vi.spyOn(api, 'cleanupChatFolders').mockImplementation(async (opts) => (
      opts.dryRun ? { ids: ['a', 'b', 'c'], archived: {} } : { deleted: ['a', 'b', 'c'], closed: ['bot-w'], stayed_open: [] }
    ) as Cleanup)
    const slots = [{ key: 'bot-w', title: 'Step 3 fix', running: false, folder_id: 'c', mate_root: 'member-bug-resolve' }] as Slot[]
    mount(vi.fn(), { root: FOLDERS[0] }, { slots })
    expect((await screen.findByTestId('folder-cleanup-sessions')).textContent).toContain('oss / ci-blockers / kirocrew-worker / Step 3 fix')
    fireEvent.click(await screen.findByTestId('folder-cleanup-confirm'))
    await waitFor(() => expect(closedKeys(spy)).toEqual([['bot-w']]))
  })

  it('shows a cut-off session path in the tip on keyboard focus, never in a native title', async () => {
    vi.spyOn(api, 'cleanupChatFolders').mockResolvedValue({ ids: ['a', 'b', 'c'], archived: {} } as Cleanup)
    mount(vi.fn(), { root: FOLDERS[0] }, { slots: SLOTS })
    expect(await screen.findByText('oss / ci-blockers / kirocrew-worker')).toBeTruthy()
    const line = screen.getByText('oss / ci-blockers / Fix')
    expect(line).toHaveAttribute('title', '')
    expect(line).toHaveAttribute('tabindex', '0')
    fireEvent.focus(line)
    expect(screen.getByRole('tooltip')).toHaveTextContent('oss / ci-blockers / Fix')
    fireEvent.blur(line)
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('notes on a row the scheduled jobs that report to it (#45688)', async () => {
    vi.spyOn(api, 'cleanupChatFolders').mockImplementation(async (opts) => (
      opts.dryRun ? { ids: ['a', 'b', 'c'], archived: {} } : { deleted: ['a', 'b', 'c'] }
    ) as Cleanup)
    const jobs = [
      { id: 'j1', name: 'Morning digest', message: '', enabled: true, schedule: '', last_status: '', script: 'digest.py', session_key: 'dashboard:s2' },
      { id: 'j2', name: 'Paused', message: '', enabled: false, schedule: '', last_status: '', script: 'digest.py', session_key: 'dashboard:s3' },
    ] as CronJob[]
    mount(vi.fn(), { root: FOLDERS[0] }, { jobs, slots: SLOTS })
    expect(await screen.findByText('oss / ci-blockers / kirocrew-worker')).toBeTruthy()
    // s1's running turn as before; s2 names its job; s3's job is paused, so no note.
    expect(screen.getAllByTestId('folder-cleanup-busy').map(n => n.textContent)).toEqual([
      'It is still working on a reply. Closing stops that reply.',
      'The scheduled job “Morning digest” reports to this chat. While the chat is closed, its results arrive as notifications instead, until you reopen it.',
    ])
    // A note, not a gate: Close stays the panel's one confirmation.
    expect((screen.getByTestId('folder-cleanup-confirm') as HTMLButtonElement).disabled).toBe(false)
  })

  it('says a conductor in the tree closes its open workers with it, by the server count (#31629)', async () => {
    const read = vi.spyOn(api, 'chatSlotClosePreview').mockResolvedValue({ workers: 2 })
    vi.spyOn(api, 'cleanupChatFolders').mockImplementation(async (opts) => (
      opts.dryRun ? { ids: ['a'], archived: {} } : { deleted: ['a'] }
    ) as Cleanup)
    // The workers sit in no folder; their root is filed in the tree.
    const slots = [
      { key: 'cond', title: 'Conductor', running: false, folder_id: 'a', crew_mode_root: true },
      { key: 'w1', title: 'W1', running: false, crew_root: 'cond' },
      { key: 'w2', title: 'W2', running: false, crew_root: 'cond' },
    ] as Slot[]
    mount(vi.fn(), { root: FOLDERS[0] }, { slots })
    expect(await screen.findByText('oss / Conductor')).toBeTruthy()
    await waitFor(() => expect(screen.getAllByTestId('folder-cleanup-busy').map(n => n.textContent))
      .toEqual(['It has 2 open workers, which close with it.']))
    expect(read).toHaveBeenCalledWith('cond')
  })

  it('says workers close and holds Close while the worker count is still being read', async () => {
    let answer: (v: { workers: number }) => void = () => undefined
    vi.spyOn(api, 'chatSlotClosePreview').mockReturnValue(new Promise(resolve => { answer = resolve }))
    vi.spyOn(api, 'cleanupChatFolders').mockImplementation(async (opts) => (
      opts.dryRun ? { ids: ['a'], archived: {} } : { deleted: ['a'] }
    ) as Cleanup)
    const slots = [
      { key: 'cond', title: 'Conductor', running: false, folder_id: 'a', crew_mode_root: true },
      { key: 'w1', title: 'W1', running: false, crew_root: 'cond' },
    ] as Slot[]
    mount(vi.fn(), { root: FOLDERS[0] }, { slots })
    const confirm = await screen.findByTestId('folder-cleanup-confirm') as HTMLButtonElement
    expect(screen.getAllByTestId('folder-cleanup-busy').map(n => n.textContent))
      .toEqual(['It has open workers, which close with it.'])
    expect(confirm.disabled).toBe(true)
    await act(async () => { answer({ workers: 1 }) })
    await waitFor(() => expect(screen.getAllByTestId('folder-cleanup-busy').map(n => n.textContent))
      .toEqual(['It has 1 open worker, which closes with it.']))
    expect((screen.getByTestId('folder-cleanup-confirm') as HTMLButtonElement).disabled).toBe(false)
  })

  it('reads the count again when the conductor dispatches another worker', async () => {
    const read = vi.spyOn(api, 'chatSlotClosePreview')
      .mockResolvedValueOnce({ workers: 1 })
      .mockResolvedValueOnce({ workers: 2 })
    vi.spyOn(api, 'cleanupChatFolders').mockImplementation(async (opts) => (
      opts.dryRun ? { ids: ['a'], archived: {} } : { deleted: ['a'] }
    ) as Cleanup)
    const slots = [
      { key: 'cond', title: 'Conductor', running: false, folder_id: 'a', crew_mode_root: true },
      { key: 'w1', title: 'W1', running: false, crew_root: 'cond' },
    ] as Slot[]
    const store = mountWithStore({ root: FOLDERS[0] }, slots)
    await waitFor(() => expect(screen.getAllByTestId('folder-cleanup-busy').map(n => n.textContent))
      .toEqual(['It has 1 open worker, which closes with it.']))
    act(() => {
      store.dispatch(sseSlots([...slots, { key: 'w2', title: 'W2', running: false, crew_root: 'cond' }] as ChatSlot[]))
    })
    await waitFor(() => expect(screen.getAllByTestId('folder-cleanup-busy').map(n => n.textContent))
      .toEqual(['It has 2 open workers, which close with it.']))
    expect(read).toHaveBeenCalledTimes(2)
  })

  it('reads the count again on Close and holds the close when it changed (a handoff moves no stamp)', async () => {
    vi.spyOn(api, 'chatSlotClosePreview')
      .mockResolvedValueOnce({ workers: 0 })
      .mockResolvedValueOnce({ workers: 1 })
      .mockResolvedValue({ workers: 1 })
    const spy = vi.spyOn(api, 'cleanupChatFolders').mockImplementation(async (opts) => (
      opts.dryRun ? { ids: ['a'], archived: {} } : { deleted: ['a'] }
    ) as Cleanup)
    const slots = [
      { key: 'cond', title: 'Conductor', running: false, folder_id: 'a', crew_mode_root: true },
      { key: 'w1', title: 'W1', running: false, crew_root: 'cond' },
    ] as Slot[]
    mount(vi.fn(), { root: FOLDERS[0] }, { slots })
    const confirm = await screen.findByTestId('folder-cleanup-confirm') as HTMLButtonElement
    await waitFor(() => expect(confirm.disabled).toBe(false))
    expect(screen.queryAllByTestId('folder-cleanup-busy')).toEqual([])
    fireEvent.click(confirm)
    expect((await screen.findByTestId('folder-cleanup-notice')).textContent)
      .toBe('The number of workers that close changed. Check the list, then press Close again.')
    expect(closedKeys(spy)).toEqual([])
    await waitFor(() => expect(screen.getAllByTestId('folder-cleanup-busy').map(n => n.textContent))
      .toEqual(['It has 1 open worker, which closes with it.']))
    await waitFor(() => expect(confirm.disabled).toBe(false))
    fireEvent.click(confirm)
    await waitFor(() => expect(closedKeys(spy)).toEqual([['cond']]))
  })

  it('closes a conductor with open workers under StrictMode, whose double effect must not mark the panel unmounted', async () => {
    vi.spyOn(api, 'chatSlotClosePreview').mockResolvedValue({ workers: 1 })
    const spy = vi.spyOn(api, 'cleanupChatFolders').mockImplementation(async (opts) => (
      opts.dryRun ? { ids: ['a'], archived: {} } : { deleted: ['a'] }
    ) as Cleanup)
    const slots = [
      { key: 'cond', title: 'Conductor', running: false, folder_id: 'a', crew_mode_root: true },
      { key: 'w1', title: 'W1', running: false, crew_root: 'cond' },
    ] as Slot[]
    mount(vi.fn(), { root: FOLDERS[0] }, { strict: true, slots })
    await waitFor(() => expect(screen.getAllByTestId('folder-cleanup-busy').map(n => n.textContent))
      .toEqual(['It has 1 open worker, which closes with it.']))
    const confirm = screen.getByTestId('folder-cleanup-confirm') as HTMLButtonElement
    await waitFor(() => expect(confirm.disabled).toBe(false))
    fireEvent.click(confirm)
    await waitFor(() => expect(closedKeys(spy)).toEqual([['cond']]))
  })

  it('keeps Cancel available during the recount on Close, and a dismissal mid-recount closes nothing', async () => {
    const cleanupCall = vi.spyOn(api, 'cleanupChatFolders').mockImplementation(async (opts) => (
      opts.dryRun ? { ids: ['a'], archived: {} } : { deleted: ['a'] }
    ) as Cleanup)
    let answer: (v: { workers: number }) => void = () => undefined
    vi.spyOn(api, 'chatSlotClosePreview')
      .mockResolvedValueOnce({ workers: 1 })
      .mockImplementationOnce(() => new Promise(resolve => { answer = resolve }))
    const slots = [
      { key: 'cond', title: 'Conductor', running: false, folder_id: 'a', crew_mode_root: true },
      { key: 'w1', title: 'W1', running: false, crew_root: 'cond' },
    ] as Slot[]
    const onClose = vi.fn()
    mount(onClose, { root: FOLDERS[0] }, { slots })
    const confirm = await screen.findByTestId('folder-cleanup-confirm') as HTMLButtonElement
    await waitFor(() => expect(confirm.disabled).toBe(false))
    fireEvent.click(confirm)
    await waitFor(() => expect(confirm.disabled).toBe(true))
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(onClose).toHaveBeenCalledTimes(1)
    // The sidebar unmounts the panel on onClose, before the recount answers.
    cleanup()
    await act(async () => { answer({ workers: 1 }) })
    expect(closedKeys(cleanupCall)).toEqual([])
  })

  it('names no number for a conductor whose close preview cannot be read', async () => {
    vi.spyOn(api, 'chatSlotClosePreview').mockRejectedValue(new Error('offline'))
    vi.spyOn(api, 'cleanupChatFolders').mockImplementation(async (opts) => (
      opts.dryRun ? { ids: ['a'], archived: {} } : { deleted: ['a'] }
    ) as Cleanup)
    const slots = [
      { key: 'cond', title: 'Conductor', running: false, folder_id: 'a', crew_mode_root: true },
      { key: 'w1', title: 'W1', running: false, crew_root: 'cond' },
    ] as Slot[]
    mount(vi.fn(), { root: FOLDERS[0] }, { slots })
    await waitFor(() => expect(screen.getAllByTestId('folder-cleanup-busy').map(n => n.textContent))
      .toEqual(['It has open workers, which close with it.']))
    // The failure itself is surfaced through ErrorNotice, not only folded into the line.
    expect((await screen.findByTestId('folder-cleanup-workers-error')).textContent)
      .toContain("Couldn't read how many workers close with it.")
  })

  it('shows the translated failure, not the exception text, when the cleanup request throws (#60983)', async () => {
    vi.spyOn(api, 'cleanupChatFolders').mockImplementation(async (opts) => {
      if (!opts.dryRun) throw new Error('Unexpected token < in JSON at position 0')
      return { ids: ['c'], archived: {} } as Cleanup
    })
    mount(vi.fn(), { root: FOLDERS[0] }, { slots: SLOTS })
    fireEvent.click(await screen.findByTestId('folder-cleanup-confirm'))
    const notice = await screen.findByTestId('folder-cleanup-error')
    expect(notice.textContent).toContain('Could not finish the cleanup. Check the connection to the gateway, then try again.')
    expect(notice.textContent).not.toContain('Unexpected token')
  })

  it('on a root the server keeps, says why it stays and offers only Close sessions', async () => {
    const spy = vi.spyOn(api, 'cleanupChatFolders').mockImplementation(async (opts) => (
      opts.dryRun ? { ids: ['c'], archived: {}, root_kept: 'cron' } : { deleted: ['c'], closed: ['s1', 's2', 's3'], stayed_open: [] }
    ) as Cleanup)
    const onClose = mount(vi.fn(), { root: FOLDERS[0] }, { slots: SLOTS })
    expect((await screen.findByTestId('folder-cleanup-root-kept')).textContent).toBe('oss stays: a cron job files its chats here.')
    expect(screen.getByRole('dialog', { name: 'Close sessions in oss' })).toBeTruthy()
    expect(screen.getByTestId('folder-cleanup-confirm').textContent).toBe('Close sessions')
    fireEvent.click(screen.getByTestId('folder-cleanup-confirm'))
    await waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(closedKeys(spy)).toEqual([['s1', 's2', 's3']])
  })

  it('on an empty channel folder it keeps, names Delete folder as the way to remove the folder', async () => {
    vi.spyOn(api, 'cleanupChatFolders').mockResolvedValue({ ids: [], archived: {}, root_kept: 'channel' } as unknown as Cleanup)
    mount(vi.fn(), { root: FOLDERS[0] })
    expect((await screen.findByTestId('folder-cleanup-root-kept')).textContent)
      .toBe('oss stays: a channel files its chats here. To remove it anyway, use “Delete folder” in its menu; the channel can make it again later.')
    expect(screen.getByText('Nothing to close or delete in this folder.')).toBeTruthy()
    expect(screen.queryByTestId('folder-cleanup-confirm')).toBeNull()
  })

  it('sends the open chat last, and stays open naming a session the server could not close', async () => {
    const spy = vi.spyOn(api, 'cleanupChatFolders').mockImplementation(async (opts) => (
      opts.dryRun ? { ids: ['a', 'b', 'c'], archived: {} } : { deleted: [], closed: ['s1', 's2'], stayed_open: ['s3'] }
    ) as Cleanup)
    const onClose = mount(vi.fn(), { root: FOLDERS[0] }, { activeSlot: 's1', slots: SLOTS })
    expect(await screen.findByText('oss / ci-blockers / kirocrew-worker')).toBeTruthy()
    fireEvent.click(screen.getByTestId('folder-cleanup-confirm'))
    expect((await screen.findByTestId('folder-cleanup-error')).textContent).toContain('Try again to close Ship.')
    expect(closedKeys(spy)).toEqual([['s2', 's3', 's1']])
    expect(onClose).not.toHaveBeenCalled()
  })

  it('names the folders that changed after the preview and stays open', async () => {
    vi.spyOn(api, 'cleanupChatFolders').mockImplementation(async (opts) => (
      opts.dryRun ? { ids: ['a', 'b', 'c'], archived: {} } : { deleted: [], closed: ['s1'], stayed_open: [] }
    ) as Cleanup)
    const onClose = mount(vi.fn(), { root: FOLDERS[0] }, { slots: [SLOTS[0]] })
    expect(await screen.findByText('oss / ci-blockers / kirocrew-worker')).toBeTruthy()
    fireEvent.click(screen.getByTestId('folder-cleanup-confirm'))
    expect((await screen.findByTestId('folder-cleanup-notice')).textContent)
      .toBe('Check the list, then try again. oss, oss / ci-blockers, and oss / ci-blockers / kirocrew-worker changed after this opened.')
    expect(onClose).not.toHaveBeenCalled()
  })

  it('closeOnly asks the server to close every session in the tree and never previews or deletes a folder', async () => {
    const spy = vi.spyOn(api, 'cleanupChatFolders').mockResolvedValue({ deleted: [], closed: ['s1', 's2', 's3'], stayed_open: [] } as unknown as Cleanup)
    const onClose = mount(vi.fn(), { root: FOLDERS[0], closeOnly: true }, { slots: SLOTS })
    expect(screen.getByRole('dialog', { name: 'Close all sessions in oss' })).toBeTruthy()
    expect(screen.getByTestId('folder-cleanup-sessions').textContent).not.toContain('Other')
    expect(screen.getByTestId('folder-cleanup-confirm').textContent).toBe('Close all sessions')
    fireEvent.click(screen.getByTestId('folder-cleanup-confirm'))
    await waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(spy).toHaveBeenCalledTimes(1)
    expect(spy).toHaveBeenCalledWith({ root: 'a', closeOnly: true, close: ['s1', 's2', 's3'], incarnations: {} })
  })

  it('closeOnly with no open sessions offers no confirm', () => {
    mount(vi.fn(), { root: FOLDERS[0], closeOnly: true }, { slots: [] })
    expect(screen.getByText('No open sessions in this folder.')).toBeTruthy()
    expect(screen.queryByTestId('folder-cleanup-confirm')).toBeNull()
  })

  it('closeOnly stays open naming a session the server could not close', async () => {
    vi.spyOn(api, 'cleanupChatFolders').mockResolvedValue({ deleted: [], closed: ['s1', 's2'], stayed_open: ['s3'] } as unknown as Cleanup)
    const onClose = mount(vi.fn(), { root: FOLDERS[0], closeOnly: true }, { slots: SLOTS })
    fireEvent.click(screen.getByTestId('folder-cleanup-confirm'))
    expect((await screen.findByTestId('folder-cleanup-error')).textContent).toContain('Try again to close Ship.')
    expect(onClose).not.toHaveBeenCalled()
  })
})
