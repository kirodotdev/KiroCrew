import type { ReactNode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api } from '../../../api/client'
import { SlotProvider } from '../../../providers/SlotContext'
import { renderWithProviders } from '../../../test/helpers'
import { namedCeiling } from '../../../test/namedCeiling'
import { kasControls, kasRow } from '../../../test/kasFixtures'
import type { ChatMessage } from '../../../types'
import type { KasRunNode as ClientNode } from '../../../api/client'
import { KasEventMarkerRow } from './KasTurnMarker'
import { KasWorkflowToolLine } from './KasWorkflowToolLine'
import { kasWorkflowToolKind, parseKasEventMarker, KasWorkflowToolLine as ToolLinePart } from './kasChatParts'
import { KasStepsTree } from './KasStepsTree'
import { KasRunCardCompact } from './KasInlineRunCard'
import { isTerminalRun } from './kasModel'
import { KAS_ENGINE_KEY } from './useKasWorkflows'
import { createTranscriptRenderers } from '../../../pages/chat/transcriptRenderers'

afterEach(() => {
  vi.restoreAllMocks()
})

const msg = (over: Partial<ChatMessage>): ChatMessage => ({ role: 'tool', content: '', cls: '', ...over }) as ChatMessage

const node = (over: Partial<ClientNode> & Pick<ClientNode, 'id'>): ClientNode => ({
  path: over.id,
  type: 'step',
  agent: null,
  label: over.id,
  maxIterations: null,
  status: 'pending',
  sessionId: null,
  iteration: null,
  reason: null,
  children: [],
  ...over,
})

// ── gap 10: run-end / step-note marker rows ──
describe('gap 10 — kas_event marker rows', () => {
  it('parses an outcome and a note, ignoring everything else', () => {
    expect(parseKasEventMarker(msg({ meta: { kas_event: { type: 'outcome', name: 'triage', status: 'failed', durationSecs: 76 } } }))).toEqual({
      type: 'outcome',
      name: 'triage',
      status: 'failed',
      durationSecs: 76,
      workflowId: null,
    })
    expect(parseKasEventMarker(msg({ meta: { kas_event: { type: 'note', name: 'triage', severity: 'warning', message: 'need input', step: 'Review', agent: 'rev' } } }))).toEqual({
      type: 'note',
      name: 'triage',
      severity: 'warning',
      message: 'need input',
      step: 'Review',
      agent: 'rev',
      workflowId: null,
      nodeId: null,
    })
    expect(parseKasEventMarker(msg({ meta: {} }))).toBeNull()
    expect(parseKasEventMarker(msg({}))).toBeNull()
  })

  it('renders a failed outcome and a warning note on the right branch', () => {
    // Assert the deterministic branch (data attributes), not the interpolated English.
    const { unmount } = renderWithProviders(<KasEventMarkerRow marker={{ type: 'outcome', name: 'triage', status: 'failed', durationSecs: 76, workflowId: null }} />)
    const row = screen.getByTestId('kas-event-marker')
    expect(row).toHaveAttribute('data-kind', 'outcome')
    expect(row).toHaveAttribute('data-status', 'failed')
    unmount()
    renderWithProviders(<KasEventMarkerRow marker={{ type: 'note', name: 'triage', severity: 'warning', message: 'need input', step: 'Review', agent: 'rev' }} />)
    const note = screen.getByTestId('kas-event-marker')
    expect(note).toHaveAttribute('data-kind', 'note')
    expect(note).toHaveAttribute('data-severity', 'warning')
  })

  it('a warning step-note is one row naming the step and its agent, with a Needs you pill', () => {
    renderWithProviders(<KasEventMarkerRow marker={{ type: 'note', name: 'triage', severity: 'warning', message: 'need input', step: 'Review', agent: 'rev' }} />)
    // The step, then its agent, then the note; the step parked on the person reads paused.
    expect(screen.getByTestId('kas-note-step').textContent).toBe('Review')
    expect(screen.getByTestId('kas-note-meta').textContent).toBe('· rev')
    expect(screen.getByTestId('kas-note-body').textContent).toBe('· need input')
    expect(screen.getByTestId('kas-note-needs-you')).toBeInTheDocument()
    expect(screen.getByTestId('kas-event-marker')).toHaveAttribute('data-status', 'paused')
  })

  it('a plain (info) step-note is the row without the pill; an error note keeps its red line', () => {
    const { unmount } = renderWithProviders(<KasEventMarkerRow marker={{ type: 'note', name: 'triage', severity: 'info', message: 'done scanning', step: 'Scan', agent: 'rev' }} />)
    expect(screen.getByTestId('kas-note-step')).toBeInTheDocument()
    expect(screen.queryByTestId('kas-note-needs-you')).not.toBeInTheDocument()
    unmount()
    renderWithProviders(<KasEventMarkerRow marker={{ type: 'note', name: 'triage', severity: 'error', message: 'it broke', step: 'Fix', agent: 'rev' }} />)
    // Error keeps the red one-line row, so its failure cue survives.
    expect(screen.queryByTestId('kas-note-step')).not.toBeInTheDocument()
    const row = screen.getByTestId('kas-event-marker')
    expect(row).toHaveAttribute('data-severity', 'error')
  })
})

// ── gap 26: other workflow tool calls ──
describe('gap 26 — workflow tool line', () => {
  it('classifies KAS workflow tools by title and leaves run_workflow / plain tools alone', () => {
    expect(kasWorkflowToolKind(msg({ content: '🔧 Validate Workflow' }))).toBe('validate')
    expect(kasWorkflowToolKind(msg({ content: '🔧 Save Workflow Definition' }))).toBe('save')
    expect(kasWorkflowToolKind(msg({ content: '🔧 Inspect Workflow' }))).toBe('inspect')
    expect(kasWorkflowToolKind(msg({ content: '🔧 Run Workflow' }))).toBeNull()
    expect(kasWorkflowToolKind(msg({ content: '🔧 Execute Bash' }))).toBeNull()
    expect(kasWorkflowToolKind(msg({ content: '🔧 Validate Workflow', role: 'assistant' }))).toBeNull()
    expect(kasWorkflowToolKind(msg({ content: 'Tool: update_workflow' }))).toBe('update')
    // A shell call's title is its command, which may name one of the tools
    expect(kasWorkflowToolKind(msg({ content: 'Tool: python validate_workflow.py' }))).toBeNull()
    expect(kasWorkflowToolKind(msg({ content: 'Tool: git commit -m "inspect workflow"' }))).toBeNull()
  })

  it('the chat page draws Tool:-led rows as the run card and the workflow tool line', () => {
    // Given: the rows the gateway now writes for Kiro Agent's run_workflow and inspect_workflow calls
    const started = msg({ content: 'Tool: Run Workflow', meta: { output: "Workflow 'wf_da58766a3e2f4f6d' started successfully. Status: running." } })
    const inspect = msg({ content: 'Tool: Inspect Workflow', meta: { input: '{"workflowId": "wf_da58766a3e2f4f6d"}' } })
    // When: the transcript's renderers pick each row's renderer
    const renderers = createTranscriptRenderers({})
    const claim = (m: ChatMessage) => renderers.find(r => r.roles.includes('tool') && (r.match ? r.match(m) : true))?.id
    // Then: each is claimed by its Kiro Workflows renderer, not the generic tool line
    expect(claim(started)).toBe('kas_run_workflow_tool')
    expect(claim(inspect)).toBe('kas_workflow_tool_line')
  })

  it('shows an invalid verdict and an Open-run link from the output', () => {
    renderWithProviders(
      <KasWorkflowToolLine
        message={msg({ content: '🔧 Validate Workflow', meta: { output: JSON.stringify({ valid: false, errors: ['bad'], workflowId: 'wf_abc123de' }) } })}
        kind="validate"
        fallback={<p>generic</p>}
      />,
    )
    expect(screen.getByTestId('kas-tool-invalid')).toBeInTheDocument()
    expect(screen.getByTestId('kas-tool-open-run')).toBeInTheDocument()
    expect(screen.queryByText('generic')).toBeNull()
  })

  it('a completed Inspect Workflow opens its recorded input and output beside Open run', () => {
    // Given: an Inspect Workflow call that recorded its input and Kiro Agent's answer
    const input = '{"workflowId": "wf_da58766a3e2f4f6d"}'
    const output = '{"workflowId": "wf_da58766a3e2f4f6d", "status": "running", "steps": 3}'
    renderWithProviders(<KasWorkflowToolLine message={msg({ content: 'Tool: Inspect Workflow', meta: { input, output } })} kind="inspect" fallback={<p>generic</p>} />)
    const line = screen.getByRole('button', { name: /checked workflow/i })
    expect(line).toHaveAttribute('aria-expanded', 'false')
    // When: the person opens the line
    fireEvent.click(line)
    // Then: the tool row's Input and Output panel shows the answer, and Open run stays the row's only other control
    expect(line).toHaveAttribute('aria-expanded', 'true')
    const details = screen.getByTestId('kas-tool-details')
    expect(details).toHaveTextContent('running')
    expect(within(details).getByRole('radio', { name: 'Input' })).toBeInTheDocument()
    expect(within(screen.getByTestId('kas-tool-row')).getAllByRole('button')).toHaveLength(2)
  })

  it('falls back to the generic line with nothing richer to say', () => {
    renderWithProviders(<KasWorkflowToolLine message={msg({ content: '🔧 Inspect Workflow', meta: {} })} kind="inspect" fallback={<p>generic</p>} />)
    expect(screen.getByText('generic')).toBeInTheDocument()
  })

  const invalidResult = msg({
    content: '🔧 Validate Workflow',
    meta: {
      tool_call_id: 'call-7',
      output: JSON.stringify({ valid: false, errors: ['Step "build" names no agent.', { message: 'Input "pr" is not declared.' }] }),
    },
  })

  it("an invalid result's errors are folded under its line and open on a click", () => {
    // Given: a Validate Workflow result Kiro Agent judged invalid, with a text error and an error object
    renderWithProviders(<KasWorkflowToolLine message={invalidResult} kind="validate" fallback={<p>generic</p>} />)
    const line = screen.getByRole('button', { name: /invalid/i })
    expect(line).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByTestId('kas-tool-errors')).toBeNull()
    // When: the person clicks the line
    fireEvent.click(line)
    // Then: the line reads open and lists each error as Kiro Agent wrote it
    expect(line).toHaveAttribute('aria-expanded', 'true')
    const errors = within(screen.getByTestId('kas-tool-errors')).getAllByRole('listitem')
    expect(errors.map(li => li.textContent)).toEqual(['Step "build" names no agent.', 'Input "pr" is not declared.'])
  })

  it('an invalid result with no error list opens on its raw output', () => {
    // Given: a Validate Workflow result that says invalid and carries no errors
    const output = JSON.stringify({ valid: false, detail: 'schema mismatch' })
    renderWithProviders(<KasWorkflowToolLine message={msg({ content: '🔧 Validate Workflow', meta: { output } })} kind="validate" fallback={<p>generic</p>} />)
    // When: the person opens the line
    fireEvent.click(screen.getByRole('button', { name: /invalid/i }))
    // Then: the output is what opens
    expect(screen.getByTestId('kas-tool-errors')).toHaveTextContent(output)
  })

  it("an invalid result's open line stays open when the transcript draws the row again", async () => {
    // Given: a transcript host that keeps each tool row's open or closed choice, as the chat page does
    const choices: Record<string, boolean> = {}
    const draw = () => {
      const renderers = createTranscriptRenderers({
        toolDisclosure: { ...choices },
        onToolDisclosureChange: (key, open) => {
          choices[key] = open
        },
      })
      const entry = renderers.find(r => r.id === 'kas_workflow_tool_line')
      if (!entry) throw new Error('no workflow tool line renderer')
      const ctx = { index: 0, messages: [invalidResult], running: false, key: 'row-1', row: (node: ReactNode) => node } as unknown as Parameters<typeof entry.render>[1]
      return entry.render(invalidResult, ctx)
    }
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas' })
    const first = renderWithProviders(<>{draw()}</>)
    // When: the person opens the line (once its lazy boundary has loaded), and the transcript unmounts the row and draws it again
    fireEvent.click(await screen.findByRole('button', { name: /invalid/i }, namedCeiling('TOOL_LINE_CHUNK', 5000)))
    first.unmount()
    renderWithProviders(<>{draw()}</>)
    // Then: the line is still open on its errors
    expect(await screen.findByRole('button', { name: /invalid/i })).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByTestId('kas-tool-errors')).toHaveTextContent('Step "build" names no agent.')
  })

  const inspected = msg({ content: 'Tool: Inspect Workflow', meta: { input: '{"workflowId": "wf_da58766a3e2f4f6d"}' } })

  it('with Kiro Workflows off, an Inspect Workflow call is the plain tool line, with no Open run', async () => {
    // Given: an older chat's call, read with the switch off
    const off = { engine: 'crew' as const, backend: 'kas', kas_backend: true, kas_workflows: false }
    vi.spyOn(api, 'workflowEngine').mockResolvedValue(off)
    // When: the chat draws it and the engine probe has answered
    const { queryClient } = renderWithProviders(<ToolLinePart message={inspected} kind="inspect" fallback={<p>generic</p>} />)
    await waitFor(() => expect(queryClient.getQueryData(KAS_ENGINE_KEY)).toEqual(off))
    // Then: the generic line shows, and no button leads to a tab that shows no run
    expect(screen.getByText('generic')).toBeInTheDocument()
    expect(screen.queryByTestId('kas-tool-open-run')).toBeNull()
  })

  it("in a pane, whose side panel shows the main chat's workflows, the call has no Open run", () => {
    // Given / When: a pane draws an Inspect Workflow call, and an invalid Validate Workflow one that names a run
    const validated = msg({ content: 'Tool: Validate Workflow', meta: { output: JSON.stringify({ valid: false, errors: ['bad'], workflowId: 'wf_abc123de' }) } })
    renderWithProviders(
      <SlotProvider slotId="chat-1">
        <KasWorkflowToolLine message={inspected} kind="inspect" fallback={<p>generic</p>} />
        <KasWorkflowToolLine message={validated} kind="validate" fallback={null} />
      </SlotProvider>,
    )
    // Then: the first is the generic line, and the second keeps its verdict alone
    expect(screen.getByText('generic')).toBeInTheDocument()
    expect(screen.getByTestId('kas-tool-invalid')).toBeInTheDocument()
    expect(screen.queryByTestId('kas-tool-open-run')).toBeNull()
  })
})

// ── gaps 1 / 11 / 23: step-tree polish ──
describe('gaps 1/11/23 — step tree', () => {
  const treeRow = () =>
    kasRow({
      queuedSteps: [{ id: 'q1', type: 'step', agent: null, label: 'Queued A', maxIterations: null, children: [] }],
      nodes: [
        node({ id: 'ret', label: 'Build', status: 'running', retryWait: { reason: 'rate limited', since: 't' } }),
        node({ id: 'apr', label: 'Deploy', status: 'running', waitingFor: 'approval' }),
        node({ id: 'done', label: 'Plan', status: 'completed', startedAt: '2026-10-16T10:00:00Z', endedAt: '2026-10-16T10:01:00Z' }),
        node({ id: 'next', label: 'Ship', status: 'pending', replacementPending: true }),
        node({ id: 'w', label: 'Watch CI', type: 'watch', status: 'running', watchOutcome: { outcome: 'new-activity', at: null } }),
      ],
    })

  it('renders retry-wait, a needs-approval tag, a watch outcome, per-step duration, will-be-replaced and queued rows', () => {
    renderWithProviders(<KasStepsTree nodes={treeRow().nodes} selectedPath={null} onSelect={() => {}} row={treeRow()} />)
    expect(screen.getByTestId('kas-step-retry-wait')).toBeInTheDocument()
    expect(screen.getByTestId('kas-step-wait')).toBeInTheDocument()
    expect(screen.getByTestId('kas-watch-outcome')).toBeInTheDocument()
    expect(screen.getByTestId('kas-step-duration')).toHaveTextContent('1m')
    expect(screen.getByTestId('kas-will-replace')).toBeInTheDocument()
    expect(screen.getByTestId('kas-queued-steps')).toBeInTheDocument()
    expect(screen.getByTestId('kas-queued-step')).toHaveTextContent('Queued A')
  })

  it('names a watch "watch" beside its name, with "Watches for activity" as its tooltip', () => {
    renderWithProviders(<KasStepsTree nodes={treeRow().nodes} selectedPath={null} onSelect={() => {}} row={treeRow()} />)
    const marker = screen.getByTestId('kas-watch-marker')
    expect(marker).toHaveTextContent(/^watch$/)
    expect(marker).toHaveAttribute('title', 'Watches for activity')
  })

  it('draws a running watch, and a parallel only that watch keeps busy, as a still hourglass', () => {
    // Given: a parallel whose one running node is a watch, beside a finished step
    const fan = kasRow({
      nodes: [
        {
          ...node({ id: 'checks', type: 'parallel', status: 'running' }),
          children: [node({ id: 'ci', label: 'Watch CI', type: 'watch', status: 'running' }), node({ id: 'lint', status: 'completed' })],
        },
      ],
    })
    // When: the tree draws it
    renderWithProviders(<KasStepsTree nodes={fan.nodes} selectedPath={null} onSelect={() => {}} row={fan} />)
    // Then: the watch and its parallel draw the hourglass, which does not spin, and the step its check
    const glyphOf = (el: Element) => el.querySelector('[data-glyph]')
    const watch = screen.getByText('Watch CI').closest('[data-testid="kas-tree-step"]') as HTMLElement
    expect(glyphOf(watch)).toHaveAttribute('data-glyph', 'waiting')
    expect(glyphOf(watch)?.getAttribute('class')).not.toMatch(/animate-spin/)
    expect(within(watch).getByText('Waiting')).toBeInTheDocument()
    expect(glyphOf(screen.getByTestId('kas-step-group'))).toHaveAttribute('data-glyph', 'waiting')
    expect(glyphOf(screen.getByText('lint').closest('[data-testid="kas-tree-step"]') as HTMLElement)).toHaveAttribute('data-glyph', 'completed')
  })

  it('names a parallel and a longer branch beside their names', () => {
    // Given: a parallel whose second branch runs two steps
    const fan = kasRow({
      nodes: [
        {
          ...node({ id: 'checks', type: 'parallel', status: 'running' }),
          children: [node({ id: 'test' }), { ...node({ id: 'review', type: 'sequence' }), children: [node({ id: 'a' }), node({ id: 'b' })] }],
        },
      ],
    })
    // When: the tree draws it
    renderWithProviders(<KasStepsTree nodes={fan.nodes} selectedPath={null} onSelect={() => {}} row={fan} />)
    // Then: the parallel and the branch each say what they are
    const kinds = screen.getAllByTestId('kas-tree-kind').map(el => [el.getAttribute('data-kind'), el.textContent])
    expect(kinds).toEqual([['parallel', 'parallel'], ['branch', 'branch']])
  })

  it('draws the steps of a plain sequence at its own level, with no row for the sequence', () => {
    const row = kasRow({
      nodes: [
        {
          ...node({ id: 'grp', label: 'Checks', type: 'sequence', status: 'running' }),
          children: [node({ id: 'c1', label: 'Lint', waitingFor: 'input' }), node({ id: 'c2', label: 'Test' })],
        },
      ],
    })
    renderWithProviders(<KasStepsTree nodes={row.nodes} selectedPath={null} onSelect={() => {}} row={row} />)
    expect(screen.queryByText('Checks')).toBeNull()
    expect(screen.getAllByTestId('kas-tree-step').map(el => el.textContent)).toEqual([expect.stringContaining('Lint'), expect.stringContaining('Test')])
  })
})

// ── gap 14: the chat card embeds the step tree ──
describe('gap 14 — step tree in the chat card', () => {
  it('folds the card to its header line, live or finished, and its line unfolds the tree', () => {
    // Given: a live run's card and a finished run's card
    const done = kasRow({ status: 'completed', controls: kasControls({ display: 'completed', primary: null, canStop: false }) })
    expect(isTerminalRun(done)).toBe(true)
    for (const row of [kasRow(), done]) {
      const { unmount } = renderWithProviders(<KasRunCardCompact row={row} approvals={[]} />)
      // When: the card draws, then the person clicks its header line
      const toggle = screen.getByTestId('kas-inline-toggle')
      // Then: the tree is folded away until the click, which unfolds it
      expect(toggle).toHaveAttribute('aria-expanded', 'false')
      expect(screen.queryByTestId('kas-steps-tree')).toBeNull()
      fireEvent.click(toggle)
      expect(toggle).toHaveAttribute('aria-expanded', 'true')
      expect(screen.getByTestId('kas-steps-tree')).toBeInTheDocument()
      unmount()
    }
  })
})
