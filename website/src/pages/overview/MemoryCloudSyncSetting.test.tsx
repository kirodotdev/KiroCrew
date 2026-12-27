import { act, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { renderWithProviders } from '../../test/helpers'
import MemoryCloudSyncSetting, { MEMORY_CLOUD_SYNC_KEY, memoryCloudSyncPolicy } from './MemoryCloudSyncSetting'
import { ApiError } from '../../api/apiError'

const { api } = vi.hoisted(() => ({
  api: {
    kirocrewConfig: vi.fn(),
    dashboardConfig: vi.fn(),
    patchConfig: vi.fn(),
    memoryCloudSyncHeld: vi.fn(),
    applyMemoryCloudSyncHeld: vi.fn(),
    // ThemeProvider in the shared wrapper reads these on mount.
    themes: vi.fn(),
    themeDetail: vi.fn(),
    themeBoot: vi.fn(),
  },
}))
vi.mock('../../api/client', () => ({ api }))

const LABEL = 'Sync memory to the Kiro account'
const HELP = 'On: this Crew’s saved memory is copied to your Kiro account. Off: nothing is sent to the account or fetched from it. What is already there stays until you delete it in Kiro Files.'
const POLICY_LINE = "Your administrator's security policy turns this off. It can't be changed here."

beforeEach(() => {
  vi.resetAllMocks()
  api.themes.mockResolvedValue({ themes: [] })
  api.themeDetail.mockResolvedValue({})
  api.themeBoot.mockResolvedValue({})
  api.dashboardConfig.mockResolvedValue({ memory_cloud_sync_permitted: true })
  api.patchConfig.mockResolvedValue({ ok: true })
  api.memoryCloudSyncHeld.mockResolvedValue({ removals: 0, deletions: 0, batch: '', source: '' })
})

const theSwitch = () => screen.getByRole('switch', { name: LABEL })
// The switch stays focusable when it cannot be pressed, so it says so with
// `aria-disabled` rather than the `disabled` attribute.
const pressable = () => theSwitch().getAttribute('aria-disabled') !== 'true'

async function shown(config: unknown) {
  api.kirocrewConfig.mockResolvedValue(config)
  renderWithProviders(<MemoryCloudSyncSetting />)
  await waitFor(() => expect(pressable()).toBe(true))
}

describe('MemoryCloudSyncSetting', () => {
  it.each([
    ['on when it is saved on', { memory: { cloud_sync_enabled: true } }, 'true'],
    ['off when nothing is saved, the gateway’s default', { memory: {} }, 'false'],
    ['off when it is saved off', { memory: { cloud_sync_enabled: false } }, 'false'],
  ])('shows %s', async (_case, config, checked) => {
    await shown(config)

    expect(theSwitch()).toHaveAttribute('aria-checked', checked)
  })

  it('is named by its label and described by what on and off do', async () => {
    await shown({ memory: { cloud_sync_enabled: true } })

    expect(theSwitch()).toHaveAccessibleName(LABEL)
    expect(theSwitch()).toHaveAccessibleDescription(HELP)
    expect(screen.queryByText('Disabled by policy')).not.toBeInTheDocument()
  })

  it.each([
    ['off', { memory: { cloud_sync_enabled: true } }, false],
    ['on', { memory: { cloud_sync_enabled: false } }, true],
  ])('turns sync %s through the config PATCH for this key alone, and shows the answer', async (_case, config, next) => {
    await shown(config)
    api.kirocrewConfig.mockResolvedValue({ memory: { cloud_sync_enabled: next } })

    await userEvent.click(theSwitch())

    expect(api.patchConfig).toHaveBeenCalledTimes(1)
    expect(api.patchConfig).toHaveBeenCalledWith(MEMORY_CLOUD_SYNC_KEY, next)
    expect(MEMORY_CLOUD_SYNC_KEY).toBe('memory.cloud_sync_enabled')
    await waitFor(() => expect(theSwitch()).toHaveAttribute('aria-checked', String(next)))
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('is off and disabled with the reason under a policy that forbids sync, and sends nothing', async () => {
    api.dashboardConfig.mockResolvedValue({ memory_cloud_sync_permitted: false })
    api.kirocrewConfig.mockResolvedValue({ memory: { cloud_sync_enabled: true } })
    renderWithProviders(<MemoryCloudSyncSetting />)

    expect(await screen.findByText('Disabled by policy')).toBeInTheDocument()
    expect(pressable()).toBe(false)
    expect(theSwitch()).toHaveAttribute('aria-checked', 'false')
    expect(theSwitch()).toHaveAccessibleDescription(POLICY_LINE)
    expect(screen.queryByText(HELP)).not.toBeInTheDocument()

    await userEvent.click(theSwitch())
    await userEvent.click(screen.getByText(LABEL))

    expect(api.patchConfig).not.toHaveBeenCalled()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it.each([
    ['forbids', false],
    ['permits', true],
  ])('is disabled and busy with its ordinary description until the policy answers, then %s: no write before the answer', async (_case, permitted) => {
    let answer: (value: unknown) => void = () => {}
    api.dashboardConfig.mockReturnValue(new Promise(resolve => { answer = resolve }))
    api.kirocrewConfig.mockResolvedValue({ memory: { cloud_sync_enabled: false } })
    renderWithProviders(<MemoryCloudSyncSetting />)
    await waitFor(() => expect(api.kirocrewConfig).toHaveBeenCalled())
    // The setting itself has answered; only the policy is outstanding.
    await act(async () => { await api.kirocrewConfig.mock.results[0]?.value })

    expect(pressable()).toBe(false)
    expect(theSwitch()).toHaveAttribute('aria-busy', 'true')
    expect(theSwitch()).toHaveAttribute('aria-checked', 'false')
    expect(theSwitch()).toHaveAccessibleDescription(HELP)
    expect(screen.queryByText('Disabled by policy')).not.toBeInTheDocument()
    expect(screen.queryByText(POLICY_LINE)).not.toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    await userEvent.click(theSwitch())
    await userEvent.click(screen.getByText(LABEL))
    expect(api.patchConfig).not.toHaveBeenCalled()

    await act(async () => { answer({ memory_cloud_sync_permitted: permitted }) })

    await waitFor(() => expect(theSwitch()).not.toHaveAttribute('aria-busy'))
    expect(pressable()).toBe(permitted)
    expect(screen.queryByText('Disabled by policy')).toEqual(permitted ? null : expect.anything())
    await userEvent.click(theSwitch())
    expect(api.patchConfig.mock.calls).toEqual(permitted ? [[MEMORY_CLOUD_SYNC_KEY, true]] : [])
  })

  it.each([
    ['a failed policy read', null, 'gateway down'],
    ['an answer that names no policy', {}, 'Unexpected server response'],
  ])('stays disabled on %s, says why, and Retry asks again', async (_case, answer, why) => {
    if (answer) api.dashboardConfig.mockResolvedValueOnce(answer)
    else api.dashboardConfig.mockRejectedValueOnce(new Error('gateway down'))
    api.kirocrewConfig.mockResolvedValue({ memory: { cloud_sync_enabled: false } })
    renderWithProviders(<MemoryCloudSyncSetting />)

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('Could not load the memory settings')
    expect(alert).toHaveTextContent(why)
    expect(pressable()).toBe(false)
    expect(theSwitch()).not.toHaveAttribute('aria-busy')
    expect(screen.queryByText('Disabled by policy')).not.toBeInTheDocument()
    await userEvent.click(theSwitch())
    expect(api.patchConfig).not.toHaveBeenCalled()

    await userEvent.click(screen.getByRole('button', { name: 'Retry' }))

    await waitFor(() => expect(pressable()).toBe(true))
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(api.kirocrewConfig).toHaveBeenCalledTimes(1)
  })

  it.each([
    [undefined, false, 'loading'],
    [undefined, true, 'unknown'],
    [null, true, 'unknown'],
    [{}, true, 'unknown'],
    [{ memory_cloud_sync_permitted: 'yes' }, true, 'unknown'],
    [{ memory_cloud_sync_permitted: true }, true, 'permitted'],
    [{ memory_cloud_sync_permitted: false }, true, 'forbidden'],
    // An answer the page kept outranks a later failed re-read.
    [{ memory_cloud_sync_permitted: false }, false, 'forbidden'],
  ])('reads the policy answer %j (read ended: %s) as %s', (answer, settled, policy) => {
    expect(memoryCloudSyncPolicy(answer, settled)).toBe(policy)
  })

  it('leaves the switch at the saved value and says why when the write fails', async () => {
    await shown({ memory: { cloud_sync_enabled: true } })
    api.patchConfig.mockRejectedValue(new Error('gateway down'))

    await userEvent.click(theSwitch())

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('Could not save the memory settings')
    expect(alert).toHaveTextContent('gateway down')
    await waitFor(() => expect(pressable()).toBe(true))
    expect(theSwitch()).toHaveAttribute('aria-checked', 'true')
  })

  it('goes back to off, locked with the reason, when the gateway refuses to turn sync on', async () => {
    await shown({ memory: { cloud_sync_enabled: false } })
    const refusal = "memory sync with the Kiro account is disabled by your administrator's security policy"
    api.patchConfig.mockRejectedValue(new ApiError(403, refusal, JSON.stringify({ error: refusal })))
    api.dashboardConfig.mockResolvedValue({ memory_cloud_sync_permitted: false })

    await userEvent.click(theSwitch())

    expect(await screen.findByRole('alert')).toHaveTextContent(refusal)
    await waitFor(() => expect(pressable()).toBe(false))
    expect(theSwitch()).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByText('Disabled by policy')).toBeInTheDocument()
  })

  it('says why the switch is unavailable when the setting cannot be read, and retries', async () => {
    api.kirocrewConfig.mockRejectedValueOnce(new Error('gateway down'))
    api.kirocrewConfig.mockResolvedValue({ memory: { cloud_sync_enabled: false } })
    renderWithProviders(<MemoryCloudSyncSetting />)

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('Could not load the memory settings')
    expect(pressable()).toBe(false)
    await userEvent.click(screen.getByRole('button', { name: 'Retry' }))

    await waitFor(() => expect(pressable()).toBe(true))
    expect(theSwitch()).toHaveAttribute('aria-checked', 'false')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  const HELD = 'Your Kiro account lists memories of this Crew as deleted (21). They are most of what it synced, so they are kept on this machine.'
  const APPLY = 'Delete them on this machine'

  it('says nothing about held removals when no batch is held', async () => {
    await shown({ memory: { cloud_sync_enabled: true } })

    await waitFor(() => expect(api.memoryCloudSyncHeld).toHaveBeenCalled())
    expect(screen.queryByTestId('memory-cloud-sync-held')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: APPLY })).not.toBeInTheDocument()
  })

  it('shows how many removals are held, with sync off too, and deletes them here on one press', async () => {
    api.memoryCloudSyncHeld.mockResolvedValue({ removals: 21, deletions: 0, batch: 'shown', source: 'listing' })
    api.applyMemoryCloudSyncHeld.mockResolvedValue({ applied: 21, removals: 0, deletions: 0, batch: '', source: '' })
    await shown({ memory: { cloud_sync_enabled: false } })
    expect(await screen.findByText(HELD)).toBeInTheDocument()
    expect(api.applyMemoryCloudSyncHeld).not.toHaveBeenCalled()
    api.memoryCloudSyncHeld.mockResolvedValue({ removals: 0, deletions: 0, batch: '', source: '' })

    await userEvent.click(screen.getByRole('button', { name: APPLY }))

    await waitFor(() => expect(screen.queryByText(HELD)).not.toBeInTheDocument())
    expect(api.applyMemoryCloudSyncHeld).toHaveBeenCalledTimes(1)
    // The id of the batch the count on screen belongs to, so a batch that changed since is not deleted.
    expect(api.applyMemoryCloudSyncHeld).toHaveBeenCalledWith('shown')
    expect(api.patchConfig).not.toHaveBeenCalled()
  })

  it('shows the new count when more removals were held since the one on screen', async () => {
    api.memoryCloudSyncHeld.mockResolvedValue({ removals: 21, deletions: 0, batch: 'shown', source: 'listing' })
    api.applyMemoryCloudSyncHeld.mockRejectedValue(new Error('The held removals changed. Check the count and confirm again.'))
    await shown({ memory: { cloud_sync_enabled: true } })
    expect(await screen.findByText(HELD)).toBeInTheDocument()
    api.memoryCloudSyncHeld.mockResolvedValue({ removals: 31, deletions: 0, batch: 'later', source: 'listing' })

    await userEvent.click(screen.getByRole('button', { name: APPLY }))

    expect(await screen.findByText(HELD.replace('(21)', '(31)'))).toBeInTheDocument()
    expect(screen.getByText('The held removals changed. Check the count and confirm again.')).toBeInTheDocument()
    api.applyMemoryCloudSyncHeld.mockResolvedValue({ applied: 31, removals: 0, deletions: 0, batch: '', source: '' })
    await userEvent.click(screen.getByRole('button', { name: APPLY }))
    await waitFor(() => expect(api.applyMemoryCloudSyncHeld).toHaveBeenLastCalledWith('later'))
  })

  it('keeps the held line and says so when deleting them here fails', async () => {
    api.memoryCloudSyncHeld.mockResolvedValue({ removals: 21, deletions: 0, batch: 'shown', source: 'listing' })
    api.applyMemoryCloudSyncHeld.mockRejectedValue(new Error('The held removals could not be applied.'))
    await shown({ memory: { cloud_sync_enabled: true } })

    await userEvent.click(await screen.findByRole('button', { name: APPLY }))

    expect(await screen.findByText('Could not delete them on this machine')).toBeInTheDocument()
    expect(screen.getByText('The held removals could not be applied.')).toBeInTheDocument()
    expect(screen.getByText(HELD)).toBeInTheDocument()
  })

})
