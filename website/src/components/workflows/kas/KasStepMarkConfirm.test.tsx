/**
 * Mark done and Mark failed ask for a confirm before they end a step: the
 * confirm names the step and says what the mark does, Cancel sends nothing,
 * and only the action's own button sends the request.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api } from '../../../api/client'
import { renderWithProviders } from '../../../test/helpers'
import { kasAwaitingRow } from '../../../test/kasFixtures'
import { findNode } from './kasModel'
import { KasStepDecisionButtons } from './KasParityControls'

const DONE_BODY =
  "The step ends now and no reply is sent to it. If this is the run's only step, the run completes at once. If you paused the run, it stays paused."
const FAILED_BODY =
  "The step fails now and no reply is sent to it. If this is the run's only step, the run fails at once. If you paused the run, it stays paused."

let stepAction: ReturnType<typeof vi.spyOn>

beforeEach(() => {
  stepAction = vi.spyOn(api, 'kasStepAction').mockResolvedValue({})
})

afterEach(() => {
  vi.restoreAllMocks()
})

function renderReviewButtons() {
  const row = kasAwaitingRow()
  return renderWithProviders(<KasStepDecisionButtons row={row} node={findNode(row.nodes, 'review')!} />)
}

/** The step's two mark buttons, outside the confirm. */
function markButtons(): HTMLElement[] {
  return [screen.getByTestId('kas-mark-done'), screen.getByTestId('kas-mark-failed')]
}

async function cancelConfirm(): Promise<void> {
  const dialog = await screen.findByRole('dialog')
  fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
}

describe('Mark done asks for a confirm first', () => {
  it('names the step, says what marking it done does, and offers Cancel and Mark done', async () => {
    // Given: a step waiting for a reply, with Mark done and Mark failed
    renderReviewButtons()
    // When: the person presses Mark done
    fireEvent.click(screen.getByTestId('kas-mark-done'))
    // Then: a confirm opens with the step's name, the facts and the two buttons, and nothing is sent yet
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('Mark this step done?')).toBeInTheDocument()
    expect(within(dialog).getByText('Review')).toBeInTheDocument()
    expect(within(dialog).getByText(DONE_BODY)).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Cancel' })).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Mark done' })).toBeInTheDocument()
    expect(within(dialog).queryByRole('button', { name: 'Mark failed' })).toBeNull()
    expect(stepAction).not.toHaveBeenCalled()
  })

  it('Cancel sends no request and leaves the buttons as they were', async () => {
    // Given: the Mark done confirm is open
    renderReviewButtons()
    fireEvent.click(screen.getByTestId('kas-mark-done'))
    // When: the person presses Cancel
    await cancelConfirm()
    // Then: no request went out, and both marks and the no-reply line are still there and usable
    expect(stepAction).not.toHaveBeenCalled()
    for (const button of markButtons()) expect(button).toBeEnabled()
    expect(screen.getByTestId('kas-step-decision-hint')).toHaveTextContent('Ending the step this way sends no reply.')
  })

  it("the confirm's Mark done marks the step completed", async () => {
    // Given: the Mark done confirm is open
    renderReviewButtons()
    fireEvent.click(screen.getByTestId('kas-mark-done'))
    const dialog = await screen.findByRole('dialog')
    // When: the person presses the confirm's Mark done
    fireEvent.click(within(dialog).getByRole('button', { name: 'Mark done' }))
    // Then: the step is marked completed, once
    await waitFor(() => expect(stepAction).toHaveBeenCalledWith('wf-await', 'review', 'complete', { path: 'loop/review', status: 'completed' }))
    expect(stepAction).toHaveBeenCalledTimes(1)
  })
})

describe('Mark failed asks for a confirm first', () => {
  it('names the step, says what marking it failed does, and offers Cancel and Mark failed', async () => {
    // Given: a step waiting for a reply, with Mark done and Mark failed
    renderReviewButtons()
    // When: the person presses Mark failed
    fireEvent.click(screen.getByTestId('kas-mark-failed'))
    // Then: a confirm opens with the step's name, the facts and the two buttons, and nothing is sent yet
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('Mark this step failed?')).toBeInTheDocument()
    expect(within(dialog).getByText('Review')).toBeInTheDocument()
    expect(within(dialog).getByText(FAILED_BODY)).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Cancel' })).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Mark failed' })).toBeInTheDocument()
    expect(within(dialog).queryByRole('button', { name: 'Mark done' })).toBeNull()
    expect(stepAction).not.toHaveBeenCalled()
  })

  it('Cancel sends no request and leaves the buttons as they were', async () => {
    // Given: the Mark failed confirm is open
    renderReviewButtons()
    fireEvent.click(screen.getByTestId('kas-mark-failed'))
    // When: the person presses Cancel
    await cancelConfirm()
    // Then: no request went out, and both marks and the no-reply line are still there and usable
    expect(stepAction).not.toHaveBeenCalled()
    for (const button of markButtons()) expect(button).toBeEnabled()
    expect(screen.getByTestId('kas-step-decision-hint')).toHaveTextContent('Ending the step this way sends no reply.')
  })

  it("the confirm's Mark failed marks the step failed", async () => {
    // Given: the Mark failed confirm is open
    renderReviewButtons()
    fireEvent.click(screen.getByTestId('kas-mark-failed'))
    const dialog = await screen.findByRole('dialog')
    // When: the person presses the confirm's Mark failed
    fireEvent.click(within(dialog).getByRole('button', { name: 'Mark failed' }))
    // Then: the step is marked failed, once
    await waitFor(() => expect(stepAction).toHaveBeenCalledWith('wf-await', 'review', 'complete', { path: 'loop/review', status: 'failed' }))
    expect(stepAction).toHaveBeenCalledTimes(1)
  })
})

describe('a confirm for a step that can no longer be marked', () => {
  it('is withdrawn, and does not come back when the step can be marked again', async () => {
    // Given: the Mark done confirm is open on a step that can be marked
    const row = kasAwaitingRow()
    const review = findNode(row.nodes, 'review')!
    const { rerender } = renderWithProviders(<KasStepDecisionButtons row={row} node={review} />)
    fireEvent.click(screen.getByTestId('kas-mark-done'))
    await screen.findByRole('dialog')
    // When: the step stops offering the marks, then offers them again
    rerender(<KasStepDecisionButtons row={row} node={{ ...review, actions: ['reply'] }} />)
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    rerender(<KasStepDecisionButtons row={row} node={review} />)
    // Then: the buttons are back with no confirm open, and nothing was sent
    expect(screen.getByTestId('kas-mark-done')).toBeEnabled()
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(stepAction).not.toHaveBeenCalled()
  })
})
