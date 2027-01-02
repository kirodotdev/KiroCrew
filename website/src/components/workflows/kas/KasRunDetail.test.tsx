import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { useState } from 'react'

import { api } from '../../../api/client'
import type { KasApproval, KasQuestion, KasRunNode, KasRunRow } from '../../../api/client'
import { ApiError } from '../../../api/apiError'
import { DropdownMenuItem } from '../../ui/dropdown-menu'
import { createConnectedTestStore, createTestStore, renderWithProviders } from '../../../test/helpers'
import { kasApproval, kasControls, kasIncludeRow, kasLoopRow, kasRow, kasTranscript, mapKasNodes } from '../../../test/kasFixtures'
import { KasRunDetail, KasStepsTree } from './KasRunDetail'
import { KasStepChat } from './KasStepChat'
import { useNoteComposerApprovals } from './kasComposerCopy'
import { clearKasDrafts } from './kasDrafts'
import { resetKasStepDrafts } from './kasStepDrafts'
import { foldReplies } from './kasModel'
import { kasStepTranscriptPrefix } from './useKasWorkflows'

beforeEach(() => {
  vi.spyOn(api, 'kasRunControl').mockResolvedValue({ workflowId: 'wf-1', row: null })
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  clearKasDrafts()
  resetKasStepDrafts()
})

const renderDetail = (row = kasRow(), extra: Partial<Parameters<typeof KasRunDetail>[0]> = {}, store = createTestStore()) => {
  const onSelectStep = vi.fn()
  const onBack = vi.fn()
  const utils = renderWithProviders(
    <KasRunDetail row={row} approvals={[]} slotKey="chat-abc" selectedNodeId={undefined} onSelectStep={onSelectStep} onBack={onBack} {...extra} />,
    { store },
  )
  return { ...utils, onSelectStep, onBack }
}

describe('KasStepsTree', () => {
  const nodes = kasRow({
    nodes: [
      ...kasRow().nodes,
      { ...kasRow().nodes[0], id: 'gone', path: 'gone', label: 'Gone', status: 'skipped', sessionId: null, agent: null },
      { ...kasRow().nodes[0], id: 'bad', path: 'bad', label: 'Bad', status: 'failed', sessionId: 's-bad', agent: null },
      { ...kasRow().nodes[0], id: 'halt', path: 'halt', label: 'Halt', status: 'aborted', sessionId: null, agent: null },
    ],
  }).nodes

  it("draws one glyph per status, and no row of a run's tree names its agent", () => {
    renderWithProviders(<KasStepsTree nodes={nodes} selectedPath={null} onSelect={() => {}} row={kasRow({ nodes })} />)
    const glyph = (label: string) => screen.getByText(label).closest('[data-testid="kas-tree-step"]')!.querySelector('[data-glyph]')!.getAttribute('data-glyph')
    expect(glyph('Plan')).toBe('completed')
    expect(glyph('Review')).toBe('running')
    expect(glyph('Fix')).toBe('pending')
    expect(glyph('Gone')).toBe('skipped')
    expect(glyph('Bad')).toBe('failed')
    expect(glyph('Halt')).toBe('stopped')
    const tree = screen.getByTestId('kas-steps-tree')
    for (const agent of ['planner', 'reviewer', 'fixer']) expect(tree).not.toHaveTextContent(agent)
    // The loop row shows its passes against the budget, not "Iteration n/m".
    expect(screen.getByTestId('kas-step-group')).toHaveTextContent('1/3')
    expect(within(screen.getByTestId('kas-step-group')).getByTestId('kas-loop-passes')).toBeInTheDocument()
  })

  it("puts model · effort in grey in its own column, no agent on a run's row, and only the duration at the right", () => {
    // Given: a run's step that names its agent, model and effort, and that took a minute
    const withModel = nodes.map(n =>
      n.id === 'plan' ? { ...n, model: 'claude-sonnet', effort: 'high', startedAt: '2026-10-16T10:00:00Z', endedAt: '2026-10-16T10:01:00Z' } : n,
    )
    // When: the run's tree draws it
    renderWithProviders(<KasStepsTree nodes={withModel} selectedPath={null} onSelect={() => {}} row={kasRow({ nodes: withModel })} />)
    // Then: the tree is one grid whose rows share its columns
    expect(screen.getByTestId('kas-steps-tree').className).toMatch(/\bgrid\b/)
    const plan = screen.getByText('Plan').closest('[data-testid="kas-tree-step"]') as HTMLElement
    expect(plan.className).toMatch(/grid-cols-subgrid/)
    // and the agent is not drawn, the model grey and always shown, the duration in a column of its own
    expect(plan).not.toHaveTextContent('planner')
    const model = within(plan).getByTestId('kas-step-model')
    expect(model).toHaveTextContent('claude-sonnet · high')
    expect(model.className).not.toMatch(/\bhidden\b/)
    expect(within(plan).getByTestId('kas-step-duration')).toHaveTextContent('1m')
    expect(within(plan).getByTestId('kas-step-meta')).not.toContainElement(within(plan).getByTestId('kas-step-duration'))
  })

  it("names a step's row by its status and its name, not its agent, for a screen reader", () => {
    // Given: a run's finished Plan step run by the planner agent, on a model
    const withModel = nodes.map(n => (n.id === 'plan' ? { ...n, model: 'claude-sonnet', effort: 'high' } : n))
    // When: the run's tree draws it
    renderWithProviders(<KasStepsTree nodes={withModel} selectedPath={null} onSelect={() => {}} row={kasRow({ nodes: withModel })} />)
    // Then: the row's button is named by its status, its name and its model, and not by its agent
    const plan = screen.getByText('Plan').closest('[data-testid="kas-tree-step"]') as HTMLElement
    expect(plan.tagName).toBe('BUTTON')
    expect(plan).toHaveAccessibleName(/Completed\s*Plan\s*claude-sonnet · high/)
    expect(plan).not.toHaveAccessibleName(/planner/)
  })

  it("draws every status glyph in the first column, whatever the row's depth", () => {
    // Given: a loop whose steps sit one level below the top-level steps
    renderWithProviders(<KasStepsTree nodes={nodes} selectedPath={null} onSelect={() => {}} />)
    // When: the rows are read
    // Then: each row's first cell holds its glyph and no tree line; the lines sit with the name
    for (const row of screen.getAllByTestId('kas-tree-step')) {
      expect(row.firstElementChild?.querySelector('[data-glyph]')).not.toBeNull()
      expect(row.firstElementChild?.querySelector('[data-lane]')).toBeNull()
    }
    const review = screen.getByText('Review').closest('[data-testid="kas-tree-step"]') as HTMLElement
    expect(review.querySelectorAll('[data-lane]')).toHaveLength(1)
  })

  it('a loop has no fold of its own: its steps are always listed', () => {
    // Given: the tree with its loop
    renderWithProviders(<KasStepsTree nodes={nodes} selectedPath={null} onSelect={() => {}} />)
    // When: the loop row is read
    const group = screen.getByTestId('kas-step-group')
    // Then: it is no button and its steps show
    expect(group.tagName).not.toBe('BUTTON')
    expect(group).not.toHaveAttribute('aria-expanded')
    expect(screen.getByText('Review')).toBeInTheDocument()
  })

  it('only a step with a session is selectable; the selected one is aria-current', () => {
    const onSelect = vi.fn()
    renderWithProviders(<KasStepsTree nodes={nodes} selectedPath="plan" onSelect={onSelect} />)
    const plan = screen.getByText('Plan').closest('[data-testid="kas-tree-step"]')!
    expect(plan).toHaveAttribute('aria-current', 'true')
    fireEvent.click(screen.getByText('Review'))
    expect(onSelect).toHaveBeenCalledWith('review', 'loop/review')
    // Fix has no session: plain text, not a button.
    expect(screen.getByText('Fix').closest('button')).toBeNull()
  })

  it('renders a loop body once (latest iteration) with a pager that selects another instance', () => {
    const onSelect = vi.fn()
    renderWithProviders(<KasStepsTree nodes={kasLoopRow().nodes} selectedPath="loop/iter-1/review" onSelect={onSelect} />)
    // The loop row shows realised passes against the budget.
    expect(screen.getByTestId('kas-loop-passes')).toHaveTextContent('2/3')
    // The body renders ONCE, from the latest iteration: Review + Fix, no per-iteration groups.
    expect(screen.queryByTestId('kas-iteration-group')).toBeNull()
    expect(screen.getAllByText('Review')).toHaveLength(1)
    const selected = screen.getByText('Review').closest('[data-testid="kas-tree-step"]')!
    expect(selected).toHaveAttribute('aria-current', 'true')
    // The selected looped step carries an iteration pager at its latest instance.
    const pager = screen.getByTestId('kas-iteration-pager')
    expect(pager).toHaveTextContent('2/2')
    // Paging back switches the instance shown below to iteration 1's.
    fireEvent.click(within(pager).getByRole('button', { name: /previous run/i }))
    expect(onSelect).toHaveBeenCalledWith('review', 'loop/iter-0/review')
  })
})

describe('KasRunDetail', () => {
  it('header, controls, and the active step chosen by default', async () => {
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript())
    const { onBack } = renderDetail()
    const detail = screen.getByTestId('kas-run-detail')
    expect(within(detail).getByRole('heading', { name: 'Review and fix' })).toBeInTheDocument()
    expect(screen.getByTestId('kas-run-progress')).toHaveTextContent('1/3 steps')
    expect(screen.getByRole('button', { name: /^pause$/i })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /open chat/i })).toBeNull()
    expect(within(screen.getByTestId('kas-steps-tree')).getByText('Review').closest('[data-testid="kas-tree-step"]')).toHaveAttribute('aria-current', 'true')
    await waitFor(() => expect(api.kasStepTranscript).toHaveBeenCalledWith('wf-1', 'review', 'loop/review'))
    fireEvent.click(screen.getByTestId('kas-detail-back'))
    expect(onBack).toHaveBeenCalled()
  })

  it('a blocked run shows its blocking line and approvals, and opens on the blocking step', async () => {
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ nodeId: 'fix' }))
    renderDetail(
      kasRow({
        activeSteps: [],
        blocking: { nodeId: 'fix', label: 'Fix', kind: 'question', sessionId: 's-fix', toolCallId: null },
        controls: kasControls({ primary: 'open', needsAttention: true }),
      }),
      { approvals: [kasApproval()] },
    )
    expect(screen.getByTestId('kas-detail-blocking')).toHaveTextContent('Fix · Needs you')
    expect(screen.getByTestId('kas-approval')).toBeInTheDocument()
    await waitFor(() => expect(api.kasStepTranscript).toHaveBeenCalledWith('wf-1', 'fix', 'loop/fix'))
  })

  it('a finished run opens on its last finished step and offers Delete', async () => {
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ nodeId: 'plan', status: 'idle' }))
    renderDetail(
      kasRow({
        status: 'completed',
        activeSteps: [],
        completedSteps: 3,
        controls: kasControls({ display: 'completed', primary: null, canStop: false, canDelete: true }),
      }),
    )
    // A finished run still shows its leaf-step tally (the reference's 49/49).
    expect(screen.getByTestId('kas-run-progress')).toHaveTextContent('3/3 steps')
    expect(screen.getByRole('button', { name: /^delete$/i })).toBeInTheDocument()
    await waitFor(() => expect(api.kasStepTranscript).toHaveBeenCalledWith('wf-1', 'plan', 'plan'))
  })

  it('a finished run with no counts reads its tally from the plan and its time from its creation', async () => {
    // Given: a completed run as the pinned engine lists it: no counts, every step done, startedAt at a resume
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ nodeId: 'plan', status: 'idle' }))
    const finish = (n: KasRunNode): KasRunNode => ({ ...n, status: 'completed', children: n.children.map(finish) })
    const row = kasRow()
    // When: the run view draws it
    renderDetail(
      kasRow({
        status: 'completed',
        activeSteps: [],
        completedSteps: null,
        totalSteps: null,
        startedAt: '2026-10-16T10:01:40Z',
        endedAt: '2026-10-16T10:01:46Z',
        nodes: row.nodes.map(finish),
        controls: kasControls({ display: 'completed', primary: null, canStop: false, canDelete: true }),
      }),
    )
    // Then: 3/3 steps, and 1m 46s since its creation at 10:00:00, not the 6s since the resume
    expect(screen.getByTestId('kas-run-progress')).toHaveTextContent('3/3 steps')
    expect(screen.getByTestId('kas-run-elapsed')).toHaveTextContent('1m 46s')
    await waitFor(() => expect(api.kasStepTranscript).toHaveBeenCalled())
  })

  it('the reader’s choice wins over the default step', async () => {
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ nodeId: 'plan' }))
    renderDetail(kasRow(), { selectedNodeId: 'plan' })
    await waitFor(() => expect(api.kasStepTranscript).toHaveBeenCalledWith('wf-1', 'plan', 'plan'))
    expect(within(screen.getByTestId('kas-steps-tree')).getByText('Plan').closest('[data-testid="kas-tree-step"]')).toHaveAttribute('aria-current', 'true')
  })

  it("opens a loop step named by its id alone on the pass that ran it, not the loop's definition row", async () => {
    // Given: a loop in its second pass, and a selection that names its Fix step by id only, as a step's note does
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ nodeId: 'fix' }))
    // When: the run view opens on that selection
    renderDetail(kasLoopRow(), { selectedNodeId: 'fix' })
    // Then: it reads the first pass's Fix, the one instance with a session
    await waitFor(() => expect(api.kasStepTranscript).toHaveBeenCalledWith('wf-1', 'fix', 'loop/iter-0/fix'))
    expect(api.kasStepTranscript).not.toHaveBeenCalledWith('wf-1', 'fix', 'loop/fix')
  })

  it("keeps a reply drafted for one run's step with that run: the same step of another run opens with an empty box", async () => {
    // Given: two runs whose Review step, at the same path, waits for a reply, both read once
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ status: 'idle' }))
    const send = vi.spyOn(api, 'kasReplyToStep').mockResolvedValue({ sent: true })
    const waiting = (workflowId: string) =>
      kasRow({
        workflowId,
        nodes: kasRow().nodes.map(n => ({
          ...n,
          children: n.children.map(c => (c.id === 'review' ? { ...c, status: 'paused', actions: ['reply' as const] } : c)),
        })),
      })
    const detail = (row: ReturnType<typeof kasRow>) => (
      <KasRunDetail row={row} approvals={[]} slotKey="chat-abc" selectedNodeId={undefined} onSelectStep={() => {}} onBack={() => {}} />
    )
    const { rerender } = renderWithProviders(detail(waiting('wf-2')))
    await screen.findByLabelText('Reply to this step')
    rerender(detail(waiting('wf-1')))
    await waitFor(() => expect(api.kasStepTranscript).toHaveBeenCalledWith('wf-1', 'review', 'loop/review'))
    fireEvent.change(await screen.findByLabelText('Reply to this step'), { target: { value: 'for the first run' } })
    // When: the same view switches to the second run, as the chat's run list does
    rerender(detail(waiting('wf-2')))
    // Then: the second run's box is empty, and Send posts nothing to it
    const box = (await screen.findByLabelText('Reply to this step')) as HTMLTextAreaElement
    expect(box.value).toBe('')
    fireEvent.click(screen.getByRole('button', { name: /send/i }))
    expect(send).not.toHaveBeenCalled()
  })

  it('names the parent chat and the step in the breadcrumb, as the steps list names it', async () => {
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript())
    const store = createTestStore()
    const base = store.getState().dashboard
    const seeded = createTestStore({ dashboard: { ...base, slots: [{ key: 'chat-abc', title: 'Workflow launch' } as never] } })
    renderDetail(kasRow(), {}, seeded)
    expect(await screen.findByTestId('kas-step-breadcrumb')).toHaveTextContent(/^From Workflow launch › Review$/)
  })

  it('keeps the header and the steps tree out of the scroll: only the step chat scrolls under them', async () => {
    // Given: a run view in the side panel
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript())
    renderDetail()
    // When: it draws
    const detail = screen.getByTestId('kas-run-detail')
    const top = screen.getByTestId('kas-run-card-top')
    await screen.findByTestId('kas-step-scroll')
    // Then: the view is the panel's height, the header and the tree's card do not shrink, and the step pane takes the rest
    expect(detail.className).toMatch(/\bflex-1\b/)
    expect(detail.className).toMatch(/\bmin-h-0\b/)
    expect(screen.getByTestId('kas-run-header').className).toMatch(/\bshrink-0\b/)
    expect(top.className).toMatch(/\bshrink-0\b/)
    expect(top).toContainElement(screen.getByTestId('kas-steps-tree'))
    // A long tree scrolls in its own block, at most half the view, so the chat keeps the rest
    expect(top.className).toMatch(/max-h-\[50%\]/)
    expect(top.className).toMatch(/\boverflow-y-auto\b/)
    const pane = screen.getByTestId('kas-step-pane')
    expect(pane.className).toMatch(/\bflex-1\b/)
    expect(pane.className).toMatch(/\bmin-h-0\b/)
    expect(pane).toContainElement(screen.getByTestId('kas-step-scroll'))
  })

  it('resizes the steps block from the divider under it, and gives it back its default on a double-click', async () => {
    // Given: a run view 800 px tall from the steps block's top, with that block 200 px tall
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript())
    renderDetail()
    await waitFor(() => expect(api.kasStepTranscript).toHaveBeenCalled())
    const rect = (el: Element, r: Partial<DOMRect>) =>
      Object.defineProperty(el, 'getBoundingClientRect', { value: () => ({ top: 0, bottom: 0, height: 0, ...r }), configurable: true })
    const card = screen.getByTestId('kas-run-card-top')
    rect(screen.getByTestId('kas-run-detail'), { bottom: 900 })
    rect(card, { top: 100, bottom: 300, height: 200 })
    const divider = screen.getByRole('separator', { name: 'Resize the steps and the step chat' })
    rect(divider, { height: 12 })
    expect(card.className).toMatch(/max-h-\[50%\]/)
    // When: the person moves the divider down a step with the keyboard, then drags it
    fireEvent.keyDown(divider, { key: 'ArrowDown' })
    // Then: the block takes the new height, past its default cap
    expect(card.style.height).toBe('224px')
    expect(card.className).not.toMatch(/max-h-\[50%\]/)
    fireEvent.pointerDown(divider, { pointerId: 1, button: 0, pointerType: 'mouse', clientY: 300 })
    fireEvent.pointerMove(divider, { pointerId: 1, clientY: 9000 })
    fireEvent.pointerUp(divider, { pointerId: 1 })
    expect(card.style.height).toBe('568px')
    // and a double-click hands the height back to the default
    fireEvent.doubleClick(divider)
    expect(card.style.height).toBe('')
    expect(card.className).toMatch(/max-h-\[50%\]/)
  })

  it("ends the divider's drag when the pointer capture is lost, so a later move resizes nothing", async () => {
    // Given: a run view 800 px tall from the steps block's top, its divider grabbed at the block's bottom edge and dragged
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript())
    renderDetail()
    await waitFor(() => expect(api.kasStepTranscript).toHaveBeenCalled())
    const rect = (el: Element, r: Partial<DOMRect>) =>
      Object.defineProperty(el, 'getBoundingClientRect', { value: () => ({ top: 0, bottom: 0, height: 0, ...r }), configurable: true })
    const card = screen.getByTestId('kas-run-card-top')
    rect(screen.getByTestId('kas-run-detail'), { bottom: 900 })
    rect(card, { top: 100, bottom: 300, height: 200 })
    const divider = screen.getByRole('separator', { name: 'Resize the steps and the step chat' })
    rect(divider, { height: 12 })
    fireEvent.pointerDown(divider, { pointerId: 1, button: 0, pointerType: 'mouse', clientY: 300 })
    fireEvent.pointerMove(divider, { pointerId: 1, clientY: 350 })
    expect(card.style.height).toBe('250px')
    expect(divider).toHaveAttribute('data-dragging', 'true')
    // When: the browser takes the pointer capture away, and the pointer moves on
    fireEvent.lostPointerCapture(divider, { pointerId: 1 })
    fireEvent.pointerMove(divider, { pointerId: 1, clientY: 500 })
    // Then: the drag is over and the block keeps the height it had
    expect(divider).not.toHaveAttribute('data-dragging')
    expect(card.style.height).toBe('250px')
  })

  it("ends the divider's drag on a release outside it when the pointer could not be captured", async () => {
    // Given: a browser that refuses the divider's pointer capture, and the divider grabbed and dragged
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript())
    renderDetail()
    await waitFor(() => expect(api.kasStepTranscript).toHaveBeenCalled())
    const rect = (el: Element, r: Partial<DOMRect>) =>
      Object.defineProperty(el, 'getBoundingClientRect', { value: () => ({ top: 0, bottom: 0, height: 0, ...r }), configurable: true })
    const card = screen.getByTestId('kas-run-card-top')
    rect(screen.getByTestId('kas-run-detail'), { bottom: 900 })
    rect(card, { top: 100, bottom: 300, height: 200 })
    const divider = screen.getByRole('separator', { name: 'Resize the steps and the step chat' })
    rect(divider, { height: 12 })
    Object.defineProperty(divider, 'setPointerCapture', {
      value: () => {
        throw new DOMException('No active pointer', 'NotFoundError')
      },
      configurable: true,
    })
    fireEvent.pointerDown(divider, { pointerId: 1, button: 0, pointerType: 'mouse', clientY: 300 })
    fireEvent.pointerMove(divider, { pointerId: 1, clientY: 350 })
    // When: the pointer is released over another part of the page
    fireEvent.pointerUp(window, { pointerId: 1, clientY: 360 })
    // Then: the drag is over
    expect(divider).not.toHaveAttribute('data-dragging')
  })

  it('keeps a dragged steps block inside the room a smaller run view leaves, so the step chat keeps its least height', async () => {
    // Given: a run view 800 px tall from the steps block's top, the block dragged to its tallest (568 px), and an observer of the view's size
    const watching = new Map<Element, ResizeObserverCallback[]>()
    vi.stubGlobal(
      'ResizeObserver',
      class {
        constructor(private cb: ResizeObserverCallback) {}
        observe(target: Element) {
          watching.set(target, [...(watching.get(target) ?? []), this.cb])
        }
        unobserve() {}
        disconnect() {}
      },
    )
    onTestFinished(() => vi.unstubAllGlobals())
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript())
    renderDetail()
    await waitFor(() => expect(api.kasStepTranscript).toHaveBeenCalled())
    const rect = (el: Element, r: Partial<DOMRect>) =>
      Object.defineProperty(el, 'getBoundingClientRect', { value: () => ({ top: 0, bottom: 0, height: 0, ...r }), configurable: true })
    const panel = screen.getByTestId('kas-run-detail')
    const card = screen.getByTestId('kas-run-card-top')
    rect(panel, { bottom: 900 })
    rect(card, { top: 100, bottom: 300, height: 200 })
    const divider = screen.getByRole('separator', { name: 'Resize the steps and the step chat' })
    rect(divider, { height: 12 })
    fireEvent.keyDown(divider, { key: 'End' })
    expect(card.style.height).toBe('568px')
    // When: the window shrinks and the run view ends 400 px higher
    rect(panel, { bottom: 500 })
    act(() => (watching.get(panel) ?? []).forEach(cb => cb([{ target: panel } as unknown as ResizeObserverEntry], {} as ResizeObserver)))
    // Then: the block shrinks to what leaves the step chat 220 px: 500 - 100 - 12 - 220
    expect(card.style.height).toBe('168px')
  })

  it('lays the steps tree as a full-width table above the step chat', async () => {
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript())
    renderDetail()
    const tree = await screen.findByTestId('kas-steps-tree')
    const chat = screen.getByTestId('kas-step-chat')
    // Tree on top, chat below — one column, no side-by-side layout toggle.
    expect(tree.compareDocumentPosition(chat) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(screen.getByTestId('kas-run-detail')).not.toHaveAttribute('data-layout')
  })

  it('on a narrow pane the header wraps: the meta and controls move under the name and nothing holds its width', () => {
    // Given: a run whose header names its parent chat, steps, elapsed time and controls
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript())
    const store = createTestStore()
    const base = store.getState().dashboard
    const seeded = createTestStore({ dashboard: { ...base, slots: [{ key: 'chat-abc', title: 'Workflow launch' } as never] } })
    // When: the header draws
    renderDetail(kasRow(), {}, seeded)
    // Then: the header and its meta group wrap, and neither the group nor the parent chat is fixed-width
    const header = screen.getByTestId('kas-run-header')
    const meta = screen.getByTestId('kas-run-meta')
    expect(header.className).toMatch(/\bflex-wrap\b/)
    expect(meta.className).toMatch(/\bflex-wrap\b/)
    expect(meta.className).toMatch(/\bmin-w-0\b/)
    expect(meta.className).not.toMatch(/\bshrink-0\b/)
    expect(screen.getByTestId('kas-created-by').className).toMatch(/\bmin-w-0\b/)
    expect(within(meta).getByRole('button', { name: /^stop run$/i })).toBeInTheDocument()
  })

  it("has one Stop, at the header's right, and none on the running step's row", () => {
    // Given: a running run whose running step Kiro Agent lets the person cancel
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript())
    renderDetail(kasIncludeRow())
    // When: the person opens the included workflow that holds that step in the tree
    fireEvent.click(screen.getByTestId('kas-include-group'))
    // Then: the view's only Stop is the run's, in the header's meta and controls group
    const stops = screen.getAllByRole('button', { name: /stop/i })
    expect(stops).toHaveLength(1)
    expect(within(screen.getByTestId('kas-run-meta')).getByRole('button', { name: /^stop run$/i })).toBe(stops[0])
    expect(within(screen.getByTestId('kas-steps-tree')).queryByRole('button', { name: /stop/i })).toBeNull()
  })

  it('keeps a long run name beside the back arrow: the arrow, status icon and name are one header item that never wraps', () => {
    // Given: a run whose display name is far wider than a side panel
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript())
    const name = 'walk-ask with a long display name to check how the run view header wraps in a narrow side panel'
    // When: the header draws
    renderDetail(kasRow({ name }))
    // Then: the name sits in the back arrow's item, which does not wrap and may shrink, apart from the meta group
    const titleLine = screen.getByTestId('kas-run-title-line')
    expect(titleLine.parentElement).toBe(screen.getByTestId('kas-run-header'))
    expect(within(titleLine).getByTestId('kas-detail-back')).toBeInTheDocument()
    expect(within(titleLine).getByRole('heading', { name })).toHaveClass('truncate', 'min-w-0')
    expect(titleLine.className).not.toMatch(/\bflex-wrap\b/)
    expect(titleLine.className).toMatch(/\bmin-w-0\b/)
    expect(titleLine).not.toContainElement(screen.getByTestId('kas-run-meta'))
  })

  it('names the parent chat on the right and links it', async () => {
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript())
    const store = createTestStore()
    const base = store.getState().dashboard
    const seeded = createTestStore({ dashboard: { ...base, slots: [{ key: 'chat-abc', title: 'Workflow launch' } as never] } })
    renderDetail(kasRow(), {}, seeded)
    expect(screen.getByTestId('kas-created-by')).toHaveTextContent('Created by session Workflow launch')
    expect(screen.getByTestId('kas-created-by-link')).toHaveTextContent('Workflow launch')
    // The header row keeps to the run's own two controls, so the chat's name has a line of its own.
    expect(screen.getByTestId('kas-run-header')).not.toContainElement(screen.getByTestId('kas-created-by'))
    expect(within(screen.getByTestId('kas-run-meta')).getAllByRole('button').length).toBeLessThanOrEqual(2)
  })

  it.each([
    ['drawn above the composer is answered there, not here too', ['ap-1'], false, []],
    ['no composer draws is answered here', [], false, ['ap-1']],
    ['drawn above a composer this view covers is answered here', ['ap-1'], true, ['ap-1']],
  ] as const)('a request %s', (_case, above, coversChat, here) => {
    // Given: a run with one held request, and a composer that draws it or not
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript())
    function Composer() {
      useNoteComposerApprovals('chat-abc', above)
      return null
    }
    // When: the run's view is open beside that composer
    renderWithProviders(
      <>
        <Composer />
        <KasRunDetail row={kasRow()} approvals={[kasApproval()]} slotKey="chat-abc" coversChat={coversChat} selectedNodeId={undefined} onSelectStep={() => {}} onBack={() => {}} />
      </>,
    )
    // Then: its buttons are on screen once
    expect(screen.queryAllByTestId('kas-approval')).toHaveLength(here.length)
  })

  it("cuts a long chat title inside the label, so its start stays readable, and keeps the whole title on hover", () => {
    // Given: a run whose chat has a title wider than the label's cap
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript())
    const base = createTestStore().getState().dashboard
    const seeded = createTestStore({ dashboard: { ...base, slots: [{ key: 'chat-abc', title: 'Workflow: build-and-verify' } as never] } })
    // When: the header draws
    renderDetail(kasRow(), {}, seeded)
    // Then: the label is a row whose prefix keeps its width and whose title button is the part that truncates
    const label = screen.getByTestId('kas-created-by')
    expect(label).toHaveClass('flex')
    expect(label.className).not.toMatch(/\btruncate\b/)
    expect(label).toHaveAttribute('title', 'Workflow: build-and-verify')
    expect(label.firstElementChild).toHaveClass('shrink-0')
    expect(screen.getByTestId('kas-created-by-link')).toHaveClass('truncate', 'min-w-0')
  })
})

describe('KasStepChat', () => {
  it('renders the prompt, a per-reply chip that expands to its narration and tool rows, and the reply', async () => {
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ status: 'idle' }))
    renderWithProviders(<KasStepChat workflowId="wf-1" nodeId="review" stepRunning={false} chatTitle={null} agent="reviewer" />)
    expect(await screen.findByTestId('kas-step-user')).toHaveTextContent('Review the diff for bugs.')
    expect(screen.getByTestId('kas-step-breadcrumb')).toHaveTextContent(/^From this chat › review$/)
    // The reply is always visible; its work folds behind a right-aligned chip
    // (closed by default, "Collapse all steps" on).
    const reply = screen.getByTestId('kas-step-assistant')
    expect(reply).toHaveTextContent('Found one issue')
    expect(reply.querySelector('strong')).toHaveTextContent('one')
    const chip = screen.getByTestId('kas-step-chip')
    expect(chip).toHaveTextContent('Thought (1) + Tools (1)')
    expect(chip).toHaveAttribute('data-open', 'false')
    expect(screen.queryByTestId('kas-step-tool')).toBeNull()
    expect(screen.queryByTestId('kas-step-reasoning')).toBeNull()
    // Open the chip: the short thinking reads as inline narration, the tool row by its command.
    fireEvent.click(within(chip).getByRole('button'))
    const reasoning = screen.getByTestId('kas-step-reasoning')
    expect(reasoning.tagName).not.toBe('DETAILS')
    expect(reasoning).toHaveTextContent('Let me look at the changed files first.')
    const tool = screen.getByTestId('kas-step-tool')
    expect(tool).toHaveTextContent('git diff --stat')
    expect(tool).not.toHaveTextContent('Run Command')
    const toggle = within(tool).getByRole('button')
    expect(toggle).toHaveAttribute('title', 'Run Command')
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(toggle)
    expect(within(tool).getByText(/1 file changed/)).toBeInTheDocument()
  })

  it("draws a finished step's model, credits and elapsed time in the chat's meta line under its reply, and no line under the composer", async () => {
    // Given: a finished step whose session ran on claude for 0.23 credits from 10:01:00 to 10:02:05
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(
      kasTranscript({ status: 'idle', entries: [...kasTranscript().entries.slice(0, 3), { kind: 'assistant', id: 'a1', ts: '2026-10-16T10:02:05Z', text: 'Found one issue.', reasoning: false }] }),
    )
    // When: its chat draws
    renderWithProviders(<KasStepChat workflowId="wf-1" nodeId="review" stepRunning={false} chatTitle={null} agent="reviewer" />)
    // Then: the meta line reads as a chat reply's, between the reply and its timestamp, and the composer has none under it
    const line = await screen.findByTestId('turn-stats')
    expect(line.textContent?.replace(/\s+/g, ' ').trim()).toMatch(/^claude ·\s*0\.23 credits ·\s*1m 5s$/)
    expect(screen.getByTestId('kas-step-assistant').nextElementSibling).toBe(line)
    expect(line.nextElementSibling).toBe(screen.getByTestId('kas-step-ts'))
    expect(within(screen.getByTestId('kas-step-reply')).queryByTestId('turn-stats')).toBeNull()
    expect(screen.queryByTestId('kas-step-footer')).toBeNull()
  })

  it("puts the meta line after a step's closing note when no reply follows it", async () => {
    // Given: a finished step whose last act was its note to the parent chat
    const note = {
      kind: 'tool' as const, id: 'p', ts: null, toolCallId: 'p', name: 'send_message', title: null, toolKind: null, status: 'completed',
      input: '{"message":"Review done","severity":"success"}', output: null,
    }
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ status: 'idle', entries: [...kasTranscript().entries, note] }))
    // When: its chat draws
    renderWithProviders(<KasStepChat workflowId="wf-1" nodeId="review" stepRunning={false} chatTitle={null} agent="reviewer" />)
    // Then: one line, right after the note card
    const line = await screen.findByTestId('turn-stats')
    expect(screen.getAllByTestId('turn-stats')).toHaveLength(1)
    expect(screen.getByTestId('kas-step-parent').nextElementSibling).toBe(line)
  })

  it('folds the transcript per reply: prompt / chip+reply / trailing work / parent card', () => {
    const user = { kind: 'user' as const, id: 'u', ts: null, text: 'go' }
    const think = { kind: 'assistant' as const, id: 'r', ts: null, text: 'hm', reasoning: true }
    const say = (id: string) => ({ kind: 'assistant' as const, id, ts: '2026-10-16T10:00:00Z', text: id, reasoning: false })
    const tool = (id: string) => ({
      kind: 'tool' as const, id, ts: null, toolCallId: id, name: 'x', title: null, toolKind: 'execute', status: 'completed', input: id, output: null,
    })
    const parent = {
      kind: 'tool' as const, id: 'p', ts: null, toolCallId: 'p', name: 'send_message', title: null, toolKind: null, status: 'completed',
      input: '{"message":"done","severity":"success"}', output: null,
    }
    const blocks = foldReplies([user, think, tool('t1'), say('mid'), tool('t2'), parent, say('end')])
    expect(blocks.map(b => b.kind)).toEqual(['prompt', 'reply', 'work', 'parent', 'reply'])
    const first = blocks[1]
    expect(first.kind === 'reply' && first.chip ? [first.chip.thoughts, first.chip.tools] : null).toEqual([1, 1])
    const trailing = blocks[2]
    expect(trailing.kind === 'work' ? [trailing.chip.thoughts, trailing.chip.tools] : null).toEqual([0, 1])
    const last = blocks[4]
    // Nothing happened between the parent card and the final reply, so no chip.
    expect(last.kind === 'reply' ? last.chip : 'x').toBeNull()
  })

  it('a long thinking block folds to DETAILS inside its chip', async () => {
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(
      kasTranscript({ status: 'idle', entries: [{ kind: 'assistant', id: 'r', ts: null, text: 'x'.repeat(600), reasoning: true }] }),
    )
    renderWithProviders(<KasStepChat workflowId="wf-1" nodeId="review" stepRunning={false} chatTitle="x" agent={null} />)
    const chip = await screen.findByTestId('kas-step-chip')
    expect(chip).toHaveTextContent('Thought (1)')
    fireEvent.click(within(chip).getByRole('button'))
    const reasoning = screen.getByTestId('kas-step-reasoning')
    expect(reasoning.tagName).toBe('DETAILS')
    expect(reasoning).not.toHaveAttribute('open')
  })

  it('collapses a long prompt behind Show more', async () => {
    const long = Array.from({ length: 12 }, (_, i) => `line ${i}`).join('\n')
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(
      kasTranscript({ status: 'idle', entries: [{ kind: 'user', id: 'u', ts: null, text: long }] }),
    )
    renderWithProviders(<KasStepChat workflowId="wf-1" nodeId="review" stepRunning={false} chatTitle="x" agent={null} />)
    const more = await screen.findByRole('button', { name: /show more/i })
    const body = () => screen.getByTestId('kas-step-user').firstElementChild as HTMLElement
    expect(body()).toHaveClass('overflow-hidden')
    fireEvent.click(more)
    expect(screen.getByRole('button', { name: /show less/i })).toBeInTheDocument()
    expect(body()).not.toHaveClass('overflow-hidden')
  })

  it('renders the step prompt as Markdown, not raw text', async () => {
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(
      kasTranscript({
        status: 'idle',
        entries: [{ kind: 'user', id: 'u', ts: null, text: '## Investigation brief\n\n1. Stack\n2. Pages' }],
      }),
    )
    renderWithProviders(<KasStepChat workflowId="wf-1" nodeId="review" stepRunning={false} chatTitle="x" agent={null} />)
    expect(await screen.findByRole('heading', { name: 'Investigation brief' })).toBeInTheDocument()
    expect(screen.getByTestId('kas-step-user')).not.toHaveTextContent('##')
    expect(screen.getByTestId('kas-step-user').querySelectorAll('li')).toHaveLength(2)
  })

  it('says a step has not started on 404 step_unknown', async () => {
    vi.spyOn(api, 'kasStepTranscript').mockRejectedValue(new ApiError(404, 'no session', JSON.stringify({ code: 'step_unknown' })))
    renderWithProviders(<KasStepChat workflowId="wf-1" nodeId="fix" stepRunning={false} chatTitle={null} agent="fixer" />)
    expect(await screen.findByTestId('kas-step-not-started')).toHaveTextContent('This step has not started.')
  })

  it('reads a running step once and again only when its transcript is marked stale', async () => {
    // Given: a running step's chat, read once at mount
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const read = vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript())
    const { queryClient } = renderWithProviders(<KasStepChat workflowId="wf-1" nodeId="review" stepRunning chatTitle={null} agent={null} />)
    await waitFor(() => expect(read).toHaveBeenCalledTimes(1))
    // A turn still running has no meta line yet, as a chat reply that streams.
    await screen.findByTestId('kas-step-assistant')
    expect(screen.queryByTestId('turn-stats')).toBeNull()
    // When: 6.5 s pass, then the step's transcript frame marks it stale
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6500)
    })
    expect(read).toHaveBeenCalledTimes(1)
    await act(async () => {
      await queryClient.invalidateQueries({ queryKey: kasStepTranscriptPrefix('wf-1', 'review') })
    })
    // Then: no timer read it again, and the frame's invalidation did
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2))
  })

  it('reads a finished step once', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const read = vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ status: 'idle' }))
    renderWithProviders(<KasStepChat workflowId="wf-1" nodeId="plan" stepRunning={false} chatTitle={null} agent={null} />)
    await waitFor(() => expect(read).toHaveBeenCalledTimes(1))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6500)
    })
    expect(read).toHaveBeenCalledTimes(1)
  })
})

describe('KasStepChat: what ran the step', () => {
  it.each([
    ["the session's own effort beside its own model", { model: 'model-b', effort: 'low' }, 'low'],
    ["no effort when the session's model has none", { model: 'model-b', effort: null }, null],
    ["the plan's effort when the session names no model", { model: null }, 'high'],
  ])('shows %s', async (_case, session, effort) => {
    // Given: a step the plan gives a model at high effort, and what its session says it ran on
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ status: 'idle', ...session }))
    // When: its chat opens
    renderWithProviders(<KasStepChat workflowId="wf-1" nodeId="review" stepRunning={false} chatTitle={null} agent="reviewer" model="model-a" effort="high" />)
    // Then: the effort on screen belongs to the model on screen
    const form = await screen.findByTestId('kas-step-reply')
    expect(form).toHaveTextContent(session.model ?? 'model-a')
    for (const word of ['low', 'high']) {
      if (word === effort) expect(form).toHaveTextContent(new RegExp(word, 'i'))
      else expect(form).not.toHaveTextContent(new RegExp(word, 'i'))
    }
  })
})

describe('KasRunDetail: the step that waits on the person', () => {
  const twoSteps = (asks: 'first' | 'second', over: Partial<KasRunNode> = {}) => {
    const node = { ...kasRow().nodes[0], children: [], status: 'paused' as const, ...over }
    return kasRow({
      activeSteps: [],
      blocking: { kind: 'question', nodeId: asks, sessionId: `s-${asks}` } as never,
      nodes: [
        { ...node, id: 'first', path: 'first', label: 'First', sessionId: 's-first' },
        { ...node, id: 'second', path: 'second', label: 'Second', sessionId: 's-second' },
      ],
    })
  }
  const Detail = ({ row, approvals = [], questions = [] }: { row: KasRunRow; approvals?: KasApproval[]; questions?: KasQuestion[] }) => {
    const [selected, setSelected] = useState<{ id: string; path: string }>()
    return <KasRunDetail row={row} approvals={approvals} questions={questions} slotKey="chat-abc" selectedNodeId={selected?.id} selectedPath={selected?.path} onSelectStep={(id, path) => setSelected({ id, path })} onBack={() => {}} />
  }
  const box = () => screen.findByLabelText<HTMLTextAreaElement>('Reply to this step')
  beforeEach(() => {
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ status: 'idle' }))
  })

  it('the view follows it when no reply is begun', async () => {
    const read = vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ status: 'idle' }))
    const { rerender } = renderWithProviders(<Detail row={twoSteps('second')} />)
    await box()
    rerender(<Detail row={twoSteps('first')} />)
    await waitFor(() => expect(read.mock.calls.some(call => call[1] === 'first')).toBe(true))
  })

  it("a step whose request waits says so on its row and in its locked box", async () => {
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ status: 'running' }))
    renderWithProviders(<Detail row={twoSteps('second', { status: 'running', waitingFor: 'approval' })} />, { store: createConnectedTestStore() })
    expect((await box()).placeholder).toBe("Allow or deny this step's request first.")
    expect(screen.getAllByTestId('kas-step-wait').map(el => el.textContent)).toContain('Needs approval')
  })

  it.each([
    ['a request', { approvals: [kasApproval({ nodeId: 'second' })] }, 'Needs approval', "Allow or deny this step's request first."],
    ['a question', { questions: [{ key: 'q', workflowId: twoSteps('second').workflowId, nodeId: 'second', questions: [] }] }, 'Needs you', "Answer this step's question first."],
  ])('%s on screen marks its running step before Kiro Agent does', async (_name, asks, word, hint) => {
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ status: 'running' }))
    renderWithProviders(<Detail row={twoSteps('second', { status: 'running' })} {...asks} />, { store: createConnectedTestStore() })
    expect((await box()).placeholder).toBe(hint)
    expect(screen.getByTestId('kas-step-wait')).toHaveTextContent(word)
  })

  it('takes the caret when the person opened the step, and never when the view moved there by itself or they type elsewhere', async () => {
    const Page = ({ row, chosen }: { row: ReturnType<typeof kasRow>; chosen?: string }) => (
      <>
        <textarea aria-label="chat composer" />
        <KasRunDetail row={row} approvals={[]} slotKey="chat-abc" selectedNodeId={chosen} selectedPath={chosen} onSelectStep={() => {}} onBack={() => {}} />
      </>
    )
    // Given: a run opened with no step chosen, and the caret nowhere
    const view = renderWithProviders(<Page row={twoSteps('second')} />)
    // When: its waiting step shows, and then another step waits
    await box()
    view.rerender(<Page row={twoSteps('first')} />)
    await waitFor(() => expect(screen.getByTestId('kas-step-reply-target')).toHaveTextContent('First'))
    // Then: the box did not take it
    expect(document.body).toHaveFocus()
    // When: the person types in the chat and a step they chose earlier opens again
    screen.getByLabelText('chat composer').focus()
    view.rerender(<Page row={twoSteps('first')} chosen="second" />)
    await waitFor(() => expect(screen.getByTestId('kas-step-reply-target')).toHaveTextContent('Second'))
    expect(screen.getByLabelText('chat composer')).toHaveFocus()
    // When: they choose a step with the caret in no field
    screen.getByLabelText('chat composer').blur()
    view.rerender(<Page row={twoSteps('first')} chosen="first" />)
    // Then: they land in its box
    await waitFor(() => expect(screen.getByLabelText('Reply to this step')).toHaveFocus())
  })
})

describe('KasStepChat — reply composer', () => {
  beforeEach(() => {
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ status: 'idle' }))
  })
  // The composer is the main chat's, which sends only while the gateway's socket is open.
  const renderChat = (ui: Parameters<typeof renderWithProviders>[0]) => renderWithProviders(ui, { store: createConnectedTestStore() })

  it('is the main chat composer, locked with its reason in the box until the step awaits a reply', async () => {
    // Given: a step that is not waiting for a reply
    renderChat(<KasStepChat workflowId="wf-1" nodeId="review" path="loop/iter-1/review" stepRunning={false} chatTitle={null} agent="reviewer" />)
    // When: its composer draws
    const form = await screen.findByTestId('kas-step-reply')
    // Then: the chat's own input box, read-only, saying why, with Send off
    expect(form).toHaveAttribute('data-can-reply', 'false')
    expect(within(form).getByTestId('input-wrapper')).toBeInTheDocument()
    const box = screen.getByLabelText('Reply to this step')
    expect(box).toHaveAttribute('aria-disabled', 'true')
    expect(box).toHaveAttribute('placeholder', "This step isn't waiting for a reply.")
    expect(within(form).getByRole('button', { name: 'Send' })).toBeDisabled()
  })

  it("holds a parked step's reply while the gateway's socket is down, as the main chat does", async () => {
    // Given: a step parked for a reply, on a dashboard whose socket has not opened
    const send = vi.spyOn(api, 'kasReplyToStep').mockResolvedValue({ sent: true })
    renderWithProviders(<KasStepChat workflowId="wf-1" nodeId="review" path={null} stepRunning={false} canReply chatTitle={null} agent="reviewer" />)
    const box = await screen.findByLabelText('Reply to this step')
    // When: the person types a reply and presses Enter
    fireEvent.change(box, { target: { value: 'go on' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    // Then: Send stays off, saying it waits for the gateway, and nothing is sent
    const sendButton = within(screen.getByTestId('kas-step-reply')).getByRole('button', { name: 'Send' })
    expect(sendButton).toBeDisabled()
    expect(sendButton).toHaveAttribute('title', 'Connecting to the gateway…')
    expect(send).not.toHaveBeenCalled()
  })

  it('says a running step takes a reply once it asks for one', async () => {
    // Given: a running step
    // When: its composer draws
    renderChat(<KasStepChat workflowId="wf-1" nodeId="review" path={null} stepRunning chatTitle={null} agent="reviewer" />)
    // Then: the locked box says when it opens
    const box = await screen.findByLabelText('Reply to this step')
    expect(box).toHaveAttribute('placeholder', 'You can reply once this step asks for your input.')
  })

  it('sends the reply with the step path, clears on success, and refetches', async () => {
    // Given: a step parked for the person's reply
    const send = vi.spyOn(api, 'kasReplyToStep').mockResolvedValue({ sent: true })
    renderChat(<KasStepChat workflowId="wf-1" nodeId="review" path="loop/iter-1/review" stepRunning={false} canReply chatTitle={null} agent="reviewer" />)
    const box = (await screen.findByLabelText('Reply to this step')) as HTMLTextAreaElement
    const button = within(screen.getByTestId('kas-step-reply')).getByRole('button', { name: 'Send' })
    expect(button).toBeDisabled()
    // When: the person types a reply and presses Send
    fireEvent.change(box, { target: { value: '  retry the failing test  ' } })
    expect(button).toBeEnabled()
    fireEvent.click(button)
    // Then: the trimmed reply goes to that step instance and the box empties
    await waitFor(() => expect(send).toHaveBeenCalledWith('wf-1', 'review', 'retry the failing test', 'loop/iter-1/review'))
    await waitFor(() => expect(box.value).toBe(''))
  })

  it('Enter sends, as in the main chat', async () => {
    // Given: a step parked for a reply, with a reply typed
    const send = vi.spyOn(api, 'kasReplyToStep').mockResolvedValue({ sent: true })
    renderChat(<KasStepChat workflowId="wf-1" nodeId="review" path={null} stepRunning={false} canReply chatTitle={null} agent="reviewer" />)
    const box = await screen.findByLabelText('Reply to this step')
    fireEvent.change(box, { target: { value: 'go on' } })
    // When: the person presses Enter
    fireEvent.keyDown(box, { key: 'Enter' })
    // Then: the reply is sent
    await waitFor(() => expect(send).toHaveBeenCalledWith('wf-1', 'review', 'go on', null))
  })

  it("names the step's agent, model and effort on the shelf as labels, with no picker", async () => {
    // Given: a step whose run gave it a model and an effort (the transcript names no model)
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ status: 'idle', model: null }))
    renderChat(
      <KasStepChat workflowId="wf-1" nodeId="review" path={null} stepRunning={false} canReply chatTitle={null} agent="reviewer" model="claude-sonnet" effort="high" />,
    )
    // When: its composer draws
    const shelf = await screen.findByTestId('composer-context-shelf')
    // Then: the agent and model read as text where the chat's chips sit, and nothing on the shelf opens a picker
    expect(within(shelf).getByTestId('kas-composer-agent')).toHaveTextContent('reviewer')
    expect(within(shelf).getByTestId('kas-composer-model')).toHaveTextContent('claude-sonnet')
    expect(within(shelf).getByTestId('kas-composer-model')).toHaveTextContent('High')
    expect(within(shelf).queryByRole('button')).toBeNull()
    expect(screen.queryByTestId('composer-model-chip')).toBeNull()
  })

  it("puts the composer last in the step chat, under the scrolling chat, with Mark done in the box's ⋯ menu and nothing under the box", async () => {
    // Given: a step that offers Mark done
    renderChat(
      <KasStepChat
        workflowId="wf-1"
        nodeId="plan"
        path={null}
        stepRunning={false}
        canReply
        chatTitle={null}
        agent="planner"
        stepActions={<DropdownMenuItem>Mark done</DropdownMenuItem>}
      />,
    )
    // When: its chat draws
    const form = await screen.findByTestId('kas-step-reply')
    // Then: the chat scrolls in its own box, and the composer block is the column's last item, which does not shrink
    const chat = screen.getByTestId('kas-step-chat')
    const scroll = screen.getByTestId('kas-step-scroll')
    expect(chat.className).toMatch(/\bflex-1\b/)
    expect(chat.className).toMatch(/\bmin-h-0\b/)
    expect(scroll.className).toMatch(/\boverflow-y-auto\b/)
    expect(scroll.className).toMatch(/\bmin-h-0\b/)
    expect(scroll).toContainElement(screen.getByTestId('kas-step-assistant'))
    expect(chat.lastElementChild).toBe(form)
    expect(form.className).toMatch(/\bshrink-0\b/)
    // and it is the side panel's bottom bar, with no line above it, as the main chat's composer has none
    expect(form).toHaveAttribute('data-panel-bottom-bar')
    expect(form.className).not.toMatch(/\bborder-t\b/)
    const controls = within(form).getByTestId('composer-control-row')
    expect(within(controls).queryByText('Mark done')).toBeNull()
    fireEvent.keyDown(within(form).getByTestId('composer-more-trigger'), { key: 'Enter' })
    expect(within(screen.getByRole('menu')).getByRole('menuitem', { name: 'Mark done' })).toBeInTheDocument()
    // A parked step's turn is over: its meta line is in the chat, not under the composer.
    expect(scroll).toContainElement(screen.getByTestId('turn-stats'))
    expect(within(form).queryByTestId('turn-stats')).toBeNull()
  })

  it('shows the server error inline and keeps the draft', async () => {
    // Given: a reply the gateway refuses
    vi.spyOn(api, 'kasReplyToStep').mockRejectedValue(
      new ApiError(409, 'This step is not waiting for a reply.', JSON.stringify({ code: 'kas_workflow_error' })),
    )
    renderChat(<KasStepChat workflowId="wf-1" nodeId="review" path={null} stepRunning={false} canReply chatTitle={null} agent="reviewer" />)
    const box = (await screen.findByLabelText('Reply to this step')) as HTMLTextAreaElement
    // When: the person sends it
    fireEvent.change(box, { target: { value: 'hello' } })
    fireEvent.click(within(screen.getByTestId('kas-step-reply')).getByRole('button', { name: 'Send' }))
    // Then: the refusal shows under the box and the draft stays
    expect(await screen.findByTestId('kas-step-reply-error')).toHaveTextContent('This step is not waiting for a reply.')
    expect(box.value).toBe('hello')
  })
})

describe('KasRunDetail: each failure under the notice, titled', () => {
  it('a refused control in the header says a workflow request failed, then why', async () => {
    // Given: a running run's view whose Pause comes back refused
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript())
    vi.spyOn(api, 'kasRunControl').mockRejectedValue(new Error('The run is not running.'))
    renderDetail()
    // When: the person presses Pause
    fireEvent.click(screen.getByRole('button', { name: /^pause$/i }))
    // Then: the notice under the header carries the title and the refusal
    const notice = await screen.findByTestId('kas-control-error')
    expect(notice).toHaveTextContent('Workflow request failed')
    expect(notice).toHaveTextContent('The run is not running.')
  })

  it("a rejected plan change shows Kiro Agent's reason under the error notice, titled Plan update rejected", () => {
    // Given: a run whose latest plan change Kiro Agent rejected
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript())
    // When: its view draws
    renderDetail(kasRow({ lastPlanUpdate: { outcome: 'rejected', reason: 'too risky', at: 'x' } }))
    // Then: the plan line is a notice whose title is the rejection and whose message is the reason
    const notice = within(screen.getByTestId('kas-detail-plan-update')).getByRole('status')
    expect(within(notice).getByText('Plan update rejected')).toBeInTheDocument()
    expect(within(notice).getByText('too risky')).toBeInTheDocument()
  })

  it("a failed read of a step's chat is titled as a transcript that could not load, with the reason as it came", async () => {
    // Given: a step whose transcript read fails for a reason other than "not started"
    vi.spyOn(api, 'kasStepTranscript').mockRejectedValue(new ApiError(500, 'transcript store unavailable', '{}'))
    // When: its chat draws
    renderWithProviders(<KasStepChat workflowId="wf-1" nodeId="review" stepRunning={false} chatTitle={null} agent="reviewer" />)
    // Then: the notice's title names the failed read and its message is the reason alone
    const title = await screen.findByText("Couldn't load this step's transcript.")
    expect(screen.getByText('transcript store unavailable')).toBeInTheDocument()
    expect(title.closest('[role="alert"]')).not.toBeNull()
  })
})

describe("KasStepsTree: a step's failure reason", () => {
  it("a failed step's reason is a notice titled Failed", () => {
    // Given: a run whose Review step failed with a reason
    const row = kasRow({ nodes: mapKasNodes(kasRow().nodes, n => (n.id === 'review' ? { ...n, status: 'failed', reason: 'Tests still failing' } : n)) })
    // When: its steps tree draws
    renderWithProviders(<KasStepsTree nodes={row.nodes} selectedPath={null} onSelect={() => {}} row={row} />)
    // Then: the reason sits in a notice whose title says the step failed
    const notice = within(screen.getByTestId('kas-step-reason')).getByRole('status')
    expect(within(notice).getByText('Failed')).toBeInTheDocument()
    expect(within(notice).getByText('Tests still failing')).toBeInTheDocument()
    // In a narrow panel the reason wraps: its title keeps its width.
    expect(notice.className).toContain('[&>strong]:shrink-0')
  })

  it("a step retrying after an error shows Kiro Agent's reason in a notice titled Retrying after an error.", () => {
    // Given: a run whose Review step waits to retry after an error
    const row = kasRow({ nodes: mapKasNodes(kasRow().nodes, n => (n.id === 'review' ? { ...n, retryWait: { reason: 'rate limited', since: 't' } } : n)) })
    // When: its steps tree draws
    renderWithProviders(<KasStepsTree nodes={row.nodes} selectedPath={null} onSelect={() => {}} row={row} />)
    // Then: the reason sits in a notice whose title says the step retries after an error
    const notice = within(screen.getByTestId('kas-step-retry-wait')).getByRole('status')
    expect(within(notice).getByText('Retrying after an error.')).toBeInTheDocument()
    expect(within(notice).getByText('rate limited')).toBeInTheDocument()
  })

  it("a reason on a step that did not fail stays a plain line", () => {
    // Given: a run whose completed Plan step carries a reason
    const row = kasRow({ nodes: mapKasNodes(kasRow().nodes, n => (n.id === 'plan' ? { ...n, status: 'completed', reason: 'Nothing to change' } : n)) })
    // When: its steps tree draws
    renderWithProviders(<KasStepsTree nodes={row.nodes} selectedPath={null} onSelect={() => {}} row={row} />)
    // Then: the reason is drawn as text, not as a notice
    const reason = screen.getByTestId('kas-step-reason')
    expect(reason).toHaveTextContent('Nothing to change')
    expect(within(reason).queryByRole('status')).toBeNull()
  })
})
