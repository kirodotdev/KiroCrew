/**
 * The conductor chat's ask deck, pinned in its message box band: every ask the
 * Board's Needs your input lists (the conductor's current `ask` record on an item
 * that `awaits_person`) stays on screen above the message box until answered,
 * with what, why, the answers and the pick. It reads the board only while the
 * chat's own row counts an ask, folds to one line, and opens again for a newer ask.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { createTestStore } from '../../../test/helpers'
import { sseSlots } from '../../../store/dashboardSlice'

const api = vi.hoisted(() => ({ crewWorkers: vi.fn(), crewBoard: vi.fn(), crewBoardAction: vi.fn(), sendMessage: vi.fn() }))
vi.mock('../../../api/client', () => ({ api }))

import ConductorAskDeck, { CONDUCTOR_ASKS_FOLDED_KEY, deckFolded, foldMark, readFoldedAsks } from './ConductorAskDeck'
import { crewBoardQueryKey, type WorkBoardItem } from '../../../api/crewBoard'
import { crewWorkersQueryKey } from './CrewWorkerList'

const ASK = { what: 'Pick how our stacks reach prod', why: 'Only you can ask Sarthak', options: [{ label: 'A stage before the gate', outcome: 'Reaches prod when the CRs merge' }, { label: 'A second pipeline', outcome: 'One more pipeline to own' }], pick: 'A stage before the gate', pick_why: 'Smallest change', written_at: '2026-12-15T10:00:00Z' }

const ITEM = (over: Partial<WorkBoardItem>): WorkBoardItem => ({
  schema: 1, item_id: 'it_prod', title: 'Prod path', acceptance: { kind: 'human_approval' }, state: 'open', verdict: null,
  decision: '', round: 1, fails: 0, status: 'question', summary: 'Which way to prod?', artifacts: {}, pr: null,
  last_report_at: '2026-12-15T09:59:00Z', created_at: '2026-12-15T09:00:00Z', closed_at: null, decided_at: null,
  orphaned: false, stale: false, acceptance_concrete: true, outstanding: true, terminal: false, alive: 'idle',
  events: [{ id: 'ev-r1', ts: '2026-12-15T09:59:00Z', item_id: 'it_prod', kind: 'report', status: 'question', text: '' }],
  reason: 'needs_human', awaits_person: true, ask: ASK, ...over,
} as WorkBoardItem)

const BOARD = (items: WorkBoardItem[], asks?: Record<string, string[]>) => ({
  conductor: { schema: 1, slot_key: 'root-1', goal: 'Ship the backend.', round: 1, depth: 0, parent_item: null, created_at: '' },
  conductor_alive: 'idle', items, take_over_available: false, ...(asks ? { asks } : {}),
})

const ROOT = (person: number) => ({ key: 'root-1', title: 'Backend', crew_mode_root: true, crew_work: { open: 2, person, items: [] } })

function renderDeck(slots: unknown[], onAct = vi.fn()) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const store = createTestStore({ dashboard: { slots } } as never)
  const view = render(<QueryClientProvider client={qc}><Provider store={store}><ConductorAskDeck root="root-1" onAct={onAct} /></Provider></QueryClientProvider>)
  return { store, qc, view, onAct }
}

describe('ConductorAskDeck', () => {
  beforeEach(() => {
    localStorage.clear()
    api.crewWorkers.mockResolvedValue({ root: 'root-1', workers: [] })
  })
  afterEach(() => vi.clearAllMocks())

  it('reads nothing and draws nothing while the chat row counts no ask', async () => {
    api.crewBoard.mockResolvedValue(BOARD([ITEM({})]))
    renderDeck([ROOT(0)])
    await act(async () => { await Promise.resolve() })
    expect(api.crewBoard).not.toHaveBeenCalled()
    expect(screen.queryByTestId('conductor-ask-deck')).toBeNull()
  })

  it('pins each ask with what, why, the answers and the pick, and a button only drafts', async () => {
    api.crewBoard.mockResolvedValue(BOARD([ITEM({})]))
    const { onAct } = renderDeck([ROOT(1)])
    const deck = await screen.findByTestId('conductor-ask-deck')
    expect(deck).toHaveAccessibleName('Needs your input · 1')
    expect(within(deck).getByTestId('conductor-ask-deck-toggle')).toHaveAttribute('aria-expanded', 'true')
    const row = within(deck).getByTestId('conductor-mode-person-ask')
    expect(within(row).getByTestId('conductor-mode-person-ask-what')).toHaveTextContent('Pick how our stacks reach prod')
    expect(within(row).getByTestId('conductor-mode-person-ask-why')).toHaveTextContent('Why only you: Only you can ask Sarthak')
    const options = within(row).getAllByTestId('conductor-mode-person-ask-option')
    expect(options[0]).toHaveTextContent('A stage before the gateRecommendedReaches prod when the CRs merge')
    expect(options[1]).toHaveTextContent('A second pipelineOne more pipeline to own')
    expect(within(row).getByTestId('conductor-mode-person-ask-pick-why')).toHaveTextContent('Why recommended: Smallest change')
    fireEvent.click(options[1])
    expect(onAct).toHaveBeenLastCalledWith('About "Prod path" (it_prod): A second pipeline')
    fireEvent.click(within(row).getByTestId('conductor-mode-person-ask-reply'))
    expect(onAct).toHaveBeenLastCalledWith('About "Prod path" (it_prod): ')
    expect(api.sendMessage).not.toHaveBeenCalled()
  })

  it('lists only what the Board lists: no record or no awaits_person, no row', async () => {
    api.crewBoard.mockResolvedValue(BOARD([
      ITEM({ item_id: 'it_a', title: 'Asked', created_at: '2026-12-15T09:10:00Z', ask: { ...ASK, written_at: '2026-12-15T10:05:00Z' } }),
      ITEM({ item_id: 'it_b', title: 'Worker claim only', ask: undefined, awaits_person: false }),
      ITEM({ item_id: 'it_c', title: 'Answered', awaits_person: false }),
      ITEM({ item_id: 'it_d', title: 'Older task', created_at: '2026-12-15T09:05:00Z', ask: { ...ASK, written_at: '2026-12-15T10:30:00Z' } }),
    ]))
    renderDeck([ROOT(2)])
    const deck = await screen.findByTestId('conductor-ask-deck')
    // The Board's order (when each task was created), not when its ask was last
    // recorded, so a row keeps its place when the conductor asks again.
    expect(within(deck).getAllByTestId('conductor-mode-person-ask').map(r => r.getAttribute('data-item'))).toEqual(['it_d', 'it_a'])
    expect(deck).toHaveAccessibleName('Needs your input · 2')
  })

  it("orders by the instant each task was created, not the stamp's text", async () => {
    // 10:00+02:00 is 08:00Z, before 09:30Z, though it sorts after it as text.
    api.crewBoard.mockResolvedValue(BOARD([
      ITEM({ item_id: 'it_utc', title: 'UTC task', created_at: '2026-12-15T09:30:00+00:00' }),
      ITEM({ item_id: 'it_cest', title: 'Offset task', created_at: '2026-12-15T10:00:00+02:00' }),
    ]))
    renderDeck([ROOT(2)])
    const deck = await screen.findByTestId('conductor-ask-deck')
    expect(within(deck).getAllByTestId('conductor-mode-person-ask').map(r => r.getAttribute('data-item'))).toEqual(['it_cest', 'it_utc'])
  })

  it('leaves an item whose worker waits on a tool approval to that approval card', async () => {
    api.crewWorkers.mockResolvedValue({ root: 'root-1', workers: [{ key: 'w-1', title: 'Prod path', agent: 'kirocrew-worker', status: 'needs_approval', group: 'approval', ledger_item: 'it_prod', created_by: 'root-1' }] })
    api.crewBoard.mockResolvedValue(BOARD([ITEM({}), ITEM({ item_id: 'it_other', title: 'Other' })]))
    renderDeck([ROOT(2), {
      key: 'w-1', title: 'Prod path', crew_root: 'root-1', created_by: 'root-1', pending_approval: true,
      pending_approval_info: { origin: 'native', tool: 'fs_write', request_id: 'req-1', request_mid: 'mid-1' },
    }])
    await waitFor(() => expect(screen.getAllByTestId('conductor-mode-person-ask').map(r => r.getAttribute('data-item'))).toEqual(['it_other']))
  })

  it('folds to one line naming what waits, kept per browser, and opens again for a newer ask', async () => {
    api.crewBoard.mockResolvedValue(BOARD([ITEM({})]))
    const { qc, store } = renderDeck([ROOT(1)])
    const toggle = await screen.findByTestId('conductor-ask-deck-toggle')
    // The crew list read lands before the clicks, never after the last barrier.
    await waitFor(() => expect(qc.getQueryState(crewWorkersQueryKey('root-1'))?.status).toBe('success'))
    expect(toggle).toHaveTextContent('Hide the questions')
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(toggle).toHaveTextContent('Show the questions')
    expect(screen.getByTestId('conductor-ask-deck-titles')).toHaveTextContent('Prod path')
    expect(screen.getByTestId('conductor-ask-deck-list')).not.toBeVisible()
    // The mark is the ledger's own stamp of the newest ask, never the browser clock.
    expect(readFoldedAsks()).toEqual({ 'root-1': ASK.written_at })
    // A newer ask than the fold opens the deck by itself.
    api.crewBoard.mockResolvedValue(BOARD([ITEM({}), ITEM({ item_id: 'it_new', title: 'New ask', ask: { ...ASK, written_at: '2999-01-01T00:00:00Z' } })]))
    act(() => { store.dispatch(sseSlots([ROOT(2)] as never)) })
    // Only the board's read, so no other query lands after the last barrier.
    await act(async () => { await qc.invalidateQueries({ queryKey: crewBoardQueryKey('root-1') }) })
    await waitFor(() => expect(screen.getByTestId('conductor-ask-deck-toggle')).toHaveAttribute('aria-expanded', 'true'))
    expect(screen.getByTestId('conductor-ask-deck-list')).toBeVisible()
  })

  it('unfolding clears the stored fold', async () => {
    localStorage.setItem(CONDUCTOR_ASKS_FOLDED_KEY, JSON.stringify({ 'root-1': '2026-12-15T11:00:00Z', other: '2026-12-14T11:00:00Z' }))
    api.crewBoard.mockResolvedValue(BOARD([ITEM({})]))
    renderDeck([ROOT(1)])
    const toggle = await screen.findByTestId('conductor-ask-deck-toggle')
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(readFoldedAsks()).toEqual({ other: '2026-12-14T11:00:00Z' })
  })

  it('fades the bottom edge while more asks sit below the fold, and not once scrolled to the end', async () => {
    api.crewBoard.mockResolvedValue(BOARD([ITEM({})]))
    renderDeck([ROOT(1)])
    const list = await screen.findByTestId('conductor-ask-deck-list')
    Object.defineProperty(list, 'scrollHeight', { configurable: true, value: 600 })
    Object.defineProperty(list, 'clientHeight', { configurable: true, value: 200 })
    fireEvent.scroll(list)
    await waitFor(() => expect(list).toHaveAttribute('data-more-below', 'true'))
    list.scrollTop = 400
    fireEvent.scroll(list)
    await waitFor(() => expect(list).not.toHaveAttribute('data-more-below'))
  })

  it('goes once the chat row counts no ask, even with the last board still cached', async () => {
    api.crewBoard.mockResolvedValue(BOARD([ITEM({})]))
    const { store } = renderDeck([ROOT(1)])
    await screen.findByTestId('conductor-ask-deck')
    act(() => { store.dispatch(sseSlots([ROOT(0)] as never)) })
    expect(screen.queryByTestId('conductor-ask-deck')).toBeNull()
  })
})

describe('foldMark', () => {
  it("is the newest ask's ledger stamp, the browser clock only when none has one", () => {
    const at = (written_at: string) => ITEM({ ask: { ...ASK, written_at } })
    expect(foldMark([at('2026-12-15T10:00:00Z'), at('2026-12-15T11:00:00Z'), at('2026-12-15T09:00:00Z')])).toBe('2026-12-15T11:00:00Z')
    // By instant: 01:10-08:00 (09:10Z) is after 01:30-07:00 (08:30Z), the hour a
    // DST change repeats, though it sorts first as text.
    expect(foldMark([at('2026-11-01T01:30:00-07:00'), at('2026-11-01T01:10:00-08:00')])).toBe('2026-11-01T01:10:00-08:00')
    vi.useFakeTimers({ now: new Date('2026-12-20T08:00:00Z') })
    try {
      expect(foldMark([at('')])).toBe('2026-12-20T08:00:00.000Z')
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('deckFolded', () => {
  const at = (written_at: string) => ITEM({ ask: { ...ASK, written_at } })
  it('stays folded only while every ask is no newer than the fold', () => {
    expect(deckFolded(undefined, [at('2026-12-15T10:00:00Z')])).toBe(false)
    expect(deckFolded('2026-12-15T10:00:00Z', [at('2026-12-15T10:00:00Z')])).toBe(true)
    expect(deckFolded('2026-12-15T10:00:00Z', [at('2026-12-15T09:00:00Z'), at('2026-12-15T10:00:01Z')])).toBe(false)
    // A record with no stamp, or one that does not parse, counts as new.
    expect(deckFolded('2026-12-15T10:00:00Z', [at('')])).toBe(false)
    expect(deckFolded('2026-12-15T10:00:00Z', [at('soon')])).toBe(false)
    // A stored mark that does not parse folds nothing.
    expect(deckFolded('later', [at('2026-12-15T09:00:00Z')])).toBe(false)
  })
  it('compares instants, so an ask written after the fold in a repeated DST hour opens the deck', () => {
    // Folded at 01:30-07:00 (08:30Z); the ask at 01:10-08:00 (09:10Z) is newer.
    expect(deckFolded('2026-11-01T01:30:00-07:00', [at('2026-11-01T01:10:00-08:00')])).toBe(false)
    // The same instant in another offset is not newer.
    expect(deckFolded('2026-12-15T10:00:00+02:00', [at('2026-12-15T08:00:00Z')])).toBe(true)
  })
  it('reads an unusable stored value as no folds', () => {
    localStorage.setItem(CONDUCTOR_ASKS_FOLDED_KEY, '[1,2]')
    expect(readFoldedAsks()).toEqual({})
    localStorage.setItem(CONDUCTOR_ASKS_FOLDED_KEY, '{"a": 3, "": "x", "b": "2026-12-15T10:00:00Z"}')
    expect(readFoldedAsks()).toEqual({ b: '2026-12-15T10:00:00Z' })
    localStorage.setItem(CONDUCTOR_ASKS_FOLDED_KEY, 'not json')
    expect(readFoldedAsks()).toEqual({})
  })
})
