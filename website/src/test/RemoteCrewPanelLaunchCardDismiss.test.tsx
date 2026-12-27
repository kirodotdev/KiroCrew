/**
 * A finished launch's card goes away.
 *
 * The card of the newest persisted launch used to stay on the setup tab for good, after every
 * reload, once the launch had finished ("Done — your new crew is ready"). Now a launch that
 * needs nothing more has a close button, closes by itself about 2 minutes after its last write,
 * and stays closed after a reload (the ids are kept in this browser). A failed launch has a
 * close button too but never closes by itself; closing one that left nothing deletes its
 * record. A running launch, and one still waiting on its sign-in, keep their card as before.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { renderWithProviders } from './helpers'
import { RemoteCrewPanel } from '../pages/settings/RemoteCrewPanel'
import { LAUNCH_CARD_SHOWN_MS, LAUNCH_CLOSED_BEFORE_KEY, LAUNCH_DISMISSED_KEY } from '../pages/settings/remoteCrewPanelModel'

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
      cloudLaunches: vi.fn(),
      cloudPreflight: vi.fn(),
      cloudProvisioners: vi.fn(),
      cloudIamPolicy: vi.fn(),
      cloudIdentity: vi.fn(),
      cloudLaunch: vi.fn(),
      cloudLaunchStatus: vi.fn(),
      cloudLaunchCancel: vi.fn(),
      cloudLaunchDelete: vi.fn(),
      cloudLaunchSignin: vi.fn(),
      cloudLaunchSigninRestart: vi.fn(),
    },
  }
})
import { api } from '../api/client'

const AWS_EC2_ROW = {
  id: 'aws_ec2', kind: 'aws_ec2', label: 'AWS EC2 in your own account', posix_only: true,
  steps: [
    { key: 'preflight', label: 'Check your AWS setup' },
    { key: 'provision', label: 'Create the instance' },
    { key: 'signin', label: 'Sign in to Kiro' },
    { key: 'connect', label: 'Connect' },
  ],
}

const STEPS_DONE = [
  { key: 'preflight', label: 'Check your AWS setup', state: 'done' as const },
  { key: 'provision', label: 'Create the sandbox', state: 'done' as const },
  { key: 'signin', label: 'Sign in to Kiro on the sandbox', state: 'done' as const, detail: 'Already signed in.' },
  { key: 'connect', label: 'Add it to your crews', state: 'done' as const, detail: 'Added to Your crews.' },
]

const nowS = () => Date.now() / 1000 // flake-ok: every time is relative to the same clock the panel reads; margins are 30 s and 120 s

function job(over: Record<string, unknown> = {}) {
  return {
    id: 'aaaaaaaaaaaa', provider_id: 'aws_ec2', profile: 'default', region: 'us-east-1',
    size_key: 'balanced', tag: 'kc-00fcd1', status: 'done', steps: STEPS_DONE,
    instance_id: 'kc1', signin: null, signin_detected: true, error: '',
    created_at: nowS() - 300, updated_at: nowS(),
    ...over,
  }
}

const useJob = (j: unknown) => {
  vi.mocked(api.cloudLaunches).mockResolvedValue({ jobs: [j] } as never)
  vi.mocked(api.cloudLaunchStatus).mockResolvedValue(j as never)
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  sessionStorage.clear()
  vi.mocked(api.cloudProvisioners).mockResolvedValue({ provisioners: [AWS_EC2_ROW] } as never)
  vi.mocked(api.cloudPreflight).mockResolvedValue({
    reachable: true, account: '1234•••7890', arn: 'arn:aws:iam::x:user/dev', ec2_reachable: true,
    cloudformation_reachable: true, ssm_reachable: true, session_manager_plugin: true, note: '', detail: '',
  } as never)
  vi.mocked(api.cloudIdentity).mockResolvedValue({ identity: null, suggested_target: null, discovery: 'read' } as never)
  vi.mocked(api.listInstances).mockResolvedValue({ active: true, warm_set_cap: 5, instances: [] } as never)
  vi.mocked(api.cloudLaunchDelete).mockResolvedValue({ deleted: '' })
})

const openSetup = async (u: ReturnType<typeof userEvent.setup>) => {
  await u.click(await screen.findByRole('button', { name: 'Add Crew' })); await u.click(await screen.findByRole('button', { name: /Set up a new Crew/ }))
}
const doneLine = /your new crew is ready/i

/** Run *body* with setTimeout faked from before the first render, so the card's own
 *  timer is a fake one; `pass` then moves it on by the card's whole shown window. */
async function withCardClock(body: (pass: () => Promise<void>) => Promise<void>) {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'], shouldAdvanceTime: true }) // flake-ok: restored by this helper's own finally below, on every path
  try {
    await body(async () => { await act(async () => { vi.advanceTimersByTime(LAUNCH_CARD_SHOWN_MS) }) })
  } finally {
    vi.useRealTimers()
  }
}

describe('a finished launch card', () => {
  it('has a close button that dismisses it, and a reload does not bring it back', async () => {
    useJob(job())
    const u = userEvent.setup()
    const first = renderWithProviders(<RemoteCrewPanel />)
    await openSetup(u)
    expect(await screen.findByText(doneLine)).toBeInTheDocument()
    // Visible words, so the reader does not take it for "delete the crew".
    await u.click(screen.getByRole('button', { name: 'Hide card' }))
    await waitFor(() => expect(screen.queryByText(doneLine)).toBeNull())
    expect(JSON.parse(localStorage.getItem(LAUNCH_DISMISSED_KEY) ?? '[]')).toEqual(['aaaaaaaaaaaa'])
    first.unmount()
    // the reload: a new panel over the same browser storage and the same job list
    const reads = vi.mocked(api.cloudLaunches).mock.calls.length
    renderWithProviders(<RemoteCrewPanel />)
    await openSetup(u)
    await waitFor(() => expect(vi.mocked(api.cloudLaunches).mock.calls.length).toBeGreaterThan(reads))
    expect(screen.queryByText(doneLine)).toBeNull()
    expect(screen.queryByTestId('launch-card-dismiss')).toBeNull()
  })

  it('goes away by itself about 2 minutes after its last write', async () => {
    useJob(job({ updated_at: nowS() - 121 }))
    const u = userEvent.setup()
    renderWithProviders(<RemoteCrewPanel />)
    await openSetup(u)
    await waitFor(() => expect(JSON.parse(localStorage.getItem(LAUNCH_DISMISSED_KEY) ?? '[]')).toEqual(['aaaaaaaaaaaa']))
    expect(screen.queryByText(doneLine)).toBeNull()
  })

  it('stays while its 2 minutes run, and goes when they end', async () => {
    useJob(job({ updated_at: nowS() - 30 }))
    await withCardClock(async pass => {
      const u = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
      renderWithProviders(<RemoteCrewPanel />)
      await openSetup(u)
      expect(await screen.findByText(doneLine)).toBeInTheDocument()
      expect(localStorage.getItem(LAUNCH_DISMISSED_KEY)).toBeNull()
      await pass()
      await waitFor(() => expect(screen.queryByText(doneLine)).toBeNull())
    })
  })
})

const FAILED = {
  status: 'failed', error: 'The machine did not start.', signin_detected: false, instance_id: '',
  steps: STEPS_DONE.map(s => (s.key === 'preflight' ? s : { ...s, state: (s.key === 'provision' ? 'failed' : 'pending') as 'failed' | 'pending', detail: '' })),
}

describe('a failed launch card', () => {
  it('can be closed but does not close by itself, and says nothing keeps running', async () => {
    useJob(job({ ...FAILED, updated_at: nowS() - 3600 }))
    await withCardClock(async pass => {
      const u = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
      renderWithProviders(<RemoteCrewPanel />)
      await openSetup(u)
      await screen.findByText('Kiro Crew Cloud (kc-00fcd1)')
      await pass()
      expect(screen.getByText('Kiro Crew Cloud (kc-00fcd1)')).toBeInTheDocument()
      expect(screen.getByTestId('launch-card-dismiss')).toBeInTheDocument()
      expect(screen.queryByText(/This runs on the gateway/)).toBeNull()
    })
  })

  it('closing one that left nothing deletes its record, and no older card takes its place', async () => {
    const newest = job({ ...FAILED, left_nothing: true })
    const older = job({ ...FAILED, id: 'bbbbbbbbbbbb', tag: 'kc-0older', left_nothing: false, created_at: nowS() - 900 })
    vi.mocked(api.cloudLaunches).mockResolvedValue({ jobs: [newest, older] } as never)
    vi.mocked(api.cloudLaunchStatus).mockImplementation(async (id: string) => (id === older.id ? older : newest) as never)
    vi.mocked(api.cloudLaunchDelete).mockImplementation(async () => {
      vi.mocked(api.cloudLaunches).mockResolvedValue({ jobs: [older] } as never)
      return { deleted: newest.id } as never
    })
    const u = userEvent.setup()
    const first = renderWithProviders(<RemoteCrewPanel />)
    await openSetup(u)
    await u.click(await screen.findByRole('button', { name: 'Hide card' }))
    await waitFor(() => expect(api.cloudLaunchDelete).toHaveBeenCalledWith('aaaaaaaaaaaa'))
    await waitFor(() => expect(vi.mocked(api.cloudLaunchStatus).mock.calls.some(c => c[0] === older.id)).toBe(true))
    expect(screen.queryByTestId('launch-card-dismiss')).toBeNull()
    expect(screen.queryByText('Kiro Crew Cloud (kc-0older)')).toBeNull()
    first.unmount()
    renderWithProviders(<RemoteCrewPanel />)
    await openSetup(u)
    await waitFor(() => expect(vi.mocked(api.cloudLaunchStatus).mock.calls.filter(c => c[0] === older.id).length).toBeGreaterThan(1))
    expect(screen.queryByText('Kiro Crew Cloud (kc-0older)')).toBeNull()
    expect(localStorage.getItem(LAUNCH_DISMISSED_KEY)).toBeNull()
  })

  it.each([
    [500, true],
    [404, false],
  ])('a delete answering %i says so only when it failed', async (status, shown) => {
    useJob(job({ ...FAILED, left_nothing: true }))
    const { ApiError } = await import('../api/client')
    vi.mocked(api.cloudLaunchDelete).mockRejectedValue(new ApiError(status, 'read-only store'))
    const u = userEvent.setup()
    renderWithProviders(<RemoteCrewPanel />)
    await openSetup(u)
    await u.click(await screen.findByRole('button', { name: 'Hide card' }))
    await waitFor(() => expect(api.cloudLaunchDelete).toHaveBeenCalled())
    await waitFor(() => expect(vi.mocked(api.cloudLaunches).mock.calls.length).toBeGreaterThan(1))
    const notice = screen.queryByText(/Could not remove this failed launch's record \(read-only store\)/)
    expect(!!notice).toBe(shown)
  })

  it.each([
    ['may have left a machine', { left_nothing: false }],
    ['an app launched, which still reads its record', { left_nothing: true, launched_by: 'host-check' }],
  ])('closing one that %s only hides it here', async (_why, extra) => {
    useJob(job({ ...FAILED, ...extra }))
    const u = userEvent.setup()
    renderWithProviders(<RemoteCrewPanel />)
    await openSetup(u)
    await u.click(await screen.findByRole('button', { name: 'Hide card' }))
    await waitFor(() => expect(screen.queryByTestId('launch-card-dismiss')).toBeNull())
    expect(api.cloudLaunchDelete).not.toHaveBeenCalled()
    expect(Number(localStorage.getItem(LAUNCH_CLOSED_BEFORE_KEY))).toBeGreaterThan(0)
  })

  it('shows the kept log behind Show log', async () => {
    useJob(job({ ...FAILED, failure_log: 'NOT_READY gateway not answering' }))
    const u = userEvent.setup()
    renderWithProviders(<RemoteCrewPanel />)
    await openSetup(u)
    expect(screen.queryByTestId('launch-failure-log')).toBeNull()
    await u.click(await screen.findByRole('button', { name: 'Show log' }))
    expect(screen.getByTestId('launch-failure-log')).toHaveTextContent('NOT_READY gateway not answering')
    await u.click(screen.getByRole('button', { name: 'Hide log' }))
    expect(screen.queryByTestId('launch-failure-log')).toBeNull()
  })
})

it.each([
  ['removed host', { removed_at: nowS() }],
  ['removed host with a code still on it', { removed_at: nowS(), signin: { url: 'https://x/?user_code=KEEP', code: 'KEEP' } }],
  ['host whose removal is not confirmed yet', { removal_requested_at: nowS() }],
  ['host asked to go while its sign-in retry waits on a code', { removal_requested_at: nowS(), status: 'awaiting_signin' as const, signin: { url: 'https://x/?user_code=KEEP', code: 'KEEP' } }],
])('an unsigned %s gets no launch card and no sign-in', async (_name, over) => {
  useJob(job({ launched_by: 'host-check', signin_detected: false, ...over }))
  const u = userEvent.setup()
  renderWithProviders(<RemoteCrewPanel />)
  await openSetup(u)
  await waitFor(() => expect(api.cloudLaunchStatus).toHaveBeenCalledWith('aaaaaaaaaaaa'))
  await act(async () => { await vi.mocked(api.cloudLaunchStatus).mock.results[0].value })
  await waitFor(() => expect(screen.queryByText('Kiro Crew Cloud (kc-00fcd1)')).toBeNull())
  expect(screen.queryByText(doneLine)).toBeNull()
  expect(screen.queryByRole('button', { name: /new code|start sign-in/i })).toBeNull()
})

it('a removal the list knows takes the card away although the polled copy is older', async () => {
  const before = job({ launched_by: 'host-check', signin_detected: false, updated_at: nowS() - 600 })
  vi.mocked(api.cloudLaunchStatus).mockResolvedValue(before as never)
  vi.mocked(api.cloudLaunches).mockResolvedValue({ jobs: [{ ...before, removal_requested_at: nowS(), updated_at: nowS() }] } as never)
  const u = userEvent.setup()
  renderWithProviders(<RemoteCrewPanel />)
  await openSetup(u)
  await waitFor(() => expect(api.cloudLaunchStatus).toHaveBeenCalledWith('aaaaaaaaaaaa'))
  await act(async () => { await vi.mocked(api.cloudLaunchStatus).mock.results[0].value })
  expect(screen.queryByText('Kiro Crew Cloud (kc-00fcd1)')).toBeNull()
  expect(screen.queryByRole('button', { name: /new code|start sign-in/i })).toBeNull()
})

describe('every other launch card is as before', () => {
  it.each([
    ['a launch still waiting on its sign-in', { signin_detected: false }],
  ])('%s has no close button and does not time out', async (_name, over) => {
    useJob(job({ ...over, updated_at: nowS() - 3600 }))
    await withCardClock(async pass => {
      const u = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
      renderWithProviders(<RemoteCrewPanel />)
      await openSetup(u)
      await screen.findByText('Kiro Crew Cloud (kc-00fcd1)')
      await pass()
      expect(screen.getByText('Kiro Crew Cloud (kc-00fcd1)')).toBeInTheDocument()
      expect(screen.queryByTestId('launch-card-dismiss')).toBeNull()
      expect(localStorage.getItem(LAUNCH_DISMISSED_KEY)).toBeNull()
    })
  })

  it('a running launch keeps its card and its Cancel, with no close button', async () => {
    const running = job({
      status: 'running', signin_detected: false, updated_at: nowS() - 3600,
      steps: STEPS_DONE.map(s => (s.key === 'connect' ? { ...s, state: 'pending' as const } : s.key === 'signin' ? { ...s, state: 'active' as const } : s)),
    })
    useJob(running)
    const u = userEvent.setup()
    renderWithProviders(<RemoteCrewPanel />)
    await openSetup(u)
    // The card and its My Crews row both carry the title.
    expect((await screen.findAllByText('Kiro Crew Cloud (kc-00fcd1)')).length).toBeGreaterThan(0)
    expect(screen.queryByTestId('launch-card-dismiss')).toBeNull()
    expect(localStorage.getItem(LAUNCH_DISMISSED_KEY)).toBeNull()
  })
})

describe('launch card after registration', () => {
  const label = 'Import memory into the new Crew'
  const error = 'Could not confirm memory import on the new Crew. Its memory may be incomplete. Delete this Crew and set up a new one.'

  it.each(['active', 'pending', 'failed', 'done'] as const)('shows the %s memory import state', async state => {
    const inProgress = state === 'active' || state === 'pending'
    useJob(job({
      status: inProgress ? 'running' : state, error: state === 'failed' ? error : '',
      steps: [...STEPS_DONE, { key: 'memory_import', label, state, detail: state === 'failed' ? error : '' }],
    }))
    renderWithProviders(<RemoteCrewPanel />)
    await openSetup(userEvent.setup())
    const step = (await screen.findByText(label)).closest('li')!
    expect(screen.queryByTestId('signin-prompt')).toBeNull()
    expect(screen.queryByText(/Getting your sign-in code/)).toBeNull()
    expect(screen.queryByRole('button', { name: /cancel setup|stop the sign-in|start sign-in/i })).toBeNull()
    if (inProgress) expect(screen.getByText('Setting up')).toBeInTheDocument()
    else if (state === 'failed') {
      expect(screen.getByText('Launch failed')).toBeInTheDocument()
      expect(step).toHaveTextContent(error)
      expect(screen.queryByText(doneLine)).toBeNull()
    } else expect(screen.getByText(doneLine)).toBeInTheDocument()
  })

  it('keeps the code prompt and keep-crew action while retrying sign-in', async () => {
    useJob(job({ status: 'running', signin_detected: false,
      steps: STEPS_DONE.map(s => s.key === 'signin' ? { ...s, state: 'active', detail: '' } : s),
    }))
    renderWithProviders(<RemoteCrewPanel />)
    await openSetup(userEvent.setup())
    expect(await screen.findByText(/Getting your sign-in code/)).toBeInTheDocument()
    expect(screen.getByTestId('signin-prompt')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /stop the sign-in.*keep the crew/i })).toBeEnabled()
  })
})
