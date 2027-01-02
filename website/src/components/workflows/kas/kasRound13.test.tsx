import { afterEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api } from '../../../api/client'
import { SlotProvider } from '../../../providers/SlotContext'
import { setActiveSlot } from '../../../store/chatSlice'
import { createTestStore, renderWithProviders } from '../../../test/helpers'
import { kasRow, kasTranscript, mapKasNodes } from '../../../test/kasFixtures'
import type { ChatMessage } from '../../../types'
import { KasEventMarkerRow } from './KasTurnMarker'
import { parseKasEventMarker } from './kasChatParts'
import { KasStepChat } from './KasStepChat'
import { getKasSelection, resetKasSelections } from './kasSelection'
import { KasRowNeedsYou, kasSessionRowStatus } from './useKasSessionRowStatus'
import { KAS_ENGINE_KEY } from './useKasWorkflows'

afterEach(() => {
  vi.restoreAllMocks()
  resetKasSelections()
})

// ── 1. A step's note to its parent, in the step chat: #25470's outgoing card as
//       it is, with the agent and run in KAS's own meta line beside it. ──
describe('step chat — the note to the parent', () => {
  it('draws the outgoing session card and puts agent and run in the KAS meta line', async () => {
    vi.spyOn(api, 'kasStepTranscript').mockResolvedValue(
      kasTranscript({
        status: 'idle',
        agent: 'wf-coder',
        entries: [
          {
            kind: 'tool', id: 'p', ts: null, toolCallId: 'p', name: 'send_message', title: null, toolKind: null,
            status: 'completed', input: '{"message":"Pick a colour","severity":"warning"}', output: null,
          },
        ],
      }),
    )
    renderWithProviders(
      <KasStepChat workflowId="wf-1" nodeId="ask" stepRunning={false} chatTitle="Planner" agent="wf-coder" stepLabel="Ask" runName="capture" />,
    )
    const parent = await screen.findByTestId('kas-step-parent')
    const card = within(parent).getByTestId('session-message-card')
    expect(card).toHaveAttribute('data-direction', 'outgoing')
    expect(within(card).getByTestId('session-card-recipient')).toHaveTextContent('@Planner')
    expect(within(card).getByTestId('session-card-body')).toHaveTextContent('Pick a colour')
    expect(within(parent).getByTestId('kas-step-parent-meta')).toHaveTextContent('wf-coder · capture')
  })
})

// ── 2. A step note in the parent chat: one line that names the step, its
//       agent and the note's first line, with the step's status, and opens it. ──
const note = (over: Record<string, unknown> = {}) =>
  ({
    role: 'notice',
    content: '',
    cls: '',
    meta: { kas_event: { type: 'note', name: 'triage', severity: 'warning', message: 'need input', step: 'Review', agent: 'rev', workflowId: 'wf-9', nodeId: 'review', ...over } },
  }) as unknown as ChatMessage

const kasOn = () => vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas', kas_workflows: true, kas_backend: true })

describe('parent chat: a step error note', () => {
  it("is the error notice, titled with the step's failure, the note as its message", () => {
    // Given: an error note from the Review step of triage
    const marker = parseKasEventMarker(note({ severity: 'error', message: 'tests crashed' }))
    if (!marker) throw new Error('no marker')
    // When: its row draws
    renderWithProviders(<KasEventMarkerRow marker={marker} />)
    // Then: the row is an alert whose title says a step of triage failed and whose message names the step, its agent and the note
    const alert = within(screen.getByTestId('kas-event-marker')).getByRole('alert')
    expect(within(alert).getByText('A step in workflow triage failed')).toBeInTheDocument()
    expect(within(alert).getByText('Review (rev) in workflow triage: tests crashed')).toBeInTheDocument()
  })
})

describe('parent chat — a step note row', () => {
  it('keeps the run and step ids, so the row can open that step', () => {
    expect(parseKasEventMarker(note())).toMatchObject({ type: 'note', workflowId: 'wf-9', nodeId: 'review' })
  })

  it('is one line with no avatar: the step, its agent, the first line of the note, and it opens the step', async () => {
    // Given: a waiting step's two-line note, in chat-1
    kasOn()
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [], approvals: [], questions: [], revision: 1 })
    vi.spyOn(api, 'kasChatRuns').mockResolvedValue({ runs: [] })
    const marker = parseKasEventMarker(note({ message: '**Pick** red or blue?\nThe file stays empty until you answer.' }))
    if (!marker) throw new Error('no marker')
    const store = createTestStore()
    store.dispatch(setActiveSlot('chat-1'))
    renderWithProviders(<KasEventMarkerRow marker={marker} />, { store })
    // When: the row draws, and the person clicks it
    const row = await screen.findByRole('button')
    expect(row).toHaveAttribute('data-testid', 'kas-event-marker')
    // Then: one row naming the step and agent with the note's first line only, the pill, no avatar or card
    expect(within(row).queryByTestId('session-seed-sender-avatar')).toBeNull()
    expect(within(row).queryByTestId('session-message-card')).toBeNull()
    expect(within(row).getByTestId('kas-note-step')).toHaveTextContent('Review')
    expect(within(row).getByTestId('kas-note-meta')).toHaveTextContent('rev')
    expect(within(row).getByTestId('kas-note-body')).toHaveTextContent('Pick red or blue?')
    expect(within(row).getByTestId('kas-note-body')).not.toHaveTextContent('stays empty')
    expect(within(row).getByTestId('kas-note-body').className).toMatch(/\btruncate\b/)
    expect(within(row).getByTestId('kas-note-needs-you')).toBeInTheDocument()
    expect(row).toHaveAttribute('title', '**Pick** red or blue?\nThe file stays empty until you answer.')
    fireEvent.click(row)
    expect(getKasSelection('chat-1')).toEqual({ workflowId: 'wf-9', nodeId: 'review' })
    expect(store.getState().chat.activityTab).toBe('workflows')
    expect(store.getState().chat.activityOpen).toBe(true)
  })

  it.each([
    ["in a pane, whose side panel shows the main chat's workflows", { engine: 'kas' as const, backend: 'kas' }, true],
    ['with Kiro Workflows off, when the tab shows no run', { engine: 'crew' as const, backend: 'kas', kas_backend: true }, false],
  ])('is plain text %s', async (_where, engine, pane) => {
    // Given: a note with its run and step ids
    vi.spyOn(api, 'workflowEngine').mockResolvedValue(engine)
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [], approvals: [], questions: [], revision: 1 })
    vi.spyOn(api, 'kasChatRuns').mockResolvedValue({ runs: [] })
    const marker = parseKasEventMarker(note())
    if (!marker) throw new Error('no marker')
    const row = <KasEventMarkerRow marker={marker} />
    // When: it draws and the engine probe has answered
    const { queryClient, store } = renderWithProviders(pane ? <SlotProvider slotId="chat-1">{row}</SlotProvider> : row)
    await waitFor(() => expect(queryClient.getQueryData(KAS_ENGINE_KEY)).toEqual(engine))
    // Then: it still says which step wrote what, and a click opens nothing
    expect(screen.queryByRole('button')).toBeNull()
    expect(screen.getByTestId('kas-note-step')).toHaveTextContent('Review')
    fireEvent.click(screen.getByTestId('kas-event-marker'))
    expect(store.getState().chat.activityTab).not.toBe('workflows')
  })

  it("shows a green check once the step completed, from the run's live state", async () => {
    // Given: an info note from a step the live state lists as completed
    kasOn()
    vi.spyOn(api, 'kasChatRuns').mockResolvedValue({ runs: [] })
    const done = kasRow({ workflowId: 'wf-9', slotKey: 'chat-1' })
    vi.spyOn(api, 'kasState').mockResolvedValue({
      runs: [{ ...done, nodes: mapKasNodes(done.nodes, n => ({ ...n, status: 'completed' })) }],
      approvals: [],
      questions: [],
      revision: 1,
    })
    const marker = parseKasEventMarker(note({ severity: 'info', message: 'Found one issue' }))
    if (!marker) throw new Error('no marker')
    // When: its row draws in chat-1
    renderWithProviders(
      <SlotProvider slotId="chat-1">
        <KasEventMarkerRow marker={marker} />
      </SlotProvider>,
    )
    // Then: the row's icon is the steps tree's completed glyph, the green check
    const row = screen.getByTestId('kas-event-marker')
    await waitFor(() => expect(row).toHaveAttribute('data-status', 'completed'))
    const glyph = row.querySelector('[data-glyph]')
    expect(glyph).toHaveAttribute('data-glyph', 'completed')
    expect(glyph?.getAttribute('class')).toMatch(/\btext-ok\b/)
  })

  it('drops the Needs you pill once the step the note waited on has completed', async () => {
    // Given: a waiting note whose step the live state now lists as completed
    kasOn()
    vi.spyOn(api, 'kasChatRuns').mockResolvedValue({ runs: [] })
    const done = kasRow({ workflowId: 'wf-9', slotKey: 'chat-1' })
    vi.spyOn(api, 'kasState').mockResolvedValue({
      runs: [{ ...done, nodes: mapKasNodes(done.nodes, n => ({ ...n, status: 'completed' })) }],
      approvals: [],
      questions: [],
      revision: 1,
    })
    const marker = parseKasEventMarker(note())
    if (!marker) throw new Error('no marker')
    // When: its row draws in chat-1 and the state read lands
    renderWithProviders(
      <SlotProvider slotId="chat-1">
        <KasEventMarkerRow marker={marker} />
      </SlotProvider>,
    )
    const row = screen.getByTestId('kas-event-marker')
    expect(within(row).getByTestId('kas-note-needs-you')).toBeInTheDocument()
    // Then: the row reads completed and no longer asks for the person
    await waitFor(() => expect(row).toHaveAttribute('data-status', 'completed'))
    expect(within(row).queryByTestId('kas-note-needs-you')).toBeNull()
  })

  it('an info note has no pill, and a note without ids names the step as plain text', () => {
    const marker = parseKasEventMarker(note({ severity: 'info', workflowId: undefined, nodeId: undefined }))
    if (!marker) throw new Error('no marker')
    renderWithProviders(<KasEventMarkerRow marker={marker} />)
    expect(screen.queryByTestId('kas-note-needs-you')).toBeNull()
    expect(screen.queryByRole('button')).toBeNull()
    expect(screen.getByTestId('kas-note-step')).toHaveTextContent('Review')
  })
})

// ── 3. The sidebar row's KAS status, out of SessionRow.tsx. ──
describe('sidebar row — the KAS status', () => {
  const crew = { count: 1, name: 'crew run', phase: 'running' }
  const kas = { count: 2, name: 'triage', phase: 'Review', attention: true, attentionCount: 1 }

  it('fills the workflow line from KAS runs and counts the runs parked on the person', () => {
    expect(kasSessionRowStatus(undefined, kas)).toEqual({ wf: { count: 2, name: 'triage', phase: 'Review' }, needsYou: 1 })
    expect(kasSessionRowStatus(undefined, { ...kas, attention: false, attentionCount: 0 }).needsYou).toBe(0)
    expect(kasSessionRowStatus(undefined, undefined)).toEqual({ wf: undefined, needsYou: 0 })
  })

  it('lets a Crew run outrank the KAS runs, needs-you included', () => {
    expect(kasSessionRowStatus(crew, kas)).toEqual({ wf: crew, needsYou: 0 })
  })

  it('names the waiting run, or how many wait, in the needs-you line', () => {
    const { unmount } = renderWithProviders(<KasRowNeedsYou count={1} name="triage" className="" iconPx={12} />)
    expect(screen.getByTestId('row-workflow-needs-you')).toHaveTextContent('triage needs you')
    unmount()
    renderWithProviders(<KasRowNeedsYou count={2} name="triage" className="" iconPx={12} />)
    expect(screen.getByTestId('row-workflow-needs-you')).toHaveTextContent('2 workflows need you')
  })
})
