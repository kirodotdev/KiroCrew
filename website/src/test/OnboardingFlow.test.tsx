import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, waitFor, act } from '@testing-library/react'
import { useQuery } from '@tanstack/react-query'
import { useLocation, useNavigate } from 'react-router-dom'
import { renderWithProviders } from './helpers'
import OnboardingFlow from '../components/OnboardingFlow'
import Modal from '../components/Modal'
import { NavigationLeaveGuardProvider, useRegisterNavigationLeaveGuard } from '../components/NavigationLeaveGuard'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { api } from '../api/client'
import { ApiError, CONFIG_UNREADABLE_URL, FILE_PENDING_REVIEW_URL, filePendingReviewMessage } from '../api/apiError'
import { LIQUID_GLASS_SEEDED_KEY, LIQUID_GLASS_STORAGE_KEY } from '../utils/liquidGlass'
import { lookPreviewSrc } from '../utils/lookPreview'
import { i18nT } from '../i18n/t'

// Partial api mock: profile read/write + theme boot. Everything else keeps its
// real implementation (ThemeProvider's ancillary fetches no-op in jsdom).
vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      kirocrewConfig: vi.fn().mockResolvedValue({
        dashboard: { user_role: '', user_technical_level: '' },
      }),
      patchConfig: vi.fn().mockResolvedValue({}),
      kasBundleStatus: vi.fn().mockResolvedValue({ chat_needs_sign_in: false }),
      themeBoot: vi.fn().mockResolvedValue({ mode: '', color: '', onboarded: false }),
      beaconStatus: vi.fn().mockResolvedValue({
        enabled: true,
        would_send: true,
        reason: 'ready',
        endpoint_configured: true,
        env_override: false,
        env_var: 'KIROCREW_TELEMETRY_DISABLED',
      }),
    },
  }
})

const patchConfig = vi.mocked(api.patchConfig)
const kirocrewConfig = vi.mocked(api.kirocrewConfig)

// The flow saves its first-run step in localStorage so a reload resumes it;
// the store outlives a test, so start each one from step 1. Every first-run
// mount seeds the Translucent panels default, which writes localStorage and
// the <html> attribute, so clear those too: a test reads them whatever ran
// before it.
beforeEach(() => {
  localStorage.removeItem('mc-onboarding-step')
  sessionStorage.removeItem('mc-onboarding-step')
  sessionStorage.removeItem('mc-onboarding-profile')
  localStorage.removeItem(LIQUID_GLASS_STORAGE_KEY)
  localStorage.removeItem(LIQUID_GLASS_SEEDED_KEY)
  document.documentElement.removeAttribute('data-reduce-transparency')
})

const advanceToStep2 = () => {
  fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
  expect(screen.getByText('Tell Kiro about you')).toBeInTheDocument()
}

describe('OnboardingFlow — About You step', () => {
  beforeEach(() => {
    // Full reset + re-arm defaults so per-test overrides (mockRejectedValue)
    // can't leak across tests.
    patchConfig.mockReset()
    patchConfig.mockResolvedValue({})
    kirocrewConfig.mockReset()
    kirocrewConfig.mockResolvedValue({
      dashboard: { user_role: '', user_technical_level: '' },
    })
  })

  it('step 1 → Next shows the About You modal with role and technical options', () => {
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    expect(screen.getByText('Pick your look')).toBeInTheDocument()
    advanceToStep2()
    expect(screen.getByText('Your role')).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'UX Designer' })).toBeInTheDocument()
    expect(screen.getByText('How technical are you?')).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'I write code' })).toBeInTheDocument()
  })

  it('persists selected role + technical level on Next and advances to the tour', async () => {
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('radio', { name: 'UX Designer' }))
    fireEvent.click(screen.getByRole('radio', { name: 'Somewhat' }))
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    await waitFor(() => {
      expect(patchConfig).toHaveBeenCalledWith('dashboard.user_role', 'designer')
      expect(patchConfig).toHaveBeenCalledWith(
        'dashboard.user_technical_level',
        'somewhat-technical',
      )
    })
    // Tour popover (step 3) is up next
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
  })

  it('does not write config when nothing was selected', async () => {
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
    expect(patchConfig).not.toHaveBeenCalled()
  })

  it('a second click on the selected answer keeps it selected', async () => {
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    const chip = screen.getByRole('radio', { name: 'Developer' })
    fireEvent.click(chip)
    fireEvent.click(chip)
    expect(chip).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
    expect(patchConfig).toHaveBeenCalledWith('dashboard.user_role', 'developer')
  })

  it('on a replay, clicking the preselected answer again does not clear it', async () => {
    kirocrewConfig.mockResolvedValue({
      dashboard: { user_role: 'developer', user_technical_level: 'codes' },
    })
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    const chip = await screen.findByRole('radio', { name: 'Developer', checked: true })
    fireEvent.click(chip)
    expect(chip).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
    expect(patchConfig).not.toHaveBeenCalled()
  })

  it('a reload during the tour resumes the same step instead of step 1', async () => {
    const first = renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
    first.unmount()
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
    expect(screen.queryByText('Pick your look')).not.toBeInTheDocument()
  })

  it('a reload on About You keeps the unsaved answers, and Continue then saves them', async () => {
    const first = renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('radio', { name: 'Other' }))
    fireEvent.change(screen.getByLabelText('Describe your role'), { target: { value: 'founder' } })
    fireEvent.click(screen.getByRole('radio', { name: 'I write code' }))
    first.unmount()
    // An older saved answer must neither replace the picks nor hide them from the save.
    kirocrewConfig.mockResolvedValue({ dashboard: { user_role: 'designer', user_technical_level: '' } })
    const { queryClient } = renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    await waitFor(() => expect(queryClient.getQueryData(['kirocrewConfig'])).toBeDefined())
    expect(screen.getByRole('radio', { name: 'Other' })).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByLabelText('Describe your role')).toHaveValue('founder')
    expect(screen.getByRole('radio', { name: 'I write code' })).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
    expect(patchConfig).toHaveBeenCalledWith('dashboard.user_role', 'other')
    expect(patchConfig).toHaveBeenCalledWith('dashboard.user_role_other', 'founder')
    expect(patchConfig).toHaveBeenCalledWith('dashboard.user_technical_level', 'codes')
    expect(sessionStorage.getItem('mc-onboarding-profile')).toBeNull()
  })

  it('a reload brings the answers back even when the config cannot be read, with no notice', async () => {
    localStorage.setItem('mc-onboarding-step', '2')
    sessionStorage.setItem('mc-onboarding-profile', JSON.stringify({ role: 'developer', tech: 'codes' }))
    kirocrewConfig.mockRejectedValue(new Error('gateway down'))
    const { queryClient } = renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    await waitFor(() => expect(queryClient.getQueryState(['kirocrewConfig'])?.status).toBe('error'))
    await act(async () => {})
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'Developer' })).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByRole('radio', { name: 'I write code' })).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByRole('button', { name: /Skip/ })).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
    expect(patchConfig.mock.calls).toEqual([['dashboard.user_role', 'developer'], ['dashboard.user_technical_level', 'codes']])
  })

  it.each([
    [{}, 'Pick your role again. Pick your technical level again.'],
    [{ tech: 'codes' }, 'Pick your role again.'],
    [{ role: 'other', tech: 'codes' }, 'Describe your role again.'],
    [{ role: 'other', other: '' }, 'Pick your technical level again.'],
    [{ role: 'developer' }, 'Pick your technical level again.'],
  ])('a failed config read with only %j kept names what is missing', async (draft, notice) => {
    localStorage.setItem('mc-onboarding-step', '2')
    sessionStorage.setItem('mc-onboarding-profile', JSON.stringify(draft))
    kirocrewConfig.mockRejectedValue(new Error('gateway down'))
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    expect((await screen.findByRole('alert')).textContent).toBe(notice)
    expect(screen.getByRole('button', { name: /Skip/ })).toBeEnabled()
    expect(screen.getByRole('button', { name: 'Continue' })).toBeEnabled()
  })

  it('a failed config refresh says so and keeps the saved answers visible', async () => {
    localStorage.setItem('mc-onboarding-step', '2')
    kirocrewConfig.mockResolvedValueOnce({ dashboard: { user_role: 'developer' } }).mockRejectedValue(new Error('gateway down'))
    const { queryClient } = renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    const saved = await screen.findByRole('radio', { name: 'Developer', checked: true })
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    await act(() => queryClient.invalidateQueries({ queryKey: ['kirocrewConfig'] }))
    expect((await screen.findByRole('alert')).textContent).toBe('We could not check for newer answers.')
    expect(saved).toHaveAttribute('aria-checked', 'true')
  })

  it.each(['replay', 'first run'])('discarded answers stay gone when the flow reopens as a %s with no config read', async how => {
    sessionStorage.setItem('mc-onboarding-step', '2')
    sessionStorage.setItem('mc-onboarding-profile', JSON.stringify({ role: 'other', other: 'founder', tech: 'codes' }))
    kirocrewConfig.mockRejectedValue(new Error('gateway down'))
    patchConfig.mockRejectedValue(new Error('gateway down'))
    const onComplete = vi.fn()
    const { rerender } = renderWithProviders(<OnboardingFlow initialOpen onComplete={onComplete} />)
    fireEvent.click(screen.getByRole('button', { name: /Skip/ }))
    expect(await screen.findByText(/Skip all to continue without saving/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Skip/ }))
    await waitFor(() => expect(onComplete).toHaveBeenCalled())
    rerender(<OnboardingFlow initialOpen={false} onComplete={onComplete} />)
    if (how === 'replay') act(() => { window.dispatchEvent(new Event('mc-start-onboarding')) })
    else rerender(<OnboardingFlow initialOpen onComplete={onComplete} />)
    advanceToStep2()
    expect(screen.queryByRole('radio', { checked: true })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('radio', { name: 'Other' }))
    expect(screen.getByLabelText('Describe your role')).toHaveValue('')
  })

  it.each([['1', /Skip/], ['3', 'Skip'], ['5', 'Done']])('a double click that ends the tour on step %s saves and reports once', async (from, name) => {
    sessionStorage.setItem('mc-onboarding-step', from)
    sessionStorage.setItem('mc-onboarding-profile', JSON.stringify({ role: 'developer' }))
    let release: (v: unknown) => void = () => {}
    patchConfig.mockReturnValue(new Promise(res => { release = res }))
    const onComplete = vi.fn()
    renderWithProviders(<OnboardingFlow initialOpen onComplete={onComplete} />)
    const button = screen.getByRole('button', { name })
    fireEvent.click(button)
    fireEvent.click(button)
    await act(async () => { release({}) })
    await waitFor(() => expect(onComplete).toHaveBeenCalled())
    expect(onComplete).toHaveBeenCalledTimes(1)
    expect(patchConfig).toHaveBeenCalledTimes(1)
  })

  it.each([['Continue', false], [/Skip/, false], ['Continue', true], [/Skip/, true]])('%s saves a cleared "Other" text and keeps it until saved (config read as empty before: %s)', async (button, configRead) => {
    localStorage.setItem('mc-onboarding-step', '2')
    sessionStorage.setItem('mc-onboarding-profile', JSON.stringify({ role: 'other', other: '' }))
    kirocrewConfig.mockReturnValue(configRead ? Promise.resolve({ dashboard: { user_role: 'other', user_role_other: '', user_technical_level: 'codes' } }) : new Promise(() => {}))
    patchConfig.mockRejectedValue(new Error('gateway hiccup'))
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    if (configRead) await screen.findByRole('radio', { name: 'I write code', checked: true })
    fireEvent.click(screen.getByRole('button', { name: button }))
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(patchConfig).toHaveBeenCalledWith('dashboard.user_role_other', '')
    expect(sessionStorage.getItem('mc-onboarding-profile')).toContain('"other":""')
    patchConfig.mockReset().mockResolvedValue({})
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    await waitFor(() => expect(sessionStorage.getItem('mc-onboarding-profile')).toBeNull())
    expect(patchConfig).toHaveBeenCalledWith('dashboard.user_role_other', '')
  })

  it('a failed save keeps the "Other" text as typed for a reload', async () => {
    sessionStorage.setItem('mc-onboarding-step', '2')
    patchConfig.mockRejectedValue(new Error('gateway hiccup'))
    const first = renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    fireEvent.click(screen.getByRole('radio', { name: 'Other' }))
    fireEvent.change(screen.getByLabelText('Describe your role'), { target: { value: 'solutions ' } })
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(patchConfig).toHaveBeenCalledWith('dashboard.user_role_other', 'solutions')
    first.unmount()
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    expect(screen.getByLabelText('Describe your role')).toHaveValue('solutions ')
  })

  it('a field the user did not change before the reload still shows its saved answer', async () => {
    localStorage.setItem('mc-onboarding-step', '2')
    sessionStorage.setItem('mc-onboarding-profile', JSON.stringify({ role: 'developer' }))
    kirocrewConfig.mockResolvedValue({ dashboard: { user_role: 'designer', user_technical_level: 'codes' } })
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    expect(await screen.findByRole('radio', { name: 'I write code', checked: true })).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'Developer' })).toHaveAttribute('aria-checked', 'true')
  })

  it('Continue saves the confirmed answer after another tab saved a different one', async () => {
    localStorage.setItem('mc-onboarding-step', '2')
    kirocrewConfig.mockResolvedValue({ dashboard: { user_role: 'designer', user_role_other: 'founder', user_technical_level: 'codes' } })
    const { queryClient } = renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    fireEvent.click(await screen.findByRole('radio', { name: 'I write code', checked: true }))
    act(() => { queryClient.setQueryData(['kirocrewConfig'], { dashboard: { user_role: 'developer', user_technical_level: 'somewhat-technical' } }) })
    // The untouched role shows that the newer config was read.
    expect(await screen.findByRole('radio', { name: 'Developer', checked: true })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
    expect(patchConfig.mock.calls).toEqual([['dashboard.user_technical_level', 'codes']])
  })

  it('Skip after a Continue with nothing to save keeps the answers another tab saved since', async () => {
    localStorage.setItem('mc-onboarding-step', '2')
    kirocrewConfig.mockResolvedValue({ dashboard: { user_role: 'developer', user_technical_level: 'codes' } })
    const onComplete = vi.fn()
    // The tour steps show no answer, so this says when the newer config was read.
    const SavedRole = () => <p>saved: {useQuery({ queryKey: ['kirocrewConfig'], queryFn: () => api.kirocrewConfig(), staleTime: 60_000 }).data?.dashboard?.user_role}</p>
    const { queryClient } = renderWithProviders(<><OnboardingFlow initialOpen onComplete={onComplete} /><SavedRole /></>)
    fireEvent.click(await screen.findByRole('radio', { name: 'Developer', checked: true }))
    fireEvent.click(screen.getByRole('radio', { name: 'I write code' }))
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
    act(() => { queryClient.setQueryData(['kirocrewConfig'], { dashboard: { user_role: 'designer', user_technical_level: 'somewhat-technical' } }) })
    expect(await screen.findByText('saved: designer')).toBeInTheDocument()
    fireEvent.keyDown(document.body, { key: 'Escape' })
    await waitFor(() => expect(onComplete).toHaveBeenCalled())
    expect(patchConfig).not.toHaveBeenCalled()
  })

  it('changing one answer before the config is read still lets the saved others appear', async () => {
    localStorage.setItem('mc-onboarding-step', '2')
    sessionStorage.setItem('mc-onboarding-profile', JSON.stringify({ role: 'developer' }))
    let release: (v: unknown) => void = () => {}
    kirocrewConfig.mockReturnValue(new Promise(res => { release = res }))
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    fireEvent.click(screen.getByRole('radio', { name: 'Product Manager' }))
    release({ dashboard: { user_role: 'designer', user_role_other: 'founder', user_technical_level: 'codes' } })
    expect(await screen.findByRole('radio', { name: 'I write code', checked: true })).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'Product Manager' })).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
    expect(patchConfig.mock.calls).toEqual([['dashboard.user_role', 'product-manager']])
  })

  it.each(['1', '5'])('unsaved answers stay in this tab and resume on About You when another tab moved to step %s', async otherTabStep => {
    const first = renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('radio', { name: 'Developer' }))
    first.unmount()
    // Tabs share localStorage: the answers must not be there, a step is.
    expect(localStorage.getItem('mc-onboarding-profile')).toBeNull()
    localStorage.setItem('mc-onboarding-step', otherTabStep)
    patchConfig.mockRejectedValueOnce(new Error('gateway hiccup'))
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    expect(screen.getByRole('radio', { name: 'Developer' })).toHaveAttribute('aria-checked', 'true')
    // A failed save is shown here and keeps the answers.
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(sessionStorage.getItem('mc-onboarding-profile')).toBe('{"role":"developer"}')
  })

  it.each([['Continue', true], ['Continue', false], [/Skip/, true]])('a partly failed %s keeps only the failed answer, now and for a reload (config read before: %s)', async (button, configRead) => {
    const designer = { dashboard: { user_role: 'designer', user_technical_level: '' } }
    kirocrewConfig.mockReturnValue(configRead ? Promise.resolve(designer) : new Promise(() => {}))
    const first = renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    if (configRead) await screen.findByRole('radio', { name: 'UX Designer', checked: true })
    fireEvent.click(screen.getByRole('radio', { name: 'Developer' }))
    fireEvent.click(screen.getByRole('radio', { name: 'I write code' }))
    patchConfig.mockImplementation(async path => {
      if (path === 'dashboard.user_technical_level') throw new Error('gateway hiccup')
      return {}
    })
    // Another tab saves a newer role before this one reads the config again.
    kirocrewConfig.mockResolvedValue(designer)
    fireEvent.click(screen.getByRole('button', { name: button }))
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(await screen.findByRole('radio', { name: 'UX Designer', checked: true })).toBeInTheDocument()
    first.unmount()
    patchConfig.mockReset().mockResolvedValue({})
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    expect(await screen.findByRole('radio', { name: 'UX Designer', checked: true })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
    expect(patchConfig.mock.calls).toEqual([['dashboard.user_technical_level', 'codes']])
  })

  it.each(['{not json', 'null', '{"role":"wizard","tech":7,"other":[]}'])('ignores an unusable answers draft: %s', draft => {
    localStorage.setItem('mc-onboarding-step', '2')
    sessionStorage.setItem('mc-onboarding-profile', draft)
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    expect(screen.getByText('Tell Kiro about you')).toBeInTheDocument()
    expect(screen.queryByRole('radio', { checked: true })).not.toBeInTheDocument()
  })

  it('skipping forgets the answers draft', async () => {
    const onComplete = vi.fn()
    renderWithProviders(<OnboardingFlow initialOpen onComplete={onComplete} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('radio', { name: 'Developer' }))
    expect(sessionStorage.getItem('mc-onboarding-profile')).not.toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /Skip/ }))
    await waitFor(() => expect(onComplete).toHaveBeenCalled())
    expect(sessionStorage.getItem('mc-onboarding-profile')).toBeNull()
  })

  it('a /onboarding replay ignores a leftover answers draft', async () => {
    sessionStorage.setItem('mc-onboarding-profile', JSON.stringify({ role: 'developer' }))
    localStorage.setItem('mc-onboarded', '1')
    try {
      kirocrewConfig.mockResolvedValue({ dashboard: { user_role: 'designer', user_technical_level: '' } })
      renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
      advanceToStep2()
      expect(await screen.findByRole('radio', { name: 'UX Designer', checked: true })).toBeInTheDocument()
    } finally {
      localStorage.removeItem('mc-onboarded')
    }
  })

  it('finishing the flow forgets the saved step', async () => {
    const onComplete = vi.fn()
    renderWithProviders(<OnboardingFlow initialOpen onComplete={onComplete} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('button', { name: /Skip/ }))
    await waitFor(() => expect(onComplete).toHaveBeenCalled())
    expect(localStorage.getItem('mc-onboarding-step')).toBeNull()
    expect(sessionStorage.getItem('mc-onboarding-step')).toBeNull()
  })

  it('forgets a saved step once the user is onboarded without finishing the tour', async () => {
    localStorage.setItem('mc-onboarding-step', '2')
    localStorage.setItem('mc-onboarded', '1')
    try {
      renderWithProviders(<OnboardingFlow initialOpen={false} onComplete={vi.fn()} />)
      await waitFor(() => expect(localStorage.getItem('mc-onboarding-step')).toBeNull())
    } finally {
      localStorage.removeItem('mc-onboarded')
    }
  })

  it('ignores a saved step once the user is onboarded (a /onboarding replay starts at step 1)', () => {
    localStorage.setItem('mc-onboarding-step', '4')
    localStorage.setItem('mc-onboarded', '1')
    try {
      renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
      expect(screen.getByText('Pick your look')).toBeInTheDocument()
    } finally {
      localStorage.removeItem('mc-onboarded')
    }
  })

  it('Skip on the About You step still persists answers already selected', async () => {
    const onComplete = vi.fn()
    renderWithProviders(<OnboardingFlow initialOpen onComplete={onComplete} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('radio', { name: 'Product Manager' }))
    fireEvent.click(screen.getByRole('button', { name: /Skip/ }))
    await waitFor(() => {
      expect(patchConfig).toHaveBeenCalledWith('dashboard.user_role', 'product-manager')
    })
    await waitFor(() => expect(onComplete).toHaveBeenCalled())
  })

  it('Skip with a failing save keeps the modal open; a second Skip discards explicitly', async () => {
    const onComplete = vi.fn()
    patchConfig.mockRejectedValue(new Error('gateway down'))
    renderWithProviders(<OnboardingFlow initialOpen onComplete={onComplete} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('radio', { name: 'UX Designer' }))
    // First Skip: save fails → informed, NOT dismissed
    fireEvent.click(screen.getByRole('button', { name: /Skip/ }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/Skip all to continue without saving/)
    expect(onComplete).not.toHaveBeenCalled()
    expect(screen.getByText('Tell Kiro about you')).toBeInTheDocument()
    // Second Skip: explicit discard → dismissed
    fireEvent.click(screen.getByRole('button', { name: /Skip/ }))
    await waitFor(() => expect(onComplete).toHaveBeenCalled())
  })

  it.each([
    { from: '1', how: 'Skip', press: () => fireEvent.click(screen.getByRole('button', { name: /Skip/ })) },
    { from: '1', how: 'Escape', press: () => fireEvent.keyDown(document.body, { key: 'Escape' }) },
    { from: '5', how: 'Escape', press: () => fireEvent.keyDown(document.body, { key: 'Escape' }) },
  ])('$how on step $from with a failing save of restored answers shows the error before a second press discards', async ({ from, press }) => {
    const onComplete = vi.fn()
    sessionStorage.setItem('mc-onboarding-step', from)
    sessionStorage.setItem('mc-onboarding-profile', JSON.stringify({ role: 'developer' }))
    patchConfig.mockRejectedValue(new Error('gateway down'))
    renderWithProviders(<OnboardingFlow initialOpen onComplete={onComplete} />)
    expect(screen.queryByText('Tell Kiro about you')).not.toBeInTheDocument()
    press()
    expect(await screen.findByRole('alert')).toHaveTextContent(/Skip all to continue without saving/)
    expect(screen.getByRole('radio', { name: 'Developer' })).toHaveAttribute('aria-checked', 'true')
    // The same key still held down is not a second press.
    fireEvent.keyDown(document.body, { key: 'Escape', repeat: true })
    await waitFor(() => expect(screen.getByRole('button', { name: /Skip/ })).toHaveFocus())
    expect(fireEvent.keyDown(screen.getByRole('button', { name: /Skip/ }), { key: 'Enter', repeat: true })).toBe(false)
    await act(async () => {})
    expect(onComplete).not.toHaveBeenCalled()
    press()
    await waitFor(() => expect(onComplete).toHaveBeenCalled())
  })

  it('a newer answer read while Continue saves another one is not undone by a later Escape', async () => {
    localStorage.setItem('mc-onboarding-step', '2')
    kirocrewConfig.mockResolvedValueOnce({ dashboard: { user_role: 'developer' } }).mockReturnValue(new Promise(() => {}))
    let release: (v: unknown) => void = () => {}
    patchConfig.mockReturnValueOnce(new Promise(res => { release = res }))
    const onComplete = vi.fn()
    const SavedRole = () => <p>saved: {useQuery({ queryKey: ['kirocrewConfig'], queryFn: () => api.kirocrewConfig(), staleTime: 60_000 }).data?.dashboard?.user_role}</p>
    const { queryClient } = renderWithProviders(<><OnboardingFlow initialOpen onComplete={onComplete} /><SavedRole /></>)
    fireEvent.click(await screen.findByRole('radio', { name: 'Developer', checked: true }))
    fireEvent.click(screen.getByRole('radio', { name: 'I write code' }))
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    act(() => { queryClient.setQueryData(['kirocrewConfig'], { dashboard: { user_role: 'designer' } }) })
    expect(await screen.findByText('saved: designer')).toBeInTheDocument()
    await act(async () => { release({}) })
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
    fireEvent.keyDown(document.body, { key: 'Escape' })
    await waitFor(() => expect(onComplete).toHaveBeenCalled())
    expect(patchConfig.mock.calls).toEqual([['dashboard.user_technical_level', 'codes']])
  })

  it.each([
    { name: 'flyout', priority: ESCAPE_PRIORITY.flyout },
    { name: 'list menu', priority: ESCAPE_PRIORITY.menu },
  ])('one Escape on the About You step dismisses the flow and leaves the $name under it alone', async ({ priority }) => {
    // A lower layer open before the flow, as the sidebar flyout or a list menu
    // registers one (#25202).
    const log: string[] = []
    const onComplete = vi.fn()
    function Below() {
      useEscapeLayer(true, () => { log.push('below'); return 'take' }, priority)
      return null
    }
    renderWithProviders(<><Below /><OnboardingFlow initialOpen onComplete={onComplete} /></>)
    advanceToStep2()
    fireEvent.keyDown(document.body, { key: 'Escape' })
    await waitFor(() => expect(onComplete).toHaveBeenCalled())
    expect(log).toEqual([])
  })

  it('Escape on the About You step dismisses the flow (modal a11y)', async () => {
    const onComplete = vi.fn()
    renderWithProviders(<OnboardingFlow initialOpen onComplete={onComplete} />)
    advanceToStep2()
    fireEvent.keyDown(document, { key: 'Escape' })
    await waitFor(() => expect(onComplete).toHaveBeenCalled())
  })

  it('preselects previously saved answers for /onboarding replays', async () => {
    kirocrewConfig.mockResolvedValue({
      dashboard: { user_role: 'developer', user_technical_level: 'codes' },
    })
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    await waitFor(() => {
      expect(screen.getByRole('radio', { name: 'Developer' })).toHaveAttribute(
        'aria-checked',
        'true',
      )
      expect(screen.getByRole('radio', { name: 'I write code' })).toHaveAttribute(
        'aria-checked',
        'true',
      )
    })
    // Unchanged answers → Next writes nothing
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
    expect(patchConfig).not.toHaveBeenCalled()
  })

  it('failed write keeps the modal open with an error and never advances', async () => {
    patchConfig.mockRejectedValueOnce(new Error('gateway down'))
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('radio', { name: 'UX Designer' }))
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    // Error surfaces, still on step 2, tour NOT shown
    const notice = await screen.findByTestId('onboarding-profile-save-error')
    expect(notice.querySelector('span.whitespace-pre-wrap')?.textContent).toBe(
      "Couldn't save your answers — press Continue to retry, or Skip all to continue without saving.",
    )
    expect(screen.getByText('Tell Kiro about you')).toBeInTheDocument()
    expect(screen.queryByText('Work that runs on time')).not.toBeInTheDocument()
  })

  it('after a failed Continue, the buttons the notice names are on the step and one Skip all leaves unsaved', async () => {
    patchConfig.mockRejectedValueOnce(new Error('gateway down'))
    const onComplete = vi.fn()
    renderWithProviders(<OnboardingFlow initialOpen onComplete={onComplete} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('radio', { name: 'UX Designer' }))
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.onboardingFlow.continue') }))
    const notice = await screen.findByTestId('onboarding-profile-save-error')
    // The labels come from the keys the buttons render, not typed strings.
    const continueLabel = i18nT('components.onboardingFlow.continue')
    const skipAllLabel = i18nT('components.onboardingChapterShell.skip_all')
    expect(notice).toHaveTextContent(continueLabel)
    expect(notice).toHaveTextContent(skipAllLabel)
    expect(screen.getByRole('button', { name: continueLabel })).toBeEnabled()
    const skip = screen.getByText(skipAllLabel).closest('button') as HTMLButtonElement
    await waitFor(() => expect(skip).toBeEnabled())
    fireEvent.click(skip)
    await waitFor(() => expect(onComplete).toHaveBeenCalledTimes(1))
    expect(patchConfig).toHaveBeenCalledTimes(1)
  })

  it('a config.json that does not parse says so, links the note, and Skip still leaves', async () => {
    const unreadable = () => new ApiError(
      500, 'failed to read config file',
      JSON.stringify({ error: 'failed to read config file', code: 'config_unreadable' }),
    )
    // Continue is refused, as on a broken file.
    patchConfig.mockRejectedValueOnce(unreadable())
    const onComplete = vi.fn()
    renderWithProviders(<OnboardingFlow initialOpen onComplete={onComplete} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('radio', { name: 'UX Designer' }))
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    const notice = await screen.findByTestId('onboarding-profile-save-error')
    expect(notice.querySelector('span.whitespace-pre-wrap')?.textContent).toBe(
      "config.json can't be read, so your answers weren't saved. Press Continue to retry, or Skip all to continue without saving. Open the note in Notifications",
    )
    expect(screen.getByRole('link', { name: 'Open the note in Notifications' })).toHaveAttribute('href', CONFIG_UNREADABLE_URL)
    expect(screen.getByRole('link', { name: 'Open the note in Notifications' })).toHaveAttribute('target', '_blank')
    expect(screen.getByText('Tell Kiro about you')).toBeInTheDocument()

    // The way out the notice names: Skip all stays beside it, enabled, and one
    // press leaves without trying the save again.
    const skip = screen.getByRole('button', { name: 'Skip all setup and onboarding' })
    expect(skip).toBeVisible()
    expect(skip).toBeEnabled()
    expect(onComplete).not.toHaveBeenCalled()
    fireEvent.click(skip)
    await waitFor(() => expect(onComplete).toHaveBeenCalledTimes(1))
    expect(patchConfig).toHaveBeenCalledTimes(1)
  })

  it('a pending config edit shows its reason and a new-tab review link while keeping answers and Skip', async () => {
    patchConfig.mockRejectedValueOnce(new ApiError(
      409, 'settings file changed outside Kiro Crew',
      JSON.stringify({ error: 'settings file changed outside Kiro Crew', code: 'file_pending_review' }),
    ))
    const onComplete = vi.fn()
    renderWithProviders(<OnboardingFlow initialOpen onComplete={onComplete} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('radio', { name: 'UX Designer' }))
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))

    const notice = await screen.findByTestId('onboarding-profile-save-error')
    expect(notice).toHaveTextContent(filePendingReviewMessage())
    const link = screen.getByRole('link', { name: 'Review the change' })
    expect(link).toHaveAttribute('href', FILE_PENDING_REVIEW_URL)
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')
    expect(screen.getByText('Tell Kiro about you')).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'UX Designer' })).toHaveAttribute('aria-checked', 'true')
    expect(screen.queryByText('Work that runs on time')).not.toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('button', { name: 'Skip all setup and onboarding' })).toBeEnabled())
    expect(onComplete).not.toHaveBeenCalled()
  })

  it('Next retries a failed write and advances once it succeeds', async () => {
    patchConfig.mockRejectedValueOnce(new Error('gateway down'))
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('radio', { name: 'UX Designer' }))
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    await screen.findByRole('alert')
    // Baseline must NOT have advanced on failure — retry re-sends the field.
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
    expect(patchConfig).toHaveBeenCalledTimes(2)
    expect(patchConfig).toHaveBeenLastCalledWith('dashboard.user_role', 'designer')
  })

  it('freezes chips, segments, and Skip while a save is in flight', async () => {
    // Hold the PATCH open so the in-flight window is observable.
    let release: (v: unknown) => void = () => {}
    patchConfig.mockImplementationOnce(
      () => new Promise(res => { release = res }),
    )
    const onComplete = vi.fn()
    renderWithProviders(<OnboardingFlow initialOpen onComplete={onComplete} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('radio', { name: 'Developer' }))
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    // In-flight: every input frozen — changing a chip now would advance the
    // flow with a stale value persisted.
    await screen.findByRole('button', { name: 'Saving…' })
    const designerChip = screen.getByRole('radio', { name: 'UX Designer' })
    expect(designerChip).toBeDisabled()
    fireEvent.click(designerChip) // no-op while frozen
    expect(designerChip).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByRole('button', { name: /Skip/ })).toBeDisabled()
    fireEvent.keyDown(document, { key: 'Escape' }) // dismissal frozen too
    expect(onComplete).not.toHaveBeenCalled()
    // Release the PATCH → flow advances with the snapshotted value.
    release({})
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
    expect(patchConfig).toHaveBeenCalledTimes(1)
    expect(patchConfig).toHaveBeenCalledWith('dashboard.user_role', 'developer')
  })

  it('freezes inputs during the Skip-path save too (round-4 race)', async () => {
    let release: (v: unknown) => void = () => {}
    patchConfig.mockImplementationOnce(
      () => new Promise(res => { release = res }),
    )
    const onComplete = vi.fn()
    renderWithProviders(<OnboardingFlow initialOpen onComplete={onComplete} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('radio', { name: 'Developer' }))
    fireEvent.click(screen.getByRole('button', { name: /Skip/ }))
    // Skip's save is in flight: chips must be frozen so the completion that
    // follows can't silently drop an edit made mid-flight.
    await waitFor(() =>
      expect(screen.getByRole('radio', { name: 'UX Designer' })).toBeDisabled(),
    )
    fireEvent.click(screen.getByRole('radio', { name: 'UX Designer' })) // no-op
    expect(screen.getByRole('radio', { name: 'UX Designer' })).toHaveAttribute(
      'aria-checked',
      'false',
    )
    release({})
    await waitFor(() => expect(onComplete).toHaveBeenCalled())
    expect(patchConfig).toHaveBeenCalledTimes(1)
    expect(patchConfig).toHaveBeenCalledWith('dashboard.user_role', 'developer')
  })

  // ── "Other" free-text escape hatch ──────────────────────────────────────

  it('reveals a focused text field only when Other is picked', () => {
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    expect(screen.queryByLabelText('Describe your role')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('radio', { name: 'Other' }))
    const input = screen.getByLabelText('Describe your role')
    expect(input).toBeInTheDocument()
    expect(input).toHaveFocus()
    // No `maxLength`: the HTML attribute counts UTF-16 code units, so a paste
    // ending in an astral character would truncate mid-surrogate-pair. The cap
    // is applied in onChange by code point instead.
    expect(input).not.toHaveAttribute('maxLength')
  })

  it('caps the typed role by code point, never splitting a surrogate pair', () => {
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('radio', { name: 'Other' }))
    const input = screen.getByLabelText('Describe your role') as HTMLInputElement
    // 59 BMP chars + an astral char: a code-unit slice at 60 would keep only
    // the high surrogate and persist a broken character.
    fireEvent.change(input, { target: { value: 'x'.repeat(59) + '😀' } })
    expect([...input.value]).toHaveLength(60)
    expect(input.value.endsWith('😀')).toBe(true)
    // Past the cap, the astral char is dropped whole rather than halved.
    fireEvent.change(input, { target: { value: 'x'.repeat(60) + '😀' } })
    expect(input.value).toBe('x'.repeat(60))
  })

  it('persists the typed role alongside the other slug', async () => {
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('radio', { name: 'Other' }))
    fireEvent.change(screen.getByLabelText('Describe your role'), {
      target: { value: '  solutions architect  ' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    await waitFor(() => {
      expect(patchConfig).toHaveBeenCalledWith('dashboard.user_role', 'other')
      // Trimmed — a stray space would render inside the prompt's quotes.
      expect(patchConfig).toHaveBeenCalledWith(
        'dashboard.user_role_other',
        'solutions architect',
      )
    })
  })

  it('Enter in the field advances instead of leaving the answer unsaved', async () => {
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('radio', { name: 'Other' }))
    const input = screen.getByLabelText('Describe your role')
    fireEvent.change(input, { target: { value: 'SRE' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() =>
      expect(patchConfig).toHaveBeenCalledWith('dashboard.user_role_other', 'SRE'),
    )
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
  })

  it('switching from Other to a real chip leaves the stored free text alone', async () => {
    kirocrewConfig.mockResolvedValue({
      dashboard: {
        user_role: 'other',
        user_role_other: 'solutions architect',
        user_technical_level: '',
      },
    })
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    // Seeded from the server, so the replay shows what was saved.
    await waitFor(() =>
      expect(screen.getByLabelText('Describe your role')).toHaveValue('solutions architect'),
    )
    fireEvent.click(screen.getByRole('radio', { name: 'Developer' }))
    expect(screen.queryByLabelText('Describe your role')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    await waitFor(() =>
      expect(patchConfig).toHaveBeenCalledWith('dashboard.user_role', 'developer'),
    )
    // Deliberately NOT cleared: a second PATCH could succeed while the role
    // PATCH failed, leaving `user_role=other` with its description deleted.
    // The value is inert — context.py only reads it while the role is 'other'.
    expect(patchConfig).toHaveBeenCalledTimes(1)
    expect(patchConfig).not.toHaveBeenCalledWith('dashboard.user_role_other', '')
  })

  it('Other with an empty field writes only the slug', async () => {
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('radio', { name: 'Other' }))
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    await waitFor(() =>
      expect(patchConfig).toHaveBeenCalledWith('dashboard.user_role', 'other'),
    )
    // '' equals the baseline, so no needless PATCH for the free text.
    expect(patchConfig).toHaveBeenCalledTimes(1)
  })

  it('keeps the caret in the field while typing (focus-trap regression)', () => {
    // The dialog's focus trap re-runs whenever `finish` changes identity, which
    // happens on every keystroke in this field. Initial focus is keyed to the
    // step so the caret stays in the field instead of the second character
    // going to "Skip all".
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('radio', { name: 'Other' }))
    const input = screen.getByLabelText('Describe your role')
    fireEvent.change(input, { target: { value: 'S' } })
    expect(input).toHaveFocus()
    fireEvent.change(input, { target: { value: 'SR' } })
    expect(input).toHaveFocus()
  })

  it('wraps a boundary Tab, but declines one that belongs to an IME composition', () => {
    // On WebKit the keydown that commits a candidate arrives AFTER
    // compositionend with `isComposing` already false — unguarded, the trap
    // would yank focus and abort the composition (issue class of the shared
    // hook's own guard).
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    const dialog = screen.getByRole('dialog')
    const focusable = Array.from(
      dialog.querySelectorAll<HTMLElement>(
        'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])',
      ),
    ).filter(el => !el.hasAttribute('disabled'))
    const first = focusable[0]
    const last = focusable[focusable.length - 1]
    expect(focusable.length).toBeGreaterThan(1)

    // Positive control: a plain boundary Tab still wraps.
    last.focus()
    fireEvent.keyDown(document, { key: 'Tab' })
    expect(document.activeElement).toBe(first)

    // A boundary Tab inside the post-composition window is declined.
    last.focus()
    fireEvent.compositionStart(last)
    fireEvent.compositionEnd(last)
    fireEvent.keyDown(document, { key: 'Tab' })
    expect(document.activeElement).toBe(last)
    expect(document.activeElement).not.toBe(first)
  })

  it('a Tab from the page behind the scrim re-enters the dialog, either direction', () => {
    // The chat composer behind the scrim focuses itself when its session
    // loads; neither first nor last, so without the re-entry Tab walks the page behind.
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    const dialog = screen.getByRole('dialog')
    const focusable = Array.from(
      dialog.querySelectorAll<HTMLElement>(
        'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])',
      ),
    ).filter(el => !el.hasAttribute('disabled') && el.tabIndex >= 0)
    const behind = document.createElement('textarea')
    document.body.appendChild(behind)
    try {
      behind.focus()
      fireEvent.keyDown(document, { key: 'Tab' })
      expect(document.activeElement).toBe(focusable[0])
      behind.focus()
      fireEvent.keyDown(document, { key: 'Tab', shiftKey: true })
      expect(document.activeElement).toBe(focusable[focusable.length - 1])
    } finally {
      behind.remove()
    }
  })

  it('leaves a Tab from the click-focusable step heading to the browser, either direction', () => {
    // The heading is inside the dialog but not a Tab stop, so it is neither
    // first nor last: the browser moves focus on, the trap does not claim it.
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    const heading = screen.getByRole('heading', { level: 1, name: 'Pick your look' })
    expect(heading.tabIndex).toBe(-1)
    heading.focus()
    expect(fireEvent.keyDown(document, { key: 'Tab' })).toBe(true)
    expect(document.activeElement).toBe(heading)
    expect(fireEvent.keyDown(document, { key: 'Tab', shiftKey: true })).toBe(true)
    expect(document.activeElement).toBe(heading)
  })

  it('leaves a Tab inside another modal over the step to that modal, either direction', () => {
    // A theme pack's consent dialog opens over the Customize step with its
    // own trap; pulling its focus back to "Skip all" would strand its buttons.
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    const other = document.createElement('div')
    other.setAttribute('role', 'dialog')
    other.setAttribute('aria-modal', 'true')
    const button = document.createElement('button')
    other.appendChild(button)
    document.body.appendChild(other)
    try {
      button.focus()
      expect(fireEvent.keyDown(document, { key: 'Tab' })).toBe(true)
      expect(document.activeElement).toBe(button)
      expect(fireEvent.keyDown(document, { key: 'Tab', shiftKey: true })).toBe(true)
      expect(document.activeElement).toBe(button)
    } finally {
      other.remove()
    }
  })

  it('re-seats focus inside the dialog when the save freeze lifts', async () => {
    // Every step-2 control is disabled during the save, so the browser drops
    // focus to <body>. On the failed-save path the modal stays open, and
    // without re-seating focus it would sit on <body>, outside the aria-modal
    // dialog with no visible ring, until the next Tab re-enters it.
    patchConfig.mockRejectedValueOnce(new Error('gateway down'))
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('radio', { name: 'Other' }))
    fireEvent.change(screen.getByLabelText('Describe your role'), {
      target: { value: 'founder' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    await screen.findByRole('alert')
    expect(document.activeElement).not.toBe(document.body)
    expect(screen.getByRole('button', { name: /Skip/ })).toHaveFocus()
  })

  it('keeps typed text when the user picks another role and comes back to Other', () => {
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    const other = screen.getByRole('radio', { name: 'Other' })
    fireEvent.click(other)
    fireEvent.change(screen.getByLabelText('Describe your role'), {
      target: { value: 'founder' },
    })
    fireEvent.click(screen.getByRole('radio', { name: 'Developer' })) // field hides
    expect(screen.queryByLabelText('Describe your role')).not.toBeInTheDocument()
    fireEvent.click(other) // back on — the answer is still there
    expect(screen.getByLabelText('Describe your role')).toHaveValue('founder')
  })
})

describe('OnboardingFlow — Pick your look offers the Translucent panels switch', () => {
  it('shows the Settings switch between the mode row and the theme grid', () => {
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    const sw = screen.getByRole('switch', { name: 'Translucent panels' })
    // Reads in order: mode row (Dark) -> the switch -> the COLOR THEME heading.
    const dark = screen.getByRole('radio', { name: 'Dark' })
    const heading = screen.getByText('Color theme')
    expect(dark.compareDocumentPosition(sw) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(sw.compareDocumentPosition(heading) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('turns the glass ON for a fresh store (the key was never written) on the first-run tour', () => {
    expect(localStorage.getItem(LIQUID_GLASS_STORAGE_KEY)).toBeNull()
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    expect(screen.getByRole('switch', { name: 'Translucent panels' })).toHaveAttribute('aria-checked', 'true')
    expect(localStorage.getItem(LIQUID_GLASS_STORAGE_KEY)).toBe('on')
    expect(localStorage.getItem(LIQUID_GLASS_SEEDED_KEY)).toBe('1')
    expect(document.documentElement.dataset.reduceTransparency).toBe('off')
  })

  it('an already-onboarded user replaying the tour (no marker yet, glass off) is not seeded', () => {
    localStorage.setItem('mc-onboarded', '1')
    try {
      renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
      expect(screen.getByRole('switch', { name: 'Translucent panels' })).toHaveAttribute('aria-checked', 'false')
      expect(localStorage.getItem(LIQUID_GLASS_STORAGE_KEY)).toBeNull()
      expect(localStorage.getItem(LIQUID_GLASS_SEEDED_KEY)).toBeNull()
    } finally {
      localStorage.removeItem('mc-onboarded')
    }
  })

  it('a reload before the tour is finished does not seed again: the browser remembers the default was offered', () => {
    // Turned off on the first-run step (absent key), then the page reloaded
    // with onboarding still unfinished: the step reopens with initialOpen.
    localStorage.setItem(LIQUID_GLASS_SEEDED_KEY, '1')
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    expect(screen.getByRole('switch', { name: 'Translucent panels' })).toHaveAttribute('aria-checked', 'false')
    expect(localStorage.getItem(LIQUID_GLASS_STORAGE_KEY)).toBeNull()
    expect(document.documentElement.dataset.reduceTransparency).toBe('on')
  })

  it('turning it off, going to step 2 and coming Back keeps it off (the seed runs once per first run)', () => {
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    fireEvent.click(screen.getByRole('switch', { name: 'Translucent panels' })) // seeded on -> off
    expect(localStorage.getItem(LIQUID_GLASS_STORAGE_KEY)).toBeNull()
    advanceToStep2()
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    expect(screen.getByRole('switch', { name: 'Translucent panels' })).toHaveAttribute('aria-checked', 'false')
    expect(localStorage.getItem(LIQUID_GLASS_STORAGE_KEY)).toBeNull()
    expect(document.documentElement.dataset.reduceTransparency).toBe('on')
  })

  it('a closed mount (every dashboard boot) writes nothing: an absent key stays absent', () => {
    // firstRun.tsx keeps OnboardingFlow mounted for the life of the dashboard so
    // `/onboarding` can reopen it. Off is stored as the absent key, so a seed
    // that ran here would turn an existing user's glass back on at every boot.
    renderWithProviders(<OnboardingFlow initialOpen={false} onComplete={vi.fn()} />)
    expect(screen.queryByRole('switch', { name: 'Translucent panels' })).toBeNull()
    expect(localStorage.getItem(LIQUID_GLASS_STORAGE_KEY)).toBeNull()
    expect(document.documentElement.dataset.reduceTransparency).toBeUndefined()
  })

  it('a /onboarding reopen shows the CURRENT setting and does not seed', async () => {
    renderWithProviders(<OnboardingFlow initialOpen={false} onComplete={vi.fn()} />)
    // The user turned the glass on in Settings after the flow mounted...
    localStorage.setItem(LIQUID_GLASS_STORAGE_KEY, 'on')
    act(() => { window.dispatchEvent(new Event('mc-start-onboarding')) })
    expect(screen.getByRole('switch', { name: 'Translucent panels' })).toHaveAttribute('aria-checked', 'true')
    // ...and a user who turned it OFF (absent key) keeps it off on a reopen.
    localStorage.removeItem(LIQUID_GLASS_STORAGE_KEY)
    fireEvent.click(screen.getByRole('button', { name: 'Skip all setup and onboarding' }))
    await waitFor(() => expect(screen.queryByRole('switch', { name: 'Translucent panels' })).toBeNull())
    act(() => { window.dispatchEvent(new Event('mc-start-onboarding')) })
    expect(screen.getByRole('switch', { name: 'Translucent panels' })).toHaveAttribute('aria-checked', 'false')
    expect(localStorage.getItem(LIQUID_GLASS_STORAGE_KEY)).toBeNull()
  })

  it('flipping it off persists the same key and root attribute Settings does, live', () => {
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    fireEvent.click(screen.getByRole('switch', { name: 'Translucent panels' }))
    expect(screen.getByRole('switch', { name: 'Translucent panels' })).toHaveAttribute('aria-checked', 'false')
    expect(localStorage.getItem(LIQUID_GLASS_STORAGE_KEY)).toBeNull()
    expect(document.documentElement.dataset.reduceTransparency).toBe('on')
    fireEvent.click(screen.getByRole('switch', { name: 'Translucent panels' }))
    expect(localStorage.getItem(LIQUID_GLASS_STORAGE_KEY)).toBe('on')
    expect(document.documentElement.dataset.reduceTransparency).toBe('off')
  })

  it('is a copy of the Settings row, so it carries no deep-link anchor', () => {
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    expect(document.querySelector('[data-setting-label="Translucent panels"]')).toBeNull()
  })
})

describe('OnboardingFlow — Pick your look previews the real dashboard', () => {
  it('embeds the dashboard in a passive, scaled, same-origin frame above the controls', () => {
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    const box = screen.getByTestId('look-preview')
    expect(box).toHaveAttribute('aria-hidden', 'true')
    const frame = box.querySelector('iframe')!
    expect(frame.getAttribute('src')).toBe(lookPreviewSrc())
    expect(frame).toHaveAttribute('inert')
    expect(frame).toHaveAttribute('tabindex', '-1')
    // Above the mode row, so the picture sits over what changes it.
    const system = screen.getByRole('radio', { name: 'System' })
    expect(box.compareDocumentPosition(system) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })
})

describe('OnboardingFlow — end of the tour', () => {
  beforeEach(() => {
    patchConfig.mockReset()
    patchConfig.mockResolvedValue({})
    kirocrewConfig.mockReset()
    kirocrewConfig.mockResolvedValue({
      dashboard: { user_role: '', user_technical_level: '' },
    })
  })

  // Walk 2 → 3 → 4 → 5. Popovers 3-4 advance with "Next"; popover 5 is the last
  // step of first run and finishes with "Done".
  const advanceToLastPopover = async () => {
    advanceToStep2()
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(await screen.findByText('Start your first session')).toBeInTheDocument()
  }

  it('leaves the user on a page they open while a popover is up, and Next goes on with the tour', async () => {
    const Page = () => {
      const navigate = useNavigate()
      return <button onClick={() => navigate('/settings')}>{useLocation().pathname}</button>
    }
    renderWithProviders(<><Page /><OnboardingFlow initialOpen onComplete={vi.fn()} /></>)
    advanceToStep2()
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    fireEvent.click(await screen.findByRole('button', { name: '/schedule' }))
    expect(screen.getByRole('button', { name: '/settings' })).toBeInTheDocument()
    expect(screen.getByText('Work that runs on time')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(screen.getByRole('button', { name: '/apps' })).toBeInTheDocument()
  })

  it('Next adds no second history entry when its page is already open', async () => {
    const Page = () => {
      const navigate = useNavigate()
      return <><button onClick={() => navigate('/apps')}>{useLocation().pathname}</button><button onClick={() => navigate(-1)}>Back</button></>
    }
    renderWithProviders(<><Page /><OnboardingFlow initialOpen onComplete={vi.fn()} /></>)
    advanceToStep2()
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    fireEvent.click(await screen.findByRole('button', { name: '/schedule' }))
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(screen.queryByText('Work that runs on time')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '/apps' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    expect(screen.getByRole('button', { name: '/schedule' })).toBeInTheDocument()
  })

  it('stacks the popover below a dialog the page opens', async () => {
    renderWithProviders(<><Modal open onClose={vi.fn()} title="Discard?">{null}</Modal><OnboardingFlow initialOpen onComplete={vi.fn()} /></>)
    advanceToStep2()
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    await screen.findByText('Work that runs on time')
    // The test DOM applies no stylesheet, so the layer is read from the class.
    const layer = (el: Element) => Number(/z-\[(\d+)\]/.exec(el.className)?.[1])
    const backdrop = document.querySelector('[class~="bg-bg/60"]')!
    expect(layer(screen.getByTestId('onboarding-pop'))).toBeLessThan(layer(backdrop))
  })

  it('Next keeps the page and the popover while the page holds a draft, and goes on once it is discarded', async () => {
    let discard: (() => void) | undefined
    const DraftPage = () => {
      useRegisterNavigationLeaveGuard(resume => { discard = resume; return false })
      return <p>{useLocation().pathname}</p>
    }
    renderWithProviders(
      <NavigationLeaveGuardProvider><DraftPage /><OnboardingFlow initialOpen onComplete={vi.fn()} /></NavigationLeaveGuardProvider>,
    )
    advanceToStep2()
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('/schedule')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(screen.getByText('/schedule')).toBeInTheDocument()
    expect(screen.getByText('Work that runs on time')).toBeInTheDocument()
    act(() => discard?.())
    expect(screen.getByText('/apps')).toBeInTheDocument()
  })

  it('ends the tour with Done and no Skip on the last popover', async () => {
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()

    // Popovers 3 and 4 keep Next + Skip.
    expect(screen.getByRole('button', { name: 'Skip' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(screen.getByRole('button', { name: 'Skip' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))

    // Popover 5 is the end of the tour: Done, and Skip is gone.
    expect(await screen.findByText('Start your first session')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Done' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Next' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Skip' })).not.toBeInTheDocument()
  })

  // On a short screen (Zoom Level 200% on a phone) each popover's text box is
  // capped and scrolls, and its scrollbar hides at rest. A fade at the bottom
  // edge is the only sign more text is below. happy-dom does no layout, so the
  // text box's heights are stubbed: 300px of text in a 120px box, or text that
  // fits.
  const stubPopTextHeights = (scroll: number, client: number) => {
    const isPopText = (el: HTMLElement) => el.dataset.testid === 'onboarding-pop-text'
    const real = (name: 'scrollHeight' | 'clientHeight') =>
      Object.getOwnPropertyDescriptor(Element.prototype, name)?.get
    const realScroll = real('scrollHeight')
    const realClient = real('clientHeight')
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(function (this: HTMLElement) {
      return isPopText(this) ? scroll : (realScroll?.call(this) ?? 0)
    })
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function (this: HTMLElement) {
      return isPopText(this) ? client : (realClient?.call(this) ?? 0)
    })
  }

  it.each([
    { card: 'Schedule', title: 'Work that runs on time', nexts: 0 },
    { card: 'Apps', title: /^Extend what you can do with/, nexts: 1 },
    { card: 'Sessions', title: 'Start your first session', nexts: 2 },
  ])('the $card card fades its text edge when the text runs below the fold', async ({ title, nexts }) => {
    stubPopTextHeights(300, 120)
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
    for (let i = 0; i < nexts; i++) fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(await screen.findByText(title)).toBeInTheDocument()

    await waitFor(() => expect(screen.getByTestId('onboarding-pop-text').className).toContain('mask-image'))
  })

  it('a short text box still shows that it scrolls: its fade stays, held to 40% of the box', async () => {
    stubPopTextHeights(300, 48)
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()

    await waitFor(() => expect(screen.getByRole('region', { name: 'Work that runs on time' })).toHaveAttribute('tabindex', '0'))
    const cls = screen.getByTestId('onboarding-pop-text').className
    expect(cls).toContain('mask-image')
    expect(cls).toContain('min(32px,40%)')
  })

  it('sizes the text box from the card, not a flat allowance', async () => {
    // The card is 200px tall with a 120px text box, so its padding and action row take 80.
    const isCard = (el: HTMLElement) => !!el.querySelector?.(':scope > div > [data-testid="onboarding-pop-text"]')
    const isText = (el: HTMLElement) => el.dataset.testid === 'onboarding-pop-text'
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) {
      return isCard(this) ? 200 : isText(this) ? 120 : 0
    })
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
    const box = screen.getByTestId('onboarding-pop-text')
    const top = parseFloat((box.closest('.fixed') as HTMLElement).style.top)
    await waitFor(() => expect(box.style.maxHeight).toBe(`${Math.max(48, window.innerHeight - top - 12 - 80)}px`))
  })

  // Heights for the card (200), its text box (120) and heading (60): the padding
  // and action row take 80. jsdom gives the body no scrollHeight, so it counts as
  // longer than three 21px lines: the heading, three lines and the fade need 155.
  const stubPopCardHeights = (cardHeight: (card: HTMLElement) => number = () => 200) => {
    const isText = (el: HTMLElement) => el.dataset.testid === 'onboarding-pop-text'
    const isCard = (el: HTMLElement) => !!el.querySelector?.(':scope > div > [data-testid="onboarding-pop-text"]')
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) {
      return isCard(this) ? cardHeight(this) : isText(this) ? 120 : this.id === 'onboarding-pop-title' ? 60 : 0
    })
  }
  const withInnerHeight = async (h: number, run: () => Promise<void>) => {
    const real = window.innerHeight
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: h })
    try { await run() } finally { Object.defineProperty(window, 'innerHeight', { configurable: true, value: real }) }
  }

  it('takes the full visible height when beside its target the body cannot show three lines', async () => {
    stubPopCardHeights()
    await withInnerHeight(300, async () => {
      renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
      advanceToStep2()
      fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
      expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
      const pop = screen.getByTestId('onboarding-pop')
      await waitFor(() => expect(pop).toHaveAttribute('data-layout', 'full'))
      // From the top margin, so the text box gets the page's height less the card's padding and buttons.
      expect(pop.style.top).toBe('12px')
      expect(screen.getByTestId('onboarding-pop-text').style.maxHeight).toBe(`${300 - 12 - 12 - 80}px`)
      // The buttons stay in the card.
      expect(screen.getByRole('button', { name: 'Next' })).toBeInTheDocument()
    })
  })

  it('decides again on the next step from that step\'s own buttons, not the last one\'s', async () => {
    // The card sits 120px down. Step 3's padding and buttons take 140 (a wrapped
    // row), leaving 128 of the 155 it needs, so it goes full. Step 4's take 80,
    // leaving 188: room for three lines beside its target.
    stubPopCardHeights(card => (card.textContent?.includes('Work that runs on time') ? 260 : 200))
    await withInnerHeight(400, async () => {
      renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
      advanceToStep2()
      fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
      expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
      await waitFor(() => expect(screen.getByTestId('onboarding-pop')).toHaveAttribute('data-layout', 'full'))
      fireEvent.click(screen.getByRole('button', { name: 'Next' }))
      expect(await screen.findByText(/^Extend what you can do with/)).toBeInTheDocument()
      await waitFor(() => expect(screen.getByTestId('onboarding-pop')).toHaveAttribute('data-layout', 'anchored'))
    })
  })

  it('stays beside its target when there is room for three body lines', async () => {
    stubPopCardHeights()
    await withInnerHeight(900, async () => {
      renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
      advanceToStep2()
      fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
      expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
      await waitFor(() => expect(screen.getByTestId('onboarding-pop-text').style.maxHeight).not.toBe(''))
      expect(screen.getByTestId('onboarding-pop')).toHaveAttribute('data-layout', 'anchored')
    })
  })

  it('Skip and Next sit in one row, each kept whole', async () => {
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
    const skip = screen.getByRole('button', { name: 'Skip' })
    const next = screen.getByRole('button', { name: 'Next' })
    expect(skip.parentElement).toBe(next.parentElement)
    expect(skip.parentElement!.className).toContain('whitespace-nowrap')
    // The dots are not in the buttons' row, so on a narrow card they wrap above it.
    expect(skip.parentElement!.querySelector('.rounded-full')).toBeNull()
  })

  it('Next opens the next card with its text scrolled to the top', async () => {
    stubPopTextHeights(300, 120)
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
    const first = screen.getByTestId('onboarding-pop-text')
    first.scrollTop = 200

    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(await screen.findByText(/^Extend what you can do with/)).toBeInTheDocument()

    const second = screen.getByTestId('onboarding-pop-text')
    expect(second).not.toBe(first)
    expect(second.scrollTop).toBe(0)
  })

  it('overflowing text is a Tab stop named by the card heading', async () => {
    stubPopTextHeights(300, 120)
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()

    await waitFor(() => expect(screen.getByRole('region', { name: 'Work that runs on time' })).toHaveAttribute('tabindex', '0'))
  })

  it('text that fits is not in the Tab order', async () => {
    stubPopTextHeights(120, 120)
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()

    const box = screen.getByTestId('onboarding-pop-text')
    expect(box).toHaveAttribute('tabindex', '-1')
    expect(box).not.toHaveAttribute('role')
  })

  it('focus stays on the text box when it stops overflowing', async () => {
    stubPopTextHeights(300, 120)
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
    const box = screen.getByTestId('onboarding-pop-text')
    await waitFor(() => expect(box).toHaveAttribute('tabindex', '0'))
    box.focus()
    expect(document.activeElement).toBe(box)

    vi.restoreAllMocks()
    stubPopTextHeights(120, 120)
    fireEvent.scroll(box)

    await waitFor(() => expect(box).toHaveAttribute('tabindex', '-1'))
    expect(document.activeElement).toBe(box)
  })

  it('the fade clears once the text fits', async () => {
    stubPopTextHeights(300, 120)
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    advanceToStep2()
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
    const box = screen.getByTestId('onboarding-pop-text')
    await waitFor(() => expect(box.className).toContain('mask-image'))

    vi.restoreAllMocks()
    stubPopTextHeights(120, 120)
    fireEvent.scroll(box)

    await waitFor(() => expect(box.className).not.toContain('mask-image'))
  })

  // The gateway's `chat_needs_sign_in` (`GET /api/kas-bundle`, the field the chat's
  // sign-in prompt reads) decides the last card: "your agent is ready" only when
  // no Kiro sign-in is missing.
  it.each([
    [true, /Settings → Kiro account/, /your agent is ready/],
    [false, /your agent is ready/, /Settings → Kiro account/],
  ])('words the last card from chat_needs_sign_in=%s', async (needed, shown, absent) => {
    vi.mocked(api.kasBundleStatus).mockResolvedValueOnce({ chat_needs_sign_in: needed } as never)
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    await advanceToLastPopover()
    await waitFor(() => expect(api.kasBundleStatus).toHaveBeenCalled())
    expect(await screen.findByText(shown)).toBeInTheDocument()
    expect(screen.queryByText(absent)).not.toBeInTheDocument()
  })

  it('names the policy refusal on the last card, never "ready", where a policy denies every harness', async () => {
    vi.mocked(api.kasBundleStatus).mockResolvedValueOnce({
      chat_needs_sign_in: false,
      policy_denies_every_harness: true,
      policy_refusal: 'policy_denies_every_harness: ask the administrator.',
    } as never)
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    await advanceToLastPopover()
    expect(await screen.findByText('policy_denies_every_harness: ask the administrator.')).toBeInTheDocument()
    expect(screen.queryByText(/your agent is ready/)).not.toBeInTheDocument()
  })

  it('Done on the last popover finishes onboarding', async () => {
    const onComplete = vi.fn()
    const onSkipAll = vi.fn()
    renderWithProviders(
      <OnboardingFlow initialOpen onComplete={onComplete} onSkipAll={onSkipAll} />,
    )
    await advanceToLastPopover()

    fireEvent.click(screen.getByRole('button', { name: 'Done' }))
    await waitFor(() => expect(onComplete).toHaveBeenCalled())
    // Finishing is NOT a skip.
    expect(onSkipAll).not.toHaveBeenCalled()
  })

  // Every early exit has to be distinguishable from a completion, so a host
  // can route the two differently (shell/boot/firstRun.tsx).
  describe('abandoning the tour reports a SKIP, not a completion', () => {
    const cases: Array<[string, () => void]> = [
      ['"Skip all" on the Customize modal', () => {
        fireEvent.click(screen.getByRole('button', { name: 'Skip all setup and onboarding' }))
      }],
      ['Escape on the Customize modal', () => {
        fireEvent.keyDown(document, { key: 'Escape' })
      }],
    ]

    it.each(cases)('%s', async (_label, abandon) => {
      const onComplete = vi.fn()
      const onSkipAll = vi.fn()
      renderWithProviders(
        <OnboardingFlow initialOpen onComplete={onComplete} onSkipAll={onSkipAll} />,
      )
      abandon()

      await waitFor(() => expect(onSkipAll).toHaveBeenCalledTimes(1))
      expect(onComplete).not.toHaveBeenCalled()
    })

    it('a tour popover Skip', async () => {
      const onComplete = vi.fn()
      const onSkipAll = vi.fn()
      renderWithProviders(
        <OnboardingFlow initialOpen onComplete={onComplete} onSkipAll={onSkipAll} />,
      )
      advanceToStep2()
      fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
      expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()

      fireEvent.click(screen.getByRole('button', { name: 'Skip' }))

      await waitFor(() => expect(onSkipAll).toHaveBeenCalledTimes(1))
      expect(onComplete).not.toHaveBeenCalled()
    })

    // The popover steps are non-modal and have no focus trap, so Escape needs
    // its own binding there — the rule is global, not modal-only.
    it('Escape on a tour popover', async () => {
      const onComplete = vi.fn()
      const onSkipAll = vi.fn()
      renderWithProviders(
        <OnboardingFlow initialOpen onComplete={onComplete} onSkipAll={onSkipAll} />,
      )
      advanceToStep2()
      fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
      expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()

      // Twice: exiting awaits a profile PATCH, and a second Escape mid-flight
      // must not report the skip again (the host would mark onboarded twice).
      fireEvent.keyDown(document, { key: 'Escape' })
      fireEvent.keyDown(document, { key: 'Escape' })

      await waitFor(() => expect(onSkipAll).toHaveBeenCalledTimes(1))
      expect(onComplete).not.toHaveBeenCalled()
    })

    it('one Escape on a tour popover skips all and leaves a flyout open under it alone', async () => {
      const log: string[] = []
      const onSkipAll = vi.fn()
      function Below() {
        useEscapeLayer(true, () => { log.push('below'); return 'take' }, ESCAPE_PRIORITY.flyout)
        return null
      }
      renderWithProviders(<><Below /><OnboardingFlow initialOpen onComplete={vi.fn()} onSkipAll={onSkipAll} /></>)
      advanceToStep2()
      fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
      expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()

      fireEvent.keyDown(document.body, { key: 'Escape' })
      await waitFor(() => expect(onSkipAll).toHaveBeenCalledTimes(1))
      expect(log).toEqual([])
    })

    it('leaves Escape on a tour popover to a modal the user opened from the page', async () => {
      const onSkipAll = vi.fn()
      renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} onSkipAll={onSkipAll} />)
      advanceToStep2()
      fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
      expect(await screen.findByText('Work that runs on time')).toBeInTheDocument()
      // A modal the way Modal.tsx renders one, which answers Escape on window bubble.
      const modal = document.createElement('div')
      modal.setAttribute('role', 'dialog')
      modal.setAttribute('aria-modal', 'true')
      document.body.append(modal)
      const heard = vi.fn()
      window.addEventListener('keydown', heard)
      try {
        // A layer that takes the press calls preventDefault, so `true` means
        // the tour yielded it and started no skip.
        expect(fireEvent.keyDown(modal, { key: 'Escape' })).toBe(true)
        expect(heard).toHaveBeenCalledTimes(1)
        expect(onSkipAll).not.toHaveBeenCalled()
      } finally {
        window.removeEventListener('keydown', heard)
        modal.remove()
      }
    })

    it('falls back to onComplete when the host passes no skip handler', async () => {
      const onComplete = vi.fn()
      renderWithProviders(<OnboardingFlow initialOpen onComplete={onComplete} />)

      fireEvent.click(screen.getByRole('button', { name: 'Skip all setup and onboarding' }))

      await waitFor(() => expect(onComplete).toHaveBeenCalled())
    })
  })

  it('does not render the privacy disclosure', async () => {
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    await advanceToLastPopover()

    expect(screen.queryByText('Anonymous daily heartbeat')).not.toBeInTheDocument()
    expect(
      screen.queryByRole('switch', { name: 'Send anonymous usage heartbeat' }),
    ).not.toBeInTheDocument()
  })
})
