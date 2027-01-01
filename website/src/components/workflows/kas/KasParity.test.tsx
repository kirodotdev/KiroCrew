/**
 * The Kiro Agent parity controls: loop exhausted, no Stop on a step, retry /
 * run again, include groups, the plan tree, pause reasons and a step's "Needs
 * you". Every button is asserted to follow `run.actions` / `node.actions`,
 * never the status alone.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api } from '../../../api/client'
import { i18nT } from '../../../i18n/t'
import { renderWithProviders } from '../../../test/helpers'
import {
  kasAwaitingRow,
  kasFailedRow,
  kasIncludeRow,
  kasLoopExhaustedRow,
  kasLoopRow,
  kasPlanApproval,
  kasRow,
} from '../../../test/kasFixtures'
import { KasApprovalCard, KasRunCard } from './KasRunView'
import { KasStepsTree } from './KasStepsTree'
import { KasLoopExhaustedControls, KasPauseReasonLine } from './KasParityControls'
import {
  includeMemberLabel,
  liveStatusLine,
  parseGrantCount,
  pauseLine,
  planTreeNodes,
  stepDisplayLabel,
} from './kasModel'

let stepAction: ReturnType<typeof vi.spyOn>
let retryRun: ReturnType<typeof vi.spyOn>
let restartRun: ReturnType<typeof vi.spyOn>

beforeEach(() => {
  stepAction = vi.spyOn(api, 'kasStepAction').mockResolvedValue({})
  retryRun = vi.spyOn(api, 'kasRetryRun').mockResolvedValue({})
  restartRun = vi.spyOn(api, 'kasRestartRun').mockResolvedValue({})
  vi.spyOn(api, 'kasRunControl').mockResolvedValue({ workflowId: 'wf-1', row: null })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('1. loop exhausted', () => {
  it('Grant more passes sends the typed count to the loop node', async () => {
    renderWithProviders(<KasLoopExhaustedControls row={kasLoopExhaustedRow()} />)
    const count = screen.getByTestId('kas-grant-count')
    expect(count).toHaveValue(1)
    fireEvent.change(count, { target: { value: '2' } })
    fireEvent.click(screen.getByRole('button', { name: /grant more passes/i }))
    await waitFor(() => expect(stepAction).toHaveBeenCalledWith('wf-loop', 'loop', 'grant', { path: 'loop', iterations: 2 }))
  })

  it('End the loop and continue completes the loop node', async () => {
    renderWithProviders(<KasLoopExhaustedControls row={kasLoopExhaustedRow()} />)
    fireEvent.click(screen.getByRole('button', { name: /end the loop and continue/i }))
    await waitFor(() => expect(stepAction).toHaveBeenCalledWith('wf-loop', 'loop', 'complete', { path: 'loop', status: 'completed' }))
  })

  it('an invalid count disables Grant; no node.actions means no strip at all', () => {
    const { unmount } = renderWithProviders(<KasLoopExhaustedControls row={kasLoopExhaustedRow()} />)
    fireEvent.change(screen.getByTestId('kas-grant-count'), { target: { value: '0' } })
    expect(screen.getByRole('button', { name: /grant more passes/i })).toBeDisabled()
    unmount()
    const bare = kasLoopExhaustedRow()
    bare.nodes = bare.nodes.map(n => (n.id === 'loop' ? { ...n, actions: [] } : n))
    renderWithProviders(<KasLoopExhaustedControls row={bare} />)
    expect(screen.queryByTestId('kas-loop-exhausted')).toBeNull()
    expect(parseGrantCount('3')).toBe(3)
    expect(parseGrantCount('1.5')).toBeNull()
    expect(parseGrantCount('1001')).toBeNull()
  })
})

describe('2. no Stop on a step', () => {
  it("a running step's row offers no Stop, even where Kiro Agent lets that step be cancelled", () => {
    // Given: a run whose running step lists `cancel` in its actions
    const row = kasIncludeRow()
    renderWithProviders(<KasStepsTree nodes={row.nodes} selectedPath={null} onSelect={() => {}} row={row} />)
    // When: the person opens the included workflow that holds that step
    fireEvent.click(screen.getByTestId('kas-include-group'))
    // Then: the step's row is listed, and nothing in the tree is a Stop
    const running = screen.getAllByTestId('kas-tree-step').find(r => r.getAttribute('data-status') === 'running')
    expect(running && within(running).getByText('Test')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /stop/i })).toBeNull()
    expect(stepAction).not.toHaveBeenCalled()
  })
})

describe('3. retry and run again', () => {
  it('Retry failed steps retries the whole run', async () => {
    renderWithProviders(<KasRunCard row={kasFailedRow()} approvals={[]} />)
    fireEvent.click(screen.getByRole('button', { name: /retry failed steps/i }))
    await waitFor(() => expect(retryRun).toHaveBeenCalledWith('wf-failed', undefined))
  })

  it('Run again asks first, then restarts', async () => {
    renderWithProviders(<KasRunCard row={kasFailedRow()} approvals={[]} />)
    // Run again sits under More actions, beside the row's one button (Retry failed steps).
    fireEvent.pointerDown(screen.getByRole('button', { name: /more actions/i }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(await screen.findByRole('menuitem', { name: /run again/i }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: /run again/i }))
    await waitFor(() => expect(restartRun).toHaveBeenCalledWith('wf-failed'))
  })

  it('per-step Retry sits on the failed step and targets it', async () => {
    const row = kasFailedRow()
    renderWithProviders(<KasStepsTree nodes={row.nodes} selectedPath={null} onSelect={() => {}} row={row} />)
    fireEvent.click(screen.getByRole('button', { name: /^retry review$/i }))
    await waitFor(() => expect(retryRun).toHaveBeenCalledWith('wf-failed', { nodeId: 'review', path: 'loop/review' }))
  })

  it('no run.actions, no buttons', () => {
    renderWithProviders(<KasRunCard row={kasFailedRow({ actions: ['delete'] })} approvals={[]} />)
    expect(screen.queryByRole('button', { name: /retry failed steps/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /run again/i })).toBeNull()
  })
})

describe("a failed step's row", () => {
  it('gives the reason a line of its own under the name, and wraps it instead of cutting it', () => {
    renderWithProviders(<KasStepsTree nodes={kasFailedRow().nodes} selectedPath={null} onSelect={() => {}} row={kasFailedRow()} />)
    const cell = screen.getByTestId('kas-step-reason')
    const nameLine = cell.previousElementSibling as HTMLElement
    expect(within(nameLine).getByTestId('kas-step-meta')).toBeInTheDocument()
    expect(nameLine.querySelector('.truncate')).not.toBeNull()
    expect(cell.parentElement).toHaveClass('flex-col')
    const notice = within(cell).getByRole('status')
    expect(notice.className).toContain('[&>strong]:shrink-0')
    expect(within(notice).getByText('Tests still failing')).not.toHaveClass('truncate')
  })
})

describe('the iteration pager of a looped step', () => {
  it("sits beside the step's row, not inside the row's own button, and moves one iteration at a time", () => {
    // Given: the second iteration of a looped step is the one selected
    const row = kasLoopRow()
    const onSelect = vi.fn()
    renderWithProviders(<KasStepsTree nodes={row.nodes} selectedPath="loop/iter-1/review" onSelect={onSelect} row={row} />)
    const previous = screen.getByRole('button', { name: i18nT('apps.workflows.kas.iteration_prev') })
    // Then: no button holds the pager, and it is in the selected step's own list item
    expect(previous.parentElement?.closest('button')).toBeNull()
    const step = previous.closest('li') as HTMLElement
    expect(within(step).getByTestId('kas-tree-step')).toHaveAttribute('aria-current', 'true')
    expect(within(step).getByTestId('kas-iteration-pager')).toHaveTextContent('2/2')
    // When: the person presses Previous
    fireEvent.click(previous)
    // Then: only the first iteration is selected; the row's own press does not follow
    expect(onSelect.mock.calls).toEqual([['review', 'loop/iter-0/review']])
  })
})

describe('5. include groups', () => {
  it('labels the group with the recipe, its path on hover, members without the prefix', () => {
    const row = kasIncludeRow()
    renderWithProviders(<KasStepsTree nodes={row.nodes} selectedPath={null} onSelect={() => {}} row={row} />)
    // One collapsed row: the group's own name + "included workflow · N steps",
    // the recipe and its file on hover. It opens to its members (prefix-stripped).
    const group = screen.getByTestId('kas-include-group')
    expect(group).toHaveTextContent('review')
    expect(group).toHaveTextContent('included workflow · 2 steps')
    expect(group).toHaveAttribute('title', '.kiro/workflows/code-review.yaml')
    expect(screen.queryByText('Lint')).toBeNull()
    fireEvent.click(group)
    expect(screen.getByText('Lint')).toBeInTheDocument()
    expect(screen.getByText('Test')).toBeInTheDocument()
    expect(screen.queryByText('review/Lint')).toBeNull()
    expect(includeMemberLabel('review/Lint', 'review')).toBe('Lint')
    expect(includeMemberLabel('other/Lint', 'review')).toBe('other/Lint')
  })

  it('the live line (card and dock) names an included step without its prefix', () => {
    expect(liveStatusLine(kasIncludeRow())).toMatchObject({ kind: 'active', text: 'Test' })
    expect(stepDisplayLabel(kasIncludeRow().nodes, 'review/test', 'review/Test')).toBe('Test')
    expect(stepDisplayLabel(kasRow().nodes, 'review', 'Review')).toBe('Review')
  })
})

describe('6. plan approval tree', () => {
  it('draws plan.nodes as a step tree above the plan text', () => {
    renderWithProviders(<KasApprovalCard approval={kasPlanApproval()} pending={false} onAnswer={() => {}} />)
    const tree = screen.getByTestId('kas-steps-tree')
    const text = screen.getByText(/plan: Plan/)
    expect(tree.compareDocumentPosition(text) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(within(tree).getByText('Fix loop')).toBeInTheDocument()
    // A plan preview has run no passes, so the loop names its budget.
    expect(within(tree).getByText('Iterations: up to 3')).toBeInTheDocument()
    // The included workflow is one collapsible row (recipe on hover); open it for its member.
    const include = within(tree).getByTestId('kas-include-group')
    expect(include).toHaveTextContent('included workflow')
    fireEvent.click(include)
    expect(within(tree).getByText('Write')).toBeInTheDocument()
    expect(planTreeNodes({ nodes: 'nope' })).toEqual([])
  })
})

describe('7. pause reason line', () => {
  const line = (reason: string, extra: object = {}) =>
    pauseLine({ ...kasAwaitingRow(), pause: { reason, nodeId: 'review', path: 'loop/review', ...extra } })?.text

  it('names each reason', () => {
    expect(line('transient_error')).toBe('Paused on a temporary error. Resume to retry.')
    expect(line('retries_exhausted')).toBe('Review failed and used all its retries.')
    expect(line('awaiting_input')).toBe('Review needs you.')
    expect(line('plan_approval')).toBe('Waiting for you to approve the plan.')
    expect(pauseLine(kasLoopExhaustedRow())?.text).toBe('Fix loop reached its iteration limit (3).')
    expect(pauseLine(kasFailedRow({ pause: { reason: 'transient_error' } }))).toBeNull()
  })

  it("a run paused on a temporary error shows the line as the error notice's title and Kiro Agent's detail as its message", () => {
    // Given: a run Kiro Agent paused on a temporary error, with its detail
    // When: its pause line draws
    renderWithProviders(
      <KasPauseReasonLine row={{ ...kasAwaitingRow(), pause: { reason: 'transient_error', message: 'HTTP 503 from model' } }} />,
    )
    // Then: the line is an alert whose title is the reason line and whose message is the detail
    const line = screen.getByTestId('kas-pause-reason')
    expect(line).toHaveAttribute('data-reason', 'transient_error')
    const notice = within(line).getByRole('alert')
    expect(within(notice).getByText('Paused on a temporary error. Resume to retry.')).toBeInTheDocument()
    expect(within(notice).getByText('HTTP 503 from model')).toBeInTheDocument()
  })

  it('a step that used all its retries, with no detail, shows the line itself as the notice', () => {
    // Given: a run parked because Review used all its retries, with no detail from Kiro Agent
    // When: its pause line draws
    renderWithProviders(<KasPauseReasonLine row={{ ...kasAwaitingRow(), pause: { reason: 'retries_exhausted', nodeId: 'review', path: 'loop/review' } }} />)
    // Then: the line is the alert's text
    expect(within(screen.getByTestId('kas-pause-reason')).getByRole('alert')).toHaveTextContent('Review failed and used all its retries.')
  })

  it('a pause that is not a failure stays a status line', () => {
    // Given: a run the person paused
    // When: its pause line draws
    renderWithProviders(<KasPauseReasonLine row={{ ...kasAwaitingRow(), pause: { reason: 'user', nodeId: 'review', path: 'loop/review' } }} />)
    // Then: no notice is drawn
    expect(screen.getByTestId('kas-pause-reason')).toHaveTextContent('Paused. Resume to continue.')
    expect(screen.queryByRole('alert')).toBeNull()
  })
})

describe('7b. a refused step or loop control is a titled notice', () => {
  it('a refused Grant more passes says a workflow request failed, then why', async () => {
    // Given: an exhausted loop whose grant is refused
    stepAction.mockRejectedValue(new Error('The loop is not exhausted.'))
    renderWithProviders(<KasLoopExhaustedControls row={kasLoopExhaustedRow()} />)
    // When: the person grants more passes
    fireEvent.click(screen.getByRole('button', { name: /grant more passes/i }))
    // Then: the notice carries the title and the refusal
    const notice = await screen.findByTestId('kas-parity-error')
    expect(notice).toHaveTextContent('Workflow request failed')
    expect(notice).toHaveTextContent('The loop is not exhausted.')
  })

  it("a refused per-step Retry says a workflow request failed, then why", async () => {
    // Given: a failed step whose retry is refused
    retryRun.mockRejectedValue(new Error('The run is still running.'))
    const row = kasFailedRow()
    renderWithProviders(<KasStepsTree nodes={row.nodes} selectedPath={null} onSelect={() => {}} row={row} />)
    // When: the person retries the step
    fireEvent.click(screen.getByRole('button', { name: /^retry review$/i }))
    // Then: the notice carries the title and the refusal
    const notice = await screen.findByTestId('kas-step-control-error')
    expect(notice).toHaveTextContent('Workflow request failed')
    expect(notice).toHaveTextContent('The run is still running.')
  })
})

describe('10. a step that needs the person', () => {
  it('a step that waits on a question says "Needs you" in the tree, not "In progress"', () => {
    // Given: Kiro Agent lists a question from the paused Review step's session
    const row = kasAwaitingRow({
      attention: [{ kind: 'question', nodeId: 'review', sessionId: 's-review', nodePath: ['loop', 'review'], since: null, toolCallId: null }],
    })
    // When: the run's steps tree is drawn
    renderWithProviders(<KasStepsTree nodes={row.nodes} selectedPath={null} onSelect={() => {}} row={row} />)
    // Then: the step's row reads "Needs you"
    expect(screen.getByTestId('kas-step-waiting')).toHaveTextContent('Needs you')
  })
})
