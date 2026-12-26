/**
 * A host an app or its lifetime end is removing, and an archive a cleanup left in S3,
 * as My Crews shows them.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { renderWithProviders } from './helpers'
import { RemoteCrewPanel } from '../pages/settings/RemoteCrewPanel'

vi.mock('../utils/clipboard', () => ({
  copyToClipboard: vi.fn(async () => true),
  copyWithOutcome: vi.fn(async () => 'copied'),
}))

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

const INSTANCE_ID = 'i-0def456789abc0123'
const DONE_JOB = {
  id: 'j-app', tag: 'kc-7a21cd', instance_id: INSTANCE_ID,
  profile: '', region: 'us-east-1', provider_id: 'aws_ec2', size_key: 'balanced',
  status: 'done' as const,
  steps: [{ key: 'connect', label: 'Connect', state: 'done' as const }],
  signin: null, signin_detected: true, launched_by: 'host-check', created_at: 0, updated_at: 0,
}
const CREW = {
  id: 'c1', name: 'Kiro Crew Cloud (kc-7a21cd)', connection_method: 'ssm' as const,
  ssm_target: INSTANCE_ID, ssh_host: '', aws_profile: '', aws_region: 'us-east-1', ssm_run_as: '',
  remote_port: 5476, local_port: 0, ttl: '20h', remote_bin: '', was_connected: false,
  status: { instance_id: 'c1', state: 'disconnected' as const },
}
const LEFT = 'The source archive uploaded for kc-7a21cd could not be deleted and may still be in S3'

const useJobs = (...jobs: unknown[]) => {
  vi.mocked(api.cloudLaunches).mockResolvedValue({ jobs } as never)
  vi.mocked(api.cloudLaunchStatus).mockResolvedValue(jobs[0] as never)
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  sessionStorage.clear()
  vi.mocked(api.cloudProvisioners).mockResolvedValue({ provisioners: [] } as never)
  vi.mocked(api.cloudIdentity).mockResolvedValue({ identity: null, suggested_target: null, discovery: 'read' } as never)
  vi.mocked(api.listInstances).mockResolvedValue({ active: true, warm_set_cap: 5, instances: [CREW] } as never)
})

describe('a host that is being removed, on its crew row', () => {
  it('says Deleting while the removal is under way', async () => {
    useJobs({ ...DONE_JOB, removal_requested_at: 1_700_000_000 })
    renderWithProviders(<RemoteCrewPanel />)
    expect((await screen.findAllByText('Deleting…')).length).toBeGreaterThan(0)
  })

  it('keeps the row usable once the removal is failing', async () => {
    useJobs({ ...DONE_JOB, removal_requested_at: 1_700_000_000, removal_failures: 1 })
    renderWithProviders(<RemoteCrewPanel />)
    await screen.findByText(CREW.name)
    expect(screen.queryByText('Deleting…')).toBeNull()
  })
})

describe('a source archive a cleanup could not delete', () => {
  it('is said once, until closed', async () => {
    const u = userEvent.setup()
    useJobs({ ...DONE_JOB, source_left: LEFT })
    const first = renderWithProviders(<RemoteCrewPanel />)
    const notice = (await screen.findByText(LEFT)).closest('[role="alert"]') as HTMLElement
    await u.click(within(notice).getByRole('button', { name: /dismiss|close/i }))
    await waitFor(() => expect(screen.queryByText(LEFT)).toBeNull())
    first.unmount()
    renderWithProviders(<RemoteCrewPanel />)
    await screen.findByText(CREW.name)
    expect(screen.queryByText(LEFT)).toBeNull()
  })
})
