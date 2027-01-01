/**
 * A call a Subagents card's run died in reads "Not finished" rather than "Failed",
 * on its collapsed row's mark and in its opened detail.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, within } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import { useAppSelector } from '../store'
import { setActiveSlot, sseSubagentDone, sseSubagentSpawn, sseSubagentTool, sseSubagentToolResult } from '../store/chatSlice'
import type { SubagentToolCallRecord } from '../types'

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


const rows = () => within(screen.getByTestId('subagent-tool-calls')).getAllByRole('listitem')
// The row's own disclosure: an opened row's details hold buttons of their own.
const toggleOf = (row: HTMLElement) => within(row).getAllByRole('button').filter(b => b.hasAttribute('aria-expanded'))[0]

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
