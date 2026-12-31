/**
 * Conductor mode Board: a member whose last turn got no reply (the List's Turn
 * interrupted group) reads so on its milestone row, in the sidebar's own words
 * for its session (then Resume, or the sign-in first; the words alone where the
 * composer offers no Resume), and a folded lead counts such members below it.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { createTestStore } from '../../../test/helpers'

const api = vi.hoisted(() => ({ crewWorkers: vi.fn(), crewBoard: vi.fn(), sessionSummary: vi.fn() }))
vi.mock('../../../api/client', () => ({ api }))
vi.mock('../../../hooks/usePanelTabs', () => ({ openPanelView: vi.fn() }))

import ConductorModeCrewPanel from './ConductorModeCrewPanel'
import type { WorkBoardItem } from '../../../api/crewBoard'

const ROOT = { key: 'root-1', title: 'Main', agent: 'kirocrew-conductor', agent_kind: 'template', crew_mode_root: true, running: false }

const member = (key: string, group: string, over: Record<string, unknown> = {}) => ({
  key, title: key, agent: 'kirocrew-worker', status: 'idle', group, last_activity: '', created_at: 0,
  ledger_item: '', created_by: 'root-1', dispatched_by: 'root-1', ...over,
})

const ITEM = (over: Partial<WorkBoardItem>): WorkBoardItem => ({
  schema: 1, item_id: 'it_w', title: 'Fix login redirect', acceptance: { kind: 'note' }, state: 'open', verdict: null,
  decision: '', round: 1, fails: 0, status: 'progress', summary: 'Dispatched.', artifacts: {}, pr: null,
  last_report_at: '2026-11-14T10:00:00Z', created_at: '2026-11-14T09:00:00Z', closed_at: null, decided_at: null,
  orphaned: false, stale: false, acceptance_concrete: true, outstanding: false, terminal: false, alive: 'idle', events: [],
  reason: null, awaits_person: false, ...over,
} as WorkBoardItem)

function mount(workers: unknown[], slots: unknown[] = []) {
  api.crewWorkers.mockResolvedValue({ root: 'root-1', workers })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const store = createTestStore({ dashboard: { slots: [ROOT, ...slots] } } as never)
  render(<QueryClientProvider client={qc}><Provider store={store}><ConductorModeCrewPanel root="root-1" viewing="root-1" active /></Provider></QueryClientProvider>)
}

const slot = (over: Record<string, unknown>) => ({ key: 'w-1', title: 'w-1', agent: 'kirocrew-worker', crew_root: 'root-1', created_by: 'root-1', running: false, interrupted: true, ...over })

describe('Conductor mode Board: a member whose turn got no reply', () => {
  beforeEach(() => {
    localStorage.clear()
    api.crewBoard.mockResolvedValue({ conductor: null, conductor_alive: 'idle', items: [ITEM({})], take_over_available: false })
    api.sessionSummary.mockResolvedValue({ enabled: false, stale: false, intents: [], constraints: [], generated_at: null, user_turns: null, last_activity: null })
  })
  afterEach(() => { vi.clearAllMocks(); localStorage.clear() })

  it.each([
    ['a local member cut off by a restart', {}, 'Message interrupted'],
    ['a local member whose turn ended in an error', { interrupted_by_error: true }, 'Message failed'],
    ['a turn that ended on a sign-in error: the sign-in first', { interrupted_by_sign_in: true }, 'Turn interrupted · Sign in, then Resume'],
    ['a remote-bound member, whose composer has no Resume: the marker alone', { executor: 'remote' }, 'Message interrupted'],
  ])('%s', async (_name, over, words) => {
    mount([member('w-1', 'interrupted', { ledger_item: 'it_w' })], [slot(over)])
    expect(await screen.findByTestId('conductor-mode-interrupted')).toHaveTextContent(new RegExp(`^${words}$`))
  })

  it('a member whose session row the store does not hold: the marker alone', async () => {
    mount([member('w-1', 'interrupted', { ledger_item: 'it_w' })])
    expect(await screen.findByTestId('conductor-mode-interrupted')).toHaveTextContent(/^Turn interrupted$/)
  })

  it('keeps the PR the milestone named beside the marker', async () => {
    api.crewBoard.mockResolvedValue({ conductor: null, conductor_alive: 'idle', items: [ITEM({ pr: 62 })], take_over_available: false })
    mount([member('w-1', 'interrupted', { ledger_item: 'it_w' })], [slot({})])
    const mark = await screen.findByTestId('conductor-mode-interrupted')
    expect(mark.parentElement).toHaveTextContent(/^Message interrupted· PR #62/)
    // The words wrap in a narrow panel; only the PR number keeps its width.
    expect(mark.className).toContain('[overflow-wrap:anywhere]')
    expect(mark.className).not.toContain('shrink-0')
  })

  it('an idle member whose turn got its reply keeps the waiting row', async () => {
    api.crewBoard.mockResolvedValue({ conductor: null, conductor_alive: 'idle', items: [ITEM({}), ITEM({ item_id: 'it_x', title: 'Add the retry test' })], take_over_available: false })
    mount([member('w-1', 'waiting', { ledger_item: 'it_w' }), member('w-2', 'interrupted', { ledger_item: 'it_x' })], [slot({ interrupted: false }), slot({ key: 'w-2' })])
    // The other member's mark shows the worker list has answered, on that member's own row.
    const mark = await screen.findByTestId('conductor-mode-interrupted')
    expect(mark.closest('[data-testid="conductor-mode-milestone"]')).toHaveTextContent('Add the retry test')
    expect(screen.getAllByTestId('conductor-mode-interrupted')).toHaveLength(1)
  })

  it('a folded lead counts the members below it whose turn got no reply', async () => {
    api.crewBoard.mockResolvedValue({ conductor: null, conductor_alive: 'idle', items: [], take_over_available: false })
    mount([member('lead', 'waiting'), member('w-1', 'interrupted', { dispatched_by: 'lead' }), member('w-2', 'waiting', { dispatched_by: 'lead' })])
    fireEvent.click(screen.getByTestId('conductor-mode-view-list'))
    fireEvent.click(await screen.findByTestId('conductor-mode-member-chevron'))
    const chip = await screen.findByTestId('conductor-mode-member-interrupted')
    expect(chip).toHaveTextContent('1')
    expect(chip).toHaveAttribute('title', 'Turn interrupted')
  })
})
