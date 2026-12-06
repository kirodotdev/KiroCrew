/**
 * OpsMissionControlPage — a failed board or ledger read must not read as an empty one.
 *
 * `/state` and `/ledger` back the Board and the Knowledge ledger cards. When either
 * rejects with no earlier answer, the card shows the read's error in an ErrorNotice, as
 * the sibling cards (closed incidents, handover, signals) do. Its empty copy ("No
 * incidents claimed" / "Nothing is firing", "Empty. Each investigation...") would tell
 * an operator a broken backend is a quiet shift.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen, waitFor } from '@testing-library/react'
import { defaultScheduler, notifyManager } from '@tanstack/react-query'

import { renderWithProviders } from '../../test/helpers'
import { i18nT } from '../../i18n/t'
import OpsMissionControlPage from './OpsMissionControlPage'
import {
  opsApi,
  SIGNALS_QUERY_KEY,
  type BoardState,
  type Incident,
  type LedgerEntry,
  type SignalsResult,
} from './api'

vi.mock('./api', async (importOriginal) => {
  const mod = await importOriginal<typeof import('./api')>()
  return {
    ...mod,
    opsApi: {
      ...mod.opsApi,
      state: vi.fn(),
      ledger: vi.fn(),
      signals: vi.fn(),
      incidents: vi.fn(),
    },
  }
})

const EMPTY_BOARD = 'apps.opsMissionControl.opsMissionControlPage.no_incidents_claimed'
const NOTHING_FIRING = 'apps.opsMissionControl.opsMissionControlPage.nothing_is_firing'
// The catalog value wraps across lines; the DOM matcher collapses that whitespace.
const EMPTY_LEDGER = i18nT('apps.opsMissionControl.opsMissionControlPage.empty_each_investigation_that_finds_a_reusable_f')
  .replace(/\s+/g, ' ')
  .trim()
const STATE_KEY = ['ops-mission-control', 'state']
const LEDGER_KEY = ['ops-mission-control', 'ledger']

const OPEN_INCIDENT = {
  incident_id: 'omc-0001',
  signal: { title: 'Checkout latency above threshold', severity: 'critical', source: 'cloudwatch' },
  status: 'investigating',
  claimed_at: '2026-12-05T08:00:00Z',
  updated_at: '2026-12-05T08:00:00Z',
  ledger_matches: [],
} as unknown as Incident

const LEDGER_ENTRY = {
  entry_id: 'entry-aaaabbbb',
  pattern: 'Latency spike on a cold cache',
  fix: 'Warm the cache and re-check',
  confidence: 'high',
  trust: 'verified',
  use_count: 4,
  miss_count: 0,
} as unknown as LedgerEntry

function healthySignalsPoll(): SignalsResult {
  return {
    signals: [],
    firing: [],
    cleared: [],
    suppressed: [],
    unclaimed: [],
    errors: {},
    poll_health: { pagerduty: { ok: true, detail: '', at: '2026-12-05T08:00:00Z', signals: 0 } },
    all_sources_healthy: true,
  }
}

function boardState(): BoardState {
  return {
    incidents: [],
    counts: {},
    providers: [],
    rotation: { on_shift: false, who: '', until: '', unknown: false, roster: null },
    ledger: { total: 0, proven: 0, demoted: 0 },
    webhook_queue: 0,
  } as unknown as BoardState
}

describe('OpsMissionControlPage failed reads', () => {
  beforeEach(() => {
    vi.mocked(opsApi.incidents).mockResolvedValue({ incidents: [] })
    vi.mocked(opsApi.state).mockResolvedValue(boardState())
    vi.mocked(opsApi.ledger).mockResolvedValue({ entries: [] })
  })
  afterEach(() => {
    notifyManager.setScheduler(defaultScheduler)
    vi.restoreAllMocks()
  })

  it('shows the error, not the empty board, when /state fails', async () => {
    vi.mocked(opsApi.state).mockRejectedValue(new Error('state backend unavailable'))
    renderWithProviders(<OpsMissionControlPage />)
    await waitFor(() => expect(screen.getByText(/state backend unavailable/)).toBeInTheDocument())
    expect(screen.queryByText(i18nT(EMPTY_BOARD))).toBeNull()
  })

  it('does not say nothing is firing after a healthy Signals poll when /state fails', async () => {
    vi.mocked(opsApi.state).mockRejectedValue(new Error('state backend unavailable'))
    const { queryClient } = renderWithProviders(<OpsMissionControlPage />)
    queryClient.setQueryData(SIGNALS_QUERY_KEY, healthySignalsPoll())
    await waitFor(() => expect(screen.getByText(/state backend unavailable/)).toBeInTheDocument())
    expect(screen.queryByText(i18nT(NOTHING_FIRING))).toBeNull()
  })

  it('shows the error, not the empty ledger, when /ledger fails', async () => {
    vi.mocked(opsApi.ledger).mockRejectedValue(new Error('ledger backend unavailable'))
    renderWithProviders(<OpsMissionControlPage />)
    await waitFor(() => expect(screen.getByText(/ledger backend unavailable/)).toBeInTheDocument())
    expect(screen.queryByText(EMPTY_LEDGER)).toBeNull()
  })

  it('keeps the last good board and ledger when a later read fails', async () => {
    vi.mocked(opsApi.state).mockResolvedValue({ ...boardState(), incidents: [OPEN_INCIDENT] })
    vi.mocked(opsApi.ledger).mockResolvedValue({ entries: [LEDGER_ENTRY] })
    const { queryClient } = renderWithProviders(<OpsMissionControlPage />)
    expect((await screen.findAllByText(OPEN_INCIDENT.signal.title)).length).toBeGreaterThan(0)
    expect(await screen.findByText(LEDGER_ENTRY.pattern)).toBeInTheDocument()

    vi.mocked(opsApi.state).mockRejectedValue(new Error('state backend unavailable'))
    vi.mocked(opsApi.ledger).mockRejectedValue(new Error('ledger backend unavailable'))
    // Microtask notifications, so the re-render with the failed refetch lands inside act.
    notifyManager.setScheduler(queueMicrotask)
    await act(async () => {
      await queryClient.refetchQueries({ queryKey: STATE_KEY, exact: true })
      await queryClient.refetchQueries({ queryKey: LEDGER_KEY, exact: true })
    })

    expect(queryClient.getQueryState(STATE_KEY)?.status).toBe('error')
    expect(queryClient.getQueryState(LEDGER_KEY)?.status).toBe('error')
    expect(screen.getAllByText(OPEN_INCIDENT.signal.title).length).toBeGreaterThan(0)
    expect(screen.getByText(LEDGER_ENTRY.pattern)).toBeInTheDocument()
    expect(screen.queryByText(/state backend unavailable/)).toBeNull()
    expect(screen.queryByText(/ledger backend unavailable/)).toBeNull()
  })

  it('still shows the empty copy when both reads succeed with nothing', async () => {
    renderWithProviders(<OpsMissionControlPage />)
    expect(await screen.findByText(i18nT(EMPTY_BOARD))).toBeInTheDocument()
    expect(await screen.findByText(EMPTY_LEDGER)).toBeInTheDocument()
  })

  it('still says nothing is firing when /state answers empty after a healthy Signals poll', async () => {
    const { queryClient } = renderWithProviders(<OpsMissionControlPage />)
    queryClient.setQueryData(SIGNALS_QUERY_KEY, healthySignalsPoll())
    expect(await screen.findByText(i18nT(NOTHING_FIRING))).toBeInTheDocument()
  })
})
