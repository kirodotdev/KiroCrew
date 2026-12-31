/**
 * A Subagents card's tool-call row opens in place: collapsed it is one truncated
 * line that reads like the main chat's tool row for the same call, opened it
 * wraps the full title, by click or keyboard. On a managed run's
 * card an opened, finished row shows the call's input, result and duration; a
 * call that did not complete is marked on its collapsed row; and a row opened
 * without its result reads the run's status once to fill it, says so with a
 * Retry when that read fails, and asks again when the read had no row for it.
 * A row's element and open state follow its call when the cap drops the oldest.
 * A row's chevron turns as it opens, and a newest call that already has its
 * result is drawn finished while the run goes on.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen, fireEvent, within, waitFor } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import { useAppSelector } from '../store'
import { fillSubagentToolCalls, setActiveSlot, sseSubagentSpawn, sseSubagentTool, sseSubagentToolResult } from '../store/chatSlice'
import { fmtElapsed } from '../i18n/format'
import { i18nT } from '../i18n/t'

// jsdom polyfill: SegmentedControl uses ResizeObserver
if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver
}

vi.mock('../api/client', () => ({
  api: { spawnStatus: vi.fn() },
}))

import { api } from '../api/client'

// Loaded through a glob so a tree without the module fails each test on its
// assertion below rather than failing the file at import.
const MODULES = import.meta.glob<typeof import('../pages/chat/SubagentToolCalls')>('../pages/chat/SubagentToolCalls.tsx', { eager: true })

function rowList() {
  const mod = MODULES['../pages/chat/SubagentToolCalls.tsx']
  expect(mod?.SubagentToolCalls, 'pages/chat/SubagentToolCalls exports SubagentToolCalls').toBeTypeOf('function')
  return mod.SubagentToolCalls
}

const SLOT = 'chat-tool-detail'
// Mirrors SUBAGENT_TOOL_CALLS_CAP in the subagent reducer module, which tests
// outside src/store reach only through the chatSlice facade.
const CAP = 50
const LONG = 'Running: grep -rn "a pattern long enough to be cut off at the card edge" src/ test/ docs/'

beforeEach(() => {
  vi.mocked(api.spawnStatus).mockReset()
})

function Card({ id, isRunning = false, SubagentToolCalls }: { id: string; isRunning?: boolean; SubagentToolCalls: ReturnType<typeof rowList> }) {
  const a = useAppSelector(s => s.chat.subagents[id])
  return a ? <SubagentToolCalls a={a} slot={SLOT} isRunning={isRunning} /> : null
}

function renderCard(id: string, calls: { tool: string; id: string }[], isRunning = false) {
  const SubagentToolCalls = rowList()
  const store = createTestStore()
  store.dispatch(setActiveSlot(SLOT))
  store.dispatch(sseSubagentSpawn({ slot: SLOT, id, task: 't', agent: 'kirocrew' }))
  calls.forEach((c, n) => store.dispatch(sseSubagentTool({ slot: SLOT, id, tool: c.tool, tool_count: n + 1, tool_call_id: c.id })))
  renderWithProviders(<Card id={id} isRunning={isRunning} SubagentToolCalls={SubagentToolCalls} />, { store })
  return store
}

const rows = () => within(screen.getByTestId('subagent-tool-calls')).getAllByRole('listitem')
// The row's own disclosure: an opened row's details hold buttons of their own.
const toggleOf = (row: HTMLElement) => within(row).getAllByRole('button').filter(b => b.hasAttribute('aria-expanded'))[0]

describe('subagent tool-call row', () => {
  it('opens in place to its full title, by click and by keyboard', () => {
    // A native card has no status read, so opening its row asks for nothing.
    renderCard('native:n1', [{ tool: LONG, id: 'c1' }])
    const toggle = toggleOf(rows()[0])
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(toggle).toHaveClass('truncate')

    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(toggle).not.toHaveClass('truncate')
    expect(toggle).toHaveClass('whitespace-pre-wrap')
    expect(rows()[0].textContent?.trim()).toBe(LONG.replace(/^Running: /, ''))

    fireEvent.keyDown(toggle, { key: 'Enter' })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(toggle).toHaveClass('truncate')
    fireEvent.keyDown(toggle, { key: ' ' })
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(api.spawnStatus).not.toHaveBeenCalled()
  })

  it("an opened finished row shows the call's input, result and duration", async () => {
    const store = renderCard('tr1', [{ tool: 'Read file', id: 'c1' }])
    act(() => {
      store.dispatch(sseSubagentToolResult({ slot: SLOT, id: 'tr1', tool_call_id: 'c1', input: 'cat notes.txt', output: 'the file text', status: 'completed', duration_ms: 1500 }))
    })

    fireEvent.click(toggleOf(rows()[0]))
    const detail = await screen.findByTestId('subagent-tool-call-detail')
    expect(detail).toHaveTextContent(i18nT('pages.chat.engineSubagentRecord.took', { duration: fmtElapsed(1500) }))
    expect(detail).toHaveTextContent('the file text')
    fireEvent.click(within(detail).getByRole('radio', { name: i18nT('pages.chat.activityViewer.input') }))
    expect(await within(detail).findByText('cat notes.txt')).toBeInTheDocument()
    // A completed call carries no status mark, and the row read nothing back.
    expect(detail).not.toHaveTextContent(i18nT('pages.chat.engineSubagentRecord.end_failed'))
    expect(api.spawnStatus).not.toHaveBeenCalled()
  })

  it('marks a call that did not complete on its collapsed row', () => {
    const store = renderCard('tr1', [{ tool: 'Run tests', id: 'c1' }, { tool: 'Read file', id: 'c2' }])
    act(() => {
      store.dispatch(sseSubagentToolResult({ slot: SLOT, id: 'tr1', tool_call_id: 'c1', output: 'boom', status: 'failed', duration_ms: 20 }))
    })

    const [failed, other] = rows()
    expect(toggleOf(failed)).toHaveAttribute('aria-expanded', 'false')
    expect(within(failed).getByRole('img', { name: i18nT('pages.chat.engineSubagentRecord.end_failed') })).toBeInTheDocument()
    expect(failed.textContent?.trim()).toBe('Run tests')
    expect(within(other).queryByRole('img')).toBeNull()
  })

  it('a newest call that already failed is drawn finished while the run goes on', () => {
    const store = renderCard('tr1', [{ tool: 'Read file', id: 'c1' }, { tool: 'Run tests', id: 'c2' }], true)
    act(() => {
      store.dispatch(sseSubagentToolResult({ slot: SLOT, id: 'tr1', tool_call_id: 'c2', output: 'boom', status: 'failed', duration_ms: 20 }))
    })

    const newest = rows()[1]
    expect(newest).not.toHaveAttribute('aria-current')
    expect(newest.querySelector('.animate-spin')).toBeNull()
    expect(within(newest).getByRole('img', { name: i18nT('pages.chat.engineSubagentRecord.end_failed') })).toBeInTheDocument()
  })

  it("a row's chevron turns as it opens, and the opened row is drawn in the text colour", () => {
    renderCard('native:n1', [{ tool: 'Read file', id: 'c1' }, { tool: 'Run tests', id: 'c2' }])
    const chevron = () => toggleOf(rows()[0]).querySelector('svg.lucide-chevron-right')
    expect(chevron()).not.toBeNull()
    expect(chevron()).not.toHaveClass('rotate-90')
    expect(rows()[0]).toHaveClass('text-muted/70')

    fireEvent.click(toggleOf(rows()[0]))
    expect(chevron()).toHaveClass('rotate-90')
    expect(rows()[0]).toHaveClass('text-text')
    expect(rows()[1]).toHaveClass('text-muted/70')
  })

  it('a row opened without its result reads the run back once', async () => {
    vi.mocked(api.spawnStatus).mockResolvedValue({
      tool_calls: [{ tool_call_id: 'c1', tool: 'Read file', output: 'the file text', status: 'completed', duration_ms: 20 }],
    })
    renderCard('tr1', [{ tool: 'Read file', id: 'c1' }, { tool: 'Run tests', id: 'c2' }], true)

    fireEvent.click(toggleOf(rows()[0]))
    expect(await screen.findByText('the file text')).toBeInTheDocument()
    expect(api.spawnStatus).toHaveBeenCalledTimes(1)
    expect(api.spawnStatus).toHaveBeenCalledWith('tr1', expect.objectContaining({ signal: expect.anything() }))

    // Filled now: closing and reopening it reads nothing more.
    fireEvent.click(toggleOf(rows()[0]))
    fireEvent.click(toggleOf(rows()[0]))
    await waitFor(() => expect(toggleOf(rows()[0])).toHaveAttribute('aria-expanded', 'true'))
    // The call still running reads the run too; with no record for it, it stays the live row.
    fireEvent.click(toggleOf(rows()[1]))
    expect(toggleOf(rows()[1])).toHaveAttribute('aria-expanded', 'true')
    await waitFor(() => expect(api.spawnStatus).toHaveBeenCalledTimes(2))
    await act(async () => { await vi.mocked(api.spawnStatus).mock.results[1].value })
    expect(rows()[1]).toHaveAttribute('aria-current', 'step')
  })

  it("a running card's newest row opened without its status reads the run back once", async () => {
    vi.mocked(api.spawnStatus).mockResolvedValue({
      tool_calls: [{ tool_call_id: 'c2', tool: 'Run tests', output: 'boom', status: 'failed', duration_ms: 20 }],
    })
    // A reload during the run restores the newest call's title and id, not its status.
    renderCard('tr1', [{ tool: 'Read file', id: 'c1' }, { tool: 'Run tests', id: 'c2' }], true)
    expect(rows()[1]).toHaveAttribute('aria-current', 'step')

    fireEvent.click(toggleOf(rows()[1]))
    expect(api.spawnStatus).toHaveBeenCalledTimes(1)
    expect(await screen.findByText('boom')).toBeInTheDocument()
    const newest = rows()[1]
    expect(within(newest).getByRole('img', { name: i18nT('pages.chat.engineSubagentRecord.end_failed') })).toBeInTheDocument()
    expect(newest).not.toHaveAttribute('aria-current')
    expect(api.spawnStatus).toHaveBeenCalledTimes(1)
  })

  it('a row whose read fails says so, and Retry reads it again', async () => {
    const failedText = i18nT('pages.chat.activityViewer.output_load_failed')
    vi.mocked(api.spawnStatus)
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce({
        tool_calls: [{ tool_call_id: 'c1', tool: 'Read file', output: 'the file text', status: 'completed', duration_ms: 20 }],
      })
    renderCard('tr1', [{ tool: 'Read file', id: 'c1' }])

    fireEvent.click(toggleOf(rows()[0]))
    await waitFor(() => expect(screen.getByTestId('subagent-tool-call-detail')).toHaveTextContent(failedText))
    // A read the user asked for failed, so the notice is an alert, not a quiet status line.
    expect(within(screen.getByTestId('subagent-tool-call-detail')).getByRole('alert')).toHaveTextContent(failedText)
    const retry = within(screen.getByTestId('subagent-tool-call-detail')).getByRole('button', { name: i18nT('pages.chat.activityViewer.retry') })
    expect(api.spawnStatus).toHaveBeenCalledTimes(1)

    fireEvent.click(retry)
    expect(await screen.findByText('the file text')).toBeInTheDocument()
    expect(api.spawnStatus).toHaveBeenCalledTimes(2)
    expect(screen.getByTestId('subagent-tool-call-detail')).not.toHaveTextContent(failedText)
    // Retry acts inside the row: it neither closes it nor reads a third time.
    expect(toggleOf(rows()[0])).toHaveAttribute('aria-expanded', 'true')
    expect(api.spawnStatus).toHaveBeenCalledTimes(2)
  })

  it('a read that has no row for the call asks again when the row opens again', async () => {
    vi.mocked(api.spawnStatus).mockResolvedValue({ tool_calls: [{ tool_call_id: 'other', tool: 'Other', status: 'completed' }] })
    renderCard('tr1', [{ tool: 'Read file', id: 'c1' }])

    fireEvent.click(toggleOf(rows()[0]))
    await waitFor(() => expect(api.spawnStatus).toHaveBeenCalledTimes(1))
    // The row's own handler on that read runs first; then the row closes.
    await act(async () => { await vi.mocked(api.spawnStatus).mock.results[0].value })
    // The read added the call it carries, which no row named, above the rows.
    expect(rows().map(row => row.textContent?.trim())).toEqual(['Other', 'Read file'])
    fireEvent.click(toggleOf(rows()[1]))
    fireEvent.click(toggleOf(rows()[1]))
    await waitFor(() => expect(api.spawnStatus).toHaveBeenCalledTimes(2))
  })

  it('an opened row stays with its call when the cap drops the oldest', async () => {
    const calls = Array.from({ length: CAP }, (_, n) => ({ tool: `step ${n}`, id: `c${n}` }))
    const store = renderCard('tr1', calls)
    act(() => {
      store.dispatch(sseSubagentToolResult({ slot: SLOT, id: 'tr1', tool_call_id: 'c1', input: 'cat notes.txt', output: 'the file text', status: 'completed', duration_ms: 5 }))
    })
    fireEvent.click(toggleOf(rows()[1]))
    const detail = await screen.findByTestId('subagent-tool-call-detail')
    fireEvent.click(within(detail).getByRole('radio', { name: i18nT('pages.chat.activityViewer.input') }))
    expect(await within(detail).findByText('cat notes.txt')).toBeInTheDocument()

    act(() => {
      store.dispatch(sseSubagentTool({ slot: SLOT, id: 'tr1', tool: `step ${CAP}`, tool_count: CAP + 1, tool_call_id: `c${CAP}` }))
    })

    const [first, second] = rows()
    expect(rows()).toHaveLength(CAP)
    expect(toggleOf(first)).toHaveAttribute('aria-expanded', 'true')
    expect(toggleOf(first)).toHaveTextContent('step 1')
    // The row that took its old index is another call, and closed.
    expect(toggleOf(second)).toHaveAttribute('aria-expanded', 'false')
    expect(toggleOf(second)).toHaveTextContent('step 2')
    // The same element: the input the reader chose is still the one shown.
    expect(screen.getAllByTestId('subagent-tool-call-detail')).toHaveLength(1)
    expect(within(first).getByText('cat notes.txt')).toBeInTheDocument()
  })

  it('the list is tall only while a row it still lists is open', () => {
    const calls = Array.from({ length: CAP }, (_, n) => ({ tool: `step ${n}`, id: `c${n}` }))
    const store = renderCard('native:n1', calls)
    const list = () => screen.getByTestId('subagent-tool-calls').querySelector('ol')
    expect(list()).toHaveClass('max-h-[144px]')

    fireEvent.click(toggleOf(rows()[0]))
    expect(list()).toHaveClass('max-h-[360px]')

    act(() => {
      store.dispatch(sseSubagentTool({ slot: SLOT, id: 'native:n1', tool: `step ${CAP}`, tool_count: CAP + 1, tool_call_id: `c${CAP}` }))
    })
    // The open row was dropped off the front: no listed row is open.
    expect(list()).toHaveClass('max-h-[144px]')
  })
})

describe('a collapsed tool-call row reads like the main chat tool row', () => {
  afterEach(() => { localStorage.removeItem('mc-chat-config') })

  function renderWith(id: string, frames: { tool: string; id: string; tool_kind?: string }[]) {
    const SubagentToolCalls = rowList()
    const store = createTestStore()
    store.dispatch(setActiveSlot(SLOT))
    store.dispatch(sseSubagentSpawn({ slot: SLOT, id, task: 't', agent: 'kirocrew' }))
    frames.forEach((f, n) => store.dispatch(sseSubagentTool({ slot: SLOT, id, tool: f.tool, tool_kind: f.tool_kind, tool_count: n + 1, tool_call_id: f.id })))
    renderWithProviders(<Card id={id} SubagentToolCalls={SubagentToolCalls} />, { store })
    return store
  }

  it('a managed shell call past a leading cd reads its derived title, and opens to the command', async () => {
    // Opening a managed row with no result yet reads the run's status once.
    vi.mocked(api.spawnStatus).mockResolvedValue({ tool_calls: [] })
    renderWith('tr1', [{ tool: 'cd website && npm test', id: 'c1', tool_kind: 'execute' }])
    const toggle = toggleOf(rows()[0])
    expect(toggle.textContent?.trim()).toBe(i18nT('utils.toolCallTitle.run_tests'))
    expect(rows()[0]).toHaveAttribute('title', 'cd website && npm test')
    fireEvent.click(toggle)
    await act(async () => { await vi.mocked(api.spawnStatus).mock.results[0].value })
    expect(toggle.textContent?.trim()).toBe('cd website && npm test')
  })

  it('a native shell title with no kind reads its derived title', () => {
    renderWith('native:n1', [{ tool: 'Running: cd website && npm test', id: 'c1' }])
    expect(toggleOf(rows()[0]).textContent?.trim()).toBe(i18nT('utils.toolCallTitle.run_tests'))
  })

  it('a Read File row names its file once its input arrives', () => {
    const store = renderWith('tr1', [{ tool: 'Read File', id: 'c1', tool_kind: 'read' }])
    act(() => {
      store.dispatch(sseSubagentToolResult({ slot: SLOT, id: 'tr1', tool_call_id: 'c1', input: '{"path": "src/handlers/x.ts"}', output: 'text', status: 'completed', duration_ms: 5 }))
    })
    expect(toggleOf(rows()[0]).textContent?.trim()).toBe(i18nT('utils.toolCallTitle.read', { path: 'handlers/x.ts' }))
  })

  it('a row read back with its kind derives its title too', () => {
    const store = renderWith('tr1', [])
    act(() => {
      store.dispatch(fillSubagentToolCalls({ slot: SLOT, id: 'tr1', calls: [{ tool_call_id: 'c1', tool: 'cd website && npm test', tool_kind: 'execute', status: 'completed' }] }))
    })
    expect(toggleOf(rows()[0]).textContent?.trim()).toBe(i18nT('utils.toolCallTitle.run_tests'))
  })

  it('with simplified tool names off the row keeps the verbatim title, and turned on derives it', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ simplifiedToolNames: false }))
    renderWith('tr1', [{ tool: 'cd website && npm test', id: 'c1', tool_kind: 'execute' }])
    expect(toggleOf(rows()[0]).textContent?.trim()).toBe('cd website && npm test')
    act(() => {
      localStorage.setItem('mc-chat-config', JSON.stringify({ simplifiedToolNames: true }))
      window.dispatchEvent(new Event('mc-config-changed'))
    })
    expect(toggleOf(rows()[0]).textContent?.trim()).toBe(i18nT('utils.toolCallTitle.run_tests'))
  })
})
