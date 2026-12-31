import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, act, waitFor } from '@testing-library/react'

import { renderWithProviders, createTestStore } from '../test/helpers'
import { sseStatus, setDesktopUpdateAvailable, setUpdateProgress } from '../store/dashboardSlice'
import { i18nT } from '../i18n/t'
import UpdatePill from '../components/UpdatePill'
import { handleUpdateProgress } from '../hooks/useWebSocket'
import { NavigationLeaveGuardProvider, useRegisterNavigationLeaveGuard } from '../components/NavigationLeaveGuard'
import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } from '../components/ui/dropdown-menu'
import type { UpdateState } from '../hooks/useUpdateSubscription'
import type { StatusData } from '../types'

const navigate = vi.fn()
vi.mock('react-router-dom', async (importOriginal) => ({
  ...(await importOriginal<typeof import('react-router-dom')>()),
  useNavigate: () => navigate,
}))

const pill = () => screen.queryByTestId('update-pill')

async function mount(opts: { status?: Partial<StatusData>; desktop?: boolean; state?: UpdateState } = {}) {
  const store = createTestStore()
  if (opts.status) store.dispatch(sseStatus(opts.status as StatusData))
  if (opts.desktop) store.dispatch(setDesktopUpdateAvailable(true))
  const rendered = renderWithProviders(<UpdatePill />, { store })
  if (opts.state) {
    await act(async () => { rendered.queryClient.setQueryData(['update-state'], opts.state) })
  }
  return rendered
}

beforeEach(() => navigate.mockReset())

describe('UpdatePill', () => {
  it('is absent while there is nothing to say', async () => {
    await mount()
    expect(pill()).not.toBeInTheDocument()
  })

  it('says an install that did not land, over a ready update and with the reminders off', async () => {
    const { queryClient } = await mount({ state: { state: 'downloaded', version: '2.0.0' } })
    await act(async () => {
      queryClient.setQueryData(['kirocrewConfig'], { dashboard: { update_reminders: false } })
      queryClient.setQueryData(['update-info'], { version: '1.0.0', installRetryFailed: '2.0.0' })
    })
    await waitFor(() => expect(pill()).toHaveTextContent(i18nT('components.updatePill.did_not_install')))
    // Trying again shows its own progress.
    await act(async () => { queryClient.setQueryData(['update-state'], { state: 'downloading', percent: 40 }) })
    await waitFor(() => expect(pill()).toHaveTextContent(i18nT('components.updatePill.downloading_percent', { percent: 40 })))
  })

  it('says the failure in its description, which a focus reads after its name', async () => {
    const { queryClient } = await mount()
    await act(async () => { queryClient.setQueryData(['update-info'], { version: '1.0.0', installRetryFailed: '2.0.0' }) })
    await waitFor(() => expect(pill()).toHaveAccessibleDescription(i18nT('components.updatePill.did_not_install')))
    expect(pill()).toHaveAccessibleName(i18nT('components.updatePill.open_update_settings'))
    expect(screen.getByRole('alert')).toHaveTextContent(i18nT('components.updatePill.did_not_install'))
  })

  it('a newer version that is ready replaces the failed one', async () => {
    const { queryClient } = await mount({ desktop: true, state: { state: 'downloaded', version: '3.0.0' } })
    await act(async () => { queryClient.setQueryData(['update-info'], { version: '1.0.0', installRetryFailed: '2.0.0' }) })
    await waitFor(() => expect(pill()).toHaveTextContent(i18nT('components.updatePill.update_ready')))
  })

  it.each(['checking', 'not-available'] as const)('a check that offers nothing keeps the failure (%s)', async state => {
    // These states carry the running version.
    const { queryClient } = await mount({ state: { state, version: '1.0.0' } })
    await act(async () => { queryClient.setQueryData(['update-info'], { version: '1.0.0', installRetryFailed: '2.0.0' }) })
    await waitFor(() => expect(pill()).toHaveTextContent(i18nT('components.updatePill.did_not_install')))
  })

  it('a newer version that did not download is not a failed install', async () => {
    const { queryClient } = await mount({ status: { update_available: true }, state: { state: 'error', phase: 'download', version: '3.0.0', message: 'offline' } })
    await act(async () => { queryClient.setQueryData(['update-info'], { version: '1.0.0', installRetryFailed: '2.0.0' }) })
    expect(pill()).toBeInTheDocument()
    expect(pill()).not.toHaveTextContent(i18nT('components.updatePill.did_not_install'))
  })

  it('an install undone without a restart shows too', async () => {
    await mount({ state: { state: 'error', phase: 'install', message: 'rejected' } })
    await waitFor(() => expect(pill()).toHaveTextContent(i18nT('components.updatePill.did_not_install')))
  })

  it('a null gateway verdict never shows it', async () => {
    await mount({ status: { update_available: null } })
    expect(pill()).not.toBeInTheDocument()
  })

  it('appears on a gateway update', async () => {
    await mount({ status: { update_available: true } })
    expect(pill()).toBeInTheDocument()
  })

  it('a container below its minimum version lights it when a pullable image reaches the floor', async () => {
    const required = { update_available: null, update_required: true, update_image_version: '2.0.0', update_image_command: 'docker pull x:2.0.0', update_min_version: '1.5.0' }
    await mount({ status: required })
    expect(pill()).toBeInTheDocument()
  })

  it('a container image below the floor, or with no pull command, does not light it', async () => {
    const r = await mount({ status: { update_available: null, update_required: true, update_image_version: '1.0.0', update_image_command: 'docker pull x:1.0.0', update_min_version: '1.5.0' } })
    expect(pill()).not.toBeInTheDocument()
    r.unmount()
    await mount({ status: { update_available: null, update_required: true, update_image_version: '2.0.0' } })
    expect(pill()).not.toBeInTheDocument()
  })

  it('a gateway that only waits for a restart lights it, even with no newer build on offer', async () => {
    await mount({ status: { update_available: false, update_restart_ready: true } })
    expect(pill()).toBeInTheDocument()
    expect(pill()).toHaveTextContent(i18nT('components.updatePill.update_ready'))
  })

  it('reads "Update ready" once the update is staged, not "Update available"', async () => {
    await mount({ status: { update_available: true, update_restart_ready: true } })
    expect(pill()).toHaveTextContent(i18nT('components.updatePill.update_ready'))
    expect(pill()).not.toHaveTextContent(i18nT('components.updatePill.update_available'))
  })

  it('an armed update reads "Update when I restart" and lights the pill with no newer build', async () => {
    await mount({ status: { update_available: false, update_armed_version: '9.9.9' } })
    expect(pill()).toHaveTextContent(i18nT('components.updatePill.update_when_i_restart'))
  })

  it('reads "Installing update…" while the gateway builds an update, and leaves it when the install ends', async () => {
    const { store } = await mount({ status: { update_available: true } })
    act(() => { store.dispatch(setUpdateProgress({ step: 'building', detail: 'Building…' })) })
    expect(pill()).toHaveTextContent(i18nT('components.updatePill.installing'))
    act(() => { store.dispatch(setUpdateProgress({ step: 'failed', detail: 'wheel SHA-256 mismatch' })) })
    expect(pill()).toHaveTextContent(i18nT('components.updatePill.update_available'))
    act(() => { store.dispatch(setUpdateProgress({ step: 'done', detail: 'v9.9.9 installed. Restart to use it.' })) })
    expect(pill()).not.toHaveTextContent(i18nT('components.updatePill.installing'))
  })

  it('leaves "Installing update…" when an automatic install ends without a frame of its own', async () => {
    // Deferred, stopped or incompatible: the gateway clears its progress and
    // tells every tab with a `cleared` frame.
    const { store } = await mount({ status: { update_available: true } })
    act(() => { handleUpdateProgress(store.dispatch, { step: 'building', detail: 'Building…' }) })
    expect(pill()).toHaveTextContent(i18nT('components.updatePill.installing'))
    act(() => { handleUpdateProgress(store.dispatch, { step: 'cleared', detail: '' }) })
    expect(store.getState().dashboard.updateProgress).toBeNull()
    expect(pill()).toHaveTextContent(i18nT('components.updatePill.update_available'))
  })

  it('appears on a desktop update', async () => {
    await mount({ desktop: true })
    expect(pill()).toBeInTheDocument()
  })

  it('reads "Installing update…" while the desktop app installs on its quit', async () => {
    // It used to fall through to "Update available" for the whole install.
    await mount({ desktop: true, state: { state: 'installing', version: '9.9.9', stage: 'preparing', reopens: true } })
    await waitFor(() => expect(pill()).toHaveTextContent(i18nT('components.updatePill.installing')))
  })

  it('shows live percent while the desktop build downloads', async () => {
    await mount({ desktop: true, state: { state: 'downloading', version: '9.9.9', percent: 41.6 } })
    // React Query batches cache notifications, so the label lands a tick
    // after setQueryData — poll rather than assert synchronously.
    await waitFor(() => expect(pill()).toHaveTextContent('42'))
  })

  it('says that the update is prepared once the app unpacks what it downloaded', async () => {
    await mount({ desktop: true, state: { state: 'downloading', version: '9.9.9', stage: 'preparing' } })
    await waitFor(() => expect(pill()?.textContent).toBe('Preparing the update.'))
  })

  it('marks its label for the desktop top bar to fold it, keeping the pill named', async () => {
    // index.css's last actions-group rung (`tb-drop-update-label`) hides the
    // label so the pill cannot push the bell out; the icon and the
    // aria-label still carry the meaning.
    await mount({ status: { update_available: true } })
    const label = pill()!.querySelector('.tb-drop-update-label')
    expect(label).not.toBeNull()
    expect(label!.textContent).not.toBe('')
    expect(pill()).toHaveAccessibleName()
  })

  it('flips to update-ready once the build is staged', async () => {
    await mount({ desktop: true, state: { state: 'downloaded', version: '9.9.9' } })
    // Pinned via the catalog key's EN value so a copy tweak fails loudly here.
    await waitFor(() => expect(pill()).toHaveTextContent('Update ready'))
  })

  it('clicking deep-links to Settings › About', async () => {
    await mount({ status: { update_available: true } })
    fireEvent.click(pill()!)
    expect(navigate).toHaveBeenCalledWith('/settings/about')
  })

  it('shows its hint in the page, since the desktop drag band never paints a title', async () => {
    await mount({ status: { update_available: true } })
    expect(pill()).not.toHaveAttribute('title')
    act(() => { pill()!.focus() })
    expect(await screen.findByRole('tooltip')).toHaveTextContent(i18nT('components.updatePill.open_update_settings'))
  })
})

describe('UpdatePill leave guard and phone label', () => {
  function DraftPage({ ask }: { ask: () => boolean }) {
    useRegisterNavigationLeaveGuard(ask)
    return null
  }

  async function mountGuarded(ask: () => boolean, element = <UpdatePill />) {
    const store = createTestStore()
    store.dispatch(sseStatus({ update_available: true } as StatusData))
    return renderWithProviders(
      <NavigationLeaveGuardProvider><DraftPage ask={ask} />{element}</NavigationLeaveGuardProvider>,
      { store },
    )
  }

  it('asks the page first and stays put when the page keeps its draft', async () => {
    // Settings › About unmounts the page on screen: an unsaved New crewmate
    // draft must get the same confirm as every other leave.
    const ask = vi.fn(() => false)
    await mountGuarded(ask)
    fireEvent.click(pill()!)
    expect(ask).toHaveBeenCalledTimes(1)
    expect(navigate).not.toHaveBeenCalled()
  })

  it('leaves for Settings › About once the page agrees', async () => {
    const ask = vi.fn(() => true)
    await mountGuarded(ask)
    fireEvent.click(pill()!)
    expect(navigate).toHaveBeenCalledWith('/settings/about')
  })

  it('guards the overflow-menu row the same way', async () => {
    const ask = vi.fn(() => false)
    await mountGuarded(ask, (
      <DropdownMenu open>
        <DropdownMenuTrigger>menu</DropdownMenuTrigger>
        <DropdownMenuContent><UpdatePill variant="menu-item" /></DropdownMenuContent>
      </DropdownMenu>
    ))
    fireEvent.click(await screen.findByTestId('update-menu-item'))
    expect(ask).toHaveBeenCalled()
    expect(navigate).not.toHaveBeenCalled()
  })

  it('keeps its text at every width when showLabel is set (the phone Crewmates bar)', async () => {
    const store = createTestStore()
    store.dispatch(sseStatus({ update_available: true } as StatusData))
    renderWithProviders(<UpdatePill showLabel />, { store })
    expect(pill()!.querySelector('.tb-drop-update-label')).toBeNull()
    expect(pill()).toHaveTextContent('Update available')
    // Bounded, so a long label or locale truncates instead of crowding the
    // crewmate header out of a 320px bar; the full label stays in the hint.
    expect(pill()!.className).toMatch(/(^|\s)max-w-\[88px\](\s|$)/)
    expect(pill()!.className).toMatch(/(^|\s)min-w-0(\s|$)/)
    expect(pill()!.querySelector('span')!.className).toMatch(/(^|\s)truncate(\s|$)/)
    expect(pill()).toHaveAccessibleDescription('Update available')
  })
})
