/**
 * The built-in launch form: an empty region field reads as empty and blocks
 * Launch, a launch that went out cannot be repeated by a second click on the
 * same settings, and the checklist says when it answers for other values than
 * the ones typed, and a subnet the gateway refuses is shown under its field.
 */
import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createConnectedTestStore, renderWithProviders } from './helpers'
import { RemoteCrewPanel } from '../pages/settings/RemoteCrewPanel'
import { __resetErrorJournalForTests } from '../utils/errorReport'
import { launchGuardKey } from '../pages/settings/remoteCrewPanelModel'

vi.mock('../utils/clipboard', () => ({ copyToClipboard: vi.fn(async () => true) }))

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
      cloudLaunch: vi.fn(),
      cloudIdentity: vi.fn(),
      cloudLaunchStatus: vi.fn(),
      cloudLaunchCancel: vi.fn(),
      cloudLaunchSignin: vi.fn(),
      cloudStop: vi.fn(),
      cloudStart: vi.fn(),
      cloudDestroy: vi.fn(),
    },
  }
})
import { api, ApiError } from '../api/client'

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
const RUNNING_JOB = {
  id: 'j-run', tag: 'kc-4d10', profile: '', region: 'us-east-1', size_key: 'light',
  provider_id: 'aws_ec2',
  status: 'running' as const, signin: null, created_at: 0, updated_at: 0,
  steps: [
    { key: 'preflight', label: 'Checked your AWS setup', state: 'done' as const },
    { key: 'provision', label: 'Created the instance', state: 'done' as const },
    { key: 'install', label: 'Installing Kiro Crew', state: 'active' as const },
    { key: 'connect', label: 'Connect', state: 'pending' as const },
  ],
}
const DONE_JOB = { ...RUNNING_JOB, status: 'done' as const, instance_id: 'i-0abc123456789def0' }
const REGION_REQUIRED = 'Enter an AWS Region, for example us-east-1.'
const IDENTITY_INCOMPLETE = 'Enter the Identity Center start URL and region to launch.'
const STALE = 'The profile or Region changed since this check. Re-check to update.'
const PRICE_NOTE = 'Prices are us-east-1 on-demand rates; other Regions may differ.'
const STOPPED_BILLING_NOTE = 'A stopped crew still bills for its disk, and for any setup file kept in S3, until you delete the crew.'
const RETRY = 'Fix the problem shown below, or change the Subnet ID above, then choose Launch to try again.'
const CHECK_CREWS = 'The launch did not finish. Check My Crews before launching again.'
const CREW_LISTED = 'The launch did not finish. Its crew is listed in My Crews, where you can fix or delete it.'
const LAUNCHED_ID = 'i-0abc123456789def0'
// The registry id is derived from the crew name; the EC2 id the job carries is
// the crew's SSM target. Distinct here, as they are in a real registry.
const LIVE_CREW = {
  id: 'kiro-crew-cloud-kc-4d10', name: 'Kiro Crew Cloud (kc-4d10)', connection_method: 'ssm' as const, ssm_target: LAUNCHED_ID,
  ssh_host: '', aws_profile: '', aws_region: 'us-east-1', ssm_run_as: '', remote_port: 7777, local_port: 0,
  ttl: '20h', remote_bin: '', was_connected: false,
  status: { instance_id: 'kiro-crew-cloud-kc-4d10', state: 'disconnected' as const },
}
const FAILED_AT_PREFLIGHT = [
  { key: 'preflight', label: 'Check your AWS setup', state: 'failed' as const },
  { key: 'provision', label: 'Create the instance', state: 'pending' as const },
  { key: 'install', label: 'Install Kiro Crew', state: 'pending' as const },
  { key: 'connect', label: 'Connect', state: 'pending' as const },
]
const FAILED_AFTER_REGISTER = [
  { key: 'preflight', label: 'Checked your AWS setup', state: 'done' as const },
  { key: 'provision', label: 'Created the instance', state: 'done' as const },
  { key: 'signin', label: 'Sign in to Kiro', state: 'failed' as const },
  { key: 'connect', label: 'Connected', state: 'done' as const },
]
const FAILED_AT_REGISTER = [
  { key: 'preflight', label: 'Checked your AWS setup', state: 'done' as const },
  { key: 'provision', label: 'Created the instance', state: 'done' as const },
  { key: 'signin', label: 'Sign in to Kiro', state: 'pending' as const },
  { key: 'connect', label: 'Connect', state: 'failed' as const },
]
const FAILED_AT_PROVISION = [
  { key: 'preflight', label: 'Checked your AWS setup', state: 'done' as const },
  { key: 'provision', label: 'Create the instance', state: 'failed' as const },
  { key: 'install', label: 'Install Kiro Crew', state: 'pending' as const },
  { key: 'connect', label: 'Connect', state: 'pending' as const },
]

beforeEach(() => {
  vi.clearAllMocks()
  // The panel persists profile and region; a test that edits them must not leak.
  localStorage.clear()
  sessionStorage.clear()
  __resetErrorJournalForTests()
  vi.mocked(api.listInstances).mockResolvedValue({ active: true, warm_set_cap: 5, instances: [] })
  vi.mocked(api.cloudLaunches).mockResolvedValue({ jobs: [] })
  vi.mocked(api.cloudProvisioners).mockResolvedValue({ provisioners: [AWS_EC2_ROW] })
  vi.mocked(api.cloudPreflight).mockResolvedValue(PREFLIGHT_OK)
  vi.mocked(api.cloudLaunch).mockResolvedValue(RUNNING_JOB)
  vi.mocked(api.cloudLaunchStatus).mockResolvedValue(RUNNING_JOB)
  vi.mocked(api.cloudIdentity).mockResolvedValue({
    identity: { account_type: 'BuilderId' }, suggested_target: { license: '', start_url: '', region: '' },
  })
})

async function openSetup(u: ReturnType<typeof userEvent.setup>) {
  renderWithProviders(<RemoteCrewPanel />, { store: createConnectedTestStore() })
  await u.click(await screen.findByRole('button', { name: 'Add Crew' })); await u.click(await screen.findByRole('button', { name: /Set up a new Crew/ }))
}

describe('RemoteCrewPanel launch form', () => {
  it('shows an emptied EC2 region as missing and does not launch until one is entered', async () => {
    const u = userEvent.setup()
    await openSetup(u)

    const region = await screen.findByRole('textbox', { name: 'Region' })
    expect(region).toHaveValue('us-east-1')
    expect(region).not.toHaveAttribute('aria-invalid', 'true')
    await u.clear(region)
    // The example text reads as an example, not as a value, and the field says it is missing.
    expect(region).toHaveAttribute('placeholder', 'e.g. us-east-1')
    expect(region).toHaveAttribute('aria-invalid', 'true')
    expect(region).toHaveAccessibleDescription(REGION_REQUIRED)
    const launch = screen.getByRole('button', { name: /^Launch$/ })
    expect(launch).toBeDisabled()

    await u.type(region, 'eu-west-1')
    // Leaving the field re-runs the AWS check against the new region; Launch waits for it.
    await u.tab()
    await waitFor(() => expect(api.cloudPreflight).toHaveBeenLastCalledWith(undefined, 'eu-west-1'))
    await waitFor(() => expect(launch).not.toBeDisabled())
    expect(region).not.toHaveAttribute('aria-invalid', 'true')
    await u.click(launch)
    await waitFor(() => expect(api.cloudLaunch).toHaveBeenCalledWith({
      provider_id: 'aws_ec2', profile: '', region: 'eu-west-1', size_key: 'balanced',
    }))
  })

  it('shows an empty Identity Center region as missing, not as us-east-1', async () => {
    vi.mocked(api.cloudIdentity).mockResolvedValue({
      identity: { account_type: 'IamIdentityCenter', start_url: 'https://example.awsapps.com/start' },
      suggested_target: { license: 'pro', start_url: 'https://example.awsapps.com/start', region: '' },
    })
    const u = userEvent.setup()
    await openSetup(u)

    await waitFor(() => expect(screen.getByRole('radio', { name: /Company SSO/i })).toBeChecked())
    const idcRegion = screen.getByRole('textbox', { name: /Identity Center region/i })
    expect(idcRegion).toHaveValue('')
    expect(idcRegion).toHaveAttribute('placeholder', 'e.g. us-east-1')
    expect(idcRegion).toHaveAttribute('aria-invalid', 'true')
    expect(idcRegion).toHaveAccessibleDescription(REGION_REQUIRED)
    expect(screen.getByRole('button', { name: /^Launch$/ })).toBeDisabled()

    await u.type(idcRegion, 'us-west-2')
    expect(idcRegion).not.toHaveAttribute('aria-invalid', 'true')
    await waitFor(() => expect(screen.getByRole('button', { name: /^Launch$/ })).not.toBeDisabled())
  })

  it('says under the start URL field that an http:// URL must begin with https://', async () => {
    vi.mocked(api.cloudIdentity).mockResolvedValue({
      identity: { account_type: 'IamIdentityCenter', start_url: 'http://example.awsapps.com/start' },
      suggested_target: { license: 'pro', start_url: 'http://example.awsapps.com/start', region: '' },
    })
    const u = userEvent.setup()
    await openSetup(u)

    await waitFor(() => expect(screen.getByRole('radio', { name: /Company SSO/i })).toBeChecked())
    const startUrl = screen.getByRole('textbox', { name: /start URL/i })
    expect(startUrl).toHaveAttribute('aria-invalid', 'true')
    expect(startUrl).toHaveAccessibleDescription(/must begin with https:\/\//)
    expect(screen.getByRole('button', { name: /^Launch$/ })).toBeDisabled()
    // The hint beside Launch names the same rule, not the "enter the start URL" ask.
    expect(screen.getAllByText(/must begin with https:\/\//)).toHaveLength(2)
    expect(screen.queryByText(IDENTITY_INCOMPLETE)).toBeNull()

    await u.clear(startUrl)
    // An emptied field is named by the Launch hint, not under the field.
    expect(startUrl).not.toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByText(IDENTITY_INCOMPLETE)).toBeInTheDocument()
    await u.type(startUrl, 'example')
    expect(startUrl).toHaveAccessibleDescription(/does not look like a web address/)
    await u.type(startUrl, ' com')
    expect(startUrl).toHaveAccessibleDescription(/space or a symbol/)
    for (const [url, refusal] of [
      ['https://example.awsapps.com:443/start', /must not include a port number/],
      ['https://user@example.awsapps.com/start', /must not include a user name or password/],
      ['user:pass@example.awsapps.com:443', /must not include a user name or password/],
    ] as const) {
      await u.clear(startUrl)
      await u.type(startUrl, url)
      expect(startUrl).toHaveAccessibleDescription(refusal)
      expect(screen.getAllByText(refusal)).toHaveLength(2)
      expect(screen.getByRole('button', { name: /^Launch$/ })).toBeDisabled()
    }

    await u.clear(startUrl)
    await u.type(startUrl, 'https://example.awsapps.com/start')
    expect(startUrl).not.toHaveAttribute('aria-invalid', 'true')
    expect(startUrl).not.toHaveAccessibleDescription(/https:\/\//)
    await u.type(screen.getByRole('textbox', { name: /Identity Center region/i }), 'us-east-1')
    await waitFor(() => expect(screen.getByRole('button', { name: /^Launch$/ })).not.toBeDisabled())
  })

  it('does not launch the same crew twice: Launch stays off until a setting changes or Launch another crew', async () => {
    let resolveLaunch: (job: typeof RUNNING_JOB) => void = () => {}
    vi.mocked(api.cloudLaunch).mockImplementation(() => new Promise(r => { resolveLaunch = r }))
    // The setup has finished, so only the same-settings guard holds Launch off.
    vi.mocked(api.cloudLaunchStatus).mockResolvedValue(DONE_JOB)
    const u = userEvent.setup()
    await openSetup(u)

    const launch = await screen.findByRole('button', { name: /^Launch$/ })
    await waitFor(() => expect(launch).not.toBeDisabled())
    await u.click(launch)
    // Off while the request is in flight.
    expect(await screen.findByRole('button', { name: /Launching/ })).toBeDisabled()
    resolveLaunch(RUNNING_JOB)
    expect(await screen.findByText(/Launched\. Its progress is shown below/)).toBeInTheDocument()
    const again = screen.getByRole('button', { name: /^Launch$/ })
    expect(again).toBeDisabled()
    expect(api.cloudLaunch).toHaveBeenCalledTimes(1)

    // Changing a field makes it a different crew, so Launch comes back.
    const subnet = screen.getByRole('textbox', { name: 'Subnet ID (optional)' })
    await u.type(subnet, 'subnet-0123abcd')
    await waitFor(() => expect(again).not.toBeDisabled())
    // Back to the launched settings: off again.
    await u.clear(subnet)
    await waitFor(() => expect(again).toBeDisabled())

    // An identical second crew takes an explicit choice, and that choice launches it.
    await u.click(screen.getByRole('button', { name: 'Launch another crew' }))
    await waitFor(() => expect(api.cloudLaunch).toHaveBeenCalledTimes(2))
    expect(vi.mocked(api.cloudLaunch).mock.calls[1]).toEqual(vi.mocked(api.cloudLaunch).mock.calls[0])
  })

  // No stack was left, so repeating the settings is safe: the launch stopped at
  // the AWS check, or its provision rollback found no stack and confirmed its delete.
  it.each([
    ['before provisioning', { steps: FAILED_AT_PREFLIGHT }],
    ['in a provision whose rollback found nothing', { steps: FAILED_AT_PROVISION, never_created: true }],
  ])('after a launch that failed %s, says it failed and offers Launch as the retry', async (_case, failed) => {
    vi.mocked(api.cloudLaunchStatus).mockResolvedValue({ ...RUNNING_JOB, status: 'failed' as const, ...failed })
    const u = userEvent.setup()
    await openSetup(u)

    const launch = await screen.findByRole('button', { name: /^Launch$/ })
    await waitFor(() => expect(launch).not.toBeDisabled())
    await u.click(launch)

    expect(await screen.findByText(RETRY)).toBeInTheDocument()
    expect(screen.getAllByRole('alert').some(a => a.textContent?.includes(RETRY))).toBe(true)
    expect(screen.queryByText(/Launched\. Its progress is shown below/)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Launch another crew' })).not.toBeInTheDocument()
    // Launch is the retry: the reader may fix the cause outside the form or change the subnet first.
    const retry = screen.getByRole('button', { name: /^Launch$/ })
    expect(retry).not.toBeDisabled()
    await u.type(screen.getByRole('textbox', { name: 'Subnet ID (optional)' }), 'subnet-0123abcd')
    await u.click(retry)
    await waitFor(() => expect(api.cloudLaunch).toHaveBeenCalledTimes(2))
    expect(vi.mocked(api.cloudLaunch).mock.calls[1][0]).toMatchObject({ subnet_id: 'subnet-0123abcd' })
  })

  // From provisioning on a stack may still exist: a refused sign-in leaves a
  // registered crew, and a failed provision's rollback may have found a stack or
  // not confirmed its delete (no `never_created` on the job).
  // "Listed in My Crews" is said only while the live list holds the instance:
  // the job is a snapshot, so a registered crew deleted since gets the neutral line.
  it.each([
    ['sign-in, with its registered crew in the live list', { instance_id: LAUNCHED_ID, steps: FAILED_AFTER_REGISTER }, [LIVE_CREW], CREW_LISTED],
    ['sign-in, with its registered crew deleted since', { instance_id: LAUNCHED_ID, steps: FAILED_AFTER_REGISTER }, [], CHECK_CREWS],
    ['registration, with an instance that never registered', { instance_id: LAUNCHED_ID, steps: FAILED_AT_REGISTER }, [LIVE_CREW], CHECK_CREWS],
    ['provisioning, with no instance returned', { steps: FAILED_AT_PROVISION }, [], CHECK_CREWS],
  ])('after a launch that failed during %s, says it failed but keeps the same-settings guard', async (_case, failed, live, line) => {
    // The list holds the crew only once the launch has gone out, as the gateway's would.
    vi.mocked(api.listInstances).mockImplementation(async () => ({
      active: true, warm_set_cap: 5, instances: vi.mocked(api.cloudLaunch).mock.calls.length ? live : [],
    }) as never)
    vi.mocked(api.cloudLaunchStatus).mockResolvedValue({ ...RUNNING_JOB, status: 'failed' as const, ...failed })
    const u = userEvent.setup()
    await openSetup(u)

    const launch = await screen.findByRole('button', { name: /^Launch$/ })
    await waitFor(() => expect(launch).not.toBeDisabled())
    await u.click(launch)

    expect(await screen.findByText(line)).toBeInTheDocument()
    expect(screen.getAllByRole('alert').some(a => a.textContent?.includes(line))).toBe(true)
    expect(screen.queryByText(line === CREW_LISTED ? CHECK_CREWS : CREW_LISTED)).not.toBeInTheDocument()
    expect(screen.queryByText(/Launched\. Its progress is shown below/)).not.toBeInTheDocument()
    expect(screen.queryByText(RETRY)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /^Launch$/ })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Launch another crew' })).toBeInTheDocument()
    // A different subnet is a different crew, so Launch comes back for it.
    await u.type(screen.getByRole('textbox', { name: 'Subnet ID (optional)' }), 'subnet-0123abcd')
    await waitFor(() => expect(screen.getByRole('button', { name: /^Launch$/ })).not.toBeDisabled())
    expect(api.cloudLaunch).toHaveBeenCalledTimes(1)
  })

  it('after a launch that was cancelled, says it was cancelled, not launched', async () => {
    vi.mocked(api.cloudLaunchStatus).mockResolvedValue({
      ...RUNNING_JOB, status: 'cancelled' as const, instance_id: LAUNCHED_ID, steps: [
        { key: 'preflight', label: 'Checked your AWS setup', state: 'done' as const },
        { key: 'provision', label: 'Create the instance', state: 'active' as const, detail: 'Removing kc-4d10…' },
        { key: 'signin', label: 'Sign in to Kiro', state: 'skipped' as const },
        { key: 'connect', label: 'Connect', state: 'pending' as const },
      ],
    })
    const u = userEvent.setup()
    await openSetup(u)

    const launch = await screen.findByRole('button', { name: /^Launch$/ })
    await waitFor(() => expect(launch).not.toBeDisabled())
    await u.click(launch)

    expect(await screen.findByText(
      'Cancelled. To start a crew with the same settings, choose Launch another crew.',
    )).toBeInTheDocument()
    expect(screen.queryByText(/Launched\. Its progress is shown below/)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /^Launch$/ })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Launch another crew' })).toBeInTheDocument()
  })

  it('offers no launch while a crew setup is still running, which the gateway would refuse', async () => {
    const u = userEvent.setup()
    await openSetup(u)

    const launch = await screen.findByRole('button', { name: /^Launch$/ })
    await waitFor(() => expect(launch).not.toBeDisabled())
    await u.click(launch)
    expect(await screen.findByText(/A crew setup is running below/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /^Launch$/ })).toBeDisabled()
    expect(screen.queryByRole('button', { name: 'Launch another crew' })).not.toBeInTheDocument()
    // A different crew must wait too: the gateway takes one setup at a time.
    await u.type(screen.getByRole('textbox', { name: 'Subnet ID (optional)' }), 'subnet-0123abcd')
    expect(screen.getByRole('button', { name: /^Launch$/ })).toBeDisabled()
    expect(api.cloudLaunch).toHaveBeenCalledTimes(1)
  })

  it('prices each size card like the CLI and says when the Region is not the priced one', async () => {
    const u = userEvent.setup()
    await openSetup(u)
    const card = await screen.findByRole('button', { name: 'Development · arm64' })
    // The flag is typed into a terminal, so it renders verbatim in a <code> element.
    expect(within(card).getByText('--size balanced').tagName).toBe('CODE')
    expect(card).toHaveAccessibleDescription('~$0.33/hr · ~$235/mo if left running (approx)')
    expect(screen.queryByText(PRICE_NOTE)).toBeNull()

    const region = screen.getByRole('textbox', { name: 'Region' })
    await u.clear(region)
    await u.type(region, 'sa-east-1')
    expect(screen.getByText(PRICE_NOTE)).toBeInTheDocument()
  })

  it('says beside the size cards what a stopped crew still bills for', async () => {
    const u = userEvent.setup()
    await openSetup(u)
    const card = await screen.findByRole('button', { name: 'Development · arm64' })
    expect(screen.getByText(STOPPED_BILLING_NOTE).parentElement).toContainElement(card)
  })

  it('shows a refused subnet under the Subnet ID field until the field is edited', async () => {
    const message = 'subnet subnet-0123abcd has no verified internet egress route (NAT or internet gateway).'
    vi.mocked(api.cloudLaunch).mockRejectedValue(
      new ApiError(400, message, JSON.stringify({ error: message, code: 'invalid_subnet' })),
    )
    const u = userEvent.setup()
    await openSetup(u)
    const subnet = await screen.findByRole('textbox', { name: 'Subnet ID (optional)' })
    await u.type(subnet, 'subnet-0123abcd')
    const launch = await screen.findByRole('button', { name: /^Launch$/ })
    await waitFor(() => expect(launch).not.toBeDisabled())
    await u.click(launch)

    await waitFor(() => expect(subnet).toHaveAttribute('aria-invalid', 'true'))
    const notice = document.getElementById(subnet.getAttribute('aria-describedby') ?? '')
    expect(notice).toHaveTextContent(message)
    // Shown once, under the field: not repeated in the page-top notice.
    expect(screen.getAllByText(message)).toHaveLength(1)

    await u.type(subnet, '0')
    expect(subnet).not.toHaveAttribute('aria-invalid')
    expect(subnet).not.toHaveAttribute('aria-describedby')
    expect(screen.queryByText(message)).not.toBeInTheDocument()
  })

  it('reports a refused subnet at the top once the field has been edited while the launch was in flight', async () => {
    const message = 'subnet subnet-0123abcd has no verified internet egress route (NAT or internet gateway).'
    let refuse: (e: unknown) => void = () => {}
    vi.mocked(api.cloudLaunch).mockImplementation(() => new Promise((_resolve, reject) => { refuse = reject }))
    const u = userEvent.setup()
    await openSetup(u)
    const subnet = await screen.findByRole('textbox', { name: 'Subnet ID (optional)' })
    await u.type(subnet, 'subnet-0123abcd')
    const launch = await screen.findByRole('button', { name: /^Launch$/ })
    await waitFor(() => expect(launch).not.toBeDisabled())
    await u.click(launch)
    expect(await screen.findByRole('button', { name: /Launching/ })).toBeDisabled()
    await waitFor(() => expect(api.cloudLaunch).toHaveBeenCalled())
    // A different subnet, typed before the refusal of the first arrives.
    await u.clear(subnet)
    await u.type(subnet, 'subnet-4567efab')
    refuse(new ApiError(400, message, JSON.stringify({ error: message, code: 'invalid_subnet' })))

    const notice = await screen.findByText(message)
    expect(screen.getAllByText(message)).toHaveLength(1)
    // The page-top notice sits above the form; the field's own notice would follow it.
    expect(notice.compareDocumentPosition(subnet) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(subnet).toHaveValue('subnet-4567efab')
    expect(subnet).not.toHaveAttribute('aria-invalid')
    expect(subnet).not.toHaveAttribute('aria-describedby')
  })

  it('reports a refused subnet at the top once the Add Crew window was closed while the launch was in flight', async () => {
    const message = 'subnet subnet-0123abcd has no verified internet egress route (NAT or internet gateway).'
    let refuse: (e: unknown) => void = () => {}
    vi.mocked(api.cloudLaunch).mockImplementation(() => new Promise((_resolve, reject) => { refuse = reject }))
    const u = userEvent.setup()
    await openSetup(u)
    await u.type(await screen.findByRole('textbox', { name: 'Subnet ID (optional)' }), 'subnet-0123abcd')
    const launch = await screen.findByRole('button', { name: /^Launch$/ })
    await waitFor(() => expect(launch).not.toBeDisabled())
    await u.click(launch)
    await waitFor(() => expect(api.cloudLaunch).toHaveBeenCalled())
    await u.click(screen.getByRole('button', { name: 'Close' }))
    expect(screen.queryByRole('textbox', { name: 'Subnet ID (optional)' })).not.toBeInTheDocument()
    refuse(new ApiError(400, message, JSON.stringify({ error: message, code: 'invalid_subnet' })))

    expect(await screen.findByText(message)).toBeInTheDocument()
    expect(screen.getAllByText(message)).toHaveLength(1)
  })

  it('names the missing region in the check line instead of leaving a gap', async () => {
    const u = userEvent.setup()
    await openSetup(u)
    const region = await screen.findByRole('textbox', { name: 'Region' })
    await u.clear(region)
    await u.tab()
    expect(await screen.findByText('Checked with your default AWS credentials, with no region set.')).toBeInTheDocument()
  })

  it('marks the checklist out of date while the typed profile differs from the checked one', async () => {
    const u = userEvent.setup()
    await openSetup(u)
    // The answered list: the rows drawn while the check runs carry the same titles.
    const list = (await screen.findByText('Session Manager plugin', { selector: 'ul:not([aria-busy]) div' })).closest('ul') as HTMLElement
    const greyMarks = () => list.querySelectorAll('li > span.bg-border-strong').length
    expect(greyMarks()).toBe(0)
    expect(screen.queryByText(STALE)).toBeNull()

    // Typing runs no check, so the rows still answer for the default credentials: their
    // marks turn grey and the line above says so, while the rows' buttons stay usable.
    await u.type(screen.getByRole('textbox', { name: 'AWS profile' }), 'Admin')
    expect(greyMarks()).toBe(5)
    expect(screen.getByText(STALE)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Re-check/ })).toBeEnabled()
    expect(api.cloudPreflight).not.toHaveBeenCalledWith('Admin', expect.anything())

    // Leaving the field checks the typed profile, and the mark goes away.
    await u.tab()
    await waitFor(() => expect(api.cloudPreflight).toHaveBeenLastCalledWith('Admin', 'us-east-1'))
    expect(await screen.findByText('Checked against profile Admin in us-east-1.')).toBeInTheDocument()
    expect(screen.queryByText(STALE)).toBeNull()
  })
})

describe('launchGuardKey', () => {
  it('treats an omitted provider as the built-in one the gateway defaults to', () => {
    const body = { profile: '', region: 'us-east-1', size_key: 'balanced' }
    expect(launchGuardKey(body)).toBe(launchGuardKey({ provider_id: 'aws_ec2', ...body }))
    expect(launchGuardKey({ provider_id: 'other', ...body })).not.toBe(launchGuardKey(body))
  })
})
