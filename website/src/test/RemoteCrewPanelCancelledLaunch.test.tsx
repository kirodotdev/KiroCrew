/**
 * A cloud launch cancelled after its instance exists.
 *
 * The gateway saves the job `cancelled` at once and then spends minutes deleting
 * the stack, holding the provision step `active` until AWS answers. The card must
 * say the launch was cancelled (never "Setting up"), keep re-reading the job
 * while that step is active, and stop once the removal has finished or failed,
 * so the reader learns whether the instance is still billing. The launch's row
 * in My Crews must stay through the same removal and end on how it went.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { RemoteCrewPanel } from '../pages/settings/RemoteCrewPanel'

vi.mock('../api/client', () => {
  class ApiError extends Error {
    status: number
    body: string
    constructor(status: number, message: string, body = '') {
      super(message)
      this.status = status
      this.body = body
    }
  }
  return {
    ApiError,
    isAuthExpiredError: () => false,
    api: {
      listInstances: vi.fn(),
      addInstance: vi.fn(),
      connectInstance: vi.fn(),
      disconnectInstance: vi.fn(),
      removeInstance: vi.fn(),
      instanceStatus: vi.fn(),
      updateInstance: vi.fn(),
      patchConfig: vi.fn(),
      cloudLaunches: vi.fn(),
      cloudPreflight: vi.fn(),
      cloudProvisioners: vi.fn(),
      cloudIamPolicy: vi.fn(),
      cloudIdentity: vi.fn(),
      cloudLaunch: vi.fn(),
      cloudLaunchStatus: vi.fn(),
      cloudLaunchCancel: vi.fn(),
      cloudLaunchSignin: vi.fn(),
      cloudLaunchSigninRestart: vi.fn(),
      cloudStop: vi.fn(),
      cloudStart: vi.fn(),
      cloudDestroy: vi.fn(),
    },
  }
})
import { api } from '../api/client'

const PREFLIGHT_OK = {
  reachable: true, account: '1234•••7890', arn: 'arn:aws:iam::x:user/dev',
  ec2_reachable: true, cloudformation_reachable: true, ssm_reachable: true,
  session_manager_plugin: true, note: '', detail: '',
}
const AWS_EC2_ROW = {
  id: 'aws_ec2',
  kind: 'aws_ec2',
  label: 'AWS EC2 in your own account',
  posix_only: true,
  steps: [
    { key: 'preflight', label: 'Check your AWS setup' },
    { key: 'provision', label: 'Create the instance' },
    { key: 'signin', label: 'Sign in to Kiro' },
    { key: 'connect', label: 'Connect' },
  ],
}

const TAG = 'kc-c4nce1'
// Verbatim from `launch_job.py`'s rollback.
const REMOVING = `Removing ${TAG}…`
const REMOVED = `Removed ${TAG} after cancellation.`
const UNCONFIRMED_ERROR =
  `Cancelled, and the delete of EC2 stack ${TAG} was requested but did NOT confirm `
  + '(it may be DELETE_FAILED). Check your crews — it may still be running and billing.'
const RUNS_ON_GATEWAY = /The removal runs on the gateway, not in this tab/

/** The job as the gateway saves it, with the provision step in `state`. */
const cancelledJob = (state: 'active' | 'done' | 'failed', detail: string, error = '') => ({
  id: 'j-cancelled', tag: TAG, instance_id: 'i-0abc123456789def0',
  profile: '', region: 'us-east-1', provider_id: 'aws_ec2', size_key: 'balanced',
  status: 'cancelled' as const,
  steps: [
    { key: 'preflight', label: 'Check your AWS setup', state: 'done' as const },
    { key: 'provision', label: 'Create the instance', state, detail },
    { key: 'signin', label: 'Sign in to Kiro', state: 'skipped' as const },
    { key: 'connect', label: 'Connect', state: 'pending' as const },
  ],
  signin: null, signin_detected: false, error, created_at: 0, updated_at: 0,
})

/** One status read set to `job`, and the launches list answering the same job. */
const serve = (job: unknown) => {
  vi.mocked(api.cloudLaunches).mockResolvedValue({ jobs: [job] } as never)
  vi.mocked(api.cloudLaunchStatus).mockResolvedValue(job as never)
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  sessionStorage.clear()
  vi.mocked(api.cloudProvisioners).mockResolvedValue({ provisioners: [AWS_EC2_ROW] } as never)
  vi.mocked(api.cloudPreflight).mockResolvedValue(PREFLIGHT_OK as never)
  vi.mocked(api.cloudIdentity).mockResolvedValue(
    { identity: null, suggested_target: null, discovery: 'read' } as never,
  )
  vi.mocked(api.listInstances).mockResolvedValue({ active: true, warm_set_cap: 5, instances: [] } as never)
})
afterEach(() => { vi.useRealTimers() })

const openSetup = async () => {
  fireEvent.click(await screen.findByRole('button', { name: 'Add Crew' }))
  fireEvent.click(await screen.findByRole('button', { name: /Set up a new Crew/ }))
}

describe('a launch cancelled after its instance exists — the progress card', () => {
  it('says Cancelled, keeps re-reading while the removal runs, and stops once it is removed', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    serve(cancelledJob('active', REMOVING))
    renderWithProviders(<RemoteCrewPanel />)
    await openSetup()
    const card = within(await screen.findByRole('dialog'))

    expect(await card.findByText(REMOVING)).toBeInTheDocument()
    expect(card.getByText('Cancelled')).toBeInTheDocument()
    expect(card.queryByText('Setting up')).toBeNull()
    // The removal runs on the gateway, so the footer says so, in the removal's words.
    expect(card.getByText(RUNS_ON_GATEWAY)).toBeInTheDocument()
    expect(card.queryByText(/keeps going/)).toBeNull()
    // The launch's estimate and timer do not describe the removal.
    expect(card.queryByTestId('provision-elapsed')).toBeNull()

    vi.mocked(api.cloudLaunchStatus).mockResolvedValue(cancelledJob('done', REMOVED) as never)
    await act(() => vi.advanceTimersByTimeAsync(3_100))
    expect(await card.findByText(REMOVED)).toBeInTheDocument()
    expect(card.getByText('Cancelled')).toBeInTheDocument()
    expect(card.queryByText('Setting up')).toBeNull()
    await waitFor(() => expect(card.queryByText(RUNS_ON_GATEWAY)).toBeNull())

    // Nothing is left to happen to the job: no further reads.
    const settled = vi.mocked(api.cloudLaunchStatus).mock.calls.length
    await act(() => vi.advanceTimersByTimeAsync(10_000))
    expect(api.cloudLaunchStatus).toHaveBeenCalledTimes(settled)
  })

  it('shows the error when the removal failed, under the Cancelled badge', async () => {
    serve(cancelledJob('failed', REMOVING, UNCONFIRMED_ERROR))
    renderWithProviders(<RemoteCrewPanel />)
    await openSetup()
    const card = within(await screen.findByRole('dialog'))

    expect(await card.findByText(/did NOT confirm/)).toBeInTheDocument()
    expect(card.getByText('Cancelled')).toBeInTheDocument()
    expect(card.queryByText('Setting up')).toBeNull()
    expect(card.queryByText(RUNS_ON_GATEWAY)).toBeNull()
  })
})

const NO_CREWS = 'No crews yet. Set one up, or add a machine you already have.'
// The clock the row tests start at; a removal "ends" here.
const T0 = Date.UTC(2026, 10, 30, 12, 0, 0)

/** The same launch while its instance is still being created. */
const provisioningJob = (extra: Record<string, unknown> = {}) => ({
  ...cancelledJob('active', 'Creating the instance…'),
  instance_id: undefined,
  status: 'running' as const,
  steps: [
    { key: 'preflight', label: 'Check your AWS setup', state: 'done' as const },
    { key: 'provision', label: 'Create the instance', state: 'active' as const, detail: 'Creating the instance…' },
    { key: 'signin', label: 'Sign in to Kiro', state: 'pending' as const },
    { key: 'connect', label: 'Connect', state: 'pending' as const },
  ],
  ...extra,
})

describe('a launch cancelled while it sets up — its row in My Crews', () => {
  it('stays through the removal: Cancelling at once, then Removing, then Removed, then closes', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.setSystemTime(T0)
    serve(provisioningJob())
    let answerRereads = () => {}
    vi.mocked(api.cloudLaunchCancel).mockImplementation(async () => {
      const accepted = provisioningJob({ cancel_requested: true })
      // The list's and the launch's re-reads after the cancel answer only when the
      // test says so; until then any other read still sees the job from before.
      let answerList = (_v: unknown) => {}
      let answerStatus = (_v: unknown) => {}
      vi.mocked(api.cloudLaunches).mockReturnValueOnce(new Promise(r => { answerList = r }) as never)
      vi.mocked(api.cloudLaunchStatus).mockReturnValueOnce(new Promise(r => { answerStatus = r }) as never)
      answerRereads = () => { serve(accepted); answerList({ jobs: [accepted] }); answerStatus(accepted) }
      return accepted as never
    })
    renderWithProviders(<RemoteCrewPanel />)

    const row = await screen.findByTestId('setting-up-row')
    fireEvent.click(within(row).getByTestId('setting-up-status'))
    fireEvent.click(within(row).getByRole('button', { name: /remove the crew/i }))
    const reads = vi.mocked(api.cloudLaunches).mock.calls.length
    fireEvent.click(within(row).getByRole('button', { name: /Yes, remove/i }))
    // Accepted, and the re-reads still out: the row already says so and offers no second removal.
    await waitFor(() => expect(vi.mocked(api.cloudLaunches).mock.calls.length).toBeGreaterThan(reads))
    expect(api.cloudLaunchCancel).toHaveBeenCalledTimes(1)
    await act(() => vi.advanceTimersByTimeAsync(50))
    expect(within(row).getByRole('button', { name: 'Cancelling…' })).toBeDisabled()
    // Both re-read, before any poll: the gateway's `cancel_requested` keeps it so until the launch acts.
    await act(async () => { answerRereads() })
    await act(() => vi.advanceTimersByTimeAsync(50))
    expect(within(row).getByRole('button', { name: 'Cancelling…' })).toBeDisabled()
    await act(() => vi.advanceTimersByTimeAsync(4_100))
    expect(within(row).getByRole('button', { name: 'Cancelling…' })).toBeDisabled()

    serve(cancelledJob('active', REMOVING))
    await act(() => vi.advanceTimersByTimeAsync(4_100))
    expect(await screen.findByText(REMOVING)).toBeInTheDocument()
    expect(within(screen.getByTestId('setting-up-row')).getByText('Cancelled')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /remove the crew/i })).toBeNull()
    expect(screen.queryByText(NO_CREWS)).toBeNull()

    // Removed at T0, about 12 s ago on this clock: the row closes at T0 + 2 minutes.
    serve({ ...cancelledJob('done', REMOVED), updated_at: T0 / 1000 })
    await act(() => vi.advanceTimersByTimeAsync(4_100))
    expect(await screen.findByText(REMOVED)).toBeInTheDocument()
    expect(screen.queryByText(NO_CREWS)).toBeNull()

    // It closes 2 minutes after its last write, and only then is the list empty.
    await act(() => vi.advanceTimersByTimeAsync(120_000))
    await waitFor(() => expect(screen.queryByTestId('setting-up-row')).toBeNull())
    expect(screen.getByText(NO_CREWS)).toBeInTheDocument()
  })

  it('names the failure when the removal did not confirm', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.setSystemTime(T0)
    serve({ ...cancelledJob('failed', REMOVING, UNCONFIRMED_ERROR), updated_at: T0 / 1000 })
    renderWithProviders(<RemoteCrewPanel />)

    expect(await screen.findByTestId('setting-up-removal')).toHaveTextContent(/did NOT confirm/)
    expect(screen.queryByText(REMOVING)).toBeNull()
    expect(screen.queryByText(NO_CREWS)).toBeNull()
  })
})
