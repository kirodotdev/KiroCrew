import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { KiroProfileChange } from '../pages/developer/KiroProfileChange'
import { KiroSignInCard } from '../pages/developer/KiroSignInCard'
import { api, type KasLoginProfileChoice, type KasLoginStatus } from '../api/client'
import { ApiError } from '../api/apiError'

vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      kasLoginStatus: vi.fn(),
      kirocrewConfig: vi.fn().mockResolvedValue({ agent: { acp_backend: 'kas' } }),
      kasLoginSources: vi.fn().mockResolvedValue({
        active: 'kiro_crew',
        kiro_crew: { stored: true },
        kiro_cli: { stored: false },
        name_pending: false,
      }),
      kasLoginBeginProfileChoice: vi.fn(),
      kasLoginPoll: vi.fn(),
      kasLoginCancel: vi.fn().mockResolvedValue({ ok: true }),
      sessionsUsageRefresh: vi.fn().mockRejectedValue(new Error('no refresh in this test')),
    },
  }
})

const kasLoginStatus = vi.mocked(api.kasLoginStatus)
const beginProfileChoice = vi.mocked(api.kasLoginBeginProfileChoice)
const kasLoginPoll = vi.mocked(api.kasLoginPoll)
const kasLoginCancel = vi.mocked(api.kasLoginCancel)
const sessionsUsageRefresh = vi.mocked(api.sessionsUsageRefresh)
const kirocrewConfig = vi.mocked(api.kirocrewConfig)

const US = 'arn:aws:codewhisperer:us-east-1:111122223333:profile/USUSUSUSUSUS'
const FRA = 'arn:aws:codewhisperer:eu-central-1:111122223333:profile/FRAFRAFRAFRA'
const CHOICE: KasLoginProfileChoice = {
  login_id: 'choice-1',
  profiles: [
    { arn: US, name: 'Kiro US', region: 'us-east-1' },
    { arn: FRA, name: 'Kiro Frankfurt', region: 'eu-central-1' },
  ],
  selected: US,
  current: US,
}
const COMPANY: KasLoginStatus = {
  authenticated: true,
  provider: 'Enterprise',
  identity: 'identity_center',
  transport: 'device',
  expires_at: '2099-01-01T00:00:00Z',
  expired: false,
  has_refresh_token: true,
  refresh_rejected: false,
  usable: true,
  profile: { region: 'us-east-1', account: '111122223333' },
  can_change_profile: true,
}

/** The card for *status*, once its signed-in buttons show. */
async function card(status: KasLoginStatus) {
  kasLoginStatus.mockResolvedValue(status)
  const view = renderWithProviders(<KiroSignInCard />)
  await screen.findByTestId('kiro-sign-in-logout')
  return view
}

/** The card with the profile dialog open on the two profiles. */
async function choosing(offered: KasLoginProfileChoice = CHOICE) {
  beginProfileChoice.mockResolvedValue(offered)
  const view = await card(COMPANY)
  fireEvent.click(screen.getByTestId('kiro-profile-change'))
  const choice = await screen.findByTestId('kas-profile-choice')
  return { ...view, choice }
}

describe('KiroProfileChange', () => {
  beforeEach(() => {
    kasLoginStatus.mockReset()
    beginProfileChoice.mockReset()
    kasLoginPoll.mockReset()
    kasLoginCancel.mockClear()
    sessionsUsageRefresh.mockClear()
    kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'kas' } } as never)
  })

  it.each([
    ['a social sign-in', { ...COMPANY, provider: 'Google', identity: 'social', profile: null, can_change_profile: false }],
    ['a company sign-in whose profile is pinned', { ...COMPANY, can_change_profile: false }],
    ['a gateway that does not offer it', { ...COMPANY, can_change_profile: undefined }],
    ['a sign-in that expired', { ...COMPANY, refresh_rejected: true }],
  ])('offers no profile change for %s', async (_name, status) => {
    await card(status)
    expect(screen.queryByTestId('kiro-profile-change')).toBeNull()
  })

  it('changes a US sign-in to the Frankfurt profile with no new sign-in', async () => {
    kasLoginPoll.mockResolvedValue({ status: 'authorized' })
    const { choice } = await choosing()
    expect(within(choice).getByTestId('kas-profile-choice-intro')).toHaveTextContent(/^Chats that use this Kiro sign-in/)
    // Each profile by name and Region, as on the sign-in step.
    expect(within(choice).getByText('Kiro US')).toBeInTheDocument()
    expect(within(choice).getByText('us-east-1')).toBeInTheDocument()
    expect(within(choice).getByText('eu-central-1')).toBeInTheDocument()
    // The profile in use is selected, and picking it again changes nothing.
    expect(within(choice).getByRole('radio', { name: 'Kiro US' })).toBeChecked()
    expect(within(choice).getByRole('button', { name: 'Change profile' })).toBeDisabled()

    const statusReads = kasLoginStatus.mock.calls.length
    fireEvent.click(within(choice).getByRole('radio', { name: 'Kiro Frankfurt' }))
    fireEvent.click(within(choice).getByRole('button', { name: 'Change profile' }))

    await waitFor(() => expect(screen.queryByTestId('kiro-profile-change-dialog')).toBeNull())
    expect(kasLoginPoll).toHaveBeenCalledWith('choice-1', FRA)
    // The card and the credits re-read: both name the new profile's Region.
    await waitFor(() => expect(kasLoginStatus.mock.calls.length).toBeGreaterThan(statusReads))
    await waitFor(() => expect(sessionsUsageRefresh).toHaveBeenCalled())
    expect(kasLoginCancel).not.toHaveBeenCalled()
  })

  it('says what to set when Kiro Crew cannot use the proxy', async () => {
    const body = JSON.stringify({ error: 'gateway detail', code: 'proxy_unsupported', proxy: 'socks5://proxy.example:1080' })
    beginProfileChoice.mockRejectedValue(new ApiError(502, 'gateway detail', body))
    await card(COMPANY)
    fireEvent.click(screen.getByTestId('kiro-profile-change'))
    expect(await screen.findByTestId('kiro-profile-change-error')).toHaveTextContent(
      "Set an HTTP or HTTPS proxy, then try again. Kiro Crew can't use socks5://proxy.example:1080.",
    )
  })

  it('keeps a reopened profile choice open when the previous pick answers late', async () => {
    let resolvePoll!: (result: Awaited<ReturnType<typeof api.kasLoginPoll>>) => void
    kasLoginPoll.mockReturnValueOnce(new Promise(resolve => { resolvePoll = resolve }))
    const { choice, queryClient } = await choosing()
    fireEvent.click(within(choice).getByRole('radio', { name: 'Kiro Frankfurt' }))
    fireEvent.click(within(choice).getByRole('button', { name: 'Change profile' }))
    await waitFor(() => expect(kasLoginPoll).toHaveBeenCalledWith('choice-1', FRA))

    fireEvent.click(within(screen.getByTestId('kiro-profile-change-dialog')).getByRole('button', { name: 'Close' }))
    await waitFor(() => expect(screen.queryByTestId('kiro-profile-change-dialog')).toBeNull())
    expect(kasLoginCancel).toHaveBeenCalledWith('choice-1')
    beginProfileChoice.mockResolvedValue({ ...CHOICE, login_id: 'choice-2' })
    fireEvent.click(screen.getByTestId('kiro-profile-change'))
    const reopened = await screen.findByTestId('kas-profile-choice')
    fireEvent.click(within(reopened).getByRole('radio', { name: 'Kiro Frankfurt' }))
    const statusReads = kasLoginStatus.mock.calls.length

    await act(async () => { resolvePoll({ status: 'authorized' }) })
    await waitFor(() => expect(queryClient.isMutating()).toBe(0))
    await waitFor(() => expect(kasLoginStatus.mock.calls.length).toBeGreaterThan(statusReads))
    await waitFor(() => expect(sessionsUsageRefresh).toHaveBeenCalled())
    expect(screen.getByTestId('kiro-profile-change-dialog')).toBeInTheDocument()
    expect(screen.getByTestId('kas-profile-choice')).toBe(reopened)
    expect(within(reopened).getByRole('radio', { name: 'Kiro Frankfurt' })).toBeChecked()
    expect(kasLoginCancel).not.toHaveBeenCalledWith('choice-2')
  })

  it('lets the preselected profile be picked when the one in use is not listed', async () => {
    kasLoginPoll.mockResolvedValue({ status: 'authorized' })
    const { choice } = await choosing({ ...CHOICE, current: '' })
    expect(within(choice).getByRole('radio', { name: 'Kiro US' })).toBeChecked()
    // Nothing is in use, so no row says so.
    expect(within(choice).queryByText('In use')).toBeNull()
    fireEvent.click(within(choice).getByRole('button', { name: 'Change profile' }))
    await waitFor(() => expect(kasLoginPoll).toHaveBeenCalledWith('choice-1', US))
  })

  it('marks the profile in use and says what the change does, under the dialog title alone', async () => {
    const { choice } = await choosing()
    expect(within(choice).getByRole('radio', { name: 'Kiro US' })).toHaveAccessibleDescription('In use')
    expect(within(choice).getByRole('radio', { name: 'Kiro Frankfurt' })).not.toHaveAccessibleDescription()
    expect(within(choice).getAllByText('In use')).toHaveLength(1)
    expect(within(choice).getByTestId('kas-profile-choice-intro')).toHaveTextContent(
      'Chats that use this Kiro sign-in switch to the new profile at their next message. Their credits then count against the new profile.',
    )
    // The dialog title names the step; the sign-in step's own heading is not repeated.
    expect(within(choice).queryByText('Choose a Kiro profile')).toBeNull()
    expect(within(choice).getByRole('radiogroup', { name: 'Choose a Kiro profile' })).toBeInTheDocument()
    expect(within(choice).queryByRole('button', { name: 'Continue' })).toBeNull()
  })

  it('sits on its own line, apart from Switch account and Sign out', async () => {
    await card(COMPANY)
    const row = screen.getByTestId('kiro-sign-in-logout').parentElement
    expect(within(row as HTMLElement).getByRole('button', { name: 'Switch account' })).toBeInTheDocument()
    expect(within(row as HTMLElement).queryByTestId('kiro-profile-change')).toBeNull()
    expect(screen.getByTestId('kiro-profile-change')).toHaveTextContent('Change Kiro profile')
  })

  it('drops the choice on Cancel and stores nothing', async () => {
    const { choice } = await choosing()
    fireEvent.click(within(choice).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByTestId('kiro-profile-change-dialog')).toBeNull())
    expect(kasLoginCancel).toHaveBeenCalledWith('choice-1')
    expect(kasLoginPoll).not.toHaveBeenCalled()
  })

  it('drops the choice when the card goes away', async () => {
    const { unmount } = await choosing()
    unmount()
    expect(kasLoginCancel).toHaveBeenCalledWith('choice-1')
  })

  it('lists a sign-in\'s one profile as in use, with nothing to press but Cancel', async () => {
    const { choice } = await choosing({ ...CHOICE, profiles: [CHOICE.profiles[0]] })
    expect(within(choice).getAllByRole('radio')).toHaveLength(1)
    expect(within(choice).getByRole('radio', { name: 'Kiro US' })).toBeChecked()
    expect(within(choice).getByText('In use')).toBeInTheDocument()
    expect(within(choice).queryByRole('button', { name: 'Change profile' })).toBeNull()
    expect(within(choice).getByTestId('kas-profile-choice-intro')).toHaveTextContent(
      'Your organization gives this sign-in one Kiro profile, the one in use.',
    )
    expect(within(choice).getByRole('button', { name: 'Close' })).toBeInTheDocument()
  })

  it('says why the other profiles are left out for a sign-in made with a code', async () => {
    const { choice } = await choosing({ ...CHOICE, profiles: [CHOICE.profiles[0]], hidden_profiles: 2 })
    expect(within(choice).getByTestId('kas-profile-choice-intro')).toHaveTextContent(
      "Kiro profiles that don't allow sign-in with a code are hidden (2).",
    )
    expect(within(choice).queryByTestId('kas-profile-choice-hidden')).toBeNull()
  })

  it('counts the hidden profiles under the ones it offers', async () => {
    const { choice } = await choosing({ ...CHOICE, hidden_profiles: 1 })
    expect(within(choice).getByTestId('kas-profile-choice-hidden')).toHaveTextContent('are hidden (1).')
  })

  it.each([
    ['takes only codes', 'device' as const, "You can't change your Kiro profile because your organization turned off sign-in with a code. Ask your admin to turn it on."],
    ['was opened from another computer', 'loopback' as const, "You can't change your Kiro profile because your organization turned off sign-in with a code. If Kiro Crew runs on a computer with a browser, open it there and sign in again. Otherwise, ask your admin to turn it on."],
  ])('says a sign-in made with a code has no profile left to change to: Kiro Crew %s', async (_label, transport, sentence) => {
    beginProfileChoice.mockRejectedValue(
      new ApiError(409, 'gateway sentence', JSON.stringify({ code: 'device_code_sign_in_off' })),
    )
    await card({ ...COMPANY, transport })
    fireEvent.click(screen.getByTestId('kiro-profile-change'))
    const error = await screen.findByTestId('kiro-profile-change-error')
    expect(error).toHaveTextContent(sentence)
    expect(error).not.toHaveTextContent('gateway sentence')
  })

  it.each([
    [true, 'kas', false],
    [false, 'kas', true],
    [true, 'kiro', true],
  ])('gates the code-disabled hand-off for auto=%s on %s', async (auto, backend, handoff) => {
    kirocrewConfig.mockResolvedValue({ agent: { acp_backend: backend } } as never)
    beginProfileChoice.mockRejectedValue(
      new ApiError(409, 'gateway sentence', JSON.stringify({ code: 'device_code_sign_in_off' })),
    )
    renderWithProviders(<KiroProfileChange auto={auto} />)
    if (!auto) fireEvent.click(screen.getByTestId('kiro-profile-change'))
    const error = await screen.findByTestId('kiro-profile-change-error')
    expect(error).toHaveTextContent('turned off sign-in with a code')
    const askAgent = within(error).queryByRole('button', { name: /Ask the agent/ })
    if (handoff) expect(askAgent).toBeInTheDocument()
    else expect(askAgent).toBeNull()
  })

  it('offers the change to a sole listed profile that is not the one in use', async () => {
    const { choice } = await choosing({ ...CHOICE, profiles: [CHOICE.profiles[1]], selected: FRA, current: '' })
    expect(within(choice).getByRole('radio', { name: 'Kiro Frankfurt' })).toBeChecked()
    expect(within(choice).getByRole('button', { name: 'Change profile' })).toBeEnabled()
  })

  it.each([
    ['no_kiro_profile', "Ask your administrator to give this sign-in a Kiro profile. Without one, it can't run chats."],
    ['organization_blocked', "Your organization's security settings are blocking Kiro. If you're not on your organization's network or VPN, connect and try again. If that doesn't help, ask your admin to allow Kiro."],
  ])('shows the translated %s text, not the gateway\'s English one', async (code, sentence) => {
    beginProfileChoice.mockRejectedValue(new ApiError(409, 'gateway sentence', JSON.stringify({ code })))
    await card(COMPANY)
    fireEvent.click(screen.getByTestId('kiro-profile-change'))
    const error = await screen.findByTestId('kiro-profile-change-error')
    expect(error).toHaveTextContent(sentence)
    expect(error).not.toHaveTextContent('gateway sentence')
    expect(within(error).queryByRole('button', { name: /Ask the agent/ })).toBeNull()
  })

  it('shows why the profiles could not be listed, with no hand-off when the agents run as the expired sign-in', async () => {
    beginProfileChoice.mockRejectedValue(
      new ApiError(409, 'This sign-in has expired. Sign in again.', '{"code":"sign_in_expired"}'),
    )
    await card(COMPANY)
    fireEvent.click(screen.getByTestId('kiro-profile-change'))
    const error = await screen.findByTestId('kiro-profile-change-error')
    expect(error).toHaveTextContent('This sign-in has expired. Sign in again.')
    expect(within(error).queryByRole('button', { name: /Ask the agent/ })).toBeNull()
  })

  it.each([
    ['an expiry off KAS', 'kiro', '{"code":"sign_in_expired"}'],
    ['another failure on KAS', 'kas', '{"code":"profiles_unavailable"}'],
  ])('offers the hand-off for %s', async (_name, backend, body) => {
    kirocrewConfig.mockResolvedValue({ agent: { acp_backend: backend } } as never)
    beginProfileChoice.mockRejectedValue(new ApiError(409, 'The profiles could not be listed.', body))
    await card(COMPANY)
    fireEvent.click(screen.getByTestId('kiro-profile-change'))
    const error = await screen.findByTestId('kiro-profile-change-error')
    expect(within(error).getByRole('button', { name: /Ask the agent/ })).toBeInTheDocument()
  })

  it('says the sign-in changed when the gateway stored nothing for that reason', async () => {
    kasLoginPoll.mockResolvedValue({ status: 'error', code: 'sign_in_changed' })
    const { choice } = await choosing()
    fireEvent.click(within(choice).getByRole('radio', { name: 'Kiro Frankfurt' }))
    fireEvent.click(within(choice).getByRole('button', { name: 'Change profile' }))
    expect(await screen.findByTestId('kiro-profile-change-error')).toHaveTextContent(
      'The profile was not changed. Your sign-in changed while this was open. Close this and open it again.',
    )
    expect(sessionsUsageRefresh).not.toHaveBeenCalled()
  })

  it.each([
    ['a choice that timed out', { status: 'expired' as const }, 'The profile was not changed. The choice waited too long and timed out. Close this and choose again.'],
    ['an error with no code', { status: 'error' as const }, 'The profile was not changed. Close this and choose again.'],
  ])('says why nothing was stored for %s', async (_name, answer, sentence) => {
    kasLoginPoll.mockResolvedValue(answer)
    const { choice } = await choosing()
    fireEvent.click(within(choice).getByRole('radio', { name: 'Kiro Frankfurt' }))
    fireEvent.click(within(choice).getByRole('button', { name: 'Change profile' }))
    expect(await screen.findByTestId('kiro-profile-change-error')).toHaveTextContent(sentence)
  })
})
