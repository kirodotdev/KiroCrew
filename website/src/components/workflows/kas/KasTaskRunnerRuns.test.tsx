import { afterEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, within } from '@testing-library/react'

import { api } from '../../../api/client'
import { ApiError } from '../../../api/apiError'
import { renderWithProviders } from '../../../test/helpers'
import { kasControls, kasListedRow, kasRow } from '../../../test/kasFixtures'
import { KasTaskRunnerRunCard, runCardDetail } from './KasTaskRunnerRuns'

afterEach(() => {
  vi.restoreAllMocks()
})

/** The tree of a run that finished every step, or that failed at its Fix step. */
function finishedTree(failed: boolean) {
  const base = kasRow()
  const fix = { ...base.nodes[1].children[1], status: failed ? 'failed' : 'completed' }
  const review = { ...base.nodes[1].children[0], status: 'completed' }
  return [base.nodes[0], { ...base.nodes[1], status: failed ? 'failed' : 'completed', children: [review, fix] }]
}

describe('runCardDetail', () => {
  it('names the step count and the step a running run is on', () => {
    // Given: a running run on its Review step, one of three steps done
    const row = kasRow()
    // When / Then: the line reads the count, then the step
    expect(runCardDetail(row)).toBe('Step 1/3 · Review')
  })

  it('names what a run waiting on the person asks', () => {
    // Given: a run whose Review step waits for an answer, and one whose step waits for an approval
    const blocking = { nodeId: 'review', label: 'Review', sessionId: 's-review', toolCallId: null }
    const asks = kasRow({ blocking: { ...blocking, kind: 'question' }, controls: kasControls({ needsAttention: true }) })
    const approves = kasRow({ blocking: { ...blocking, kind: 'permission' }, controls: kasControls({ needsAttention: true }) })
    // When / Then: each line says what the step waits for
    expect(runCardDetail(asks)).toBe('Needs you: Review')
    expect(runCardDetail(approves)).toBe('Waiting for approval: Review')
  })

  it('names the watch a run waits on, and why a paused run stopped', () => {
    // Given: a run on its "ci" watch with nothing else running, and a run paused with a reason
    const watching = kasRow({
      activeSteps: [],
      stepsCompleted: 1,
      stepsTotal: 3,
      waitingOnWatch: true,
      currentNodeId: 'ci',
      nodes: [{ ...kasRow().nodes[0], id: 'ci', path: 'ci', type: 'watch', label: 'ci', status: 'running' }],
    })
    const paused = kasRow({
      status: 'paused',
      activeSteps: [],
      pauseReason: 'Paused by you',
      controls: kasControls({ display: 'paused', primary: 'resume' }),
    })
    // When / Then: the watch, and the reason, without a step count
    expect(runCardDetail(watching)).toBe('Waiting on ci')
    expect(runCardDetail(paused)).toBe('Paused by you')
  })

  it("reads a finished run's step count from its tree and how long it ran, or the step it failed at", () => {
    // Given: two finished runs whose trees are read and which carry no counts, as Kiro Agent sends a
    // finished run: one completed all three steps in 3m 40s, one failed at Fix and has no end
    const completed = kasListedRow({ endedAt: '2026-10-16T10:03:40Z', nodes: finishedTree(false) })
    const failed = kasListedRow({ status: 'failed', nodes: finishedTree(true), controls: kasControls({ display: 'failed' }) })
    // When / Then: the count from the tree and the duration, or the failed step and no duration
    expect(runCardDetail(completed)).toBe('Step 3/3 · 3m 40s')
    expect(runCardDetail(failed)).toBe('Failed at Fix')
  })

  it('reads a finished run listed by project without its tree as its duration, or nothing when it has no end', () => {
    // Given: runs as the project list returns them before their trees are read: a completed one that
    // ran 6s, and a failed and a stopped one, which Kiro Agent records no end for
    const completed = kasListedRow({ endedAt: '2026-10-16T10:00:06Z' })
    const failed = kasListedRow({ status: 'failed', controls: kasControls({ display: 'failed' }) })
    const stopped = kasListedRow({ status: 'aborted', controls: kasControls({ display: 'stopped' }) })
    // When / Then: only the completed one says anything, and never the run's age as its duration
    expect(runCardDetail(completed)).toBe('6s')
    expect(runCardDetail(failed)).toBeNull()
    expect(runCardDetail(stopped)).toBeNull()
  })
})

describe('KasTaskRunnerRunCard', () => {
  it("says a failed control failed without offering Ask the agent, which would leave the page and the launch form's inputs", async () => {
    // Given: a running run's card on the Task Runner, whose Pause comes back refused
    vi.spyOn(api, 'kasRunControl').mockRejectedValue(new ApiError(409, 'The run is not running.', JSON.stringify({ code: 'kas_workflow_error' })))
    renderWithProviders(
      <ul>
        <KasTaskRunnerRunCard row={kasRow()} selected={false} onSelect={() => {}} reveal={false} onRevealed={() => {}} openRun={undefined} />
      </ul>,
    )
    // When: the person presses Pause
    fireEvent.click(screen.getByRole('button', { name: /^pause$/i }))
    // Then: the card names the failure, with no Ask the agent beside it
    const notice = await screen.findByTestId('kas-control-error')
    expect(notice).toHaveTextContent('The run is not running.')
    expect(within(notice).queryByRole('button', { name: /ask the agent/i })).toBeNull()
  })

  it("titles a failed control's notice as the run views title the same failure", async () => {
    // Given: a running run's card on the Task Runner, whose Pause comes back refused
    vi.spyOn(api, 'kasRunControl').mockRejectedValue(new ApiError(409, 'The run is not running.', JSON.stringify({ code: 'kas_workflow_error' })))
    renderWithProviders(
      <ul>
        <KasTaskRunnerRunCard row={kasRow()} selected={false} onSelect={() => {}} reveal={false} onRevealed={() => {}} openRun={undefined} />
      </ul>,
    )
    // When: the person presses Pause
    fireEvent.click(screen.getByRole('button', { name: /^pause$/i }))
    // Then: the notice leads with "Workflow request failed", then the reason
    const notice = await screen.findByTestId('kas-control-error')
    expect(within(notice).getByText('Workflow request failed')).toBeInTheDocument()
    expect(notice).toHaveTextContent('The run is not running.')
  })
})
