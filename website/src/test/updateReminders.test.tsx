/**
 * "Remind me about updates" (`dashboard.update_reminders`, Settings → About).
 *
 * Contract under test: one switch, on by default. Off hides the top-bar
 * update pill in each of its forms, and tells the desktop shell to keep its
 * system notification quiet. A required update (`update_required`) is shown
 * whatever the switch says, and a config
 * that was never read, or could not be read, shows what an install without the
 * switch shows.
 *
 * Every "hidden" assertion follows a state this file established: the caches
 * the surface waits on are seeded first, and the surface is driven between
 * shown and hidden by the switch alone.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, fireEvent, waitFor, act } from '@testing-library/react'

import { renderWithProviders, createTestStore } from './helpers'
import { sseStatus } from '../store/dashboardSlice'
import { i18nT } from '../i18n/t'
import { api } from '../api/client'
import UpdatePill from '../components/UpdatePill'
import { UpdateRemindersSwitch } from '../pages/settings/AboutPanelUpdateSwitches'
import { useUpdateReminders } from '../hooks/useUpdateReminders'
import { SETTINGS_REGISTRY } from '../components/commandPalette/settingsRegistry.gen'
import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } from '../components/ui/dropdown-menu'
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
