/**
 * A person ask while its worker still works after the report (#47488).
 * The worker reported `blocked` / `needs_human`, the conductor recorded the ask,
 * and nothing answered it. The gateway's `crew_work` carries that ask whatever the
 * worker's turn does (person 1, person_workers ['w1']). Only a model turn on the
 * worker's live row drops it, as the Board's `awaits_person` decides.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from '../../test/helpers'
import dashboardReducer from '../../store/dashboardSlice'
import type { ChatSlot, CrewWorkFacts } from '../../types'
import type { WorkBoardItem } from '../../api/crewBoard'

const api = vi.hoisted(() => ({ crewWorkers: vi.fn(), crewBoard: vi.fn(), crewBoardAction: vi.fn(), resumeChatSlot: vi.fn(), sessionSummary: vi.fn(), sendMessage: vi.fn() }))
vi.mock('../../api/client', () => ({ api }))
vi.mock('../../hooks/usePanelTabs', () => ({ openPanelView: vi.fn() }))

import { CrewRootSummaryLine } from './CrewRootSummaryLine'
import ConductorModeCrewPanel from '../chat/command-center/ConductorModeCrewPanel'
import { crewNeedsYou } from '../../lib/crewWork'

const WORK = { open: 1, person: 1, person_workers: ['w1'], conductor_looping: false, items: [] } as unknown as CrewWorkFacts

const worker = (group: string, status: string) =>
  ({ key: 'w1', title: 'Deploy worker', agent: '', status, group, last_activity: '', ledger_item: 'it_q', created_by: 'root' })

/** The conductor's Sessions row line, after the worker list has answered. */
async function sessionsRow(workerSlot: Partial<ChatSlot>): Promise<HTMLElement> {
  const store = createTestStore({
    dashboard: {
      ...dashboardReducer(undefined, { type: '@@test/init' }),
      slots: [{ key: 'root', title: 'Conductor', crew_mode_root: true }, { key: 'w1', title: 'Deploy worker', crew_root: 'root', created_by: 'root', ...workerSlot }],
    },
  } as never)
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <MemoryRouter><QueryClientProvider client={qc}><Provider store={store}>
      <CrewRootSummaryLine root="root" work={WORK} lineCls="" fallback={<span data-testid="crew-fallback">usual line</span>} />
    </Provider></QueryClientProvider></MemoryRouter>,
  )
  await waitFor(() => expect(qc.getQueryState(['crew-workers', 'root'])?.status).toBe('success'))
  return screen.findByTestId('crew-root-summary')
}

const ASK = { what: 'Run the deploy', why: 'Only you can run it', options: [], written_at: '2026-12-01T10:00:20Z' }
const ITEM = {
  schema: 1, item_id: 'it_q', title: 'Deploy the stack', acceptance: { kind: 'human_approval' }, state: 'open', verdict: null,
  decision: '', round: 1, fails: 0, status: 'blocked', summary: 'Only the owner can run the deploy', artifacts: { plan: 'plan.md' }, pr: null,
  last_report_at: '2026-12-01T10:00:10Z', created_at: '2026-12-01T10:00:00Z', closed_at: null, decided_at: null,
  orphaned: false, stale: false, acceptance_concrete: true, outstanding: true, terminal: false, events: [],
  reason: 'needs_human', ask: ASK,
}
const BOARD = { conductor: { schema: 1, slot_key: 'root', goal: 'Ship the stack.', round: 1, depth: 0, parent_item: null, created_at: '' }, conductor_alive: 'idle', items: [] as WorkBoardItem[], take_over_available: false }

describe('a needs_human ask whose worker keeps working after the report', () => {
  beforeEach(() => {
    // Each mock by name, so the carried-answer ratchet sees the reset of every answer a test sets.
    api.crewWorkers.mockReset()
    api.crewBoard.mockReset()
    api.crewBoardAction.mockReset()
    api.resumeChatSlot.mockReset()
    api.sessionSummary.mockReset()
    api.sendMessage.mockReset()
    api.sessionSummary.mockResolvedValue({ enabled: false, stale: false, intents: [], constraints: [], generated_at: null, user_turns: null, last_activity: null })
  })

  it('crewNeedsYou drops the recorded ask for a worker in a model turn', () => {
    expect(crewNeedsYou([{ key: 'w1', group: 'working' }], [], 1, ['w1'], ['w1'])).toBe(0)
    expect(crewNeedsYou([{ key: 'w1', group: 'with_conductor' }], [], 1, ['w1'], [])).toBe(1)
  })

  it('Sessions row while the reporting turn still runs: "1 running", no needs you', async () => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [worker('working', 'working')] })
    const line = await sessionsRow({ running: true, turn: 3 })
    await waitFor(() => expect(line).toHaveTextContent('1 running'))
    expect(line).not.toHaveTextContent('needs you')
  })

  it('Sessions row once that turn ends, with no ledger change: "1 needs you"', async () => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [worker('with_conductor', 'idle')] })
    const line = await sessionsRow({ running: false })
    await waitFor(() => expect(line).toHaveTextContent('1 needs you'))
    expect(line).not.toHaveTextContent('running')
  })

  it('Board > Status while the reporting turn still runs (the gateway sends awaits_person false): nothing needs you', async () => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [worker('working', 'working')] })
    api.crewBoard.mockResolvedValue({ ...BOARD, items: [{ ...ITEM, alive: 'running', awaits_person: false } as unknown as WorkBoardItem] })
    const store = createTestStore({ dashboard: { slots: [] } } as never)
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<QueryClientProvider client={qc}><Provider store={store}><ConductorModeCrewPanel root="root" viewing="root" active onAct={vi.fn()} /></Provider></QueryClientProvider>)
    expect(await screen.findByTestId('conductor-mode-milestone')).toHaveAttribute('data-state', 'running')
    expect(screen.getByTestId('conductor-mode-needs-you')).toHaveTextContent('· 0')
    expect(screen.getByTestId('conductor-mode-needs-you-none')).toHaveTextContent('Nothing needs you right now.')
  })

  // docs/system-specs/modules/crew-mode.md: queued or background work "never hides
  // an unanswered needs_human report; only the worker's next model turn does". The
  // worker list says `working` for each of these; the live row has no model turn.
  // A bare row stands for a workflow, synthesis, an unknown activity probe and an
  // idle worker in its own loop: the tab sees no field for those.
  it.each([
    ['sub-agents', { running: false, subagents_running: true }],
    ['compaction', { running: false, compacting: true }],
    ['preparing', { running: false, preparing: true }],
    ['a workflow, synthesis, an unknown probe or its own loop', { running: false }],
    ['a send that reserved the turn before its task starts', { running: true }],
  ])('Sessions row agrees with the Board when only %s runs', async (_what, slot) => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [worker('working', 'working')] })
    const line = await sessionsRow(slot as Partial<ChatSlot>)
    await waitFor(() => expect(line).toHaveTextContent('1 needs you'))
  })

  // A dashboard send's turn task already wraps the admission wait, so the Board
  // reads a queued turn as the model turn (`_slot_turn_running`) and the row
  // names its turn; the gateway's `admission_queued` flag does not change that.
  it('Sessions row drops the ask while the model turn waits in admission, as the Board does', async () => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [worker('working', 'working')] })
    const line = await sessionsRow({ running: true, turn: 3, admission_queued: true } as Partial<ChatSlot>)
    await waitFor(() => expect(line).toHaveTextContent('1 running'))
    expect(line).not.toHaveTextContent('needs you')
  })
})
