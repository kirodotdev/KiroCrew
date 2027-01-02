import { act, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { onlineManager } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { api } from '../../api/client'
import FirstRunSignInHold, { useFirstRunSignInHold } from '../../components/FirstRunSignInHold'
import { LeftForSettingsContext } from '../../components/KiroPrerequisiteSettingsExit'
import { probe, status } from '../../test/KiroPrerequisiteGateTestUtils'
import { useTheme } from '../../hooks/useTheme'
import { renderWithProviders } from '../../test/helpers'
import { FirstRunChapters, requestOnboardingReplay, useFirstRunChapters } from './firstRun'

const boot = (over: object = {}) => ({ onboarded: false, import_onboarded: false, first_run_cards: true, ...over })
const DONE = boot({ onboarded: true, import_onboarded: true })
const scan = (detected: boolean) => ({
  sources: [{ id: 'claude_code', name: 'Claude Code', detected, categories: detected ? [{ id: 'skills', label: 'Skills', count: 1 }] : [] }],
  skipped: [], merge_only: true,
}) as never

/** First run on the real `useTheme`, gated on the owner as the app shell gates it. */
function Host({ owner = true }: { owner?: boolean }) {
  const { onboarded, importOnboarded, themeBootReady, firstRunCards, markOnboarded, markImportOnboarded } = useTheme()
  const firstRun = useFirstRunChapters({
    onboarded, importOnboarded, markOnboarded, noScreens: firstRunCards,
    themeBootReady: themeBootReady && owner, hostStateUnread: !owner, ownerCheckFailed: !owner,
  })
  return <FirstRunChapters firstRun={firstRun} onboarded={onboarded} markOnboarded={markOnboarded} markImportOnboarded={markImportOnboarded} />
}

/** The host behind the real setup step of a first run, as the prerequisite gate mounts it. */
function HeldHost() {
  const prerequisite = status({ initial_setup_complete: false, setup_allowed: true })
  const hold = useFirstRunSignInHold(prerequisite, false)
  return <FirstRunSignInHold hold={hold} status={prerequisite} resolved><Host /></FirstRunSignInHold>
}

// Every wait below sits behind at least two requests in a row, named at each one.
const CHAIN = { timeout: 5000 }

/** The import asks for its scan when it opens, and the tour for the config. */
function expectNoScreenOpened() {
  expect(api.onboardingImportScan).not.toHaveBeenCalled()
  expect(api.kirocrewConfig).not.toHaveBeenCalled()
}

describe('first run with the first_run_cards preview on', () => {
  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    vi.spyOn(api, 'themes').mockResolvedValue({ themes: [] } as never)
    vi.spyOn(api, 'themeBoot').mockResolvedValue(boot() as never)
    vi.spyOn(api, 'updateThemeConfig').mockResolvedValue(DONE as never)
    vi.spyOn(api, 'onboardingImportScan').mockResolvedValue(scan(true))
    vi.spyOn(api, 'onboardingImportState').mockResolvedValue({ ok: true } as never)
    vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ dashboard: { user_role: '', user_technical_level: '' } } as never)
    vi.spyOn(api, 'reportOnboardingStep').mockResolvedValue(undefined as never)
  })

  it.each([
    ['a new install', false],
    ['an install with the import done and the tour not', true],
  ])('%s ends first run in one save, with no screen', async (_name, importDone) => {
    if (importDone) localStorage.setItem('mc-import-onboarded', '1')
    let answer!: (value: never) => void
    vi.spyOn(api, 'themeBoot').mockReturnValue(new Promise<never>(resolve => { answer = resolve }))
    const { queryClient } = renderWithProviders(<Host />)
    await waitFor(() => expect(api.themeBoot).toHaveBeenCalled())
    expectNoScreenOpened()
    expect(api.updateThemeConfig).not.toHaveBeenCalled()

    // The browser says that it is offline: the gateway can be on this computer.
    onTestFinished(() => { onlineManager.setOnline(true) })
    act(() => { onlineManager.setOnline(false) })
    await act(async () => { answer(boot({ import_onboarded: importDone }) as never) })

    // Chain: the boot answer -> the save -> its answer taken as the boot answer.
    await waitFor(() => expect(localStorage.getItem('mc-onboarded')).toBe('1'), CHAIN)
    expect(localStorage.getItem('mc-import-onboarded')).toBe('1')
    expect(queryClient.getQueryData(['theme-boot'])).toEqual(DONE)
    expect(vi.mocked(api.updateThemeConfig).mock.calls).toEqual([[{ onboarded: true, import_onboarded: true }]])
    expectNoScreenOpened()
  })

  it('with the preview off the import opens and nothing is saved', async () => {
    vi.spyOn(api, 'themeBoot').mockResolvedValue(boot({ first_run_cards: false }) as never)
    renderWithProviders(<Host />)
    // Chain: the boot answer -> the import opens -> its scan.
    expect(await screen.findByRole('heading', { name: 'Choose sources' }, CHAIN)).toBeInTheDocument()
    expect(api.updateThemeConfig).not.toHaveBeenCalled()
  })

  it('a failed owner check shows its notice, saves nothing and opens nothing', async () => {
    const { queryClient } = renderWithProviders(<Host owner={false} />)
    await waitFor(() => expect(queryClient.getQueryData(['theme-boot'])).toEqual(boot()))
    expect(screen.getByTestId('first-run-owner-check-error')).toBeInTheDocument()
    expect(api.updateThemeConfig).not.toHaveBeenCalled()
    expectNoScreenOpened()
  })

  it('a refused save is said once, and an import from Settings leads to no tour', async () => {
    vi.spyOn(api, 'updateThemeConfig').mockRejectedValue(new Error('refused'))
    const { store } = renderWithProviders(<Host />)
    // Chain: the boot answer -> the save -> its refusal.
    await waitFor(() => expect(store.getState().chat.agentSwitchNotice).toEqual({
      message: "Your setup choices are saved, but setup couldn't be marked as done. Reload the page to try again.", error: true,
    }), CHAIN)
    expectNoScreenOpened()

    act(() => { window.dispatchEvent(new CustomEvent('mc-start-import')) })
    // Chain: the import opens -> its scan; then its completion write -> it closes.
    await userEvent.click(await screen.findByRole('button', { name: 'Skip import' }, CHAIN))

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument(), CHAIN)
    expect(api.kirocrewConfig).not.toHaveBeenCalled()
    expect(api.updateThemeConfig).toHaveBeenCalledTimes(1)
  })

  it('the tour that /onboarding asked for stays when the save answers in the middle', async () => {
    vi.spyOn(api, 'onboardingImportScan').mockResolvedValue(scan(false))
    let answer!: (value: never) => void
    vi.spyOn(api, 'updateThemeConfig').mockReturnValue(new Promise<never>(resolve => { answer = resolve }))
    requestOnboardingReplay()
    renderWithProviders(<Host />)
    // Chain: the boot answer -> the held replay -> the empty import scan -> its completion write -> the tour.
    await screen.findByText('Pick your look', {}, CHAIN)

    await act(async () => { answer(DONE as never) })

    // Chain: the save's answer -> the page's flags; then the next step, behind the config read.
    await waitFor(() => expect(localStorage.getItem('mc-onboarded')).toBe('1'), CHAIN)
    await userEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByRole('radio', { name: 'Developer' }, CHAIN)).toBeInTheDocument()
  })

  it('a look picked while the save is out stays when the older look comes back with its answer', async () => {
    vi.spyOn(api, 'themeBoot').mockResolvedValue(boot({ mode: 'dark' }) as never)
    vi.spyOn(api, 'onboardingImportScan').mockResolvedValue(scan(false))
    let answer!: (value: never) => void
    // The first write is the end of first run; the look's own writes after it answer at once.
    vi.spyOn(api, 'updateThemeConfig').mockReturnValueOnce(new Promise<never>(resolve => { answer = resolve }))
    requestOnboardingReplay()
    renderWithProviders(<Host />)
    // Chain: the boot answer -> the held replay -> the empty import scan -> its completion write -> the tour.
    await screen.findByText('Pick your look', {}, CHAIN)
    await userEvent.click(screen.getByRole('radio', { name: 'Light' }))
    expect(localStorage.getItem('mc-theme')).toBe('light')

    await act(async () => { answer({ ...DONE, mode: 'dark' } as never) })

    // Chain: the save's answer -> the page's flags.
    await waitFor(() => expect(localStorage.getItem('mc-onboarded')).toBe('1'), CHAIN)
    expect(localStorage.getItem('mc-theme')).toBe('light')
    expect(document.documentElement.dataset.mode).toBe('light')
  })

  it('a flag that config.local.json holds at false is no refused save: nothing is said', async () => {
    vi.spyOn(api, 'updateThemeConfig').mockResolvedValue(boot({ onboarded: true }) as never)
    const { queryClient, store } = renderWithProviders(<Host />)
    // Chain: the boot answer -> the save -> its answer, with one flag still unset.
    await waitFor(() => expect(queryClient.getQueryData(['theme-boot'])).toEqual(boot({ onboarded: true })), CHAIN)
    await act(async () => {})
    expect(store.getState().chat.agentSwitchNotice).toBeNull()
    expect(api.updateThemeConfig).toHaveBeenCalledTimes(1)
    expectNoScreenOpened()
  })

  it('a page load that left a blocked setup screen for Settings saves nothing and opens nothing', async () => {
    const { queryClient } = renderWithProviders(<LeftForSettingsContext.Provider value><Host /></LeftForSettingsContext.Provider>)
    await waitFor(() => expect(queryClient.getQueryData(['theme-boot'])).toEqual(boot()), CHAIN)
    await act(async () => {})
    expect(api.updateThemeConfig).not.toHaveBeenCalled()
    expectNoScreenOpened()
  })

  it('saves only once the setup step has let the app go', async () => {
    let answer!: (value: never) => void
    vi.spyOn(api, 'kasBundleStatus').mockReturnValue(new Promise<never>(resolve => { answer = resolve }))
    const { queryClient } = renderWithProviders(<HeldHost />)
    await waitFor(() => expect(queryClient.getQueryData(['theme-boot'])).toEqual(boot()), CHAIN)
    await act(async () => {})
    expect(api.updateThemeConfig).not.toHaveBeenCalled()

    // Another harness runs and no sign-in is needed: the step lets go by itself.
    await act(async () => { answer({ enabled: false, engine_choice: 'kiro_cli', chat_needs_sign_in: false } as never) })

    // Chain: the bundle answer -> the hold lets go -> the save -> its answer.
    await waitFor(() => expect(localStorage.getItem('mc-onboarded')).toBe('1'), CHAIN)
    expect(api.updateThemeConfig).toHaveBeenCalledTimes(1)
    expectNoScreenOpened()
  })

  it.each([
    ['harness status', () => { vi.spyOn(api, 'kasBundleStatus').mockRejectedValue(new Error('unread')) }],
    ['sign-in status', () => {
      vi.spyOn(api, 'kasBundleStatus').mockResolvedValue({ enabled: false, engine_choice: 'kiro_cli', chat_needs_sign_in: true } as never)
      vi.spyOn(api, 'kasLoginStatus').mockRejectedValue(new Error('unread'))
    }],
  ])('an unreadable %s keeps the chapters and saves nothing, as "Set up later" does', async (_name, unreadable) => {
    unreadable()
    renderWithProviders(<HeldHost />)
    // Chain: the bundle answer -> the sign-in status -> the step lets go -> the import opens -> its scan.
    expect(await screen.findByRole('heading', { name: 'Choose sources' }, CHAIN)).toBeInTheDocument()
    expect(api.updateThemeConfig).not.toHaveBeenCalled()
  })

  it('a harness saved while the sign-in status is unreadable ends first run in one save, with no screen', async () => {
    vi.spyOn(api, 'kasBundleStatus').mockResolvedValue({ enabled: true, engine_choice: 'engine', chat_needs_sign_in: true } as never)
    vi.spyOn(api, 'kasLoginStatus').mockRejectedValue(new Error('unread'))
    vi.spyOn(api, 'acpBackends').mockResolvedValue({ backends: [probe({ id: 'strands', policy_id: 'strands', installed: 'installed', independent_setup: true })] })
    vi.spyOn(api, 'patchConfig').mockResolvedValue({} as never)
    const { queryClient } = renderWithProviders(<HeldHost />)
    // Chain: the bundle answer -> the setup step -> its own read of the sign-in status, which fails.
    await waitFor(() => expect(queryClient.getQueryState(['kas-login'])?.status).toBe('error'), CHAIN)
    await userEvent.click(screen.getByTestId('harness-setup-bring-your-harness'))
    await userEvent.click(await screen.findByRole('radio', { name: /Strands/ }, CHAIN))
    await userEvent.click(screen.getByTestId('harness-setup-continue'))
    await userEvent.click(await screen.findByTestId('harness-setup-start', {}, CHAIN))

    // Chain: the step lets go -> the save -> its answer.
    await waitFor(() => expect(localStorage.getItem('mc-onboarded')).toBe('1'), CHAIN)
    expect(vi.mocked(api.updateThemeConfig).mock.calls).toEqual([[{ onboarded: true, import_onboarded: true }]])
    expect(api.onboardingImportScan).not.toHaveBeenCalled()
  })

  it('a reload in the middle of the tour brings back the answers that were not saved', async () => {
    localStorage.setItem('mc-import-onboarded', '1')
    sessionStorage.setItem('mc-onboarding-step', '2')
    sessionStorage.setItem('mc-onboarding-profile', JSON.stringify({ role: 'other', other: 'Beekeeper' }))
    vi.spyOn(api, 'patchConfig').mockResolvedValue({} as never)
    vi.spyOn(api, 'themeBoot').mockResolvedValue(boot({ import_onboarded: true }) as never)
    const { rerender } = renderWithProviders(<Host />)
    // Chain: the boot answer -> the tour at its step -> the config read behind it.
    expect(await screen.findByDisplayValue('Beekeeper', {}, CHAIN)).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Continue' }))
    // Chain: the answers' save -> the next step. The page drawn again then still leaves the end to the tour.
    await screen.findByRole('button', { name: 'Next' }, CHAIN)
    expect(api.patchConfig).toHaveBeenCalledWith('dashboard.user_role_other', 'Beekeeper')
    rerender(<Host />)
    await act(async () => {})
    expect(screen.getByRole('button', { name: 'Next' })).toBeInTheDocument()
    expect(api.updateThemeConfig).not.toHaveBeenCalled()
  })

  it('Set up later keeps the tour, whose last card names the sign-in', async () => {
    vi.spyOn(api, 'onboardingImportScan').mockResolvedValue(scan(false))
    vi.spyOn(api, 'kasBundleStatus').mockResolvedValue({ enabled: true, engine_choice: 'engine', chat_needs_sign_in: true } as never)
    vi.spyOn(api, 'kasLoginStatus').mockResolvedValue({ authenticated: false, provider: null, identity: null, transport: 'loopback' } as never)
    vi.spyOn(api, 'acpBackends').mockResolvedValue({ backends: [] } as never)
    renderWithProviders(<HeldHost />)
    // Chain: the bundle answer -> the setup step.
    await userEvent.click(await screen.findByTestId('harness-setup-later', {}, CHAIN))

    // Chain: the empty import scan -> its completion write -> the tour, each step of it behind the config read.
    await screen.findByText('Pick your look', {}, CHAIN)
    expect(api.updateThemeConfig).not.toHaveBeenCalledWith(expect.objectContaining({ onboarded: true }))
    await userEvent.click(screen.getByRole('button', { name: 'Continue' }))
    await screen.findByRole('radio', { name: 'Developer' }, CHAIN)
    await userEvent.click(screen.getByRole('button', { name: 'Continue' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Next' }, CHAIN))
    await userEvent.click(await screen.findByRole('button', { name: 'Next' }, CHAIN))
    expect(await screen.findByText(/^Almost ready/, {}, CHAIN)).toBeInTheDocument()
  })
})
