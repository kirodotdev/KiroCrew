/**
 * A cloud launch AWS refused on a permission. The progress card says the plain
 * sentence the gateway saved as `error`; AWS's own text (`error_detail`, with the
 * assumed-role ARN and account id) is folded under it, whole.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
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
import { api } from '../api/client'
// happy-dom has neither the Clipboard API nor execCommand.
vi.mock('../utils/clipboard', () => ({
  copyToClipboard: vi.fn(async () => true),
  copyCode: vi.fn(async () => undefined),
}))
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
const SENTENCE = 'cloudformation deploy failed: grant `cloudformation:CreateChangeSet` '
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
  vi.mocked(api.cloudPreflight).mockResolvedValue({ reachable: true, account: '000000000000' } as never)
  vi.mocked(copyToClipboard).mockResolvedValue(true)
})

const openSetup = async (job: unknown) => {
  vi.mocked(api.cloudLaunches).mockResolvedValue({ jobs: [job] } as never)
  vi.mocked(api.cloudLaunchStatus).mockResolvedValue(job as never)
  renderWithProviders(<RemoteCrewPanel />)
  fireEvent.click(await screen.findByRole('button', { name: 'Add Crew' }))
  fireEvent.click(await screen.findByRole('button', { name: /Set up a new Crew/ }))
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

describe('the policy help on a denied launch', () => {
  it('says a create denial needs the whole policy from an admin, and copies it from the card', async () => {
    vi.mocked(api.cloudIamPolicy).mockResolvedValue({ policy: '{"Version":"2012-10-17"}' } as never)
    await openSetup({ ...failedJob(RAW), missing_action: 'cloudformation:CreateChangeSet' })
    const help = await screen.findByTestId('launch-denied-help')
    expect(help).toHaveTextContent('may be read-only')
    expect(help).toHaveTextContent('AWS denied cloudformation:CreateChangeSet')
    expect(help).toHaveTextContent('An AWS administrator has to attach the whole launcher policy')
    expect(help).toHaveTextContent('not only that action')
    fireEvent.click(within(help).getByRole('button', { name: /Copy policy JSON/ }))
    await waitFor(() => expect(copyToClipboard).toHaveBeenCalledWith('{"Version":"2012-10-17"}'))
    expect(await within(help).findByRole('button', { name: /Copied/ })).toBeInTheDocument()
  })

  it('names the admin step alone for a denied read', async () => {
    await openSetup({ ...failedJob(RAW), missing_action: 'ec2:DescribeVpcs' })
    const help = await screen.findByTestId('launch-denied-help')
    expect(help).toHaveTextContent('An AWS administrator has to attach the launcher policy')
    expect(help).not.toHaveTextContent('may be read-only')
  })

  it('says a failed copy beside the card button', async () => {
    vi.mocked(api.cloudIamPolicy).mockResolvedValue({ policy: '{}' } as never)
    vi.mocked(copyToClipboard).mockResolvedValue(false)
    await openSetup({ ...failedJob(RAW), missing_action: 'cloudformation:CreateChangeSet' })
    const help = await screen.findByTestId('launch-denied-help')
    fireEvent.click(within(help).getByRole('button', { name: /Copy policy JSON/ }))
    expect(await within(help).findByText(/Could not copy the policy JSON/)).toBeInTheDocument()
  })

  it('runs the pre-flight again from the card', async () => {
    await openSetup({ ...failedJob(RAW), missing_action: 'cloudformation:CreateChangeSet' })
    const help = await screen.findByTestId('launch-denied-help')
    await waitFor(() => expect(api.cloudPreflight).toHaveBeenCalled())
    // The button is disabled while the first pre-flight is still fetching.
    const recheck = await within(help).findByRole('button', { name: /Re-check/ })
    await waitFor(() => expect(recheck).toBeEnabled())
    const before = vi.mocked(api.cloudPreflight).mock.calls.length
    fireEvent.click(recheck)
    await waitFor(() => expect(vi.mocked(api.cloudPreflight).mock.calls.length).toBeGreaterThan(before))
  })

  it('offers nothing on a failure AWS did not deny', async () => {
    await openSetup(failedJob(RAW))
    await screen.findByTestId('remote-crew-raw-error')
    expect(screen.queryByTestId('launch-denied-help')).toBeNull()
  })
})
