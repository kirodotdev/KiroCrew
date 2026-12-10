import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api } from '../../../api/client'
import { ApiError } from '../../../api/apiError'
import type { ChatMessage } from '../../../types'
import { createTestStore, renderWithProviders } from '../../../test/helpers'
import { kasApproval, kasAwaitingRow, kasControls, kasIncludeRow, kasRow, mapKasNodes } from '../../../test/kasFixtures'
import { SlotProvider } from '../../../providers/SlotContext'
import { i18nT } from '../../../i18n/t'
import { KasInlineRunCard, KasRunCardCompact, planMetaLine, runFooterLine } from './KasInlineRunCard'
import { extractKasWorkflowId, isKasRunWorkflowTool, KasInlineRunCard as RunCardPart } from './kasChatParts'
import { getKasSelection, resetKasSelections } from './kasSelection'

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

/** Time for a card test's first wait: the engine probe answers first, then the live state read, and only then the chat's run history read. */
const CHAINED_READS_TIMEOUT_MS = 5000

/** Time for the lazy `KasInlineRunCard` part (kasChatParts.tsx, `import('./KasInlineRunCard')`) to settle its first load. */
const LAZY_CARD_TIMEOUT_MS = 5000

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
    // Then: a start stamp is prepended (gap 24), then one leaf count and the time since creation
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
/** Open the header's More actions menu, as the person's click on its trigger does. */
const openMore = () => fireEvent.pointerDown(screen.getByRole('button', { name: /more actions/i }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
/** The header's controls after its line, each by its name. */
const headerControls = () => {
  const toggle = screen.getByTestId('kas-inline-toggle')
  const header = toggle.parentElement as HTMLElement
  return within(header).getAllByRole('button').filter(b => b !== toggle).map(b => b.getAttribute('aria-label') ?? b.textContent?.trim())
}

describe('KasRunCardCompact', () => {
  it('starts folded to its name, state and controls, and unfolds on a click of its line', () => {
    // Given: a live run's card
    renderWithProviders(<KasRunCardCompact row={kasRow()} approvals={[]} />)
    // When: it draws
    // Then: its header line shows the name, state and controls, and nothing under it
    expect(screen.getByText('Review and fix')).toBeInTheDocument()
    expect(screen.getByTestId('kas-run-state')).toHaveTextContent('Running')
    expect(screen.getByRole('button', { name: /^pause$/i })).toBeInTheDocument()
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
    // Given: a run blocked on an approval and asked a question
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
    expect(screen.getByRole('button', { name: /^pause$/i })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /open chat/i })).toBeNull()
  })

  it('a blocked run says which step waits and for what, with its approvals under the card', () => {
    const row = kasRow({
      blocking: { nodeId: 'review', label: 'Review', kind: 'permission', sessionId: 's-review', toolCallId: 'tc' },
      controls: kasControls({ primary: 'open', needsAttention: true }),
    })
    renderWithProviders(<KasRunCardCompact row={row} approvals={[kasApproval()]} />)
    unfold()
    expect(screen.getByTestId('kas-inline-status')).toHaveTextContent('Review — Waiting for approval')
    // Gap 7: a running run blocked on an approval reads "Needs you", not "Paused".
    expect(screen.getByTestId('kas-run-state')).toHaveTextContent(i18nT('apps.workflows.kas.state_needs_you'))
    expect(screen.getByTestId('kas-approval')).toBeInTheDocument()
    // `open` is the primary, but we are in the chat: no Respond button, just Stop.
    expect(screen.queryByRole('button', { name: /respond in chat/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /^pause$/i })).toBeNull()
    expect(screen.getByRole('button', { name: /^stop run$/i })).toBeInTheDocument()
  })

  it('a question reads "Needs you"; a paused run shows its reason', () => {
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
    expect(screen.getByRole('button', { name: /^resume$/i })).toBeInTheDocument()
  })

  it("a running run's card has one Stop, under its header's More actions, and none on the running step's row", async () => {
    // Given: a running run whose running step Kiro Agent lets the person cancel
    renderWithProviders(<KasRunCardCompact row={kasIncludeRow()} approvals={[]} />)
    // When: the person unfolds the card, opens the included workflow that holds that step, and opens More actions
    unfold()
    fireEvent.click(screen.getByTestId('kas-include-group'))
    expect(screen.queryAllByRole('button', { name: /stop/i })).toHaveLength(0)
    openMore()
    // Then: the card's only Stop is the run's menu item, and the tree has none
    expect(await screen.findAllByRole('menuitem', { name: /stop/i })).toHaveLength(1)
    expect(within(screen.getByTestId('kas-inline-tree')).queryByRole('button', { name: /stop/i })).toBeNull()
  })

  it('Stop shows its words, Stop run, where it is a button', () => {
    // Given: a card that shows the run read-only, with Stop as its one run control
    renderWithProviders(<KasRunCardCompact row={kasRow()} approvals={[]} readOnly />)
    // When: the person reads its controls
    const stop = screen.getByRole('button', { name: /^stop run$/i })
    // Then: the Stop button's own text says Stop run
    expect(stop).toHaveTextContent(/^\s*Stop run$/)
  })

  it('Stop is confirmed before anything is sent', async () => {
    const control = vi.spyOn(api, 'kasRunControl').mockResolvedValue({ workflowId: 'wf-1', row: null })
    renderWithProviders(<KasRunCardCompact row={kasRow()} approvals={[]} />)
    openMore()
    fireEvent.click(await screen.findByRole('menuitem', { name: /^stop run$/i }))
    const dialog = await screen.findByRole('dialog')
    expect(control).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: /stop run/i }))
    await waitFor(() => expect(control).toHaveBeenCalledWith('wf-1', 'cancel'))
  })

  it("a running run's header holds its line, one control and More actions, whose Open run opens the Workflows tab on this run", async () => {
    // Given: a running run's card in its chat
    const store = createTestStore()
    renderWithProviders(<KasRunCardCompact row={kasRow({ slotKey: 'chat-abc' })} approvals={[]} />, { store })
    // When: the person reads the header, opens More actions and picks Open run
    expect(headerControls()).toEqual(['Pause', 'More actions for Review and fix'])
    openMore()
    const items = (await screen.findAllByRole('menuitem')).map(i => i.textContent)
    fireEvent.click(screen.getByRole('menuitem', { name: /in the workflows panel/i }))
    // Then: the menu held Stop run and Open run, and Open run selected this run for the chat and opened the Workflows tab
    expect(items).toEqual(['Stop run', 'Open Review and fix in the Workflows panel'])
    expect(getKasSelection(store.getState().chat.activeSlot ?? 'chat-abc')).toEqual({ workflowId: 'wf-1' })
    expect(store.getState().chat.activityOpen).toBe(true)
    expect(store.getState().chat.activityTab).toBe('workflows')
  })

  it('a card with one run control keeps it a button beside More actions, which holds Open run', () => {
    // Given: a run that waits on the person, whose only control in its chat is Stop
    const row = kasRow({
      blocking: { nodeId: 'review', label: 'Review', kind: 'question', sessionId: null, toolCallId: null },
      controls: kasControls({ primary: 'open', needsAttention: true }),
    })
    // When: its card draws
    renderWithProviders(<KasRunCardCompact row={row} approvals={[]} />)
    // Then: the header holds Stop run and the menu's trigger
    expect(headerControls()).toEqual(['Stop run', 'More actions for Review and fix'])
  })

  it('a failed control and a failed approval answer each say so in words on the card', async () => {
    // Given: a card whose Pause and approval answer both come back refused
    vi.spyOn(api, 'kasRunControl').mockRejectedValue(new ApiError(409, 'The run is not running.', JSON.stringify({ code: 'kas_workflow_error' })))
    vi.spyOn(api, 'kasAnswerApproval').mockRejectedValue(new ApiError(409, 'That approval was already answered.', JSON.stringify({ code: 'kas_workflow_error' })))
    renderWithProviders(<KasRunCardCompact row={kasRow()} approvals={[kasApproval()]} />)
    // When: the person presses Pause and answers the approval
    fireEvent.click(screen.getByRole('button', { name: /^pause$/i }))
    fireEvent.click(within(screen.getByTestId('kas-approval')).getByRole('button', { name: /allow once/i }))
    // Then: each failure is a visible notice, the approval's under that approval
    expect(await screen.findByTestId('kas-control-error')).toHaveTextContent('The run is not running.')
    expect(await within(screen.getByTestId('kas-approval')).findByText('That approval was already answered.')).toBeInTheDocument()
  })

  it('the controls do not open the panel', async () => {
    vi.spyOn(api, 'kasRunControl').mockResolvedValue({ workflowId: 'wf-1', row: null })
    const store = createTestStore()
    renderWithProviders(<KasRunCardCompact row={kasRow({ slotKey: 'chat-abc' })} approvals={[]} />, { store })
    fireEvent.click(screen.getByRole('button', { name: /^pause$/i }))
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
    const card = await screen.findByTestId('kas-inline-card', {}, { timeout: CHAINED_READS_TIMEOUT_MS })
    expect(card).toHaveAttribute('data-workflow-id', STARTED.workflowId)
    expect(screen.getByTestId('kas-approval')).toBeInTheDocument()
    expect(screen.queryByText('generic')).toBeNull()
  })

  it("says Starting workflow and points at the panel while the chat's run history is still being read", async () => {
    // Given: Kiro Workflows on, a live state without the run, and the chat's run history read not answered yet
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [], approvals: [], revision: 1 })
    const listed = vi.spyOn(api, 'kasChatRuns').mockReturnValue(new Promise(() => {}))
    // When: the run_workflow call draws its card
    renderWithProviders(
      <SlotProvider slotId="chat-6">
        <KasInlineRunCard workflowId={STARTED.workflowId} fallback={<p>generic</p>} />
      </SlotProvider>,
    )
    // Then: the placeholder reads "Starting workflow", not the raw wf_ id, and opens the panel
    const placeholder = await screen.findByTestId('kas-inline-run-placeholder', {}, { timeout: CHAINED_READS_TIMEOUT_MS })
    await waitFor(() => expect(listed).toHaveBeenCalledWith('chat-6'))
    expect(placeholder).toHaveTextContent(i18nT('apps.workflows.kas.starting_workflow'))
    expect(placeholder).not.toHaveTextContent(STARTED.workflowId)
    expect(screen.getByRole('button', { name: /open workflows panel/i })).toBeInTheDocument()
    expect(screen.queryByText('generic')).toBeNull()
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
    await waitFor(() => expect(listed).toHaveBeenCalledWith('chat-6'), { timeout: CHAINED_READS_TIMEOUT_MS })
    await waitFor(() => expect(screen.getByText('generic')).toBeInTheDocument())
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
    expect(await screen.findByTestId('kas-inline-card', {}, { timeout: CHAINED_READS_TIMEOUT_MS })).toHaveAttribute('data-workflow-id', STARTED.workflowId)
    expect(listed).toHaveBeenCalledWith('chat-6')
  })

  it("spans the chat column, as the chat's other cards do, before and after its run is read", async () => {
    // Given: Kiro Workflows on, and a run neither the live state nor the chat's listed runs hold yet
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [], approvals: [], revision: 1 })
    vi.spyOn(api, 'kasChatRuns').mockResolvedValue({ runs: [], approvals: [], revision: 1 })
    const { unmount } = renderWithProviders(<KasInlineRunCard workflowId={STARTED.workflowId} fallback={<p>generic</p>} />)
    // When: its placeholder draws, then the card of a run that was read
    const placeholder = await screen.findByTestId('kas-inline-run-placeholder', {}, { timeout: CHAINED_READS_TIMEOUT_MS })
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
    const notice = await screen.findByTestId('kas-inline-run-error', {}, { timeout: CHAINED_READS_TIMEOUT_MS })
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
    const notice = await screen.findByTestId('kas-inline-run-error', {}, { timeout: CHAINED_READS_TIMEOUT_MS })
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

  it('shows a held run read-only when Workflows is off: view + Stop, note + settings link (gap 5)', async () => {
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'crew', backend: 'kas', kas_backend: true, kas_workflows: false })
    vi.spyOn(api, 'kasState').mockResolvedValue({
      runs: [kasRow({ workflowId: STARTED.workflowId, slotKey: 'chat-1', status: 'running' })],
      approvals: [kasApproval({ workflowId: STARTED.workflowId })],
      revision: 1,
    })
    renderWithProviders(<KasInlineRunCard workflowId={STARTED.workflowId} fallback={<p>generic</p>} />)
    const card = await screen.findByTestId('kas-inline-card', {}, { timeout: CHAINED_READS_TIMEOUT_MS })
    expect(card).toHaveAttribute('data-workflow-id', STARTED.workflowId)
    expect(screen.getByTestId('kas-inline-off-note')).toBeInTheDocument()
    expect(screen.getByTestId('kas-inline-off-settings')).toBeInTheDocument()
    // Stop stays; pause/resume and the approval card are gone.
    expect(screen.getByRole('button', { name: /^stop run$/i })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^pause$/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /^resume$/i })).toBeNull()
    expect(screen.queryByTestId('kas-approval')).toBeNull()
    expect(screen.queryByText('generic')).toBeNull()
  })

  it('falls back to the generic line when off and no run is held (gap 5)', async () => {
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'crew', backend: 'kas', kas_backend: true, kas_workflows: false })
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [], approvals: [], revision: 1 })
    vi.spyOn(api, 'kasChatRuns').mockResolvedValue({ runs: [], approvals: [], revision: 1 })
    renderWithProviders(<KasInlineRunCard workflowId={STARTED.workflowId} fallback={<p>generic</p>} />)
    expect(await screen.findByText('generic', {}, { timeout: CHAINED_READS_TIMEOUT_MS })).toBeInTheDocument()
    expect(screen.queryByTestId('kas-inline-card')).toBeNull()
  })

  it('keeps the tool line beside the notice when the card fails to load', async () => {
    // Given: Kiro Workflows on, and the card's code fails to load
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    cardLoad.fails = true
    try {
      // When: the chat draws a run_workflow row
      renderWithProviders(<RunCardPart workflowId={STARTED.workflowId} fallback={<p>generic</p>} />)
      // Then: the failure notice shows and the row keeps its tool line
      expect(await screen.findByText("Couldn't load the workflow runs", {}, { timeout: LAZY_CARD_TIMEOUT_MS })).toBeInTheDocument()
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
    // When: the person presses Pause
    fireEvent.click(screen.getByRole('button', { name: /^pause$/i }))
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
