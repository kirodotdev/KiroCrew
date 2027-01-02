/**
 * Mark done and Mark failed ask for a confirm before they end a step: the
 * confirm names the step and says what the mark does, Cancel sends nothing,
 * and only the action's own button sends the request. The two marks are rows
 * of the step composer's ⋯ menu in the run view; its control row holds neither.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api } from '../../../api/client'
import type { KasRunRow } from '../../../api/client'
import { renderWithProviders } from '../../../test/helpers'
import { kasAwaitingRow, kasTranscript, mapKasNodes } from '../../../test/kasFixtures'
import { KasRunDetail } from './KasRunDetail'

const DONE_BODY =
  "The step ends now and no reply is sent to it. If this is the run's only step, the run completes at once. If you paused the run, it stays paused."
const FAILED_BODY =
  "The step fails now and no reply is sent to it. If this is the run's only step, the run fails at once. If you paused the run, it stays paused."
const NO_REPLY = 'Ending the step this way sends no reply.'

let stepAction: ReturnType<typeof vi.spyOn>
let reply: ReturnType<typeof vi.spyOn>

beforeEach(() => {
  stepAction = vi.spyOn(api, 'kasStepAction').mockResolvedValue({})
  reply = vi.spyOn(api, 'kasReplyToStep').mockResolvedValue({ sent: true })
  vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ nodeId: 'review', status: 'idle' }))
})

afterEach(() => {
  vi.restoreAllMocks()
})

function runView(row: KasRunRow) {
  return <KasRunDetail row={row} approvals={[]} slotKey="chat-abc" selectedNodeId="review" onSelectStep={() => {}} onBack={() => {}} />
}

/** The run view of the paused Review step, once its composer is drawn; answers the reply box. */
async function renderRunView(row: KasRunRow = kasAwaitingRow()): Promise<HTMLTextAreaElement> {
  renderWithProviders(runView(row))
  return (await screen.findByLabelText('Reply to this step')) as HTMLTextAreaElement
}

/** Opens the step composer's ⋯ menu; answers the open menu. */
function openMoreMenu(): HTMLElement {
  fireEvent.keyDown(within(screen.getByTestId('kas-step-reply')).getByTestId('composer-more-trigger'), { key: 'Enter' })
  return screen.getByRole('menu')
}

/** The step's two mark rows, in the step composer's ⋯ menu, which this opens. */
function markRows(): HTMLElement[] {
  const menu = openMoreMenu()
  return [within(menu).getByTestId('kas-mark-done'), within(menu).getByTestId('kas-mark-failed')]
}

describe('where the marks sit', () => {
  it("the composer's control row holds no mark; its ⋯ menu lists Mark done and Mark failed", async () => {
    // Given: the run view of a step waiting for a reply
    await renderRunView()
    // When: the person looks at the box's control row, then opens its ⋯ menu
    const controls = within(screen.getByTestId('kas-step-reply')).getByTestId('composer-control-row')
    expect(within(controls).queryByText('Mark done')).toBeNull()
    expect(within(controls).queryByText('Mark failed')).toBeNull()
    const menu = openMoreMenu()
    // Then: the menu lists both marks as menu items, by name
    expect(within(menu).getByRole('menuitem', { name: 'Mark done' })).toBeInTheDocument()
    expect(within(menu).getByRole('menuitem', { name: 'Mark failed' })).toBeInTheDocument()
    expect(stepAction).not.toHaveBeenCalled()
  })
})

async function cancelConfirm(): Promise<void> {
  const dialog = await screen.findByRole('dialog')
  fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
}

describe("the ⋯ menu's Mark done asks for a confirm first", () => {
  it('names the step, says what marking it done does, and offers Cancel and Mark done', async () => {
    // Given: the run view of a step waiting for a reply, its marks in the composer's ⋯ menu
    await renderRunView()
    const [done] = markRows()
    // When: the person presses Mark done
    fireEvent.click(done)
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

  it('Cancel sends no request and leaves the marks and the reply draft as they were', async () => {
    // Given: a reply typed but not sent, and the Mark done confirm open
    const box = await renderRunView()
    fireEvent.change(box, { target: { value: 'not ready to send' } })
    fireEvent.click(markRows()[0])
    // When: the person presses Cancel
    await cancelConfirm()
    // Then: nothing went out, both marks are usable and still say marking sends no reply, and the draft stays
    expect(stepAction).not.toHaveBeenCalled()
    expect(reply).not.toHaveBeenCalled()
    for (const mark of markRows()) {
      expect(mark).not.toHaveAttribute('data-disabled')
      expect(mark).toHaveAttribute('title', NO_REPLY)
    }
    expect(box.value).toBe('not ready to send')
  })

  it("the confirm's Mark done marks the step completed, once", async () => {
    // Given: the Mark done confirm is open
    await renderRunView()
    fireEvent.click(markRows()[0])
    const dialog = await screen.findByRole('dialog')
    // When: the person presses the confirm's Mark done
    fireEvent.click(within(dialog).getByRole('button', { name: 'Mark done' }))
    // Then: the step is marked completed, once, and no reply is sent
    await waitFor(() => expect(stepAction).toHaveBeenCalledWith('wf-await', 'review', 'complete', { path: 'loop/review', status: 'completed' }))
    expect(stepAction).toHaveBeenCalledTimes(1)
    expect(reply).not.toHaveBeenCalled()
  })
})

describe("the ⋯ menu's Mark failed asks for a confirm first", () => {
  it('names the step, says what marking it failed does, and offers Cancel and Mark failed', async () => {
    // Given: the run view of a step waiting for a reply, its marks in the composer's ⋯ menu
    await renderRunView()
    const [, failed] = markRows()
    // When: the person presses Mark failed
    fireEvent.click(failed)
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

  it('Cancel sends no request and leaves the marks and the reply draft as they were', async () => {
    // Given: a reply typed but not sent, and the Mark failed confirm open
    const box = await renderRunView()
    fireEvent.change(box, { target: { value: 'not ready to send' } })
    fireEvent.click(markRows()[1])
    // When: the person presses Cancel
    await cancelConfirm()
    // Then: nothing went out, both marks are usable and still say marking sends no reply, and the draft stays
    expect(stepAction).not.toHaveBeenCalled()
    expect(reply).not.toHaveBeenCalled()
    for (const mark of markRows()) {
      expect(mark).not.toHaveAttribute('data-disabled')
      expect(mark).toHaveAttribute('title', NO_REPLY)
    }
    expect(box.value).toBe('not ready to send')
  })

  it("the confirm's Mark failed marks the step failed, once", async () => {
    // Given: the Mark failed confirm is open
    await renderRunView()
    fireEvent.click(markRows()[1])
    const dialog = await screen.findByRole('dialog')
    // When: the person presses the confirm's Mark failed
    fireEvent.click(within(dialog).getByRole('button', { name: 'Mark failed' }))
    // Then: the step is marked failed, once, and no reply is sent
    await waitFor(() => expect(stepAction).toHaveBeenCalledWith('wf-await', 'review', 'complete', { path: 'loop/review', status: 'failed' }))
    expect(stepAction).toHaveBeenCalledTimes(1)
    expect(reply).not.toHaveBeenCalled()
  })
})

describe('after a mark confirm closes', () => {
  it.each([
    ['Mark done', 0],
    ['Mark failed', 1],
  ] as const)("%s's confirm holds focus while open, and Cancel puts it back on the ⋯ trigger that opened the menu", async (_name, index) => {
    // Given: the run view of a step waiting for a reply, its ⋯ menu opened from the keyboard
    await renderRunView()
    const trigger = within(screen.getByTestId('kas-step-reply')).getByTestId('composer-more-trigger')
    act(() => trigger.focus())
    // When: the person picks the mark, then cancels its confirm
    fireEvent.click(markRows()[index])
    const dialog = await screen.findByRole('dialog')
    // The closing menu's queued return of focus to its trigger runs first.
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })
    const insideWhileOpen = dialog.contains(document.activeElement)
    await cancelConfirm()
    // Then: focus was in the confirm, and is on the ⋯ trigger now, not on the page body
    expect(insideWhileOpen).toBe(true)
    await waitFor(() => expect(document.activeElement).toBe(trigger))
    expect(stepAction).not.toHaveBeenCalled()
  })
})

describe('a confirm for a step that can no longer be marked', () => {
  it('is withdrawn, and does not come back when the step can be marked again', async () => {
    // Given: the Mark done confirm is open on a step that can be marked
    const row = kasAwaitingRow()
    const { rerender } = renderWithProviders(runView(row))
    await screen.findByLabelText('Reply to this step')
    fireEvent.click(markRows()[0])
    await screen.findByRole('dialog')
    // When: the step stops offering the marks, then offers them again
    const replyOnly: KasRunRow = { ...row, nodes: mapKasNodes(row.nodes, n => (n.id === 'review' ? { ...n, actions: ['reply'] } : n)) }
    rerender(runView(replyOnly))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    const menu = openMoreMenu()
    expect(within(menu).queryByTestId('kas-mark-done')).toBeNull()
    expect(within(menu).queryByTestId('kas-mark-failed')).toBeNull()
    fireEvent.keyDown(menu, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('menu')).toBeNull())
    rerender(runView(row))
    // Then: the marks are back with no confirm open, and nothing was sent
    expect(markRows()[0]).not.toHaveAttribute('data-disabled')
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(stepAction).not.toHaveBeenCalled()
  })
})
