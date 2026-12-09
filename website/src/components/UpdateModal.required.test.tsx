/**
 * UpdateModal below the minimum version (`update_required` on the status
 * frame): the "update ready" dialog for a downloaded build that reaches the
 * minimum cannot be closed until the person sets it to install on quit.
 */
import { screen, fireEvent, waitFor, act, within } from '@testing-library/react'
import { renderWithProviders, createTestStore } from '../test/helpers'
import { sseStatus } from '../store/dashboardSlice'
import { i18nT } from '../i18n/t'
import { updateInfoQuery } from '../api/updateInfoQuery'
import UpdateModal from './UpdateModal'
import type { UpdateState } from '../hooks/useUpdateSubscription'
import type { StatusData } from '../types'

const install = vi.fn<() => Promise<unknown>>()
const relaunch = vi.fn<() => Promise<{ ok: boolean; error?: string }>>()

// The policy floor and the feed floor reach the dialog as these same two fields.
const FLOOR: Partial<StatusData> = { update_required: true, update_min_version: '9.0.0' }
const NO_FLOOR: Partial<StatusData> = { update_required: false, update_min_version: '' }
const downloaded: UpdateState = { state: 'downloaded', version: '9.9.9' }
const armed: UpdateState = { ...downloaded, armed: true }

function setBridge(bridge: Record<string, unknown> = { armsOnQuit: true, install, relaunch }) {
  ;(window as unknown as { updateAPI?: unknown }).updateAPI = bridge
}

/** `info`: the updater info already in the shared cache, as the app seeds it at boot. */
async function mount(update: UpdateState, status: Partial<StatusData> = FLOOR, held = false, info?: UpdateInfo) {
  const store = createTestStore()
  store.dispatch(sseStatus(status as StatusData))
  const rendered = renderWithProviders(<UpdateModal held={held} />, { store })
  if (info) rendered.queryClient.setQueryData(updateInfoQuery.queryKey, info)
  // React Query hands a cache write to the component on a later tick.
  await act(async () => { rendered.queryClient.setQueryData(['update-state'], update) })
  await act(async () => { await new Promise(r => setTimeout(r, 0)) })
  return rendered
}

const dialog = () => screen.queryByRole('dialog')
const button = (key: string) => screen.queryByRole('button', { name: i18nT(key) })

/** The dialog says the update is required and no route closes it. */
function expectLocked(action: string) {
  expect(dialog()).toHaveAccessibleName(i18nT('components.updateFoundModal.update_required'))
  expect(screen.getByTestId('update-modal-required-note')).toHaveTextContent('9.0.0')
  // The one control left is the button that installs the build.
  const buttons = screen.getAllByRole('button')
  expect(buttons).toHaveLength(1)
  expect(buttons[0]).toHaveAccessibleName(i18nT(action))
  const backdrop = dialog()!.parentElement!
  fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' })
  fireEvent.click(backdrop)
  fireEvent.keyDown(backdrop, { key: 'Enter' })
  expect(dialog()).toBeInTheDocument()
}

/** The closable dialog: an X, and Later closes it. `required`: it still says the update is required. */
function expectOrdinary(required = false) {
  const title = expect(dialog())
  ;(required ? title : title.not).toHaveAccessibleName(i18nT('components.updateFoundModal.update_required'))
  expect(screen.queryAllByTestId('update-modal-required-note')).toHaveLength(required ? 1 : 0)
  expect(button('components.updateModal.dismiss')).toBeInTheDocument()
  fireEvent.click(button('components.updateModal.later')!)
  expect(dialog()).not.toBeInTheDocument()
}

beforeEach(() => {
  install.mockReset()
  install.mockResolvedValue({ ok: true })
  relaunch.mockReset()
  relaunch.mockResolvedValue({ ok: true })
  setBridge()
})

afterEach(() => {
  delete (window as unknown as { updateAPI?: unknown }).updateAPI
})

describe('UpdateModal below the minimum version', () => {
  it('a downloaded build that reaches the floor cannot be closed until its button arms the install', async () => {
    const { queryClient } = await mount(downloaded)
    expectLocked('components.updateModal.install_on_quit')
    fireEvent.click(button('components.updateModal.install_on_quit')!)
    await waitFor(() => expect(install).toHaveBeenCalledTimes(1))
    // The shell confirms the arm: the dialog stays, says it installs on quit, and can be closed.
    await act(async () => { queryClient.setQueryData(['update-state'], armed) })
    expect(await screen.findByTestId('update-modal-armed')).toBeInTheDocument()
    expect(relaunch).not.toHaveBeenCalled()
    expectOrdinary(true)
  })

  it('an armed build that reaches the floor is the closable dialog, still titled required, with its restart button', async () => {
    await mount(armed)
    expect(button('components.updateModal.restart_now')).toBeInTheDocument()
    expectOrdinary(true)
  })

  it('a refused restart on a required build keeps the closable dialog, and its agent hand-off closes it', async () => {
    relaunch.mockResolvedValue({ ok: false, error: 'relaunch refused' })
    await mount(armed)
    fireEvent.click(button('components.updateModal.restart_now')!)
    const notice = await screen.findByTestId('update-modal-restart-error')
    expect(button('components.updateModal.later')).toBeInTheDocument()
    fireEvent.click(within(notice).getByRole('button', { name: i18nT('components.askAgent.ask_the_agent') }))
    await waitFor(() => expect(dialog()).not.toBeInTheDocument())
  })

  it('an armed build on a shell that cannot restart is the closable dialog', async () => {
    setBridge({ armsOnQuit: true, install })
    await mount(armed)
    expect(screen.getByTestId('update-modal-armed')).toBeInTheDocument()
    expectOrdinary(true)
  })

  it('a shell that cannot arm on quit keeps the closable dialog', async () => {
    setBridge({ install })
    await mount(downloaded)
    expect(screen.getByTestId('update-modal-app-too-old')).toBeInTheDocument()
    expectOrdinary(true)
  })

  it('a failed arm request keeps the ordinary dialog, and its agent hand-off still closes it', async () => {
    install.mockRejectedValue(new Error('ipc failed'))
    await mount(downloaded)
    fireEvent.click(button('components.updateModal.install_on_quit')!)
    const notice = await screen.findByTestId('update-modal-install-error')
    expect(screen.queryByTestId('update-modal-required-note')).toBeNull()
    expect(button('components.updateModal.later')).toBeInTheDocument()
    fireEvent.click(within(notice).getByRole('button', { name: i18nT('components.askAgent.ask_the_agent') }))
    await waitFor(() => expect(dialog()).not.toBeInTheDocument())
  })

  it('a downloaded build still below the floor keeps the ordinary dialog', async () => {
    // Installing 8.9.0 would leave the app below 9.0.0, so nothing here ends a lock.
    await mount({ ...downloaded, version: '8.9.0' })
    expectOrdinary()
  })

  it('a downloaded build whose version cannot be ordered keeps the ordinary dialog', async () => {
    await mount({ ...downloaded, version: 'v9.9.9' })
    expectOrdinary()
  })

  it('a replayed downloaded state opens the locked dialog again after a reload', async () => {
    await mount({ ...downloaded, replayed: true })
    expectLocked('components.updateModal.install_on_quit')
  })

  it('a replayed armed state stays closed: the install is already set', async () => {
    await mount({ ...armed, replayed: true })
    expect(dialog()).toBeNull()
  })

  it('a promoted stable build with an insider stamp reaches its own floor', async () => {
    // Stable promotes a soaked candidate without re-stamping it: on the stable
    // channel 9.0.0-insider.13 IS the 9.0.0 release.
    setBridge({ armsOnQuit: true, install, relaunch, getInfo: async () => ({ channel: 'stable' }) })
    await mount({ ...downloaded, version: '9.0.0-insider.13' })
    await waitFor(() => expect(screen.getByTestId('update-modal-required-note')).toBeInTheDocument())
    expectLocked('components.updateModal.install_on_quit')
  })

  it('the same stamp on the insider channel is a prerelease below the floor', async () => {
    await mount({ ...downloaded, version: '9.0.0-insider.13' }, FLOOR, false, { channel: 'insider' })
    expectOrdinary()
  })

  it('an earlier Later does not keep the dialog shut once the update is required', async () => {
    const { store } = await mount(downloaded, NO_FLOOR)
    fireEvent.click(button('components.updateModal.later')!)
    expect(dialog()).not.toBeInTheDocument()
    await act(async () => { store.dispatch(sseStatus(FLOOR as StatusData)) })
    expectLocked('components.updateModal.install_on_quit')
    // The arm then fails: the reopened dialog stays, with the failure notice.
    install.mockRejectedValue(new Error('ipc failed'))
    fireEvent.click(button('components.updateModal.install_on_quit')!)
    expect(await screen.findByTestId('update-modal-install-error')).toBeInTheDocument()
    expectOrdinary()
  })

  it('still waits its turn behind another update dialog, and stands down for an edition widget', async () => {
    await mount(downloaded, FLOOR, true)
    expect(dialog()).toBeNull()
    await mount({ ...downloaded, updatePrompts: 'edition' })
    expect(dialog()).toBeNull()
  })
})

describe('UpdateModal with no update required', () => {
  it('keeps the ordinary dialog and reads no updater info', async () => {
    const getInfo = vi.fn().mockResolvedValue({ channel: 'stable' })
    setBridge({ armsOnQuit: true, install, relaunch, getInfo })
    await mount(downloaded, NO_FLOOR)
    expect(dialog()).toHaveAccessibleName(i18nT('components.updateModal.update_ready'))
    expect(getInfo).not.toHaveBeenCalled()
    expectOrdinary()
  })

  it('a replayed downloaded state stays closed', async () => {
    await mount({ ...downloaded, replayed: true }, NO_FLOOR)
    expect(dialog()).toBeNull()
  })
})
