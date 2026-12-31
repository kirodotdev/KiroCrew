import { useState } from 'react'
import { act, fireEvent, renderHook, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api, type KasLoginPollResult, type KasLoginStatus } from '../api/client'
import FirstRunHarnessSetup from '../components/FirstRunHarnessSetup'
import FirstRunSignInHold from '../components/FirstRunSignInHold'
import { KiroSignInDialog } from '../components/KiroSignInDialog'
import KiroSignInPrompt from '../components/KiroSignInPrompt'
import { FileMenuResultToastFrame } from '../components/notifications/FileMenuResultToast'
import { NotificationSheet, useNotificationSheet } from '../shell/notifications/notificationSheet'
import { KiroSignInCard } from '../pages/developer/KiroSignInCard'
import { setHiddenProfilesNotice, useHiddenProfilesNotice } from '../lib/hiddenProfilesNotice'
import { BANNER_AUTO_HIDE_MS } from '../hooks/notificationBanner'
import { renderWithProviders } from './helpers'
import { status } from './KiroPrerequisiteGateTestUtils'

vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      kasLoginStatus: vi.fn(),
      kasLoginBeginDevice: vi.fn(),
      kasLoginPoll: vi.fn(),
      kasLoginCancel: vi.fn(),
      kasLoginLogout: vi.fn(),
      kasLoginSources: vi.fn(),
      kasBundleStatus: vi.fn(),
      kirocrewConfig: vi.fn(),
      patchConfig: vi.fn(),
      acpBackends: vi.fn(),
      sessionsUsageRefresh: vi.fn(),
    },
  }
})
vi.mock('../providers/adapters/acp', async importOriginal => ({
  ...await importOriginal<typeof import('../providers/adapters/acp')>(),
  clearCachedModels: vi.fn(), rereadModelsAfterSwitch: vi.fn(),
}))
vi.mock('../components/settingRef/useConfigSchema', () => ({
  useConfigSchemaQuery: () => ({ schema: undefined, error: null }),
  useConfigSchema: () => undefined,
}))

const SIGNED_OUT: KasLoginStatus = {
  authenticated: false, provider: null, identity: null, transport: 'device',
  expires_at: null, expired: false, has_refresh_token: false, refresh_rejected: false, usable: false,
}
const SIGNED_IN: KasLoginStatus = {
  ...SIGNED_OUT, authenticated: true, provider: 'Enterprise', identity: 'identity_center',
  expires_at: '2099-01-01T00:00:00Z', has_refresh_token: true, usable: true,
}

beforeEach(() => {
  vi.mocked(api.kasLoginStatus).mockReset().mockResolvedValue(SIGNED_OUT)
  vi.mocked(api.kasLoginBeginDevice).mockReset().mockResolvedValue({
    login_id: 'login-first', user_code: 'ABCD-EFGH',
    verification_uri_complete: 'https://example.invalid/device', expires_at: '2099-01-01T00:00:00Z',
  })
  vi.mocked(api.kasLoginPoll).mockReset().mockResolvedValue({ status: 'pending' })
  vi.mocked(api.kasLoginCancel).mockReset().mockResolvedValue({ ok: true })
  vi.mocked(api.kasLoginLogout).mockReset().mockResolvedValue({ ok: true })
  vi.mocked(api.kasLoginSources).mockReset().mockResolvedValue({
    active: 'none', kiro_crew: { stored: false }, kiro_cli: { stored: false }, name_pending: false,
  })
  vi.mocked(api.kasBundleStatus).mockReset().mockResolvedValue({ enabled: true, engine_choice: 'engine', chat_needs_sign_in: true } as never)
  vi.mocked(api.kirocrewConfig).mockReset().mockResolvedValue({ agent: { acp_backend: 'kas' } } as never)
  vi.mocked(api.patchConfig).mockReset().mockResolvedValue({} as never)
  vi.mocked(api.acpBackends).mockReset().mockResolvedValue({ backends: [] })
  vi.mocked(api.sessionsUsageRefresh).mockReset().mockRejectedValue(new Error('No usage refresh in this test'))
})

function land(hidden: number | undefined) {
  vi.mocked(api.kasLoginPoll).mockImplementation(async () => {
    vi.mocked(api.kasLoginStatus).mockResolvedValue(SIGNED_IN)
    return { status: 'authorized', provider: 'Enterprise', hidden_profiles: hidden }
  })
}

async function signIn() {
  fireEvent.click(await screen.findByRole('button', { name: 'Continue with AWS Builder ID' }))
}

function BannerRegion() {
  return <NotificationSheet sheet={useNotificationSheet()} />
}

function Dialog() {
  const [open, setOpen] = useState(true)
  return <KiroSignInDialog open={open} onOpenChange={setOpen} />
}

function FirstRun() {
  const [asking, setAsking] = useState(true)
  return (
    <FirstRunSignInHold hold={{ asking, admit: () => setAsking(false) }} resolved>
      <p>Chat ready</p>
      <BannerRegion />
    </FirstRunSignInHold>
  )
}

function expectNotice(hidden: number) {
  const notice = screen.getByTestId('hidden-profiles-notice')
  expect(notice).toHaveAttribute('role', 'status')
  expect(notice).toHaveTextContent('Signed in with Company SSO')
  expect(notice).toHaveTextContent(`Kiro profiles that don't allow sign-in with a code are hidden (${hidden}).`)
  expect(screen.getAllByTestId('hidden-profiles-notice')).toHaveLength(1)
  return notice
}

describe('the landed sign-in notice', () => {
  it('saves the built-in harness and reaches ready when one profile was hidden', async () => {
    land(1)
    const notice = renderHook(useHiddenProfilesNotice)
    renderWithProviders(<><FirstRunHarnessSetup status={status()} onDone={() => {}} /><BannerRegion /></>)
    await signIn()
    expect(await screen.findByTestId('harness-setup-ready')).toBeInTheDocument()
    expect(api.patchConfig).toHaveBeenCalledExactlyOnceWith('agent.acp_backend', 'kas')
    expect(notice.result.current).toEqual({ hidden: 1, provider: 'Enterprise' })
    expectNotice(1)
  })

  it('keeps the notice on screen after the chat prompt and its dialog unmount', async () => {
    land(1)
    const view = renderWithProviders(<><KiroSignInPrompt /><BannerRegion /></>)
    fireEvent.click(await screen.findByTestId('kiro-sign-in-open'))
    await signIn()
    await waitFor(() => expect(screen.queryByTestId('kiro-sign-in-prompt')).not.toBeInTheDocument())
    expect(screen.queryByTestId('kiro-sign-in-dialog')).not.toBeInTheDocument()
    expect(expectNotice(1)).toBeVisible()
    expect(view.container).not.toContainElement(screen.getByTestId('hidden-profiles-notice'))
  })

  it('keeps the notice visible after the first-run sign-in gate unmounts', async () => {
    vi.mocked(api.kasBundleStatus).mockResolvedValue({ enabled: false, engine_choice: 'kiro_cli', chat_needs_sign_in: true } as never)
    land(1)
    renderWithProviders(<FirstRun />)
    await signIn()
    await waitFor(() => expect(screen.getByText('Chat ready')).toBeVisible())
    expect(screen.queryByTestId('kas-login-gate')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Continue with AWS Builder ID' })).not.toBeInTheDocument()
    expect(expectNotice(1)).toBeVisible()
  })

  it.each([undefined, 0, 1])('closes the dialog after sign-in with hidden count %s', async hidden => {
    land(hidden)
    renderWithProviders(<><Dialog /><FileMenuResultToastFrame /></>)
    await signIn()
    await waitFor(() => expect(screen.queryByTestId('kiro-sign-in-dialog')).not.toBeInTheDocument())
    if (hidden) {
      expect(expectNotice(hidden)).toBeVisible()
    } else expect(screen.queryByTestId('hidden-profiles-notice')).not.toBeInTheDocument()
  })

  it.each([undefined, 0, 2])('replaces the inline Settings sign-in count through the switch dialog: %s', async hidden => {
    land(1)
    renderWithProviders(<><KiroSignInCard /><BannerRegion /></>)
    await signIn()
    await screen.findByText("Kiro profiles that don't allow sign-in with a code are hidden (1).")
    fireEvent.click(await screen.findByRole('button', { name: 'Switch account' }))
    vi.mocked(api.kasLoginBeginDevice).mockResolvedValue({
      login_id: 'login-switch', user_code: 'NEXT-CODE',
      verification_uri_complete: 'https://example.invalid/device', expires_at: '2099-01-01T00:00:00Z',
    })
    let finish!: (result: KasLoginPollResult) => void
    vi.mocked(api.kasLoginPoll).mockImplementation(() => new Promise(resolve => { finish = resolve }))
    await signIn()
    await waitFor(() => expect(api.kasLoginPoll).toHaveBeenCalledWith('login-switch', undefined))
    // A new attempt clears the old account's count before an answer lands.
    expect(screen.queryByText("Kiro profiles that don't allow sign-in with a code are hidden (1).")).not.toBeInTheDocument()
    await act(async () => { finish({ status: 'authorized', provider: 'Enterprise', hidden_profiles: hidden }) })
    await waitFor(() => expect(screen.queryByTestId('kiro-sign-in-dialog')).not.toBeInTheDocument())
    expect(screen.getByTestId('kiro-sign-in-summary')).toBeInTheDocument()
    expect(screen.queryByTestId('kas-login-hidden-profiles')).not.toBeInTheDocument()
    if (hidden) expectNotice(hidden)
    else expect(screen.queryByTestId('hidden-profiles-notice')).not.toBeInTheDocument()
  })

  it('dismisses without replaying on a remount or a status reread', async () => {
    land(1)
    const view = renderWithProviders(<><KiroSignInCard /><FileMenuResultToastFrame /></>)
    await signIn()
    const notice = await screen.findByTestId('hidden-profiles-notice')
    fireEvent.click(within(notice).getByRole('button', { name: 'Dismiss notification' }))
    expect(screen.queryByTestId('hidden-profiles-notice')).not.toBeInTheDocument()
    view.rerender(<KiroSignInCard />)
    view.rerender(<><KiroSignInCard /><FileMenuResultToastFrame /></>)
    await act(async () => { await view.queryClient.invalidateQueries({ queryKey: ['kas-login'] }) })
    expect(screen.queryByTestId('hidden-profiles-notice')).not.toBeInTheDocument()
  })

  it('does not auto-hide with the neighbouring toast', async () => {
    vi.useFakeTimers()
    try {
      setHiddenProfilesNotice({ hidden: 1, provider: 'Enterprise' })
      renderWithProviders(<FileMenuResultToastFrame />)
      await act(async () => { await vi.advanceTimersByTimeAsync(BANNER_AUTO_HIDE_MS * 2) })
      expectNotice(1)
    } finally {
      vi.useRealTimers()
    }
  })

  it.each([undefined, 0])('an authorized answer with count %s clears an earlier notice', async hidden => {
    let finish!: (result: KasLoginPollResult) => void
    vi.mocked(api.kasLoginPoll).mockImplementation(() => new Promise(resolve => { finish = resolve }))
    renderWithProviders(<><Dialog /><FileMenuResultToastFrame /></>)
    await signIn()
    await waitFor(() => expect(api.kasLoginPoll).toHaveBeenCalled())
    act(() => { setHiddenProfilesNotice({ hidden: 1, provider: 'Enterprise' }) })
    expectNotice(1)
    vi.mocked(api.kasLoginStatus).mockResolvedValue(SIGNED_IN)
    await act(async () => { finish({ status: 'authorized', provider: 'Enterprise', hidden_profiles: hidden }) })
    await waitFor(() => expect(screen.queryByTestId('kiro-sign-in-dialog')).not.toBeInTheDocument())
    expect(screen.queryByTestId('hidden-profiles-notice')).not.toBeInTheDocument()
  })

  it('clears the notice when Settings signs out', async () => {
    land(1)
    renderWithProviders(<><KiroSignInCard /><BannerRegion /></>)
    await signIn()
    await screen.findByTestId('hidden-profiles-notice')
    vi.mocked(api.kasLoginLogout).mockImplementation(async () => {
      vi.mocked(api.kasLoginStatus).mockResolvedValue(SIGNED_OUT)
      return { ok: true }
    })
    fireEvent.click(await screen.findByRole('button', { name: 'Sign out' }))
    await screen.findByTestId('kiro-sign-in-inline')
    expect(api.kasLoginLogout).toHaveBeenCalledWith('identity_center')
    expect(screen.queryByTestId('hidden-profiles-notice')).not.toBeInTheDocument()
  })
})
