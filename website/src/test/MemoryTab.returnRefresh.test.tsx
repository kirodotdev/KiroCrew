/**
 * A change made from a terminal (`kirocrew learn remove`, `kirocrew memory
 * backup`) sends the page no event: coming back to the page re-reads it, so a
 * removed lesson and the counts do not stay on screen as they were.
 */
import { describe, it, expect, vi, beforeEach, onTestFinished } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'

const { api } = vi.hoisted(() => ({
  api: {
    lessons: vi.fn(),
    memorySettings: vi.fn(),
    sessions: vi.fn(),
    memoryStores: vi.fn(),
    memoryRetired: vi.fn(),
    memoryBackups: vi.fn(),
    memoryCarve: vi.fn(),
  },
}))
vi.mock('../api/client', () => ({ api }))
vi.mock('../pages/overview/EmbeddingModelCard', () => ({ default: () => <div /> }))
vi.mock('../pages/overview/MemoryRecordsEditor', () => ({ default: () => <div /> }))
vi.mock('../pages/overview/MemoryFailuresCard', () => ({ default: () => <div /> }))
// The member view shows the store row's counts; stand in for its cards with them.
vi.mock('../pages/overview/MemberMemoryPanel', () => ({
  default: ({ summary }: { summary: { semantic_count: number; backup_count: number } }) => <p>{`semantic ${summary.semantic_count} backups ${summary.backup_count}`}</p>,
}))
const { default: MemoryTab } = await import('../pages/overview/MemoryTab')
const { MEMORY_PAGE_POLL_MS } = await import('../pages/overview/memoryPage/useReturnCount')

const bot = (semantic: number, backups: number) => ({
  stores: [
    { name: 'default', is_default: true, lineage: 'v1', exists: true },
    { name: 'bob', lineage: 'v1', memory_version: 1, exists: true, semantic_count: semantic, backup_count: backups },
  ],
  active: 'default',
})

const lesson = { rule: 'always run the formatter before you commit', category: 'workflow', repo_scope: '', source: 'chat', ts: '2026-11-20T10:00:00Z' }

beforeEach(() => {
  vi.clearAllMocks()
  api.lessons.mockResolvedValue({ lessons: [lesson] })
  api.memorySettings.mockResolvedValue({ history_idle_hours: 3, history_max_days: 90, migrated: false })
  api.sessions.mockResolvedValue({ sessions: [] })
  api.memoryStores.mockResolvedValue({ stores: [{ name: 'default', is_default: true, lineage: 'v1', exists: true }], active: 'default' })
  api.memoryRetired.mockResolvedValue({ retired: [] })
  api.memoryBackups.mockResolvedValue({ backups: [] })
  api.memoryCarve.mockResolvedValue({ counts: {} })
})

describe('MemoryTab when the user comes back to it', () => {
  it('drops a lesson removed elsewhere once the window is focused again', async () => {
    renderWithProviders(<MemoryTab refreshTrigger={0} />)
    await screen.findByText(lesson.rule)
    await waitFor(() => expect(api.memoryBackups).toHaveBeenCalled())
    const backups = api.memoryBackups.mock.calls.length
    api.lessons.mockResolvedValue({ lessons: [] })

    await act(async () => { window.dispatchEvent(new Event('blur')) })
    await act(async () => { window.dispatchEvent(new Event('focus')) })
    await screen.findByText('No lessons yet')
    await waitFor(() => expect(api.memoryBackups.mock.calls.length).toBeGreaterThan(backups))
  })

  it('shows a member store\'s new counts once the user comes back', async () => {
    api.memoryStores.mockResolvedValue(bot(4, 1))
    renderWithProviders(<MemoryTab refreshTrigger={0} selectedStore="bob" />)
    await screen.findByText('semantic 4 backups 1')
    api.memoryStores.mockResolvedValue(bot(3, 3))

    await act(async () => { window.dispatchEvent(new Event('blur')) })
    await act(async () => { window.dispatchEvent(new Event('focus')) })
    await screen.findByText('semantic 3 backups 3')
  })

  it('re-reads the whole view of a page left open on its timer, though the store list did not change', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    onTestFinished(() => { vi.useRealTimers() })
    api.memoryStores.mockResolvedValue(bot(4, 1))
    renderWithProviders(<MemoryTab refreshTrigger={0} />)
    await screen.findByText(lesson.rule)
    await waitFor(() => expect(api.memoryBackups).toHaveBeenCalled())
    const backups = api.memoryBackups.mock.calls.length
    // One lesson removed and another added: the same counts, other rows.
    const other = { ...lesson, rule: 'always run the tests before you push' }
    api.lessons.mockResolvedValue({ lessons: [other] })

    await act(async () => { vi.advanceTimersByTime(MEMORY_PAGE_POLL_MS) })
    await screen.findByText(other.rule)
    expect(screen.queryByText(lesson.rule)).toBeNull()
    await waitFor(() => expect(api.memoryBackups.mock.calls.length).toBeGreaterThan(backups))
  })

  it('still re-reads on a focus return after a timer tick while the window was blurred', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    onTestFinished(() => { vi.useRealTimers() })
    renderWithProviders(<MemoryTab refreshTrigger={0} />)
    await screen.findByText(lesson.rule)
    await waitFor(() => expect(api.lessons).toHaveBeenCalled())

    await act(async () => { window.dispatchEvent(new Event('blur')) })
    await act(async () => { vi.advanceTimersByTime(MEMORY_PAGE_POLL_MS) })
    await waitFor(() => expect(api.lessons.mock.calls.length).toBeGreaterThan(1))
    const reads = api.lessons.mock.calls.length
    api.lessons.mockResolvedValue({ lessons: [] })

    await act(async () => { window.dispatchEvent(new Event('focus')) })
    await screen.findByText('No lessons yet')
    expect(api.lessons.mock.calls.length).toBe(reads + 1)
  })

  it('does not tick while the tab is hidden', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    onTestFinished(() => { vi.useRealTimers() })
    renderWithProviders(<MemoryTab refreshTrigger={0} />)
    await screen.findByText(lesson.rule)
    await waitFor(() => expect(api.lessons).toHaveBeenCalled())
    const reads = api.lessons.mock.calls.length

    await act(async () => { setHidden(true) })
    await act(async () => { vi.advanceTimersByTime(MEMORY_PAGE_POLL_MS) })
    expect(api.lessons.mock.calls.length).toBe(reads)
  })

  it('re-reads on the first reveal of a page opened in a background tab', async () => {
    hidden = true
    renderWithProviders(<MemoryTab refreshTrigger={0} />)
    await screen.findByText(lesson.rule)
    await waitFor(() => expect(api.lessons).toHaveBeenCalled())
    const reads = api.lessons.mock.calls.length

    await act(async () => { setHidden(false) })
    await waitFor(() => expect(api.lessons.mock.calls.length).toBe(reads + 1))
  })

  it('holds the timer while a text editor has focus, and catches up once it is left', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    onTestFinished(() => { vi.useRealTimers() })
    renderWithProviders(<MemoryTab refreshTrigger={0} />)
    await screen.findByText(lesson.rule)
    await waitFor(() => expect(api.lessons).toHaveBeenCalled())
    const reads = api.lessons.mock.calls.length
    const editor = document.createElement('textarea')
    document.body.appendChild(editor)
    onTestFinished(() => { editor.remove() })

    editor.focus()
    await act(async () => { vi.advanceTimersByTime(MEMORY_PAGE_POLL_MS) })
    expect(api.lessons.mock.calls.length).toBe(reads)

    editor.blur()
    await act(async () => { vi.advanceTimersByTime(MEMORY_PAGE_POLL_MS) })
    await waitFor(() => expect(api.lessons.mock.calls.length).toBe(reads + 1))
  })

  it('holds the timer and a return while a draft is open, and catches up when it closes', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    onTestFinished(() => { vi.useRealTimers() })
    renderWithProviders(<MemoryTab refreshTrigger={0} />)
    await screen.findByText(lesson.rule)
    await waitFor(() => expect(api.lessons).toHaveBeenCalled())
    const reads = api.lessons.mock.calls.length
    const draft = screen.getByPlaceholderText('Rule (e.g. always use tabs, not spaces)')

    await act(async () => { fireEvent.change(draft, { target: { value: 'always rebase' } }) })
    await act(async () => { vi.advanceTimersByTime(MEMORY_PAGE_POLL_MS) })
    await act(async () => { window.dispatchEvent(new Event('blur')) })
    await act(async () => { window.dispatchEvent(new Event('focus')) })
    expect(api.lessons.mock.calls.length).toBe(reads)

    await act(async () => { fireEvent.change(draft, { target: { value: '' } }) })
    await waitFor(() => expect(api.lessons.mock.calls.length).toBe(reads + 1))
  })

  it('re-reads once per return, and not on a focus that was never left', async () => {
    renderWithProviders(<MemoryTab refreshTrigger={0} />)
    await screen.findByText(lesson.rule)
    await waitFor(() => expect(api.lessons).toHaveBeenCalled())
    const reads = api.lessons.mock.calls.length

    await act(async () => { window.dispatchEvent(new Event('focus')) })
    expect(api.lessons.mock.calls.length).toBe(reads)

    // A tab switch announces the return twice: the tab shown, then the window focused.
    await act(async () => { window.dispatchEvent(new Event('blur')) })
    await act(async () => { setHidden(true) })
    await act(async () => { setHidden(false) })
    await act(async () => { window.dispatchEvent(new Event('focus')) })
    await waitFor(() => expect(api.lessons.mock.calls.length).toBe(reads + 1))
    await act(async () => {})
    expect(api.lessons.mock.calls.length).toBe(reads + 1)
  })

  it('re-reads when the tab is shown again, with no focus event', async () => {
    renderWithProviders(<MemoryTab refreshTrigger={0} />)
    await screen.findByText(lesson.rule)
    await waitFor(() => expect(api.lessons).toHaveBeenCalled())
    const reads = api.lessons.mock.calls.length

    // Shown again while still hidden is no return.
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
    expect(api.lessons.mock.calls.length).toBe(reads)
    await act(async () => { setHidden(true) })
    expect(api.lessons.mock.calls.length).toBe(reads)
    await act(async () => { setHidden(false) })
    await waitFor(() => expect(api.lessons.mock.calls.length).toBe(reads + 1))
  })
})

let hidden = false
function setHidden(value: boolean) {
  hidden = value
  document.dispatchEvent(new Event('visibilitychange'))
}
beforeEach(() => {
  hidden = false
  const spy = vi.spyOn(document, 'hidden', 'get').mockImplementation(() => hidden)
  const state = vi.spyOn(document, 'visibilityState', 'get').mockImplementation(() => (hidden ? 'hidden' : 'visible'))
  return () => { spy.mockRestore(); state.mockRestore() }
})
