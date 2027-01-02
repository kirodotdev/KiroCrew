import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api } from '../../../api/client'
import { fmtTimeNumeric } from '../../../i18n/format'
import { renderWithProviders } from '../../../test/helpers'
import { kasApproval, kasControls, kasRow, kasTranscript } from '../../../test/kasFixtures'
import { namedCeiling } from '../../../test/namedCeiling'
import { KasChatRuns, runsOfChat } from './KasChatRuns'
import { KasChatRuns as RunsPart } from './kasChatParts'
import { useNoteComposerApprovals } from './kasComposerCopy'
import { getKasSelection, resetKasSelections, setKasSelection } from './kasSelection'
import { useKasChatHasRuns } from './useKasWorkflows'

/** The engine probe, then the live state, then the chat's own run list: the reads these waits follow. */
const stateRead = () => namedCeiling('KAS_STATE_READ', 5000)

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

/** Open the run row's "..." menu; it holds the step tree's toggle and the run's own controls. */
async function openRowMenu(): Promise<HTMLElement> {
  fireEvent.pointerDown(screen.getByTestId('kas-run-more'), { button: 0, ctrlKey: false, pointerType: 'mouse' })
  return screen.findByRole('menu')
}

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
    expect(await screen.findByTestId('kas-step-meta', undefined, stateRead())).not.toHaveTextContent('wf-planner')
    expect(screen.getByTestId('kas-step-meta')).toHaveTextContent('claude-opus-5 · high')
    expect(screen.getByTestId('kas-tree-step')).not.toHaveTextContent('wf-planner')
    const toggle = async () => within(await openRowMenu()).getByTestId('kas-panel-row-toggle')
    const hide = await toggle()
    expect(hide).toHaveTextContent('Hide the steps of investigate')
    fireEvent.click(hide)
    expect(screen.queryByTestId('kas-tree-step')).toBeNull()
    const show = await toggle()
    expect(show).toHaveTextContent('Show the steps of investigate')
    fireEvent.click(show)
    fireEvent.click(screen.getByTestId('kas-tree-step'))
    expect(getKasSelection('chat-1')).toEqual({ workflowId: 'live', nodeId: 'investigate' })
  })
  it('shows a run from before a gateway restart, from the chat\'s listed runs', async () => {
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [], approvals: [], revision: 3 })
    const listed = vi.spyOn(api, 'kasChatRuns').mockResolvedValue({ runs: [finished(1)], approvals: [], revision: 3 })
    renderWithProviders(<KasChatRuns slotKey="chat-1">{crew}</KasChatRuns>)
    expect(await screen.findByTestId('kas-panel-row', undefined, stateRead())).toHaveTextContent('Done 1')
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
    await waitFor(() => expect(screen.getByTestId('kas-chat-runs')).toBeInTheDocument(), stateRead())
    const row = screen.getByTestId('kas-panel-row')
    expect(row).toHaveTextContent('Mine')
    expect(screen.queryByText('Other')).toBeNull()
    expect(screen.getByTestId('crew')).toHaveTextContent('crew-with-kas')
    // The row holds two controls, its open target and "...", which holds the rest.
    const line = row.firstElementChild as HTMLElement
    expect(within(line).getAllByRole('button').map(b => b.getAttribute('aria-label'))).toEqual(['Open Mine', 'More actions for Mine'])
    expect(within(await openRowMenu()).getAllByRole('menuitem').map(i => i.textContent?.trim())).toEqual(['Hide the steps of Mine', 'Pause', 'Stop run'])
  })

  it('groups the runs by status: Needs you first, then the five newest finished under Finished with Show more', async () => {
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
    await waitFor(() => expect(screen.getAllByTestId('kas-run-section')).toHaveLength(4), stateRead())
    // Then: the sections that hold runs, in order, each with its count
    const sections = screen.getAllByTestId('kas-run-section')
    expect(sections.map(el => el.getAttribute('data-section'))).toEqual(['needs-you', 'paused', 'waiting', 'completed'])
    expect(screen.getAllByTestId('kas-section-heading').map(el => el.textContent)).toEqual(['Needs you (1)', 'Paused (1)', 'Waiting (1)', 'Finished (12)'])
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
    const more = await screen.findByTestId('kas-show-more', undefined, stateRead())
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
    fireEvent.click(await screen.findByRole('button', { name: /open review and fix/i }, stateRead()))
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
    expect(await screen.findByTestId('kas-run-detail', undefined, stateRead())).toBeInTheDocument()
  })

  it("closes the open run's menu when another run takes the view, so no control acts on the other one", async () => {
    // Given: the "..." menu of the open run
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    const failed = { slotKey: 'chat-1', status: 'failed', actions: ['retry', 'restart', 'delete'], controls: kasControls({ display: 'failed', primary: null, canStop: false, canDelete: true }) }
    const two = [kasRow(failed), kasRow({ ...failed, workflowId: 'wf-2' })]
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: two, approvals: [], revision: 1 })
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript())
    setKasSelection('chat-1', { workflowId: 'wf-1' })
    renderWithProviders(<KasChatRuns slotKey="chat-1">{crew}</KasChatRuns>)
    const shown = async (id: string) => waitFor(() => expect(screen.getByTestId('kas-run-detail')).toHaveAttribute('data-workflow-id', id))
    await shown('wf-1')
    expect(await openRowMenu()).toBeInTheDocument()
    // When: the chat's card opens the other run
    act(() => setKasSelection('chat-1', { workflowId: 'wf-2' }))
    // Then: the menu is gone with the run it belonged to
    await shown('wf-2')
    expect(screen.queryByRole('menu')).toBeNull()
  })

  it("says the runs could not be read when the chat's run history read fails, instead of listing none", async () => {
    // Given: Kiro Workflows on, a live state with none of the chat's runs, and the chat's run history read refused
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [], approvals: [], revision: 1 })
    vi.spyOn(api, 'kasChatRuns').mockRejectedValue(new Error('Kiro Agent is not running'))
    // When: the chat's Workflows tab draws
    renderWithProviders(<KasChatRuns slotKey="chat-1">{crew}</KasChatRuns>)
    // Then: the notice names the failure above the Crew content
    expect(await screen.findByText("Couldn't load the workflow runs", undefined, stateRead())).toBeInTheDocument()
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

describe('KasChatRuns: runs of one workflow', () => {
  it('each row and its menu say when that run began; a run with a name of its own does not', async () => {
    // Given: a chat with two runs of one workflow and one of another
    const runs = [
      kasRow({ workflowId: 'wf-aaaa', slotKey: 'chat-1', createdAt: '2026-10-16T10:00:01Z' }),
      kasRow({ workflowId: 'wf-bbbb', slotKey: 'chat-1', createdAt: '2026-10-16T10:04:30Z' }),
      kasRow({ workflowId: 'wf-cccc', slotKey: 'chat-1', name: 'Docs pass' }),
    ]
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs, approvals: [], revision: 1 })
    // When: the chat's Workflows tab lists them
    renderWithProviders(<KasChatRuns slotKey="chat-1">{crew}</KasChatRuns>)
    const rows = await screen.findAllByTestId('kas-panel-row')
    // Then: the two that read alike show and name their start, and the other shows none
    const marks = rows.map(row => within(row).queryByTestId('kas-run-mark')?.textContent ?? null)
    expect(marks.filter(Boolean).sort()).toEqual(runs.slice(0, 2).map(run => expect.stringContaining(fmtTimeNumeric(run.createdAt!))))
    expect(marks.filter(mark => mark === null)).toHaveLength(1)
    expect(new Set(screen.getAllByTestId('kas-run-more').map(b => b.getAttribute('aria-label'))).size).toBe(3)
  })
})

describe('KasChatRuns: a refused control', () => {
  it('says a workflow request failed, then why, under the run row', async () => {
    // Given: Kiro Workflows on, one live run in chat-1, and its Pause refused
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [kasRow({ slotKey: 'chat-1' })], approvals: [], revision: 1 })
    vi.spyOn(api, 'kasRunControl').mockRejectedValue(new Error('The run is not running.'))
    renderWithProviders(<KasChatRuns slotKey="chat-1">{crew}</KasChatRuns>)
    await screen.findByTestId('kas-panel-row', undefined, stateRead())
    // When: the person picks Pause from the row's "..." menu
    fireEvent.click(within(await openRowMenu()).getByRole('menuitem', { name: 'Pause' }))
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
    await screen.findByTestId('has-runs', undefined, stateRead())
    // When: the chat's Workflows tab draws for the first time
    rerender(<><HasRuns /><RunsPart slotKey="chat-1">{crew}</RunsPart></>)
    // Then: no Crew content shows while its code loads (the tab's lazy boundary,
    // which the wait covers), then the runs show
    expect(screen.queryByTestId('crew')).toBeNull()
    expect(await screen.findByTestId('kas-chat-runs', undefined, namedCeiling('RUNS_CHUNK', 5000))).toBeInTheDocument()
  })
})

describe('a request of the open run', () => {
  it.each([
    ['covers the composer: answered here', true, 1],
    ['leaves the composer in sight: answered there', false, 0],
  ])('in a panel that %s', async (_case, coversChat, here) => {
    // Given: the run's request drawn above the chat's composer
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [kasRow({ slotKey: 'chat-1' })], approvals: [kasApproval()], revision: 1 })
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript())
    setKasSelection('chat-1', { workflowId: 'wf-1' })
    function Composer() {
      useNoteComposerApprovals('chat-1', [kasApproval().key])
      return null
    }
    // When: the panel's Workflows tab shows that run
    renderWithProviders(
      <>
        <Composer />
        <RunsPart slotKey="chat-1" coversChat={coversChat}>{crew}</RunsPart>
      </>,
    )
    // Then: its buttons are on screen once
    await screen.findByTestId('kas-run-detail', undefined, stateRead())
    expect(screen.queryAllByTestId('kas-approval')).toHaveLength(here)
  })
})
