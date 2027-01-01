/**
 * RemoteCrewPanel's Use Remote Crew switch: turning Remote Crew off and back on
 * from Settings, the focus handoff between the on and off pages, the unsaved edit
 * and stale error a turn-off must not keep or drop, its tip, and the owner-only
 * hold. Kept apart from SettingsRemoteCrewPanelCoverage.test.tsx, which is at the
 * file line cap.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { onlineManager } from '@tanstack/react-query'
import { createConnectedTestStore, renderWithProviders } from './helpers'
import type { InstanceView } from '../api/client'
import { RemoteCrewPanel } from '../pages/settings/RemoteCrewPanel'
import { setActiveId, setWarm } from '../store/instancesSlice'
import { useRef } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useAppSelector } from '../store'
import { usePaneRelayCapability } from '../components/usePaneRelayCapability'
import { useCrewWarmKeeper } from '../hooks/useCrewWarmKeeper'
import { HOST_COPY_PREFIX } from '../lib/paneDraftMirror'

vi.mock('../api/client', () => {
  class ApiError extends Error {
    status: number
    // The panel reads the structured `code` (instances_disabled) off the body.
    body: string
    constructor(status: number, message: string, body = '') {
      super(message)
      this.status = status
      this.body = body
    }
  }
  return {
    ApiError,
    isAuthExpiredError: (e: unknown) =>
      e instanceof ApiError && (e as { authRequired?: boolean }).authRequired === true,
    api: {
      // The relay viewer is off here (its route 404s), so its list stays hidden.
      relayViewerCrews: vi.fn(async () => { throw new ApiError(404, 'off', JSON.stringify({ code: 'RELAY_VIEWER_OFF' })) }),
      listInstances: vi.fn(),
      connectInstance: vi.fn(),
      disconnectInstance: vi.fn(),
      instanceStatus: vi.fn(),
      patchConfig: vi.fn(),
      viewerOwnerOk: vi.fn(),
      viewerOwnerOnlyActions: vi.fn(),
      kirocrewConfig: vi.fn(async () => ({})),
      cloudLaunches: vi.fn(),
      cloudLaunchStatus: vi.fn(),
    },
  }
})
// The real owner-only hold (integration/setup.ts reads an unanswered viewer as the owner):
// every case here answers the owner check, and one fails it.
vi.unmock('../hooks/sharedCrew/useOwnerOnlyAction')

import { api, ApiError } from '../api/client'

const MANUAL_INSTANCE: InstanceView = {
  id: 'm1',
  name: 'dev-box-1',
  connection_method: 'ssh',
  ssm_target: '',
  ssh_host: 'dev-box-1',
  aws_profile: '',
  aws_region: '',
  ssm_run_as: '',
  remote_port: 5476,
  local_port: 0,
  ttl: '20h',
  remote_bin: '',
  was_connected: false,
  status: { instance_id: 'm1', state: 'disconnected' },
}

const list = (instances: InstanceView[]) => ({ active: true, warm_set_cap: 5, instances })

const setup = () => userEvent.setup({ advanceTimers: (ms: number) => { vi.advanceTimersByTime(ms) } })

beforeEach(() => {
  // resetAllMocks, not clearAllMocks: a case that sets no list must not see an earlier case's.
  vi.resetAllMocks()
  localStorage.clear()
  sessionStorage.clear()
  vi.useFakeTimers({ shouldAdvanceTime: true })
  vi.mocked(api.cloudLaunches).mockResolvedValue({ jobs: [] })
  // The owner's own tab: the off switch is the owner's (`config.access`).
  vi.mocked(api.viewerOwnerOk).mockResolvedValue(true)
})
afterEach(() => {
  vi.clearAllTimers()
  vi.useRealTimers()
})

/** The app shell's warm keeper, and the viewport's draft keeper: it forgets a pane's mirrored drafts once
 *  that crew is neither warm nor connected. */
function PaneDrafts() {
  useCrewWarmKeeper(() => false)
  const warm = useAppSelector(s => s.instances.warm)
  const warmRef = useRef(warm)
  warmRef.current = warm
  const { data } = useQuery({ queryKey: ['instances'], queryFn: api.listInstances, enabled: false })
  usePaneRelayCapability(warm, warmRef, false, (() => {}) as never, data?.instances)
  return null
}

/** Open a crew row's overflow menu, where Edit settings lives. */
async function openRowMenu(u: ReturnType<typeof setup>) {
  const toggle = await screen.findByRole('button', { name: /details for/i })
  if (toggle.getAttribute('aria-expanded') !== 'true') await u.click(toggle)
}

describe('RemoteCrewPanel — the Use Remote Crew switch', () => {
  it('turns the feature off from the enabled panel, then asks for a restart to close open tunnels', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(list([]))
    vi.mocked(api.patchConfig).mockImplementation(async () => {
      vi.mocked(api.listInstances).mockRejectedValue(new ApiError(403, 'instances feature is disabled', JSON.stringify({ error: 'instances feature is disabled', code: 'instances_disabled' })))
      return { ok: true } as never
    })
    const u = setup()
    renderWithProviders(<RemoteCrewPanel />)

    const remoteCrew = await screen.findByRole('switch', { name: 'Use Remote Crew' })
    expect(remoteCrew).toHaveAttribute('aria-checked', 'true')
    await u.click(remoteCrew)
    expect(api.patchConfig).toHaveBeenCalledWith('instances.enabled', false)
    // The same switch, now off, in the same Settings section, under the off card's restart note.
    await waitFor(() => expect(within(screen.getByTestId('remote-crew-settings')).getByRole('switch', { name: 'Use Remote Crew' })).toHaveAttribute('aria-checked', 'false'), { timeout: 5_000 })
    expect(screen.getByRole('status')).toHaveTextContent(/Disabled in config\. Restart the gateway/)
  })

  it('brings the local Crew forward when Remote Crew is turned off over an open crew pane', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(list([MANUAL_INSTANCE]))
    vi.mocked(api.patchConfig).mockImplementation(async () => {
      vi.mocked(api.listInstances).mockRejectedValue(new ApiError(403, 'instances feature is disabled', JSON.stringify({ error: 'instances feature is disabled', code: 'instances_disabled' })))
      return { ok: true } as never
    })
    const store = createConnectedTestStore()
    // A relayed pane (non-loopback dashboard): the only kind whose drafts the host mirrors.
    store.dispatch(setWarm({ id: 'm1', conn: { port: 7777, token: 'tok', relayCapability: 'cap', relayCapabilityPort: 7777 } }))
    store.dispatch(setActiveId('m1'))
    sessionStorage.setItem(`${HOST_COPY_PREFIX}m1`, JSON.stringify({ chat: 'unsent reply' }))
    const u = setup()
    renderWithProviders(<><RemoteCrewPanel /><PaneDrafts /></>, { store })

    await u.click(await screen.findByRole('switch', { name: 'Use Remote Crew' }))
    expect(await screen.findByText('Remote Crew is off', undefined, { timeout: 5_000 })).toBeInTheDocument()
    // The crew pane would stay in front with no tab or host bar to leave it by.
    expect(store.getState().instances.activeId).toBeNull()
    // The warm keeper keeps a relayed pane, so its mirrored unsent drafts stay.
    expect(store.getState().instances.warm).toHaveProperty('m1')
    expect(sessionStorage.getItem(`${HOST_COPY_PREFIX}m1`)).toContain('unsent reply')
  })

  it('draws no on switch once the list read after turning it off fails', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(list([]))
    vi.mocked(api.patchConfig).mockImplementation(async () => {
      vi.mocked(api.listInstances).mockRejectedValue(new ApiError(502, 'bad gateway'))
      return { ok: true } as never
    })
    const u = setup()
    renderWithProviders(<RemoteCrewPanel />)

    await u.click(await screen.findByRole('switch', { name: 'Use Remote Crew' }))
    // Waits for the save, the re-read and the render of its 502.
    expect(await screen.findByText('bad gateway', undefined, { timeout: 5_000 })).toBeInTheDocument()
    expect(api.listInstances).toHaveBeenCalledTimes(2)
    expect(screen.queryByRole('switch', { name: 'Use Remote Crew' })).toBeNull()
    expect(screen.getByRole('switch', { name: 'Auto-connect crews' })).toBeInTheDocument()
  })

  it('frees the switch once the re-read after turning it off still says on', async () => {
    // Another dashboard turned Remote Crew back on before this one read the list again.
    vi.mocked(api.listInstances).mockResolvedValue(list([]))
    vi.mocked(api.patchConfig).mockResolvedValue({ ok: true } as never)
    const u = setup()
    renderWithProviders(<RemoteCrewPanel />)

    const remoteCrew = await screen.findByRole('switch', { name: 'Use Remote Crew' })
    await u.click(remoteCrew)
    // Waits for the save, the re-read and the render that ends the write.
    await waitFor(() => {
      expect(api.listInstances).toHaveBeenCalledTimes(2)
      expect(screen.getByRole('switch', { name: 'Use Remote Crew' })).not.toHaveAttribute('aria-busy', 'true')
    }, { timeout: 5_000 })
    expect(screen.getByRole('switch', { name: 'Use Remote Crew' })).not.toHaveAttribute('aria-disabled', 'true')
  })

  it('empties the cached crew list on turning off, so no crew row stays selectable', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(list([MANUAL_INSTANCE]))
    vi.mocked(api.patchConfig).mockImplementation(async () => {
      vi.mocked(api.listInstances).mockRejectedValue(new ApiError(403, 'instances feature is disabled', JSON.stringify({ error: 'instances feature is disabled', code: 'instances_disabled' })))
      return { ok: true } as never
    })
    const u = setup()
    const { queryClient } = renderWithProviders(<RemoteCrewPanel />)

    await u.click(await screen.findByRole('switch', { name: 'Use Remote Crew' }))
    // Waits for the save and the refused re-read that draws the off page.
    expect(await screen.findByText('Remote Crew is off', undefined, { timeout: 5_000 })).toBeInTheDocument()
    expect((queryClient.getQueryData(['instances']) as { instances: unknown[] } | undefined)?.instances).toEqual([])
  })

  it('keeps the page up through a turn-off and moves focus to the off page switch', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(list([MANUAL_INSTANCE]))
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.patchConfig).mockImplementation(async () => {
      vi.mocked(api.listInstances).mockImplementation(() => new Promise((_r, reject) => {
        answer = () => reject(new ApiError(403, 'instances feature is disabled', JSON.stringify({ error: 'instances feature is disabled', code: 'instances_disabled' })))
      }))
      return { ok: true } as never
    })
    const u = setup()
    renderWithProviders(<RemoteCrewPanel />)

    await u.click(await screen.findByRole('switch', { name: 'Use Remote Crew' }))
    // The re-read is held: the page must not fall back to its first-load card meanwhile.
    // Waits for the save and the re-read it starts.
    await waitFor(() => expect(api.listInstances).toHaveBeenCalledTimes(2), { timeout: 5_000 })
    expect(screen.queryByText('Loading…')).not.toBeInTheDocument()
    expect(screen.getByRole('switch', { name: 'Use Remote Crew' })).toBeInTheDocument()
    await act(async () => { answer(undefined) })
    // Waits for the refused re-read and the off page it draws.
    expect(await screen.findByText('Remote Crew is off', undefined, { timeout: 5_000 })).toBeInTheDocument()
    const offSwitch = within(screen.getByTestId('remote-crew-settings')).getByRole('switch', { name: 'Use Remote Crew' })
    expect(offSwitch).toHaveAttribute('aria-checked', 'false')
    await waitFor(() => expect(offSwitch).toHaveFocus())
  })

  it('leaves focus where the person moved it while the re-read after turning off was pending', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(list([]))
    let answer: () => void = () => {}
    vi.mocked(api.patchConfig).mockImplementation(async () => {
      vi.mocked(api.listInstances).mockImplementation(() => new Promise((_r, reject) => {
        answer = () => reject(new ApiError(403, 'instances feature is disabled', JSON.stringify({ error: 'instances feature is disabled', code: 'instances_disabled' })))
      }))
      return { ok: true } as never
    })
    const u = setup()
    renderWithProviders(<RemoteCrewPanel />)

    await u.click(await screen.findByRole('switch', { name: 'Use Remote Crew' }))
    // Waits for the save and the re-read it starts.
    await waitFor(() => expect(api.listInstances).toHaveBeenCalledTimes(2), { timeout: 5_000 })
    const elsewhere = document.createElement('input')
    document.body.appendChild(elsewhere)
    elsewhere.focus()
    await act(async () => { answer() })
    // Waits for the refused re-read and the off page it draws.
    expect(await screen.findByText('Remote Crew is off', undefined, { timeout: 5_000 })).toBeInTheDocument()
    expect(elsewhere).toHaveFocus()
    elsewhere.remove()
  })

  it('drops the focus request when the re-read after turning off says Remote Crew is on', async () => {
    // Another dashboard turned Remote Crew back on before this one read the list again.
    vi.mocked(api.listInstances).mockResolvedValue(list([]))
    vi.mocked(api.patchConfig).mockResolvedValue({ ok: true } as never)
    const u = setup()
    const { queryClient } = renderWithProviders(<RemoteCrewPanel />)

    await u.click(await screen.findByRole('switch', { name: 'Use Remote Crew' }))
    // Waits for the save and the re-read that still says on.
    await waitFor(() => {
      expect(api.listInstances).toHaveBeenCalledTimes(2)
      expect(screen.getByRole('switch', { name: 'Use Remote Crew' })).not.toHaveAttribute('aria-busy', 'true')
    }, { timeout: 5_000 })
    // Focus on the page body, where the focus guard alone would let the switch take it.
    ;(document.activeElement as HTMLElement | null)?.blur()
    // A later refresh, not this page's turn-off, finds Remote Crew off.
    vi.mocked(api.listInstances).mockRejectedValue(new ApiError(403, 'instances feature is disabled', JSON.stringify({ error: 'instances feature is disabled', code: 'instances_disabled' })))
    await act(async () => { await queryClient.invalidateQueries({ queryKey: ['instances'] }) })
    expect(await screen.findByText('Remote Crew is off', undefined, { timeout: 5_000 })).toBeInTheDocument()
    expect(within(screen.getByTestId('remote-crew-settings')).getByRole('switch', { name: 'Use Remote Crew' })).not.toHaveFocus()
  })

  it('keeps an unsaved crew edit through turning Remote Crew off', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(list([MANUAL_INSTANCE]))
    vi.mocked(api.patchConfig).mockImplementation(async () => {
      vi.mocked(api.listInstances).mockRejectedValue(new ApiError(403, 'instances feature is disabled', JSON.stringify({ error: 'instances feature is disabled', code: 'instances_disabled' })))
      return { ok: true } as never
    })
    const u = setup()
    const { store } = renderWithProviders(<RemoteCrewPanel />, { store: createConnectedTestStore() })

    await openRowMenu(u)
    await u.click(await screen.findByRole('button', { name: /Edit settings/i }))
    const host = within(await screen.findByRole('group', { name: /Edit dev-box-1/i })).getByRole('textbox', { name: /SSH host/i })
    await u.clear(host)
    await u.type(host, 'dev-box-2')
    await waitFor(() => expect(store.getState().instances.crewForms.edit).not.toBeNull())

    await u.click(screen.getByRole('switch', { name: 'Use Remote Crew' }))
    // Waits for the save and the refused re-read that draws the off page.
    expect(await screen.findByText('Remote Crew is off', undefined, { timeout: 5_000 })).toBeInTheDocument()
    expect(store.getState().instances.crewForms.edit).not.toBeNull()
  })

  it('keeps an unsaved crew edit when the re-read after turning off is paused offline', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(list([MANUAL_INSTANCE]))
    vi.mocked(api.patchConfig).mockImplementation(async () => {
      // The browser goes offline as the re-read starts, so React Query pauses it.
      onlineManager.setOnline(false)
      return { ok: true } as never
    })
    const u = setup()
    const { store, queryClient } = renderWithProviders(<RemoteCrewPanel />, { store: createConnectedTestStore() })
    try {
      await openRowMenu(u)
      await u.click(await screen.findByRole('button', { name: /Edit settings/i }))
      const host = within(await screen.findByRole('group', { name: /Edit dev-box-1/i })).getByRole('textbox', { name: /SSH host/i })
      await u.clear(host)
      await u.type(host, 'dev-box-2')
      await waitFor(() => expect(store.getState().instances.crewForms.edit).not.toBeNull())

      await u.click(screen.getByRole('switch', { name: 'Use Remote Crew' }))
      // Waits for the save and the paused re-read.
      await waitFor(() => expect(queryClient.getQueryState(['instances'])?.fetchStatus).toBe('paused'), { timeout: 5_000 })
      expect(store.getState().instances.crewForms.edit).not.toBeNull()
    } finally {
      onlineManager.setOnline(true)
    }
  })

  it('holds the switch busy while the re-read after turning off is paused offline', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(list([]))
    vi.mocked(api.patchConfig).mockImplementation(async () => {
      onlineManager.setOnline(false)
      return { ok: true } as never
    })
    const u = setup()
    const { queryClient } = renderWithProviders(<RemoteCrewPanel />)
    try {
      await u.click(await screen.findByRole('switch', { name: 'Use Remote Crew' }))
      await waitFor(() => expect(queryClient.getQueryState(['instances'])?.fetchStatus).toBe('paused'), { timeout: 5_000 })
      // The saved off is not read back yet, so a second press must not send another write.
      await waitFor(() => expect(screen.getByRole('switch', { name: 'Use Remote Crew' })).toHaveAttribute('aria-busy', 'true'))
    } finally {
      onlineManager.setOnline(true)
    }
  })

  it('holds the switch busy while the re-read after turning on is paused offline', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(list([]))
    vi.mocked(api.patchConfig).mockImplementationOnce(async () => {
      vi.mocked(api.listInstances).mockRejectedValue(new ApiError(403, 'instances feature is disabled', JSON.stringify({ error: 'instances feature is disabled', code: 'instances_disabled' })))
      return { ok: true } as never
    }).mockImplementationOnce(async () => {
      vi.mocked(api.listInstances).mockResolvedValue(list([]))
      onlineManager.setOnline(false)
      return { ok: true } as never
    })
    const u = setup()
    const { queryClient } = renderWithProviders(<RemoteCrewPanel />)
    try {
      await u.click(await screen.findByRole('switch', { name: 'Use Remote Crew' }))
      expect(await screen.findByText('Remote Crew is off', undefined, { timeout: 5_000 })).toBeInTheDocument()
      await u.click(within(screen.getByTestId('remote-crew-settings')).getByRole('switch', { name: 'Use Remote Crew' }))
      await waitFor(() => expect(queryClient.getQueryState(['instances'])?.fetchStatus).toBe('paused'), { timeout: 5_000 })
      await waitFor(() => expect(screen.getByRole('switch', { name: 'Use Remote Crew' })).toHaveAttribute('aria-busy', 'true'))
    } finally {
      onlineManager.setOnline(true)
    }
  })

  it('holds the switch busy and moves focus to it when Remote Crew is turned back on here', async () => {
    // Turned off on this page first, so the cached list stays and the off page stays up during the re-read.
    vi.mocked(api.listInstances).mockResolvedValue(list([]))
    let answer: () => void = () => {}
    vi.mocked(api.patchConfig).mockImplementationOnce(async () => {
      vi.mocked(api.listInstances).mockRejectedValue(new ApiError(403, 'instances feature is disabled', JSON.stringify({ error: 'instances feature is disabled', code: 'instances_disabled' })))
      return { ok: true } as never
    }).mockImplementationOnce(async () => {
      vi.mocked(api.listInstances).mockImplementation(() => new Promise(resolve => { answer = () => resolve(list([]) as never) }))
      return { ok: true } as never
    })
    const u = setup()
    renderWithProviders(<RemoteCrewPanel />)

    await u.click(await screen.findByRole('switch', { name: 'Use Remote Crew' }))
    expect(await screen.findByText('Remote Crew is off', undefined, { timeout: 5_000 })).toBeInTheDocument()
    await u.click(within(screen.getByTestId('remote-crew-settings')).getByRole('switch', { name: 'Use Remote Crew' }))
    // The re-read is held: the switch stays busy, so a second press sends nothing.
    await waitFor(() => expect(api.listInstances).toHaveBeenCalledTimes(3), { timeout: 5_000 })
    expect(screen.getByRole('switch', { name: 'Use Remote Crew' })).toHaveAttribute('aria-busy', 'true')
    await act(async () => { answer() })
    // Waits for the re-read and the on page it draws.
    expect(await screen.findByRole('button', { name: 'Add Crew' }, { timeout: 5_000 })).toBeInTheDocument()
    const on = screen.getByRole('switch', { name: 'Use Remote Crew' })
    expect(on).toHaveAttribute('aria-checked', 'true')
    await waitFor(() => expect(on).toHaveFocus())
  })

  it('moves focus to the on page switch when Remote Crew is turned on from a first visit', async () => {
    // No list was ever read, so the re-read passes the loading card before the on page.
    vi.mocked(api.listInstances).mockRejectedValue(new ApiError(403, 'instances feature is disabled', JSON.stringify({ error: 'instances feature is disabled', code: 'instances_disabled' })))
    vi.mocked(api.patchConfig).mockImplementation(async () => {
      vi.mocked(api.listInstances).mockResolvedValue(list([]))
      return { ok: true } as never
    })
    const u = setup()
    renderWithProviders(<RemoteCrewPanel />)

    await u.click(await within(await screen.findByTestId('remote-crew-settings')).findByRole('switch', { name: 'Use Remote Crew' }))
    // Waits for the save, the re-read and the on page it draws.
    expect(await screen.findByRole('button', { name: 'Add Crew' }, { timeout: 5_000 })).toBeInTheDocument()
    const on = screen.getByRole('switch', { name: 'Use Remote Crew' })
    await waitFor(() => expect(on).toHaveFocus())
  })

  it('leaves an earlier crew action error behind when Remote Crew is turned off', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(list([MANUAL_INSTANCE]))
    vi.mocked(api.connectInstance).mockRejectedValue(new ApiError(502, 'ssm tunnel refused'))
    vi.mocked(api.patchConfig).mockImplementation(async () => {
      vi.mocked(api.listInstances).mockRejectedValue(new ApiError(403, 'instances feature is disabled', JSON.stringify({ error: 'instances feature is disabled', code: 'instances_disabled' })))
      return { ok: true } as never
    })
    const u = setup()
    renderWithProviders(<RemoteCrewPanel />, { store: createConnectedTestStore() })

    await u.click(await screen.findByRole('button', { name: 'Connect' }))
    expect(await screen.findByText(/Connect to m1 failed: ssm tunnel refused/, undefined, { timeout: 5_000 })).toBeInTheDocument()
    await u.click(screen.getByRole('switch', { name: 'Use Remote Crew' }))
    expect(await screen.findByText('Remote Crew is off', undefined, { timeout: 5_000 })).toBeInTheDocument()
    expect(screen.queryByText(/Connect to m1 failed/)).not.toBeInTheDocument()
  })

  it('says in the switch tip what Off does, on and off', async () => {
    const tip = /^Off hides your SSH and SSM crews; their sessions keep running, and open tunnels close after a gateway restart\.$/
    vi.mocked(api.listInstances).mockResolvedValue(list([]))
    const first = renderWithProviders(<RemoteCrewPanel />)
    expect(await screen.findByTitle(tip)).toBeInTheDocument()
    first.unmount()

    vi.mocked(api.listInstances).mockRejectedValue(new ApiError(403, 'instances feature is disabled', JSON.stringify({ error: 'instances feature is disabled', code: 'instances_disabled' })))
    renderWithProviders(<RemoteCrewPanel />)
    expect(await within(await screen.findByTestId('remote-crew-settings')).findByTitle(tip)).toBeInTheDocument()
  })

  it('gives the switch no line that claims what Off hides', async () => {
    vi.mocked(api.listInstances).mockResolvedValue(list([]))
    renderWithProviders(<RemoteCrewPanel />)

    expect(await screen.findByRole('switch', { name: 'Use Remote Crew' })).toBeInTheDocument()
    expect(screen.queryByText(/Off hides/)).not.toBeInTheDocument()
  })

  it('offers the agent hand-off when the owner check behind the switch fails', async () => {
    vi.mocked(api.viewerOwnerOk).mockRejectedValue(new ApiError(500, 'owner check failed'))
    vi.mocked(api.listInstances).mockResolvedValue(list([]))
    renderWithProviders(<RemoteCrewPanel />, { store: createConnectedTestStore() })

    // The notice waits for the instances read, then the failed owner check.
    const settings = await screen.findByTestId('remote-crew-settings')
    expect(await within(settings).findByText('owner check failed', undefined, { timeout: 5_000 })).toBeInTheDocument()
    expect(within(settings).getByRole('button', { name: /Ask the agent/ })).toBeInTheDocument()
  })

  it('holds the off switch for a Shared Crew teammate', async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.viewerOwnerOnlyActions).mockResolvedValue(['config.access'])
    vi.mocked(api.listInstances).mockResolvedValue(list([]))
    renderWithProviders(<RemoteCrewPanel />)

    // The notice waits for the instances read, then the owner check and the owner-only actions.
    expect(await screen.findByTestId('owner-only-notice', undefined, { timeout: 5_000 })).toBeInTheDocument()
    expect(screen.getByRole('switch', { name: 'Use Remote Crew' })).toBeDisabled()
  })
})
