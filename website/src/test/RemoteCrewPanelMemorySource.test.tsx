import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { registerRemoteProvisionerRenderer } from '../components/remoteProvisionerRenderers'
import { api } from '../api/client'
import { RemoteCrewPanel } from '../pages/settings/RemoteCrewPanel'
import { sourceLabels } from '../pages/settings/useLaunchMemorySource'
import { createConnectedTestStore, renderWithProviders } from './helpers'

vi.mock('../api/client', () => ({
  ApiError: class extends Error {}, isAuthExpiredError: () => false,
  api: {
    listInstances: vi.fn(async () => ({ active: true, instances: [] })),
    cloudLaunches: vi.fn(async () => ({ jobs: [] })),
    cloudProvisioners: vi.fn(async () => ({ provisioners: [{ id: 'aws_ec2', kind: 'aws_ec2', steps: [] }] })),
    cloudPreflight: vi.fn(async () => ({ reachable: true, account: 'test', ec2_reachable: true, cloudformation_reachable: true, ssm_reachable: true, session_manager_plugin: true })),
    cloudIdentity: vi.fn(async () => ({ identity: { account_type: 'BuilderId' }, suggested_target: { license: '', start_url: '', region: '' } })),
    cloudLaunch: vi.fn(() => new Promise(() => {})), memoryCloudRestoreInstances: vi.fn(),
  },
}))

const catalog = {
  instances: [{ id: 'crew-source', name: 'Previous Crew', synced_at: 1700000000 }],
  reason: '',
}
beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear(); sessionStorage.clear()
  // Reset, not only cleared: a one-shot answer a test did not use must not reach the next.
  vi.mocked(api.cloudProvisioners).mockReset().mockResolvedValue({ provisioners: [{ id: 'aws_ec2', kind: 'aws_ec2', steps: [] }] } as never)
  vi.mocked(api.memoryCloudRestoreInstances).mockReset().mockResolvedValue(catalog)
})

it.each(['skip', 'select', 'clear', 'empty', 'sync-off', 'policy', 'failure', 'registered'])('launch memory source: %s', async mode => {
  if (mode === 'registered') {
    registerRemoteProvisionerRenderer({ kind: 'test-memory-launch', component: ({ launch }) => (
      <button onClick={() => launch({ size_key: 'test-size' })}>Launch</button>
    ) })
    vi.mocked(api.cloudProvisioners).mockResolvedValueOnce({ provisioners: [{ id: 'test-provider', kind: 'test-memory-launch', label: 'Test provider', steps: [], posix_only: false }] })
  }
  if (mode === 'empty') vi.mocked(api.memoryCloudRestoreInstances).mockResolvedValue({ ...catalog, instances: [], reason: 'no_instances' })
  if (mode === 'sync-off') vi.mocked(api.memoryCloudRestoreInstances).mockResolvedValue({ instances: [], reason: 'sync_off' })
  if (mode === 'policy') vi.mocked(api.memoryCloudRestoreInstances).mockResolvedValue({ instances: [], reason: 'sync_forbidden' })
  if (mode === 'failure') vi.mocked(api.memoryCloudRestoreInstances).mockRejectedValueOnce(new Error('offline'))
  const u = userEvent.setup()
  renderWithProviders(<RemoteCrewPanel />, { store: createConnectedTestStore() })
  await u.click(await screen.findByRole('button', { name: 'Add Crew' }))
  await u.click(await screen.findByRole('button', { name: /Set up a new Crew/ }))
  expect(api.memoryCloudRestoreInstances).not.toHaveBeenCalled()
  if (mode === 'registered') {
    expect(screen.queryByRole('button', { name: /Choose a memory snapshot/ })).not.toBeInTheDocument()
  } else if (mode !== 'skip') {
    await u.click(await screen.findByRole('button', { name: /Choose a memory snapshot/ }))
    expect(api.memoryCloudRestoreInstances).toHaveBeenCalledWith()
    if (mode === 'failure') {
      const message = await screen.findByText(/Couldn’t list memory snapshots/)
      const notice = message.closest<HTMLElement>('[role="alert"]')
      expect(notice).not.toBeNull()
      await u.click(within(notice!).getByRole('button', { name: 'Try again' }))
      await screen.findByRole('combobox', { name: /latest memory snapshot/ })
    }
    else if (mode === 'empty') await screen.findByText(/No other Crew instance has synced/)
    else if (mode === 'sync-off') {
      // This Crew's own sync is off, the default: no source is offered and nothing is retried.
      await screen.findByText(/Memory sync to the Kiro account is off on this Crew/)
      expect(screen.queryByRole('combobox', { name: /latest memory snapshot/ })).not.toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Try again' })).not.toBeInTheDocument()
    }
    else if (mode === 'policy') {
      // The security policy forbids account memory: it is said as a policy, with nothing to retry.
      await screen.findByText("Your administrator's security policy turns this off. It can't be changed here.")
      expect(screen.queryByText(/Couldn’t list memory snapshots/)).not.toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Try again' })).not.toBeInTheDocument()
    }
    else {
      const picker = await screen.findByRole('combobox', { name: /latest memory snapshot/ })
      expect(picker).toHaveTextContent('Start without a snapshot')
      fireEvent.click(picker)
      fireEvent.click(await screen.findByRole('option', { name: /Previous Crew/ }))
      const once = 'The new Crew imports memory once. It recreates only crewmates with private memory in the snapshot and keeps its own default crewmate. Memory sync stays off until you turn it on there.'
      expect(await screen.findByText(once)).toBeInTheDocument()
      if (mode === 'clear') {
        fireEvent.click(picker)
        fireEvent.click(await screen.findByRole('option', { name: 'Start without a snapshot' }))
        await waitFor(() => expect(screen.queryByText(once)).not.toBeInTheDocument())
      }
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
})

const FIRST = '1'.repeat(32)
const SECOND = '2'.repeat(32)

it('tells two sources of one name apart by their instance ids, and launches the one picked', async () => {
  // Two homes on one machine: the same host name, synced within the same minute.
  vi.mocked(api.memoryCloudRestoreInstances).mockResolvedValue({
    instances: [
      { id: FIRST, name: 'dev-box', synced_at: 1700000000 },
      { id: SECOND, name: 'dev-box', synced_at: 1700000000 },
      { id: '3'.repeat(32), name: 'laptop', synced_at: 1700000000 },
    ],
    reason: '',
  })
  const u = userEvent.setup()
  renderWithProviders(<RemoteCrewPanel />, { store: createConnectedTestStore() })
  await u.click(await screen.findByRole('button', { name: 'Add Crew' }))
  await u.click(await screen.findByRole('button', { name: /Set up a new Crew/ }))
  await u.click(await screen.findByRole('button', { name: /Choose a memory snapshot/ }))
  fireEvent.click(await screen.findByRole('combobox', { name: /latest memory snapshot/ }))

  expect(await screen.findByRole('option', { name: /dev-box \(11111111\)/ })).toBeInTheDocument()
  // A name no other source has stays as it is.
  expect(screen.getByRole('option', { name: /^laptop(?! \()/ })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('option', { name: /dev-box \(22222222\)/ }))

  const launch = await screen.findByRole('button', { name: 'Launch' })
  await waitFor(() => expect(launch).toBeEnabled())
  await u.click(launch)
  expect(api.cloudLaunch).toHaveBeenCalledWith(expect.objectContaining({ memory_source_instance_id: SECOND }))
})

it('labels a source by its name, by its id when it has none, and by more of the id while labels are the same', () => {
  expect(sourceLabels([{ id: FIRST, name: 'dev-box' }, { id: SECOND, name: '' }])).toEqual(['dev-box', SECOND])
  expect(sourceLabels([{ id: FIRST, name: 'dev-box' }, { id: SECOND, name: 'dev-box' }]))
    .toEqual(['dev-box (11111111)', 'dev-box (22222222)'])
  const twin = `${FIRST.slice(0, 8)}${'9'.repeat(24)}`
  expect(sourceLabels([{ id: FIRST, name: 'dev-box' }, { id: twin, name: 'dev-box' }]))
    .toEqual([`dev-box (${FIRST})`, `dev-box (${twin})`])
})
