/**
 * Poll & claim on the Board must not read as an all-clear when a source did not answer.
 *
 * `POST /dispatch` reports a failed source in `errors` and leaves `changed` false, so the
 * only thing the Board printed was "Polled 0 firing signals; nothing new to claim.", the
 * line a quiet estate gets. The README sends a first-time user to this button to prove a
 * freshly connected provider works.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'

import { renderWithProviders } from '../../test/helpers'
import OpsMissionControlPage from './OpsMissionControlPage'
import { opsApi, type BoardState, type ProviderInfo } from './api'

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
      incident: vi.fn(),
      dispatch: vi.fn(),
    },
  }
})

vi.mock('./SettingsPanel', () => ({ default: () => <div /> }))
vi.mock('./SignalsPanel', () => ({ default: () => <div /> }))
vi.mock('./HandoverPanel', () => ({ default: () => <div /> }))
vi.mock('./IncidentChat', () => ({ default: () => <div /> }))

const provider = (id: string, display_name: string): ProviderInfo =>
  ({
    id,
    display_name,
    roles: ['signal'],
    configured: true,
    config_fields: [],
    secret_fields: [],
    detail: '',
    config: {},
    secrets: {},
  }) as unknown as ProviderInfo

function boardState(): BoardState {
  return {
    incidents: [],
    counts: {},
    providers: [provider('cloudwatch', 'CloudWatch'), provider('pagerduty', 'PagerDuty')],
    rotation: { on_shift: true, who: '', until: '', unknown: false, roster: null },
    ledger: { total: 0, proven: 0, demoted: 0 },
    webhook_queue: 0,
  } as unknown as BoardState
}

function dispatchResult(over: Record<string, unknown>) {
  return {
    claimed: [],
    released: [],
    polled: 0,
    unclaimed_remaining: 0,
    errors: {},
    changed: false,
    skipped_reason: '',
    briefs: {},
    suppressed: 0,
    verifications: {},
    ...over,
  } as unknown as Awaited<ReturnType<typeof opsApi.dispatch>>
}

// One firing signal, so the summary takes its singular form.
const QUIET_POLLED = 1

async function pollAndClaim() {
  renderWithProviders(<OpsMissionControlPage />)
  await waitFor(() => expect(screen.getByRole('button', { name: 'Poll & claim' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: 'Poll & claim' }))
}

describe('Poll & claim names the sources that did not answer', () => {
  beforeEach(() => {
    // Each test sets its own dispatch answer; a reset keeps one from reaching the next.
    vi.mocked(opsApi.dispatch).mockReset()
    vi.mocked(opsApi.state).mockResolvedValue(boardState())
    vi.mocked(opsApi.ledger).mockResolvedValue({ entries: [] } as never)
    vi.mocked(opsApi.incidents).mockResolvedValue({ incidents: [], total: 0, truncated: false } as never)
  })
  afterEach(() => vi.clearAllMocks())

  it('names the one source that did not answer', async () => {
    vi.mocked(opsApi.dispatch).mockResolvedValue(
      dispatchResult({ errors: { cloudwatch: 'ExpiredToken: the security token is expired' } }),
    )
    await pollAndClaim()
    await waitFor(() =>
      expect(screen.getByText('CloudWatch did not answer this poll.')).toBeInTheDocument(),
    )
  })

  it('names every failed source, and still does so when the cycle reports a change', async () => {
    vi.mocked(opsApi.dispatch).mockResolvedValue(
      dispatchResult({
        changed: true,
        errors: {
          cloudwatch: 'backing off for another 120s after a prior failure',
          pagerduty: 'http 401',
        },
      }),
    )
    await pollAndClaim()
    await waitFor(() =>
      expect(screen.getByText('CloudWatch, PagerDuty did not answer this poll.')).toBeInTheDocument(),
    )
  })

  it('stays quiet when every source answered', async () => {
    vi.mocked(opsApi.dispatch).mockResolvedValue(dispatchResult({ polled: QUIET_POLLED }))
    await pollAndClaim()
    await waitFor(() =>
      expect(screen.getByText(`Polled ${QUIET_POLLED} firing signal; nothing new to claim.`)).toBeInTheDocument(),
    )
    expect(screen.queryByText(/did not answer this poll/)).toBeNull()
  })

  it('names a source the board does not list by its id', async () => {
    vi.mocked(opsApi.dispatch).mockResolvedValue(dispatchResult({ errors: { 'my-company': 'timed out' } }))
    await pollAndClaim()
    await waitFor(() => expect(screen.getByText('my-company did not answer this poll.')).toBeInTheDocument())
  })

  it('drops the notice when the next poll has every source answering', async () => {
    vi.mocked(opsApi.dispatch)
      .mockResolvedValueOnce(dispatchResult({ errors: { cloudwatch: 'http 503' } }))
      .mockResolvedValueOnce(dispatchResult({ polled: QUIET_POLLED }))
    await pollAndClaim()
    await waitFor(() => expect(screen.getByText('CloudWatch did not answer this poll.')).toBeInTheDocument())
    await waitFor(() => expect(screen.getByRole('button', { name: 'Poll & claim' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: 'Poll & claim' }))
    await waitFor(() =>
      expect(screen.getByText(`Polled ${QUIET_POLLED} firing signal; nothing new to claim.`)).toBeInTheDocument(),
    )
    expect(screen.queryByText(/did not answer this poll/)).toBeNull()
  })
})
