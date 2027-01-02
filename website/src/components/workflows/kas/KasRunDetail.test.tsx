import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { useState } from 'react'

import { api } from '../../../api/client'
import type { KasApproval, KasQuestion, KasRunNode, KasRunRow } from '../../../api/client'
import { ApiError } from '../../../api/apiError'
import { createTestStore, renderWithProviders } from '../../../test/helpers'
import { kasApproval, kasControls, kasIncludeRow, kasLoopRow, kasRow, kasTranscript, mapKasNodes } from '../../../test/kasFixtures'
import { KasRunDetail, KasStepsTree } from './KasRunDetail'
import { KasStepChat } from './KasStepChat'
import { useNoteComposerApprovals } from './kasComposerCopy'
import { clearKasDrafts } from './kasDrafts'
import { foldReplies } from './kasModel'
import { kasStepTranscriptPrefix } from './useKasWorkflows'

beforeEach(() => {
  vi.spyOn(api, 'kasRunControl').mockResolvedValue({ workflowId: 'wf-1', row: null })
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  clearKasDrafts()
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

  it('draws one glyph per status and the agent per step', () => {
    renderWithProviders(<KasStepsTree nodes={nodes} selectedPath={null} onSelect={() => {}} />)
    const glyph = (label: string) => screen.getByText(label).closest('[data-testid="kas-tree-step"]')!.querySelector('[data-glyph]')!.getAttribute('data-glyph')
    expect(glyph('Plan')).toBe('completed')
    expect(glyph('Review')).toBe('running')
    expect(glyph('Fix')).toBe('pending')
    expect(glyph('Gone')).toBe('skipped')
    expect(glyph('Bad')).toBe('failed')
    expect(glyph('Halt')).toBe('stopped')
    expect(screen.getAllByTestId('kas-step-meta').map(t => t.textContent)).toEqual(['planner', 'reviewer', 'fixer'])
    // The loop row shows its passes against the budget, not "Iteration n/m".
    expect(screen.getByTestId('kas-step-group')).toHaveTextContent('1/3')
    expect(within(screen.getByTestId('kas-step-group')).getByTestId('kas-loop-passes')).toBeInTheDocument()
  })

  it('a step row\'s meta shrinks on a narrow tree: the agent truncates and model · effort waits for 24rem', () => {
    // Given: a step that names its agent, model and effort
    const withModel = nodes.map(n => (n.id === 'plan' ? { ...n, model: 'claude-sonnet', effort: 'high' } : n))
    // When: the tree draws it
    renderWithProviders(<KasStepsTree nodes={withModel} selectedPath={null} onSelect={() => {}} />)
    // Then: the tree is the container the model column queries, and no meta column is fixed-width
    expect(screen.getByTestId('kas-steps-tree').className).toMatch(/@container\/kassteps/)
    const model = screen.getByTestId('kas-step-model')
    expect(model).toHaveTextContent('claude-sonnet · high')
    expect(model.className).toMatch(/\bhidden\b/)
    expect(model.className).toMatch(/@\[24rem\]\/kassteps:inline/)
    expect(screen.getAllByTestId('kas-step-meta')[0].className).not.toMatch(/\bshrink-0\b/)
    expect(screen.getAllByTestId('kas-step-agent')[0].className).toMatch(/\btruncate\b/)
  })

  it('a group collapses and expands', () => {
    renderWithProviders(<KasStepsTree nodes={nodes} selectedPath={null} onSelect={() => {}} />)
    const group = screen.getByTestId('kas-step-group')
    expect(group).toHaveAttribute('aria-expanded', 'true')
    fireEvent.click(group)
    expect(group).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText('Review')).toBeNull()
    fireEvent.click(group)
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
    expect(await screen.findByTestId('kas-step-breadcrumb')).toHaveTextContent('From Workflow launch › Review')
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
})

describe('KasStepChat', () => {
  it('renders the prompt, a per-reply chip that expands to its narration and tool rows, the reply and footer', async () => {
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ status: 'idle' }))
    renderWithProviders(<KasStepChat workflowId="wf-1" nodeId="review" stepRunning={false} chatTitle={null} agent="reviewer" />)
    expect(await screen.findByTestId('kas-step-user')).toHaveTextContent('Review the diff for bugs.')
    expect(screen.getByTestId('kas-step-breadcrumb')).toHaveTextContent('From this chat › reviewer')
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
    expect(screen.getByTestId('kas-step-footer')).toHaveTextContent('0.23 credits · 1m 5s · Done')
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
    expect(await screen.findByTestId('kas-step-footer')).toHaveTextContent('In progress')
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

describe('KasStepChat: how the step ended, and what ran it', () => {
  it.each([
    ['failed', 'Failed'],
    ['aborted', 'Stopped'],
    ['skipped', 'Skipped'],
    ['completed', 'Done'],
  ])('a %s step ends its last line with "%s"', async (status, word) => {
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ status: 'idle' }))
    renderDetail(kasRow({
      status: 'failed',
      activeSteps: [],
      controls: kasControls({ display: 'failed', primary: null, canStop: false }),
      nodes: [{ ...kasRow().nodes[0], id: 'review', path: 'review', label: 'Review', status, sessionId: 's-review' }],
    }), { selectedNodeId: 'review' })
    expect(await screen.findByTestId('kas-step-footer')).toHaveTextContent(new RegExp(`· ${word}$`))
  })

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

describe('KasRunDetail: a reply the person has begun', () => {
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

  it('stays, with its step, when an earlier step starts to wait', async () => {
    const send = vi.spyOn(api, 'kasReplyToStep').mockResolvedValue({ sent: true })
    const { rerender } = renderWithProviders(<Detail row={twoSteps('second')} />)
    fireEvent.change(await box(), { target: { value: 'use the small one' } })
    rerender(<Detail row={twoSteps('first')} />)
    expect((await box()).value).toBe('use the small one')
    fireEvent.click(screen.getByRole('button', { name: /send/i }))
    await waitFor(() => expect(send).toHaveBeenCalledTimes(1))
    expect(send.mock.calls[0].slice(0, 2)).toEqual(['wf-1', 'second'])
  })

  it('with no reply begun, the view follows the step that waits', async () => {
    const read = vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ status: 'idle' }))
    const { rerender } = renderWithProviders(<Detail row={twoSteps('second')} />)
    await box()
    rerender(<Detail row={twoSteps('first')} />)
    await waitFor(() => expect(read.mock.calls.some(call => call[1] === 'first')).toBe(true))
  })

  it("a step whose request waits says so in place of 'In progress' and a reply hint that is not true", async () => {
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ status: 'running' }))
    renderWithProviders(<Detail row={twoSteps('second', { status: 'running', waitingFor: 'approval' })} />)
    expect(await screen.findByTestId('kas-step-footer')).toHaveTextContent(/Needs approval$/)
    expect(screen.getByTestId('kas-step-reply-hint')).toHaveTextContent("Allow or deny this step's request first.")
  })

  it.each([
    ['a request', { approvals: [kasApproval({ nodeId: 'second' })] }, 'Needs approval', "Allow or deny this step's request first."],
    ['a question', { questions: [{ key: 'q', workflowId: twoSteps('second').workflowId, nodeId: 'second', questions: [] }] }, 'Needs you', "Answer this step's question first."],
  ])('%s on screen marks its running step before Kiro Agent does', async (_name, asks, word, hint) => {
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ status: 'running' }))
    renderWithProviders(<Detail row={twoSteps('second', { status: 'running' })} {...asks} />)
    expect(await screen.findByTestId('kas-step-footer')).toHaveTextContent(new RegExp(`${word}$`))
    expect(screen.getByTestId('kas-step-reply-hint')).toHaveTextContent(hint)
    expect(screen.getByTestId('kas-step-wait')).toHaveTextContent(word)
  })

  it('names the step it answers, also while text is typed: parallel steps can share an agent', async () => {
    renderWithProviders(<Detail row={twoSteps('second')} />)
    fireEvent.change(await box(), { target: { value: 'blue' } })
    expect(screen.getByTestId('kas-composer-step')).toHaveTextContent('Second')
    expect(screen.getByTestId('kas-step-breadcrumb')).toHaveTextContent(/Second$/)
    expect((await box()).placeholder).toBe('Reply to Second…')
  })

  it('comes back after the panel tab was left, and is gone once it was sent, also when the tab was left first', async () => {
    let sent!: () => void
    vi.spyOn(api, 'kasReplyToStep').mockReturnValue(new Promise(resolve => { sent = () => resolve({ sent: true }) }))
    // Given: a reply half typed, and the panel showing another tab
    const first = renderWithProviders(<Detail row={twoSteps('second')} />)
    fireEvent.change(await box(), { target: { value: 'use the small one' } })
    first.unmount()
    // When: the person comes back
    const second = renderWithProviders(<Detail row={twoSteps('second')} />)
    // Then: the text is there
    expect((await box()).value).toBe('use the small one')
    // When: they send it and leave before the answer
    fireEvent.click(screen.getByRole('button', { name: /send/i }))
    second.unmount()
    await act(async () => { sent() })
    // Then: it is not offered a second time
    renderWithProviders(<Detail row={twoSteps('second')} />)
    expect((await box()).value).toBe('')
  })

  it('edited while an earlier send of it is under way, it stays when that send goes through', async () => {
    let sent!: () => void
    vi.spyOn(api, 'kasReplyToStep').mockReturnValue(new Promise(resolve => { sent = () => resolve({ sent: true }) }))
    const open = (label: string) => fireEvent.click(within(screen.getByTestId('kas-steps-tree')).getByText(label))
    // Given: a reply on its way, and the person gone to another step and back
    renderWithProviders(<Detail row={twoSteps('second')} />)
    fireEvent.change(await box(), { target: { value: 'use the small one' } })
    fireEvent.click(screen.getByRole('button', { name: /send/i }))
    open('First')
    await waitFor(() => expect(screen.getByTestId('kas-composer-step')).toHaveTextContent('First'))
    open('Second')
    await waitFor(() => expect(screen.getByTestId('kas-composer-step')).toHaveTextContent('Second'))
    // When: they edit it, and then the first send is confirmed
    fireEvent.change(await box(), { target: { value: 'use the small one, in blue' } })
    await act(async () => { sent() })
    // Then: the edit is still there
    expect((await box()).value).toBe('use the small one, in blue')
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
    await waitFor(() => expect(screen.getByTestId('kas-composer-step')).toHaveTextContent('First'))
    // Then: the box did not take it
    expect(document.body).toHaveFocus()
    // When: the person types in the chat and a step they chose earlier opens again
    screen.getByLabelText('chat composer').focus()
    view.rerender(<Page row={twoSteps('first')} chosen="second" />)
    await waitFor(() => expect(screen.getByTestId('kas-composer-step')).toHaveTextContent('Second'))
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

  it('is present but disabled, with a one-line reason, until the step awaits a reply', async () => {
    renderWithProviders(<KasStepChat workflowId="wf-1" nodeId="review" path="loop/iter-1/review" stepRunning={false} chatTitle={null} agent="reviewer" />)
    const form = await screen.findByTestId('kas-step-reply')
    expect(form).toHaveAttribute('data-can-reply', 'false')
    expect(screen.getByLabelText('Reply to this step')).toBeDisabled()
    expect(screen.getByRole('button', { name: /send/i })).toBeDisabled()
    expect(screen.getByTestId('kas-step-reply-hint')).toBeInTheDocument()
  })

  it('sends the reply with the step path, clears on success, and refetches', async () => {
    const send = vi.spyOn(api, 'kasReplyToStep').mockResolvedValue({ sent: true })
    renderWithProviders(<KasStepChat workflowId="wf-1" nodeId="review" path="loop/iter-1/review" stepRunning={false} canReply chatTitle={null} agent="reviewer" />)
    const box = (await screen.findByLabelText('Reply to this step')) as HTMLTextAreaElement
    const button = screen.getByRole('button', { name: /send/i })
    expect(button).toBeDisabled()
    fireEvent.change(box, { target: { value: '  retry the failing test  ' } })
    expect(button).toBeEnabled()
    fireEvent.click(button)
    await waitFor(() => expect(send).toHaveBeenCalledWith('wf-1', 'review', 'retry the failing test', 'loop/iter-1/review'))
    await waitFor(() => expect(box.value).toBe(''))
  })

  it('pins the composer to the pane bottom; Send is its row\'s one button and Mark done has a row of its own', async () => {
    renderWithProviders(
      <KasStepChat
        workflowId="wf-1"
        nodeId="plan"
        path={null}
        stepRunning={false}
        canReply
        chatTitle={null}
        agent="planner"
        stepActions={<button type="button">Mark done</button>}
      />,
    )
    const form = await screen.findByTestId('kas-step-reply')
    expect(form.className).toMatch(/\bsticky\b/)
    expect(form.className).toMatch(/\bbottom-0\b/)
    const row = screen.getByTestId('kas-step-reply-actions')
    expect(Array.from(row.querySelectorAll('button')).map(b => b.textContent?.trim())).toEqual(['Send'])
    const decision = screen.getByTestId('kas-step-decision-row')
    expect(Array.from(decision.querySelectorAll('button')).map(b => b.textContent?.trim())).toEqual(['Mark done'])
  })

  it('on a narrow pane the composer\'s chips wrap and truncate while Send keeps its width', async () => {
    // Given: a step chat whose composer names a long agent and a model
    renderWithProviders(<KasStepChat workflowId="wf-1" nodeId="review" path={null} stepRunning={false} canReply chatTitle={null} agent="a-reviewer-agent-with-a-long-name" />)
    // When: the composer draws
    const chips = await screen.findByTestId('kas-composer-chips')
    // Then: the chips share one shrinking, wrapping column and Send sits outside it
    expect(chips.className).toMatch(/\bflex-wrap\b/)
    expect(chips.className).toMatch(/\bmin-w-0\b/)
    for (const chip of [screen.getByTestId('kas-composer-agent'), screen.getByTestId('kas-composer-model')]) {
      expect(chip.className).toMatch(/\btruncate\b/)
      expect(chip.className).not.toMatch(/\bshrink-0\b/)
    }
    const send = screen.getByRole('button', { name: /send/i })
    expect(chips.contains(send)).toBe(false)
    expect(send.parentElement?.className).toMatch(/\bshrink-0\b/)
  })

  it('Ctrl+Enter sends', async () => {
    const send = vi.spyOn(api, 'kasReplyToStep').mockResolvedValue({ sent: true })
    renderWithProviders(<KasStepChat workflowId="wf-1" nodeId="review" path={null} stepRunning={false} canReply chatTitle={null} agent="reviewer" />)
    const box = await screen.findByLabelText('Reply to this step')
    fireEvent.change(box, { target: { value: 'go on' } })
    fireEvent.keyDown(box, { key: 'Enter', ctrlKey: true })
    await waitFor(() => expect(send).toHaveBeenCalledWith('wf-1', 'review', 'go on', null))
  })

  it('shows the server error inline and keeps the draft', async () => {
    vi.spyOn(api, 'kasReplyToStep').mockRejectedValue(
      new ApiError(409, 'This step is not waiting for a reply.', JSON.stringify({ code: 'kas_workflow_error' })),
    )
    renderWithProviders(<KasStepChat workflowId="wf-1" nodeId="review" path={null} stepRunning={false} canReply chatTitle={null} agent="reviewer" />)
    const box = (await screen.findByLabelText('Reply to this step')) as HTMLTextAreaElement
    fireEvent.change(box, { target: { value: 'hello' } })
    fireEvent.click(screen.getByRole('button', { name: /send/i }))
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

  it('a refused reply is titled Could not send the reply., with the reason, and keeps the draft', async () => {
    // Given: a step chat whose reply is refused
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(kasTranscript({ status: 'idle' }))
    vi.spyOn(api, 'kasReplyToStep').mockRejectedValue(new Error('This step is not waiting for a reply.'))
    renderWithProviders(<KasStepChat workflowId="wf-1" nodeId="review" path={null} stepRunning={false} canReply chatTitle={null} agent="reviewer" />)
    const box = (await screen.findByLabelText('Reply to this step')) as HTMLTextAreaElement
    // When: the person sends a reply
    fireEvent.change(box, { target: { value: 'hello' } })
    fireEvent.click(screen.getByRole('button', { name: /send/i }))
    // Then: the notice carries the title and the refusal, and the draft stays
    const notice = await screen.findByTestId('kas-step-reply-error')
    expect(notice).toHaveTextContent('Could not send the reply.')
    expect(notice).toHaveTextContent('This step is not waiting for a reply.')
    expect(box.value).toBe('hello')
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
    // In a narrow panel the title keeps its width.
    expect(notice.className).toContain('[&>strong]:shrink-0')
    // The reason has a line of its own and wraps there.
    expect(within(notice).getByText('Tests still failing')).not.toHaveClass('truncate')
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
