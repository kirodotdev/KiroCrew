/**
 * "Remind me about updates" (`dashboard.update_reminders`, Settings → About).
 *
 * Contract under test: one switch, on by default. Off hides the update popup,
 * the update-ready dialog and the top-bar update pill in each of its forms, and
 * tells the desktop shell to keep its system notification quiet. A required
 * update (`update_required`) is shown whatever the switch says, and a config
 * that was never read, or could not be read, shows what an install without the
 * switch shows.
 *
 * Every "hidden" assertion follows a state this file established: the caches
 * the surface waits on are seeded first, and the surface is driven between
 * shown and hidden by the switch alone.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, fireEvent, waitFor, act } from '@testing-library/react'
import { useQuery } from '@tanstack/react-query'

import { renderWithProviders, createTestStore } from './helpers'
import { sseStatus } from '../store/dashboardSlice'
import { i18nT } from '../i18n/t'
import { api } from '../api/client'
import UpdatePill from '../components/UpdatePill'
import UpdateFoundModal from '../components/UpdateFoundModal'
import UpdateModal from '../components/UpdateModal'
import { UpdateRemindersSwitch } from '../pages/settings/AboutPanelUpdateSwitches'
import { useUpdateReminders, useUpdateRemindersMirror } from '../hooks/useUpdateReminders'
import { SETTINGS_REGISTRY } from '../components/commandPalette/settingsRegistry.gen'
import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } from '../components/ui/dropdown-menu'
import type { UpdateState } from '../hooks/useUpdateSubscription'
import type { StatusData } from '../types'

vi.mock('../api/client', () => {
  class MockApiError extends Error {}
  return {
    ApiError: MockApiError,
    api: {
      kirocrewConfig: vi.fn(),
      patchConfig: vi.fn(),
      checkUpdate: vi.fn(),
      autoUpdatePin: vi.fn(),
    },
  }
})

const mockedApi = vi.mocked(api)

const CONFIG_KEY = ['kirocrewConfig']
const OFF = { dashboard: { update_reminders: false } }
const ON = { dashboard: { update_reminders: true } }
/** A read that never answers: the test seeds or changes the cache itself. */
const NEVER = new Promise<never>(() => {})

const GATEWAY_UPDATE: Partial<StatusData> = {
  update_available: true, update_latest_version: '9.9.9', update_command: 'x-update',
}
/** The same update, below the minimum version: it cannot be put off. */
const REQUIRED_UPDATE: Partial<StatusData> = {
  ...GATEWAY_UPDATE, update_required: true, update_min_version: '9.0.0',
}

function storeWith(status?: Partial<StatusData>) {
  const store = createTestStore()
  if (status) store.dispatch(sseStatus(status as StatusData))
  return store
}

type Client = ReturnType<typeof renderWithProviders>['queryClient']

/** Write the saved config into the shared entry, as a read or a refresh frame does. */
async function saveConfig(client: Client, cfg: unknown) {
  await act(async () => { client.setQueryData(CONFIG_KEY, cfg) })
}

const pill = () => screen.queryByTestId('update-pill')
const dialog = () => screen.queryByRole('dialog')

beforeEach(() => {
  mockedApi.kirocrewConfig.mockReset()
  mockedApi.patchConfig.mockReset()
  mockedApi.checkUpdate.mockReset()
  mockedApi.autoUpdatePin.mockReset()
  mockedApi.kirocrewConfig.mockReturnValue(NEVER as never)
  mockedApi.patchConfig.mockResolvedValue({} as never)
  mockedApi.checkUpdate.mockResolvedValue({ changes: '' } as never)
})

afterEach(() => {
  delete (window as unknown as { updateAPI?: unknown }).updateAPI
})

describe('useUpdateReminders', () => {
  function Probe() {
    const { on, read, settled } = useUpdateReminders()
    return <output data-testid="probe">{`on=${on} read=${read} settled=${settled}`}</output>
  }
  const probe = () => screen.getByTestId('probe').textContent

  it('is on, and not settled, until the config answers', () => {
    renderWithProviders(<Probe />)
    expect(probe()).toBe('on=true read=false settled=false')
  })

  it('is on for a config that never mentions the key', async () => {
    mockedApi.kirocrewConfig.mockResolvedValue({ dashboard: {} } as never)
    renderWithProviders(<Probe />)
    await waitFor(() => expect(probe()).toBe('on=true read=true settled=true'))
  })

  it('is off only for a saved literal false', async () => {
    mockedApi.kirocrewConfig.mockResolvedValue(OFF as never)
    const { queryClient } = renderWithProviders(<Probe />)
    await waitFor(() => expect(probe()).toBe('on=false read=true settled=true'))
    await saveConfig(queryClient, { dashboard: { update_reminders: 'false' } })
    await waitFor(() => expect(probe()).toBe('on=true read=true settled=true'))
  })

  it('a failed read settles on the default, on, with nothing read', async () => {
    mockedApi.kirocrewConfig.mockRejectedValue(new Error('gateway unreachable'))
    renderWithProviders(<Probe />)
    await waitFor(() => expect(probe()).toBe('on=true read=false settled=true'))
  })
})

describe('the top-bar update pill', () => {
  it('shows by default, hides when reminders are off, and shows again when they are on', async () => {
    const { queryClient } = renderWithProviders(<UpdatePill />, { store: storeWith(GATEWAY_UPDATE) })
    // Nothing read yet: the pill every install has drawn.
    expect(pill()).toBeInTheDocument()
    await saveConfig(queryClient, OFF)
    await waitFor(() => expect(pill()).not.toBeInTheDocument())
    await saveConfig(queryClient, ON)
    await waitFor(() => expect(pill()).toBeInTheDocument())
  })

  it('stays hidden through every state of an update while reminders are off', async () => {
    const store = storeWith(GATEWAY_UPDATE)
    const { queryClient } = renderWithProviders(<UpdatePill />, { store })
    await saveConfig(queryClient, OFF)
    await waitFor(() => expect(pill()).not.toBeInTheDocument())
    // Staged and waiting for a restart, then armed for the next start.
    act(() => { store.dispatch(sseStatus({ update_available: true, update_restart_ready: true } as StatusData)) })
    expect(pill()).not.toBeInTheDocument()
    act(() => { store.dispatch(sseStatus({ update_available: false, update_armed_version: '9.9.9' } as StatusData)) })
    expect(pill()).not.toBeInTheDocument()
  })

  it('shows a required update even with reminders off', async () => {
    const store = storeWith(GATEWAY_UPDATE)
    const { queryClient } = renderWithProviders(<UpdatePill />, { store })
    await saveConfig(queryClient, OFF)
    await waitFor(() => expect(pill()).not.toBeInTheDocument())
    act(() => { store.dispatch(sseStatus(REQUIRED_UPDATE as StatusData)) })
    expect(pill()).toBeInTheDocument()
    // The requirement lifted (the update was installed elsewhere): quiet again.
    act(() => { store.dispatch(sseStatus(GATEWAY_UPDATE as StatusData)) })
    expect(pill()).not.toBeInTheDocument()
  })

  it('hides the phone forms too: the overflow-menu row and the labelled pill', async () => {
    const { queryClient } = renderWithProviders((
      <>
        <DropdownMenu open>
          <DropdownMenuTrigger>menu</DropdownMenuTrigger>
          <DropdownMenuContent><UpdatePill variant="menu-item" /></DropdownMenuContent>
        </DropdownMenu>
        <UpdatePill showLabel />
      </>
    ), { store: storeWith(GATEWAY_UPDATE) })
    expect(await screen.findByTestId('update-menu-item')).toBeInTheDocument()
    expect(pill()).toBeInTheDocument()
    await saveConfig(queryClient, OFF)
    await waitFor(() => expect(screen.queryByTestId('update-menu-item')).not.toBeInTheDocument())
    expect(pill()).not.toBeInTheDocument()
  })

  it('starts no config read while there is no update to show', () => {
    renderWithProviders(<UpdatePill />, { store: storeWith({ update_available: false }) })
    expect(pill()).not.toBeInTheDocument()
    expect(mockedApi.kirocrewConfig).not.toHaveBeenCalled()
  })
})

describe('the update-found popup', () => {
  /** Mount with the popup's own per-version record already read, so only the switch can hold it shut. */
  async function mountPopup(cfg: unknown | undefined) {
    const store = storeWith()
    const rendered = renderWithProviders(<UpdateFoundModal />, { store })
    await act(async () => {
      rendered.queryClient.setQueryData(['mc-config-update-nudge'], {})
      if (cfg !== undefined) rendered.queryClient.setQueryData(CONFIG_KEY, cfg)
    })
    return { ...rendered, store }
  }
  const offer = (store: ReturnType<typeof storeWith>, status: Partial<StatusData>) =>
    act(() => { store.dispatch(sseStatus(status as StatusData)) })

  it('opens when reminders are on', async () => {
    const { store } = await mountPopup(ON)
    offer(store, GATEWAY_UPDATE)
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
  })

  it('stays shut when reminders are off, and opens once they are turned on', async () => {
    mockedApi.kirocrewConfig.mockResolvedValue(OFF as never)
    const { store, queryClient } = await mountPopup(OFF)
    offer(store, GATEWAY_UPDATE)
    // The offer is in this render, with the record read: only the switch is in the way.
    expect(dialog()).not.toBeInTheDocument()
    // The read the offer started answers off as well.
    await waitFor(() => expect(mockedApi.kirocrewConfig).toHaveBeenCalled())
    expect(dialog()).not.toBeInTheDocument()
    mockedApi.kirocrewConfig.mockResolvedValue(ON as never)
    await saveConfig(queryClient, ON)
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
  })

  it('closes when reminders are turned off while it is open', async () => {
    const { store, queryClient } = await mountPopup(ON)
    offer(store, GATEWAY_UPDATE)
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    await saveConfig(queryClient, OFF)
    await waitFor(() => expect(dialog()).not.toBeInTheDocument())
  })

  it('waits for the switch to be read before it opens', async () => {
    // Nothing in the config entry, and its read never answers.
    const { store, queryClient } = await mountPopup(undefined)
    offer(store, GATEWAY_UPDATE)
    // The offer started the read, so the popup has rendered with it.
    await waitFor(() => expect(mockedApi.kirocrewConfig).toHaveBeenCalled())
    expect(dialog()).not.toBeInTheDocument()
    await saveConfig(queryClient, {})
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
  })

  it('opens when the switch cannot be read', async () => {
    mockedApi.kirocrewConfig.mockRejectedValue(new Error('gateway unreachable'))
    const { store } = await mountPopup(undefined)
    offer(store, GATEWAY_UPDATE)
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
  })

  it('opens a required update with reminders off, and it cannot be put off', async () => {
    mockedApi.kirocrewConfig.mockResolvedValue(OFF as never)
    const { store } = await mountPopup(OFF)
    offer(store, GATEWAY_UPDATE)
    expect(dialog()).not.toBeInTheDocument()
    offer(store, REQUIRED_UPDATE)
    const required = await screen.findByRole('dialog')
    expect(required).toHaveAccessibleName(i18nT('components.updateFoundModal.update_required'))
    expect(screen.queryByRole('button', { name: i18nT('components.updateFoundModal.skip_this_version') })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: i18nT('components.updateFoundModal.remind_me_tomorrow') })).not.toBeInTheDocument()
  })
})

describe('the update-ready dialog', () => {
  const downloaded: UpdateState = { state: 'downloaded', version: '9.9.9' }

  /** Shows the update state the dialog reads, from the same cache notification. */
  function StateProbe() {
    const { data } = useQuery<UpdateState | null>({ queryKey: ['update-state'], queryFn: () => null, enabled: false, staleTime: Infinity })
    return <output data-testid="state-probe">{data?.state ?? 'none'}</output>
  }

  async function mountReady(cfg: unknown, status: Partial<StatusData>) {
    ;(window as unknown as { updateAPI?: unknown }).updateAPI = {
      armsOnQuit: true, install: vi.fn().mockResolvedValue({ ok: true }), getInfo: vi.fn().mockResolvedValue({ channel: 'stable' }),
    }
    const store = storeWith(status)
    const rendered = renderWithProviders(<><UpdateModal /><StateProbe /></>, { store })
    await saveConfig(rendered.queryClient, cfg)
    await act(async () => { rendered.queryClient.setQueryData(['update-state'], downloaded) })
    await waitFor(() => expect(screen.getByTestId('state-probe')).toHaveTextContent('downloaded'))
    return { ...rendered, store }
  }

  it('opens on a live downloaded build when reminders are on', async () => {
    mockedApi.kirocrewConfig.mockResolvedValue(ON as never)
    await mountReady(ON, { update_required: false })
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
  })

  it('stays shut when reminders are off, and opens once they are turned on', async () => {
    mockedApi.kirocrewConfig.mockResolvedValue(OFF as never)
    const { queryClient } = await mountReady(OFF, { update_required: false })
    // The dialog has the downloaded build (the probe drew it): only the switch is in the way.
    expect(dialog()).not.toBeInTheDocument()
    mockedApi.kirocrewConfig.mockResolvedValue(ON as never)
    await saveConfig(queryClient, ON)
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
  })

  it('opens a required build with reminders off, locked until it is set to install', async () => {
    mockedApi.kirocrewConfig.mockResolvedValue(OFF as never)
    await mountReady(OFF, { update_required: true, update_min_version: '9.0.0' })
    const locked = await screen.findByRole('dialog')
    expect(locked).toHaveAccessibleName(i18nT('components.updateFoundModal.update_required'))
    expect(screen.queryByRole('button', { name: i18nT('components.updateModal.later') })).not.toBeInTheDocument()
  })
})

describe('the desktop shell copy', () => {
  function Mirror() {
    useUpdateRemindersMirror()
    return null
  }
  const setUpdateReminders = vi.fn<(enabled: boolean) => Promise<{ ok: boolean }>>()

  beforeEach(() => {
    setUpdateReminders.mockReset()
    setUpdateReminders.mockResolvedValue({ ok: true })
    ;(window as unknown as { updateAPI?: unknown }).updateAPI = { setUpdateReminders }
  })

  it('sends the saved switch once both the config and the status have been read', async () => {
    const store = storeWith()
    const { queryClient } = renderWithProviders(<Mirror />, { store })
    await saveConfig(queryClient, OFF)
    act(() => { store.dispatch(sseStatus({ update_available: false } as StatusData)) })
    await waitFor(() => expect(setUpdateReminders).toHaveBeenCalledWith(false))
    // One call: nothing was sent while the status was still loading.
    expect(setUpdateReminders).toHaveBeenCalledTimes(1)
    await saveConfig(queryClient, ON)
    await waitFor(() => expect(setUpdateReminders).toHaveBeenLastCalledWith(true))
    expect(setUpdateReminders).toHaveBeenCalledTimes(2)
  })

  it('sends on while the update is required, and off again once it is not', async () => {
    const store = storeWith({ update_available: true })
    const { queryClient } = renderWithProviders(<Mirror />, { store })
    await saveConfig(queryClient, OFF)
    await waitFor(() => expect(setUpdateReminders).toHaveBeenLastCalledWith(false))
    act(() => { store.dispatch(sseStatus(REQUIRED_UPDATE as StatusData)) })
    await waitFor(() => expect(setUpdateReminders).toHaveBeenLastCalledWith(true))
    act(() => { store.dispatch(sseStatus(GATEWAY_UPDATE as StatusData)) })
    await waitFor(() => expect(setUpdateReminders).toHaveBeenLastCalledWith(false))
  })

  it('sends on for a required update even when the config could not be read', async () => {
    mockedApi.kirocrewConfig.mockRejectedValue(new Error('gateway unreachable'))
    const store = storeWith(GATEWAY_UPDATE)
    const { queryClient } = renderWithProviders(<Mirror />, { store })
    await waitFor(() => expect(queryClient.getQueryState(CONFIG_KEY)?.status).toBe('error'))
    expect(setUpdateReminders).not.toHaveBeenCalled()
    act(() => { store.dispatch(sseStatus(REQUIRED_UPDATE as StatusData)) })
    await waitFor(() => expect(setUpdateReminders).toHaveBeenCalledWith(true))
  })

  it('sends nothing for a config it could not read, so the shell keeps its stored copy', async () => {
    mockedApi.kirocrewConfig.mockRejectedValue(new Error('gateway unreachable'))
    const { queryClient } = renderWithProviders(<Mirror />, { store: storeWith({ update_available: false }) })
    await waitFor(() => expect(queryClient.getQueryState(CONFIG_KEY)?.status).toBe('error'))
    // The first value read is the first value sent.
    await saveConfig(queryClient, OFF)
    await waitFor(() => expect(setUpdateReminders).toHaveBeenCalledWith(false))
    expect(setUpdateReminders).toHaveBeenCalledTimes(1)
  })

  it('does nothing in a browser, or on a shell without the bridge method', async () => {
    ;(window as unknown as { updateAPI?: unknown }).updateAPI = { check: vi.fn() }
    const { queryClient } = renderWithProviders(<Mirror />, { store: storeWith({ update_available: false }) })
    await saveConfig(queryClient, OFF)
    delete (window as unknown as { updateAPI?: unknown }).updateAPI
    await saveConfig(queryClient, ON)
    expect(setUpdateReminders).not.toHaveBeenCalled()
  })

  it('a write the shell refuses does not break the dashboard', async () => {
    const refusing = vi.fn<(enabled: boolean) => Promise<{ ok: boolean }>>().mockRejectedValue(new Error('ipc closed'))
    ;(window as unknown as { updateAPI?: unknown }).updateAPI = { setUpdateReminders: refusing }
    const { queryClient } = renderWithProviders(<Mirror />, { store: storeWith({ update_available: false }) })
    await saveConfig(queryClient, OFF)
    await waitFor(() => expect(refusing).toHaveBeenCalledWith(false))
  })
})

describe('the Settings > About switch', () => {
  const NAME = i18nT('pages.settings.aboutPanel.remind_me_about_updates')
  const toggle = () => screen.getByRole('switch', { name: NAME })

  it('is on by default and held until the saved value has been read', async () => {
    const { queryClient } = renderWithProviders(<UpdateRemindersSwitch />)
    expect(toggle()).toBeChecked()
    expect(toggle()).toHaveAttribute('aria-disabled', 'true')
    await saveConfig(queryClient, { dashboard: {} })
    await waitFor(() => expect(toggle()).not.toHaveAttribute('aria-disabled'))
    expect(toggle()).toBeChecked()
  })

  it('shows a saved off', async () => {
    mockedApi.kirocrewConfig.mockResolvedValue(OFF as never)
    renderWithProviders(<UpdateRemindersSwitch />)
    await waitFor(() => expect(toggle()).not.toBeChecked())
    expect(toggle()).not.toHaveAttribute('aria-disabled')
  })

  it('saves off to dashboard.update_reminders and keeps showing it', async () => {
    mockedApi.kirocrewConfig.mockResolvedValue({ dashboard: {} } as never)
    const { queryClient } = renderWithProviders(<UpdateRemindersSwitch />)
    await waitFor(() => expect(toggle()).not.toHaveAttribute('aria-disabled'))
    // The read after the save answers what the gateway now holds.
    mockedApi.kirocrewConfig.mockResolvedValue(OFF as never)
    fireEvent.click(toggle())
    await waitFor(() => expect(mockedApi.patchConfig).toHaveBeenCalledWith('dashboard.update_reminders', false))
    await waitFor(() => expect(queryClient.getQueryData(CONFIG_KEY)).toEqual(OFF))
    expect(toggle()).not.toBeChecked()
    expect(screen.queryByTestId('update-reminders-save-error')).not.toBeInTheDocument()
  })

  it('says so and returns to the saved value when the save fails', async () => {
    mockedApi.kirocrewConfig.mockResolvedValue({ dashboard: {} } as never)
    mockedApi.patchConfig.mockRejectedValue(new Error('500'))
    renderWithProviders(<UpdateRemindersSwitch />)
    await waitFor(() => expect(toggle()).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(toggle())
    expect(await screen.findByTestId('update-reminders-save-error'))
      .toHaveTextContent(i18nT('pages.settings.aboutPanel.update_reminders_save_failed'))
    await waitFor(() => expect(toggle()).toBeChecked())
  })

  it('stays usable at the default when the saved value cannot be read', async () => {
    mockedApi.kirocrewConfig.mockRejectedValue(new Error('gateway unreachable'))
    renderWithProviders(<UpdateRemindersSwitch />)
    expect(await screen.findByTestId('update-reminders-read-error'))
      .toHaveTextContent(i18nT('pages.settings.aboutPanel.update_reminders_setting_unavailable'))
    expect(toggle()).toBeChecked()
    expect(toggle()).not.toHaveAttribute('aria-disabled')
  })

  it('is in the settings registry under About, with its config key', () => {
    const entry = SETTINGS_REGISTRY.find(e => e.configKey === 'dashboard.update_reminders')
    expect(entry).toMatchObject({ tab: 'about', type: 'toggle', labelKey: 'pages.settings.aboutPanel.remind_me_about_updates' })
  })
})
