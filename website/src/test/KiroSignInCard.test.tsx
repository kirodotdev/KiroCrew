import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { KiroSignInCard } from '../pages/developer/KiroSignInCard'
import { KIRO_SIGN_IN_PATH } from '../pages/developer/kiroSignInLink'
import { KIRO_SIGN_IN_HIGHLIGHT_ANCHOR } from '../hooks/useSettingHighlight'
import { SETTINGS_MANUAL } from '../components/commandPalette/settingsManual'
import { KIRO_ACCOUNT_EMAIL_HIDDEN_KEY } from '../components/KiroAccountModal'
import { usePersistedBool } from '../hooks/usePersistedBool'
import { api, type KasLoginStatus } from '../api/client'
import { ApiError } from '../api/apiError'
import { RELAY_VIEWER_CREWS_KEY } from '../hooks/useRelayViewerCrews'
import { KAS_LOGIN_STATUS_KEY } from '../hooks/useKasLogin'
import { parseKiroUsagePayload } from '../api/kiroUsage'
import { isRelayedPane } from '../lib/basePath'

vi.mock('../lib/basePath', async importOriginal => ({
  ...await importOriginal<typeof import('../lib/basePath')>(),
  isRelayedPane: vi.fn(() => false),
}))

vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      kasLoginStatus: vi.fn(),
      // Stubbed so no test races a real config request (see beforeEach).
      kirocrewConfig: vi.fn(),
      // No kiro-cli sign-in beside the card's own: the card says nothing extra.
      kasLoginSources: vi.fn().mockResolvedValue({
        active: 'none',
        kiro_crew: { stored: false },
        kiro_cli: { stored: false },
        name_pending: false,
      }),
      kasLoginLogout: vi.fn().mockResolvedValue({ ok: true }),
      kasApiKeySave: vi.fn().mockResolvedValue({ ok: true }),
      kasApiKeyRemove: vi.fn().mockResolvedValue({ ok: true }),
      kasLoginBeginDevice: vi.fn().mockResolvedValue({
        login_id: 'login-1',
        user_code: 'ABCD-EFGH',
        verification_uri_complete: 'https://example.invalid/device?user_code=ABCD-EFGH',
        expires_at: '2099-01-01T00:00:00Z',
      }),
      kasLoginPoll: vi.fn().mockResolvedValue({ status: 'pending' }),
      kasLoginBeginLoopback: vi.fn(),
      kasLoginCancel: vi.fn().mockResolvedValue({ ok: true }),
      // A landed sign-in asks for a fresh credit reading. Refused by default, so a
      // test that does not care keeps the plain re-read fallback and no network.
      sessionsUsageRefresh: vi.fn().mockRejectedValue(new Error('no refresh in this test')),
    },
  }
})

const kasLoginStatus = vi.mocked(api.kasLoginStatus)
// #36156: the saved config with KAS as the main harness, and a usage reading naming an account.
const ON_KAS = { agent: { acp_backend: 'kas' } }
const ADA = { used: 1, limit: 10, bonusCredits: [], email: 'ada@example.com' }
const kirocrewConfig = vi.mocked(api.kirocrewConfig)
const kasLoginLogout = vi.mocked(api.kasLoginLogout)
const kasLoginBeginDevice = vi.mocked(api.kasLoginBeginDevice)

const SIGNED_OUT: KasLoginStatus = {
  authenticated: false,
  provider: '',
  identity: '',
  transport: 'device',
  expires_at: null,
  expired: false,
  has_refresh_token: false,
  refresh_rejected: false,
  usable: false,
}

const SIGNED_IN: KasLoginStatus = {
  authenticated: true,
  provider: 'Google',
  identity: 'social',
  transport: 'device',
  expires_at: '2099-01-01T00:00:00Z',
  expired: false,
  has_refresh_token: true,
  refresh_rejected: false,
  usable: true,
}

/** Waits for the sign-in choices the signed-out card shows in place. */
async function openSignIn() {
  await screen.findByTestId('kiro-sign-in-inline')
}

beforeEach(() => {
  vi.mocked(isRelayedPane).mockReset().mockReturnValue(false)
  vi.mocked(api.kasApiKeySave).mockReset().mockResolvedValue({ ok: true })
  vi.mocked(api.kasApiKeyRemove).mockReset().mockResolvedValue({ ok: true })
  vi.mocked(api.kasLoginBeginLoopback).mockReset()
})

describe('KiroSignInCard', () => {
  beforeEach(() => {
    kasLoginStatus.mockReset()
    kirocrewConfig.mockReset()
    kirocrewConfig.mockResolvedValue(ON_KAS as Awaited<ReturnType<typeof api.kirocrewConfig>>)
    kasLoginLogout.mockClear()
    kasLoginBeginDevice.mockClear()
  })

  it('deep-links to Settings > Kiro account, ringing the card', () => {
    // The chat error row navigates to KIRO_SIGN_IN_PATH; the route must open the
    // Settings tab that renders the card (pinned end to end in
    // SettingsPage.agentHarnessSignIn.test.tsx) and carry the card's own anchor.
    expect(KIRO_SIGN_IN_HIGHLIGHT_ANCHOR).toBe('kiro-sign-in')
    // The colon is percent-encoded so the route constant carries no prose-shaped
    // quasi; URLSearchParams decodes it back to `key:kiro-sign-in` on read.
    expect(KIRO_SIGN_IN_PATH).toBe('/settings/kiro-account?highlight=key%3Akiro-sign-in')
    expect(new URL(KIRO_SIGN_IN_PATH, 'http://x').searchParams.get('highlight')).toBe(`key:${KIRO_SIGN_IN_HIGHLIGHT_ANCHOR}`)
    // Search finds it by "sign out" / "switch account" (its own entry).
    expect(SETTINGS_MANUAL.find(e => e.id === 'kiro-account.kiro-sign-in')?.tab).toBe('kiro-account')
  })

  it('names the signed-in account next to the provider (#36156)', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    // The top bar's whoami-backed reading is the only place a name exists; on KAS it names the vault account.
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
      queryClient.setQueryData(['kiro-usage'], ADA)
    })
    const account = () => screen.getByTestId('kiro-sign-in-account')
    try {
      await waitFor(() => expect(account()).toHaveTextContent('ada@example.com'))
      // Hidden by default, like the account popup: blurred, with the card's own Show toggle beside it.
      expect(account().querySelector('[data-account-hidden="true"]')).toHaveTextContent('ada@example.com')
      fireEvent.click(within(account()).getByRole('button', { name: 'Show email' }))
      expect(account().querySelector('[data-account-hidden]')).toBeNull()
    } finally {
      localStorage.removeItem('kirocrew:account-email-hidden')
    }
  })

  it('names an account name (not an e-mail) without blurring it (#36156)', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
      queryClient.setQueryData(['kiro-usage'], { used: 1, limit: 10, bonusCredits: [], account: 'Ada Lovelace' })
    })
    const account = () => screen.getByTestId('kiro-sign-in-account')
    await waitFor(() => expect(account()).toHaveTextContent('Ada Lovelace'))
    expect(account().querySelector('[data-account-hidden]')).toBeNull()
  })

  it('follows the account popup hide toggle on a card that is already showing (#36156)', async () => {
    // The popup's own toggle, mounted beside the card as the dashboard has them.
    function PopupToggle() {
      const [hidden, setHidden] = usePersistedBool(KIRO_ACCOUNT_EMAIL_HIDDEN_KEY, true)
      return <button onClick={() => setHidden(!hidden)}>{hidden ? 'popup: show' : 'popup: hide'}</button>
    }
    try {
      kasLoginStatus.mockResolvedValue(SIGNED_IN)
      const { queryClient } = renderWithProviders(<><KiroSignInCard /><PopupToggle /></>)
      act(() => {
        queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
        queryClient.setQueryData(['kiro-usage'], ADA)
      })
      const account = () => screen.getByTestId('kiro-sign-in-account')
      await waitFor(() => expect(account().querySelector('[data-account-hidden="true"]')).not.toBeNull())
      fireEvent.click(screen.getByRole('button', { name: 'popup: show' }))
      await waitFor(() => expect(account().querySelector('[data-account-hidden]')).toBeNull())
      fireEvent.click(screen.getByRole('button', { name: 'popup: hide' }))
      await waitFor(() => expect(account().querySelector('[data-account-hidden="true"]')).not.toBeNull())
    } finally {
      localStorage.removeItem('kirocrew:account-email-hidden')
    }
  })

  it('names no account when the main harness is kiro-cli, whose login the usage reading then names (#36156)', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'kiro' } } as Awaited<ReturnType<typeof api.kirocrewConfig>>)
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], { agent: { acp_backend: 'kiro' } })
      queryClient.setQueryData(['kiro-usage'], ADA)
    })
    await waitFor(() => expect(screen.getByTestId('kiro-sign-in-state')).toHaveTextContent('Signed in with Google'))
    expect(screen.queryByTestId('kiro-sign-in-account')).toBeNull()
    expect(screen.queryByText('ada@example.com')).toBeNull()
  })

  it('shows a loader while the first status read is in flight', () => {
    kasLoginStatus.mockReturnValue(new Promise(() => {}))
    renderWithProviders(<KiroSignInCard />)
    expect(screen.getByTestId('kiro-sign-in-pending')).toBeInTheDocument()
    const card = screen.getByTestId('kiro-sign-in-card')
    // Neither header until the status says which state this is.
    expect(screen.queryByTestId('kiro-sign-in-hero')).toBeNull()
    expect(screen.queryByTestId('kiro-sign-in-summary')).toBeNull()
    // The anchor useSettingHighlight's direct lookup rings for KIRO_SIGN_IN_PATH.
    expect(card).toHaveAttribute('data-setting-key', KIRO_SIGN_IN_HIGHLIGHT_ANCHOR)
  })

  it('not the owner: says whose sign-in it is, with no error, no Check again and no sign-in choices', async () => {
    const message = 'Only the dashboard owner can manage Kiro sign-in.'
    const refusal = () => new ApiError(403, message, JSON.stringify({ error: message, code: 'owner_only' }))
    kasLoginStatus.mockRejectedValue(refusal())
    vi.mocked(api.kasLoginSources).mockRejectedValueOnce(refusal())
    renderWithProviders(<KiroSignInCard />)
    expect(await screen.findByTestId('kas-login-owner-only')).toHaveTextContent(message)
    // Settled, not a remount loop: one read, and the line stays in place of the spinner.
    for (let i = 0; i < 5; i += 1) await act(async () => { await Promise.resolve() })
    expect(kasLoginStatus).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('kiro-sign-in-pending')).toBeNull()
    expect(screen.getByTestId('kas-login-owner-only')).toBeInTheDocument()
    expect(screen.queryByTestId('kas-login-status-error')).toBeNull()
    expect(screen.queryByTestId('kiro-sign-in-sources-error')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Check again' })).toBeNull()
    expect(screen.queryByTestId('kiro-sign-in-inline')).toBeNull()
  })

  it('signed out: the card shows the shared sign-in choices in place, with no Sign in button or dialog', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    renderWithProviders(<KiroSignInCard />)
    const inline = await screen.findByTestId('kiro-sign-in-inline')
    expect(screen.queryByTestId('kiro-sign-in-open')).toBeNull()
    expect(screen.queryByTestId('kiro-sign-in-dialog')).toBeNull()
    expect(within(inline).getByRole('button', { name: 'Continue with Google' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Continue with GitHub' })).toBeInTheDocument()
    // Card chrome, the dialog's own content: a region, no scrim/main and no page headline.
    expect(screen.getByTestId('kas-login-embedded')).toBeInTheDocument()
    expect(screen.queryByRole('main')).toBeNull()
    expect(screen.queryByRole('heading', { level: 1 })).toBeNull()
    expect(screen.queryByTestId('kiro-sign-in-summary')).toBeNull()
    // The page's own header: the ghost, "Sign in to Kiro" and one line.
    const hero = screen.getByTestId('kiro-sign-in-hero')
    expect(within(hero).getByTestId('looking-ghost')).toBeInTheDocument()
    expect(within(hero).getByRole('heading', { name: 'Sign in to Kiro' })).toBeInTheDocument()
    expect(hero).toHaveTextContent('Your agents run on your Kiro account.')
  })

  it('signed out while Kiro Agent signs in with KIRO_API_KEY: the header says so, not "Sign in to Kiro"', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => { queryClient.setQueryData(['kas-bundle'], { api_key_in_use: true, api_key_ignored: false }) })
    const hero = await screen.findByTestId('kiro-sign-in-hero')
    // An entry left from before a switch of harness says nothing: only Kiro Agent as the main harness shows it.
    expect(hero).not.toHaveAttribute('data-hero')
    act(() => { queryClient.setQueryData(['kirocrewConfig'], ON_KAS) })
    await waitFor(() => expect(hero).toHaveAttribute('data-hero', 'api-key'))
    expect(within(hero).getByRole('heading', { name: 'Running on KIRO_API_KEY' })).toBeInTheDocument()
    expect(hero).toHaveTextContent("You don't need to sign in here.")
    expect(screen.queryByRole('heading', { name: 'Sign in to Kiro' })).toBeNull()
    expect(screen.queryByText('Your agents run on your Kiro account.')).toBeNull()
    expect(screen.queryByTestId('kiro-sign-in-api-key-ignored')).toBeNull()
    // Signing in stays possible: a sign-in stored here is used in place of the key.
    expect(await screen.findByRole('button', { name: 'Continue with Google' })).toBeInTheDocument()
  })

  it('signed out while Kiro Agent signs in with KIRO_API_KEY: no Sign out, but the key has its own Replace and Remove', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
      queryClient.setQueryData(['kas-bundle'], {
        api_key_in_use: true, api_key_ignored: false, api_key_source: 'env_file',
      })
    })
    expect(await screen.findByRole('button', { name: 'Replace key' })).toBeInTheDocument()
    expect(screen.getAllByTestId('kiro-api-key-in-use')).toHaveLength(1)
    // Already in use: nothing to turn on.
    expect(screen.queryByRole('button', { name: 'Use this key' })).toBeNull()
    // The key is not a sign-in stored here, so nothing offers to sign it out.
    expect(screen.queryByTestId('kiro-sign-in-logout')).toBeNull()
    // No second way to add a key while one is in use.
    expect(screen.queryByTestId('kiro-api-key-choice')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Remove key' }))
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent("Kiro Crew removes the key from this machine and stops using it.")
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remove key' }))
    await waitFor(() => expect(api.kasApiKeyRemove).toHaveBeenCalledTimes(1))
  })

  it.each([
    ['signed out with no key', SIGNED_OUT, ''],
    ['signed in with no key', SIGNED_IN, ''],
    ['signed out with an inactive launch key', SIGNED_OUT, 'launch'],
    ['signed in with an inactive launch key', SIGNED_IN, 'launch'],
  ])('a relayed pane %s offers no key choice or form', async (_label, status, source) => {
    vi.mocked(isRelayedPane).mockReturnValue(true)
    kasLoginStatus.mockResolvedValue(status)
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
      queryClient.setQueryData(['kas-bundle'], { api_key_in_use: false, api_key_source: source })
    })
    await screen.findByTestId(status.authenticated ? 'kiro-sign-in-summary' : 'kiro-sign-in-inline')
    expect(screen.queryByTestId('kiro-api-key-choice')).toBeNull()
    expect(screen.queryByTestId('kiro-api-key-form')).toBeNull()
    expect(screen.queryByTestId('kiro-api-key-remove')).toBeNull()
  })

  it.each([
    ['unused saved key', 'env_file', false],
    ['active saved key', 'env_file', true],
    ['active launch key', 'launch', true],
  ])('a relayed pane with an %s shows status without key actions', async (_label, source, inUse) => {
    vi.mocked(isRelayedPane).mockReturnValue(true)
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    vi.mocked(api.kasApiKeySave).mockReset().mockResolvedValue({ ok: true })
    vi.mocked(api.kasApiKeyRemove).mockReset().mockResolvedValue({ ok: true })
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
      queryClient.setQueryData(['kas-login'], SIGNED_IN)
      queryClient.setQueryData(['kas-bundle'], {
        api_key_in_use: inUse, api_key_first: true, api_key_source: source,
        api_key_can_take_priority: true,
      })
    })
    if (inUse) await screen.findByRole('heading', { name: 'Running on KIRO_API_KEY' })
    else await screen.findByTestId('kiro-sign-in-summary')
    expect(screen.queryByTestId('kiro-api-key-choice')).toBeNull()
    expect(screen.queryByTestId('kiro-api-key-replace')).toBeNull()
    expect(screen.queryByTestId('kiro-api-key-use')).toBeNull()
    expect(screen.queryByTestId('kiro-api-key-use-sign-in')).toBeNull()
    expect(screen.queryByTestId('kiro-api-key-form')).toBeNull()
    expect(screen.queryByTestId('kiro-api-key-remove')).toBeNull()
    expect(api.kasApiKeySave).not.toHaveBeenCalled()
    expect(api.kasApiKeyRemove).not.toHaveBeenCalled()
  })

  it('signed out with a saved key that is not used: Use this key turns it on, with no setting to edit', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    vi.mocked(api.kasApiKeySave).mockClear()
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
      queryClient.setQueryData(['kas-bundle'], {
        api_key_in_use: false, api_key_ignored: true, api_key_source: 'env_file',
      })
    })
    const use = await screen.findByRole('button', { name: 'Use this key' })
    expect(screen.getByRole('button', { name: 'Replace key' })).toBeVisible()
    expect(screen.getByRole('button', { name: 'Remove key' })).toBeVisible()
    // The button replaces the setting-and-restart step.
    expect(screen.queryByTestId('kiro-sign-in-api-key-ignored')).toBeNull()
    expect(screen.queryByText(/agent\.kas_api_key_sign_in/)).toBeNull()
    fireEvent.click(use)
    await waitFor(() => expect(api.kasApiKeySave).toHaveBeenCalledWith({ first: true }))
    expect(screen.queryByTestId('kiro-api-key-form')).toBeNull()
  })

  it('signed out with a saved key that is not used: one line above its buttons says a key is saved, with no part of the key', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
      queryClient.setQueryData(['kas-bundle'], {
        api_key_in_use: false, api_key_ignored: true, api_key_source: 'env_file',
      })
    })
    const line = await screen.findByTestId('kiro-api-key-saved-unused')
    expect(line).toHaveTextContent(/^An API key is saved on this machine but not in use\.$/)
    const use = screen.getByRole('button', { name: 'Use this key' })
    // Above the buttons it names.
    expect(line.compareDocumentPosition(use) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(screen.getAllByTestId('kiro-api-key-saved-unused')).toHaveLength(1)
  })

  it.each([
    ['signed out, the saved key in use', SIGNED_OUT, { api_key_in_use: true, api_key_ignored: false, api_key_source: 'env_file' }, 'kiro-api-key-remove'],
    ['signed out, an unused key set at launch', SIGNED_OUT, { api_key_in_use: false, api_key_ignored: true, api_key_source: 'launch' }, 'kiro-sign-in-api-key-ignored'],
    ['signed in, the saved key not in use', SIGNED_IN, { api_key_in_use: false, api_key_ignored: true, api_key_source: 'env_file', api_key_first: false }, 'kiro-api-key-use'],
  ])('%s: no saved-key line', async (_label, status, engine, shown) => {
    kasLoginStatus.mockResolvedValue(status)
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
      queryClient.setQueryData(['kas-bundle'], engine)
    })
    expect(await screen.findByTestId(status.authenticated ? 'kiro-sign-in-summary' : 'kiro-api-key-in-use')).toBeInTheDocument()
    expect(await screen.findByTestId(shown)).toBeInTheDocument()
    expect(screen.queryByTestId('kiro-api-key-saved-unused')).toBeNull()
  })

  it.each(['', 'test-key-value-0001'])('a hidden priority checkbox is omitted when saving key %j', async key => {
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    vi.mocked(api.kasApiKeySave).mockClear()
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
      queryClient.setQueryData(['kas-bundle'], {
        api_key_in_use: false, api_key_source: 'env_file', api_key_can_take_priority: false,
      })
    })
    const replace = await screen.findByRole('button', { name: 'Replace key' })
    expect(screen.getByRole('button', { name: 'Remove key' })).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Use this key' })).toBeNull()
    fireEvent.click(replace)
    const form = await screen.findByTestId('kiro-api-key-form')
    expect(within(form).getByLabelText('API key')).toBeVisible()
    expect(within(form).queryByLabelText('Use this key instead of my sign-in')).toBeNull()
    const save = within(form).getByRole('button', { name: 'Save key' })
    expect(save).toBeEnabled()
    fireEvent.change(within(form).getByLabelText('API key'), { target: { value: key } })
    fireEvent.click(save)
    await waitFor(() => expect(api.kasApiKeySave).toHaveBeenCalledExactlyOnceWith(key ? { key } : {}))
    await waitFor(() => expect(screen.queryByTestId('kiro-api-key-form')).toBeNull())
  })

  it('signed out with a saved inactive key: offers Replace and Remove without activating it', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    vi.mocked(api.kasApiKeyRemove).mockClear()
    vi.mocked(api.kasApiKeySave).mockClear()
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
      queryClient.setQueryData(['kas-bundle'], {
        api_key_in_use: false, api_key_source: 'env_file',
      })
    })
    expect(await screen.findByRole('button', { name: 'Continue with Google' })).toBeVisible()
    expect(await screen.findByRole('button', { name: 'Replace key' })).toBeVisible()
    expect(screen.getAllByTestId('kiro-api-key-in-use')).toHaveLength(1)
    expect(screen.queryByTestId('kiro-api-key-choice')).toBeNull()
    expect(screen.queryByRole('heading', { name: 'Running on KIRO_API_KEY' })).toBeNull()
    expect(screen.getByRole('button', { name: 'Remove key' }).querySelector('.lucide-trash-2')).not.toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Remove key' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remove key' }))
    await waitFor(() => expect(api.kasApiKeyRemove).toHaveBeenCalledTimes(1))
    expect(api.kasApiKeySave).not.toHaveBeenCalled()
  })

  it('signed out with the key first: no sign-in choices, since a sign-in here would not be used', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
      queryClient.setQueryData(['kas-bundle'], { api_key_in_use: true, api_key_first: true, api_key_source: 'env_file' })
    })
    expect(await screen.findByTestId('kiro-api-key-in-use')).toBeInTheDocument()
    // jsdom applies no stylesheet, so the wrapper's `hidden` class is the check.
    const google = await screen.findByRole('button', { name: 'Continue with Google' })
    expect(google.closest('.hidden')).not.toBeNull()
  })

  it('a key set only in the environment is stopped, not removed or replaced', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
      queryClient.setQueryData(['kas-bundle'], { api_key_in_use: true, api_key_source: 'launch' })
    })
    const stop = await screen.findByRole('button', { name: 'Stop using key' })
    expect(stop.querySelector('.lucide-circle-slash')).not.toBeNull()
    expect(stop.querySelector('.lucide-trash-2')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Remove key' })).toBeNull()
    // The save route refuses a new key while the environment sets one (key_from_environment).
    expect(screen.queryByRole('button', { name: 'Replace key' })).toBeNull()
    expect(screen.queryByTestId('kiro-api-key-replace')).toBeNull()
    // The confirm names the way back by the button that offers it.
    fireEvent.click(stop)
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('Agents stop using the key. Turn it on again from Use a Kiro API key.')
  })

  it.each([
    [SIGNED_OUT, {}],
    [SIGNED_IN, { first: true }],
  ])('an inactive launch key on the relay allows a priority-only save but no stop action', async (status, body) => {
    kasLoginStatus.mockResolvedValue(status)
    vi.mocked(api.kasApiKeySave).mockClear()
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
      queryClient.setQueryData(['kas-bundle'], {
        api_key_in_use: false, api_key_ignored: false, api_key_source: 'launch',
      })
    })
    expect(await screen.findByTestId('kiro-api-key-in-use')).toBeInTheDocument()
    expect(screen.getAllByTestId('kiro-api-key-in-use')).toHaveLength(1)
    expect(screen.queryByRole('button', { name: 'Stop using key' })).toBeNull()
    expect(screen.queryByTestId('kiro-api-key-remove')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Remove key' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Replace key' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Use this key' })).toBeNull()
    fireEvent.click(await screen.findByTestId('kiro-api-key-choice'))
    const form = await screen.findByTestId('kiro-api-key-form')
    expect(within(form).queryByLabelText('API key')).toBeNull()
    expect(within(form).queryByTestId('kiro-api-key-input')).toBeNull()
    const priority = within(form).queryByLabelText('Use this key instead of my sign-in')
    if (status.authenticated) expect(priority).toBeChecked()
    else expect(priority).toBeNull()
    const save = within(form).getByRole('button', { name: 'Use this key' })
    expect(save).toBeEnabled()
    fireEvent.click(save)
    await waitFor(() => expect(api.kasApiKeySave).toHaveBeenCalledExactlyOnceWith(body))
    await waitFor(() => expect(screen.queryByTestId('kiro-api-key-form')).toBeNull())
  })

  it.each([SIGNED_OUT, SIGNED_IN])('hides launch-key activation when the key cannot take priority: %j', async status => {
    kasLoginStatus.mockResolvedValue(status)
    vi.mocked(api.kasApiKeySave).mockClear()
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
      queryClient.setQueryData(['kas-bundle'], {
        api_key_in_use: false, api_key_source: 'launch', api_key_can_take_priority: false,
      })
    })
    await screen.findByTestId(status.authenticated ? 'kiro-sign-in-summary' : 'kiro-sign-in-inline')
    expect(await screen.findByTestId('kiro-api-key-in-use')).toBeInTheDocument()
    expect(screen.queryByTestId('kiro-api-key-choice')).toBeNull()
    expect(screen.queryByTestId('kiro-api-key-form')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Use this key' })).toBeNull()
    expect(api.kasApiKeySave).not.toHaveBeenCalled()
  })

  it('removes an open launch-key form when the key can no longer take priority', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    vi.mocked(api.kasApiKeySave).mockClear()
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
      queryClient.setQueryData(['kas-bundle'], {
        api_key_in_use: false, api_key_source: 'launch', api_key_can_take_priority: true,
      })
    })
    fireEvent.click(await screen.findByTestId('kiro-api-key-choice'))
    expect(await screen.findByRole('button', { name: 'Use this key' })).toBeEnabled()
    act(() => {
      queryClient.setQueryData(['kas-bundle'], {
        api_key_in_use: false, api_key_source: 'launch', api_key_can_take_priority: false,
      })
    })
    await waitFor(() => expect(screen.queryByTestId('kiro-api-key-form')).toBeNull())
    expect(screen.queryByTestId('kiro-api-key-choice')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Use this key' })).toBeNull()
    expect(api.kasApiKeySave).not.toHaveBeenCalled()
  })

  it('signed out on Kiro Agent: the form has no priority checkbox, and the save sends no first', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    vi.mocked(api.kasApiKeySave).mockClear()
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
      queryClient.setQueryData(['kas-bundle'], {
        api_key_in_use: false, api_key_ignored: false, api_key_can_take_priority: true,
      })
    })
    fireEvent.click(await screen.findByTestId('kiro-api-key-choice'))
    const form = await screen.findByTestId('kiro-api-key-form')
    const save = within(form).getByRole('button', { name: 'Save key' })
    expect(save).toBeDisabled()
    expect(within(form).queryByLabelText('Use this key instead of my sign-in')).toBeNull()
    expect(within(form).queryByTestId('kiro-api-key-first')).toBeNull()
    fireEvent.change(within(form).getByLabelText('API key'), { target: { value: '  test-key-value-0001  ' } })
    fireEvent.click(save)
    await waitFor(() => expect(api.kasApiKeySave).toHaveBeenCalledExactlyOnceWith({ key: 'test-key-value-0001' }))
    // Saved: the form closes.
    await waitFor(() => expect(screen.queryByTestId('kiro-api-key-form')).toBeNull())
  })

  it('signed in on Kiro Agent: the form offers the key first, ticked by default', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    vi.mocked(api.kasApiKeySave).mockClear()
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
      queryClient.setQueryData(['kas-login'], SIGNED_IN)
      queryClient.setQueryData(['kas-bundle'], { api_key_in_use: false, api_key_ignored: false })
    })
    expect(await screen.findByTestId('kiro-sign-in-summary')).toBeInTheDocument()
    fireEvent.click(await screen.findByTestId('kiro-api-key-choice'))
    const form = await screen.findByTestId('kiro-api-key-form')
    expect(within(form).getByLabelText('Use this key instead of my sign-in')).toBeChecked()
    // The label itself names what the key is chosen over, so no tip sits beside it.
    expect(within(form).queryByText('Chats use this key even when you are signed in.')).toBeNull()
    expect(within(form).queryByTitle('Chats use this key even when you are signed in.')).toBeNull()
    fireEvent.change(within(form).getByLabelText('API key'), { target: { value: 'test-key-value-0001' } })
    fireEvent.click(within(form).getByRole('button', { name: 'Save key' }))
    await waitFor(() => expect(api.kasApiKeySave).toHaveBeenCalledExactlyOnceWith({ key: 'test-key-value-0001', first: true }))
  })

  it('the key form links to the page where a Kiro API key is made', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
      queryClient.setQueryData(['kas-bundle'], { api_key_in_use: false })
    })
    fireEvent.click(await screen.findByTestId('kiro-api-key-choice'))
    const form = await screen.findByTestId('kiro-api-key-form')
    const link = within(form).getByRole('link', { name: 'Get a Kiro API key' })
    expect(link).toHaveAttribute('href', 'https://app.kiro.dev/settings/api-keys')
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')
  })

  it('"Use another way" leaves the form for the sign-in choices', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
      queryClient.setQueryData(['kas-bundle'], { api_key_in_use: false })
    })
    fireEvent.click(await screen.findByTestId('kiro-api-key-choice'))
    fireEvent.click(await screen.findByTestId('kas-login-back-to-options'))
    expect(screen.queryByTestId('kiro-api-key-form')).toBeNull()
    expect(await screen.findByRole('button', { name: 'Continue with Google' })).toBeVisible()
  })

  it('signed in with the key first: the key header replaces the account, and the sign-in can come first again', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
      queryClient.setQueryData(['kas-bundle'], {
        api_key_in_use: true, api_key_first: true, api_key_source: 'env_file',
      })
    })
    expect(await screen.findByRole('heading', { name: 'Running on KIRO_API_KEY' })).toBeInTheDocument()
    expect(screen.queryByTestId('kiro-sign-in-summary')).toBeNull()
    const kept = await screen.findByTestId('kiro-api-key-sign-in-kept')
    expect(kept).toHaveTextContent('Your Kiro sign-in is kept but not used.')
    fireEvent.click(within(kept).getByRole('button', { name: 'Use my sign-in instead' }))
    await waitFor(() => expect(api.kasApiKeySave).toHaveBeenCalledWith({ first: false }))
  })

  it.each([
    ['expired without renewal', { expired: true, has_refresh_token: false, usable: false }],
    ['renewal refused', { refresh_rejected: true }],
  ])('key first with a %s sign-in: renews before offering to use it', async (_label, lapse) => {
    vi.mocked(api.kasApiKeySave).mockClear()
    kasLoginStatus.mockResolvedValue({ ...SIGNED_IN, ...lapse })
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
      queryClient.setQueryData(['kas-bundle'], {
        api_key_in_use: true, api_key_first: true, api_key_source: 'env_file',
      })
    })
    const summary = await screen.findByTestId('kiro-sign-in-summary')
    expect(summary).toHaveAttribute('data-lapsed', 'true')
    expect(summary).toHaveTextContent('Chats still use your API key.')
    expect(summary).not.toHaveTextContent('resume sessions and agent work')
    expect(screen.queryByTestId('kiro-api-key-use-sign-in')).toBeNull()
    fireEvent.click(within(summary).getByRole('button', { name: 'Sign in again' }))
    const dialog = await screen.findByRole('dialog')
    expect(await within(dialog).findByRole('button', { name: 'Continue with Google' })).toBeVisible()
    expect(api.kasApiKeySave).not.toHaveBeenCalled()
    // Once renewal lands, the existing priority switch is available again.
    act(() => { queryClient.setQueryData(['kas-login'], SIGNED_IN) })
    expect(await screen.findByTestId('kiro-api-key-use-sign-in')).toBeInTheDocument()
  })

  it('signed in on Kiro Agent with no key in use: a key can still be added', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
      queryClient.setQueryData(['kas-bundle'], { api_key_in_use: false })
    })
    expect(await screen.findByTestId('kiro-sign-in-summary')).toBeInTheDocument()
    expect(await screen.findByTestId('kiro-api-key-choice')).toBeInTheDocument()
  })

  it('signed in with a saved but unused key: removal stays reachable without activating the key', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    vi.mocked(api.kasApiKeyRemove).mockClear()
    vi.mocked(api.kasApiKeySave).mockClear()
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
      queryClient.setQueryData(['kas-bundle'], {
        api_key_in_use: false, api_key_ignored: true, api_key_source: 'env_file', api_key_first: false,
      })
    })
    expect(await screen.findByTestId('kiro-sign-in-summary')).toBeInTheDocument()
    expect(await screen.findByTestId('kiro-sign-in-api-key-ignored')).toHaveTextContent('Your Kiro sign-in is used instead of KIRO_API_KEY.')
    expect(screen.getByRole('button', { name: 'Use this key' })).toBeVisible()
    fireEvent.click(await screen.findByRole('button', { name: 'Remove key' }))
    expect(screen.queryByTestId('kiro-api-key-choice')).toBeNull()
    expect(screen.queryByRole('heading', { name: 'Running on KIRO_API_KEY' })).toBeNull()
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remove key' }))
    await waitFor(() => expect(api.kasApiKeyRemove).toHaveBeenCalledTimes(1))
    expect(api.kasApiKeySave).not.toHaveBeenCalled()
  })

  it.each([
    // Signed out: the line says the whole step that makes the key the sign-in.
    ['signed out', SIGNED_OUT, 'kiro-sign-in-hero', 'KIRO_API_KEY is set, but Kiro Agent is not using it. To sign in with the key, set agent.kas_api_key_sign_in to true.'],
    // Signed in: the stored sign-in wins, and the line says only that.
    ['signed in', SIGNED_IN, 'kiro-sign-in-summary', 'Your Kiro sign-in is used instead of KIRO_API_KEY.'],
  ])('%s with a KIRO_API_KEY that Kiro Agent does not use: one line says so', async (_label, status, shown, line) => {
    kasLoginStatus.mockResolvedValue(status)
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    expect(await screen.findByTestId(shown)).toBeInTheDocument()
    // No key set: nothing about a key anywhere on the card.
    expect(screen.queryByTestId('kiro-sign-in-api-key-ignored')).toBeNull()
    act(() => {
      queryClient.setQueryData(['kirocrewConfig'], ON_KAS)
      // Set at launch: the card cannot turn it on, so the line keeps the step.
      queryClient.setQueryData(['kas-bundle'], { api_key_in_use: false, api_key_ignored: true, api_key_source: 'launch' })
    })
    const hint = await screen.findByTestId('kiro-sign-in-api-key-ignored')
    expect(hint).toHaveTextContent(line)
    expect(screen.queryByText('Running on KIRO_API_KEY')).toBeNull()
  })

  it("a Work account's code screen does not say the company's page shows the code", async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    renderWithProviders(<KiroSignInCard />)
    await openSignIn()
    fireEvent.click(await screen.findByRole('button', { name: /^Work account/ }))
    fireEvent.change(await screen.findByLabelText('Work email or Kiro start URL'), { target: { value: 'you@example.com' } })
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    await screen.findByTestId('kas-login-user-code')
    const hero = screen.getByTestId('kiro-sign-in-hero')
    expect(within(hero).getByRole('heading', { name: 'Finish in your browser' })).toBeInTheDocument()
    expect(hero).not.toHaveTextContent('shows this code')
  })

  it('signed out: picking a provider shows the device code in the card, and "Use another way" returns to the choices', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    renderWithProviders(<KiroSignInCard />)
    await openSignIn()
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('ABCD-EFGH')
    expect(kasLoginBeginDevice).toHaveBeenCalledWith('github', undefined)
    expect(within(screen.getByTestId('kiro-sign-in-inline')).getByTestId('kas-login-user-code')).toBeInTheDocument()
    expect(screen.queryByTestId('kiro-sign-in-dialog')).toBeNull()
    expect(screen.queryByRole('main')).toBeNull()
    // The page header names the step, so the shared code screen leaves out its own heading.
    const hero = screen.getByTestId('kiro-sign-in-hero')
    expect(within(hero).getByRole('heading', { name: 'Finish in your browser' })).toBeInTheDocument()
    expect(hero).toHaveTextContent('Open the page, then check it shows this code.')
    expect(screen.queryByTestId('kas-login-code-heading')).toBeNull()
    expect(screen.getAllByRole('heading', { name: 'Finish in your browser' })).toHaveLength(1)
    expect(screen.getByRole('button', { name: 'Copy link' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Copy code' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Use another way' }))
    expect(await screen.findByRole('button', { name: 'Continue with GitHub' })).toBeInTheDocument()
    expect(within(screen.getByTestId('kiro-sign-in-hero')).getByRole('heading', { name: 'Sign in to Kiro' })).toBeInTheDocument()
  })

  it('signed in: shows a token-free summary with sign-out, and sign-out calls the API with the slot', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    localStorage.setItem(
      'kc.acp.models.v1',
      JSON.stringify({ ts: 0, models: [{ name: 'auto', description: '' }] }),
    )
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    queryClient.setQueryData(['available-models', 'acp'], [{ name: 'auto' }, { name: 'account-a-model' }])
    queryClient.setQueryData(['kiro-usage'], ADA)
    queryClient.setQueryData(['relay-viewer', 'crews'], { crews: [{ endpointId: 'e1', name: 'Team Crew' }] })
    const reset = vi.spyOn(queryClient, 'resetQueries')
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const summary = await screen.findByTestId('kiro-sign-in-summary')
    expect(summary).toHaveAttribute('data-lapsed', 'false')
    expect(screen.getByTestId('kiro-sign-in-provider')).toHaveTextContent('Signed in with Google')
    // Never a credential, under any name, and no token lifetime either.
    expect(summary.textContent).not.toMatch(/token:|at-|rt-|expires/i)
    expect(screen.queryByTestId('kiro-sign-in-inline')).toBeNull()
    expect(screen.queryByTestId('kiro-sign-in-hero')).toBeNull()
    // Sign out is a plain button beside Switch account, not a red one.
    expect(screen.getByTestId('kiro-sign-in-logout').className).not.toMatch(/danger|bg-err|text-err/)

    // From here the gateway answers "signed out": set before the press so the
    // refetch the sign-out triggers cannot race the mock swap.
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    fireEvent.click(screen.getByTestId('kiro-sign-in-logout'))
    await waitFor(() => expect(kasLoginLogout).toHaveBeenCalledWith('social'))
    // The model list was the signed-out account's: both frontend caches drop with it.
    await waitFor(() => expect(reset).toHaveBeenCalledWith({ queryKey: ['available-models'] }))
    expect(queryClient.getQueryData(['available-models', 'acp'])).toBeUndefined()
    expect(localStorage.getItem('kc.acp.models.v1')).toBeNull()
    // A key it held back may sign the engine in now: the engine status is read again.
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['kas-bundle'] })
    // Its usage reading names it, so that drops too (#36156): no stale name on the next sign-in.
    expect(queryClient.getQueryData(['kiro-usage'])).toBeUndefined()
    // The Team Crews list was the signed-out account's: it is not shown as online any longer.
    expect(queryClient.getQueryData(['relay-viewer', 'crews'])).toBeUndefined()
    // The status re-read now says signed out: the summary gives way to the
    // signed-out header and the sign-in choices.
    expect(await screen.findByTestId('kiro-sign-in-inline')).toBeInTheDocument()
    expect(screen.getByTestId('kiro-sign-in-hero')).toBeInTheDocument()
  })

  it('a sign-out made elsewhere reads the engine status again', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    await screen.findByTestId('kiro-sign-in-summary')
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    // Another tab signs out: this card learns it only from the status read.
    act(() => { queryClient.setQueryData(['kas-login'], SIGNED_OUT) })
    expect(await screen.findByTestId('kiro-sign-in-hero')).toBeInTheDocument()
    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ['kas-bundle'] }))
  })

  it('signed in on KAS before the reading arrives: gray placeholders for the avatar and name, with the actions right away', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => { queryClient.setQueryData(['kirocrewConfig'], ON_KAS) })
    await screen.findByTestId('kiro-sign-in-summary')
    expect(screen.getByTestId('kiro-account-avatar-placeholder')).toBeInTheDocument()
    expect(screen.getByRole('img', { name: 'Loading account' })).toBeInTheDocument()
    expect(screen.getByTestId('kiro-sign-in-provider')).toHaveTextContent('Signed in with Google')
    expect(screen.getByRole('button', { name: 'Switch account' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Sign out' })).toBeInTheDocument()
    // The reading lands: initials and the name replace the placeholders.
    act(() => { queryClient.setQueryData(['kiro-usage'], { ...ADA, email: 'grace@example.com' }) })
    await waitFor(() => expect(screen.getByTestId('kiro-sign-in-account')).toHaveTextContent('grace@example.com'))
    expect(screen.queryByTestId('kiro-account-avatar-placeholder')).toBeNull()
    expect(screen.queryByRole('img', { name: 'Loading account' })).toBeNull()
    localStorage.removeItem('kirocrew:account-email-hidden')
  })

  it('signed in on KAS, a cold-cache reading then a failed poll: the name placeholder settles to the provider title', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    const usage = vi.spyOn(api, 'sessionsUsage')
      .mockResolvedValueOnce({ usage: {} } as Awaited<ReturnType<typeof api.sessionsUsage>>)
      .mockRejectedValueOnce(new Error('usage_read_failed'))
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => { queryClient.setQueryData(['kirocrewConfig'], ON_KAS) })
    // The top bar's poll, as it fetches: same key and the same parse.
    const poll = () => queryClient
      .fetchQuery({ queryKey: ['kiro-usage'], queryFn: () => api.sessionsUsage().then(parseKiroUsagePayload), retry: false, staleTime: 0 })
      .catch(() => {})
    await act(async () => { await poll() })
    expect(queryClient.getQueryData(['kiro-usage'])).toBeNull()
    expect(await screen.findByTestId('kiro-account-name-placeholder')).toBeInTheDocument()
    await act(async () => { await poll() })
    await waitFor(() => expect(screen.queryByTestId('kiro-account-name-placeholder')).toBeNull())
    expect(screen.getByTestId('kiro-sign-in-state')).toHaveTextContent('Signed in with Google')
    expect(screen.queryByTestId('kiro-account-avatar-placeholder')).toBeNull()
    // The next poll is in flight: the failure still stands, so no placeholder.
    act(() => {
      void queryClient
        .fetchQuery({ queryKey: ['kiro-usage'], queryFn: () => new Promise<never>(() => {}), retry: false, staleTime: 0 })
        .catch(() => {})
    })
    await waitFor(() => expect(queryClient.getQueryState(['kiro-usage'])?.fetchStatus).toBe('fetching'))
    expect(screen.queryByTestId('kiro-account-name-placeholder')).toBeNull()
    expect(screen.getByTestId('kiro-sign-in-state')).toHaveTextContent('Signed in with Google')
    usage.mockRestore()
  })

  // Every lapsed cause says the same two lines and no reason line: signing in
  // again is the one fix whichever way the sign-in lapsed.
  it.each([
    ['issuer refused the refresh', { expired: true, refresh_rejected: true }],
    ['refused, access token still live', { refresh_rejected: true }],
    ['expired, nothing to renew it', { expired: true, has_refresh_token: false, usable: false }],
  ])('lapsed (%s): says only "Sign-in expired." and how to resume, with sign in again', async (_label, lapse) => {
    kasLoginStatus.mockResolvedValue({ ...SIGNED_IN, ...lapse })
    renderWithProviders(<KiroSignInCard />)
    const summary = await screen.findByTestId('kiro-sign-in-summary')
    expect(summary).toHaveAttribute('data-lapsed', 'true')
    expect(screen.getByTestId('kiro-sign-in-state')).toHaveTextContent(/^Sign-in expired\.$/)
    // The body waits for the (stubbed, KAS) config read.
    await waitFor(() => expect(summary).toHaveTextContent('Sign in again to resume sessions and agent work.'))
    expect(screen.getByRole('button', { name: 'Sign in again' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Sign out' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Switch account' })).toBeNull()
  })

  it.each([
    ['nothing runs on KAS: only the account features stop', { agent: { acp_backend: 'kiro' } }, 'Sign in again to use features that need your Kiro account.'],
    ['agents run on KAS: sessions and agent work stop', ON_KAS, 'Sign in again to resume sessions and agent work.'],
  ])('lapsed, %s', async (_label, cfg, body) => {
    kasLoginStatus.mockResolvedValue({ ...SIGNED_IN, expired: true, has_refresh_token: false, usable: false })
    kirocrewConfig.mockResolvedValue(cfg as Awaited<ReturnType<typeof api.kirocrewConfig>>)
    renderWithProviders(<KiroSignInCard />)
    const summary = await screen.findByTestId('kiro-sign-in-summary')
    expect(screen.getByTestId('kiro-sign-in-state')).toHaveTextContent(/^Sign-in expired\.$/)
    await waitFor(() => expect(summary).toHaveTextContent(body))
  })

  it('lapsed, config read failed: says so instead of guessing what stopped', async () => {
    kasLoginStatus.mockResolvedValue({ ...SIGNED_IN, expired: true, has_refresh_token: false, usable: false })
    kirocrewConfig.mockRejectedValue(new Error('config_read_failed'))
    renderWithProviders(<KiroSignInCard />)
    const summary = await screen.findByTestId('kiro-sign-in-summary')
    expect(screen.getByTestId('kiro-sign-in-state')).toHaveTextContent(/^Sign-in expired\.$/)
    expect(await screen.findByTestId('kiro-sign-in-config-error', {}, { timeout: 10_000 })).toHaveTextContent('Could not read the dashboard settings')
    expect(summary).not.toHaveTextContent(/resume sessions|features that need/)
    expect(screen.getByRole('button', { name: 'Sign in again' })).toBeInTheDocument()
  })

  it('lapsed, config read failed: the notice stays while a refetch is in flight', async () => {
    kasLoginStatus.mockResolvedValue({ ...SIGNED_IN, expired: true, has_refresh_token: false, usable: false })
    kirocrewConfig.mockRejectedValue(new Error('config_read_failed'))
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    expect(await screen.findByTestId('kiro-sign-in-config-error', {}, { timeout: 10_000 })).toBeInTheDocument()
    // A retry of a data-less errored read clears its error while in flight.
    kirocrewConfig.mockReturnValue(new Promise<never>(() => {}))
    act(() => { void queryClient.refetchQueries({ queryKey: ['kirocrewConfig'] }) })
    await waitFor(() => expect(queryClient.getQueryState(['kirocrewConfig'])?.fetchStatus).toBe('fetching'))
    expect(screen.getByTestId('kiro-sign-in-config-error')).toBeInTheDocument()
  })

  it('signed in, config read failed with nothing cached: no name placeholder', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    kirocrewConfig.mockRejectedValue(new Error('config_read_failed'))
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    await screen.findByTestId('kiro-sign-in-summary')
    await waitFor(() => expect(queryClient.getQueryState(['kirocrewConfig'])?.status).toBe('error'), { timeout: 10_000 })
    await waitFor(() => expect(screen.queryByTestId('kiro-account-name-placeholder')).toBeNull())
    expect(screen.getByTestId('kiro-sign-in-state')).toHaveTextContent('Signed in with Google')
  })

  it('a live sign-in whose access token lapsed but renews on next use reads as signed in', async () => {
    kasLoginStatus.mockResolvedValue({ ...SIGNED_IN, expired: true })
    renderWithProviders(<KiroSignInCard />)
    expect(await screen.findByTestId('kiro-sign-in-summary')).toHaveAttribute('data-lapsed', 'false')
    expect(screen.queryByRole('button', { name: 'Sign in again' })).toBeNull()
  })

  it.each([
    ['says it cannot renew itself when it has no refresh token', false],
    ['adds no expiry note when it can renew itself', true],
  ])('a live sign-in %s', async (_label, hasRefresh) => {
    kasLoginStatus.mockResolvedValue({ ...SIGNED_IN, has_refresh_token: hasRefresh })
    renderWithProviders(<KiroSignInCard />)
    const summary = await screen.findByTestId('kiro-sign-in-summary')
    const note = within(summary).queryByTestId('kiro-sign-in-no-refresh')
    const expiry = within(summary).queryByTestId('kiro-sign-in-expiry')
    if (hasRefresh) {
      expect(note).toBeNull()
      expect(expiry).toBeNull()
    } else {
      expect(note).toHaveTextContent('This sign-in cannot renew itself')
      expect(expiry).toHaveTextContent('Access token expires')
    }
  })

  it('a company sign-in names the AWS account and Region its Kiro profile is set up in', async () => {
    // A placeholder account number, kept apart from the words "AWS account" so the
    // internal-content scan does not read the expected sentence as a real account.
    const account = '123456789012'
    kasLoginStatus.mockResolvedValue({
      ...SIGNED_IN,
      provider: 'Enterprise',
      identity: 'identity_center',
      profile: { region: 'eu-central-1', account },
    })
    renderWithProviders(<KiroSignInCard />)
    const summary = await screen.findByTestId('kiro-sign-in-summary')
    expect(within(summary).getByTestId('kiro-sign-in-profile')).toHaveTextContent(
      `Kiro is set up in AWS account ${account}, Region eu-central-1.`,
    )
  })

  it.each([
    ['null', null],
    ['absent (an older gateway)', undefined],
  ])('a sign-in whose profile is %s names no AWS account', async (_label, profile) => {
    kasLoginStatus.mockResolvedValue({ ...SIGNED_IN, profile })
    renderWithProviders(<KiroSignInCard />)
    const summary = await screen.findByTestId('kiro-sign-in-summary')
    expect(within(summary).queryByTestId('kiro-sign-in-profile')).toBeNull()
  })

  it('sign in again opens the dialog over the stored identity, and closing it backs out', async () => {
    kasLoginStatus.mockResolvedValue({ ...SIGNED_IN, refresh_rejected: true })
    renderWithProviders(<KiroSignInCard />)
    fireEvent.click(await screen.findByRole('button', { name: 'Sign in again' }))
    expect(await screen.findByRole('button', { name: 'Continue with Google' })).toBeInTheDocument()
    // The stored credential is untouched while the chooser is up: no logout call.
    expect(kasLoginLogout).not.toHaveBeenCalled()
    fireEvent.keyDown(screen.getByTestId('kiro-sign-in-dialog'), { key: 'Escape' })
    await waitFor(() => expect(screen.queryByTestId('kiro-sign-in-dialog')).toBeNull())
    expect(screen.getByTestId('kiro-sign-in-summary')).toBeInTheDocument()
    expect(kasLoginLogout).not.toHaveBeenCalled()
  })

  it('switching account names the slot being replaced, so the gateway can retire it once the new sign-in lands', async () => {
    kasLoginStatus.mockResolvedValue({ ...SIGNED_IN, identity: 'identity_center', provider: 'Enterprise' })
    renderWithProviders(<KiroSignInCard />)
    fireEvent.click(await screen.findByRole('button', { name: 'Switch account' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    await waitFor(() =>
      expect(kasLoginBeginDevice).toHaveBeenCalledWith('github', { replaces: 'identity_center' }),
    )
    // Nothing is removed from the client side: the gateway does it after persist.
    expect(kasLoginLogout).not.toHaveBeenCalled()
  })

  it('leaving the card with a sign-in pending cancels it, so no unwatched login lands later', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    vi.mocked(api.kasLoginCancel).mockClear()
    const { unmount } = renderWithProviders(<KiroSignInCard />)
    await openSignIn()
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    await screen.findByTestId('kas-login-user-code')
    unmount()
    await waitFor(() => expect(api.kasLoginCancel).toHaveBeenCalledWith('login-1'))
  })

  it('a switch whose previous slot could not be removed is reported, not swallowed', async () => {
    kasLoginStatus.mockResolvedValue({ ...SIGNED_IN, identity: 'identity_center', provider: 'Enterprise' })
    vi.mocked(api.kasLoginPoll).mockResolvedValue({
      status: 'authorized',
      code: 'previous_identity_not_removed',
    })
    renderWithProviders(<KiroSignInCard />)
    fireEvent.click(await screen.findByRole('button', { name: 'Switch account' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    // The poll answers authorized-with-code; the flow returns to the signed-in
    // view (the store still resolves the old account) with the failure on top.
    const warning = await screen.findByTestId('kas-login-replace-warning')
    expect(warning).toHaveTextContent('previous sign-in could not be removed')
    expect(await screen.findByTestId('kiro-sign-in-summary')).toBeInTheDocument()
    vi.mocked(api.kasLoginPoll).mockResolvedValue({ status: 'pending' })
  })

  it('an authorized sign-in drops the model list the previous account was served', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    vi.mocked(api.kasLoginPoll).mockResolvedValue({ status: 'authorized' })
    localStorage.setItem(
      'kc.acp.models.v1',
      JSON.stringify({ ts: 0, models: [{ name: 'auto', description: '' }] }),
    )
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    queryClient.setQueryData(['available-models', 'acp'], [{ name: 'auto' }, { name: 'account-a-model' }])
    queryClient.setQueryData(['kiro-usage'], ADA)
    const reset = vi.spyOn(queryClient, 'resetQueries')
    await openSignIn()
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    await waitFor(() => expect(reset).toHaveBeenCalledWith({ queryKey: ['available-models'] }))
    expect(queryClient.getQueryData(['available-models', 'acp'])).toBeUndefined()
    expect(localStorage.getItem('kc.acp.models.v1')).toBeNull()
    // The previous account's usage reading names it: dropped, not shown until the next poll (#36156).
    await waitFor(() => expect(queryClient.getQueryData(['kiro-usage'])).toBeNull())
    vi.mocked(api.kasLoginPoll).mockResolvedValue({ status: 'pending' })
  })

  it('an authorized sign-in puts a fresh reading in the top bar and re-reads the Team Crews list at once', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    vi.mocked(api.kasLoginPoll).mockResolvedValue({ status: 'authorized' })
    vi.mocked(api.sessionsUsageRefresh).mockClear()
    // The gateway's own refresh answers with the new account's plan; its cached
    // GET would still have said "sign in" until the bar's next 30 s poll.
    vi.mocked(api.sessionsUsageRefresh).mockResolvedValueOnce({
      usage: { available: true, credits_used: 3, credits_plan: 50, email: 'grace@example.com' },
    } as Awaited<ReturnType<typeof api.sessionsUsageRefresh>>)
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    queryClient.setQueryData(['kiro-usage'], 'signin-required')
    const reset = vi.spyOn(queryClient, 'resetQueries')
    await openSignIn()
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    await waitFor(() => expect(api.sessionsUsageRefresh).toHaveBeenCalledTimes(1))
    await waitFor(() =>
      expect(queryClient.getQueryData(['kiro-usage'])).toMatchObject({ used: 3, limit: 50, email: 'grace@example.com' }),
    )
    expect(reset).toHaveBeenCalledWith({ queryKey: RELAY_VIEWER_CREWS_KEY })
    vi.mocked(api.kasLoginPoll).mockResolvedValue({ status: 'pending' })
  })

  it('a top-bar usage poll still in flight when the sign-in lands cannot put the previous reading back', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    vi.mocked(api.kasLoginPoll).mockResolvedValue({ status: 'authorized' })
    vi.mocked(api.sessionsUsageRefresh).mockClear()
    vi.mocked(api.sessionsUsageRefresh).mockResolvedValueOnce({
      usage: { available: true, credits_used: 3, credits_plan: 50, email: 'grace@example.com' },
    } as Awaited<ReturnType<typeof api.sessionsUsageRefresh>>)
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    // The bar's GET left before the sign-in and answers for the previous account
    // only after the refresh has published the new one.
    let answerStalePoll: (state: typeof ADA) => void = () => {}
    void queryClient
      .fetchQuery({ queryKey: ['kiro-usage'], queryFn: () => new Promise<typeof ADA>(r => { answerStalePoll = r }) })
      .catch(() => {})
    await openSignIn()
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    await waitFor(() =>
      expect(queryClient.getQueryData(['kiro-usage'])).toMatchObject({ email: 'grace@example.com' }),
    )
    await act(async () => { answerStalePoll(ADA) })
    expect(queryClient.getQueryData(['kiro-usage'])).toMatchObject({ used: 3, limit: 50, email: 'grace@example.com' })
    vi.mocked(api.kasLoginPoll).mockResolvedValue({ status: 'pending' })
  })

  it('a status refetch in flight under a cancel cannot overwrite the fresh signed-in answer', async () => {
    // The poll never answers 'authorized': only the cancel's own read sees the sign-in.
    vi.mocked(api.kasLoginPoll).mockResolvedValue({ status: 'pending' })
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    await openSignIn()
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    const cancel = await screen.findByRole('button', { name: 'Use another way' })
    // A status refetch that left before the token landed, still unanswered.
    let answerStaleStatus: (s: KasLoginStatus) => void = () => {}
    void queryClient
      .fetchQuery({ queryKey: KAS_LOGIN_STATUS_KEY, queryFn: () => new Promise<KasLoginStatus>(r => { answerStaleStatus = r }) })
      .catch(() => {})
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    fireEvent.click(cancel)
    expect(await screen.findByTestId('kiro-sign-in-summary')).toBeInTheDocument()
    await act(async () => { answerStaleStatus(SIGNED_OUT) })
    expect(queryClient.getQueryData(KAS_LOGIN_STATUS_KEY)).toMatchObject({ authenticated: true })
    expect(screen.getByTestId('kiro-sign-in-summary')).toBeInTheDocument()
  })

  it('a cancel that finds the sign-in already landed drops the previous account\'s model list too', async () => {
    // The poll never answers 'authorized' here: the user backs out while the
    // credential is being stored, and only the cancel's fresh status read sees
    // it. The model caches must still drop, the same as on the poll path.
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    localStorage.setItem(
      'kc.acp.models.v1',
      JSON.stringify({ ts: 0, models: [{ name: 'auto', description: '' }] }),
    )
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    queryClient.setQueryData(['available-models', 'acp'], [{ name: 'auto' }, { name: 'account-a-model' }])
    const reset = vi.spyOn(queryClient, 'resetQueries')
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    await openSignIn()
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    const cancel = await screen.findByRole('button', { name: 'Use another way' })
    expect(reset).not.toHaveBeenCalledWith({ queryKey: ['available-models'] })
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    fireEvent.click(cancel)
    await waitFor(() => expect(api.kasLoginCancel).toHaveBeenCalled())
    await waitFor(() => expect(reset).toHaveBeenCalledWith({ queryKey: ['available-models'] }))
    // Beside a Bot nothing polls the engine status: the key header reads it again.
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['kas-bundle'] })
    expect(queryClient.getQueryData(['available-models', 'acp'])).toBeUndefined()
    expect(localStorage.getItem('kc.acp.models.v1')).toBeNull()
    expect(await screen.findByTestId('kiro-sign-in-summary')).toBeInTheDocument()
  })

  it('a status read that sees the sign-in before the poll does keeps the flow, so the landed sign-in still drops the old model list', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    vi.mocked(api.kasLoginPoll).mockResolvedValue({ status: 'pending' })
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    queryClient.setQueryData(['available-models', 'acp'], [{ name: 'auto' }, { name: 'account-a-model' }])
    const reset = vi.spyOn(queryClient, 'resetQueries')
    await openSignIn()
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    await screen.findByTestId('kas-login-user-code')
    // The card's own status poll lands before the flow's poll says authorized.
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    await act(async () => { await queryClient.refetchQueries({ queryKey: KAS_LOGIN_STATUS_KEY }) })
    expect(await screen.findByTestId('kiro-sign-in-summary')).toBeInTheDocument()
    // The flow is still mounted: it settles the dropped login and finds it landed.
    await waitFor(() => expect(reset).toHaveBeenCalledWith({ queryKey: ['available-models'] }))
    expect(queryClient.getQueryData(['available-models', 'acp'])).toBeUndefined()
  })

  it('the embedded chrome hands failures to the agent where the gate cannot', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    kasLoginBeginDevice.mockRejectedValueOnce(new Error('auth service unreachable'))
    renderWithProviders(<KiroSignInCard />)
    await openSignIn()
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    const notice = await screen.findByTestId('kas-login-begin-error')
    expect(notice).toHaveTextContent('auth service unreachable')
    // ErrorNotice renders its hand-off control only when askAgent is on.
    expect(
      notice.querySelector('button[title="Open a chat with this error\'s full context attached"]'),
    ).not.toBeNull()
  })
})

// The desktop shell's relay Crew windows ran as the signed-in account: Sign out
// and a landed Switch account close them through the bridge, at once.
describe('KiroSignInCard closes relay Crew windows', () => {
  const closeAll = vi.fn().mockResolvedValue(undefined)
  const setBridge = (bridge: unknown) => {
    ;(window as { relayCrewAPI?: unknown }).relayCrewAPI = bridge
  }

  beforeEach(() => {
    kasLoginStatus.mockReset()
    kirocrewConfig.mockReset()
    kirocrewConfig.mockResolvedValue(ON_KAS as Awaited<ReturnType<typeof api.kirocrewConfig>>)
    kasLoginLogout.mockClear()
    kasLoginBeginDevice.mockClear()
    closeAll.mockClear()
    vi.mocked(api.kasLoginCancel).mockClear()
    setBridge({ open: vi.fn(), closeAll })
  })
  afterEach(() => {
    delete (window as { relayCrewAPI?: unknown }).relayCrewAPI
    vi.mocked(api.kasLoginPoll).mockResolvedValue({ status: 'pending' })
  })

  it('a Sign out that lands closes them once', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    renderWithProviders(<KiroSignInCard />)
    await screen.findByTestId('kiro-sign-in-summary')
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    fireEvent.click(screen.getByTestId('kiro-sign-in-logout'))
    await waitFor(() => expect(closeAll).toHaveBeenCalledTimes(1))
    expect(closeAll).toHaveBeenCalledWith()
  })

  it('a Sign out that fails closes nothing', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    kasLoginLogout.mockRejectedValueOnce(new Error('Could not remove the stored sign-in.'))
    renderWithProviders(<KiroSignInCard />)
    await screen.findByTestId('kiro-sign-in-summary')
    fireEvent.click(screen.getByTestId('kiro-sign-in-logout'))
    expect(await screen.findByTestId('kiro-sign-in-logout-error')).toHaveTextContent('Could not remove')
    expect(closeAll).not.toHaveBeenCalled()
  })

  it('without the bridge, or with one that rejects, a Sign out still lands', async () => {
    for (const bridge of [undefined, { open: vi.fn(), closeAll: vi.fn().mockRejectedValue(new Error('gone')) }]) {
      setBridge(bridge)
      kasLoginStatus.mockResolvedValue(SIGNED_IN)
      const { unmount } = renderWithProviders(<KiroSignInCard />)
      await screen.findByTestId('kiro-sign-in-summary')
      kasLoginStatus.mockResolvedValue(SIGNED_OUT)
      fireEvent.click(screen.getByTestId('kiro-sign-in-logout'))
      expect(await screen.findByTestId('kiro-sign-in-inline')).toBeInTheDocument()
      unmount()
    }
  })

  it('a Switch account that lands closes them once', async () => {
    kasLoginStatus.mockResolvedValue({ ...SIGNED_IN, identity: 'identity_center', provider: 'Enterprise' })
    vi.mocked(api.kasLoginPoll).mockResolvedValue({ status: 'authorized' })
    renderWithProviders(<KiroSignInCard />)
    fireEvent.click(await screen.findByRole('button', { name: 'Switch account' }))
    expect(closeAll).not.toHaveBeenCalled()
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    await waitFor(() => expect(closeAll).toHaveBeenCalledTimes(1))
  })

  // A Switch account cancelled after its credential landed: settleCancel sees the
  // changed identity, and the detached poll never reports 'authorized'.
  const SWITCH_FROM: KasLoginStatus = { ...SIGNED_IN, identity: 'identity_center', provider: 'Enterprise' }
  const cancelSwitch = async (after: KasLoginStatus) => {
    kasLoginStatus.mockResolvedValue(SWITCH_FROM)
    renderWithProviders(<KiroSignInCard />)
    fireEvent.click(await screen.findByRole('button', { name: 'Switch account' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    const cancel = await screen.findByRole('button', { name: 'Use a different sign-in' })
    // The read before the cancel still sees the old account; the read after it sees `after`.
    kasLoginStatus.mockResolvedValueOnce(SWITCH_FROM).mockResolvedValue(after)
    const reads = kasLoginStatus.mock.calls.length
    fireEvent.click(cancel)
    await waitFor(() => expect(api.kasLoginCancel).toHaveBeenCalled())
    // Both of settleCancel's reads (before and after the cancel) have answered.
    await waitFor(() => expect(kasLoginStatus.mock.calls.length).toBeGreaterThanOrEqual(reads + 2))
    await act(async () => { await Promise.resolve() })
  }

  it('a Switch account that lands under a cancel closes them once', async () => {
    await cancelSwitch({ ...SIGNED_IN, identity: 'social', provider: 'GitHub', expires_at: '2099-02-01T00:00:00Z' })
    await waitFor(() => expect(closeAll).toHaveBeenCalledTimes(1))
  })

  it('a Switch account cancelled before anything landed closes nothing', async () => {
    // Same identity and expiry after the cancel: the old account is still the one stored.
    await cancelSwitch(SWITCH_FROM)
    expect(closeAll).not.toHaveBeenCalled()
  })

  it('a first sign-in that lands under a cancel closes nothing', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    renderWithProviders(<KiroSignInCard />)
    await openSignIn()
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    const cancel = await screen.findByRole('button', { name: 'Use another way' })
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    const reads = kasLoginStatus.mock.calls.length
    fireEvent.click(cancel)
    await waitFor(() => expect(api.kasLoginCancel).toHaveBeenCalled())
    // The cancel's one fresh read found the new sign-in, so settleCancel ran its landed branch.
    await waitFor(() => expect(kasLoginStatus.mock.calls.length).toBeGreaterThanOrEqual(reads + 1))
    expect(await screen.findByTestId('kiro-sign-in-summary')).toBeInTheDocument()
    expect(closeAll).not.toHaveBeenCalled()
  })

  it('a first sign-in closes nothing', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    vi.mocked(api.kasLoginPoll).mockResolvedValue({ status: 'authorized' })
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    const reset = vi.spyOn(queryClient, 'resetQueries')
    await openSignIn()
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    // The authorized effect ran (it drops the model list), and closed nothing.
    await waitFor(() => expect(reset).toHaveBeenCalledWith({ queryKey: ['available-models'] }))
    expect(closeAll).not.toHaveBeenCalled()
  })
})
