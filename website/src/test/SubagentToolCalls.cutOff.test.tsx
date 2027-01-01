/**
 * A Subagents card that ended badly shows the call it ended in: the newest row
 * is open without a click, a call the run died in reads "Not finished" rather
 * than "Failed", and an opened `wait` row says what it waited on and for how
 * long. A row that opens by itself reads nothing, and a person's own click on any
 * row ends the automatic opening.
 */
import { describe, it, expect, vi, beforeEach, onTestFinished } from 'vitest'
import { act, screen, fireEvent, within, waitFor } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import { useAppSelector } from '../store'
import { fillSubagentToolCalls, setActiveSlot, sseSubagentDone, sseSubagentSpawn, sseSubagentTool, sseSubagentToolResult } from '../store/chatSlice'
import type { SubagentActivity, SubagentToolCallRecord } from '../types'
import { fmtElapsed } from '../i18n/format'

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
import { SubagentToolCalls } from '../pages/chat/SubagentToolCalls'

const SLOT = 'chat-cut-off'
const ID = 'tr1'
const WAIT = '@kirocrew-core/wait'
const REASON = 'waiting for CI on the review branch'

type Ending = 'running' | 'done' | 'error' | 'stopped'
type Store = ReturnType<typeof createTestStore>

beforeEach(() => {
  vi.mocked(api.spawnStatus).mockReset()
  vi.mocked(api.spawnStatus).mockResolvedValue({ tool_calls: [] })
})

function Card() {
  const a = useAppSelector(s => s.chat.subagents[ID])
  return a ? <SubagentToolCalls a={a} slot={SLOT} isRunning={a.status === 'running' || a.status === 'tool'} /> : null
}

const call = (store: Store, id: string, tool = `step ${id}`) =>
  store.dispatch(sseSubagentTool({ slot: SLOT, id: ID, tool, tool_call_id: id }))
const result = (store: Store, rec: SubagentToolCallRecord) =>
  store.dispatch(sseSubagentToolResult({ slot: SLOT, id: ID, ...rec }))
const end = (store: Store, ending: Ending) => {
  if (ending === 'running') return
  store.dispatch(sseSubagentDone({
    slot: SLOT, id: ID, elapsed: 5,
    ...(ending === 'error' ? { error: 'timed out' } : {}),
    ...(ending === 'stopped' ? { stopped: true } : {}),
  }))
  expect(store.getState().chat.subagents[ID]?.status).toBe(ending)
}

/** A card holding `calls`, each finished when it names a status, and then ended. */
function renderCard(ending: Ending, calls: SubagentToolCallRecord[]) {
  const store = createTestStore()
  store.dispatch(setActiveSlot(SLOT))
  store.dispatch(sseSubagentSpawn({ slot: SLOT, id: ID, task: 't', agent: 'kirocrew' }))
  for (const c of calls) {
    call(store, c.tool_call_id ?? '', c.tool)
    if (c.status) result(store, c)
  }
  end(store, ending)
  renderWithProviders(<Card />, { store })
  return store
}

const finished = (id: string): SubagentToolCallRecord =>
  ({ tool_call_id: id, tool: `step ${id}`, output: `output of ${id}`, status: 'completed', duration_ms: 20 })

const rows = () => within(screen.getByTestId('subagent-tool-calls')).getAllByRole('listitem')
// The row's own disclosure: an opened row's details hold buttons of their own.
const toggleOf = (row: HTMLElement) => within(row).getAllByRole('button').filter(b => b.hasAttribute('aria-expanded'))[0]
const openRows = () => rows().map(row => toggleOf(row).getAttribute('aria-expanded') === 'true')

describe('a call the run ended in', () => {
  it('reads "Not finished" with the red mark, never "Failed"', async () => {
    renderCard('done', [{ tool_call_id: 'c1', tool: 'Run tests', input: 'npm test', status: 'unknown' }])
    const row = rows()[0]
    expect(within(row).getByRole('img', { name: 'Not finished' })).toHaveClass('text-danger')

    fireEvent.click(toggleOf(row))
    expect(within(await screen.findByTestId('subagent-tool-call-detail')).getByText('Not finished')).toHaveClass('text-danger')
    expect(row).not.toHaveTextContent('Failed')
    expect(within(row).queryByRole('img', { name: 'Failed' })).toBeNull()
  })

  it('leaves a call that failed reading "Failed"', () => {
    renderCard('done', [{ tool_call_id: 'c1', tool: 'Run tests', output: 'boom', status: 'failed' }])
    expect(within(rows()[0]).getByRole('img', { name: 'Failed' })).toBeInTheDocument()
    expect(within(rows()[0]).queryByRole('img', { name: 'Not finished' })).toBeNull()
  })
})

describe('an opened wait row', () => {
  const openedDetail = async (tool: string, input: string, status = 'unknown') => {
    renderCard('done', [{ tool_call_id: 'c1', tool, input, status }])
    fireEvent.click(toggleOf(rows()[0]))
    return screen.findByTestId('subagent-tool-call-detail')
  }
  const args = { seconds: 1800, reason: REASON }

  it.each([
    ['its own arguments', JSON.stringify(args)],
    ['the harness envelope around them', JSON.stringify({ tool_id: 'kirocrew-core::wait', arguments: args })],
  ])('says what it waited on and for how long, from %s', async (_shape, input) => {
    const detail = await openedDetail(WAIT, input)
    expect(within(detail).getByText(`Wait ${fmtElapsed(1_800_000)}: ${REASON}`)).toBeInTheDocument()
  })

  it('says it for a wait that completed too, and keeps its collapsed label', async () => {
    renderCard('done', [{ tool_call_id: 'c1', tool: WAIT, input: JSON.stringify(args), status: 'completed' }])
    expect(toggleOf(rows()[0]).textContent?.trim()).toBe('Wait')
    fireEvent.click(toggleOf(rows()[0]))
    expect(await screen.findByText(`Wait ${fmtElapsed(1_800_000)}: ${REASON}`)).toBeInTheDocument()
  })

  it.each([
    ['another tool with the same arguments', '@other/wait', JSON.stringify(args)],
    ['no reason', WAIT, JSON.stringify({ seconds: 1800 })],
    ['a blank reason', WAIT, JSON.stringify({ seconds: 1800, reason: ' ' })],
    ['no number of seconds', WAIT, JSON.stringify({ seconds: '1800', reason: REASON })],
    ['zero seconds', WAIT, JSON.stringify({ seconds: 0, reason: REASON })],
    ['a negative number of seconds', WAIT, JSON.stringify({ seconds: -5, reason: REASON })],
    ['input cut short', WAIT, JSON.stringify(args).slice(0, -2)],
  ])('adds nothing for %s', async (_case, tool, input) => {
    const detail = await openedDetail(tool, input)
    expect(within(detail).getByText('Not finished')).toBeInTheDocument()
    expect(within(detail).queryByText(/^Wait .*:/)).toBeNull()
  })
})

describe('the newest row of a card that ended badly', () => {
  it.each<Ending>(['error', 'stopped'])('is open without a click on a card that ended as %s', ending => {
    renderCard(ending, [finished('c1'), { tool_call_id: 'c2', tool: 'step c2', input: 'in', status: 'unknown' }])
    expect(openRows()).toEqual([false, true])
    expect(within(rows()[1]).getByTestId('subagent-tool-call-detail')).toHaveTextContent('Not finished')
    expect(api.spawnStatus).not.toHaveBeenCalled()
  })

  it.each<Ending>(['running', 'done'])('stays closed on a card that is %s', ending => {
    renderCard(ending, [finished('c1'), finished('c2')])
    expect(openRows()).toEqual([false, false])
  })

  it.each<[string, Partial<SubagentActivity>]>([
    ['a native', { id: 'native:n1' }],
    ['an engine', { engine: true }],
  ])('stays closed on %s card that failed', (_kind, over) => {
    renderWithProviders(<SubagentToolCalls
      a={{ id: ID, task: 't', agent: 'kirocrew', status: 'error', error: 'boom', streaming: '', lastTool: 'step c2', startedAt: 0, elapsed: 5, toolCalls: [{ id: 'c1', tool: 'step c1' }, { id: 'c2', tool: 'step c2' }], ...over }}
      slot={SLOT}
      isRunning={false}
    />)
    expect(openRows()).toEqual([false, false])
  })

  it('opens when a running card ends badly', () => {
    const store = renderCard('running', [finished('c1'), finished('c2')])
    expect(openRows()).toEqual([false, false])
    act(() => { end(store, 'error') })
    expect(openRows()).toEqual([false, true])
  })

  it('opens when the rows arrive after the card', () => {
    // A reload restores the ended card alone; its rows come from the status read.
    const store = renderCard('error', [])
    expect(screen.queryByTestId('subagent-tool-calls')).toBeNull()
    act(() => {
      store.dispatch(fillSubagentToolCalls({ slot: SLOT, id: ID, calls: [finished('c1'), { tool_call_id: 'c2', tool: 'step c2', status: 'unknown' }] }))
    })
    expect(openRows()).toEqual([false, true])
  })

  it('opens the row that becomes the newest', () => {
    const store = renderCard('error', [finished('c1')])
    expect(openRows()).toEqual([true])
    act(() => {
      store.dispatch(fillSubagentToolCalls({ slot: SLOT, id: ID, calls: [finished('c1'), finished('c2')] }))
    })
    expect(openRows()[1]).toBe(true)
  })

  it('closes the row it opened before when a later row arrives, so one row is open without a click', () => {
    const store = renderCard('error', [finished('c1'), finished('c2')])
    expect(openRows()).toEqual([false, true])
    act(() => {
      store.dispatch(fillSubagentToolCalls({ slot: SLOT, id: ID, calls: [finished('c1'), finished('c2'), finished('c3')] }))
    })
    expect(openRows()).toEqual([false, false, true])
  })

  it.each([
    ['closed the newest', 1, [false, false, false]],
    ['opened another', 0, [true, true, false]],
  ])('stays as the person left it once they %s', (_did, index, expected) => {
    const store = renderCard('error', [finished('c1'), finished('c2')])
    expect(openRows()).toEqual([false, true])
    fireEvent.click(toggleOf(rows()[index]))
    act(() => {
      store.dispatch(fillSubagentToolCalls({ slot: SLOT, id: ID, calls: [finished('c1'), finished('c2'), finished('c3')] }))
    })
    expect(openRows()).toEqual(expected)
  })

  it('is left alone when the person toggled a row before the card ended', () => {
    const store = renderCard('running', [finished('c1'), finished('c2')])
    fireEvent.click(toggleOf(rows()[0]))
    fireEvent.click(toggleOf(rows()[0]))
    act(() => { end(store, 'error') })
    expect(openRows()).toEqual([false, false])
  })

  // No layout here, so each row says where it sits: 20px apart, the box at 40.
  const placeRows = () => {
    const layout = vi.spyOn(HTMLElement.prototype, 'offsetTop', 'get').mockImplementation(function (this: HTMLElement) {
      return this.tagName === 'LI' ? 40 + 20 * [...(this.parentElement?.children ?? [])].indexOf(this) : 40
    })
    onTestFinished(() => { layout.mockRestore() })
  }
  const listBox = () => within(screen.getByTestId('subagent-tool-calls')).getByRole('list')

  it('is scrolled into the box once its detail has grown, and a row the person opens is not', async () => {
    placeRows()
    renderCard('error', [finished('c1'), finished('c2'), finished('c3')])
    const list = listBox()
    await waitFor(() => expect(list.scrollTop).toBe(40))

    list.scrollTop = 0
    fireEvent.click(toggleOf(rows()[0]))
    const detail = within(rows()[0]).getByTestId('subagent-tool-call-detail').parentElement
    await waitFor(() => expect(detail).toHaveStyle({ height: 'auto', opacity: '1' }))
    expect(list.scrollTop).toBe(0)
  })

  it('leaves the list where the person scrolled it when its detail arrives', async () => {
    placeRows()
    const store = renderCard('error', [finished('c1'), finished('c2'), { tool_call_id: 'c3', tool: 'step c3' }])
    const list = listBox()
    // Scrolled up to 100 of 400, in a box 100 tall; a write by the card is recorded.
    const moved = vi.fn()
    Object.defineProperties(list, {
      scrollHeight: { configurable: true, value: 400 },
      clientHeight: { configurable: true, value: 100 },
      scrollTop: { configurable: true, get: () => 100, set: moved },
    })
    fireEvent.scroll(list)
    act(() => { result(store, { tool_call_id: 'c3', tool: 'step c3', input: 'in', status: 'unknown' }) })
    const detail = within(rows()[2]).getByTestId('subagent-tool-call-detail').parentElement
    await waitFor(() => expect(detail).toHaveStyle({ height: 'auto', opacity: '1' }))
    expect(moved).not.toHaveBeenCalled()
  })

  it('opens a row that holds no status without a read, and its frame fills it', async () => {
    const store = renderCard('stopped', [finished('c1'), { tool_call_id: 'c2', tool: 'step c2' }])
    expect(openRows()).toEqual([false, true])
    act(() => { result(store, { tool_call_id: 'c2', tool: 'step c2', input: 'the last input', status: 'unknown' }) })
    expect(await within(rows()[1]).findByText('Not finished')).toBeInTheDocument()
    expect(api.spawnStatus).not.toHaveBeenCalled()
  })
})
