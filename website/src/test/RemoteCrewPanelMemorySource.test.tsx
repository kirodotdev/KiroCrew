import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { registerRemoteProvisionerRenderer } from '../components/remoteProvisionerRenderers'
import { api } from '../api/client'
import { RemoteCrewPanel } from '../pages/settings/RemoteCrewPanel'
import { createConnectedTestStore, renderWithProviders } from './helpers'

vi.mock('../api/client', () => ({
  ApiError: class extends Error {}, isAuthExpiredError: () => false,
  api: {
    listInstances: vi.fn(async () => ({ active: true, instances: [] })),
    cloudLaunches: vi.fn(async () => ({ jobs: [] })),
    cloudProvisioners: vi.fn(async () => ({ provisioners: [{ id: 'aws_ec2', kind: 'aws_ec2', steps: [] }] })),
    cloudPreflight: vi.fn(async () => ({ reachable: true, account: 'test', ec2_reachable: true, cloudformation_reachable: true, ssm_reachable: true, session_manager_plugin: true })),
    cloudIdentity: vi.fn(async () => ({ identity: { account_type: 'BuilderId' }, suggested_target: { license: '', start_url: '', region: '' } })),
    cloudLaunch: vi.fn(() => new Promise(() => {})), memoryCloudRestoreInstances: vi.fn(), memoryCloudRestore: vi.fn(),
  },
}))

const catalog = {
  instances: [{ id: 'crew-source', name: 'Previous Crew', synced_at: 1700000000 }],
  reason: '', retry: '' as const, can_restore: true, terminal_restore: false, loaded: null, interrupted: '',
}
beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear(); sessionStorage.clear()
  vi.mocked(api.memoryCloudRestoreInstances).mockResolvedValue(catalog)
})

it.each(['skip', 'select', 'clear', 'empty', 'failure', 'registered'])('launch memory source: %s', async mode => {
  if (mode === 'registered') {
    registerRemoteProvisionerRenderer({ kind: 'test-memory-launch', component: ({ launch }) => (
      <button onClick={() => launch({ size_key: 'test-size' })}>Launch</button>
    ) })
    vi.mocked(api.cloudProvisioners).mockResolvedValueOnce({ provisioners: [{ id: 'test-provider', kind: 'test-memory-launch', label: 'Test provider', steps: [], posix_only: false }] })
  }
  if (mode === 'empty') vi.mocked(api.memoryCloudRestoreInstances).mockResolvedValue({ ...catalog, instances: [], reason: 'no_instances' })
  if (mode === 'failure') vi.mocked(api.memoryCloudRestoreInstances).mockRejectedValue(new Error('offline'))
  const u = userEvent.setup()
  renderWithProviders(<RemoteCrewPanel />, { store: createConnectedTestStore() })
  await u.click(await screen.findByRole('button', { name: 'Add Crew' }))
  await u.click(await screen.findByRole('button', { name: /Set up a new Crew/ }))
  expect(api.memoryCloudRestoreInstances).not.toHaveBeenCalled()
  if (mode === 'registered') {
    expect(screen.queryByRole('button', { name: /Choose a memory snapshot/ })).not.toBeInTheDocument()
  } else if (mode !== 'skip') {
    await u.click(await screen.findByRole('button', { name: /Choose a memory snapshot/ }))
    expect(api.memoryCloudRestoreInstances).toHaveBeenCalledWith({ forLaunch: true })
    if (mode === 'failure') await screen.findByText(/Couldn’t list memory snapshots/)
    else if (mode === 'empty') await screen.findByText(/No other Crew instance has synced/)
    else {
      const picker = await screen.findByRole('combobox', { name: /latest memory snapshot/ })
      expect(picker).toHaveValue('')
      await u.selectOptions(picker, await screen.findByRole('option', { name: /Previous Crew/ }))
      if (mode === 'clear') await u.selectOptions(picker, '')
    }
  }
  const launch = await screen.findByRole('button', { name: 'Launch' })
  await waitFor(() => expect(launch).toBeEnabled())
  await u.click(launch)
  expect(api.cloudLaunch).toHaveBeenCalledWith({
    provider_id: mode === 'registered' ? 'test-provider' : 'aws_ec2', region: 'us-east-1', profile: '',
    size_key: mode === 'registered' ? 'test-size' : 'balanced',
    ...(mode === 'select' ? { memory_source_instance_id: 'crew-source' } : {}),
  })
  expect(api.memoryCloudRestore).not.toHaveBeenCalled()
})
