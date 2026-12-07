/**
 * Conductor mode Board > Status: what is left beyond the milestones. The goal's
 * Plan steps with no milestone yet show as "Upcoming from plan", its Parked part
 * as "Saved for later" at the bottom, and Summary's open items as one count line
 * that opens the Summary tab, only while Summary is on and current.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { createTestStore } from '../../../test/helpers'

const api = vi.hoisted(() => ({ crewWorkers: vi.fn(), resumeChatSlot: vi.fn(), crewBoard: vi.fn(), crewBoardAction: vi.fn(), sessionSummary: vi.fn(), sendMessage: vi.fn() }))
vi.mock('../../../api/client', () => ({ api }))
const panelTabs = vi.hoisted(() => ({ openPanelView: vi.fn() }))
vi.mock('../../../hooks/usePanelTabs', () => panelTabs)

import ConductorModeCrewPanel from './ConductorModeCrewPanel'
import type { WorkBoardItem } from '../../../api/crewBoard'

const ITEM = (over: Partial<WorkBoardItem>): WorkBoardItem => ({
  schema: 1, item_id: 'it_0000000a', title: 'Write the exporter', acceptance: { kind: 'human_approval' }, state: 'open', verdict: null,
  decision: '', round: 1, fails: 0, status: 'working', summary: 'Writing it.', artifacts: {}, pr: null,
  last_report_at: '2026-10-30T00:05:00Z', created_at: '2026-10-30T00:00:00Z', closed_at: null, decided_at: null,
  orphaned: false, stale: false, acceptance_concrete: true, outstanding: true, terminal: false, alive: 'idle', events: [],
  ...over,
} as WorkBoardItem)

const GOAL = [
  'Outcome: the exporter writes one CSV per board.',
  'Done when: every board exports.',
  'Plan:',
  '- it_0000000a write the exporter',
  '- add the fixture boards',
  '- review the CSV columns with the owner',
  'Parked:',
  '- a JSON export',
  'Changed:',
  '- 10:00 first plan',
].join('\n')

const board = (goal: string, items: WorkBoardItem[] = [ITEM({})]) => ({
  conductor: { schema: 1, slot_key: 'root-1', goal, round: 1, depth: 0, parent_item: null, created_at: '' },
  conductor_alive: 'idle', items, take_over_available: false,
})

const SUMMARY_OFF = { enabled: false, stale: false, intents: [], constraints: [], generated_at: null, user_turns: null, last_activity: null }
const step = (what: string) => ({ what, why: '', expect: '' })
const intent = (state: string, steps: string[]) => ({
  title: 'Export', initial_intent: '', progress: [], next_steps: steps.map(step), ranges: [[1, 2]], status: 'active',
  verified: null, state, last_touched_turn: 2, origin_turn: null,
})
const summaryOn = (over: Record<string, unknown> = {}) => ({ ...SUMMARY_OFF, enabled: true, intents: [intent('needs-you', ['Review the columns']), intent('in-progress', ['Add a test', 'Write docs'])], ...over })

function renderPanel(viewing = 'root-1') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const store = createTestStore({ dashboard: { slots: [] } } as never)
  const view = render(<QueryClientProvider client={qc}><Provider store={store}><ConductorModeCrewPanel root="root-1" viewing={viewing} active onAct={vi.fn()} /></Provider></QueryClientProvider>)
  // Resolves once the summary read has landed, so a "no line" check is not vacuous.
  const summaryRead = () => waitFor(() => expect(qc.getQueryState(['session-summary', 'root-1'])?.status).toBe('success'))
  return { ...view, summaryRead }
}

describe('Conductor mode Board: what is left', () => {
  beforeEach(() => {
    api.crewWorkers.mockResolvedValue({ root: 'root-1', workers: [] })
    api.sessionSummary.mockResolvedValue(SUMMARY_OFF)
  })
  afterEach(() => vi.clearAllMocks())

  it('lists the Plan steps with no milestone yet, and counts them in the Recap', async () => {
    api.crewBoard.mockResolvedValue(board(GOAL))
    renderPanel()
    const upcoming = await screen.findByTestId('conductor-mode-upcoming')
    expect(upcoming).toHaveTextContent('Upcoming from plan · 2')
    expect(within(upcoming).getAllByTestId('conductor-mode-upcoming-step').map(r => r.textContent)).toEqual(['add the fixture boards', 'review the CSV columns with the owner'])
    expect(screen.getByTestId('conductor-mode-recap')).toHaveTextContent('next 2 planned')
  })

  it('shows Saved for later last, after the Recap, and not in the Recap', async () => {
    api.crewBoard.mockResolvedValue(board(GOAL))
    renderPanel()
    const saved = await screen.findByTestId('conductor-mode-saved-for-later')
    expect(saved).toHaveTextContent('Saved for later · 1')
    expect(saved).toHaveTextContent('Ask the main chat to add one.')
    expect(within(saved).getByTestId('conductor-mode-saved-entry')).toHaveTextContent('a JSON export')
    const status = screen.getByTestId('conductor-mode-status')
    expect(status.lastElementChild).toBe(saved)
    expect(screen.getByTestId('conductor-mode-recap')).not.toHaveTextContent('JSON')
    // Done when stops where Plan starts, so the parked text is not repeated there.
    expect(screen.getByTestId('conductor-mode-done-when')).not.toHaveTextContent('JSON')
  })

  it('a new goal with no milestone yet still counts its plan in the Recap', async () => {
    api.crewBoard.mockResolvedValue(board(GOAL, []))
    renderPanel()
    expect(await screen.findByTestId('conductor-mode-upcoming')).toHaveTextContent('Upcoming from plan · 3')
    expect(screen.getByTestId('conductor-mode-recap')).toHaveTextContent(/^The crew has not reported yet\. Next 3 planned\.$/)
  })

  it('a goal with no Plan or Parked entries draws neither section', async () => {
    api.crewBoard.mockResolvedValue(board('Outcome: x. Done when: y. Plan: it_0000000a write it. Parked: none.'))
    renderPanel()
    expect(await screen.findByTestId('conductor-mode-milestone')).toBeInTheDocument()
    expect(screen.queryByTestId('conductor-mode-upcoming')).toBeNull()
    expect(screen.queryByTestId('conductor-mode-saved-for-later')).toBeNull()
    expect(screen.getByTestId('conductor-mode-recap')).not.toHaveTextContent('planned')
  })

  it('Summary off: no open-items line', async () => {
    api.crewBoard.mockResolvedValue(board(GOAL))
    const { summaryRead } = renderPanel()
    await screen.findByTestId('conductor-mode-upcoming')
    await summaryRead()
    expect(screen.queryByTestId('conductor-mode-summary-open')).toBeNull()
  })

  it('Summary on: one line counting every open item, which opens the Summary tab', async () => {
    api.crewBoard.mockResolvedValue(board(GOAL))
    api.sessionSummary.mockResolvedValue(summaryOn())
    renderPanel()
    const line = await screen.findByTestId('conductor-mode-summary-open')
    expect(line).toHaveTextContent('3 open items in Summary')
    // No rows of Summary's items on the Board.
    expect(screen.queryByText('Review the columns')).toBeNull()
    fireEvent.click(within(line).getByTestId('conductor-mode-open-summary'))
    expect(panelTabs.openPanelView).toHaveBeenCalledWith('root-1', 'summary')
  })

  it('a stale summary, or one with nothing open, draws no line', async () => {
    api.crewBoard.mockResolvedValue(board(GOAL))
    api.sessionSummary.mockResolvedValue(summaryOn({ stale: true }))
    const first = renderPanel()
    await screen.findByTestId('conductor-mode-upcoming')
    await first.summaryRead()
    expect(screen.queryByTestId('conductor-mode-summary-open')).toBeNull()
    first.unmount()
    api.sessionSummary.mockResolvedValue(summaryOn({ intents: [intent('done', ['Nothing'])] }))
    const second = renderPanel()
    await screen.findByTestId('conductor-mode-upcoming')
    await second.summaryRead()
    expect(screen.queryByTestId('conductor-mode-summary-open')).toBeNull()
  })

  it('with a crew member on screen, no open-items line: its Summary tab is not the main chat\'s', async () => {
    api.crewBoard.mockResolvedValue(board(GOAL))
    api.sessionSummary.mockResolvedValue(summaryOn())
    const { summaryRead } = renderPanel('worker-1')
    await screen.findByTestId('conductor-mode-upcoming')
    await summaryRead()
    expect(screen.queryByTestId('conductor-mode-summary-open')).toBeNull()
  })
})
