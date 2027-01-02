import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api } from '../../../api/client'
import { ApiError } from '../../../api/apiError'
import type { ChatMessage } from '../../../types'
import { createTestStore, renderWithProviders } from '../../../test/helpers'
import { setActiveSlot } from '../../../store/chatSlice'
import { kasApproval, kasAwaitingRow, kasControls, kasIncludeRow, kasRow, mapKasNodes } from '../../../test/kasFixtures'
import { namedCeiling } from '../../../test/namedCeiling'
import { SlotProvider } from '../../../providers/SlotContext'
import { i18nT } from '../../../i18n/t'
import { KasComposerApprovals } from '../../chat-input/KasComposerApprovals'
import { KasInlineRunCard, KasRunCardCompact, planMetaLine, runFooterLine } from './KasInlineRunCard'
import { extractKasWorkflowId, isKasRunWorkflowTool, KasInlineRunCard as RunCardPart } from './kasChatParts'
import { getKasSelection, resetKasSelections } from './kasSelection'
import { kasStepComposerSlot, registerKasStepBox } from './kasStepDrafts'

/** The engine probe, then the live state, then the chat's own run list: the reads these waits follow. */
const stateRead = () => namedCeiling('KAS_STATE_READ', 5000)

// On, the chat's lazy card fails to load its code.
const cardLoad = vi.hoisted(() => ({ fails: false }))
vi.mock('./KasInlineRunCard', async load => {
  const real = await load<typeof import('./KasInlineRunCard')>()
  return {
    ...real,
    get KasInlineRunCard() {
      if (cardLoad.fails) throw new Error('chunk failed')
      return real.KasInlineRunCard
    },
  }
})

// The exact message the dev gateway persisted for a chat's run_workflow call.
const launch = (output: unknown, content = '🔧 Run Workflow'): ChatMessage =>
  ({
    role: 'tool',
    content,
    meta: { output: typeof output === 'string' ? output : JSON.stringify(output) },
  }) as unknown as ChatMessage

const STARTED = {
  message: "Workflow 'wf_4d59ddebfbc27732' started successfully. Status: running.",
  workflowId: 'wf_4d59ddebfbc27732',
  status: 'running',
}

beforeEach(() => {
  resetKasSelections()
})
afterEach(() => {
  vi.restoreAllMocks()
})

describe('extractKasWorkflowId', () => {
  it("reads KAS's run_workflow answer, and nothing else", () => {
    expect(extractKasWorkflowId(launch(STARTED))).toBe('wf_4d59ddebfbc27732')
    expect(isKasRunWorkflowTool(launch(STARTED))).toBe(true)
    // Crew's own workflow_run answers in prose with a different id shape.
    expect(extractKasWorkflowId(launch('Started workflow run `wf_000003` (name: x).'))).toBeNull()
    expect(extractKasWorkflowId(launch({ ...STARTED, workflowId: 'wf_000003' }))).toBeNull()
    expect(extractKasWorkflowId(launch({ workflowId: STARTED.workflowId }))).toBeNull()
    expect(extractKasWorkflowId(launch(STARTED, 'Run Workflow'))).toBeNull()
    expect(extractKasWorkflowId({ ...launch(STARTED), role: 'assistant' } as ChatMessage)).toBeNull()
    expect(extractKasWorkflowId(launch('{not json'))).toBeNull()
  })

  it("reads the pinned engine's started text on a row the gateway leads with Tool:", () => {
    // Given: the row and output the gateway saved for a run_workflow call on Kiro Agent 0.66.117
    const prose =
      "Workflow 'wf_da58766a3e2f4f6d' started successfully. Status: running. Progress notifications will arrive via send_message. Use inspect_workflow to check status at any time.\n\nSteps:\nask: step, agent wf-design, model auto, effort auto"
    const row = launch(prose, 'Tool: Run Workflow')
    // When / Then: the run id is read, the old glyph lead reads the same, and the row draws as its card
    expect(extractKasWorkflowId(row)).toBe('wf_da58766a3e2f4f6d')
    expect(extractKasWorkflowId(launch(prose))).toBe('wf_da58766a3e2f4f6d')
    expect(isKasRunWorkflowTool(row)).toBe(true)
    expect(extractKasWorkflowId(launch(STARTED, 'Tool: Run Workflow'))).toBe('wf_4d59ddebfbc27732')
    // The same text anywhere but at the start, under no tool lead, or from an MCP server is no launch.
    expect(extractKasWorkflowId(launch(`Note: ${prose}`, 'Tool: Run Workflow'))).toBeNull()
    expect(extractKasWorkflowId(launch(prose, 'Approved: Run Workflow'))).toBeNull()
    expect(extractKasWorkflowId({ ...row, meta: { ...row.meta, mcp_server: 'github' } } as ChatMessage)).toBeNull()
  })

  it("reads a launch only from Kiro Agent's Run Workflow tool, not from another tool printing the same text", () => {
    // Given: Kiro Agent's started text as the output of a shell command and of another tool
    const prose = "Workflow 'wf_da58766a3e2f4f6d' started successfully. Status: running."
    // When / Then: only a row titled Run Workflow, under either lead, names the run
    expect(extractKasWorkflowId(launch(prose, 'Tool: Run Workflow'))).toBe('wf_da58766a3e2f4f6d')
    expect(extractKasWorkflowId(launch(prose, 'Tool: Shell'))).toBeNull()
    expect(extractKasWorkflowId(launch(prose, 'Tool: Run Workflow Again'))).toBeNull()
    expect(extractKasWorkflowId(launch(STARTED, '🔧 Execute Bash'))).toBeNull()
    expect(isKasRunWorkflowTool(launch(prose, 'Tool: Shell'))).toBe(false)
  })
})

const step = (id: string, label: string) => ({ ...kasRow().nodes[0], id, label, children: [] })

/** Opens the card's "..." menu and answers its items. */
async function openMore(): Promise<HTMLElement> {
  fireEvent.pointerDown(screen.getByTestId('kas-run-more'), { button: 0, ctrlKey: false, pointerType: 'mouse' })
  return screen.findByRole('menu')
}

/** Picks the named control from the card's "..." menu. */
async function pick(name: RegExp): Promise<void> {
  fireEvent.click(within(await openMore()).getByRole('menuitem', { name }))
}

describe('planMetaLine / runFooterLine', () => {
  it('names the top-level steps, at most four then … (no separate step-count label)', () => {
    // The leaf-step COUNT lives in runFooterLine now; planMetaLine is the chain alone.
    expect(planMetaLine(kasRow())).toBe('Plan → Fix loop')
    const five = kasRow({ nodes: ['A', 'B', 'C', 'D', 'E'].map(l => step(l, l)) })
    expect(planMetaLine(five)).toBe('A → B → C → D → …')
    expect(planMetaLine(kasRow({ nodes: [] }))).toBeNull()
  })

  it('prepends the start stamp, shows {done}/{total} steps (leaf count) and elapsed from the run\'s creation', () => {
    // Given: the fixture run, created at 10:00:00 with a startedAt of 10:00:01 (a resume)
    const now = Date.parse('2026-10-16T10:01:05Z')
    // When: its footer line is read
    const live = runFooterLine(kasRow(), now)
    // Then: a start stamp is prepended, then one leaf count and the time since creation
    expect(live?.endsWith('1/3 steps · 1m 5s')).toBe(true)
    expect(live).not.toBe('1/3 steps · 1m 5s')
    // 0/0 from the engine still resolves to the plan's leaves: 1 of 3 completed.
    const noSteps = runFooterLine(kasRow({ completedSteps: 0, totalSteps: 0 }), now)
    expect(noSteps?.endsWith('1m 5s')).toBe(true)
    expect(noSteps).toContain('1/3 steps')
    const done = kasRow({ status: 'completed', endedAt: '2026-10-16T10:00:31Z', controls: kasControls({ display: 'completed', primary: null, canStop: false }) })
    expect(runFooterLine(done, now)?.endsWith('31s')).toBe(true)
    // No start and no creation: the steps alone, counted from the plan.
    expect(runFooterLine(kasRow({ startedAt: null, createdAt: null, completedSteps: null }), now)).toBe('1/3 steps')
    // Nothing to count and no time: nothing to show.
    expect(runFooterLine(kasRow({ startedAt: null, createdAt: null, completedSteps: null, totalSteps: null, nodes: [] }), now)).toBeNull()
  })
})

/** Unfold a card drawn folded, as the person's click on its header line does. */
const unfold = () => fireEvent.click(screen.getByTestId('kas-inline-toggle'))

describe('KasRunCardCompact', () => {
  it('the header holds two controls, its fold line and "...", and Stop run from "..." asks, then stops', async () => {
    // Given: a running run's card in the chat
    const control = vi.spyOn(api, 'kasRunControl').mockResolvedValue({ workflowId: 'wf-1', row: null })
    renderWithProviders(<KasRunCardCompact row={kasRow()} approvals={[]} />)
    const header = screen.getByTestId('kas-inline-toggle').parentElement as HTMLElement
    // When: the person opens "..." and picks Stop run
    expect(within(header).getAllByRole('button').map(b => b.getAttribute('data-testid'))).toEqual(['kas-inline-toggle', 'kas-run-more'])
    const menu = await openMore()
    expect(within(menu).getAllByRole('menuitem').map(item => item.textContent?.trim())).toEqual(['Pause', 'Stop run', 'Open run'])
    fireEvent.click(within(menu).getByRole('menuitem', { name: 'Stop run' }))
    // Then: the confirm asks first, and its Stop run stops the run
    const dialog = await screen.findByRole('dialog')
    expect(control).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Stop run' }))
    await waitFor(() => expect(control).toHaveBeenCalledWith('wf-1', 'cancel'))
  })

  it('starts folded to its name and state, and unfolds on a click of its line', () => {
    // Given: a live run's card
    renderWithProviders(<KasRunCardCompact row={kasRow()} approvals={[]} />)
    // When: it draws
    // Then: its header line shows the name and state, and nothing is under it
    expect(screen.getByText('Review and fix')).toBeInTheDocument()
    expect(screen.getByTestId('kas-run-state')).toHaveTextContent('Running')
    expect(screen.queryByTestId('kas-inline-meta')).toBeNull()
    expect(screen.queryByTestId('kas-inline-tree')).toBeNull()
    // and a click on the line unfolds the meta line and the tree, a second folds them
    unfold()
    expect(screen.getByTestId('kas-inline-meta')).toBeInTheDocument()
    expect(screen.getByTestId('kas-inline-tree')).toBeInTheDocument()
    unfold()
    expect(screen.queryByTestId('kas-inline-tree')).toBeNull()
  })

  it('keeps what waits on the person under a folded card', () => {
    // Given: a run blocked on an approval
    const row = kasRow({
      blocking: { nodeId: 'review', label: 'Review', kind: 'permission', sessionId: 's-review', toolCallId: 'tc' },
      controls: kasControls({ primary: 'open', needsAttention: true }),
    })
    // When: its card draws folded
    renderWithProviders(<KasRunCardCompact row={row} approvals={[kasApproval()]} />)
    // Then: the approval is there to answer without unfolding
    expect(screen.getByTestId('kas-inline-toggle')).toHaveAttribute('aria-expanded', 'false')
    expect(screen.getByTestId('kas-approval')).toBeInTheDocument()
  })

  it('draws title, state, meta, the active step with its agent, and the footer', () => {
    renderWithProviders(<KasRunCardCompact row={kasRow()} approvals={[]} />)
    unfold()
    const card = screen.getByTestId('kas-inline-card')
    expect(within(card).getByText('Review and fix')).toBeInTheDocument()
    expect(screen.getByTestId('kas-run-state')).toHaveTextContent('Running')
    // One meta line: the chain + started + {done}/{total} steps + elapsed.
    const meta = screen.getByTestId('kas-inline-meta')
    expect(meta).toHaveTextContent('Plan → Fix loop')
    expect(meta).toHaveTextContent('1/3 steps')
    const status = screen.getByTestId('kas-inline-status')
    expect(status).toHaveTextContent('Review')
    expect(within(status).getByTestId('kas-agent-tag')).toHaveTextContent('reviewer')
    expect(screen.queryByTestId('kas-inline-footer')).toBeNull()
    expect(screen.getByTestId('kas-run-more')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /open chat/i })).toBeNull()
  })

  it('a blocked run says which step waits and for what, with its approvals under the card', async () => {
    const row = kasRow({
      blocking: { nodeId: 'review', label: 'Review', kind: 'permission', sessionId: 's-review', toolCallId: 'tc' },
      controls: kasControls({ primary: 'open', needsAttention: true }),
    })
    renderWithProviders(<KasRunCardCompact row={row} approvals={[kasApproval()]} />)
    unfold()
    expect(screen.getByTestId('kas-inline-status')).toHaveTextContent('Review — Waiting for approval')
    // A running run blocked on an approval reads "Needs you", not "Paused".
    expect(screen.getByTestId('kas-run-state')).toHaveTextContent(i18nT('apps.workflows.kas.state_needs_you'))
    expect(screen.getByTestId('kas-approval')).toBeInTheDocument()
    // `open` is the primary, but we are in the chat: no Respond button, just Stop and Open run.
    expect(screen.queryByRole('button', { name: /respond in chat/i })).toBeNull()
    expect(within(await openMore()).getAllByRole('menuitem').map(item => item.textContent?.trim())).toEqual(['Stop run', 'Open run'])
  })

  it('a question reads "Needs you"; a paused run shows its reason', async () => {
    const { unmount } = renderWithProviders(
      <KasRunCardCompact row={kasRow({ blocking: { nodeId: 'review', label: 'Review', kind: 'question', sessionId: null, toolCallId: null } })} approvals={[]} />,
    )
    unfold()
    expect(screen.getByTestId('kas-inline-status')).toHaveTextContent('Review · Needs you')
    unmount()
    renderWithProviders(
      <KasRunCardCompact
        row={kasRow({ status: 'paused', activeSteps: [], pauseReason: 'Paused by you', controls: kasControls({ display: 'paused', primary: 'resume' }) })}
        approvals={[]}
      />,
    )
    unfold()
    expect(screen.getByTestId('kas-inline-status')).toHaveTextContent('Paused by you')
    expect(within(await openMore()).getByRole('menuitem', { name: /^resume$/i })).toBeInTheDocument()
  })

  it("a running run's card has one Stop, under its header's \"...\", and none on the running step's row", async () => {
    // Given: a running run whose running step Kiro Agent lets the person cancel
    renderWithProviders(<KasRunCardCompact row={kasIncludeRow()} approvals={[]} />)
    // When: the person unfolds the card, opens the included workflow that holds that step, and opens More actions
    unfold()
    fireEvent.click(screen.getByTestId('kas-include-group'))
    // Then: the tree holds no Stop, and the card's only Stop is the run's, in the header's menu
    expect(screen.queryAllByRole('button', { name: /stop/i })).toHaveLength(0)
    expect(within(await openMore()).getAllByRole('menuitem', { name: /stop/i })).toHaveLength(1)
  })

  it('Stop shows its words, Stop run, not only a square', async () => {
    // Given: a running run's card in the chat
    renderWithProviders(<KasRunCardCompact row={kasRow()} approvals={[]} />)
    // When: the person opens its menu
    const stop = within(await openMore()).getByRole('menuitem', { name: /^stop run$/i })
    // Then: the Stop item's own text says Stop run
    expect(stop).toHaveTextContent(/^\s*Stop run$/)
  })

  it('Stop is confirmed before anything is sent', async () => {
    const control = vi.spyOn(api, 'kasRunControl').mockResolvedValue({ workflowId: 'wf-1', row: null })
    renderWithProviders(<KasRunCardCompact row={kasRow()} approvals={[]} />)
    await pick(/^stop run$/i)
    const dialog = await screen.findByRole('dialog')
    expect(control).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: /stop run/i }))
    await waitFor(() => expect(control).toHaveBeenCalledWith('wf-1', 'cancel'))
  })

  it('Open run in "..." selects this run for its chat and opens the Workflows tab', async () => {
    // Given: a running run's card in its chat
    const store = createTestStore()
    renderWithProviders(<KasRunCardCompact row={kasRow({ slotKey: 'chat-abc' })} approvals={[]} />, { store })
    // When: the person picks Open run from "..."
    await pick(/^open run$/i)
    // Then: the run is selected for the chat and the side panel shows its Workflows tab
    await waitFor(() => expect(getKasSelection(store.getState().chat.activeSlot ?? 'chat-abc')).toEqual({ workflowId: 'wf-1' }))
    expect(store.getState().chat.activityOpen).toBe(true)
    expect(store.getState().chat.activityTab).toBe('workflows')
  })

  it("in a pane, whose side panel shows the main chat's workflows, nothing on the card opens it", async () => {
    // Given: the main chat is chat-main, and a pane shows chat-abc with a run that waits for typed input
    const store = createTestStore()
    store.dispatch(setActiveSlot('chat-main'))
    vi.spyOn(api, 'kasStepTranscript').mockReturnValue(new Promise(() => {}))
    const awaiting = kasAwaitingRow()
    const waiting = { ...awaiting, nodes: mapKasNodes(awaiting.nodes, n => (n.id === 'review' ? { ...n, waitingFor: 'input' as const } : n)) }
    // When: the pane draws the run's card
    renderWithProviders(
      <SlotProvider slotId="chat-abc">
        <KasRunCardCompact row={waiting} approvals={[]} />
      </SlotProvider>,
      { store },
    )
    // Then: the steps and the waiting step's question are text; the card's own fold and "..." are the only buttons, and "..." has no Open run
    unfold()
    expect(screen.queryByTestId('kas-inline-reply')).toBeNull()
    expect(screen.getByTestId('kas-inline-question')).toBeInTheDocument()
    expect(screen.getAllByRole('button').map(b => b.getAttribute('data-testid'))).toEqual(['kas-inline-toggle', 'kas-run-more'])
    fireEvent.click(within(screen.getByTestId('kas-inline-tree')).getByText('Review'))
    expect(within(await openMore()).queryByRole('menuitem', { name: /open run/i })).toBeNull()
    expect(getKasSelection('chat-abc')).toBeNull()
    expect(store.getState().chat.activityTab).not.toBe('workflows')
  })

  it('a failed control and a failed approval answer each say so in words on the card', async () => {
    // Given: a card whose Pause and approval answer both come back refused
    vi.spyOn(api, 'kasRunControl').mockRejectedValue(new ApiError(409, 'The run is not running.', JSON.stringify({ code: 'kas_workflow_error' })))
    vi.spyOn(api, 'kasAnswerApproval').mockRejectedValue(new ApiError(409, 'That approval was already answered.', JSON.stringify({ code: 'kas_workflow_error' })))
    renderWithProviders(<KasRunCardCompact row={kasRow()} approvals={[kasApproval()]} />)
    // When: the person picks Pause and answers the approval
    await pick(/^pause$/i)
    fireEvent.click(within(screen.getByTestId('kas-approval')).getByRole('button', { name: /allow once/i }))
    // Then: each failure is a visible notice, the approval's under that approval
    expect(await screen.findByTestId('kas-control-error')).toHaveTextContent('The run is not running.')
    expect(await within(screen.getByTestId('kas-approval')).findByText('That approval was already answered.')).toBeInTheDocument()
  })

  it('the controls do not open the panel', async () => {
    vi.spyOn(api, 'kasRunControl').mockResolvedValue({ workflowId: 'wf-1', row: null })
    const store = createTestStore()
    renderWithProviders(<KasRunCardCompact row={kasRow({ slotKey: 'chat-abc' })} approvals={[]} />, { store })
    await pick(/^pause$/i)
    expect(getKasSelection('chat-abc')).toBeNull()
    expect(store.getState().chat.activityTab).not.toBe('workflows')
  })
})

describe('KasInlineRunCard', () => {
  it('draws the live run as the compact card', async () => {
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    vi.spyOn(api, 'kasState').mockResolvedValue({
      runs: [kasRow({ workflowId: STARTED.workflowId, slotKey: 'chat-1' })],
      approvals: [kasApproval({ workflowId: STARTED.workflowId })],
      revision: 1,
    })
    renderWithProviders(<KasInlineRunCard workflowId={STARTED.workflowId} fallback={<p>generic</p>} />)
    const card = await screen.findByTestId('kas-inline-card', undefined, stateRead())
    expect(card).toHaveAttribute('data-workflow-id', STARTED.workflowId)
    expect(screen.getByTestId('kas-approval')).toBeInTheDocument()
    expect(screen.queryByText('generic')).toBeNull()
  })

  it("says Starting workflow and points at the panel while the chat's run history is still being read", async () => {
    // Given: Kiro Workflows on, a live state without the run, and the chat's run history read not answered yet
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [], approvals: [], revision: 1 })
    const listed = vi.spyOn(api, 'kasChatRuns').mockReturnValue(new Promise(() => {}))
    // When: the run_workflow call draws its card in the main chat
    const store = createTestStore()
    store.dispatch(setActiveSlot('chat-6'))
    renderWithProviders(<KasInlineRunCard workflowId={STARTED.workflowId} fallback={<p>generic</p>} />, { store })
    // Then: the placeholder reads "Starting workflow", not the raw wf_ id, and opens the panel
    const placeholder = await screen.findByTestId('kas-inline-run-placeholder', undefined, stateRead())
    await waitFor(() => expect(listed).toHaveBeenCalledWith('chat-6'))
    expect(placeholder).toHaveTextContent(i18nT('apps.workflows.kas.starting_workflow'))
    expect(placeholder).not.toHaveTextContent(STARTED.workflowId)
    expect(screen.getByRole('button', { name: /open workflows panel/i })).toBeInTheDocument()
    expect(screen.queryByText('generic')).toBeNull()
  })

  it('in a pane, whose side panel shows the main chat, says Starting workflow with no way to the panel', async () => {
    // Given: the same run, not read yet, in a pane's chat
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [], approvals: [], revision: 1 })
    vi.spyOn(api, 'kasChatRuns').mockReturnValue(new Promise(() => {}))
    // When: the pane draws the run_workflow call
    renderWithProviders(
      <SlotProvider slotId="chat-6">
        <KasInlineRunCard workflowId={STARTED.workflowId} fallback={<p>generic</p>} />
      </SlotProvider>,
    )
    // Then: the card offers no button
    const placeholder = await screen.findByTestId('kas-inline-run-placeholder')
    expect(within(placeholder).queryByRole('button')).toBeNull()
  })

  it("draws a run the chat's run history no longer lists as the plain tool line", async () => {
    // Given: Kiro Workflows on, and a deleted run: neither the live state nor the chat's run history lists it
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [], approvals: [], revision: 1 })
    const listed = vi.spyOn(api, 'kasChatRuns').mockResolvedValue({
      runs: [kasRow({ workflowId: 'wf_other', slotKey: 'chat-6' })],
      approvals: [],
      revision: 1,
    })
    // When: its run_workflow call draws its card
    renderWithProviders(
      <SlotProvider slotId="chat-6">
        <KasInlineRunCard workflowId={STARTED.workflowId} fallback={<p>generic</p>} />
      </SlotProvider>,
    )
    // Then: once the history has answered, the call reads as the generic tool line, with no button to the panel
    await waitFor(() => expect(listed).toHaveBeenCalledWith('chat-6'), stateRead())
    await waitFor(() => expect(screen.getByText('generic')).toBeInTheDocument(), stateRead())
    expect(screen.queryByTestId('kas-inline-run-placeholder')).toBeNull()
    expect(screen.queryByRole('button', { name: /open workflows panel/i })).toBeNull()
  })

  it('draws a run from before a gateway restart once the chat reads it back', async () => {
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [], approvals: [], revision: 1 })
    const listed = vi.spyOn(api, 'kasChatRuns').mockResolvedValue({
      runs: [kasRow({ workflowId: STARTED.workflowId, slotKey: 'chat-6' })],
      approvals: [],
      revision: 1,
    })
    renderWithProviders(
      <SlotProvider slotId="chat-6">
        <KasInlineRunCard workflowId={STARTED.workflowId} fallback={<p>generic</p>} />
      </SlotProvider>,
    )
    expect(await screen.findByTestId('kas-inline-card', undefined, stateRead())).toHaveAttribute('data-workflow-id', STARTED.workflowId)
    expect(listed).toHaveBeenCalledWith('chat-6')
  })

  it("spans the chat column, as the chat's other cards do, before and after its run is read", async () => {
    // Given: Kiro Workflows on, and a run neither the live state nor the chat's listed runs hold yet
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [], approvals: [], revision: 1 })
    vi.spyOn(api, 'kasChatRuns').mockResolvedValue({ runs: [], approvals: [], revision: 1 })
    const { unmount } = renderWithProviders(<KasInlineRunCard workflowId={STARTED.workflowId} fallback={<p>generic</p>} />)
    // When: its placeholder draws, then the card of a run that was read
    const placeholder = await screen.findByTestId('kas-inline-run-placeholder', undefined, stateRead())
    unmount()
    renderWithProviders(<KasRunCardCompact row={kasRow()} approvals={[]} />)
    const card = screen.getByTestId('kas-inline-card')
    // Then: each takes the column's full width, and no cap narrows it
    for (const el of [placeholder, card]) {
      expect(el).toHaveClass('w-full')
      expect(el.className).not.toMatch(/\bmax-w-/)
    }
  })

  it('says the runs could not be read instead of "Starting workflow" when the state read fails', async () => {
    // Given: Kiro Workflows on, and the state read refused
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    vi.spyOn(api, 'kasState').mockRejectedValue(new ApiError(500, 'Kiro Workflows request failed', JSON.stringify({ code: 'kas_workflow_failed' })))
    // When: a run_workflow call draws its card
    renderWithProviders(<KasInlineRunCard workflowId={STARTED.workflowId} fallback={<p>generic</p>} />)
    // Then: the card is a notice naming the failure, not the placeholder
    const notice = await screen.findByTestId('kas-inline-run-error', undefined, stateRead())
    expect(notice).toHaveTextContent("Couldn't load the workflow runs")
    expect(notice).toHaveTextContent('Kiro Workflows request failed')
    expect(screen.queryByTestId('kas-inline-run-placeholder')).toBeNull()
  })

  it('says the runs could not be read instead of "Starting workflow" when the chat\'s run history read fails', async () => {
    // Given: Kiro Workflows on, a live state without the run, and the chat's run history read refused
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [], approvals: [], revision: 1 })
    vi.spyOn(api, 'kasChatRuns').mockRejectedValue(new ApiError(503, 'Kiro Agent is not running', JSON.stringify({ code: 'kas_unavailable' })))
    // When: a run_workflow call from before a gateway restart draws its card
    renderWithProviders(
      <SlotProvider slotId="chat-6">
        <KasInlineRunCard workflowId={STARTED.workflowId} fallback={<p>generic</p>} />
      </SlotProvider>,
    )
    // Then: the card is a notice naming the failure, not the placeholder
    const notice = await screen.findByTestId('kas-inline-run-error', undefined, stateRead())
    expect(notice).toHaveTextContent("Couldn't load the workflow runs")
    expect(notice).toHaveTextContent('Kiro Agent is not running')
    expect(screen.queryByTestId('kas-inline-run-placeholder')).toBeNull()
  })

  it('falls back to the generic tool line off a KAS backend', async () => {
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'crew', backend: '' })
    renderWithProviders(<KasInlineRunCard workflowId={STARTED.workflowId} fallback={<p>generic</p>} />)
    await waitFor(() => expect(api.workflowEngine).toHaveBeenCalled())
    expect(screen.getByText('generic')).toBeInTheDocument()
    expect(screen.queryByTestId('kas-inline-card')).toBeNull()
  })

  it('shows a held run read-only when Workflows is off: view + Stop, note + settings link', async () => {
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'crew', backend: 'kas', kas_backend: true, kas_workflows: false })
    vi.spyOn(api, 'kasState').mockResolvedValue({
      runs: [kasRow({ workflowId: STARTED.workflowId, slotKey: 'chat-1', status: 'running' })],
      approvals: [kasApproval({ workflowId: STARTED.workflowId })],
      revision: 1,
    })
    renderWithProviders(<KasInlineRunCard workflowId={STARTED.workflowId} fallback={<p>generic</p>} />)
    const card = await screen.findByTestId('kas-inline-card', undefined, stateRead())
    expect(card).toHaveAttribute('data-workflow-id', STARTED.workflowId)
    expect(screen.getByTestId('kas-inline-off-note')).toBeInTheDocument()
    expect(screen.getByTestId('kas-inline-off-settings')).toBeInTheDocument()
    // Stop stays, under "..."; pause/resume and the approval card are gone.
    expect(screen.queryByTestId('kas-approval')).toBeNull()
    expect(within(await openMore()).getAllByRole('menuitem').map(item => item.textContent?.trim())).toEqual(['Stop run'])
    expect(screen.queryByText('generic')).toBeNull()
  })

  it('falls back to the generic line when off and no run is held', async () => {
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'crew', backend: 'kas', kas_backend: true, kas_workflows: false })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [], approvals: [], revision: 1 })
    vi.spyOn(api, 'kasChatRuns').mockResolvedValue({ runs: [], approvals: [], revision: 1 })
    renderWithProviders(<KasInlineRunCard workflowId={STARTED.workflowId} fallback={<p>generic</p>} />)
    expect(await screen.findByText('generic', undefined, stateRead())).toBeInTheDocument()
    expect(screen.queryByTestId('kas-inline-card')).toBeNull()
  })

  it('keeps the tool line beside the notice when the card fails to load', async () => {
    // Given: Kiro Workflows on, and the card's code fails to load
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    cardLoad.fails = true
    try {
      // When: the chat draws a run_workflow row
      renderWithProviders(<RunCardPart workflowId={STARTED.workflowId} fallback={<p>generic</p>} />)
      // Then: the failure notice shows and the row keeps its tool line. The wait
      // covers the card's own lazy boundary, whose load has to settle first.
      expect(await screen.findByText("Couldn't load the workflow runs", undefined, namedCeiling('RUN_CARD_CHUNK', 5000))).toBeInTheDocument()
      expect(screen.getByText('generic')).toBeInTheDocument()
    } finally {
      cardLoad.fails = false
    }
  })
})

describe('KasRunCardCompact: each failure under the notice, titled', () => {
  it('a refused control says a workflow request failed, then why', async () => {
    // Given: a card whose Pause comes back refused
    vi.spyOn(api, 'kasRunControl').mockRejectedValue(new ApiError(409, 'The run is not running.', JSON.stringify({ code: 'kas_workflow_error' })))
    renderWithProviders(<KasRunCardCompact row={kasRow()} approvals={[]} />)
    // When: the person picks Pause
    await pick(/^pause$/i)
    // Then: the notice carries the title and the refusal
    const notice = await screen.findByTestId('kas-control-error')
    expect(notice).toHaveTextContent('Workflow request failed')
    expect(notice).toHaveTextContent('The run is not running.')
  })

  it("a rejected plan change shows Kiro Agent's reason under the error notice, titled Plan update rejected", () => {
    // Given: a run whose latest plan change Kiro Agent rejected
    const row = kasRow({ lastPlanUpdate: { outcome: 'rejected', reason: 'too risky', at: 'x' } })
    // When: its card draws and the person unfolds it
    renderWithProviders(<KasRunCardCompact row={row} approvals={[]} />)
    unfold()
    // Then: the plan line is a notice whose title is the rejection and whose message is the reason
    const notice = within(screen.getByTestId('kas-inline-plan-update')).getByRole('status')
    expect(within(notice).getByText('Plan update rejected')).toBeInTheDocument()
    expect(within(notice).getByText('too risky')).toBeInTheDocument()
  })

  it("Reply puts the caret in the step's box when the panel shows that step already", async () => {
    // Given: a run whose Review step waits for input, open in the panel
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue({ entries: [], truncated: false } as never)
    const awaiting = kasAwaitingRow()
    const row = { ...awaiting, nodes: mapKasNodes(awaiting.nodes, n => (n.id === 'review' ? { ...n, waitingFor: 'input' } : n)) }
    const box = vi.fn()
    let path = ''
    mapKasNodes(row.nodes, n => { if (n.id === 'review') path = n.path; return n })
    const drop = registerKasStepBox(kasStepComposerSlot(row.workflowId, path), box)
    renderWithProviders(<KasRunCardCompact row={row} approvals={[]} />)
    fireEvent.click(screen.getByTestId('kas-inline-reply'))
    await waitFor(() => expect(box).toHaveBeenCalledTimes(1))
    fireEvent.click(screen.getByTestId('kas-inline-reply'))
    await waitFor(() => expect(box).toHaveBeenCalledTimes(2))
    drop()
  })

  it("a step question whose transcript cannot be read says so, and the pause line stays", async () => {
    // Given: a run whose Review step waits for input, and that step's transcript read refused
    vi.spyOn(api, 'kasStepTranscript').mockRejectedValue(new ApiError(500, 'transcript store unavailable', '{}'))
    const awaiting = kasAwaitingRow()
    const row = { ...awaiting, nodes: mapKasNodes(awaiting.nodes, n => (n.id === 'review' ? { ...n, waitingFor: 'input' } : n)) }
    // When: its card draws
    renderWithProviders(<KasRunCardCompact row={row} approvals={[]} />)
    // Then: under the quote, a notice names the failed read, and the pause line still says what the step waits for
    const question = screen.getByTestId('kas-inline-question')
    const notice = await within(question).findByRole('status')
    expect(notice).toHaveTextContent("Couldn't load this step's transcript.")
    expect(notice).toHaveTextContent('transcript store unavailable')
    expect(within(question).getByTestId('kas-pause-reason')).toHaveTextContent('Review needs you.')
  })
})

describe('a step approval the composer also draws', () => {
  const approvalsOnCard = () => within(screen.getByTestId('kas-inline-card')).queryAllByTestId('kas-approval')

  beforeEach(() => {
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [kasRow()], approvals: [kasApproval()], questions: [], revision: 1 })
  })

  it('is answered above the composer of its chat, and on the card once that composer is gone', async () => {
    // Given: chat-abc's transcript and composer on one page, and its run waiting on one approval
    const page = (composer: boolean) => (
      <SlotProvider slotId="chat-abc">
        <KasRunCardCompact row={kasRow()} approvals={[kasApproval()]} />
        {composer ? <KasComposerApprovals slotId="chat-abc" /> : null}
      </SlotProvider>
    )
    const { rerender } = renderWithProviders(page(true))
    // When / Then: the request and its Allow once are on screen once, above the composer
    expect(within(await screen.findByTestId('kas-composer-approvals', undefined, stateRead())).getByTestId('kas-approval')).toBeInTheDocument()
    expect(approvalsOnCard()).toHaveLength(0)
    expect(screen.getAllByRole('button', { name: 'Allow once' })).toHaveLength(1)
    // When the composer no longer draws them (terminal mode), Then: the card does
    rerender(page(false))
    expect(approvalsOnCard()).toHaveLength(1)
  })

  it("stays on the card where another chat's composer is the one on screen", async () => {
    // Given: a card of chat-abc beside the composer of chat-xyz, whose own run waits on another approval
    const other = kasApproval({ key: 'ap-9', workflowId: 'wf-9' })
    vi.spyOn(api, 'kasState').mockResolvedValue({
      runs: [kasRow(), kasRow({ workflowId: 'wf-9', slotKey: 'chat-xyz' })],
      approvals: [kasApproval(), other],
      questions: [],
      revision: 1,
    })
    // When: both draw
    renderWithProviders(
      <>
        <SlotProvider slotId="chat-abc"><KasRunCardCompact row={kasRow()} approvals={[kasApproval()]} /></SlotProvider>
        <KasComposerApprovals slotId="chat-xyz" />
      </>,
    )
    await screen.findByTestId('kas-composer-approvals', undefined, stateRead())
    // Then: the card keeps its own request
    expect(approvalsOnCard()).toHaveLength(1)
  })
})
