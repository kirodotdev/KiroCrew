/**
 * Delete on a crew Kiro Crew launched asks what to do with the crew's memory in
 * the Kiro account, as Remove does.
 *
 * Keeping is the default and sends no erase. Deleting has the crew delete its
 * memory first, to the end, and only then destroys the machine: the crew is the
 * only party that can delete its account memory. An erase that stops destroys
 * nothing and leaves the crew listed.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createConnectedTestStore, renderWithProviders } from './helpers'
import { RemoteCrewPanel } from '../pages/settings/RemoteCrewPanel'
import { __resetErrorJournalForTests } from '../utils/errorReport'
import { __resetInstanceFailuresForTests } from '../utils/instanceFailureReport'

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
      disconnectInstance: vi.fn(),
      removeInstance: vi.fn(),
      eraseInstanceMemory: vi.fn(),
      instanceStatus: vi.fn(),
      cloudLaunches: vi.fn(),
      cloudLaunchStatus: vi.fn(),
      cloudProvisioners: vi.fn(),
      cloudIdentity: vi.fn(),
      cloudStop: vi.fn(),
      cloudStart: vi.fn(),
      cloudDestroy: vi.fn(),
      viewerOwnerOk: vi.fn(),
      viewerOwnerOnlyActions: vi.fn(),
    },
  }
})
import { api } from '../api/client'

const NAME = 'Kiro Crew Cloud (kc-3f9a)'
const TAG = 'kc-3f9a'
const CREW = {
  id: 'kc1',
  name: NAME,
  connection_method: 'ssm' as const,
  ssm_target: 'i-0abc123456789def0',
  ssh_host: '',
  aws_profile: 'dev',
  aws_region: 'us-east-1',
  ssm_run_as: '',
  provisioner_id: 'aws_ec2',
  remote_port: 5476,
  local_port: 0,
  ttl: '20h',
  remote_bin: '',
  was_connected: true,
  cloud_stopped: false,
  status: { instance_id: 'kc1', state: 'connected' as const },
}
const DONE_JOB = {
  id: 'j-done', tag: TAG, instance_id: 'i-0abc123456789def0', profile: 'dev', region: 'us-east-1',
  provider_id: 'aws_ec2',
  size_key: 'balanced', status: 'done' as const, steps: [], signin: null, created_at: 0, updated_at: 0,
}

const answer = (state: 'done' | 'more' | 'stopped', deleted = 0, remaining = 0, reason = '') =>
  ({ state, deleted, remaining, reason })

const LEGEND = 'This crew’s memory in your Kiro account'
const KEEP = 'Keep its memory in my Kiro account'
const DELETE = 'Delete its memory from my Kiro account'
const NO_ACK = 'No deletions were confirmed. Check Kiro Files for any memory you still want to delete.'
const ACK = 'Some deletions were confirmed. Check Kiro Files for any memory you still want to delete.'
const DELETE_NOTE = 'Deleting this Crew permanently destroys its machine and local memory. Your choice only affects its memory records in your Kiro account. If you choose Delete, those records must be erased before the machine is destroyed.'
const REMOVE_NOTE_PART = /keeps its memory on its own machine/
const CONFIRM = `Confirm deleting “${NAME}”`
const RETRY = `Delete memory, then delete ${NAME}`

beforeEach(() => {
  vi.resetAllMocks()
  localStorage.clear()
  sessionStorage.clear()
  __resetErrorJournalForTests()
  __resetInstanceFailuresForTests()
  vi.mocked(api.listInstances).mockResolvedValue({ active: true, warm_set_cap: 5, instances: [CREW] } as never)
  vi.mocked(api.cloudLaunches).mockResolvedValue({ jobs: [DONE_JOB] } as never)
  vi.mocked(api.cloudLaunchStatus).mockResolvedValue(DONE_JOB as never)
  vi.mocked(api.cloudProvisioners).mockResolvedValue({ provisioners: [] })
  vi.mocked(api.cloudIdentity).mockResolvedValue({ identity: { account_type: 'BuilderId' }, suggested_target: { license: '', start_url: '', region: '' } } as never)
  vi.mocked(api.cloudDestroy).mockResolvedValue({ cleanup: 'pending' } as never)
  // The Crew's owner, unless a test says a teammate is looking.
  vi.mocked(api.viewerOwnerOk).mockResolvedValue(true)
  vi.mocked(api.viewerOwnerOnlyActions).mockResolvedValue(['account_memory.manage', 'remote_crew.delete'])
})

/** Render the panel and open the launched crew's Delete confirm step. */
async function openDelete() {
  const u = userEvent.setup()
  renderWithProviders(<RemoteCrewPanel />, { store: createConnectedTestStore() })
  const row = (await screen.findByText(NAME)).closest('[data-crew-id]') as HTMLElement
  await u.click(within(row).getByRole('button', { name: `Show details for ${NAME}` }))
  const arm = within(row).getByRole('button', { name: `Delete ${NAME}` })
  await waitFor(() => expect(arm).toBeEnabled())
  await u.click(arm)
  const group = await within(row).findByRole('radiogroup', { name: LEGEND })
  return { u, row, group }
}

const confirm = (u: ReturnType<typeof userEvent.setup>) =>
  u.click(screen.getByRole('button', { name: CONFIRM }))

/** The same button after an erase stopped with deleting still chosen. */
const retry = (u: ReturnType<typeof userEvent.setup>) =>
  u.click(screen.getByRole('button', { name: RETRY }))

const destroyed = () =>
  expect(api.cloudDestroy).toHaveBeenCalledWith(TAG, { profile: 'dev', region: 'us-east-1', instanceId: 'i-0abc123456789def0' })

describe('Delete on a launched crew asks what to do with its memory in the Kiro account', () => {
  it('keeps the memory by default and destroys the crew without an erase', async () => {
    const { u, group } = await openDelete()

    expect(within(group).getByRole('radio', { name: KEEP })).toBeChecked()
    expect(within(group).getByRole('radio', { name: DELETE })).not.toBeChecked()
    expect(screen.queryByText(DELETE_NOTE)).toBeNull()

    await confirm(u)

    await waitFor(destroyed)
    expect(api.eraseInstanceMemory).not.toHaveBeenCalled()
    expect(api.removeInstance).not.toHaveBeenCalled()
  })

  it('says the memory goes first, and not that the crew keeps a machine', async () => {
    const { u, group } = await openDelete()

    await u.click(within(group).getByRole('radio', { name: DELETE }))

    expect(screen.getByText(DELETE_NOTE)).toBeInTheDocument()
    expect(screen.queryByText(REMOVE_NOTE_PART)).toBeNull()
    expect(api.eraseInstanceMemory).not.toHaveBeenCalled()
    expect(api.cloudDestroy).not.toHaveBeenCalled()
  })

  it('deletes the memory step by step to the end, then destroys the crew', async () => {
    vi.mocked(api.eraseInstanceMemory)
      .mockResolvedValueOnce(answer('more', 50, 70))
      .mockResolvedValueOnce(answer('more', 50, 20))
      .mockResolvedValueOnce(answer('done', 20, 0))
    const { u, group } = await openDelete()
    await u.click(within(group).getByRole('radio', { name: DELETE }))

    await confirm(u)

    await waitFor(destroyed)
    expect(api.eraseInstanceMemory).toHaveBeenCalledTimes(3)
    // Asked of the crew's registration, not of its stack tag.
    expect(api.eraseInstanceMemory).toHaveBeenCalledWith('kc1')
    expect(Math.max(...vi.mocked(api.eraseInstanceMemory).mock.invocationCallOrder))
      .toBeLessThan(vi.mocked(api.cloudDestroy).mock.invocationCallOrder[0])
    expect(api.cloudDestroy).toHaveBeenCalledTimes(1)
  })

  it('destroys nothing while the crew is still deleting', async () => {
    let finish: (value: ReturnType<typeof answer>) => void = () => {}
    vi.mocked(api.eraseInstanceMemory).mockReturnValue(new Promise(resolve => { finish = resolve }) as never)
    const { u, group } = await openDelete()
    await u.click(within(group).getByRole('radio', { name: DELETE }))

    await confirm(u)

    expect(await screen.findByRole('status')).toHaveTextContent('Deleting its memory from your Kiro account…')
    expect(within(group).getByRole('radio', { name: KEEP })).toBeDisabled()
    expect(screen.getByRole('button', { name: CONFIRM })).toBeDisabled()
    expect(api.cloudDestroy).not.toHaveBeenCalled()

    finish(answer('done', 3, 0))
    await waitFor(destroyed)
  })

  it.each([
    ['unreachable', 'No reply from this crew'],
    ['sign_in', 'This crew is not signed in to Kiro'],
    ['sync_forbidden', 'This crew’s security policy does not allow memory in the Kiro account'],
    ['throttled', 'Could not confirm that deletion finished'],
  ])('keeps the crew and destroys nothing when the erase stops (%s)', async (reason, title) => {
    vi.mocked(api.eraseInstanceMemory).mockResolvedValue(answer('stopped', 0, 0, reason))
    const { u, row, group } = await openDelete()
    await u.click(within(group).getByRole('radio', { name: DELETE }))

    await confirm(u)

    expect(await within(row).findByText(title)).toBeInTheDocument()
    expect(within(row).getByText(NO_ACK)).toBeInTheDocument()
    expect(api.cloudDestroy).not.toHaveBeenCalled()
    // The confirm step is still open with deleting chosen: another click asks the crew
    // again, and a Delete that keeps the memory is the owner's own move to the keep option.
    expect(within(group).getByRole('radio', { name: DELETE })).toBeChecked()
    expect(within(group).getByRole('radio', { name: KEEP })).toBeEnabled()
    expect(screen.getByRole('button', { name: RETRY })).toBeEnabled()
    expect(screen.getByText(NAME)).toBeInTheDocument()
  })

  it('names both steps on the button while a stopped erase shows with deleting chosen', async () => {
    vi.mocked(api.eraseInstanceMemory).mockResolvedValue(answer('stopped', 0, 0, 'unreachable'))
    const { u, group } = await openDelete()
    await u.click(within(group).getByRole('radio', { name: DELETE }))
    // Deleting chosen and nothing failed yet: the ordinary label.
    expect(screen.getByRole('button', { name: CONFIRM })).toHaveTextContent(`Delete ${NAME}`)
    expect(screen.queryByRole('button', { name: RETRY })).toBeNull()

    await confirm(u)
    await screen.findByText(NO_ACK)

    // The accessible name and the text on the button are the same two steps.
    expect(screen.getByRole('button', { name: RETRY })).toHaveTextContent(RETRY)
    expect(screen.queryByRole('button', { name: CONFIRM })).toBeNull()

    await u.click(within(group).getByRole('radio', { name: KEEP }))

    expect(screen.getByRole('button', { name: CONFIRM })).toHaveTextContent(`Delete ${NAME}`)
    expect(screen.queryByRole('button', { name: RETRY })).toBeNull()
  })

  it('destroys nothing when a later step stops, and says some deletions were confirmed', async () => {
    vi.mocked(api.eraseInstanceMemory)
      .mockResolvedValueOnce(answer('more', 50, 70))
      .mockResolvedValueOnce(answer('stopped', 4, 0, 'unavailable'))
    const { u, group } = await openDelete()
    await u.click(within(group).getByRole('radio', { name: DELETE }))

    await confirm(u)

    expect(await screen.findByText(ACK)).toBeInTheDocument()
    expect(api.cloudDestroy).not.toHaveBeenCalled()
  })

  it('destroys nothing when the erase request itself fails', async () => {
    vi.mocked(api.eraseInstanceMemory).mockRejectedValue(new Error('network'))
    const { u, group } = await openDelete()
    await u.click(within(group).getByRole('radio', { name: DELETE }))

    await confirm(u)

    expect(await screen.findByText('No reply from this crew')).toBeInTheDocument()
    expect(api.cloudDestroy).not.toHaveBeenCalled()
  })

  it('asks the crew again when the owner confirms Delete after a failure', async () => {
    vi.mocked(api.eraseInstanceMemory)
      .mockResolvedValueOnce(answer('stopped', 0, 0, 'unreachable'))
      .mockResolvedValueOnce(answer('done', 7, 0))
    const { u, group } = await openDelete()
    await u.click(within(group).getByRole('radio', { name: DELETE }))
    await confirm(u)
    await screen.findByText(NO_ACK)
    expect(api.cloudDestroy).not.toHaveBeenCalled()

    await retry(u)

    await waitFor(destroyed)
    expect(api.eraseInstanceMemory).toHaveBeenCalledTimes(2)
  })

  it('never destroys the crew on a retry that stops again', async () => {
    vi.mocked(api.eraseInstanceMemory).mockResolvedValue(answer('stopped', 0, 0, 'unreachable'))
    const { u, group } = await openDelete()
    await u.click(within(group).getByRole('radio', { name: DELETE }))
    await confirm(u)
    await screen.findByText(NO_ACK)

    await retry(u)

    await waitFor(() => expect(api.eraseInstanceMemory).toHaveBeenCalledTimes(2))
    await screen.findByText(NO_ACK)
    expect(api.cloudDestroy).not.toHaveBeenCalled()
  })

  it('destroys the crew without another erase only once the owner chooses keeping', async () => {
    vi.mocked(api.eraseInstanceMemory).mockResolvedValue(answer('stopped', 0, 0, 'unreachable'))
    const { u, group } = await openDelete()
    await u.click(within(group).getByRole('radio', { name: DELETE }))
    await confirm(u)
    await screen.findByText(NO_ACK)

    await u.click(within(group).getByRole('radio', { name: KEEP }))
    await confirm(u)

    await waitFor(destroyed)
    expect(api.eraseInstanceMemory).toHaveBeenCalledTimes(1)
  })

  it('starts from keeping again each time the confirm step opens', async () => {
    const { u, row, group } = await openDelete()
    await u.click(within(group).getByRole('radio', { name: DELETE }))
    await u.click(within(row).getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('radiogroup')).toBeNull()

    await u.click(within(row).getByRole('button', { name: `Delete ${NAME}` }))

    const again = await within(row).findByRole('radiogroup', { name: LEGEND })
    expect(within(again).getByRole('radio', { name: KEEP })).toBeChecked()
  })
})

describe('a launched crew that cannot be reached', () => {
  it('offers the choice on a stopped crew, and a delete that gets no reply destroys nothing', async () => {
    const stopped = {
      ...CREW,
      cloud_stopped: true,
      status: { instance_id: 'kc1', state: 'error' as const, error: 'TargetNotConnected' },
    }
    vi.mocked(api.listInstances).mockResolvedValue({ active: true, warm_set_cap: 5, instances: [stopped] } as never)
    // What the gateway answers for a crew it has no connection to.
    vi.mocked(api.eraseInstanceMemory).mockResolvedValue(answer('stopped', 0, 0, 'unreachable'))
    const { u, row, group } = await openDelete()
    expect(within(group).getByRole('radio', { name: DELETE })).toBeEnabled()
    await u.click(within(group).getByRole('radio', { name: DELETE }))

    await confirm(u)

    expect(await within(row).findByText('No reply from this crew')).toBeInTheDocument()
    expect(within(row).getByText(NO_ACK)).toBeInTheDocument()
    expect(api.cloudDestroy).not.toHaveBeenCalled()

    // Keeping is still available as the owner's own choice: that Delete asks for no erase.
    await u.click(within(group).getByRole('radio', { name: KEEP }))
    await confirm(u)
    await waitFor(destroyed)
    expect(api.eraseInstanceMemory).toHaveBeenCalledTimes(1)
  })
})

describe('a Shared Crew teammate cannot delete the owner’s account memory on Delete', () => {
  it('holds the choice at keeping, says why, and asks for no erase', async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    // Delete itself is open to this viewer here, so the memory choice is what is tested.
    vi.mocked(api.viewerOwnerOnlyActions).mockResolvedValue(['account_memory.manage'])
    const { u, group } = await openDelete()

    await waitFor(() => expect(within(group).getByRole('radio', { name: DELETE })).toBeDisabled())
    expect(within(group).getByRole('radio', { name: KEEP })).toBeChecked()
    expect(screen.getByTestId('remove-memory-owner-only')).toHaveTextContent('Only this Crew\'s owner can change this.')
    await u.click(within(group).getByRole('radio', { name: DELETE }))
    expect(screen.queryByText(DELETE_NOTE)).toBeNull()

    await confirm(u)

    await waitFor(destroyed)
    expect(api.eraseInstanceMemory).not.toHaveBeenCalled()
  })
})

describe('Remove on a crew added by hand is unchanged', () => {
  it('still says the crew keeps its memory on its own machine', async () => {
    const byHand = {
      ...CREW, id: 'm1', name: 'dev-box-1', connection_method: 'ssh' as const, ssm_target: '',
      ssh_host: 'dev-box-1', provisioner_id: undefined, status: { instance_id: 'm1', state: 'connected' as const },
    }
    vi.mocked(api.listInstances).mockResolvedValue({ active: true, warm_set_cap: 5, instances: [byHand, CREW] } as never)
    const u = userEvent.setup()
    renderWithProviders(<RemoteCrewPanel />, { store: createConnectedTestStore() })
    const hand = (await screen.findByText('dev-box-1')).closest('[data-crew-id]') as HTMLElement
    const cloud = (await screen.findByText(NAME)).closest('[data-crew-id]') as HTMLElement
    await u.click(within(hand).getByRole('button', { name: 'Show details for dev-box-1' }))
    await u.click(within(cloud).getByRole('button', { name: `Show details for ${NAME}` }))

    // Both confirm steps open at once: each row has its own choice.
    await u.click(within(hand).getByRole('button', { name: /Remove dev-box-1/ }))
    await u.click(within(cloud).getByRole('button', { name: `Delete ${NAME}` }))
    await u.click(within(within(hand).getByRole('radiogroup', { name: LEGEND })).getByRole('radio', { name: DELETE }))

    expect(within(hand).getByText(REMOVE_NOTE_PART)).toBeInTheDocument()
    expect(within(within(cloud).getByRole('radiogroup', { name: LEGEND })).getByRole('radio', { name: KEEP })).toBeChecked()
    expect(screen.queryByText(DELETE_NOTE)).toBeNull()
  })
})
