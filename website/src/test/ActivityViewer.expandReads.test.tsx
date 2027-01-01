/**
 * A finished Subagents card reads its run back when a person opens it: one read
 * by click or by keyboard, none while it stays collapsed, and none for a card
 * that ended while it was on screen until "Load output from disk" is clicked. A
 * stopped managed card, and a failed one restored by a reload, name the tool the
 * run ended on.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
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
import { selectSubagent, sseSubagentDone, sseSubagentSpawn } from '../store/chatSlice'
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
  vi.mocked(api.spawnStatus).mockResolvedValue({ result: 'the transcript' })
})

describe('opening a finished card', () => {
  it.each([
    ['click', (el: HTMLElement) => fireEvent.click(el)],
    ['Enter', (el: HTMLElement) => fireEvent.keyDown(el, { key: 'Enter' })],
  ])('reads its run back once by %s', async (_how, open) => {
    const { container } = renderAgent(mkAgent())
    expect(cardHeader(container)).toHaveAttribute('aria-expanded', 'false')
    expect(api.spawnStatus).not.toHaveBeenCalled()

    open(cardHeader(container))
    expect(await screen.findByText('the transcript')).toBeInTheDocument()
    expect(api.spawnStatus).toHaveBeenCalledTimes(1)
    expect(api.spawnStatus).toHaveBeenCalledWith('s1', expect.objectContaining({ signal: expect.anything() }))

    // Closing it reads nothing.
    open(cardHeader(container))
    expect(cardHeader(container)).toHaveAttribute('aria-expanded', 'false')
    expect(api.spawnStatus).toHaveBeenCalledTimes(1)
  })

  it('reads again when the card is folded and expanded again', async () => {
    const { container } = renderAgent(mkAgent())
    fireEvent.click(cardHeader(container))
    expect(await screen.findByText('the transcript')).toBeInTheDocument()
    fireEvent.click(cardHeader(container))
    expect(cardHeader(container)).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(cardHeader(container))
    expect(await screen.findByText('the transcript')).toBeInTheDocument()
    expect(api.spawnStatus).toHaveBeenCalledTimes(2)
  })

  it('shows a failed run the call it ended in, from that one read', async () => {
    vi.mocked(api.spawnStatus).mockResolvedValue({
      result: 'the transcript',
      tool_calls: [
        { tool_call_id: 'c1', tool: 'Read file', output: 'text', status: 'completed' },
        { tool_call_id: 'c2', tool: 'Run tests', input: 'npm test', status: 'unknown' },
      ],
    })
    const { container } = renderAgent(mkAgent({ status: 'error', error: 'timed out' }))
    fireEvent.click(cardHeader(container))

    const list = await screen.findByTestId('subagent-tool-calls')
    expect(within(list).getByText('Not finished')).toBeInTheDocument()
    expect(within(list).getAllByTestId('subagent-tool-call-detail')).toHaveLength(1)
    expect(api.spawnStatus).toHaveBeenCalledTimes(1)
  })

  it('still reads a card selected from a chip', async () => {
    const { store } = renderAgent(mkAgent())
    act(() => { store.dispatch(selectSubagent('s1')) })
    expect(await screen.findByText('the transcript')).toBeInTheDocument()
    expect(api.spawnStatus).toHaveBeenCalledTimes(1)
  })

  const fail = (store: ReturnType<typeof createTestStore>) =>
    act(() => { store.dispatch(sseSubagentDone({ slot: SLOT, id: 's1', elapsed: 5, error: 'timed out' })) })
  const loadButton = () => screen.getByRole('button', { name: 'Load output from disk' })

  it('reads nothing for a card that ends while it is on screen', () => {
    const { store, container } = renderAgent(mkAgent({ status: 'running' }))
    fail(store)
    // Still expanded, with the read offered rather than made.
    expect(cardHeader(container)).toHaveAttribute('aria-expanded', 'true')
    expect(loadButton()).toBeInTheDocument()
    expect(api.spawnStatus).not.toHaveBeenCalled()
  })

  it('reads that card once when its button is clicked', async () => {
    const { store } = renderAgent(mkAgent({ status: 'running' }))
    fail(store)
    fireEvent.click(loadButton())
    expect(await screen.findByText('the transcript')).toBeInTheDocument()
    expect(api.spawnStatus).toHaveBeenCalledTimes(1)
  })

  it('reads nothing at the next ending of a card the person had opened', async () => {
    const { store, container } = renderAgent(mkAgent())
    fireEvent.click(cardHeader(container))
    expect(await screen.findByText('the transcript')).toBeInTheDocument()
    act(() => { store.dispatch(sseSubagentSpawn({ slot: SLOT, id: 's1', task: 'more work', agent: 'ag-s1' })) })
    fail(store)
    expect(loadButton()).toBeInTheDocument()
    expect(api.spawnStatus).toHaveBeenCalledTimes(1)
  })
})

describe('the tool a run ended on', () => {
  const lastToolLine = () => screen.findByText(/^Last tool:/)

  it('is named on a stopped card', async () => {
    const { container } = renderAgent(mkAgent({ status: 'stopped', lastTool: 'Run tests' }))
    fireEvent.click(cardHeader(container))
    expect(await lastToolLine()).toHaveTextContent('Last tool: Run tests')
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
  ] as const)('is not claimed on %s', async (_which, over) => {
    const { container } = renderAgent(mkAgent(over))
    fireEvent.click(cardHeader(container))
    expect(await screen.findByText('the transcript')).toBeInTheDocument()
    await waitFor(() => expect(api.spawnStatus).toHaveBeenCalledTimes(1))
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
