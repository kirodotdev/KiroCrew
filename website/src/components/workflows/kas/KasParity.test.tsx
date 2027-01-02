/**
 * The Kiro Agent parity controls: loop exhausted, mark done / failed (and no
 * Stop on a step), retry / run again, the chat dock, include groups, the plan
 * tree, pause reasons, the question card and a step's "Needs you". Every
 * button is asserted to follow `run.actions` / `node.actions`, never the
 * status alone.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api } from '../../../api/client'
import { i18nT } from '../../../i18n/t'
import type { KasRunNode, KasRunRow } from '../../../api/client'
import { renderWithProviders } from '../../../test/helpers'
import {
  kasAwaitingRow,
  kasFailedRow,
  kasIncludeRow,
  kasLoopExhaustedRow,
  kasLoopRow,
  kasPlanApproval,
  kasQuestion,
  kasRow,
  kasTranscript,
  mapKasNodes,
} from '../../../test/kasFixtures'
import { KasApprovalCard, KasRunCard } from './KasRunView'
import { KasRunDetail } from './KasRunDetail'
import { KasStepsTree } from './KasStepsTree'
import { KasLoopExhaustedControls, KasPauseReasonLine, useKasStepDecision } from './KasParityControls'
import { ComposerMoreMenuShell } from '../../chat-input/ComposerMoreMenu'
import { useMenuOpensDialog } from '../../../hooks/useMenuOpensDialog'
import { KasQuestionCard } from './KasQuestionCard'
import { KasChatDockView, dockHeadline } from './KasChatDock'
import { clearKasDrafts } from './kasDrafts'
import { KasDockModeSetting } from './KasWorkflowSettings'
import { KAS_DOCK_MODE_KEY, readKasDockMode } from './useKasWorkflows'
import { DURABLE_PREF_KEYS } from '../../../lib/uiPrefsKeys'
import {
  dockSummary,
  findNode,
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
let answerQuestion: ReturnType<typeof vi.spyOn>

beforeEach(() => {
  stepAction = vi.spyOn(api, 'kasStepAction').mockResolvedValue({})
  retryRun = vi.spyOn(api, 'kasRetryRun').mockResolvedValue({})
  restartRun = vi.spyOn(api, 'kasRestartRun').mockResolvedValue({})
  answerQuestion = vi.spyOn(api, 'kasAnswerQuestion').mockResolvedValue({})
  vi.spyOn(api, 'kasRunControl').mockResolvedValue({ workflowId: 'wf-1', row: null })
})

afterEach(() => {
  clearKasDrafts()
  vi.restoreAllMocks()
  localStorage.removeItem(KAS_DOCK_MODE_KEY)
})

/** Presses the open mark confirm's own button and waits for the confirm to close. */
async function confirmMark(name: RegExp): Promise<void> {
  const dialog = await screen.findByRole('dialog')
  fireEvent.click(within(dialog).getByRole('button', { name }))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
}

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

/** What the run view draws for one step's decision: its rows in a ⋯ menu, then a failed mark's notice. */
function Decision({ row, node }: { row: KasRunRow; node: KasRunNode }) {
  const { menuRows, failure } = useKasStepDecision(row, node)
  const layer = useMenuOpensDialog()
  return (
    <>
      {menuRows ? <ComposerMoreMenuShell layer={layer}>{menuRows}</ComposerMoreMenuShell> : null}
      {failure}
    </>
  )
}

/** Opens the decision's ⋯ menu. */
function openMarks(): void {
  fireEvent.keyDown(screen.getByTestId('composer-more-trigger'), { key: 'Enter' })
}

describe('2. mark done / failed, and no Stop on a step', () => {
  it('Mark done / Mark failed follow node.actions and send complete once confirmed', async () => {
    const row = kasAwaitingRow()
    const review = findNode(row.nodes, 'review')!
    renderWithProviders(<Decision row={row} node={review} />)
    openMarks()
    fireEvent.click(screen.getByRole('menuitem', { name: /mark failed/i }))
    await confirmMark(/mark failed/i)
    await waitFor(() => expect(stepAction).toHaveBeenCalledWith('wf-await', 'review', 'complete', { path: 'loop/review', status: 'failed' }))
    openMarks()
    fireEvent.click(screen.getByRole('menuitem', { name: /mark done/i }))
    await confirmMark(/mark done/i)
    await waitFor(() => expect(stepAction).toHaveBeenCalledWith('wf-await', 'review', 'complete', { path: 'loop/review', status: 'completed' }))
  })

  it('a refused mark says why in a notice', async () => {
    // Given: marking the step is refused
    stepAction.mockRejectedValue(new Error('This step is not paused.'))
    const row = kasAwaitingRow()
    renderWithProviders(<Decision row={row} node={findNode(row.nodes, 'review')!} />)
    // When: the person marks it done and confirms
    openMarks()
    fireEvent.click(screen.getByRole('menuitem', { name: /mark done/i }))
    await confirmMark(/mark done/i)
    // Then: the refusal is a visible notice with its message
    expect(await screen.findByTestId('kas-parity-error')).toHaveTextContent('This step is not paused.')
  })

  it("on a step waiting for a reply, the rows' tooltip says marking sends no reply", () => {
    // Given: a step waiting for a reply, and the same step once it waits for nothing
    const row = kasAwaitingRow()
    const review = findNode(row.nodes, 'review')!
    const { unmount } = renderWithProviders(<Decision row={row} node={review} />)
    // When / Then: waiting, both rows say ending the step sends no reply
    openMarks()
    expect(screen.getByTestId('kas-mark-done')).toHaveAttribute('title', 'Ending the step this way sends no reply.')
    expect(screen.getByTestId('kas-mark-failed')).toHaveAttribute('title', 'Ending the step this way sends no reply.')
    unmount()
    const notWaiting = { ...review, actions: ['complete' as const, 'fail' as const] }
    renderWithProviders(<Decision row={row} node={notWaiting} />)
    openMarks()
    expect(screen.getByTestId('kas-mark-done')).not.toHaveAttribute('title')
  })

  it('only the actions listed are drawn', () => {
    const row = kasAwaitingRow()
    const review = { ...findNode(row.nodes, 'review')!, actions: ['reply' as const, 'complete' as const] }
    renderWithProviders(<Decision row={row} node={review} />)
    openMarks()
    expect(screen.getByRole('menuitem', { name: /mark done/i })).toBeInTheDocument()
    expect(screen.queryByRole('menuitem', { name: /mark failed/i })).toBeNull()
  })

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

describe('4. several workflows in one chat', () => {
  const runs = () => [kasAwaitingRow(), kasIncludeRow(), kasRow({ workflowId: 'wf-3', name: 'Docs pass' })]

  it('combined: one collapsed card "3 workflows · 1 needs you" that expands on click', () => {
    renderWithProviders(<KasChatDockView runs={runs()} slotKey="chat-abc" mode="combined" />)
    const dock = screen.getByTestId('kas-dock')
    expect(dock).toHaveAttribute('data-mode', 'combined')
    expect(dock).toHaveTextContent('3 workflows · 1 needs you')
    expect(screen.queryByTestId('kas-dock-rows')).toBeNull()
    fireEvent.click(screen.getByTestId('kas-dock-toggle'))
    expect(screen.getAllByTestId('kas-dock-row')).toHaveLength(3)
  })

  it('stack: collapsed by default with "+2 more", expands to every card', () => {
    renderWithProviders(<KasChatDockView runs={runs()} slotKey="chat-abc" mode="stack" />)
    const toggle = screen.getByTestId('kas-dock-toggle')
    expect(toggle).toHaveTextContent('+2 more')
    fireEvent.click(toggle)
    expect(screen.getByTestId('kas-dock')).toHaveAttribute('data-expanded', 'true')
  })

  it('stack, expanded: the headline line has the cards\' opaque surface over the transcript', () => {
    // Given: three live runs in the stacked dock
    renderWithProviders(<KasChatDockView runs={runs()} slotKey="chat-abc" mode="stack" />)
    // When: the stack is opened
    fireEvent.click(screen.getByTestId('kas-dock-toggle'))
    // Then: its headline line is drawn on the same elevated, bordered surface as each card
    const head = screen.getByTestId('kas-dock-stack-head')
    expect(head).toHaveTextContent('3 workflows · 1 needs you')
    expect(head.className).toMatch(/\bbg-bg-elevated\b/)
    expect(head.className).toMatch(/\bborder\b/)
  })

  it('one live run whose card the transcript draws draws no dock; the headline pluralises', () => {
    const row = kasRow()
    renderWithProviders(<KasChatDockView runs={[row]} slotKey="chat-abc" mode="combined" carded={new Set([row.workflowId])} />)
    expect(screen.queryByTestId('kas-dock')).toBeNull()
    expect(dockHeadline(1, 0)).toBe('1 workflow')
    expect(dockHeadline(2, 2)).toBe('2 workflows · 2 need you')
    expect(dockSummary(runs()).needsYou).toBe(1)
  })

  it('the Settings switch is device-local', () => {
    renderWithProviders(<KasDockModeSetting />)
    expect(readKasDockMode()).toBe('stack')
    fireEvent.click(screen.getByRole('radio', { name: 'One card' }))
    expect(localStorage.getItem(KAS_DOCK_MODE_KEY)).toBe('combined')
    expect(readKasDockMode()).toBe('combined')
  })

  it('the settings backup carries the dock layout, marked as the person\'s own choice', () => {
    // Given: the dock layout key and the Customize setting
    renderWithProviders(<KasDockModeSetting />)
    // When: the person picks One card
    fireEvent.click(screen.getByRole('radio', { name: 'One card' }))
    // Then: the key is one the backup holds, and this save is marked for the next upload
    expect(DURABLE_PREF_KEYS).toContain(KAS_DOCK_MODE_KEY)
    expect(JSON.parse(localStorage.getItem('mc-ui-prefs-plain-dirty') ?? '[]')).toContain(KAS_DOCK_MODE_KEY)
  })
})

describe("a failed step's row", () => {
  it('gives the reason a line of its own under the name, and wraps it instead of cutting it', () => {
    renderWithProviders(<KasStepsTree nodes={kasFailedRow().nodes} selectedPath={null} onSelect={() => {}} row={kasFailedRow()} />)
    const line = screen.getByTestId('kas-step-reason').parentElement as HTMLElement
    // It starts at the name's column and spans the rest of the row's grid, so the name's own line keeps its width.
    expect(line).toHaveClass('col-start-2', 'col-span-3')
    expect(line.previousElementSibling).not.toBeNull()
    const notice = within(line).getByRole('status')
    expect(notice.className).toContain('[&>strong]:shrink-0')
    expect(within(notice).getByText('Tests still failing')).not.toHaveClass('truncate')
  })

  it("puts a retry wait's reason below its title, so a narrow card still shows it", () => {
    const row = kasRow({
      nodes: mapKasNodes(kasRow().nodes, n =>
        n.id === 'review' ? { ...n, status: 'running', retryWait: { reason: 'Too many requests', since: 't' } } : n,
      ),
    })
    renderWithProviders(<KasStepsTree nodes={row.nodes} selectedPath={null} onSelect={() => {}} row={row} />)
    const notice = within(screen.getByTestId('kas-step-retry-wait')).getByRole('status')
    expect(notice).toHaveClass('flex-wrap')
    expect(notice.className).not.toContain('[&>strong]:shrink-0')
    expect(within(notice).getByText('Too many requests')).toHaveClass('basis-full')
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

  it('a refused Mark done says a workflow request failed, then why', async () => {
    // Given: a paused step whose mark is refused
    stepAction.mockRejectedValue(new Error('This step is not paused.'))
    const row = kasAwaitingRow()
    renderWithProviders(<Decision row={row} node={findNode(row.nodes, 'review')!} />)
    // When: the person marks it done and confirms
    openMarks()
    fireEvent.click(screen.getByRole('menuitem', { name: /mark done/i }))
    await confirmMark(/mark done/i)
    // Then: the notice carries the title and the refusal
    const notice = await screen.findByTestId('kas-parity-error')
    expect(notice).toHaveTextContent('Workflow request failed')
    expect(notice).toHaveTextContent('This step is not paused.')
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

  it("a refused per-step Retry's notice takes a line of its own under the step's row", async () => {
    // Given: a failed step whose retry is refused
    retryRun.mockRejectedValue(new Error('The run is still running.'))
    const row = kasFailedRow()
    renderWithProviders(<KasStepsTree nodes={row.nodes} selectedPath={null} onSelect={() => {}} row={row} />)
    const retry = screen.getByRole('button', { name: /^retry review$/i })
    // When: the person retries the step
    fireEvent.click(retry)
    // Then: the notice spans the tree's full width on a line under the row, outside the row's last cell
    const notice = await screen.findByTestId('kas-step-control-error')
    const line = notice.parentElement
    expect(line?.parentElement).toBe(notice.closest('li'))
    expect(line).toHaveClass('col-span-full')
    expect(retry.closest('[data-testid="kas-tree-step-controls"]')?.parentElement?.contains(notice)).toBe(false)
  })
})

describe('8. question card', () => {
  it('a refused answer says why in a notice and keeps the picked answers', async () => {
    // Given: answering the question is refused
    answerQuestion.mockRejectedValue(new Error('The step no longer asks this.'))
    renderWithProviders(<KasQuestionCard question={kasQuestion({ questions: [kasQuestion().questions[0]] })} />)
    fireEvent.click(screen.getByRole('radio', { name: /everything flagged/i }))
    // When: the person sends it
    fireEvent.click(screen.getByTestId('kas-question-send'))
    // Then: the refusal is a notice and the picked answer stays picked
    expect(await screen.findByText('The step no longer asks this.')).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: /everything flagged/i })).toBeChecked()
  })

  it('a refused answer is titled Could not send the reply.', async () => {
    // Given: answering the question is refused
    answerQuestion.mockRejectedValue(new Error('The step no longer asks this.'))
    renderWithProviders(<KasQuestionCard question={kasQuestion({ questions: [kasQuestion().questions[0]] })} />)
    fireEvent.click(screen.getByRole('radio', { name: /everything flagged/i }))
    // When: the person sends it
    fireEvent.click(screen.getByTestId('kas-question-send'))
    // Then: the notice's title names the failed send
    const reason = await screen.findByText('The step no longer asks this.')
    expect(reason.closest('[role="alert"]')).toHaveTextContent('Could not send the reply.')
  })

  it('a refused dismiss is titled as a question that could not be dismissed', async () => {
    // Given: dismissing the question is refused
    answerQuestion.mockRejectedValue(new Error('The step no longer asks this.'))
    renderWithProviders(<KasQuestionCard question={kasQuestion()} />)
    // When: the person dismisses it
    fireEvent.click(screen.getByTestId('kas-question-dismiss'))
    // Then: the notice's title names the failed dismiss
    const reason = await screen.findByText('The step no longer asks this.')
    expect(reason.closest('[role="alert"]')).toHaveTextContent('Couldn’t dismiss this question. Try again.')
  })

  it('asks a question once when the gateway titles it with its own words', () => {
    // Given: the gateway's shape, one question whose title is its prompt
    const asked = 'Which theme should the page use?'
    const items = [{ id: 'q', prompt: asked, options: [{ label: 'Light' }, { label: 'Dark' }] }]
    renderWithProviders(<KasQuestionCard question={kasQuestion({ title: asked, questions: items })} stepLabel="choose" />)
    // Then: the heading says which step asks, and the question is there once
    expect(screen.getByText('Question from choose')).toBeInTheDocument()
    expect(screen.getAllByText(asked)).toHaveLength(1)
  })

  it('two mounted copies of one question show one answer, whichever it was picked in', () => {
    // Given: the same question drawn twice, as the in-chat card and the run view draw it
    renderWithProviders(
      <>
        <KasQuestionCard question={kasQuestion()} stepLabel="Review" />
        <KasQuestionCard question={kasQuestion()} stepLabel="Review" />
      </>,
    )
    const [first, second] = screen.getAllByTestId('kas-question-card')
    // When: the person clicks an option's label in the second copy
    fireEvent.click(within(second).getByText('Everything flagged'))
    // Then: that option is picked in both, each copy's radio in a group of its own
    expect(within(second).getByRole('radio', { name: /everything flagged/i })).toBeChecked()
    expect(within(first).getByRole('radio', { name: /everything flagged/i })).toBeChecked()
  })

  it('sends one choice per question, several for multi-select', async () => {
    renderWithProviders(<KasQuestionCard question={kasQuestion()} stepLabel="Review" />)
    expect(screen.getByText('Question from Review')).toBeInTheDocument()
    const send = screen.getByRole('button', { name: /^send$/i })
    expect(send).toBeDisabled()
    fireEvent.click(screen.getByLabelText(/Everything flagged/))
    fireEvent.click(screen.getByLabelText('Lint'))
    fireEvent.click(screen.getByLabelText('Typecheck'))
    expect(send).toBeEnabled()
    fireEvent.click(send)
    await waitFor(() =>
      expect(answerQuestion).toHaveBeenCalledWith('q-1', { answers: { scope: 'Everything flagged', checks: ['Lint', 'Typecheck'] } }),
    )
  })

  it('free text replaces the picked option; Dismiss sends dismiss', async () => {
    renderWithProviders(<KasQuestionCard question={kasQuestion({ questions: [kasQuestion().questions[0]] })} />)
    fireEvent.click(screen.getByLabelText(/Only the failing tests/))
    fireEvent.change(screen.getByPlaceholderText('Other'), { target: { value: 'Just the flaky one' } })
    fireEvent.click(screen.getByRole('button', { name: /^send$/i }))
    await waitFor(() => expect(answerQuestion).toHaveBeenCalledWith('q-1', { answers: { scope: 'Just the flaky one' } }))
    fireEvent.click(screen.getByRole('button', { name: /dismiss/i }))
    await waitFor(() => expect(answerQuestion).toHaveBeenCalledWith('q-1', { dismiss: true }))
  })

  it('appears in the run detail for its own run only', () => {
    renderWithProviders(
      <KasRunDetail
        row={kasRow()}
        approvals={[]}
        questions={[kasQuestion(), kasQuestion({ key: 'q-2', workflowId: 'wf-other' })]}
        slotKey="chat-abc"
        selectedNodeId={undefined}
        onSelectStep={() => {}}
        onBack={() => {}}
      />,
    )
    expect(screen.getAllByTestId('kas-question-card')).toHaveLength(1)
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

  it('marking a step done or failed leaves its reply draft unsent', async () => {
    // Given: the run view of a step waiting for a reply, with a reply typed but not sent
    const reply = vi.spyOn(api, 'kasReplyToStep').mockResolvedValue({ sent: true })
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ nodeId: 'review', status: 'idle' }))
    renderWithProviders(
      <KasRunDetail row={kasAwaitingRow()} approvals={[]} slotKey="chat-abc" selectedNodeId="review" onSelectStep={() => {}} onBack={() => {}} />,
    )
    const box = (await screen.findByLabelText('Reply to this step')) as HTMLTextAreaElement
    fireEvent.change(box, { target: { value: 'not ready to send' } })
    // When: the person marks the step done, then failed, from the box's ⋯ menu, confirming each
    openMarks()
    fireEvent.click(screen.getByRole('menuitem', { name: /mark done/i }))
    await confirmMark(/mark done/i)
    openMarks()
    fireEvent.click(screen.getByRole('menuitem', { name: /mark failed/i }))
    await confirmMark(/mark failed/i)
    // Then: both marks reach the step and the draft stays in the box, unsent
    await waitFor(() => expect(stepAction).toHaveBeenCalledWith('wf-await', 'review', 'complete', { path: 'loop/review', status: 'completed' }))
    await waitFor(() => expect(stepAction).toHaveBeenCalledWith('wf-await', 'review', 'complete', { path: 'loop/review', status: 'failed' }))
    expect(reply).not.toHaveBeenCalled()
    expect(box.value).toBe('not ready to send')
  })

  it("the run detail keeps Mark done / Mark failed under a ⋯ menu while the paused step's chat loads", () => {
    // Given: the run view of the paused step, whose transcript is not read yet
    vi.spyOn(api, 'kasStepTranscript').mockReturnValue(new Promise<never>(() => {}))
    renderWithProviders(
      <KasRunDetail row={kasAwaitingRow()} approvals={[]} slotKey="chat-abc" selectedNodeId="review" onSelectStep={() => {}} onBack={() => {}} />,
    )
    // When: the person opens the ⋯ menu where the box will be
    openMarks()
    // Then: it lists both marks, and the pause line says the step needs the person
    expect(screen.getByRole('menuitem', { name: /mark done/i })).toBeInTheDocument()
    expect(screen.getByRole('menuitem', { name: /mark failed/i })).toBeInTheDocument()
    expect(screen.getByTestId('kas-pause-reason')).toHaveTextContent('Review needs you.')
  })
})
