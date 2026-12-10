import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api } from '../../../api/client'
import { renderWithProviders } from '../../../test/helpers'
import { kasControls, kasRow, kasTranscript } from '../../../test/kasFixtures'
import { KasChatRuns, runsOfChat } from './KasChatRuns'
import { KasChatRuns as RunsPart } from './kasChatParts'
import { getKasSelection, resetKasSelections, setKasSelection } from './kasSelection'
import { useKasChatHasRuns } from './useKasWorkflows'

/** Time for a test's first wait on the runs list: the engine probe answers first, and only then do the live state and chat run reads start. */
const CHAINED_READS_TIMEOUT_MS = 5000

/** Time for the first load of the lazy `KasChatRuns` part (kasChatParts.tsx, `import('./KasChatRuns')`) on a loaded worker. */
const LAZY_RUNS_TIMEOUT_MS = 5000

beforeEach(() => {
  resetKasSelections()
  // The chat's listed runs are none unless a test says otherwise.
  vi.spyOn(api, 'kasChatRuns').mockResolvedValue({ runs: [], approvals: [], revision: 0 })
})

afterEach(() => {
  vi.restoreAllMocks()
})

const crew = (hasKasRuns: boolean) => <p data-testid="crew">{hasKasRuns ? 'crew-with-kas' : 'crew-alone'}</p>

const finished = (i: number) =>
  kasRow({
    workflowId: `done-${i}`,
    name: `Done ${i}`,
    slotKey: 'chat-1',
    status: 'completed',
    updatedAt: `2026-10-15T10:${String(i).padStart(2, '0')}:00Z`,
    controls: kasControls({ display: 'completed', primary: null, canStop: false, canDelete: true }),
  })

describe('runsOfChat', () => {
  it('keeps only the runs this chat parents', () => {
    const runs = [kasRow({ workflowId: 'a', slotKey: 'chat-1' }), kasRow({ workflowId: 'b', slotKey: 'chat-2' }), kasRow({ workflowId: 'c', slotKey: null })]
    expect(runsOfChat(runs, 'chat-1').map(r => r.workflowId)).toEqual(['a'])
    expect(runsOfChat(runs, '')).toEqual([])
  })
})

describe('KasChatRuns — list', () => {
  it('expands a live run to its steps with model · effort and no agent, and opens a step chat', async () => {
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    const node = {
      id: 'investigate', type: 'step', agent: 'wf-planner', label: 'investigate', maxIterations: null,
      status: 'running', sessionId: 'sess-1', iteration: null, reason: null,
      model: 'claude-opus-5', effort: 'high', children: [],
    }
    vi.spyOn(api, 'kasState').mockResolvedValue({
      runs: [kasRow({ workflowId: 'live', slotKey: 'chat-1', name: 'investigate', nodes: [node] })],
      approvals: [],
      revision: 1,
    })
    renderWithProviders(<KasChatRuns slotKey="chat-1">{crew}</KasChatRuns>)
    const toggle = await screen.findByTestId('kas-panel-row-toggle', {}, { timeout: CHAINED_READS_TIMEOUT_MS })
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByTestId('kas-step-meta')).toHaveTextContent('claude-opus-5 · high')
    expect(screen.getByTestId('kas-tree-step')).not.toHaveTextContent('wf-planner')
    fireEvent.click(toggle)
    expect(screen.queryByTestId('kas-tree-step')).toBeNull()
    fireEvent.click(toggle)
    fireEvent.click(screen.getByTestId('kas-tree-step'))
    expect(getKasSelection('chat-1')).toEqual({ workflowId: 'live', nodeId: 'investigate' })
  })
  it('shows a run from before a gateway restart, from the chat\'s listed runs', async () => {
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [], approvals: [], revision: 3 })
    const listed = vi.spyOn(api, 'kasChatRuns').mockResolvedValue({ runs: [finished(1)], approvals: [], revision: 3 })
    renderWithProviders(<KasChatRuns slotKey="chat-1">{crew}</KasChatRuns>)
    expect(await screen.findByTestId('kas-panel-row', {}, { timeout: CHAINED_READS_TIMEOUT_MS })).toHaveTextContent('Done 1')
    expect(listed).toHaveBeenCalledWith('chat-1')
  })
  it("shows the chat's KAS runs as compact rows above the Crew content", async () => {
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    vi.spyOn(api, 'kasState').mockResolvedValue({
      runs: [kasRow({ workflowId: 'mine', slotKey: 'chat-1', name: 'Mine' }), kasRow({ workflowId: 'other', slotKey: 'chat-2', name: 'Other' })],
      approvals: [],
      revision: 1,
    })
    renderWithProviders(<KasChatRuns slotKey="chat-1">{crew}</KasChatRuns>)
    await waitFor(() => expect(screen.getByTestId('kas-chat-runs')).toBeInTheDocument(), { timeout: CHAINED_READS_TIMEOUT_MS })
    const row = screen.getByTestId('kas-panel-row')
    expect(row).toHaveTextContent('Mine')
    expect(within(row).getByRole('button', { name: /^pause$/i })).toBeInTheDocument()
    expect(within(row).getByRole('button', { name: /^stop run$/i })).toBeInTheDocument()
    expect(screen.queryByText('Other')).toBeNull()
    expect(screen.getByTestId('crew')).toHaveTextContent('crew-with-kas')
  })

  it('groups the runs by status: Needs you first, then the five newest finished under Completed with Show more', async () => {
    // Given: a run that needs the person, a paused run, a run waiting on a watch, and twelve finished runs
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    const blocked = kasRow({
      workflowId: 'blocked',
      slotKey: 'chat-1',
      blocking: { nodeId: 'review', label: 'Review', kind: 'permission', sessionId: null, toolCallId: null },
      controls: kasControls({ needsAttention: true }),
    })
    const paused = kasRow({ workflowId: 'paused', slotKey: 'chat-1', status: 'paused', controls: kasControls({ display: 'paused', primary: 'resume' }) })
    const waiting = kasRow({ workflowId: 'waiting', slotKey: 'chat-1', waitingOnWatch: true })
    vi.spyOn(api, 'kasState').mockResolvedValue({
      runs: [...Array.from({ length: 12 }, (_, i) => finished(i)), waiting, paused, blocked],
      approvals: [],
      revision: 1,
    })
    // When: the chat's Workflows tab lists them
    renderWithProviders(<KasChatRuns slotKey="chat-1">{crew}</KasChatRuns>)
    await waitFor(() => expect(screen.getAllByTestId('kas-run-section')).toHaveLength(4), { timeout: CHAINED_READS_TIMEOUT_MS })
    // Then: the sections that hold runs, in order, each with its count
    const sections = screen.getAllByTestId('kas-run-section')
    expect(sections.map(el => el.getAttribute('data-section'))).toEqual(['needs-you', 'paused', 'waiting', 'completed'])
    expect(screen.getAllByTestId('kas-section-heading').map(el => el.textContent)).toEqual(['Needs you (1)', 'Paused (1)', 'Waiting (1)', 'Completed (12)'])
    // and Completed shows its five newest, then Show more with how many it holds besides
    const completed = sections[3]
    expect(within(completed).getAllByTestId('kas-panel-row').map(r => r.getAttribute('data-workflow-id'))).toEqual(['done-11', 'done-10', 'done-9', 'done-8', 'done-7'])
    expect(within(completed).getByTestId('kas-show-more')).toHaveTextContent('Show more')
    expect(within(completed).getByTestId('kas-show-more-count')).toHaveTextContent('7')
    // and a run that needs the person draws a warning, not a spinner; a finished one has no inline controls
    const first = within(sections[0]).getByTestId('kas-panel-row')
    expect(first.querySelector('[data-icon="warning"]')).not.toBeNull()
    expect(first.querySelector('[data-icon="running"]')).toBeNull()
    expect(within(within(completed).getAllByTestId('kas-panel-row')[0]).queryByRole('button', { name: /^stop run$/i })).toBeNull()
  })

  it('Show more lists every finished run and becomes a Show less pinned at the bottom, which folds them back', async () => {
    // Given: eight finished runs in the chat's Workflows tab
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: Array.from({ length: 8 }, (_, i) => finished(i)), approvals: [], revision: 1 })
    renderWithProviders(<KasChatRuns slotKey="chat-1">{crew}</KasChatRuns>)
    const more = await screen.findByTestId('kas-show-more', {}, { timeout: CHAINED_READS_TIMEOUT_MS })
    expect(screen.getAllByTestId('kas-panel-row')).toHaveLength(5)
    // When: the person presses Show more
    fireEvent.click(more)
    // Then: all eight show and the button reads Show less, pinned to the panel's bottom
    expect(screen.getAllByTestId('kas-panel-row')).toHaveLength(8)
    expect(more).toHaveTextContent('Show less')
    expect(more).toHaveAttribute('aria-expanded', 'true')
    const row = screen.getByTestId('kas-show-more-row')
    expect(row).toHaveAttribute('data-pinned', 'true')
    expect(row.className).toMatch(/\bsticky\b/)
    // and Show less folds back to the five newest
    fireEvent.click(more)
    expect(screen.getAllByTestId('kas-panel-row')).toHaveLength(5)
    expect(screen.getByTestId('kas-show-more-row')).not.toHaveAttribute('data-pinned')
  })

  it('a row opens the run detail; Back returns to the list', async () => {
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [kasRow({ slotKey: 'chat-1' })], approvals: [], revision: 1 })
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript())
    renderWithProviders(<KasChatRuns slotKey="chat-1">{crew}</KasChatRuns>)
    fireEvent.click(await screen.findByRole('button', { name: /open review and fix/i }, { timeout: CHAINED_READS_TIMEOUT_MS }))
    expect(await screen.findByTestId('kas-run-detail')).toHaveAttribute('data-workflow-id', 'wf-1')
    expect(getKasSelection('chat-1')).toEqual({ workflowId: 'wf-1' })
    expect(screen.queryByTestId('crew')).toBeNull()
    fireEvent.click(screen.getByTestId('kas-detail-back'))
    expect(await screen.findByTestId('kas-chat-runs')).toBeInTheDocument()
    expect(getKasSelection('chat-1')).toBeNull()
  })

  it('opens straight on the run the in-chat card selected', async () => {
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [kasRow({ slotKey: 'chat-1' })], approvals: [], revision: 1 })
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript())
    setKasSelection('chat-1', { workflowId: 'wf-1' })
    renderWithProviders(<KasChatRuns slotKey="chat-1">{crew}</KasChatRuns>)
    expect(await screen.findByTestId('kas-run-detail', {}, { timeout: CHAINED_READS_TIMEOUT_MS })).toBeInTheDocument()
  })

  it("says the runs could not be read when the chat's run history read fails, instead of listing none", async () => {
    // Given: Kiro Workflows on, a live state with none of the chat's runs, and the chat's run history read refused
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [], approvals: [], revision: 1 })
    vi.spyOn(api, 'kasChatRuns').mockRejectedValue(new Error('Kiro Agent is not running'))
    // When: the chat's Workflows tab draws
    renderWithProviders(<KasChatRuns slotKey="chat-1">{crew}</KasChatRuns>)
    // Then: the notice names the failure above the Crew content
    expect(await screen.findByText("Couldn't load the workflow runs", {}, { timeout: CHAINED_READS_TIMEOUT_MS })).toBeInTheDocument()
    expect(screen.getByText('Kiro Agent is not running')).toBeInTheDocument()
    expect(screen.getByTestId('crew')).toHaveTextContent('crew-alone')
  })

  it('leaves the Crew content alone off a KAS backend', async () => {
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'crew', backend: '' })
    const state = vi.spyOn(api, 'kasState')
    renderWithProviders(<KasChatRuns slotKey="chat-1">{crew}</KasChatRuns>)
    await waitFor(() => expect(api.workflowEngine).toHaveBeenCalled())
    expect(screen.getByTestId('crew')).toHaveTextContent('crew-alone')
    expect(screen.queryByTestId('kas-chat-runs')).toBeNull()
    expect(state).not.toHaveBeenCalled()
  })
})

describe('KasChatRuns: a refused control', () => {
  it('says a workflow request failed, then why, under the run row', async () => {
    // Given: Kiro Workflows on, one live run in chat-1, and its Pause refused
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [kasRow({ slotKey: 'chat-1' })], approvals: [], revision: 1 })
    vi.spyOn(api, 'kasRunControl').mockRejectedValue(new Error('The run is not running.'))
    renderWithProviders(<KasChatRuns slotKey="chat-1">{crew}</KasChatRuns>)
    const row = await screen.findByTestId('kas-panel-row', {}, { timeout: CHAINED_READS_TIMEOUT_MS })
    // When: the person presses the row's Pause
    fireEvent.click(within(row).getByRole('button', { name: /^pause$/i }))
    // Then: the notice under the row carries the title and the refusal
    const notice = await screen.findByTestId('kas-control-error')
    expect(notice).toHaveTextContent('Workflow request failed')
    expect(notice).toHaveTextContent('The run is not running.')
  })
})

const HasRuns = () => (useKasChatHasRuns('chat-1') ? <p data-testid="has-runs" /> : null)

describe("KasChatRuns: the tab's first open", () => {
  it('loads under a skeleton, never the Crew empty state, in a chat with runs', async () => {
    // Given: Kiro Workflows on and the chat's run already read by the page
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [kasRow({ slotKey: 'chat-1' })], approvals: [], revision: 1 })
    const { rerender } = renderWithProviders(<HasRuns />)
    await screen.findByTestId('has-runs', {}, { timeout: CHAINED_READS_TIMEOUT_MS })
    // When: the chat's Workflows tab draws for the first time
    rerender(<><HasRuns /><RunsPart slotKey="chat-1">{crew}</RunsPart></>)
    // Then: no Crew content shows while its code loads, then the runs show
    expect(screen.queryByTestId('crew')).toBeNull()
    expect(await screen.findByTestId('kas-chat-runs', {}, { timeout: LAZY_RUNS_TIMEOUT_MS })).toBeInTheDocument()
  })
})
