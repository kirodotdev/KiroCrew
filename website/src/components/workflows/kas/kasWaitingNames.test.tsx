/**
 * One name for a step that waits on the person: "Needs you" in the run view's
 * badge, its status line, the step's row and its tag. A step that is only
 * paused reads "Paused" in its row instead. The step's composer under them
 * names neither.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { screen, within } from '@testing-library/react'

import { api, type KasRunRow } from '../../../api/client'
import { renderWithProviders } from '../../../test/helpers'
import { kasAwaitingRow, kasControls, kasTranscript, mapKasNodes } from '../../../test/kasFixtures'
import { KasRunDetail } from './KasRunDetail'
import { KasRunCard } from './KasRunView'

/** The names the run view used before for one waiting step. */
const OTHER_NAMES = /Waiting for (an answer|your reply|you)/

/** A run the person paused: its Review step is paused and takes a reply, but
 *  Kiro Agent lists no question for it. */
function personPausedRow(): KasRunRow {
  return kasAwaitingRow({
    controls: kasControls({ display: 'paused', primary: 'resume', needsAttention: false }),
    pause: { reason: 'user', nodeId: 'review', path: 'loop/review', message: null },
  })
}

/** A run whose Review step asked the person a question and waits for the answer. */
function questionRow(): KasRunRow {
  const row = kasAwaitingRow({
    attention: [{ kind: 'question', nodeId: 'review', sessionId: 's-review', nodePath: ['loop', 'review'], since: null, toolCallId: null }],
    blocking: { nodeId: 'review', label: 'Review', kind: 'question', sessionId: 's-review', toolCallId: null },
  })
  return { ...row, nodes: mapKasNodes(row.nodes, n => (n.id === 'review' ? { ...n, waitingFor: 'input' } : n)) }
}

function renderDetail(row: KasRunRow) {
  return renderWithProviders(
    <KasRunDetail row={row} approvals={[]} slotKey="chat-abc" selectedNodeId="review" onSelectStep={() => {}} onBack={() => {}} />,
  )
}

function reviewRow(): HTMLElement {
  const row = within(screen.getByTestId('kas-steps-tree')).getByText('Review').closest('[data-testid="kas-tree-step"]')
  if (!(row instanceof HTMLElement)) throw new Error('no Review row')
  return row
}

beforeEach(() => {
  vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ nodeId: 'review', status: 'idle' }))
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('a paused step that waits for nothing', () => {
  it('reads "Paused" in its row, never a waiting name, with its composer drawn', async () => {
    // Given: a run the person paused, its Review step paused with no question listed
    // When: the run view opens on that step
    renderDetail(personPausedRow())
    // Then: the row says Paused, and once the step's composer is drawn nothing says the step waits on the person
    expect(within(reviewRow()).getByTestId('kas-step-paused')).toHaveTextContent('Paused')
    expect(screen.queryByTestId('kas-step-waiting')).toBeNull()
    await screen.findByLabelText('Reply to this step')
    const detail = screen.getByTestId('kas-run-detail')
    expect(detail).not.toHaveTextContent('Needs you')
    expect(detail).not.toHaveTextContent(OTHER_NAMES)
  })
})

describe('a step that waits on a question', () => {
  it('the run view names it "Needs you" in the badge, the status line, the row and the tag', async () => {
    // Given: a paused run whose Review step asked a question
    // When: the run view opens on that step
    renderDetail(questionRow())
    // Then: every place that names the wait says Needs you, and once the step's composer is drawn no other name shows
    expect(screen.getByTestId('kas-needs-you')).toHaveTextContent('Needs you')
    expect(screen.getByTestId('kas-detail-blocking')).toHaveTextContent('Review · Needs you')
    const row = reviewRow()
    expect(within(row).getByTestId('kas-step-wait')).toHaveTextContent('Needs you')
    expect(within(row).getAllByText('Needs you')).toHaveLength(2)
    await screen.findByLabelText('Reply to this step')
    expect(screen.getByTestId('kas-run-detail')).not.toHaveTextContent(OTHER_NAMES)
  })

  it("the run's card says it once, in its pause line", () => {
    // Given: the same waiting run
    // When: its card is drawn in a project's run list
    renderWithProviders(<KasRunCard row={questionRow()} approvals={[]} />)
    // Then: the pause line names the step, no second line repeats it, and no other name is drawn
    const card = screen.getByTestId('kas-run-card')
    expect(card).not.toHaveTextContent('Needs you: Review')
    expect(screen.getByTestId('kas-pause-reason')).toHaveTextContent('Review needs you.')
    expect(card).not.toHaveTextContent(OTHER_NAMES)
  })
})
