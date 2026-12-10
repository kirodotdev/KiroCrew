import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { onTestFinished } from 'vitest'
import { KiroSignInCard } from '../pages/developer/KiroSignInCard'
import { sourcesNotice } from '../pages/developer/KiroSignInSources'
import { api, type KasLoginSources, type KasLoginStatus } from '../api/client'
import { KIRO_ACCOUNT_EMAIL_HIDDEN_KEY } from '../components/KiroAccountModal'

vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      kasLoginStatus: vi.fn(),
      kasLoginSources: vi.fn(),
      kasBundleStatus: vi.fn(),
      kasLoginLogout: vi.fn().mockResolvedValue({ ok: true }),
      kasLoginBeginDevice: vi.fn(),
      kasLoginPoll: vi.fn().mockResolvedValue({ status: 'pending' }),
      kasLoginBeginLoopback: vi.fn(),
      kasLoginCancel: vi.fn().mockResolvedValue({ ok: true }),
      // A landed sign-in asks for a fresh credit reading; refused, so no network.
      sessionsUsageRefresh: vi.fn().mockRejectedValue(new Error('no refresh in this test')),
    },
  }
})

const kasLoginStatus = vi.mocked(api.kasLoginStatus)
const kasLoginSources = vi.mocked(api.kasLoginSources)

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
  provider: 'BuilderId',
  identity: 'builder_id',
  transport: 'device',
  expires_at: '2099-01-01T00:00:00Z',
  expired: false,
  has_refresh_token: true,
  refresh_rejected: false,
  usable: true,
}

const NONE: KasLoginSources = {
  active: 'none',
  kiro_crew: { stored: false },
  kiro_cli: { stored: false },
  name_pending: false,
  name_unreadable: false,
}

// Nothing stored here, and Kiro Agent sessions run on the kiro-cli sign-in.
const ONLY_KIRO_CLI: KasLoginSources = {
  ...NONE,
  active: 'kiro_cli',
  kiro_cli: {
    stored: true,
    account_type: 'IamIdentityCenter',
    portal_host: 'example.awsapps.com',
    email: 'person@example.com',
  },
  relay_runs_on_kiro_cli: true,
}

// The reporter's setup: Kiro Crew signed in with Company SSO, the main harness
// Kiro Agent, and kiro-cli on the same computer signed in to a different account.
const COMPANY_SSO: KasLoginStatus = { ...SIGNED_IN, provider: 'Enterprise', identity: 'identity_center' }
const CREW_ON_COMPANY_SSO: KasLoginSources = {
  active: 'kiro_crew',
  kiro_crew: { stored: true },
  kiro_cli: { stored: true, account_type: 'SocialGoogle', email: 'cli-person@example.org' },
  name_pending: false,
  name_unreadable: false,
  relay_runs_on_kiro_cli: true,
}

// The card says nothing about Kiro CLI: no notice, no name error, no word of it.
async function expectNoWordOfKiroCli() {
  await waitFor(() => expect(kasLoginSources).toHaveBeenCalled())
  await act(async () => { await kasLoginSources.mock.results.at(-1)?.value })
  const card = screen.getByTestId('kiro-sign-in-card')
  expect(screen.queryByTestId('kiro-sign-in-sources')).toBeNull()
  expect(screen.queryByTestId('kiro-sign-in-account-name-error')).toBeNull()
  expect(card).not.toHaveTextContent('Kiro CLI')
  expect(card).not.toHaveTextContent(/cli-person@example\.org|person@example\.com/)
}

describe('KiroSignInCard on Kiro Agent: a sign-in stored in Kiro Crew is the only one named', () => {
  beforeEach(() => {
    kasLoginStatus.mockReset()
    kasLoginSources.mockReset()
    vi.mocked(api.kasBundleStatus).mockReset().mockResolvedValue({ sign_in_moves_to_engine: true } as never)
    vi.mocked(api.kasLoginBeginDevice).mockReset().mockResolvedValue({
      login_id: 'switch-account',
      user_code: 'ABCD-EFGH',
      verification_uri_complete: 'https://example.invalid/device',
      expires_at: '2099-01-01T00:00:00Z',
    })
    vi.mocked(api.kasLoginPoll).mockReset().mockResolvedValue({ status: 'pending' })
    vi.mocked(api.kasLoginCancel).mockReset().mockResolvedValue({ ok: true })
    // E-mails shown, as in the report: hiding them must not be what keeps them out.
    localStorage.setItem(KIRO_ACCOUNT_EMAIL_HIDDEN_KEY, '0')
  })

  it('Kiro Crew on Company SSO, Kiro Agent harness, Kiro CLI on a different account: shows only its own sign-in', async () => {
    kasLoginStatus.mockResolvedValue(COMPANY_SSO)
    // With the fields a gateway that still compares the two accounts sends.
    kasLoginSources.mockResolvedValue({
      ...CREW_ON_COMPANY_SSO,
      kiro_cli: { ...CREW_ON_COMPANY_SSO.kiro_cli, usable: true },
      same_account: false,
      can_use_kiro_cli: true,
    } as KasLoginSources)
    renderWithProviders(<KiroSignInCard />)
    const summary = await screen.findByTestId('kiro-sign-in-summary')
    expect(within(summary).getByRole('button', { name: 'Switch account' })).toBeInTheDocument()
    expect(within(summary).getByTestId('kiro-sign-in-logout')).toBeInTheDocument()
    await expectNoWordOfKiroCli()
    expect(screen.queryByText('Two different accounts are signed in')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Use the Kiro CLI account' })).toBeNull()
  })

  it.each([
    ['the same account on both sides', { same_account: true }],
    ['two accounts that cannot be told apart', { same_account: null, can_use_kiro_cli: true }],
    ['a Kiro CLI account name that could not be read', { kiro_cli: { stored: true }, name_unreadable: true }],
    ['a Kiro CLI account name still being read', { kiro_cli: { stored: true }, name_pending: true }],
    ['Kiro CLI signed out', { kiro_cli: { stored: false } }],
  ])('a sign-in stored here in use beside %s: says nothing about Kiro CLI', async (_label, answer) => {
    kasLoginStatus.mockResolvedValue(COMPANY_SSO)
    kasLoginSources.mockResolvedValue({ ...CREW_ON_COMPANY_SSO, ...answer } as KasLoginSources)
    renderWithProviders(<KiroSignInCard />)
    await screen.findByTestId('kiro-sign-in-summary')
    await expectNoWordOfKiroCli()
  })

  it('says nothing extra when kiro-cli is not signed in', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    kasLoginSources.mockResolvedValue(NONE)
    renderWithProviders(<KiroSignInCard />)
    await screen.findByTestId('kiro-sign-in-inline')
    await expectNoWordOfKiroCli()
  })

  it.each([
    ['signed in here', SIGNED_IN, { ...CREW_ON_COMPANY_SSO, kiro_cli: { stored: null } }],
    ['nothing stored here', SIGNED_OUT, { ...NONE, active: 'unknown', kiro_cli: { stored: null } }],
  ] as const)(
    'a failed read of the Kiro CLI sign-in (%s) is an error, never "signed out"',
    async (_label, status, sources) => {
      kasLoginStatus.mockResolvedValue(status)
      kasLoginSources.mockResolvedValue(sources as KasLoginSources)
      renderWithProviders(<KiroSignInCard />)
      const error = await screen.findByTestId('kiro-sign-in-kiro-cli-unreadable')
      expect(error).toHaveAttribute('role', 'alert')
      expect(error).toHaveTextContent('Could not check the Kiro CLI sign-in')
      // The card's own sign-in status and controls stay as they were.
      if (status.authenticated) expect(screen.getByTestId('kiro-sign-in-summary')).toBeInTheDocument()
      else expect(screen.getByTestId('kiro-sign-in-inline')).toBeInTheDocument()
      expect(screen.queryByTestId('kiro-sign-in-sources')).toBeNull()
      expect(screen.getByTestId('kiro-sign-in-card')).not.toHaveTextContent(/signed out/i)
    },
  )

  it('a readable Kiro CLI store shows no "could not check" error', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    kasLoginSources.mockResolvedValue({ ...CREW_ON_COMPANY_SSO, kiro_cli: { stored: false } })
    renderWithProviders(<KiroSignInCard />)
    await screen.findByTestId('kiro-sign-in-summary')
    await waitFor(() => expect(kasLoginSources).toHaveBeenCalled())
    expect(screen.queryByTestId('kiro-sign-in-kiro-cli-unreadable')).toBeNull()
  })

  // The route answers a corrupt Crew vault with 200, `kiro_crew.stored: null` and `active: 'unknown'`.
  it.each([
    ['signed in', SIGNED_IN],
    ['not signed in', SIGNED_OUT],
  ] as const)(
    'a failed read of the sign-in stored in Kiro Crew (%s) is an error naming that store, never "signed out"',
    async (_label, status) => {
      kasLoginStatus.mockResolvedValue(status)
      kasLoginSources.mockResolvedValue({ ...ONLY_KIRO_CLI, active: 'unknown', kiro_crew: { stored: null } })
      renderWithProviders(<KiroSignInCard />)
      const error = await screen.findByTestId('kiro-sign-in-kiro-crew-unreadable')
      expect(error).toHaveAttribute('role', 'alert')
      expect(error).toHaveTextContent('Could not check the sign-in stored in Kiro Crew')
      // The way forward: a new sign-in replaces a store no key opens.
      expect(error).toHaveTextContent('Sign in again to replace it.')
      // No hand-off beside the embedded sign-in form.
      expect(within(error).queryByText('Ask the agent')).toBeNull()
      // The Kiro CLI store was read: no error for it.
      expect(screen.queryByTestId('kiro-sign-in-kiro-cli-unreadable')).toBeNull()
      if (status.authenticated) expect(screen.getByTestId('kiro-sign-in-summary')).toBeInTheDocument()
      else expect(screen.getByTestId('kiro-sign-in-inline')).toBeInTheDocument()
      expect(screen.getByTestId('kiro-sign-in-card')).not.toHaveTextContent(/signed out/i)
    },
  )

  it('both stores unreadable: one error for each, each naming its store', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    kasLoginSources.mockResolvedValue({
      ...NONE,
      active: 'unknown',
      kiro_crew: { stored: null },
      kiro_cli: { stored: null },
    })
    renderWithProviders(<KiroSignInCard />)
    expect(await screen.findByTestId('kiro-sign-in-kiro-crew-unreadable')).toHaveTextContent(
      'Could not check the sign-in stored in Kiro Crew',
    )
    expect(screen.getByTestId('kiro-sign-in-kiro-cli-unreadable')).toHaveTextContent('Could not check the Kiro CLI sign-in')
  })

  it('both stores readable: no "could not check" error for either', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    kasLoginSources.mockResolvedValue(CREW_ON_COMPANY_SSO)
    renderWithProviders(<KiroSignInCard />)
    await screen.findByTestId('kiro-sign-in-summary')
    await waitFor(() => expect(kasLoginSources).toHaveBeenCalled())
    expect(screen.queryByTestId('kiro-sign-in-kiro-crew-unreadable')).toBeNull()
    expect(screen.queryByTestId('kiro-sign-in-kiro-cli-unreadable')).toBeNull()
  })

  it('switch account refetches sources even when authenticated and the status fields stay the same', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    kasLoginSources.mockResolvedValue(CREW_ON_COMPANY_SSO)
    const { queryClient } = renderWithProviders(<KiroSignInCard />, { queryDefaults: { staleTime: Infinity } })
    await screen.findByTestId('kiro-sign-in-summary')
    await waitFor(() => expect(queryClient.getQueryState(['kas-login-sources'])?.status).toBe('success'))
    vi.mocked(api.kasLoginPoll).mockResolvedValue({ status: 'authorized' })
    fireEvent.click(screen.getByRole('button', { name: 'Switch account' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    await waitFor(() => expect(kasLoginStatus).toHaveBeenCalledTimes(2))
    expect(queryClient.getQueryData(['kas-login'])).toEqual(SIGNED_IN)
    await waitFor(() => expect(kasLoginSources).toHaveBeenCalledTimes(2))
  })

  it('a switch completed during cancellation refetches sources while authenticated stays true', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    kasLoginSources.mockResolvedValue(CREW_ON_COMPANY_SSO)
    const { queryClient } = renderWithProviders(<KiroSignInCard />, { queryDefaults: { staleTime: Infinity } })
    await screen.findByTestId('kiro-sign-in-summary')
    await waitFor(() => expect(queryClient.getQueryState(['kas-login-sources'])?.status).toBe('success'))
    fireEvent.click(screen.getByRole('button', { name: 'Switch account' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    const cancel = await screen.findByRole('button', { name: 'Use a different sign-in' })
    await waitFor(() => expect(api.kasLoginPoll).toHaveBeenCalledWith('switch-account', undefined))
    kasLoginStatus.mockResolvedValueOnce(SIGNED_IN).mockResolvedValue({
      ...SIGNED_IN, expires_at: '2099-01-02T00:00:00Z',
    })
    fireEvent.click(cancel)
    await waitFor(() => expect(api.kasLoginCancel).toHaveBeenCalledWith('switch-account'))
    await waitFor(() => expect(queryClient.getQueryData(['kas-login'])).toEqual({
      ...SIGNED_IN, expires_at: '2099-01-02T00:00:00Z',
    }))
    await waitFor(() => expect(kasLoginSources).toHaveBeenCalledTimes(2))
  })

  it.each([false, true])('a failed sources read renders an error notice and keeps sign-in controls working (authenticated=%s)', async authenticated => {
    kasLoginStatus.mockResolvedValue(authenticated ? SIGNED_IN : SIGNED_OUT)
    kasLoginSources.mockRejectedValue(new Error('boom'))
    renderWithProviders(<KiroSignInCard />)
    const error = await screen.findByTestId('kiro-sign-in-sources-error')
    expect(error).toHaveAttribute('role', 'alert')
    expect(error).toHaveTextContent('Could not check which account Kiro Agent uses')
    expect(error).toHaveTextContent('boom')
    expect(screen.queryByTestId('kiro-sign-in-sources')).toBeNull()
    if (authenticated) fireEvent.click(screen.getByRole('button', { name: 'Switch account' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('ABCD-EFGH')
  })
})

/**
 * The notice's last sentence sits behind two chained queries: the sources read
 * shows the Kiro CLI notice, which turns on the `kas-bundle` read the sentence
 * comes from. Each wait for it names its own ceiling instead of the 1 s default.
 */
const CHAINED_QUERY_TIMEOUT = { timeout: 5_000 }

describe('KiroSignInCard on Kiro Agent with nothing stored here: sessions on the Kiro CLI sign-in', () => {
  beforeEach(() => {
    kasLoginStatus.mockReset()
    kasLoginSources.mockReset()
    // Signing in here would not move chats to the built-in engine unless a test says so.
    vi.mocked(api.kasBundleStatus).mockReset().mockResolvedValue({ sign_in_moves_to_engine: false } as never)
    localStorage.removeItem(KIRO_ACCOUNT_EMAIL_HIDDEN_KEY)
  })

  const showEmails = () => localStorage.setItem(KIRO_ACCOUNT_EMAIL_HIDDEN_KEY, '0')

  it('says sessions use the Kiro CLI sign-in and names the account', async () => {
    showEmails()
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    kasLoginSources.mockResolvedValue(ONLY_KIRO_CLI)
    renderWithProviders(<KiroSignInCard />)
    const notice = await screen.findByTestId('kiro-sign-in-sources')
    expect(notice).toHaveAttribute('data-notice', 'using_kiro_cli')
    expect(notice).toHaveTextContent('Using your Kiro CLI sign-in')
    expect(notice).toHaveTextContent(
      'Kiro Agent runs as the account Kiro CLI is signed in to: person@example.com. You don\'t need to sign in here.',
    )
    // The chooser is still there for a person who wants another account.
    expect(screen.getByTestId('kiro-sign-in-inline')).toBeInTheDocument()
    await waitFor(() => expect(api.kasBundleStatus).toHaveBeenCalled(), CHAINED_QUERY_TIMEOUT)
    expect(notice).toHaveTextContent(/If you sign in below, Kiro Agent uses that account instead\.$/)
  })

  it('signing in here moves new chats to the built-in engine: the notice says so', async () => {
    showEmails()
    vi.mocked(api.kasBundleStatus).mockResolvedValue({ sign_in_moves_to_engine: true } as never)
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    kasLoginSources.mockResolvedValue(ONLY_KIRO_CLI)
    renderWithProviders(<KiroSignInCard />)
    const notice = await screen.findByTestId('kiro-sign-in-sources')
    await waitFor(() => expect(notice).toHaveTextContent(
      'Kiro Agent runs as the account Kiro CLI is signed in to: person@example.com. You don\'t need to sign in here. '
        + 'If you sign in below, Kiro Agent uses that account instead, and new chats move to the built-in engine.',
    ), CHAINED_QUERY_TIMEOUT)
  })

  it('the header names the kiro-cli account, the choices show in place', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    kasLoginSources.mockResolvedValue(ONLY_KIRO_CLI)
    renderWithProviders(<KiroSignInCard />)
    const hero = await screen.findByTestId('kiro-sign-in-hero')
    await waitFor(() => expect(hero).toHaveAttribute('data-hero', 'kiro-cli'))
    // The account, blurred by default, with its eye toggle; never "Sign in to Kiro" as the title.
    expect(within(hero).getByTestId('kiro-sign-in-account')).toHaveTextContent('person@example.com')
    expect(within(hero).getByTestId('kiro-account-email-toggle')).toBeInTheDocument()
    expect(within(hero).queryByRole('heading', { name: 'Sign in to Kiro' })).toBeNull()
    expect(await screen.findByRole('button', { name: 'Continue with Google' })).toBeInTheDocument()
  })

  it('with no name known: the header says so once', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    kasLoginSources.mockResolvedValue({ ...ONLY_KIRO_CLI, kiro_cli: { stored: true } })
    renderWithProviders(<KiroSignInCard />)
    const hero = await screen.findByTestId('kiro-sign-in-hero')
    await waitFor(() => expect(hero).toHaveAttribute('data-hero', 'kiro-cli'))
    expect(within(hero).getByRole('heading')).toHaveTextContent('Using your Kiro CLI sign-in')
    expect(screen.getAllByText('Using your Kiro CLI sign-in')).toHaveLength(1)
  })

  it('hide e-mail on (the default): the notice names the account by its kind and portal', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    kasLoginSources.mockResolvedValue(ONLY_KIRO_CLI)
    renderWithProviders(<KiroSignInCard />)
    const notice = await screen.findByTestId('kiro-sign-in-sources')
    expect(notice).toHaveTextContent('signed in to: IAM Identity Center · example.awsapps.com.')
    expect(notice).not.toHaveTextContent('person@example.com')
  })
})

// The Kiro CLI harness (kiro-cli's own launch) runs only on kiro-cli's sign-in,
// whatever is stored here: the gateway reports kiro-cli's as active.
const KIRO_CLI_HARNESS: KasLoginSources = {
  ...CREW_ON_COMPANY_SSO,
  active: 'kiro_cli',
  kiro_cli: { stored: true, account_type: 'BuilderId' },
  kiro_cli_harness: true,
}

// The sign-in stored here is only Kiro Agent's on this harness: one small line,
// never the account header, with its own buttons kept.
async function expectStoredSignInSecondary() {
  const line = await screen.findByTestId('kiro-sign-in-state')
  expect(line.tagName).toBe('P')
  expect(line).toHaveTextContent('Kiro Agent sign-in: Company SSO')
  expect(screen.queryByRole('heading', { name: 'Signed in with Company SSO' })).toBeNull()
  expect(within(screen.getByTestId('kiro-sign-in-summary')).queryByRole('heading')).toBeNull()
  expect(screen.getByRole('button', { name: 'Switch account' })).toBeInTheDocument()
  expect(screen.getByTestId('kiro-sign-in-logout')).toBeInTheDocument()
}

describe('KiroSignInCard: the Kiro CLI harness', () => {
  beforeEach(() => {
    kasLoginStatus.mockReset()
    kasLoginSources.mockReset()
    localStorage.removeItem(KIRO_ACCOUNT_EMAIL_HIDDEN_KEY)
  })

  const showEmails = () => localStorage.setItem(KIRO_ACCOUNT_EMAIL_HIDDEN_KEY, '0')

  it('signed in here: says the agents run as the Kiro CLI account, not this one, and how to switch', async () => {
    kasLoginStatus.mockResolvedValue(COMPANY_SSO)
    kasLoginSources.mockResolvedValue(KIRO_CLI_HARNESS)
    renderWithProviders(<KiroSignInCard />)
    const notice = await screen.findByTestId('kiro-sign-in-sources')
    expect(notice).toHaveAttribute('data-notice', 'kiro_cli_harness')
    expect(notice).toHaveTextContent('Your agents use the Kiro CLI sign-in')
    expect(notice).toHaveTextContent(
      'Your harness is Kiro CLI, which runs as the account Kiro CLI is signed in to: Builder ID. Only Kiro Agent uses a sign-in made here.',
    )
    expect(within(notice).getByTestId('kiro-sign-in-open-agent-harness')).toHaveAttribute(
      'href',
      expect.stringContaining('/settings/agent'),
    )
    expect(screen.getAllByTestId('kiro-sign-in-sources')).toHaveLength(1)
    expect(screen.queryByText('Two different accounts are signed in')).toBeNull()
    await expectStoredSignInSecondary()
  })

  it('kiro-cli signed out: says the agents cannot start and names both ways forward', async () => {
    kasLoginStatus.mockResolvedValue(COMPANY_SSO)
    kasLoginSources.mockResolvedValue({
      ...KIRO_CLI_HARNESS,
      active: 'none',
      kiro_cli: { stored: false },
    })
    renderWithProviders(<KiroSignInCard />)
    const notice = await screen.findByTestId('kiro-sign-in-sources')
    expect(notice).toHaveAttribute('data-notice', 'kiro_cli_harness_signed_out')
    expect(notice).toHaveTextContent("Kiro CLI isn't signed in")
    expect(notice).toHaveTextContent('Choose Kiro Agent to run on a sign-in made here, or sign Kiro CLI in by running kiro-cli login in a terminal.')
    expect(within(notice).getByTestId('kiro-sign-in-open-agent-harness')).toBeInTheDocument()
    await expectStoredSignInSecondary()
  })

  it('a lapsed sign-in stored here: the small line says it expired and Sign in again stays', async () => {
    kasLoginStatus.mockResolvedValue({ ...COMPANY_SSO, usable: false })
    kasLoginSources.mockResolvedValue(KIRO_CLI_HARNESS)
    renderWithProviders(<KiroSignInCard />)
    const line = await screen.findByTestId('kiro-sign-in-state')
    expect(line).toHaveTextContent('Kiro Agent sign-in expired')
    expect(within(screen.getByTestId('kiro-sign-in-summary')).queryByRole('heading')).toBeNull()
    expect(screen.getByRole('button', { name: 'Sign in again' })).toBeInTheDocument()
  })

  it('off the harness, the sign-in stored here keeps its own header', async () => {
    kasLoginStatus.mockResolvedValue(COMPANY_SSO)
    kasLoginSources.mockResolvedValue({ ...KIRO_CLI_HARNESS, active: 'kiro_crew', kiro_cli_harness: false })
    renderWithProviders(<KiroSignInCard />)
    const state = await screen.findByTestId('kiro-sign-in-state')
    expect(state.tagName).toBe('H2')
    expect(within(screen.getByTestId('kiro-sign-in-summary')).getByRole('heading')).toBe(state)
    expect(screen.queryByText('Kiro Agent sign-in: Company SSO')).toBeNull()
  })

  it('nothing stored here: the header names the Kiro CLI account, the choices show in place', async () => {
    showEmails()
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    kasLoginSources.mockResolvedValue({ ...KIRO_CLI_HARNESS, kiro_crew: { stored: false }, kiro_cli: ONLY_KIRO_CLI.kiro_cli })
    renderWithProviders(<KiroSignInCard />)
    const hero = await screen.findByTestId('kiro-sign-in-hero')
    await waitFor(() => expect(hero).toHaveAttribute('data-hero', 'kiro-cli'))
    expect(within(hero).getByTestId('kiro-sign-in-account')).toHaveTextContent('person@example.com')
    expect(within(hero).getByTestId('kiro-account-email-toggle')).toBeInTheDocument()
    expect(within(hero).queryByRole('heading', { name: 'Sign in to Kiro' })).toBeNull()
    expect(screen.getByTestId('kiro-sign-in-sources')).toHaveAttribute('data-notice', 'kiro_cli_harness')
    expect(await screen.findByRole('button', { name: 'Continue with Google' })).toBeInTheDocument()
  })

  it('hide e-mail on (the default): the notice names the account by its kind and portal', async () => {
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    kasLoginSources.mockResolvedValue({ ...KIRO_CLI_HARNESS, kiro_crew: { stored: false }, kiro_cli: ONLY_KIRO_CLI.kiro_cli })
    renderWithProviders(<KiroSignInCard />)
    const notice = await screen.findByTestId('kiro-sign-in-sources')
    expect(notice).toHaveTextContent('signed in to: IAM Identity Center · example.awsapps.com.')
    expect(notice).not.toHaveTextContent('person@example.com')
  })

  it('shows the state before the name arrives, then the name, and an error notice when it cannot be read', async () => {
    showEmails()
    const named: KasLoginSources = { ...KIRO_CLI_HARNESS, kiro_crew: { stored: false }, kiro_cli: ONLY_KIRO_CLI.kiro_cli }
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    kasLoginSources.mockResolvedValue({ ...named, kiro_cli: { stored: true }, name_pending: true })
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    const notice = await screen.findByTestId('kiro-sign-in-sources')
    expect(notice).toHaveTextContent('signed in to: an account whose name is still being read.')
    act(() => queryClient.setQueryData(['kas-login-sources'], named))
    await waitFor(() => expect(notice).toHaveTextContent('signed in to: person@example.com.'))
    expect(screen.queryByTestId('kiro-sign-in-account-name-error')).toBeNull()
    act(() => queryClient.setQueryData(['kas-login-sources'], { ...named, kiro_cli: { stored: true }, name_unreadable: true }))
    const error = await screen.findByTestId('kiro-sign-in-account-name-error')
    expect(error).toHaveAttribute('role', 'alert')
    expect(error).toHaveTextContent('Could not read the Kiro CLI account name')
    // A quiet inline line, not the boxed banner: Kiro CLI is still signed in.
    expect(error.tagName).toBe('SPAN')
    // Beside the sign-in chooser, whose Company SSO form can hold an unsaved draft.
    expect(within(error).queryByText('Ask the agent')).toBeNull()
    // Still on the Kiro CLI sign-in, never "signed out", and no name in the sentence.
    expect(screen.getByTestId('kiro-sign-in-sources')).toHaveAttribute('data-notice', 'kiro_cli_harness')
    expect(screen.getByTestId('kiro-sign-in-inline')).toBeInTheDocument()
  })

  it('keeps re-reading sources slowly after the name resolves, so a login made outside Kiro Crew shows', async () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    kasLoginStatus.mockResolvedValue(SIGNED_IN)
    kasLoginSources.mockResolvedValue({ ...KIRO_CLI_HARNESS, active: 'none', kiro_cli: { stored: false } })
    renderWithProviders(<KiroSignInCard />, { queryDefaults: { staleTime: Infinity } })
    await act(async () => { await vi.advanceTimersByTimeAsync(500) })
    expect(kasLoginSources).toHaveBeenCalledTimes(1)
    expect(screen.getByTestId('kiro-sign-in-sources')).toHaveAttribute('data-notice', 'kiro_cli_harness_signed_out')
    // Not at the fast cadence the name read uses: nothing is pending.
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000) })
    expect(kasLoginSources).toHaveBeenCalledTimes(1)
    // `kiro-cli login`, with this card's sign-in status unchanged.
    kasLoginSources.mockResolvedValue(KIRO_CLI_HARNESS)
    await act(async () => { await vi.advanceTimersByTimeAsync(50_000) })
    expect(kasLoginSources).toHaveBeenCalledTimes(2)
    expect(screen.getByTestId('kiro-sign-in-sources')).toHaveAttribute('data-notice', 'kiro_cli_harness')
  })

  it.each([false, true])('an unnamed harness source never names the usage cache account (email hidden=%s)', async hidden => {
    localStorage.setItem(KIRO_ACCOUNT_EMAIL_HIDDEN_KEY, hidden ? '1' : '0')
    kasLoginStatus.mockResolvedValue(SIGNED_OUT)
    kasLoginSources.mockResolvedValue({
      ...KIRO_CLI_HARNESS,
      kiro_crew: { stored: false },
      kiro_cli: { stored: true },
    })
    const { queryClient } = renderWithProviders(<KiroSignInCard />)
    act(() => queryClient.setQueryData(['kiro-usage'], {
      email: 'other@example.com', account: 'Stored account B',
    }))
    const notice = await screen.findByTestId('kiro-sign-in-sources')
    const hero = screen.getByTestId('kiro-sign-in-hero')
    await waitFor(() => expect(hero).toHaveAttribute('data-hero', 'kiro-cli'))
    expect(within(hero).getByRole('heading')).toHaveTextContent('Using your Kiro CLI sign-in')
    expect(screen.getAllByText('Using your Kiro CLI sign-in')).toHaveLength(1)
    expect(within(hero).queryByTestId('kiro-sign-in-account')).toBeNull()
    expect(hero).not.toHaveTextContent('other@example.com')
    expect(hero).not.toHaveTextContent('Stored account B')
    expect(notice).toHaveAttribute('data-notice', 'kiro_cli_harness')
    expect(notice).toHaveTextContent(
      'Your harness is Kiro CLI, which runs as the account Kiro CLI is signed in to. Only Kiro Agent uses a sign-in made here.',
    )
    expect(notice).not.toHaveTextContent('other@example.com')
    expect(screen.queryByTestId('kiro-sign-in-account-name-error')).toBeNull()
  })
})

describe('sourcesNotice', () => {
  it.each([
    [undefined, null],
    [NONE, null],
    [{ ...NONE, active: 'unknown' as const }, null],
    // Kiro Agent: sessions on the Kiro CLI sign-in say so; one stored here in use says nothing.
    [ONLY_KIRO_CLI, 'using_kiro_cli'],
    [CREW_ON_COMPANY_SSO, null],
    [{ ...CREW_ON_COMPANY_SSO, kiro_cli_harness: false }, null],
    // The Kiro CLI harness: only kiro-cli's sign-in counts.
    [KIRO_CLI_HARNESS, 'kiro_cli_harness'],
    [{ ...KIRO_CLI_HARNESS, active: 'none' as const }, 'kiro_cli_harness_signed_out'],
    [{ ...KIRO_CLI_HARNESS, active: 'unknown' as const }, null],
  ])('%#', (sources, expected) => {
    expect(sourcesNotice(sources as KasLoginSources | undefined)).toBe(expected)
  })
})
