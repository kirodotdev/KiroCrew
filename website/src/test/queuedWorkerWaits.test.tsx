/**
 * A crew member whose turn waits to start (`start_wait`, sent only by a gateway with
 * shared engines) keeps the server's `running` flag, but it is not working: its header,
 * its card on the Workers page and its conductor's row say what it waits for, and every
 * count keeps running apart from waiting. Without the field nothing changes.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import type { ReactNode } from 'react'
import { createTestStore } from './helpers'

const api = vi.hoisted(() => ({ crewWorkers: vi.fn(), crewBoard: vi.fn(), sessionSummary: vi.fn() }))
vi.mock('../api/client', () => ({ api }))
vi.mock('../hooks/usePanelTabs', () => ({ openPanelView: vi.fn() }))

import ConductorModeCrewPanel from '../pages/chat/command-center/ConductorModeCrewPanel'
import { CrewRootSummaryLine } from '../pages/chat-sidebar/CrewRootSummaryLine'
import { CrewWorkerBreadcrumb } from '../components/crew/CrewWorkerBreadcrumb'
import { crewWorkerGroupOfRow, liveCrewWorkers, mergeCrewWorkers } from '../lib/crewWorkers'
import { hasLiveSessionWork, hasRunningWork, inferLane, ownStartWait, turnRunning } from '../pages/chat/sessionLane'
import { crewLaneSets } from '../pages/chat-sidebar/board'
import type { ChatSlot, CrewWorker } from '../types'

const ROOT = { key: 'root-1', title: 'Main', agent: 'kirocrew-conductor', agent_kind: 'template', crew_mode_root: true, running: false }
const worker = (key: string, wait?: string, extra: Partial<ChatSlot> = {}) => ({
  key, title: key, agent: 'kirocrew-worker', messages: 1, running: true, crew_root: 'root-1', created_by: 'root-1',
  ...(wait ? { start_wait: wait } : {}), ...extra,
})
// The server's own answer: a turn that waits is in flight, so it reads `working`.
const listed = (key: string): CrewWorker => ({
  key, title: key, agent: 'kirocrew-worker', status: 'working', group: 'working', last_activity: '',
  ledger_item: '', created_by: 'root-1', dispatched_by: 'root-1',
})

function mount(ui: ReactNode, workers: ReturnType<typeof worker>[], items: Record<string, string> = {}) {
  const answer = { root: 'root-1', workers: workers.map(w => ({ ...listed(w.key), ledger_item: items[w.key] ?? '' })) }
  api.crewWorkers.mockResolvedValue(answer)
  const store = createTestStore({ dashboard: { slots: [ROOT, ...workers] } } as never)
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  qc.setQueryData(['crew-workers', 'root-1'], answer)
  return render(<QueryClientProvider client={qc}><Provider store={store}><MemoryRouter>{ui}</MemoryRouter></Provider></QueryClientProvider>)
}

const panel = <ConductorModeCrewPanel root="root-1" viewing="root-1" active />
const openList = () => fireEvent.click(screen.getByTestId('conductor-mode-view-list'))
const card = (key: string) => screen.getAllByTestId('conductor-mode-member').find(c => c.textContent?.includes(key)) as HTMLElement
const rootLine = <CrewRootSummaryLine root="root-1" lineCls="" fallback={<span data-testid="usual" />} />

beforeEach(() => {
  vi.resetAllMocks()
  localStorage.clear()
  api.crewBoard.mockResolvedValue({ conductor: null, conductor_alive: 'idle', items: [], take_over_available: false })
  api.sessionSummary.mockResolvedValue({ enabled: false, stale: false, intents: [], constraints: [], generated_at: null, user_turns: null, last_activity: null })
})
afterEach(() => { localStorage.clear() })

describe('the Workers page', () => {
  it("a queued worker's card says what it waits for, and the counts keep it out of running", () => {
    mount(panel, [worker('runs'), worker('queued', 'memory'), worker('capped', 'slot')])
    openList()
    expect(card('queued').querySelector('[data-testid="crew-status"]')).toHaveTextContent('Waiting')
    expect(card('queued')).toHaveTextContent('Waiting for free RAM')
    expect(card('capped')).toHaveTextContent('Waiting for other agents to finish')
    expect(card('runs').querySelector('[data-testid="crew-status"]')).toHaveTextContent('Working')
    expect(screen.getByTestId('conductor-mode-list')).toHaveTextContent('3 sessions · 1 running · 2 waiting')
    expect(screen.getByTestId('crew-pause-summary')).toHaveTextContent('1 running · 2 waiting')
  })

  it('a crew that only waits can still be paused', () => {
    mount(panel, [worker('queued', 'rate_limit')])
    openList()
    expect(screen.getByTestId('crew-pause-all')).toBeInTheDocument()
    expect(screen.getByTestId('crew-pause-summary')).toHaveTextContent(/^1 waiting$/)
  })

  it('an idle worker is not counted as waiting to start', () => {
    mount(panel, [worker('runs'), worker('idle', undefined, { running: false })])
    openList()
    expect(screen.getByTestId('conductor-mode-list').querySelector('h3')?.textContent).not.toContain('waiting')
  })

  it('without the field the page reads as before', () => {
    mount(panel, [worker('a'), worker('b')])
    openList()
    expect(screen.getByTestId('conductor-mode-list').querySelector('h3')?.textContent).toBe('Crew · 2 sessions · 2 running')
    expect(screen.getByTestId('crew-pause-summary').textContent).toBe('2 running')
    expect(card('a').querySelector('[data-testid="crew-status"]')?.textContent).toBe('Working')
  })
})

describe('the Status page', () => {
  const item = { schema: 1, item_id: 'it_1', title: 'Run it', acceptance: { kind: 'manual' }, state: 'open', verdict: null, decision: '', round: 1, fails: 0,
    status: '', summary: '', artifacts: {}, pr: null, last_report_at: null, created_at: '2026-12-01T10:00:00Z', closed_at: null, decided_at: null, orphaned: false,
    stale: false, acceptance_concrete: true, outstanding: false, terminal: false, events: [], alive: 'running' }
  const mountStatus = (wait?: string) => {
    api.crewBoard.mockResolvedValue({ conductor: { schema: 1, slot_key: 'root-1', goal: 'Ship.', round: 1, depth: 0, parent_item: null, created_at: '' }, conductor_alive: 'idle', items: [item], take_over_available: false })
    mount(panel, [worker('w', wait)], { w: 'it_1' })
  }

  it('a milestone whose worker waits to start says so, and the recap counts it apart', async () => {
    mountStatus('memory')
    const row = await screen.findByTestId('conductor-mode-milestone-start-wait')
    expect(row).toHaveTextContent('Waiting for free RAM')
    expect(screen.getByTestId('conductor-mode-recap').textContent).toBe('0 of 1 done; 1 waiting.')
    expect(screen.getByTestId('conductor-mode-run').dataset.state).toBe('working')
  })

  it('without the field it reads as before', async () => {
    mountStatus()
    expect(await screen.findByTestId('conductor-mode-milestone')).toHaveTextContent('In progress')
    expect(screen.getByTestId('conductor-mode-recap').textContent).toBe('0 of 1 done; 1 running.')
  })
})

describe("the worker's own header", () => {
  it('names the wait beside the title, and Working again once the turn starts', () => {
    const queued = worker('w', 'memory')
    const { unmount } = mount(<CrewWorkerBreadcrumb root="root-1" worker={queued} />, [queued])
    expect(screen.getByTestId('crew-status')).toHaveTextContent('Waiting for free RAM')
    unmount()
    mount(<CrewWorkerBreadcrumb root="root-1" worker={worker('w')} />, [worker('w')])
    expect(screen.getByTestId('crew-status').textContent).toBe('Working')
  })

  it("names a crewmate's worker's wait too, whose row carries no crew root", () => {
    const ofMate = { crew_root: undefined, mate_root: 'root-1' }
    const queued = worker('w', 'memory', ofMate)
    const { unmount } = mount(<CrewWorkerBreadcrumb root="root-1" worker={queued} mate />, [queued])
    expect(screen.getByTestId('crew-status')).toHaveTextContent('Waiting for free RAM')
    unmount()
    const started = worker('w', undefined, ofMate)
    mount(<CrewWorkerBreadcrumb root="root-1" worker={started} mate />, [started])
    expect(screen.getByTestId('crew-status').textContent).toBe('Working')
  })
})

describe("the conductor's row", () => {
  it('counts only started workers as running, with the waiting ones in the tooltip', () => {
    mount(rootLine, [worker('runs'), worker('queued', 'memory'), worker('q2', 'memory')])
    expect(screen.getByTestId('crew-root-attention').textContent).toBe('1 running')
    expect(screen.getByTestId('crew-root-attention').title).toContain('2 waiting')
  })

  it('says what the crew waits for when every worker waits', () => {
    mount(rootLine, [worker('q1', 'memory'), worker('q2', 'memory')])
    expect(screen.getByTestId('crew-root-start-wait')).toHaveTextContent('Waiting for free RAM')
    expect(screen.queryByText(/running/)).toBeNull()
  })

  it('without the field it reads as before', () => {
    mount(rootLine, [worker('a'), worker('b')])
    expect(screen.getByTestId('crew-root-attention').textContent).toBe('2 running')
    expect(screen.queryByTestId('crew-root-start-wait')).toBeNull()
  })
})

describe('the rule', () => {
  it.each(['slot', 'memory', 'rate_limit', 'engine'])('a turn that waits for %s has not started', kind => {
    expect(ownStartWait({ running: true, start_wait: kind })).toBe(kind)
    expect(turnRunning({ running: true, start_wait: kind })).toBe(false)
    expect(crewWorkerGroupOfRow({ running: true, start_wait: kind })).toBe('waiting')
  })

  it('a conductor whose dispatched starts wait (`seat`) works, and so does a kind this build does not know', () => {
    for (const start_wait of ['seat', 'a-later-kind']) {
      expect(turnRunning({ running: true, start_wait })).toBe(true)
      expect(crewWorkerGroupOfRow({ running: true, start_wait })).toBe('working')
    }
  })

  it('running sub-agents are work while the turn waits', () => {
    expect(hasRunningWork({ running: true, start_wait: 'slot', subagents_running: true })).toBe(true)
    expect(crewWorkerGroupOfRow({ running: true, start_wait: 'slot', subagents_running: true })).toBe('working')
  })

  it.each(['waiting', 'with_conductor', 'interrupted', 'done'] as const)('a worker listed as %s before its next turn queued carries the wait', group => {
    // "Pause all" counts the turns that start by it, before the list is read again.
    const [merged] = mergeCrewWorkers([{ ...listed('w'), status: 'idle', group }], liveCrewWorkers([worker('w', 'slot')], 'root-1'))
    expect(merged).toMatchObject({ group: 'waiting', start_wait: 'slot' })
  })

  it('an approval the person owes still comes first', () => {
    const row = worker('w', 'memory', { pending_approval: true })
    const [merged] = mergeCrewWorkers([{ ...listed('w'), status: 'needs_approval', group: 'approval' }], liveCrewWorkers([row], 'root-1'))
    expect(merged.group).toBe('approval')
  })

  it('the board keeps a waiting worker and its conductor in Working, as for a turn in admission', () => {
    const rows = [{ key: 'k', running: false }, { key: 'w', running: true, start_wait: 'memory', created_by: 'k' }]
    expect(hasLiveSessionWork(rows[1])).toBe(true)
    expect(inferLane(rows[1])).toBe('working')
    expect(crewLaneSets(rows, 0).busy.has('k')).toBe(true)
  })
})
