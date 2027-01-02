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
    viewerOwnerOk: vi.fn(),
    viewerOwnerOnlyActions: vi.fn(),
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
  // The Crew's owner, unless a test says a teammate is looking.
  api.viewerOwnerOk.mockResolvedValue(true)
  api.viewerOwnerOnlyActions.mockResolvedValue(['data_sharing.consent'])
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

  it.each([
    ['on', { memory: { cloud_sync_enabled: true } }, 'true'],
    ['off', { memory: { cloud_sync_enabled: false } }, 'false'],
  ])('shows a Shared Crew teammate the saved value (%s) on a switch only the owner presses', async (_case, config, checked) => {
    api.viewerOwnerOk.mockResolvedValue(false)
    api.kirocrewConfig.mockResolvedValue(config)
    renderWithProviders(<MemoryCloudSyncSetting />)

    expect(await screen.findByTestId('owner-only-notice')).toHaveTextContent('Only this Crew\'s owner can change this.')
    await waitFor(() => expect(theSwitch()).toHaveAttribute('aria-checked', checked))
    expect(pressable()).toBe(false)
    await userEvent.click(theSwitch())
    expect(api.patchConfig).not.toHaveBeenCalled()
    // The policy permits sync here: the switch is held for the owner, not by the policy.
    expect(screen.queryByText('Disabled by policy')).not.toBeInTheDocument()
  })

  it('lets a teammate press it once the gateway no longer keeps the setting for the owner', async () => {
    api.viewerOwnerOk.mockResolvedValue(false)
    api.viewerOwnerOnlyActions.mockResolvedValue([])
    await shown({ memory: { cloud_sync_enabled: false } })

    expect(screen.queryByTestId('owner-only-notice')).not.toBeInTheDocument()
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
    // The reason sits outside the dimmed row, so it stays readable.
    expect(screen.getByText(POLICY_LINE).closest('[data-setting-key]')).toBeNull()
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
})
