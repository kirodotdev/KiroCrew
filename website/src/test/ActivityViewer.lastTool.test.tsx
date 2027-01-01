/**
 * A stopped managed card, and a failed one restored by a reload, name the tool the
 * run ended on; a completed card, a native card and an engine card do not.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'

vi.mock('../api/client', () => ({
  api: {
    spawnStatus: vi.fn(),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
    artifacts: vi.fn().mockResolvedValue({ artifacts: [] }),
    workflowRuns: vi.fn().mockResolvedValue({ runs: [] }),
  },
}))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))

import ActivityViewer from '../pages/chat/ActivityViewer'
import { api } from '../api/client'
import { createTestStore } from './helpers'
import { useAppSelector } from '../store'
import { __resetPanelTabs } from '../hooks/usePanelTabs'
import type { SubagentActivity } from '../types'

const SLOT = 'test-slot'

const mkAgent = (over: Partial<SubagentActivity> = {}): SubagentActivity => ({
  id: 's1',
  task: 'task for s1',
  agent: 'ag-s1',
  status: 'done',
  streaming: '',
  lastTool: '',
  startedAt: 1_700_000_000_000,
  elapsed: 4,
  ...over,
})

function Panel() {
  const subagents = useAppSelector(s => s.chat.subagents)
  return <ActivityViewer view="subagents" subagents={subagents} toolLog={[]} open onToggle={() => {}} slot={SLOT} />
}

/** The panel over a store that holds `agent`, so a read's rows reach its card. */
function renderAgent(agent: SubagentActivity) {
  const d = createTestStore().getState()
  const store = createTestStore({ chat: { ...d.chat, activeSlot: SLOT, subagents: { [agent.id]: agent } } })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const view = render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <MemoryRouter><Panel /></MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
  return { store, ...view }
}

/** The card's own header is the first disclosure in it. */
function cardHeader(container: HTMLElement) {
  const el = container.querySelector('[aria-expanded]')
  if (!el) throw new Error('no collapsible card header rendered')
  return el as HTMLElement
}

beforeEach(() => {
  localStorage.clear()
  __resetPanelTabs()
  vi.mocked(api.spawnStatus).mockReset()
})

describe('the tool a run ended on', () => {
  const lastToolLine = () => screen.findByText(/^Last tool:/)

  it("is named on a stopped card, in the panel's readable muted text", async () => {
    const { container } = renderAgent(mkAgent({ status: 'stopped', lastTool: 'Run tests' }))
    fireEvent.click(cardHeader(container))
    const line = await lastToolLine()
    expect(line).toHaveTextContent('Last tool: Run tests')
    expect(line).toHaveClass('text-muted')
    expect(line.className).not.toMatch(/text-muted\//)
  })

  it('masks a credential value in the tool name', async () => {
    const { container } = renderAgent(mkAgent({ status: 'stopped', lastTool: 'Post with xoxb-0000000000-0000000000-example' }))
    fireEvent.click(cardHeader(container))
    expect(await lastToolLine()).toHaveTextContent('Last tool: Post with [REDACTED]')
  })

  it.each([
    ['stopped', undefined],
    ['error', 'timed out'],
  ] as const)('is named from the last row on a restored %s card', async (status, error) => {
    const { container } = renderAgent(mkAgent({
      status, error, toolCalls: [{ tool: 'Read file', id: 'c1', status: 'completed' }, { tool: 'Run tests', id: 'c2', status: 'unknown' }],
    }))
    fireEvent.click(cardHeader(container))
    expect(await lastToolLine()).toHaveTextContent('Last tool: Run tests')
    expect(screen.getAllByText(/^Last tool:/)).toHaveLength(1)
  })

  it.each([
    ['a completed card', { status: 'done', lastTool: 'Run tests' }],
    ['a stopped card that called no tool', { status: 'stopped' }],
  ] as const)('is not claimed on %s', (_which, over) => {
    const { container } = renderAgent(mkAgent(over))
    fireEvent.click(cardHeader(container))
    expect(screen.getByTestId('subagent-output-body')).toBeInTheDocument()
    expect(screen.queryByText(/^Last tool:/)).toBeNull()
  })

  it.each<[string, Partial<SubagentActivity>]>([
    ['a stopped native card', { id: 'native:n1', status: 'stopped', lastTool: 'Run tests' }],
    ['a stopped engine card', { engine: true, status: 'stopped', lastTool: 'Run tests' }],
    ['a failed native card that holds only rows', { id: 'native:n1', status: 'error', error: 'boom', toolCalls: [{ tool: 'Run tests' }] }],
    ['a failed engine card that holds only rows', { engine: true, status: 'error', error: 'boom', toolCalls: [{ tool: 'Run tests' }] }],
  ])('is not named on %s', (_which, over) => {
    const { container } = renderAgent(mkAgent(over))
    fireEvent.click(cardHeader(container))
    expect(screen.getByTestId('subagent-output-body')).toBeInTheDocument()
    expect(screen.queryByText(/^Last tool:/)).toBeNull()
  })

  it('stays named on a failed native card', () => {
    const { container } = renderAgent(mkAgent({ id: 'native:n1', status: 'error', error: 'boom', lastTool: 'Run tests' }))
    fireEvent.click(cardHeader(container))
    expect(screen.getByText(/^Last tool:/)).toHaveTextContent('Last tool: Run tests')
  })
})
