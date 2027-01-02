/**
 * A cloud launch AWS refused on a permission. The progress card says the plain
 * sentence the gateway saved as `error`; AWS's own text (`error_detail`, with the
 * assumed-role ARN and account id) is folded under it, whole.
 */
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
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
      cloudLaunches: vi.fn(),
      cloudPreflight: vi.fn(),
      cloudProvisioners: vi.fn(),
      cloudIamPolicy: vi.fn(),
      cloudIdentity: vi.fn(),
      cloudLaunchStatus: vi.fn(),
    },
  }
})
import { api, ApiError } from '../api/client'
import { claimOutageBanner, noteTransportRejection } from '../api/transportHealth'

vi.mock('../utils/clipboard', () => ({ copyToClipboard: vi.fn() }))
import { copyToClipboard } from '../utils/clipboard'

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
const SENTENCE = 'creating the stack failed: grant `cloudformation:CreateChangeSet` '
  + '(see `kirocrew cloud iam-policy`) and retry'
const RAW = 'aws: [ERROR]: An error occurred (AccessDenied) when calling the CreateChangeSet operation: '
  + 'User: arn:aws:sts::000000000000:assumed-role/read-only/s is not authorized to perform: '
  + 'cloudformation:CreateChangeSet on resource: arn:aws:cloudformation:us-east-1:000000000000:stack/kirocrew-kc-1/*'

const failedJob = (detail: string) => ({
  id: 'j-denied', tag: 'kc-1', instance_id: '',
  profile: '', region: 'us-east-1', provider_id: 'aws_ec2', size_key: 'balanced',
  status: 'failed' as const,
  steps: [
    { key: 'preflight', label: 'Check your AWS setup', state: 'done' as const },
    { key: 'provision', label: 'Create the instance', state: 'failed' as const, detail: SENTENCE },
    { key: 'signin', label: 'Sign in to Kiro', state: 'pending' as const },
    { key: 'connect', label: 'Connect', state: 'pending' as const },
  ],
  signin: null, signin_detected: false, error: SENTENCE, error_detail: detail, created_at: 0, updated_at: 0,
})

beforeEach(() => {
  vi.resetAllMocks()
  localStorage.clear()
  sessionStorage.clear()
  vi.mocked(api.cloudProvisioners).mockResolvedValue({ provisioners: [AWS_EC2_ROW] } as never)
  vi.mocked(api.cloudIdentity).mockResolvedValue(
    { identity: null, suggested_target: null, discovery: 'read' } as never,
  )
  vi.mocked(api.listInstances).mockResolvedValue({ active: true, warm_set_cap: 5, instances: [] } as never)
})

afterEach(() => { vi.useRealTimers() })

const openSetup = async (job: unknown) => {
  vi.mocked(api.cloudLaunches).mockResolvedValue({ jobs: [job] } as never)
  vi.mocked(api.cloudLaunchStatus).mockResolvedValue(job as never)
  const view = renderWithProviders(<RemoteCrewPanel />)
  fireEvent.click(await screen.findByRole('button', { name: 'Add Crew' }))
  fireEvent.click(await screen.findByRole('button', { name: /Set up a new Crew/ }))
  return view
}

describe('a launch AWS refused on a permission', () => {
  it('shows the plain sentence and folds the whole AWS text under it', async () => {
    await openSetup(failedJob(RAW))
    const raw = await screen.findByTestId('remote-crew-raw-error')
    expect(raw.tagName).toBe('DETAILS')
    expect(raw).not.toHaveAttribute('open')
    expect(raw).toHaveTextContent(RAW)
    const alert = screen.getAllByRole('alert').find((n) => n.textContent?.includes('CreateChangeSet'))
    expect(alert).toBeDefined()
    expect(alert).not.toHaveTextContent('000000000000')
  })

  it('shows no fold for a job with no AWS text', async () => {
    await openSetup(failedJob(''))
    expect((await screen.findAllByText(/grant/)).length).toBeGreaterThan(0)
    expect(screen.queryByTestId('remote-crew-raw-error')).toBeNull()
  })
})

describe('the launcher policy on the card of a launch that lacked a grant', () => {
  const HELP = /^An AWS administrator can also attach the whole launcher policy/
  const denied = { ...failedJob(RAW), missing_action: 'cloudformation:CreateChangeSet' }
  // Three reads in a row: the launches, the launch (its card), then the policy (its button).
  const CHAIN = { timeout: 5_000 }
  const findHelp = () => screen.findByText(HELP, undefined, CHAIN)
  const findCopy = (scope: Pick<typeof screen, 'findByRole'> = screen) => scope.findByRole('button', { name: 'Copy policy JSON' }, CHAIN)

  it('says who attaches the policy, outside the error, and copies it', async () => {
    vi.mocked(api.cloudIamPolicy).mockResolvedValue({ policy: '{"Version":"2012-10-17"}' })
    vi.mocked(copyToClipboard).mockResolvedValue(true)
    await openSetup(denied)
    expect((await findHelp()).closest('[role="alert"]')).toBeNull()
    expect(screen.getByText(HELP)).toHaveTextContent('user, role or IAM Identity Center permission set')
    fireEvent.click(await findCopy())
    // Within the click itself, before anything is awaited.
    expect(copyToClipboard).toHaveBeenCalledWith('{"Version":"2012-10-17"}')
    expect(await screen.findByRole('button', { name: 'Copied' })).toBeInTheDocument()
  })

  it("reads the policy for the launch's Region, so a China launch gets aws-cn ARNs", async () => {
    vi.mocked(api.cloudIamPolicy).mockResolvedValue({ policy: '{}' })
    await openSetup({ ...denied, region: 'cn-northwest-1' })
    await findCopy()
    expect(api.cloudIamPolicy).toHaveBeenCalledWith('cn-northwest-1')
  })

  it.each([
    ['read-only', /AWS profile \(read-only\)/],
    ['', /AWS profile \(default credential chain\)/],
  ])('names the profile %j the launch used, not the one in the form', async (profile, words) => {
    await openSetup({ ...denied, profile })
    fireEvent.change(await screen.findByLabelText('AWS profile'), { target: { value: 'another' } })
    expect(await findHelp()).toHaveTextContent(words)
  })

  const checked = (cloudformation: boolean) => vi.mocked(api.cloudPreflight).mockResolvedValue({
    reachable: true, account: 'example-account', ec2_reachable: true, cloudformation_reachable: cloudformation, ssm_reachable: true, session_manager_plugin: true,
  } as never)

  it('shows a failed copy once, under the button and not under the passing check', async () => {
    checked(true)
    vi.mocked(api.cloudIamPolicy).mockResolvedValue({ policy: '{}' })
    vi.mocked(copyToClipboard).mockResolvedValue(false)
    await openSetup(denied)
    await screen.findAllByText('Reachable with this profile.')
    fireEvent.click(await findCopy())
    const error = await screen.findByText(/Could not copy the policy JSON/)
    expect(screen.getByText(HELP).parentElement).toContainElement(error)
  })

  it('starts the next denied launch without the last one’s copy error', async () => {
    vi.mocked(api.cloudIamPolicy).mockResolvedValue({ policy: '{}' })
    vi.mocked(copyToClipboard).mockResolvedValue(false)
    const { queryClient } = await openSetup(denied)
    fireEvent.click(await findCopy())
    await screen.findByText(/Could not copy the policy JSON/)
    const next = { ...denied, id: 'j-next', profile: 'next-profile' }
    vi.mocked(api.cloudLaunches).mockResolvedValue({ jobs: [next] } as never)
    vi.mocked(api.cloudLaunchStatus).mockResolvedValue(next as never)
    await act(() => queryClient.invalidateQueries({ queryKey: ['cloud'] }))
    await waitFor(() => expect(screen.getByText(HELP)).toHaveTextContent('next-profile'), CHAIN)
    expect(screen.queryByText(/Could not copy the policy JSON/)).toBeNull()
  })

  it.each([
    ['the card', true],
    ['the CloudFormation row', false],
  ])('keeps the answer of %s when the other button is pressed after it', async (_name, onCard) => {
    checked(false)
    vi.mocked(api.cloudIamPolicy).mockResolvedValue({ policy: '{}', host_policies_notice: 'a second policy' } as never)
    vi.mocked(copyToClipboard).mockResolvedValue(true)
    await openSetup(denied)
    const card = within((await findHelp()).parentElement as HTMLElement)
    const row = within((await screen.findByText('CloudFormation access')).closest('li') as HTMLElement)
    const [first, second] = onCard ? [card, row] : [row, card]
    const one = await findCopy(first)
    const other = await findCopy(second)
    const labels = () => [one, other].map(b => b.textContent?.trim())
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const press = async (button: HTMLElement, ok: boolean) => {
      vi.mocked(copyToClipboard).mockResolvedValue(ok)
      fireEvent.click(button)
      await act(() => vi.advanceTimersByTimeAsync(1000))
    }
    await press(one, true)
    expect(labels()).toEqual(['Copied', 'Copy policy JSON'])
    expect(second.queryByText('a second policy')).toBeNull()
    // The first "Copied" ends 1.5 s after its own press and leaves the second one.
    await press(other, true)
    expect(labels()).toEqual(['Copy policy JSON', 'Copied'])
    await press(one, false)
    expect(second.getByText('a second policy')).toBeInTheDocument()
    expect(second.queryByText(/Could not copy the policy JSON/)).toBeNull()
    await press(other, true)
    expect(first.getByText(/Could not copy the policy JSON/)).toBeInTheDocument()
  })

  it('leaves a failed policy read to the connection banner, and shows it where there is none', async () => {
    const away = new TypeError('Failed to fetch')
    noteTransportRejection('/api/x', away, 0)
    vi.mocked(api.cloudIamPolicy).mockRejectedValue(away)
    await openSetup(denied)
    // Rendered before the banner shows, so its absence below is the banner's doing.
    await screen.findByText('Failed to fetch', undefined, CHAIN)
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument()
    let hideBanner = () => {}
    act(() => { hideBanner = claimOutageBanner() })
    expect(screen.queryByText('Failed to fetch')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
    act(() => hideBanner())
    expect(screen.getByText('Failed to fetch')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument()
  })

  it('offers no copy on a gateway that cannot launch, which refuses the policy read', async () => {
    const refusal = 'cloud provisioning requires a POSIX host'
    vi.mocked(api.cloudPreflight).mockRejectedValue(
      new ApiError(400, refusal, JSON.stringify({ error: refusal, code: 'posix_host_required' })))
    await openSetup(denied)
    await screen.findByRole('heading', { name: /from this Windows dashboard/ })
    await screen.findByTestId('remote-crew-raw-error', undefined, CHAIN)
    expect(screen.queryByText(HELP)).toBeNull()
    expect(screen.queryByRole('button', { name: 'Copy policy JSON' })).toBeNull()
  })

  it.each([
    ['no denied action', { missing_action: '' }],
    ['a job from an older gateway', { missing_action: undefined }],
    ['another provider', { provider_id: 'aws_lightsail' }],
    ['a launch that did not fail', { status: 'cancelled' }],
  ])('shows no help for %s', async (_name, change) => {
    await openSetup({ ...denied, ...change })
    await screen.findByTestId('remote-crew-raw-error', undefined, CHAIN)
    expect(screen.queryByText(HELP)).toBeNull()
    expect(screen.queryByRole('button', { name: 'Copy policy JSON' })).toBeNull()
  })
})
