/**
 * Remove's choice about a crew's memory in the Kiro account.
 *
 * Keeping is the default and sends no erase. Deleting asks the crew, step by
 * step, before the row is removed; a step that stops keeps the row, says what is
 * still in the account, and leaves Remove for the owner to press again.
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
const STILL_THERE = /Nothing was deleted\. Its memory is still in your Kiro account, and you can delete it in Kiro Files\./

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
  u.click(screen.getByRole('button', { name: /Remove dev-box-1/ }))

describe('Remove asks what to do with the crew’s memory in the Kiro account', () => {
  it('keeps the memory by default and sends no erase', async () => {
    const { u, group } = await openRemove()

    expect(within(group).getByRole('radio', { name: KEEP })).toBeChecked()
    expect(within(group).getByRole('radio', { name: DELETE })).not.toBeChecked()
    // The consequence of deleting is shown only once deleting is chosen.
    expect(screen.queryByText(/also deletes this memory from its own machine/)).toBeNull()

    await confirm(u)

    await waitFor(() => expect(api.removeInstance).toHaveBeenCalledWith('m1'))
    expect(api.eraseInstanceMemory).not.toHaveBeenCalled()
  })

  it('says what a crew that keeps running does, once deleting is chosen', async () => {
    const { u, group } = await openRemove()

    await u.click(within(group).getByRole('radio', { name: DELETE }))

    expect(screen.getByText(
      'This cannot be undone. A crew that is still running also deletes this memory from its own machine the next time it syncs, as it does for any memory deleted in the Kiro account.',
    )).toBeInTheDocument()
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
    ['unreachable', 'This crew could not be reached'],
    ['sign_in', 'This crew is not signed in to Kiro'],
    ['sync_forbidden', 'This crew’s security policy does not allow memory in the Kiro account'],
    ['throttled', 'This crew could not delete its memory'],
  ])('keeps the crew and says the memory is still in the account when the erase stops (%s)', async (reason, title) => {
    vi.mocked(api.eraseInstanceMemory).mockResolvedValue(answer('stopped', 0, 0, reason))
    const { u, group } = await openRemove()
    await u.click(within(group).getByRole('radio', { name: DELETE }))

    await confirm(u)

    expect(await screen.findByText(title)).toBeInTheDocument()
    expect(screen.getByText(STILL_THERE)).toBeInTheDocument()
    expect(api.removeInstance).not.toHaveBeenCalled()
    expect(api.disconnectInstance).not.toHaveBeenCalled()
    // Back to keeping: Remove is still offered and waits for another click.
    expect(within(group).getByRole('radio', { name: KEEP })).toBeChecked()
    expect(screen.getByRole('button', { name: /Remove dev-box-1/ })).toBeEnabled()
  })

  it('removes the crew without another erase when the owner confirms after a failure', async () => {
    vi.mocked(api.eraseInstanceMemory).mockResolvedValue(answer('stopped', 0, 0, 'unreachable'))
    const { u, group } = await openRemove()
    await u.click(within(group).getByRole('radio', { name: DELETE }))
    await confirm(u)
    await screen.findByText(STILL_THERE)

    await confirm(u)

    await waitFor(() => expect(api.removeInstance).toHaveBeenCalledWith('m1'))
    expect(api.eraseInstanceMemory).toHaveBeenCalledTimes(1)
  })

  it('says only part was deleted when a later step stops', async () => {
    vi.mocked(api.eraseInstanceMemory)
      .mockResolvedValueOnce(answer('more', 50, 70))
      .mockResolvedValueOnce(answer('stopped', 4, 0, 'throttled'))
    const { u, group } = await openRemove()
    await u.click(within(group).getByRole('radio', { name: DELETE }))

    await confirm(u)

    expect(await screen.findByText(
      'Only part was deleted. The rest of its memory is still in your Kiro account, and you can delete it in Kiro Files.',
    )).toBeInTheDocument()
    expect(screen.queryByText(STILL_THERE)).toBeNull()
    expect(api.removeInstance).not.toHaveBeenCalled()
  })

  it('treats a request that fails as a crew that could not be reached', async () => {
    vi.mocked(api.eraseInstanceMemory).mockRejectedValue(new Error('network'))
    const { u, group } = await openRemove()
    await u.click(within(group).getByRole('radio', { name: DELETE }))

    await confirm(u)

    expect(await screen.findByText('This crew could not be reached')).toBeInTheDocument()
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

describe('eraseCrewMemory ends', () => {
  it('stops when a step leaves no fewer memories than the one before it', async () => {
    vi.mocked(api.eraseInstanceMemory).mockResolvedValue(answer('more', 50, 70))

    const stopped = await eraseCrewMemory('m1').catch((e: unknown) => e)

    expect(stopped).toBeInstanceOf(EraseStopped)
    expect((stopped as EraseStopped).failure).toEqual({ reason: 'unavailable', deleted: 100 })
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
