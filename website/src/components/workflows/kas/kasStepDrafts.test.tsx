import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, renderHook, screen, waitFor, within } from '@testing-library/react'

import { api } from '../../../api/client'
import type { KasRunRow } from '../../../api/client'
import { createConnectedTestStore, renderWithProviders } from '../../../test/helpers'
import { kasLoopRow, kasRow, kasTranscript, mapKasNodes } from '../../../test/kasFixtures'
import { KasRunDetail } from './KasRunDetail'
import { kasStepDraftText, resetKasStepDrafts, sendKasStepDraft, useKasStepReplyStarted, writeKasStepDraft } from './kasStepDrafts'

/* A reply being written to a step is the person's typed text: it stays with the
 * step instance it was written for, through another step's chat, a run update
 * and a refused send, and no other step's Send posts it. */

/** A run whose Plan and Review steps wait for a reply, unless `over` says otherwise; `active` is the step the run view opens on. */
const run = (over: Record<string, string> = {}, active: 'plan' | 'review' = 'review'): KasRunRow =>
  kasRow({
    activeSteps: [{ nodeId: active, label: active, sessionId: `s-${active}` }],
    nodes: mapKasNodes(kasRow().nodes, n =>
      n.id === 'plan' || n.id === 'review'
        ? { ...n, status: over[n.id] ?? 'paused', actions: (over[n.id] ?? 'paused') === 'paused' ? (['reply', 'complete', 'fail'] as const).slice() : [] }
        : n,
    ),
  })

/** The run view with `step` chosen, or the default step. */
const detail = (row: KasRunRow, step?: string) => (
  <KasRunDetail row={row} approvals={[]} slotKey="chat-abc" selectedNodeId={undefined} selectedPath={step} onSelectStep={() => {}} onBack={() => {}} />
)

/** The reply box of the step named `step`, once its chat has drawn. */
const boxOf = async (step: string) => {
  await waitFor(() => expect(within(screen.getByTestId('kas-step-breadcrumb')).getByText(step)).toBeInTheDocument())
  return (await screen.findByLabelText('Reply to this step')) as HTMLTextAreaElement
}
const type = (box: HTMLTextAreaElement, value: string) => fireEvent.change(box, { target: { value } })
const sendButton = () => within(screen.getByTestId('kas-step-reply')).getByRole('button', { name: 'Send' })

beforeEach(() => {
  resetKasStepDrafts()
  vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ status: 'idle' }))
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe("a step's reply draft", () => {
  it('no longer holds the view on its step once the person has erased it', () => {
    // Given: a box typed in, then emptied
    const { result } = renderHook(() => useKasStepReplyStarted('kas-step:a'))
    act(() => writeKasStepDraft('kas-step:a', 'never mind'))
    expect(result.current).toBe(true)
    // When / Then: blank text is no reply in progress
    act(() => writeKasStepDraft('kas-step:a', ' '))
    expect(result.current).toBe(false)
  })

  it('is still in its box after the person looked at another step, whose own box is empty', async () => {
    // Given: a reply half written to Review
    const view = renderWithProviders(detail(run(), 'loop/review'), { store: createConnectedTestStore() })
    type(await boxOf('Review'), 'retry the failing test')
    // When: the person opens Plan and comes back
    view.rerender(detail(run(), 'plan'))
    expect((await boxOf('Plan')).value).toBe('')
    expect(sendButton()).toBeDisabled()
    view.rerender(detail(run(), 'loop/review'))
    // Then: the reply is where they left it
    expect((await boxOf('Review')).value).toBe('retry the failing test')
  })

  it('survives the run view closing and opening again', async () => {
    // Given: a reply half written to Review
    const view = renderWithProviders(detail(run(), 'loop/review'), { store: createConnectedTestStore() })
    type(await boxOf('Review'), 'retry the failing test')
    // When: the person goes back to the run list and opens the run again
    view.rerender(<p>the run list</p>)
    view.rerender(detail(run(), 'loop/review'))
    // Then: the reply is still there
    expect((await boxOf('Review')).value).toBe('retry the failing test')
  })

  it('keeps its step on screen when a run update makes another step the default one', async () => {
    // Given: the run view on its default step, Review, with a reply being written
    const send = vi.spyOn(api, 'kasReplyToStep').mockResolvedValue({ sent: true })
    const view = renderWithProviders(detail(run({ plan: 'completed' })), { store: createConnectedTestStore() })
    type(await boxOf('Review'), 'retry the failing test')
    // When: Review moves on without the reply and Plan is the one that waits
    view.rerender(detail(run({ review: 'completed' }, 'plan')))
    // Then: Review stays, its box locked with the text in it and the reason under it, and nothing was sent
    const box = await boxOf('Review')
    expect(box.value).toBe('retry the failing test')
    expect(box).toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByTestId('kas-step-reply-hint')).toHaveTextContent("This step isn't waiting for a reply.")
    expect(send).not.toHaveBeenCalled()
    // and with the text cleared and the view reopened, the default step shows
    view.rerender(detail(run()))
    type(await boxOf('Review'), '')
    view.rerender(<p>the run list</p>)
    view.rerender(detail(run({ review: 'completed' }, 'plan')))
    expect((await boxOf('Plan')).value).toBe('')
  })

  it('keeps its loop pass on screen when a later pass starts, for a step opened by its name alone', async () => {
    // Given: a loop whose first pass waits on Review, opened as a step's note in the chat opens it
    const passes = (count: number): KasRunRow => {
      const row = kasLoopRow()
      const loop = row.nodes[1]
      const iterations = (loop.iterations ?? []).slice(0, count).map(pass => ({
        ...pass,
        children: pass.children.map(c => (c.id === 'review' ? { ...c, status: 'paused', actions: ['reply' as const] } : c)),
      }))
      return { ...row, nodes: [row.nodes[0], { ...loop, iterations }] }
    }
    const named = (row: KasRunRow) => (
      <KasRunDetail row={row} approvals={[]} slotKey="chat-abc" selectedNodeId="review" onSelectStep={() => {}} onBack={() => {}} />
    )
    const view = renderWithProviders(named(passes(1)), { store: createConnectedTestStore() })
    type(await boxOf('Review'), 'retry the failing test')
    // When: the loop's second pass starts
    view.rerender(named(passes(2)))
    // Then: the first pass and its text stay in view
    expect((await boxOf('Review')).value).toBe('retry the failing test')
    expect(api.kasStepTranscript).not.toHaveBeenCalledWith('wf-1', 'review', 'loop/iter-1/review')
  })

  it('keeps the box locked while its reply is on the way, and shows a refusal, after the person left and came back', async () => {
    // Given: a reply to Review the gateway has not answered yet
    let refuse: (reason: Error) => void = () => {}
    const send = vi.spyOn(api, 'kasReplyToStep').mockReturnValue(new Promise((_, reject) => { refuse = reject }))
    const view = renderWithProviders(detail(run(), 'loop/review'), { store: createConnectedTestStore() })
    type(await boxOf('Review'), 'retry the failing test')
    fireEvent.click(sendButton())
    await waitFor(() => expect(send).toHaveBeenCalledTimes(1))
    // When: the person opens Plan, comes back, and only then the gateway refuses
    view.rerender(detail(run(), 'plan'))
    expect((await boxOf('Plan')).value).toBe('')
    view.rerender(detail(run(), 'loop/review'))
    const box = await boxOf('Review')
    expect(box).toHaveAttribute('aria-disabled', 'true')
    await act(async () => refuse(new Error('This step is not waiting for a reply.')))
    // Then: the reason shows under Review's box, which holds the text for another try
    expect(await screen.findByTestId('kas-step-reply-error')).toHaveTextContent('This step is not waiting for a reply.')
    expect(box.value).toBe('retry the failing test')
    expect(send).toHaveBeenCalledTimes(1)
    // and it does not show under Plan's
    view.rerender(detail(run(), 'plan'))
    await boxOf('Plan')
    expect(screen.queryByTestId('kas-step-reply-error')).toBeNull()
  })

  it('is gone once the step took it, wherever the person is by then', async () => {
    // Given: a reply to Review the gateway has not answered yet
    let accept: (answer: { sent: boolean }) => void = () => {}
    vi.spyOn(api, 'kasReplyToStep').mockReturnValue(new Promise(resolve => { accept = resolve }))
    const view = renderWithProviders(detail(run(), 'loop/review'), { store: createConnectedTestStore() })
    type(await boxOf('Review'), 'retry the failing test')
    fireEvent.click(sendButton())
    // When: the person is on Plan as the step takes it
    view.rerender(detail(run(), 'plan'))
    await boxOf('Plan')
    await act(async () => accept({ sent: true }))
    view.rerender(detail(run(), 'loop/review'))
    // Then: Review's box is empty
    expect((await boxOf('Review')).value).toBe('')
  })

  it.each([
    ['behind the reply', 'retry the failing test and then the docs', 'and then the docs'],
    ['inside the reply', 'retry the and then the docs failing test', 'and then the docs'],
    ['in place of the reply', 'and then the docs', 'and then the docs'],
  ])('keeps only the words that land %s while it is on its way', async (_where, box, left) => {
    // Given: a reply the step has not taken yet, and dictated words landing in its box
    let accept: () => void = () => {}
    writeKasStepDraft('r\u001fs', 'retry the failing test')
    const sent = sendKasStepDraft('r\u001fs', () => new Promise<void>(resolve => { accept = resolve }))
    writeKasStepDraft('r\u001fs', box)
    // When: the step takes the reply
    accept()
    await sent
    // Then: only the later words are left to send
    expect(kasStepDraftText('r\u001fs')).toBe(left)
  })
})

describe("a step's refused mark", () => {
  it("shows under that step's box only", async () => {
    // Given: Mark done on Review, refused by the gateway
    vi.spyOn(api, 'kasStepAction').mockRejectedValue(new Error('The step already ended.'))
    const view = renderWithProviders(detail(run(), 'loop/review'), { store: createConnectedTestStore() })
    await boxOf('Review')
    fireEvent.keyDown(within(screen.getByTestId('kas-step-reply')).getByTestId('composer-more-trigger'), { key: 'Enter' })
    fireEvent.click(within(await screen.findByRole('menu')).getByRole('menuitem', { name: 'Mark done' }))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Mark done' }))
    expect(await screen.findByTestId('kas-parity-error')).toHaveTextContent('The step already ended.')
    // When: the person opens Plan
    view.rerender(detail(run(), 'plan'))
    await boxOf('Plan')
    // Then: Plan's box says nothing of it, and Review's still does
    expect(screen.queryByTestId('kas-parity-error')).toBeNull()
    view.rerender(detail(run(), 'loop/review'))
    await boxOf('Review')
    expect(screen.getByTestId('kas-parity-error')).toHaveTextContent('The step already ended.')
  })
})
