/**
 * A step is named by its step, never by its agent. Kiro Agent's run tree gives
 * a step its id and its agent and no label, and the gateway labels a waiting
 * or running step with that agent: the reply box, the steps tree and the
 * run's waiting lines name the step by the id the tree carries.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { screen, within } from '@testing-library/react'

import { api, type KasNodeAction, type KasRunNode, type KasRunRow } from '../../../api/client'
import { createConnectedTestStore, renderWithProviders } from '../../../test/helpers'
import { kasApproval, kasControls, kasRow, kasTranscript } from '../../../test/kasFixtures'
import { liveStatusLine, planTreeNodes } from './kasModel'
import { KasRunDetail } from './KasRunDetail'
import { KasApprovalCard, KasRunCard } from './KasRunView'
import { KasStepChat } from './KasStepChat'
import { KasStepsTree } from './KasStepsTree'
import { runCardDetail } from './KasTaskRunnerRuns'
import { KasPlanOutline } from './KasWorkflowsPanel'

/** The list-notes step as Kiro Agent's run tree gives it: its id, its agent wf-design, no label. */
function listNotes(over: Partial<KasRunNode> = {}): KasRunNode {
  return {
    ...kasRow().nodes[0],
    id: 'list-notes',
    path: 'list-notes',
    label: 'list-notes',
    agent: 'wf-design',
    status: 'paused',
    sessionId: 's-notes',
    children: [],
    ...over,
  }
}

/** A run whose list-notes step waits on the person, the wait labelled with the step's agent as the gateway labels it. */
function waitingRow(kind: 'permission' | 'question', nodes: KasRunNode[] = [listNotes()]): KasRunRow {
  return kasRow({
    status: 'paused',
    controls: kasControls({ display: 'paused', primary: 'resume', needsAttention: true }),
    activeSteps: [],
    attention: [{ kind, nodeId: 'list-notes', sessionId: 's-notes', nodePath: ['list-notes'], since: null, toolCallId: null }],
    blocking: { nodeId: 'list-notes', label: 'wf-design', kind, sessionId: 's-notes', toolCallId: null },
    nodes,
  })
}

beforeEach(() => {
  vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ nodeId: 'list-notes', status: 'idle' }))
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe("the step's reply box", () => {
  it('names the step in its placeholder', async () => {
    // Given: a run whose list-notes step, run by the wf-design agent, paused for a reply
    const row = waitingRow('question', [listNotes({ actions: ['reply', 'complete', 'fail'] as KasNodeAction[] })])
    const waiting = { ...row, pause: { reason: 'awaiting_input', nodeId: 'list-notes', path: 'list-notes', message: null } }
    // When: the run view opens on that step
    renderWithProviders(
      <KasRunDetail row={waiting} approvals={[]} slotKey="chat-abc" selectedNodeId="list-notes" onSelectStep={() => {}} onBack={() => {}} />,
      { store: createConnectedTestStore() },
    )
    // Then: the box's placeholder names the step, not its agent
    const box = await screen.findByLabelText('Reply to this step')
    expect(box).toHaveAttribute('placeholder', 'Reply to list-notes…')
  })
})

describe('the steps tree', () => {
  it('names a queued step by its id, with the agent it will run beside the name', () => {
    // Given: a run with a queued plan whose list-notes step names only its agent
    const row = kasRow({ queuedSteps: [{ id: 'list-notes', type: 'step', agent: 'wf-design', label: null, maxIterations: null, children: [] }] })
    // When: the run's steps tree draws
    renderWithProviders(<KasStepsTree nodes={row.nodes} selectedPath={null} onSelect={() => {}} row={row} />)
    // Then: the queued row reads the step's id, then its agent, then the queued badge
    const queued = screen.getByTestId('kas-queued-step')
    expect(queued).toHaveTextContent(/^list-notes\s*wf-design\s*queued$/)
    expect(within(queued).getByTestId('kas-queued-step-agent')).toHaveTextContent('wf-design')
  })

  it("names a proposed plan's step by its id, not its agent", () => {
    // Given: a plan whose list-notes step names only its agent
    // When: the plan is read as a steps tree
    const nodes = planTreeNodes({ nodes: [{ id: 'list-notes', type: 'step', agent: 'wf-design' }] })
    // Then: the step's name is its id
    expect(nodes[0].label).toBe('list-notes')
  })

  it("draws a plan approval's rows with each step's name, then the agent it will run and its model", () => {
    // Given: a plan approval whose list-notes step runs wf-design on a model, and whose write-summary step runs wf-coder
    const approval = kasApproval({
      command: null,
      isPlan: true,
      plan: {
        kind: 'plan',
        nodes: [
          { id: 'list-notes', type: 'step', agent: 'wf-design', model: 'claude-sonnet' },
          { id: 'write-summary', type: 'step', agent: 'wf-coder' },
        ],
      },
    })
    // When: the approval is drawn
    renderWithProviders(<KasApprovalCard approval={approval} pending={false} onAnswer={() => {}} />)
    // Then: each row reads its step's name, then its agent, then its model when it has one
    const rows = within(screen.getByTestId('kas-plan-tree')).getAllByTestId('kas-tree-step')
    expect(rows).toHaveLength(2)
    expect(rows[0]).toHaveTextContent(/list-notes\s*wf-design\s*claude-sonnet$/)
    expect(within(rows[0]).getByTestId('kas-step-agent')).toHaveTextContent('wf-design')
    expect(rows[1]).toHaveTextContent(/write-summary\s*wf-coder$/)
    expect(within(rows[1]).getByTestId('kas-step-agent')).toHaveTextContent('wf-coder')
    expect(within(rows[1]).queryByTestId('kas-step-model')).toBeNull()
  })

  it("names a recipe's outline step by its id, with its agent beside it as a muted detail", () => {
    // Given: a bundled recipe whose list-notes step names only its agent
    // When: Customize > Workflows draws its plan outline
    renderWithProviders(<KasPlanOutline nodes={[{ id: 'list-notes', type: 'step', agent: 'wf-design', label: null, maxIterations: null, children: [] }]} />)
    // Then: the step reads its id, then its agent in the muted detail style
    const outline = screen.getByRole('list', { name: 'Steps' })
    expect(outline).toHaveTextContent(/^list-notes\s*wf-design$/)
    expect(within(outline).getByText('wf-design')).toHaveClass('text-muted')
  })
})

describe("the step chat's note to the parent chat", () => {
  it('names the sender by the step id, not its agent, when the step has no label', async () => {
    // Given: the list-notes step's chat, run by wf-design, with a note it sent to the parent chat and no step label passed
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(
      kasTranscript({
        nodeId: 'list-notes',
        status: 'idle',
        agent: 'wf-design',
        entries: [
          {
            kind: 'tool', id: 'p', ts: null, toolCallId: 'p', name: 'send_message', title: null, toolKind: null,
            status: 'completed', input: '{"message":"Pick a colour","severity":"warning"}', output: null,
          },
        ],
      }),
    )
    // When: the chat draws the note
    renderWithProviders(<KasStepChat workflowId="wf-1" nodeId="list-notes" stepRunning={false} chatTitle="Planner" agent="wf-design" runName="capture" />)
    // Then: the card's sender ("This session", its tip the sender's name) is the step id, and the agent stays in the note's meta line
    const parent = await screen.findByTestId('kas-step-parent')
    expect(within(parent).getByTestId('session-card-title')).toHaveAccessibleDescription('list-notes')
    expect(within(parent).getByTestId('kas-step-parent-meta')).toHaveTextContent('wf-design · capture')
  })
})

describe("the step chat's breadcrumb", () => {
  it('ends with the step, not its agent', async () => {
    // Given: the list-notes step's chat, the step run by wf-design
    // When: the chat draws
    renderWithProviders(<KasStepChat workflowId="wf-1" nodeId="list-notes" stepRunning={false} chatTitle="Planner" agent="wf-design" stepLabel="list-notes" />)
    // Then: the breadcrumb's last part is the step
    expect(await screen.findByTestId('kas-step-breadcrumb')).toHaveTextContent(/^From Planner › list-notes$/)
  })
})

describe('the waiting line of a run', () => {
  it.each([
    ['permission', 'Waiting for approval: list-notes'],
    ['question', 'Needs you: list-notes'],
  ] as const)("names the step that waits on a %s in the run list's card", (kind, text) => {
    // Given: a run whose list-notes step waits on the person
    // When: the Workflows tab's card reads its detail line
    // Then: the line names the step
    expect(runCardDetail(waitingRow(kind))).toBe(text)
  })

  it('names the step by its id while the run list has no tree for the run', () => {
    // Given: a run read by project, whose tree is not read yet
    // When: its card reads its detail line
    // Then: the line names the step by the id the wait carries
    expect(runCardDetail(waitingRow('permission', []))).toBe('Waiting for approval: list-notes')
  })

  it("names the step in a run card's waiting line", () => {
    // Given: a run whose list-notes step waits for approval
    // When: its card is drawn in a project's run list
    renderWithProviders(<KasRunCard row={waitingRow('permission')} approvals={[]} />)
    // Then: the waiting line names the step
    const card = screen.getByTestId('kas-run-card')
    expect(within(card).getByText('Waiting for approval: list-notes')).toBeInTheDocument()
    expect(within(card).queryByText('Waiting for approval: wf-design')).toBeNull()
  })

  it.each(['permission', 'question'] as const)("names the step in the run's status line on a %s", kind => {
    // Given: a run whose list-notes step waits on the person
    // When: the run's status line is read
    const line = liveStatusLine(waitingRow(kind))
    // Then: it names the step, not its agent
    expect(line?.text).toMatch(/^list-notes\b/)
    expect(line?.text).not.toContain('wf-design')
  })

  it('names a running step by its id while the run has no tree', () => {
    // Given: a run read by project whose list-notes step runs, labelled with its agent
    const row = kasRow({ nodes: [], activeSteps: [{ nodeId: 'list-notes', label: 'wf-design', sessionId: 's-notes' }] })
    // When: the run's status line is read
    // Then: it names the step
    expect(liveStatusLine(row)?.text).toBe('list-notes')
  })
})
