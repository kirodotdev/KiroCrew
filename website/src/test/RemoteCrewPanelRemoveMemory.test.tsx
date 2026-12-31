/**
 * Remove's choice about a crew's memory in the Kiro account.
 *
 * Keeping is the default and sends no erase. Deleting asks the crew, step by
 * step, before the row is removed; a step that stops keeps the row, says which deletions
 * were confirmed, and leaves deleting chosen, so pressing Remove again asks the crew again.
 * While that failure shows with deleting chosen, the button names both steps in order.
 * Removing without deleting takes the owner's own move to the keep option.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createConnectedTestStore, renderWithProviders } from './helpers'
import { RemoteCrewPanel } from '../pages/settings/RemoteCrewPanel'
import { MAX_ERASE_STEPS, EraseStopped, eraseCrewMemory } from '../pages/settings/RemoteCrewPanelRemoveMemory'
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
      cloudProvisioners: vi.fn(),
      viewerOwnerOk: vi.fn(),
      viewerOwnerOnlyActions: vi.fn(),
    },
  }
})
import { api } from '../api/client'

const CREW = {
  id: 'm1',
  name: 'dev-box-1',
  connection_method: 'ssh' as const,
  ssm_target: '',
  ssh_host: 'dev-box-1',
  aws_profile: '',
  aws_region: '',
  ssm_run_as: '',
  remote_port: 5476,
  local_port: 0,
  ttl: '20h',
  remote_bin: '',
  was_connected: true,
  status: { instance_id: 'm1', state: 'connected' as const },
}

const answer = (state: 'done' | 'more' | 'stopped', deleted = 0, remaining = 0, reason = '') =>
  ({ state, deleted, remaining, reason })

const KEEP = 'Keep its memory in my Kiro account'
const DELETE = 'Delete its memory from my Kiro account'
const NO_ACK = 'No deletions were confirmed. Check Kiro Files for any memory you still want to delete.'
const ACK = 'Some deletions were confirmed. Check Kiro Files for any memory you still want to delete.'
const REMOVE = 'Remove dev-box-1'
const RETRY = 'Delete memory, then remove dev-box-1'
const DELETE_NOTE = 'Deletion is permanent. Only the copy in your Kiro account is deleted. The crew keeps its memory on its own machine and does not send those memories to the account again.'

beforeEach(() => {
  vi.resetAllMocks()
  localStorage.clear()
  sessionStorage.clear()
  __resetErrorJournalForTests()
  __resetInstanceFailuresForTests()
  vi.mocked(api.listInstances).mockResolvedValue({ active: true, warm_set_cap: 5, instances: [CREW] } as never)
  vi.mocked(api.cloudLaunches).mockResolvedValue({ jobs: [] } as never)
  vi.mocked(api.cloudProvisioners).mockResolvedValue({ provisioners: [] })
  vi.mocked(api.disconnectInstance).mockResolvedValue({} as never)
  vi.mocked(api.removeInstance).mockResolvedValue({} as never)
  // The Crew's owner, unless a test says a teammate is looking.
  vi.mocked(api.viewerOwnerOk).mockResolvedValue(true)
  vi.mocked(api.viewerOwnerOnlyActions).mockResolvedValue(['account_memory.manage'])
})

/** Render the panel and open the crew's Remove confirm step. */
async function openRemove() {
  const u = userEvent.setup()
  renderWithProviders(<RemoteCrewPanel />, { store: createConnectedTestStore() })
  await screen.findByText('dev-box-1')
  const toggle = await screen.findByRole('button', { name: /details for/i })
  if (toggle.getAttribute('aria-expanded') !== 'true') await u.click(toggle)
  await u.click(await screen.findByRole('button', { name: /Remove dev-box-1/ }))
  const group = await screen.findByRole('radiogroup', { name: 'This crew’s memory in your Kiro account' })
  return { u, group }
}

const confirm = (u: ReturnType<typeof userEvent.setup>) =>
  u.click(screen.getByRole('button', { name: REMOVE }))

/** The same button after an erase stopped with deleting still chosen. */
const retry = (u: ReturnType<typeof userEvent.setup>) =>
  u.click(screen.getByRole('button', { name: RETRY }))

describe('Remove asks what to do with the crew’s memory in the Kiro account', () => {
  it('keeps the memory by default and sends no erase', async () => {
    const { u, group } = await openRemove()

    expect(within(group).getByRole('radio', { name: KEEP })).toBeChecked()
    expect(within(group).getByRole('radio', { name: DELETE })).not.toBeChecked()
    // The consequence of deleting is shown only once deleting is chosen.
    expect(screen.queryByText(DELETE_NOTE)).toBeNull()

    await confirm(u)

    await waitFor(() => expect(api.removeInstance).toHaveBeenCalledWith('m1'))
    expect(api.eraseInstanceMemory).not.toHaveBeenCalled()
  })

  it('says what a crew that keeps running does, once deleting is chosen', async () => {
    const { u, group } = await openRemove()

    await u.click(within(group).getByRole('radio', { name: DELETE }))

    expect(screen.getByText(DELETE_NOTE)).toBeInTheDocument()
    expect(api.eraseInstanceMemory).not.toHaveBeenCalled()
  })

  it('deletes step by step, then disconnects and removes the crew', async () => {
    vi.mocked(api.eraseInstanceMemory)
      .mockResolvedValueOnce(answer('more', 50, 70))
      .mockResolvedValueOnce(answer('more', 50, 20))
      .mockResolvedValueOnce(answer('done', 20, 0))
    const { u, group } = await openRemove()
    await u.click(within(group).getByRole('radio', { name: DELETE }))

    await confirm(u)

    await waitFor(() => expect(api.removeInstance).toHaveBeenCalledWith('m1'))
    expect(api.eraseInstanceMemory).toHaveBeenCalledTimes(3)
    expect(api.eraseInstanceMemory).toHaveBeenCalledWith('m1')
    // The crew is asked over its connection, so the erase comes before the disconnect.
    const order = (fn: unknown) => vi.mocked(fn as typeof api.removeInstance).mock.invocationCallOrder[0]
    expect(Math.max(...vi.mocked(api.eraseInstanceMemory).mock.invocationCallOrder)).toBeLessThan(order(api.disconnectInstance))
    expect(order(api.disconnectInstance)).toBeLessThan(order(api.removeInstance))
  })

  it('shows a pending state and locks the choice while the crew deletes', async () => {
    let finish: (value: ReturnType<typeof answer>) => void = () => {}
    vi.mocked(api.eraseInstanceMemory).mockReturnValue(new Promise(resolve => { finish = resolve }) as never)
    const { u, group } = await openRemove()
    await u.click(within(group).getByRole('radio', { name: DELETE }))

    await confirm(u)

    expect(await screen.findByRole('status')).toHaveTextContent('Deleting its memory from your Kiro account…')
    expect(within(group).getByRole('radio', { name: KEEP })).toBeDisabled()
    expect(api.removeInstance).not.toHaveBeenCalled()

    finish(answer('done', 3, 0))
    await waitFor(() => expect(api.removeInstance).toHaveBeenCalledWith('m1'))
  })

  it.each([
    ['unreachable', 'No reply from this crew'],
    ['sign_in', 'This crew is not signed in to Kiro'],
    ['sync_forbidden', 'This crew’s security policy does not allow memory in the Kiro account'],
    ['shared_crew', 'This crew is a Shared Crew and cannot delete memory from the Kiro account'],
    ['throttled', 'Could not confirm that deletion finished'],
  ])('keeps the crew and reports no confirmed deletions when the erase stops (%s)', async (reason, title) => {
    vi.mocked(api.eraseInstanceMemory).mockResolvedValue(answer('stopped', 0, 0, reason))
    const { u, group } = await openRemove()
    await u.click(within(group).getByRole('radio', { name: DELETE }))

    await confirm(u)

    expect(await screen.findByText(title)).toBeInTheDocument()
    expect(screen.getByText(NO_ACK)).toBeInTheDocument()
    expect(api.removeInstance).not.toHaveBeenCalled()
    expect(api.disconnectInstance).not.toHaveBeenCalled()
    // Deleting stays chosen: Remove is still offered, and another click asks the crew again.
    expect(within(group).getByRole('radio', { name: DELETE })).toBeChecked()
    expect(within(group).getByRole('radio', { name: KEEP })).toBeEnabled()
    expect(screen.getByRole('button', { name: RETRY })).toBeEnabled()
  })

  it('names both steps on the button while a stopped erase shows with deleting chosen', async () => {
    vi.mocked(api.eraseInstanceMemory).mockResolvedValue(answer('stopped', 0, 0, 'unreachable'))
    const { u, group } = await openRemove()
    await u.click(within(group).getByRole('radio', { name: DELETE }))
    // Deleting chosen and nothing failed yet: the ordinary label.
    expect(screen.getByRole('button', { name: REMOVE })).toHaveTextContent(REMOVE)
    expect(screen.queryByRole('button', { name: RETRY })).toBeNull()

    await confirm(u)
    await screen.findByText(NO_ACK)

    // The accessible name and the text on the button are the same two steps.
    expect(screen.getByRole('button', { name: RETRY })).toHaveTextContent(RETRY)
    expect(screen.queryByRole('button', { name: REMOVE })).toBeNull()

    await u.click(within(group).getByRole('radio', { name: KEEP }))

    expect(screen.getByRole('button', { name: REMOVE })).toHaveTextContent(REMOVE)
    expect(screen.queryByRole('button', { name: RETRY })).toBeNull()
  })

  it('asks the crew again when the owner presses Remove after a failure', async () => {
    vi.mocked(api.eraseInstanceMemory)
      .mockResolvedValueOnce(answer('stopped', 0, 0, 'unreachable'))
      .mockResolvedValueOnce(answer('done', 7, 0))
    const { u, group } = await openRemove()
    await u.click(within(group).getByRole('radio', { name: DELETE }))
    await confirm(u)
    await screen.findByText(NO_ACK)
    expect(api.removeInstance).not.toHaveBeenCalled()

    await retry(u)

    await waitFor(() => expect(api.removeInstance).toHaveBeenCalledWith('m1'))
    expect(api.eraseInstanceMemory).toHaveBeenCalledTimes(2)
  })

  it('never removes the crew on a retry that stops again', async () => {
    vi.mocked(api.eraseInstanceMemory).mockResolvedValue(answer('stopped', 0, 0, 'unreachable'))
    const { u, group } = await openRemove()
    await u.click(within(group).getByRole('radio', { name: DELETE }))
    await confirm(u)
    await screen.findByText(NO_ACK)

    await retry(u)

    await waitFor(() => expect(api.eraseInstanceMemory).toHaveBeenCalledTimes(2))
    await screen.findByText(NO_ACK)
    expect(api.removeInstance).not.toHaveBeenCalled()
    expect(api.disconnectInstance).not.toHaveBeenCalled()
  })

  it('removes the crew without another erase only once the owner chooses keeping', async () => {
    vi.mocked(api.eraseInstanceMemory).mockResolvedValue(answer('stopped', 0, 0, 'unreachable'))
    const { u, group } = await openRemove()
    await u.click(within(group).getByRole('radio', { name: DELETE }))
    await confirm(u)
    await screen.findByText(NO_ACK)

    await u.click(within(group).getByRole('radio', { name: KEEP }))
    await confirm(u)

    await waitFor(() => expect(api.removeInstance).toHaveBeenCalledWith('m1'))
    expect(api.eraseInstanceMemory).toHaveBeenCalledTimes(1)
  })

  it('reports acknowledged deletions when a later step stops', async () => {
    vi.mocked(api.eraseInstanceMemory)
      .mockResolvedValueOnce(answer('more', 50, 70))
      .mockResolvedValueOnce(answer('stopped', 4, 0, 'unavailable'))
    const { u, group } = await openRemove()
    await u.click(within(group).getByRole('radio', { name: DELETE }))

    await confirm(u)

    expect(await screen.findByText(ACK)).toBeInTheDocument()
    expect(screen.queryByText(NO_ACK)).toBeNull()
    expect(api.removeInstance).not.toHaveBeenCalled()
  })

  it.each([
    ['lost reply', false], ['lost reply', true],
    ['unavailable', false], ['unavailable', true],
  ] as const)('reports only confirmed deletions on %s (prior acknowledgments: %s)', async (reason, prior) => {
    const erase = vi.mocked(api.eraseInstanceMemory)
    if (prior) erase.mockResolvedValueOnce(answer('more', 50, 1))
    if (reason === 'lost reply') erase.mockRejectedValueOnce(new Error('network'))
    else erase.mockResolvedValueOnce(answer('stopped', 0, 0, 'unavailable'))
    const { u, group } = await openRemove()
    await u.click(within(group).getByRole('radio', { name: DELETE }))

    await confirm(u)

    expect(await screen.findByText(prior ? ACK : NO_ACK)).toBeInTheDocument()
    expect(within(group).getByRole('radio', { name: DELETE })).toBeChecked()
    expect(api.disconnectInstance).not.toHaveBeenCalled()
    expect(api.removeInstance).not.toHaveBeenCalled()
  })

  it('starts from keeping again each time the confirm step opens', async () => {
    const { u, group } = await openRemove()
    await u.click(within(group).getByRole('radio', { name: DELETE }))
    await u.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('radiogroup')).toBeNull()

    await u.click(await screen.findByRole('button', { name: /Remove dev-box-1/ }))

    const again = await screen.findByRole('radiogroup', { name: 'This crew’s memory in your Kiro account' })
    expect(within(again).getByRole('radio', { name: KEEP })).toBeChecked()
  })
})

describe('a Shared Crew teammate cannot delete the owner’s account memory', () => {
  it('holds the choice at keeping, says why, and asks for no erase', async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    const { u, group } = await openRemove()

    await waitFor(() => expect(within(group).getByRole('radio', { name: DELETE })).toBeDisabled())
    expect(within(group).getByRole('radio', { name: KEEP })).toBeChecked()
    expect(screen.getByTestId('remove-memory-owner-only')).toHaveTextContent('Only this Crew\'s owner can change this.')
    await u.click(within(group).getByRole('radio', { name: DELETE }))
    expect(screen.queryByText(DELETE_NOTE)).toBeNull()

    await confirm(u)

    await waitFor(() => expect(api.removeInstance).toHaveBeenCalledWith('m1'))
    expect(api.eraseInstanceMemory).not.toHaveBeenCalled()
  })

  it('leaves the choice to a teammate once the gateway no longer keeps it for the owner', async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.viewerOwnerOnlyActions).mockResolvedValue([])
    const { group } = await openRemove()

    await waitFor(() => expect(within(group).getByRole('radio', { name: DELETE })).toBeEnabled())
    expect(screen.queryByTestId('remove-memory-owner-only')).toBeNull()
  })
})

describe('eraseCrewMemory ends', () => {
  it('goes on while each step deletes, though the memories a step lists do not fall', async () => {
    // A step lists one page and deletes half of it: a large account answers the same count each time.
    vi.mocked(api.eraseInstanceMemory)
      .mockResolvedValueOnce(answer('more', 50, 50))
      .mockResolvedValueOnce(answer('more', 50, 50))
      .mockResolvedValueOnce(answer('more', 50, 50))
      .mockResolvedValueOnce(answer('done', 20, 0))

    await expect(eraseCrewMemory('m1')).resolves.toBeUndefined()
    expect(api.eraseInstanceMemory).toHaveBeenCalledTimes(4)
  })

  it('stops when a step that says more is left deleted nothing', async () => {
    vi.mocked(api.eraseInstanceMemory)
      .mockResolvedValueOnce(answer('more', 50, 70))
      .mockResolvedValue(answer('more', 0, 70))

    const stopped = await eraseCrewMemory('m1').catch((e: unknown) => e)

    expect(stopped).toBeInstanceOf(EraseStopped)
    expect((stopped as EraseStopped).failure).toEqual({ reason: 'unavailable', deleted: 50 })
    expect(api.eraseInstanceMemory).toHaveBeenCalledTimes(2)
  })

  it('never asks for more than its step limit', async () => {
    let left = MAX_ERASE_STEPS + 10
    vi.mocked(api.eraseInstanceMemory).mockImplementation(async () => answer('more', 1, --left))

    const stopped = await eraseCrewMemory('m1').catch((e: unknown) => e)

    expect(stopped).toBeInstanceOf(EraseStopped)
    expect(api.eraseInstanceMemory).toHaveBeenCalledTimes(MAX_ERASE_STEPS)
  })
})
