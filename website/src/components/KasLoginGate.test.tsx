import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { onTestFinished } from 'vitest'
import { renderWithProviders } from '../test/helpers'
import KasLoginGate, { KasLoginEmbedded, SignInBackContext } from './KasLoginGate'
import { KiroSignInFlow } from './KiroSignInDialog'
import { api } from '../api/client'
import { ApiError } from '../api/apiError'
import { browserReaches } from '../utils/browserReach'
import { COMPANY_SIGN_IN_URL_KEY, rememberCompanySignIn } from '../utils/companySignIn'
import { fmtTime } from '../i18n/format'
import { i18next } from '../i18n/all'
import { attachReport, sendErrorToChat } from '../utils/errorReport'

vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      kasLoginStatus: vi.fn().mockResolvedValue({
        authenticated: false,
        provider: null,
        identity: null,
        transport: 'device',
      }),
      kasLoginBeginDevice: vi.fn().mockResolvedValue({
        login_id: 'login-1',
        user_code: 'ABCD-EFGH',
        verification_uri_complete: 'https://app.kiro.dev/account/device?user_code=ABCD-EFGH',
        expires_at: '2099-01-01T00:00:00Z',
      }),
      kasLoginPoll: vi.fn().mockResolvedValue({ status: 'pending' }),
      kasLoginBeginLoopback: vi.fn().mockResolvedValue({
        login_id: 'lb-1',
        user_code: '',
        verification_uri_complete: 'https://app.kiro.dev/signin?state=s1',
        expires_at: '2099-01-01T00:00:00Z',
        auth_url: 'https://app.kiro.dev/signin?state=s1',
        port: 3128,
        reach_url: 'http://localhost:3128/reach-check',
        reach_check: 'value-1',
      }),
      kasLoginCancel: vi.fn().mockResolvedValue({ ok: true }),
      // A landed sign-in asks for a fresh credit reading; refused, so no network.
      sessionsUsageRefresh: vi.fn().mockRejectedValue(new Error('no refresh in this test')),
    },
  }
})

vi.mock('../utils/browserReach', async importOriginal => ({
  ...(await importOriginal<typeof import('../utils/browserReach')>()),
  browserReaches: vi.fn(async () => true),
}))

vi.mock('../utils/errorReport', async importOriginal => {
  const mod = await importOriginal<typeof import('../utils/errorReport')>()
  return { ...mod, sendErrorToChat: vi.fn(() => true) }
})

const kasLoginStatus = vi.mocked(api.kasLoginStatus)
const kasLoginBeginDevice = vi.mocked(api.kasLoginBeginDevice)
const kasLoginBeginLoopback = vi.mocked(api.kasLoginBeginLoopback)
const kasLoginPoll = vi.mocked(api.kasLoginPoll)
const kasLoginCancel = vi.mocked(api.kasLoginCancel)

/** A named ceiling for the organization form's lazy chunk (the dynamic
 *  `import('./KasOrganizationForm')` in KasLoginGate.tsx) to load and commit. */
const CHUNK_SETTLE_TIMEOUT_MS = 5000

function loopbackShape() {
  kasLoginStatus.mockResolvedValue({
    authenticated: false,
    provider: null,
    identity: null,
    transport: 'loopback',
  })
}

/** Type *region* into the Company SSO form's Region list and take the row for it. */
function chooseSsoRegion(region: string) {
  fireEvent.click(screen.getByRole('combobox', { name: 'AWS Region (optional)' }))
  fireEvent.change(screen.getByPlaceholderText('Search or type a Region'), { target: { value: region } })
  fireEvent.keyDown(screen.getByPlaceholderText('Search or type a Region'), { key: 'Enter' })
}

describe('KasLoginGate', () => {
  let openSpy: ReturnType<typeof vi.spyOn>
  beforeEach(() => {
    kasLoginStatus.mockResolvedValue({
      authenticated: false,
      provider: null,
      identity: null,
      transport: 'device',
    })
    kasLoginBeginDevice.mockClear()
    kasLoginBeginLoopback.mockClear()
    kasLoginCancel.mockClear()
    vi.mocked(browserReaches).mockReset()
    vi.mocked(browserReaches).mockResolvedValue(true)
    kasLoginPoll.mockReset()
    kasLoginPoll.mockResolvedValue({ status: 'pending' })
    openSpy = vi.spyOn(window, 'open').mockImplementation(() => null)
  })

  afterEach(() => {
    openSpy.mockRestore()
  })

  it('renders the chooser with all four sign-in options', async () => {
    renderWithProviders(<KasLoginGate />)

    expect(
      await screen.findByRole('button', { name: 'Continue with Google' }),
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Continue with GitHub' })).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: 'Continue with AWS Builder ID' }),
    ).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }),
    ).toBeInTheDocument()
    expect(
      screen.getByRole('heading', { name: 'Sign in to Kiro' }),
    ).toBeInTheDocument()
  })

  it('offers only company SSO in the Settings card when the gateway accepts no other sign-in', async () => {
    // An LTS gateway: a Builder ID or social sign-in would close its gate.
    kasLoginStatus.mockResolvedValue({
      authenticated: false,
      provider: null,
      identity: null,
      transport: 'device',
      organisation_only: true,
    })
    renderWithProviders(<KasLoginEmbedded />)

    expect(await screen.findByTestId('kas-login-sso-form')).toBeInTheDocument()
    for (const name of ['Continue with Google', 'Continue with GitHub', 'Continue with AWS Builder ID']) {
      expect(screen.queryByRole('button', { name })).not.toBeInTheDocument()
    }
  })

  it('shows the AWS Builder ID and company SSO buttons with no caption', async () => {
    renderWithProviders(<KasLoginGate />)

    expect(
      await screen.findByRole('button', { name: 'Continue with AWS Builder ID' }),
    ).not.toHaveAccessibleDescription()
    expect(
      screen.getByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }),
    ).not.toHaveAccessibleDescription()
  })

  it('starts the device flow and shows the user code to approve', async () => {
    renderWithProviders(<KasLoginGate />)

    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))

    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('ABCD-EFGH')
    expect(kasLoginBeginDevice).toHaveBeenCalledWith('google', undefined)
    expect(
      screen.getByRole('heading', { name: 'Finish signing in with your browser' }),
    ).toBeInTheDocument()
    // Step 1's link is rendered as a copyable block, verbatim.
    expect(
      screen.getByText('https://app.kiro.dev/account/device?user_code=ABCD-EFGH'),
    ).toBeInTheDocument()
  })

  it('renders its children once the gateway reports an active sign-in', async () => {
    kasLoginStatus.mockResolvedValue({
      authenticated: true,
      provider: 'google',
      identity: 'user@example.com',
      transport: 'device',
    })
    renderWithProviders(
      <KasLoginGate>
        <div data-testid="app-root" />
      </KasLoginGate>,
    )

    expect(await screen.findByTestId('app-root')).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: 'Continue with Google' }),
    ).not.toBeInTheDocument()
  })

  it('shows the action-guidance error with backend detail on its own line when begin fails', async () => {
    kasLoginBeginDevice.mockRejectedValueOnce(new Error('HTTP 502 upstream unavailable'))
    renderWithProviders(<KasLoginGate />)

    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    const alert = await screen.findByRole('alert')
    // Guidance line and raw detail are separate elements — the backend detail
    // must never be suffixed onto the connection advice.
    expect(alert).toHaveTextContent('Could not start the sign-in')
    expect(alert).toHaveTextContent('HTTP 502 upstream unavailable')
  })

  it('offers a retry screen when the sign-in status cannot be read', async () => {
    kasLoginStatus.mockRejectedValue(new Error('boom'))
    renderWithProviders(<KasLoginGate />)

    expect(await screen.findByRole('button', { name: 'Check again' })).toBeInTheDocument()
  })

  it('Start over after an expired code begins a fresh code for the same sign-in in one click', async () => {
    kasLoginPoll.mockResolvedValue({ status: 'expired' })
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }))
    fireEvent.change(await screen.findByLabelText('Company sign-in URL'), {
      target: { value: 'https://acme.awsapps.com/start' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByText('The code expired')).toBeInTheDocument()

    kasLoginPoll.mockResolvedValue({ status: 'pending' })
    kasLoginBeginDevice.mockResolvedValueOnce({
      login_id: 'login-2',
      user_code: 'WXYZ-2345',
      verification_uri_complete: 'https://app.kiro.dev/account/device?user_code=WXYZ-2345',
      expires_at: '2099-01-01T00:00:00Z',
    })
    fireEvent.click(screen.getByRole('button', { name: 'Start over' }))
    // One click to the new code, with the company URL sent again: no provider
    // to pick and no form to fill twice.
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('WXYZ-2345')
    expect(kasLoginCancel).toHaveBeenCalledWith('login-1')
    expect(kasLoginBeginDevice).toHaveBeenCalledTimes(2)
    expect(kasLoginBeginDevice).toHaveBeenLastCalledWith('idc', {
      start_url: 'https://acme.awsapps.com/start',
    })
  })

  it('Start over during an account switch begins a fresh code although the old sign-in is still stored', async () => {
    // The account being replaced stays in the vault until a new one lands, so
    // the status read after the cancel still says signed in -- as the same account.
    kasLoginStatus.mockResolvedValue({
      authenticated: true,
      provider: 'Google',
      identity: 'social',
      transport: 'device',
      expires_at: '2099-02-01T00:00:00Z',
    })
    kasLoginPoll.mockResolvedValue({ status: 'expired' })
    renderWithProviders(
      <KasLoginEmbedded
        renderAuthenticated={(_status, { reauth }) => (
          <button type="button" onClick={reauth}>
            Switch account
          </button>
        )}
      />,
    )
    fireEvent.click(await screen.findByRole('button', { name: 'Switch account' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    expect(await screen.findByText('The code expired')).toBeInTheDocument()

    kasLoginPoll.mockResolvedValue({ status: 'pending' })
    kasLoginBeginDevice.mockResolvedValueOnce({
      login_id: 'login-2',
      user_code: 'WXYZ-2345',
      verification_uri_complete: 'https://app.kiro.dev/account/device?user_code=WXYZ-2345',
      expires_at: '2099-01-01T00:00:00Z',
    })
    fireEvent.click(screen.getByRole('button', { name: 'Start over' }))
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('WXYZ-2345')
    expect(kasLoginCancel).toHaveBeenCalledWith('login-1')
    expect(kasLoginBeginDevice).toHaveBeenCalledTimes(2)
    expect(kasLoginBeginDevice).toHaveBeenLastCalledWith('github', { replaces: 'social' })
  })

  it('Start over during an account switch begins a fresh code although the old token was refreshed meanwhile', async () => {
    const signedIn = {
      authenticated: true,
      provider: 'Google',
      identity: 'social',
      transport: 'device' as const,
      expires_at: '2099-02-01T00:00:00Z',
    }
    kasLoginStatus.mockResolvedValue(signedIn)
    kasLoginPoll.mockResolvedValue({ status: 'expired' })
    renderWithProviders(
      <KasLoginEmbedded
        renderAuthenticated={(_status, { reauth }) => (
          <button type="button" onClick={reauth}>
            Switch account
          </button>
        )}
      />,
    )
    fireEvent.click(await screen.findByRole('button', { name: 'Switch account' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    expect(await screen.findByText('The code expired')).toBeInTheDocument()

    // The gateway refreshed the old account while the code was out: same
    // account, a later expiry than the cached status read.
    kasLoginStatus.mockResolvedValue({ ...signedIn, expires_at: '2099-02-01T01:00:00Z' })
    kasLoginPoll.mockResolvedValue({ status: 'pending' })
    kasLoginBeginDevice.mockResolvedValueOnce({
      login_id: 'login-2',
      user_code: 'WXYZ-2345',
      verification_uri_complete: 'https://app.kiro.dev/account/device?user_code=WXYZ-2345',
      expires_at: '2099-01-01T00:00:00Z',
    })
    fireEvent.click(screen.getByRole('button', { name: 'Start over' }))
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('WXYZ-2345')
    expect(kasLoginBeginDevice).toHaveBeenCalledTimes(2)
    expect(kasLoginBeginDevice).toHaveBeenLastCalledWith('github', { replaces: 'social' })
  })

  it('an expired code can still switch to a different sign-in', async () => {
    kasLoginPoll.mockResolvedValue({ status: 'expired' })
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    expect(await screen.findByText('The code expired')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Use a different sign-in' }))
    expect(
      await screen.findByRole('button', { name: 'Continue with GitHub' }),
    ).toBeInTheDocument()
    expect(kasLoginBeginDevice).toHaveBeenCalledTimes(1)
  })

  it('Start over on a failed sign-in whose cancel fails says so and starts nothing', async () => {
    kasLoginPoll.mockRejectedValue(new Error('No pending login with that id.'))
    kasLoginCancel.mockRejectedValueOnce(new Error('network down'))
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    expect(await screen.findByText('Sign-in failed')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Start over' }))
    // On the failure screen itself: the poll's re-read after the settle can
    // briefly show the waiting screen, which has its own copy of the notice.
    await waitFor(() => {
      expect(screen.getByText('Sign-in failed')).toBeInTheDocument()
      expect(screen.getByTestId('kas-login-settle-error')).toHaveTextContent(
        'Couldn’t cancel the sign-in',
      )
    })
    expect(kasLoginBeginDevice).toHaveBeenCalledTimes(1)
  })

  it('the code screen says when its code expires', async () => {
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    const note = await screen.findByTestId('kas-login-code-expiry')
    expect(note.textContent).toBe(`Code valid until ${fmtTime('2099-01-01T00:00:00Z')}`)
    // vitest pins TZ=UTC, so the begin answer's instant reads as midnight.
    expect(note.textContent).toContain('12:00')
  })

  it('cancels the device wait back to the chooser', async () => {
    renderWithProviders(<KasLoginGate />)

    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    expect(await screen.findByText('ABCD-EFGH')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Use a different sign-in' }))
    expect(
      await screen.findByRole('button', { name: 'Continue with Google' }),
    ).toBeInTheDocument()
  })

  it('copies the verification link and confirms it', async () => {
    renderWithProviders(<KasLoginGate />)

    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    const copyButton = await screen.findByRole('button', { name: 'Copy link' })
    fireEvent.click(copyButton)
    expect(await screen.findByRole('button', { name: 'Copied' })).toBeInTheDocument()
  })

  it('renders the verification URL as a link that opens in a new tab', async () => {
    renderWithProviders(<KasLoginGate />)

    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    const url = 'https://app.kiro.dev/account/device?user_code=ABCD-EFGH'
    const link = await screen.findByRole('link', { name: url })
    expect(link).toHaveAttribute('href', url)
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')
    // Copying stays available for approving on another device.
    expect(screen.getByRole('button', { name: 'Copy link' })).toBeInTheDocument()
  })

  it('shows a verification URL with a non-http scheme as text, never as a link', async () => {
    kasLoginBeginDevice.mockResolvedValueOnce({
      login_id: 'login-1',
      user_code: 'ABCD-EFGH',
      verification_uri_complete: 'javascript:alert(1)',
      expires_at: '2099-01-01T00:00:00Z',
    })
    renderWithProviders(<KasLoginGate />)

    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    expect(await screen.findByText('javascript:alert(1)')).toBeInTheDocument()
    expect(screen.queryByTestId('kas-login-verification-link')).not.toBeInTheDocument()
  })

  it('renders its children when a token lands mid-wait', async () => {
    kasLoginStatus.mockResolvedValue({
      authenticated: true,
      provider: 'Google',
      identity: 'social',
      transport: 'device',
    })
    renderWithProviders(
      <KasLoginGate>
        <div>app-content</div>
      </KasLoginGate>,
    )
    expect(await screen.findByText('app-content')).toBeInTheDocument()
  })

  it('cancels a pending sign-in and stops its poll once the account signs in elsewhere', async () => {
    // Installed before the render, so the poll's cadence can be stepped past below.
    vi.useFakeTimers({ shouldAdvanceTime: true })
    onTestFinished(() => {
      vi.useRealTimers()
    })
    const { queryClient } = renderWithProviders(
      <KasLoginGate>
        <div data-testid="app-root" />
      </KasLoginGate>,
    )
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    await screen.findByTestId('kas-login-user-code')
    await waitFor(() => expect(kasLoginPoll).toHaveBeenCalledWith('login-1', undefined))

    // Another tab or the CLI finished a sign-in: the next status read says so.
    kasLoginStatus.mockResolvedValue({
      authenticated: true,
      provider: 'Google',
      identity: 'social',
      transport: 'device',
    })
    await act(() => queryClient.invalidateQueries({ queryKey: ['kas-login'] }))
    expect(await screen.findByTestId('app-root')).toBeInTheDocument()
    await waitFor(() => expect(kasLoginCancel).toHaveBeenCalledWith('login-1'))

    const polls = kasLoginPoll.mock.calls.length
    await act(() => vi.advanceTimersByTimeAsync(15_000))
    expect(kasLoginPoll).toHaveBeenCalledTimes(polls)
    expect(kasLoginCancel).toHaveBeenCalledTimes(1)
  })

  it('says so in the signed-in view when that cancel fails, and retries it from there', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    onTestFinished(() => {
      vi.useRealTimers()
    })
    const { queryClient } = renderWithProviders(
      <KasLoginGate>
        <div data-testid="app-root" />
      </KasLoginGate>,
    )
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    await screen.findByTestId('kas-login-user-code')
    await waitFor(() => expect(kasLoginPoll).toHaveBeenCalledWith('login-1', undefined))

    kasLoginCancel.mockRejectedValueOnce(new Error('network down'))
    kasLoginStatus.mockResolvedValue({
      authenticated: true,
      provider: 'Google',
      identity: 'social',
      transport: 'device',
    })
    await act(() => queryClient.invalidateQueries({ queryKey: ['kas-login'] }))
    const notice = await screen.findByTestId('kas-login-cancel-unsettled')
    expect(screen.getByTestId('app-root')).toBeInTheDocument()

    // The dropped session stays dropped: an unsettled cancel does not resume its poll.
    const polls = kasLoginPoll.mock.calls.length
    await act(() => vi.advanceTimersByTimeAsync(15_000))
    expect(kasLoginPoll).toHaveBeenCalledTimes(polls)

    fireEvent.click(within(notice).getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(kasLoginCancel).toHaveBeenCalledTimes(2))
    expect(kasLoginCancel).toHaveBeenNthCalledWith(2, 'login-1')
    // The retry settled: its status read came after the second cancel.
    await waitFor(() =>
      expect(kasLoginStatus.mock.invocationCallOrder.at(-1)).toBeGreaterThan(
        kasLoginCancel.mock.invocationCallOrder[1],
      ),
    )
    expect(screen.queryByTestId('kas-login-cancel-unsettled')).not.toBeInTheDocument()
  })

  it('starts a Builder ID device flow directly from its button', async () => {
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with AWS Builder ID' }))
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('ABCD-EFGH')
    expect(kasLoginBeginDevice).toHaveBeenCalledWith('builder_id', undefined)
  })

  it('company SSO expands a form and only begins once a start URL is supplied', async () => {
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }))
    // The form replaces the button; nothing has begun yet.
    const form = await screen.findByTestId('kas-login-sso-form')
    expect(form).toBeInTheDocument()
    // The open form still names the choice that opened it.
    expect(screen.getByRole('form', { name: 'Company SSO' })).toBe(form)
    expect(kasLoginBeginDevice).not.toHaveBeenCalled()
    // Empty start URL keeps the submit disabled — no dead-end 400 round-trip.
    const submit = screen.getByRole('button', { name: 'Continue' })
    expect(submit).toBeDisabled()
    fireEvent.change(screen.getByLabelText('Company sign-in URL'), {
      target: { value: '  https://acme.awsapps.com/start  ' },
    })
    expect(submit).toBeEnabled()
    fireEvent.click(submit)
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('ABCD-EFGH')
    // Trimmed URL travels; the blank region field is omitted, not sent empty.
    expect(kasLoginBeginDevice).toHaveBeenCalledWith('idc', {
      start_url: 'https://acme.awsapps.com/start',
    })
  })

  it('warns before sign-in that a company portal with its own sign-in turns the local agent off', async () => {
    kasLoginStatus.mockResolvedValue({
      authenticated: false,
      provider: null,
      identity: null,
      transport: 'device',
      local_agent_off_start_urls: ['https://acme.awsapps.com/start'],
    })
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }))
    const field = await screen.findByLabelText('Company sign-in URL')
    fireEvent.change(field, { target: { value: 'https://other.awsapps.com/start' } })
    expect(screen.queryByTestId('kas-login-sso-local-agent-off')).toBeNull()
    // A browser-copied portal URL keeps its `#/` fragment, which never leaves the browser.
    fireEvent.change(field, { target: { value: 'acme.awsapps.com/start/#/' } })
    expect(screen.getByTestId('kas-login-sso-local-agent-off')).toHaveTextContent(/chat with the agent on this computer/)
    expect(kasLoginBeginDevice).not.toHaveBeenCalled()
  })

  it('re-reads the portals before a company sign-in, so a stale status cannot skip the warning', async () => {
    // The status was read before `crew_client` was turned on: no portal listed.
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }))
    fireEvent.change(await screen.findByLabelText('Company sign-in URL'), {
      target: { value: 'https://acme.awsapps.com/start' },
    })
    expect(screen.queryByTestId('kas-login-sso-local-agent-off')).toBeNull()
    kasLoginStatus.mockResolvedValue({
      authenticated: false,
      provider: null,
      identity: null,
      transport: 'device',
      local_agent_off_start_urls: ['https://acme.awsapps.com/start'],
    })
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    // The fresh list warns for this portal: the form shows it and nothing begins.
    expect(await screen.findByTestId('kas-login-sso-local-agent-off')).toBeInTheDocument()
    expect(kasLoginBeginDevice).not.toHaveBeenCalled()
    // Continuing with the warning in view begins the sign-in.
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('ABCD-EFGH')
  })

  it('company SSO sends a start URL pasted without https:// for the gateway to complete', async () => {
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }))
    await screen.findByTestId('kas-login-sso-form')
    const field = screen.getByLabelText('Company sign-in URL') as HTMLInputElement
    fireEvent.change(field, { target: { value: 'acme.awsapps.com/start' } })
    // The browser's own URL check must not refuse the paste before the gateway
    // can add the scheme.
    expect(field.checkValidity()).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('ABCD-EFGH')
    expect(kasLoginBeginDevice).toHaveBeenCalledWith('idc', {
      start_url: 'acme.awsapps.com/start',
    })
  })

  it('company SSO form sends a supplied region and can be cancelled back to the chooser', async () => {
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }))
    await screen.findByTestId('kas-login-sso-form')
    fireEvent.change(screen.getByLabelText('Company sign-in URL'), {
      target: { value: 'https://acme.awsapps.com/start' },
    })
    chooseSsoRegion('eu-west-1')
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    // Cancel collapses the form without beginning anything and restores the button.
    expect(kasLoginBeginDevice).not.toHaveBeenCalled()
    expect(
      await screen.findByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }),
    ).toBeInTheDocument()
    // Re-open: the form starts fresh; fill both fields and submit.
    fireEvent.click(screen.getByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }))
    fireEvent.change(screen.getByLabelText('Company sign-in URL'), {
      target: { value: 'https://acme.awsapps.com/start' },
    })
    chooseSsoRegion('eu-west-1')
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('ABCD-EFGH')
    expect(kasLoginBeginDevice).toHaveBeenCalledWith('idc', {
      start_url: 'https://acme.awsapps.com/start',
      region: 'eu-west-1',
    })
  })

  it('company SSO shows the Region its URL names and still sends the sign-in without one', async () => {
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }))
    const start_url = 'https://ssoins-0123456789abcdef.portal.us-west-2.app.aws'
    fireEvent.change(await screen.findByLabelText('Company sign-in URL'), { target: { value: start_url } })
    expect(screen.getByLabelText('AWS Region (optional)')).toHaveTextContent('us-west-2')
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByTestId('kas-login-user-code')).toBeInTheDocument()
    expect(kasLoginBeginDevice).toHaveBeenCalledWith('idc', { start_url })
  })

  it.each([undefined, 0, 1])('completes sign-in without an inline hidden count: %s', async hidden => {
    const signedIn = { authenticated: true, provider: 'Enterprise', identity: 'identity_center', transport: 'device' as const }
    kasLoginPoll.mockImplementation(async () => {
      kasLoginStatus.mockResolvedValue(signedIn)
      return { status: 'authorized', hidden_profiles: hidden }
    })
    const onSignedIn = vi.fn()
    renderWithProviders(<KiroSignInFlow onSignedIn={onSignedIn} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with AWS Builder ID' }))
    await waitFor(() => expect(onSignedIn).toHaveBeenCalledTimes(1))
    expect(screen.queryByTestId('kas-login-hidden-profiles')).toBeNull()
  })

  it('company SSO form remembers the URL and region of a sign-in that succeeded', async () => {
    kasLoginPoll.mockResolvedValue({ status: 'authorized' })
    // With an organization default, only a pair the sign-in confirmed can win over it.
    withOrgDefault()
    const first = renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }))
    await screen.findByTestId('kas-login-sso-form')
    fireEvent.change(screen.getByLabelText('Company sign-in URL'), {
      target: { value: ' https://acme.awsapps.com/start ' },
    })
    chooseSsoRegion('eu-west-1')
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    await waitFor(() => expect(localStorage.getItem(COMPANY_SIGN_IN_URL_KEY)).toBe('https://acme.awsapps.com/start'))
    first.unmount()
    kasLoginPoll.mockResolvedValue({ status: 'pending' })

    // A reload or gateway restart mounts the chooser again; the fields are filled.
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }))
    await screen.findByTestId('kas-login-sso-form')
    expect(screen.getByLabelText('Company sign-in URL')).toHaveValue('https://acme.awsapps.com/start')
    expect(screen.getByLabelText('AWS Region (optional)')).toHaveTextContent('eu-west-1')
    expect(screen.queryByTestId('kas-login-sso-prefilled')).toBeNull()
    expect(screen.getByRole('button', { name: 'Continue' })).toBeEnabled()
  })

  it('company SSO starts with the gateway default and stays editable', async () => {
    kasLoginStatus.mockResolvedValue({
      authenticated: false,
      provider: null,
      identity: null,
      transport: 'device',
      company_sign_in: { start_url: 'https://default-org.awsapps.com/start', region: 'us-east-1' },
    })
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }))
    await screen.findByTestId('kas-login-sso-form')
    const input = screen.getByLabelText('Company sign-in URL')
    expect(input).toHaveValue('https://default-org.awsapps.com/start')
    expect(screen.getByLabelText('AWS Region (optional)')).toHaveTextContent('us-east-1')
    // The form says where the URL came from, tied to the field.
    const note = screen.getByTestId('kas-login-sso-prefilled')
    expect(note).toHaveTextContent("Filled in from your organization's settings.")
    expect(input.getAttribute('aria-describedby')).toBe(note.id)
    fireEvent.change(input, { target: { value: 'https://other.awsapps.com/start' } })
    expect(screen.queryByTestId('kas-login-sso-prefilled')).toBeNull()
    expect(input).not.toHaveAttribute('aria-describedby')
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('ABCD-EFGH')
    expect(kasLoginBeginDevice).toHaveBeenCalledWith('idc', {
      start_url: 'https://other.awsapps.com/start',
      region: 'us-east-1',
    })
  })

  it('company SSO says nothing about the gateway default when a sign-in here confirmed a URL', async () => {
    rememberCompanySignIn('https://mine.awsapps.com/start', '', { confirmed: true })
    kasLoginStatus.mockResolvedValue({
      authenticated: false,
      provider: null,
      identity: null,
      transport: 'device',
      company_sign_in: { start_url: 'https://default-org.awsapps.com/start', region: 'us-east-1' },
    })
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }))
    await screen.findByTestId('kas-login-sso-form')
    expect(screen.getByLabelText('Company sign-in URL')).toHaveValue('https://mine.awsapps.com/start')
    expect(screen.queryByTestId('kas-login-sso-prefilled')).toBeNull()
  })

  it('company SSO normalizes a remembered scheme-less URL before submitting', async () => {
    localStorage.setItem(COMPANY_SIGN_IN_URL_KEY, 'example.awsapps.com/start')
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }))
    await screen.findByTestId('kas-login-sso-form')
    const input = screen.getByLabelText('Company sign-in URL') as HTMLInputElement
    expect(input).toHaveValue('https://example.awsapps.com/start')
    expect(input.checkValidity()).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('ABCD-EFGH')
    expect(kasLoginBeginDevice).toHaveBeenCalledWith('idc', {
      start_url: 'https://example.awsapps.com/start',
    })
  })

  it('company SSO form keeps nothing that was only typed, never submitted', async () => {
    const first = renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }))
    await screen.findByTestId('kas-login-sso-form')
    fireEvent.change(screen.getByLabelText('Company sign-in URL'), {
      target: { value: 'https://half.awsapps.com/start' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    first.unmount()

    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }))
    await screen.findByTestId('kas-login-sso-form')
    expect(screen.getByLabelText('Company sign-in URL')).toHaveValue('')
  })

  const ORG_DEFAULT = { start_url: 'https://example.awsapps.com/start', region: 'us-east-1' }
  const withOrgDefault = () =>
    kasLoginStatus.mockResolvedValue({
      authenticated: false,
      provider: null,
      identity: null,
      transport: 'device',
      company_sign_in: ORG_DEFAULT,
    })
  const openSsoForm = async () => {
    const view = renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }))
    await screen.findByTestId('kas-login-sso-form')
    return view
  }

  it('company SSO keeps nothing from a sign-in that was submitted but never succeeded', async () => {
    const first = await openSsoForm()
    fireEvent.change(screen.getByLabelText('Company sign-in URL'), {
      target: { value: 'https://typo.awsapps.com/start' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('ABCD-EFGH')
    expect(localStorage.getItem(COMPANY_SIGN_IN_URL_KEY)).toBeNull()
    first.unmount()

    withOrgDefault()
    await openSsoForm()
    expect(screen.getByLabelText('Company sign-in URL')).toHaveValue(ORG_DEFAULT.start_url)
    expect(screen.getByTestId('kas-login-sso-prefilled')).toBeInTheDocument()
  })

  it.each([
    [{ code: 'start_url_or_region_rejected' }],
    [{ code: 'invalid_start_url', reason: 'aws_rejected' }],
  ])('company SSO drops a remembered URL that AWS refused (%j), and opens next on the organization value', async refusal => {
    rememberCompanySignIn('https://typo.awsapps.com/start', '', { confirmed: true })
    kasLoginBeginDevice.mockRejectedValueOnce(
      new ApiError(400, 'refused', JSON.stringify({ error: 'refused', ...refusal })),
    )
    withOrgDefault()
    const first = await openSsoForm()
    expect(screen.getByLabelText('Company sign-in URL')).toHaveValue('https://typo.awsapps.com/start')
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    await screen.findByRole('alert')
    expect(localStorage.getItem(COMPANY_SIGN_IN_URL_KEY)).toBeNull()
    first.unmount()

    await openSsoForm()
    expect(screen.getByLabelText('Company sign-in URL')).toHaveValue(ORG_DEFAULT.start_url)
    expect(screen.getByLabelText('AWS Region (optional)')).toHaveTextContent(ORG_DEFAULT.region)
    expect(screen.getByTestId('kas-login-sso-prefilled')).toBeInTheDocument()
  })

  it('company SSO keeps a confirmed pair when AWS refused the same URL with another Region', async () => {
    rememberCompanySignIn('https://mine.awsapps.com/start', 'eu-west-1', { confirmed: true })
    kasLoginBeginDevice.mockRejectedValueOnce(
      new ApiError(400, 'refused', JSON.stringify({ error: 'refused', code: 'start_url_or_region_rejected' })),
    )
    withOrgDefault()
    const first = await openSsoForm()
    chooseSsoRegion('eu-north-9')
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    await screen.findByRole('alert')
    first.unmount()

    await openSsoForm()
    expect(screen.getByLabelText('Company sign-in URL')).toHaveValue('https://mine.awsapps.com/start')
    expect(screen.getByLabelText('AWS Region (optional)')).toHaveTextContent('eu-west-1')
    expect(screen.queryByTestId('kas-login-sso-prefilled')).toBeNull()
  })

  it('company SSO opens on the organization value over a remembered URL no sign-in confirmed', async () => {
    // What a browser holds today when it once submitted a typo: the URL, never confirmed.
    localStorage.setItem(COMPANY_SIGN_IN_URL_KEY, 'https://typo.awsapps.com/start')
    withOrgDefault()
    await openSsoForm()
    expect(screen.getByLabelText('Company sign-in URL')).toHaveValue(ORG_DEFAULT.start_url)
    expect(screen.getByTestId('kas-login-sso-prefilled')).toBeInTheDocument()
  })

  const PORTAL = "Use your company's AWS access portal URL, which looks like https://your-company.awsapps.com/start."
  const REGION = 'AWS Region (optional)'
  const START_URL = 'Company sign-in URL'
  // [status, code, reason, headline, message under it, fields marked invalid]
  it.each([
    [400, 'invalid_region', '', 'Check the AWS Region. A Region name looks like us-east-1.', 'Not a valid AWS region name.', [REGION]],
    [400, 'region_not_served', '', 'Enter another AWS Region, or clear the field.', "Kiro isn't available in this AWS Region.", [REGION]],
    [400, 'invalid_start_url', 'characters', 'Check the company sign-in URL.', `The URL contains a space or a symbol that is not allowed. ${PORTAL}`, [START_URL]],
    [400, 'invalid_start_url', 'not_a_url', 'Check the company sign-in URL.', `That does not look like a web address. ${PORTAL}`, [START_URL]],
    [400, 'invalid_start_url', 'not_https', 'Check the company sign-in URL.', `The URL must begin with https://. ${PORTAL}`, [START_URL]],
    [400, 'invalid_start_url', 'credentials', 'Check the company sign-in URL.', `The URL must not include a user name or password. ${PORTAL}`, [START_URL]],
    [400, 'invalid_start_url', 'port', 'Check the company sign-in URL.', `The URL must not include a port number (a colon and digits after the site name). ${PORTAL}`, [START_URL]],
    [400, 'invalid_start_url', 'hostname', 'Check the company sign-in URL.', `That does not look like a web address. ${PORTAL}`, [START_URL]],
    [400, 'invalid_start_url', 'aws_rejected', 'Check the company sign-in URL.', `AWS did not accept this URL. ${PORTAL}`, [START_URL]],
    [400, 'invalid_start_url', 'region_not_served', 'Check the company sign-in URL.', "Kiro isn't available in this URL's AWS Region.", [START_URL]],
    // A reason this build has no sentence for keeps the gateway's own text.
    [400, 'invalid_start_url', 'a_future_rule', 'Check the company sign-in URL.', 'gateway detail (AWS: Invalid request)', [START_URL]],
    [
      400,
      'start_url_or_region_rejected',
      '',
      'Check the company sign-in URL and the AWS Region.',
      "AWS found no Identity Center for this URL in this Region. Check the URL for a typo; if it is right, set Region to the Region your company's Identity Center is in.",
      [START_URL, REGION],
    ],
    [400, 'organization_blocked', '', 'Sign-in failed', "Your organization's security settings are blocking Kiro. If you're not on your organization's network or VPN, connect and try again. If that doesn't help, ask your admin to allow Kiro.", []],
    [502, 'auth_service_unreachable', '', 'Check your connection', 'gateway detail (AWS: Invalid request)', []],
  ])('company SSO: a %i %s (%s) begin error names the field to fix, in the catalog\'s words', async (status, code, reason, headline, message, fields) => {
    const detail = 'gateway detail (AWS: Invalid request)'
    kasLoginBeginDevice.mockRejectedValueOnce(
      new ApiError(status, detail, JSON.stringify({ error: detail, code, ...(reason ? { reason } : {}) })),
    )
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }))
    await screen.findByTestId('kas-login-sso-form')
    fireEvent.change(screen.getByLabelText(START_URL), {
      target: { value: 'https://acme.awsapps.com/strat' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(headline)
    expect(alert).toHaveTextContent(message)
    if (code === 'region_not_served') expect(alert).not.toHaveTextContent('looks like us-east-1')
    // A sentence from the catalog replaces the gateway's English and AWS's raw answer.
    if (message !== detail) expect(alert).not.toHaveTextContent('(AWS:')
    if (code !== 'auth_service_unreachable') expect(alert).not.toHaveTextContent('Check your connection')
    // Only the named fields are invalid, and they point at the error that says why.
    for (const label of [START_URL, REGION]) {
      const input = screen.getByLabelText(label)
      if (fields.includes(label)) {
        expect(input).toHaveAttribute('aria-invalid', 'true')
        expect(input).toHaveAttribute('aria-describedby', alert.id)
      } else {
        expect(input).not.toHaveAttribute('aria-invalid')
        expect(input).not.toHaveAttribute('aria-describedby')
      }
    }
  })

  it('company SSO in the card: the hand-off of a translated refusal still carries its report', async () => {
    const detail = 'Start URL must use https. Use the portal URL.'
    // The transport pins its structured report to the rejection, as the api client does.
    kasLoginBeginDevice.mockRejectedValueOnce(
      attachReport(
        new ApiError(400, detail, JSON.stringify({ error: detail, code: 'invalid_start_url', reason: 'not_https' })),
        { id: 'sso-report', at: 1, source: 'api', message: detail, status: 400, code: 'invalid_start_url' },
      ),
    )
    vi.mocked(sendErrorToChat).mockClear()
    renderWithProviders(<KasLoginEmbedded renderAuthenticated={() => null} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }))
    fireEvent.change(await screen.findByLabelText(START_URL), { target: { value: 'http://acme.awsapps.com/start' } })
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(`The URL must begin with https://. ${PORTAL}`)
    // Closing the form leaves the refusal up and offers the agent.
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    fireEvent.click(within(screen.getByRole('alert')).getByRole('button', { name: 'Ask the agent' }))
    expect(sendErrorToChat).toHaveBeenCalledTimes(1)
    const prompt = vi.mocked(sendErrorToChat).mock.calls[0][0]
    expect(prompt).toContain('400')
    expect(prompt).toContain('invalid_start_url')
  })

  describe('company SSO in German', () => {
    afterEach(async () => {
      await act(async () => { await i18next.changeLanguage('en') })
    })

    it.each([
      [
        'invalid_start_url',
        'aws_rejected',
        'Prüfe die Anmelde-URL deiner Firma.',
        'AWS hat diese URL nicht akzeptiert. Verwende die URL des AWS-Zugangsportals deiner Firma. Sie sieht so aus: https://your-company.awsapps.com/start.',
        'Anmelde-URL deiner Firma',
      ],
      [
        'invalid_region',
        '',
        'Prüfe die AWS-Region. Ein Regionsname sieht so aus: us-east-1.',
        'Das ist kein gültiger AWS-Regionsname.',
        'AWS-Region (optional)',
      ],
    ])('a %s (%s) refusal is said in German, without AWS\'s raw answer', async (code, reason, headline, message, field) => {
      await act(async () => { await i18next.changeLanguage('de') })
      const detail = 'AWS did not accept the start URL. (AWS: Invalid request)'
      kasLoginBeginDevice.mockRejectedValueOnce(
        new ApiError(400, detail, JSON.stringify({ error: detail, code, ...(reason ? { reason } : {}) })),
      )
      renderWithProviders(<KasLoginGate />)
      fireEvent.click(await screen.findByRole('button', { name: 'Firmen-SSO — ich habe eine …awsapps.com/start-URL' }))
      fireEvent.change(await screen.findByLabelText('Anmelde-URL deiner Firma'), {
        target: { value: 'https://nonexistent-portal.awsapps.com/start' },
      })
      fireEvent.click(screen.getByRole('button', { name: 'Weiter' }))
      const alert = await screen.findByRole('alert')
      expect(alert).toHaveTextContent(headline)
      expect(alert).toHaveTextContent(message)
      expect(alert).not.toHaveTextContent('(AWS:')
      expect(alert).not.toHaveTextContent('did not accept')
      expect(screen.getByLabelText(field)).toHaveAttribute('aria-invalid', 'true')
    })
  })

  // ---- loopback transport ---------------------------------------------------

  it('a flow closed while its begin is in flight cancels the late login and opens no tab', async () => {
    loopbackShape()
    let answer: (value: Awaited<ReturnType<typeof api.kasLoginBeginLoopback>>) => void = () => {}
    kasLoginBeginLoopback.mockImplementationOnce(() => new Promise(resolve => { answer = resolve }))
    const view = renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    // The begin request is in flight; the dialog closes first.
    await waitFor(() => expect(kasLoginBeginLoopback).toHaveBeenCalledWith('google'))
    view.unmount()
    await act(async () => {
      answer({
        login_id: 'lb-late',
        user_code: '',
        verification_uri_complete: 'https://app.kiro.dev/signin?state=late',
        expires_at: '2099-01-01T00:00:00Z',
        auth_url: 'https://app.kiro.dev/signin?state=late',
        port: 3128,
        reach_url: 'http://localhost:3128/reach-check',
        reach_check: 'value-1',
      })
    })
    await waitFor(() => expect(kasLoginCancel).toHaveBeenCalledWith('lb-late'))
    expect(openSpy).not.toHaveBeenCalled()
  })

  it('in card chrome the code screen opens the page by one button, copies only the link, and goes back by text', async () => {
    renderWithProviders(<KasLoginEmbedded />)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('ABCD-EFGH')
    expect(screen.getByRole('link', { name: 'Open sign-in page' })).toHaveAttribute(
      'href',
      'https://app.kiro.dev/account/device?user_code=ABCD-EFGH',
    )
    // The link itself is on screen too, as a link: a press that opens nothing
    // (desktop hand-off failed, embedded web view) still leaves a way on.
    const shown = screen.getByRole('link', { name: 'https://app.kiro.dev/account/device?user_code=ABCD-EFGH' })
    expect(shown).toHaveAttribute('href', 'https://app.kiro.dev/account/device?user_code=ABCD-EFGH')
    expect(shown).toHaveAttribute('target', '_blank')
    // With no host drawing them, the screen keeps its heading and hint.
    expect(screen.getByRole('heading', { name: 'Finish in your browser' })).toBeInTheDocument()
    expect(screen.getByTestId('kas-login-code-heading')).toHaveTextContent('Check the page shows this code')
    // The code is compared by eye, never typed: Copy link, no copy-code control.
    expect(screen.getByRole('button', { name: 'Copy link' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Copy code' })).toBeNull()
    expect(screen.getByTestId('kas-login-code-expiry')).toHaveTextContent('Waiting… code expires')
    // The back control returns to the choices.
    fireEvent.click(screen.getByRole('button', { name: 'Use another way' }))
    expect(await screen.findByRole('button', { name: 'Continue with Google' })).toBeInTheDocument()
  })

  it.each([
    ['the dialog (host header says "Sign in to Kiro")', false, true],
    ['Settings (host draws the step heading itself)', true, false],
  ])('hosted in %s, the one code screen hands its back to the host and draws its heading only when the host does not', async (_label, ownsHeading, headingShown) => {
    const set = vi.fn()
    renderWithProviders(
      <SignInBackContext.Provider value={{ set, ownsHeading }}>
        <KasLoginEmbedded />
      </SignInBackContext.Provider>,
    )
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    await screen.findByTestId('kas-login-user-code')
    expect(screen.queryByRole('heading', { name: 'Finish in your browser' }) !== null).toBe(headingShown)
    expect(screen.queryByTestId('kas-login-code-heading') !== null).toBe(headingShown)
    // The host draws the way back, so the screen has none of its own.
    expect(screen.queryByRole('button', { name: 'Use another way' })).toBeNull()
    await waitFor(() => expect(set).toHaveBeenCalledWith(expect.objectContaining({ disabled: false })))
    // Both hosts get the same layout otherwise.
    expect(screen.getByRole('button', { name: 'Copy link' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Copy code' })).toBeNull()
  })

  it('loopback shape: Google opens the portal tab and shows the browser-wait screen', async () => {
    loopbackShape()
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    expect(
      await screen.findByRole('heading', { name: 'Waiting for your browser' }),
    ).toBeInTheDocument()
    expect(kasLoginBeginLoopback).toHaveBeenCalledWith('google')
    expect(kasLoginBeginDevice).not.toHaveBeenCalled()
    expect(openSpy).toHaveBeenCalledWith(
      'https://app.kiro.dev/signin?state=s1',
      '_blank',
      'noopener,noreferrer',
    )
    // The explicit re-open button covers a blocked popup.
    fireEvent.click(screen.getByRole('button', { name: 'Open the sign-in page again' }))
    expect(openSpy).toHaveBeenCalledTimes(2)
    // The address itself is on screen too, as a link: an open the blocker or
    // the desktop hand-off swallowed still leaves a way on.
    expect(screen.getByRole('link', { name: 'https://app.kiro.dev/signin?state=s1' })).toHaveAttribute(
      'href',
      'https://app.kiro.dev/signin?state=s1',
    )
  })

  it('after 30 s the browser wait says the sign-in is not finished, and Start over begins it again', async () => {
    loopbackShape()
    // Installed before the render: the 30 s timer is armed when the wait screen
    // mounts. shouldAdvanceTime keeps findBy/waitFor running on the fake clock.
    vi.useFakeTimers({ shouldAdvanceTime: true })
    onTestFinished(() => {
      vi.useRealTimers()
    })
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    await screen.findByRole('heading', { name: 'Waiting for your browser' })
    expect(screen.queryByTestId('kas-login-loopback-slow')).not.toBeInTheDocument()

    await act(() => vi.advanceTimersByTimeAsync(30_000))
    const notice = await screen.findByTestId('kas-login-loopback-slow')
    expect(notice).toHaveTextContent("The sign-in hasn't finished yet")
    kasLoginBeginLoopback.mockResolvedValueOnce({
      login_id: 'lb-2',
      user_code: '',
      verification_uri_complete: 'https://app.kiro.dev/signin?state=s2',
      expires_at: '2099-01-01T00:00:00Z',
      auth_url: 'https://app.kiro.dev/signin?state=s2',
      port: 3128,
      reach_url: 'http://localhost:3128/reach-check',
      reach_check: 'value-1',
    })
    fireEvent.click(within(notice).getByRole('button', { name: 'Start over' }))

    // The old listener is released before the new one starts, then the new
    // attempt's tab opens for the same provider and its wait starts afresh.
    await waitFor(() => expect(openSpy).toHaveBeenCalledWith(
      'https://app.kiro.dev/signin?state=s2',
      '_blank',
      'noopener,noreferrer',
    ))
    expect(kasLoginBeginLoopback).toHaveBeenCalledTimes(2)
    expect(kasLoginBeginLoopback).toHaveBeenLastCalledWith('google')
    expect(kasLoginCancel).toHaveBeenCalledWith('lb-1')
    expect(kasLoginCancel.mock.invocationCallOrder[0]).toBeLessThan(
      kasLoginBeginLoopback.mock.invocationCallOrder[1],
    )
    // Waited as one state: the old wait screen can still be committed when the
    // new tab opens, and the new one replaces it a render later.
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Waiting for your browser' })).toBeInTheDocument()
      expect(screen.queryByTestId('kas-login-loopback-slow')).not.toBeInTheDocument()
    })
    expect(kasLoginBeginDevice).not.toHaveBeenCalled()
  })

  it('loopback shape: Builder ID opens the AWS page and waits for the browser', async () => {
    loopbackShape()
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with AWS Builder ID' }))
    expect(await screen.findByRole('heading', { name: 'Waiting for your browser' })).toBeInTheDocument()
    expect(screen.getByText('Signing in with AWS Builder ID')).toBeInTheDocument()
    expect(kasLoginBeginLoopback).toHaveBeenCalledWith('builder_id')
    expect(openSpy).toHaveBeenCalledTimes(1)
    // The person's own way to the code.
    fireEvent.click(screen.getByRole('button', { name: 'Use a code instead' }))
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('ABCD-EFGH')
    expect(kasLoginBeginDevice).toHaveBeenCalledWith('builder_id', undefined)
  })

  it.each(['Google', 'GitHub', 'AWS Builder ID'])('a sign-out while %s was starting stops it: no code, and it is said', async name => {
    loopbackShape()
    kasLoginBeginLoopback.mockRejectedValueOnce(
      new ApiError(409, 'Signed out while the sign-in was starting.', JSON.stringify({ error: 'x', code: 'signed_out_during_login' })),
    )
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: `Continue with ${name}` }))
    expect(await screen.findByText('Signed out while the sign-in was starting.')).toBeInTheDocument()
    expect(kasLoginBeginDevice).not.toHaveBeenCalled()
    expect(openSpy).not.toHaveBeenCalled()
  })

  it('loopback begin answering loopback_unavailable falls straight back to the device flow', async () => {
    loopbackShape()
    kasLoginBeginLoopback.mockRejectedValueOnce(
      new ApiError(409, 'Loopback sign-in is not available here.', JSON.stringify({ error: 'x', code: 'loopback_unavailable' })),
    )
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('ABCD-EFGH')
    expect(kasLoginBeginDevice).toHaveBeenCalledWith('github', undefined)
    // The switch is explained, and the 409 is never shown as an error.
    expect(screen.getByTestId('kas-login-fell-back')).toHaveTextContent(
      "The sign-in couldn't come back to this computer directly. Sign in with the code below instead.",
    )
    expect(screen.queryByText(/loopback_unavailable/)).not.toBeInTheDocument()
  })

  it.each([['Google', 'google'], ['GitHub', 'github'], ['AWS Builder ID', 'builder_id']])('%s on a browser that cannot reach the gateway gets the code at once: no tab, no extra line', async (name, provider) => {
    loopbackShape()
    vi.mocked(browserReaches).mockResolvedValueOnce(false)
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: `Continue with ${name}` }))
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('ABCD-EFGH')
    expect(kasLoginBeginDevice).toHaveBeenCalledWith(provider, undefined)
    expect(kasLoginCancel).toHaveBeenCalledWith('lb-1')
    expect(openSpy).not.toHaveBeenCalled()
    expect(screen.queryByTestId('kas-login-fell-back')).toBeNull()
  })

  it('loopback timeout degrades to the device flow for the same provider', async () => {
    loopbackShape()
    kasLoginPoll.mockResolvedValue({ status: 'expired', code: 'loopback_timeout' })
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    // Not the expired-code problem screen: the code screen, with the reason.
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('ABCD-EFGH')
    expect(screen.getByTestId('kas-login-fell-back')).toHaveTextContent(
      "The sign-in couldn't come back to this computer directly. Sign in with the code below instead.",
    )
    // Nothing failed, so the line stays status, not an alert.
    expect(screen.getByTestId('kas-login-fell-back')).toHaveAttribute('role', 'status')
    expect(kasLoginBeginDevice).toHaveBeenCalledWith('google', undefined)
    expect(screen.queryByText('The code expired')).not.toBeInTheDocument()
  })

  it.each([
    ['loopback_wrong_address', "The sign-in came back to an address this computer doesn't handle. Sign in with the code below instead."],
    ['loopback_exchange_failed', "The sign-in service couldn't finish signing you in. Sign in with the code below instead."],
    ['loopback_failed', "The sign-in didn't finish in the browser. Sign in with the code below instead."],
  ])('a loopback failure %s still switches to a code and says why, not that the browser never came back', async (code, line) => {
    loopbackShape()
    kasLoginPoll.mockResolvedValueOnce({ status: 'error', code, error: 'x' })
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('ABCD-EFGH')
    expect(kasLoginBeginDevice).toHaveBeenCalledWith('google', undefined)
    expect(screen.getByTestId('kas-login-fell-back')).toHaveTextContent(line)
    // A failure, so the line is the shared error notice, announced as an alert.
    expect(screen.getByTestId('kas-login-fell-back')).toHaveAttribute('role', 'alert')
  })

  it.each([
    ['failed', { status: 'error', code: 'loopback_failed', error: 'AWS sign-in cannot open here: bad start URL', aws_choice: true }],
    ['timed out', { status: 'expired', code: 'loopback_timeout', aws_choice: true }],
  ] as const)('an AWS account picked on the Kiro page that %s gets the problem screen, not a Google code', async (_how, answer) => {
    loopbackShape()
    kasLoginPoll.mockResolvedValue(answer)
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    expect(await screen.findByRole('button', { name: 'Start over' })).toBeInTheDocument()
    if ('error' in answer) expect(screen.getByText(answer.error, { exact: false })).toBeInTheDocument()
    expect(kasLoginBeginDevice).not.toHaveBeenCalled()
    expect(screen.queryByTestId('kas-login-user-code')).toBeNull()
    expect(screen.queryByText('The code expired')).not.toBeInTheDocument()
  })

  it.each([
    ['loopback_exchange_failed', { status: 'error', code: 'loopback_exchange_failed', error: 'x' }, "The sign-in service couldn't finish signing you in. Sign in with the code below instead.", 'alert'],
    ['loopback_timeout', { status: 'expired', code: 'loopback_timeout' }, "The sign-in couldn't come back to this computer directly. Sign in with the code below instead.", 'status'],
  ] as const)('in card chrome a loopback that ends in %s says why on the code screen too', async (_code, answer, line, role) => {
    loopbackShape()
    kasLoginPoll.mockResolvedValueOnce(answer)
    renderWithProviders(<KasLoginEmbedded />)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('ABCD-EFGH')
    expect(screen.getByTestId('kas-login-fell-back')).toHaveTextContent(line)
    expect(screen.getByTestId('kas-login-fell-back')).toHaveAttribute('role', role)
  })

  it.each([
    ['gate', KasLoginGate],
    ['card', KasLoginEmbedded],
  ] as const)('a refused account gets a code with a link to Support beside it (%s)', async (_chrome, Flow) => {
    loopbackShape()
    kasLoginPoll.mockResolvedValueOnce({ status: 'error', code: 'account_refused' })
    renderWithProviders(<Flow />)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with GitHub' }))
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('ABCD-EFGH')
    expect(kasLoginBeginDevice).toHaveBeenCalledWith('github', undefined)
    expect(screen.getByTestId('kas-login-fell-back')).toHaveTextContent("Kiro couldn't sign in with this account. Try the code below, or contact Support.")
    expect(screen.getByRole('link', { name: 'https://support.aws.amazon.com/#/contacts/kiro' })).toBeInTheDocument()
  })

  it('"Use a code instead" cancels the listener and starts the device flow', async () => {
    loopbackShape()
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Use a code instead' }))
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('ABCD-EFGH')
    expect(screen.getByTestId('kas-login-fell-back')).toHaveTextContent(
      "The sign-in couldn't come back to this computer directly. Sign in with the code below instead.",
    )
    expect(kasLoginCancel).toHaveBeenCalledWith('lb-1')
    expect(kasLoginBeginDevice).toHaveBeenCalledWith('google', undefined)
    // Cancel settles (and status is re-read) BEFORE another login starts, so a
    // credential that landed under the click can never be shadowed by a second one.
    expect(kasLoginCancel.mock.invocationCallOrder[0]).toBeLessThan(
      kasLoginBeginDevice.mock.invocationCallOrder[0],
    )
  })

  it('"Use a code instead" after the redirect already landed signs in instead of restarting', async () => {
    loopbackShape()
    // The production QueryClient never lets queries go stale on their own
    // (freshness comes from server push), so the status re-read after cancel
    // must force a network fetch or it would see the cached signed-out state.
    renderWithProviders(
      <KasLoginGate>
        <div data-testid="app-root" />
      </KasLoginGate>,
      { queryDefaults: { staleTime: Infinity } },
    )
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    await screen.findByRole('button', { name: 'Use a code instead' })
    // The portal redirect completes and the gateway persists the token while the
    // user is reaching for the code button: the status re-read after cancel sees it.
    kasLoginStatus.mockResolvedValue({
      authenticated: true,
      provider: 'Google',
      identity: 'social',
      transport: 'loopback',
    })
    fireEvent.click(screen.getByRole('button', { name: 'Use a code instead' }))
    expect(await screen.findByTestId('app-root')).toBeInTheDocument()
    expect(kasLoginCancel).toHaveBeenCalledWith('lb-1')
    expect(kasLoginBeginDevice).not.toHaveBeenCalled()
  })

  it('keeps the waiting screen up with its buttons disabled until the cancel settles', async () => {
    loopbackShape()
    // Hold the cancel open so the settling window is observable.
    let releaseCancel: () => void = () => undefined
    kasLoginCancel.mockImplementationOnce(
      () => new Promise((resolve) => (releaseCancel = () => resolve({ ok: true }))),
    )
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    const useCode = await screen.findByRole('button', { name: 'Use a code instead' })
    fireEvent.click(useCode)
    // Still on the waiting screen, every way off it disabled; a repeat click
    // is inert, so no second login can race the one being unwound.
    expect(useCode).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Use a different sign-in' })).toBeDisabled()
    fireEvent.click(useCode)
    expect(kasLoginCancel).toHaveBeenCalledTimes(1)
    expect(kasLoginBeginDevice).not.toHaveBeenCalled()
    releaseCancel()
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('ABCD-EFGH')
    expect(kasLoginBeginDevice).toHaveBeenCalledTimes(1)
  })

  it('"Use a code instead" does not start a second login when the cancel itself fails', async () => {
    loopbackShape()
    // A cancel the gateway never acknowledged leaves the old listener able to
    // finish, so the user stays on its waiting screen (polling resumed) rather
    // than being offered a second login that would race it for the credential.
    kasLoginCancel.mockRejectedValueOnce(new Error('network down'))
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    const useCode = await screen.findByRole('button', { name: 'Use a code instead' })
    fireEvent.click(useCode)
    await waitFor(() => expect(kasLoginCancel).toHaveBeenCalledWith('lb-1'))
    // Still the loopback waiting screen, re-enabled for another attempt.
    await waitFor(() => expect(useCode).toBeEnabled())
    expect(screen.queryByRole('button', { name: 'Continue with Google' })).not.toBeInTheDocument()
    expect(kasLoginBeginDevice).not.toHaveBeenCalled()
  })

  // On this computer Company SSO opens the browser too; whatever ends that way, the code
  // gets the start URL and the Region the person already gave.
  async function companySsoInTheBrowser() {
    loopbackShape()
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }))
    fireEvent.change(await screen.findByLabelText('Company sign-in URL'), { target: { value: COMPANY.start_url } })
    chooseSsoRegion(COMPANY.region)
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
  }
  const COMPANY = { start_url: 'https://acme.awsapps.com/start', region: 'eu-west-1' }
  const refusedBegin = (reason: string) =>
    new ApiError(409, 'refused', JSON.stringify({ code: 'loopback_unavailable', reason }))

  it('Company SSO opens the AWS page, and "Use a code instead" keeps the URL and Region', async () => {
    await companySsoInTheBrowser()
    expect(await screen.findByRole('heading', { name: 'Waiting for your browser' })).toBeInTheDocument()
    expect(kasLoginBeginLoopback).toHaveBeenCalledWith('idc', COMPANY)
    expect(openSpy).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByRole('button', { name: 'Use a code instead' }))
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('ABCD-EFGH')
    expect(kasLoginBeginDevice).toHaveBeenCalledWith('idc', COMPANY)
  })

  it.each([
    ['a refusal on the AWS page', () => kasLoginPoll.mockResolvedValueOnce({ status: 'error', code: 'loopback_failed' }), true],
    ['a failed profile lookup', () => kasLoginPoll.mockResolvedValueOnce({ status: 'error', code: 'profile_lookup_failed', refusal: { status: 403 } }), true],
    ['a rate-limited profile lookup', () => kasLoginPoll.mockResolvedValueOnce({ status: 'error', code: 'profile_lookup_throttled', refusal: { status: 429 } }), true],
    ['a begin AWS did not take', () => kasLoginBeginLoopback.mockRejectedValueOnce(refusedBegin('')), true],
    ['a start URL that always takes a code', () => kasLoginBeginLoopback.mockRejectedValueOnce(refusedBegin('code_only')), false],
    ['a browser on another computer', () => vi.mocked(browserReaches).mockResolvedValueOnce(false), false],
  ])('Company SSO: %s gets a code for the same URL and Region', async (_what, arrange, explained) => {
    arrange()
    await companySsoInTheBrowser()
    expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('ABCD-EFGH')
    expect(kasLoginBeginDevice).toHaveBeenCalledWith('idc', COMPANY)
    expect(screen.queryByTestId('kas-login-fell-back') !== null).toBe(explained)
  })

  it('Company SSO that the organization blocks at the start says so, and starts no code', async () => {
    kasLoginBeginLoopback.mockRejectedValueOnce(
      new ApiError(400, 'refused', JSON.stringify({ error: 'x', code: 'organization_blocked' })),
    )
    await companySsoInTheBrowser()
    expect(await screen.findByText(/^Your organization's security settings are blocking Kiro\./)).toBeInTheDocument()
    expect(kasLoginBeginDevice).not.toHaveBeenCalled()
    expect(openSpy).not.toHaveBeenCalled()
  })

  it.each(['no_kiro_profile', 'organization_blocked'])(
    'Company SSO in the browser that ends in %s starts no code',
    async code => {
      kasLoginPoll.mockResolvedValue({ status: 'error', code })
      await companySsoInTheBrowser()
      expect(await screen.findByTestId('kas-login-problem-detail')).toBeInTheDocument()
      expect(kasLoginBeginDevice).not.toHaveBeenCalled()
    },
  )

  it('Company SSO in the browser whose profile pick came too late starts over, not a code', async () => {
    kasLoginPoll.mockResolvedValue({ status: 'expired', code: 'profile_choice_expired' })
    await companySsoInTheBrowser()
    expect(await screen.findByText('The code expired')).toBeInTheDocument()
    expect(kasLoginBeginDevice).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Start over' }))
    await waitFor(() => expect(kasLoginBeginLoopback).toHaveBeenCalledTimes(2))
    expect(kasLoginBeginLoopback).toHaveBeenLastCalledWith('idc', COMPANY)
  })

  it('a loopback token-store failure is a real dead end, not a fallback', async () => {
    loopbackShape()
    kasLoginPoll.mockResolvedValue({ status: 'error', code: 'token_store_failed' })
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    expect(
      await screen.findByRole('heading', { name: 'Something went wrong while waiting for approval' }),
    ).toBeInTheDocument()
    expect(screen.getByText('Sign-in failed')).toBeInTheDocument()
    expect(kasLoginBeginDevice).not.toHaveBeenCalled()
  })

  async function companySsoPollAnswers(code: string, refusal?: { status: number; type?: string }) {
    kasLoginPoll.mockResolvedValue({ status: 'error', code, ...(refusal ? { refusal } : {}) })
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }))
    fireEvent.change(await screen.findByLabelText('Company sign-in URL'), {
      target: { value: 'https://acme.awsapps.com/start' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
  }

  // A coded failure: one "Sign-in failed" headline, and the sentence announced
  // once, inside the shared error notice.
  async function expectCodedProblem(sentence: string) {
    expect(await screen.findByRole('heading', { level: 1, name: 'Sign-in failed' })).toBeInTheDocument()
    const notice = screen.getByTestId('kas-login-problem-detail')
    expect(notice).toHaveAttribute('role', 'alert')
    expect(within(notice).getByText(sentence)).toBeInTheDocument()
    expect(screen.getAllByText('Sign-in failed')).toHaveLength(1)
    expect(screen.getAllByText(sentence)).toHaveLength(1)
  }

  it('tells a company sign-in with no Kiro profile to ask the administrator', async () => {
    await companySsoPollAnswers('no_kiro_profile')
    await expectCodedProblem(
      "Ask your administrator to give this sign-in a Kiro profile. Without one, it can't run chats.",
    )
    // The provider list stays one click away for switching method.
    fireEvent.click(screen.getByRole('button', { name: 'Use a different sign-in' }))
    expect(
      await screen.findByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }),
    ).toBeInTheDocument()
  })

  it.each([
    ['takes only codes', 'device', "You couldn't sign in because your organization turned off sign-in with a code. Ask your admin to turn it on."],
    ['was opened from another computer', 'loopback', "You couldn't sign in because your organization turned off sign-in with a code. If Kiro Crew runs on a computer with a browser, open it there and sign in. Otherwise, ask your admin to turn it on."],
  ])('says the organization turned codes off, and where to sign in only if that can work: Kiro Crew %s', async (_label, transport, sentence) => {
    if (transport === 'loopback') loopbackShape()
    if (transport === 'loopback') kasLoginBeginLoopback.mockRejectedValueOnce(new ApiError(409, 'busy', JSON.stringify({ code: 'loopback_unavailable' })))
    await companySsoPollAnswers('device_code_sign_in_off')
    await expectCodedProblem(sentence)
  })

  it('tells a company sign-in its organization blocks to ask the admin to allow Kiro', async () => {
    await companySsoPollAnswers('organization_blocked')
    await expectCodedProblem("Your organization's security settings are blocking Kiro. If you're not on your organization's network or VPN, connect and try again. If that doesn't help, ask your admin to allow Kiro.")
  })

  it('a failed profile lookup offers Start over and never says there is no profile', async () => {
    await companySsoPollAnswers('profile_lookup_failed')
    await expectCodedProblem("We couldn't look up your Kiro profile. Start over to try again.")
    expect(screen.queryByText(/no Kiro profile/)).not.toBeInTheDocument()
    // Start over tries the same company sign-in again, start URL included.
    fireEvent.click(screen.getByRole('button', { name: 'Start over' }))
    await waitFor(() => expect(kasLoginBeginDevice).toHaveBeenCalledTimes(2))
    expect(kasLoginBeginDevice).toHaveBeenLastCalledWith('idc', {
      start_url: 'https://acme.awsapps.com/start',
    })
  })

  it.each([
    ['profile_lookup_throttled', { status: 400, type: 'ThrottlingException' }],
    ['profile_lookup_throttled', { status: 429 }],
  ])(
    'a rate-limited lookup (%s, %o) says what Kiro answered, that the account is fine, and offers Try again',
    async (code, refusal) => {
      await companySsoPollAnswers(code, refusal)
      expect(
        await screen.findByRole('heading', { level: 1, name: 'Kiro answered: too many requests' }),
      ).toBeInTheDocument()
      const notice = screen.getByTestId('kas-login-problem-detail')
      expect(notice).toHaveAttribute('role', 'alert')
      expect(within(notice).getByText('Nothing is wrong with your account. Try again later.')).toBeInTheDocument()
      expect(within(notice).queryByText(i18next.t('components.kasLogin.profile_lookup_unfinished_body'))).toBeNull()
      const line = within(notice).getByTestId('kas-login-problem-refusal').textContent ?? ''
      expect(line).toContain(String(refusal.status))
      expect(screen.queryByRole('button', { name: 'Start over' })).not.toBeInTheDocument()
      fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
      await waitFor(() => expect(kasLoginBeginDevice).toHaveBeenCalledTimes(2))
    },
  )

  it.each([
    ['profile_lookup_failed', { status: 400, type: 'AccessDeniedException' }, 'profile_lookup_refused_title'],
    ['profile_lookup_failed', { status: 503, type: 'InternalServerException' }, 'profile_lookup_error_title'],
    ['profile_lookup_failed', { status: 200 }, 'profile_lookup_unreadable_title'],
  ])(
    'a profile lookup Kiro answered (%s, %o) has its own headline, the shared sentence and the answer line',
    async (code, refusal, titleKey) => {
      await companySsoPollAnswers(code, refusal)
      const headline = i18next.t(`components.kasLogin.${titleKey}`)
      const sentence = i18next.t('components.kasLogin.profile_lookup_unfinished_body')
      expect(await screen.findByRole('heading', { level: 1, name: headline })).toBeInTheDocument()
      expect(screen.queryByText(i18next.t('components.kasLogin.sign_in_failed'))).not.toBeInTheDocument()
      const notice = screen.getByTestId('kas-login-problem-detail')
      expect(notice).toHaveAttribute('role', 'alert')
      expect(within(notice).getByText(sentence)).toBeInTheDocument()
      // The answer line sits inside the notice, so it is part of what is announced.
      const line = within(notice).getByTestId('kas-login-problem-refusal').textContent ?? ''
      expect(line).toContain(String(refusal.status))
      if ('type' in refusal) expect(line).toContain(refusal.type)
      else expect(line).not.toMatch(/Exception|undefined/)
      fireEvent.click(screen.getByRole('button', { name: 'Start over' }))
      await waitFor(() => expect(kasLoginBeginDevice).toHaveBeenCalledTimes(2))
    },
  )

  it('a rate-limited lookup with no answer to show keeps its headline and shows no answer line', async () => {
    await companySsoPollAnswers('profile_lookup_throttled')
    const headline = i18next.t('components.kasLogin.profile_lookup_throttled_title')
    expect(await screen.findByRole('heading', { level: 1, name: headline })).toBeInTheDocument()
    expect(screen.queryByTestId('kas-login-problem-refusal')).not.toBeInTheDocument()
  })

  it('in the card, handing a refused lookup to the agent carries the code, the status and the type', async () => {
    kasLoginPoll.mockResolvedValue({
      status: 'error',
      code: 'profile_lookup_failed',
      refusal: { status: 400, type: 'AccessDeniedException' },
    })
    vi.mocked(sendErrorToChat).mockClear()
    renderWithProviders(<KasLoginEmbedded renderAuthenticated={() => null} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Company SSO — I have an …awsapps.com/start URL' }))
    fireEvent.change(await screen.findByLabelText(START_URL), {
      target: { value: 'https://acme.awsapps.com/start' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    const notice = await screen.findByTestId('kas-login-problem-detail')
    fireEvent.click(within(notice).getByRole('button', { name: 'Ask the agent' }))
    expect(sendErrorToChat).toHaveBeenCalledTimes(1)
    const prompt = vi.mocked(sendErrorToChat).mock.calls[0][0]
    expect(prompt).toContain('profile_lookup_failed')
    expect(prompt).toContain('400')
    expect(prompt).toContain('AccessDeniedException')
  })

  it('a poll the gateway never answered says the connection dropped, not "Failed to fetch"', async () => {
    kasLoginPoll.mockRejectedValue(new TypeError('Failed to fetch'))
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    await expectCodedProblem(
      'We lost the connection to Kiro Crew, which may have restarted. Start over to sign in again.',
    )
    expect(screen.queryByText('Failed to fetch')).not.toBeInTheDocument()
  })

  it('a poll the gateway answered with a coded 502 keeps its own text', async () => {
    kasLoginPoll.mockRejectedValue(
      new ApiError(
        502,
        'Kiro auth service is unreachable.',
        '{"error": "Kiro auth service is unreachable.", "code": "auth_service_unreachable"}',
      ),
    )
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    expect(
      await screen.findByRole('heading', { name: 'Something went wrong while waiting for approval' }),
    ).toBeInTheDocument()
    expect(screen.getByTestId('kas-login-problem-detail')).toHaveTextContent('Kiro auth service is unreachable.')
  })

  it.each(['begin', 'poll'])('a proxy Kiro Crew cannot use is named by a failed %s', async step => {
    const detail = 'gateway detail'
    const refused = new ApiError(
      502,
      detail,
      JSON.stringify({ error: detail, code: 'proxy_unsupported', proxy: 'socks5://proxy.example:1080' }),
    )
    if (step === 'begin') kasLoginBeginDevice.mockRejectedValueOnce(refused)
    else kasLoginPoll.mockRejectedValue(refused)
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    const notice = await screen.findByTestId(step === 'begin' ? 'kas-login-begin-error' : 'kas-login-problem-detail')
    expect(notice).toHaveTextContent(
      "Set an HTTP or HTTPS proxy, then try again. Kiro Crew can't use socks5://proxy.example:1080.",
    )
    expect(notice).not.toHaveTextContent('Check your connection')
    if (step === 'begin') expect(notice).toHaveTextContent('Could not start the sign-in')
    expect(notice).not.toHaveTextContent(detail)
  })

  it('a proxy whose address the gateway could not read still gets the step, not the gateway text', async () => {
    const body = JSON.stringify({ error: 'gateway detail', code: 'proxy_unsupported', proxy: '' })
    kasLoginBeginDevice.mockRejectedValueOnce(new ApiError(502, 'gateway detail', body))
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
    const notice = await screen.findByTestId('kas-login-begin-error')
    expect(notice).toHaveTextContent('Set an HTTP or HTTPS proxy, then try again.')
    expect(notice).not.toHaveTextContent("can't use")
    expect(notice).not.toHaveTextContent('gateway detail')
  })

  it('a dashboard not served from loopback uses the device flow even on a loopback shape', async () => {
    loopbackShape()
    const original = window.location
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: { ...original, hostname: 'crew.tail1234.ts.net' },
    })
    try {
      renderWithProviders(<KasLoginGate />)
      fireEvent.click(await screen.findByRole('button', { name: 'Continue with Google' }))
      expect(await screen.findByTestId('kas-login-user-code')).toHaveTextContent('ABCD-EFGH')
      expect(kasLoginBeginLoopback).not.toHaveBeenCalled()
      // Not a fallback — the device flow was the intended transport here.
      expect(screen.queryByTestId('kas-login-fell-back')).not.toBeInTheDocument()
    } finally {
      Object.defineProperty(window, 'location', { configurable: true, value: original })
    }
  })

  const LOOKUP_BY_CODE = 'Work email or Kiro start URL'
  const COMPANY_CODE = {
    login_id: 'wa-1', user_code: 'WORK-CODE', verification_uri_complete: 'https://idp.example.com/activate',
    expires_at: '2099-01-01T00:00:00Z',
  }

  async function openWorkAccountForm() {
    fireEvent.click(await screen.findByRole('button', { name: 'Work account — sign in with my work email' }))
    return screen.findByTestId('kas-login-org-form', {}, { timeout: CHUNK_SETTLE_TIMEOUT_MS })
  }

  it('signs a Work account in with a code where the browser cannot come back, and asks for the email first', async () => {
    kasLoginBeginDevice.mockResolvedValue(COMPANY_CODE)
    kasLoginPoll.mockResolvedValue({ status: 'pending' })
    renderWithProviders(<KasLoginGate />)
    const form = await openWorkAccountForm()
    // The browser is elsewhere, so nothing says to use one on this computer.
    expect(within(form).queryByText('Finish the sign-in in a browser on this computer.')).toBeNull()
    expect(within(form).getByRole('button', { name: 'Continue' })).toBeDisabled()
    expect(within(form).getByLabelText(LOOKUP_BY_CODE)).toBeRequired()
    expect(within(form).getByLabelText(LOOKUP_BY_CODE)).toHaveAccessibleDescription(/https:\/\/kiro\.dev\/start\/K-/)
    fireEvent.submit(form)
    expect(kasLoginBeginDevice).not.toHaveBeenCalled()
    fireEvent.change(within(form).getByLabelText(LOOKUP_BY_CODE), { target: { value: 'me@example.com' } })
    fireEvent.submit(form)
    expect(await screen.findByText('WORK-CODE')).toBeInTheDocument()
    expect(kasLoginBeginDevice).toHaveBeenCalledWith('external_idp', { external_idp_domain: 'me@example.com' })
    expect(kasLoginBeginLoopback).not.toHaveBeenCalled()
  })

  it.each([
    ['invalid_external_idp', 'Enter your work email, or a Kiro start URL like https://kiro.dev/start/K-…'],
    ['organization_not_found', "Kiro couldn't find your organization. Check your work email or start URL, and the Region if you entered one."],
    ['organization_lookup_failed', "Kiro couldn't look up your organization. Try again in a minute."],
    ['work_account_code_not_offered', "Your company's sign-in service doesn't offer sign-in with a code. Choose another way to sign in."],
    ['work_account_code_not_enabled', "Your company's sign-in service doesn't let Kiro sign in with a code. Ask your admin to turn on device code sign-in for the Kiro app. In Microsoft Entra, this setting is called \"Allow public client flows\"."],
  ])('says why a Work account code did not start (%s), and keeps the form', async (code, sentence) => {
    kasLoginBeginDevice.mockRejectedValue(new ApiError(400, 'gateway sentence', JSON.stringify({ code })))
    renderWithProviders(<KasLoginGate />)
    const form = await openWorkAccountForm()
    fireEvent.change(within(form).getByLabelText(LOOKUP_BY_CODE), { target: { value: 'example.com' } })
    fireEvent.submit(form)
    const notice = await screen.findByTestId('kas-login-begin-error')
    expect(notice).toHaveTextContent(sentence)
    expect(notice).not.toHaveTextContent('gateway sentence')
    expect(notice).not.toHaveTextContent('Check your connection')
    expect(screen.getByText('A start URL looks like https://kiro.dev/start/K-…')).toBeInTheDocument()
    expect(screen.getByLabelText(LOOKUP_BY_CODE)).toHaveValue('example.com')
  })

  it('names a browser on the computer of Kiro Crew when it only was opened from another one', async () => {
    loopbackShape()
    kasLoginBeginLoopback.mockRejectedValueOnce(new ApiError(409, 'busy', JSON.stringify({ code: 'loopback_unavailable' })))
    kasLoginBeginDevice.mockRejectedValue(new ApiError(400, 'gateway sentence', JSON.stringify({ code: 'work_account_code_not_offered' })))
    renderWithProviders(<KasLoginGate />)
    const form = await openWorkAccountForm()
    fireEvent.change(within(form).getByRole('textbox', { name: /^Work email/ }), { target: { value: 'example.com' } })
    fireEvent.submit(form)
    expect(await screen.findByTestId('kas-login-begin-error')).toHaveTextContent(
      "Your company's sign-in service doesn't offer sign-in with a code. If Kiro Crew runs on a computer with a browser, open it there and sign in. Otherwise, choose another way to sign in.",
    )
  })

  it('says so when the company refuses the code only after it was shown', async () => {
    kasLoginBeginDevice.mockResolvedValue(COMPANY_CODE)
    kasLoginPoll.mockResolvedValue({ status: 'error', code: 'work_account_code_not_enabled' })
    renderWithProviders(<KasLoginGate />)
    const form = await openWorkAccountForm()
    fireEvent.change(within(form).getByLabelText(LOOKUP_BY_CODE), { target: { value: 'example.com' } })
    fireEvent.submit(form)
    await expectCodedProblem("Your company's sign-in service doesn't let Kiro sign in with a code. Ask your admin to turn on device code sign-in for the Kiro app. In Microsoft Entra, this setting is called \"Allow public client flows\".")
  })

  it('names the company page, and copies the code, in a card', async () => {
    kasLoginBeginDevice.mockResolvedValue(COMPANY_CODE)
    kasLoginPoll.mockResolvedValue({ status: 'pending' })
    renderWithProviders(<KasLoginEmbedded bare renderAuthenticated={() => null} />)
    const form = await openWorkAccountForm()
    fireEvent.change(within(form).getByLabelText(LOOKUP_BY_CODE), { target: { value: 'example.com' } })
    fireEvent.submit(form)
    expect(await screen.findByText("Sign in on that page. If it asks for a code, enter this one.")).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Open sign-in page' })).toHaveAttribute('href', COMPANY_CODE.verification_uri_complete)
    expect(screen.queryByText('Check the page shows this code')).toBeNull()
    expect(screen.getByTestId('kas-login-copy-code')).toBeInTheDocument()
  })

  it('organization sign-in sends a domain hint over the loopback route', async () => {
    loopbackShape()
    renderWithProviders(<KasLoginGate />)
    const choice = await screen.findByRole('button', {
      name: 'Work account — sign in with my work email',
    })
    // No caption under the Work account button, as under Builder ID and
    // Company SSO: its helper line is shown only under the form's heading.
    expect(choice).not.toHaveAccessibleDescription()
    fireEvent.click(choice)
    const form = await screen.findByTestId('kas-login-org-form', {}, { timeout: CHUNK_SETTLE_TIMEOUT_MS })
    // The form is titled with the same name the button and the stored sign-in
    // use, and the browser instruction stands on its own line.
    expect(
      screen.getByRole('form', { name: 'Work account' }),
    ).toBe(form)
    expect(
      screen.getByText("Signs in directly with your organization's identity provider, not through AWS IAM Identity Center"),
    ).toBeInTheDocument()
    expect(
      screen.getByText('Finish the sign-in in a browser on this computer.'),
    ).toBeInTheDocument()
    fireEvent.change(
      screen.getByLabelText('Work email domain or Kiro start URL (optional)'),
      { target: { value: 'example.com' } },
    )
    fireEvent.submit(form)
    expect(
      await screen.findByRole('heading', { name: 'Waiting for your browser' }),
    ).toBeInTheDocument()
    expect(kasLoginBeginLoopback).toHaveBeenCalledWith('external_idp', {
      external_idp_domain: 'example.com',
    })
    expect(kasLoginBeginDevice).not.toHaveBeenCalled()
    // There is no code to switch to for this sign-in.
    expect(screen.queryByRole('button', { name: 'Use a code instead' })).not.toBeInTheDocument()
  })

  it('organization sign-in sends a start URL and region when given', async () => {
    loopbackShape()
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(
      await screen.findByRole('button', { name: 'Work account — sign in with my work email' }),
    )
    const form = await screen.findByTestId('kas-login-org-form', {}, { timeout: CHUNK_SETTLE_TIMEOUT_MS })
    fireEvent.change(
      screen.getByLabelText('Work email domain or Kiro start URL (optional)'),
      { target: { value: ' https://kiro.dev/start/K-ABC ' } },
    )
    fireEvent.change(within(form).getByLabelText('AWS Region (optional)'), {
      target: { value: 'eu-central-1' },
    })
    fireEvent.submit(form)
    await waitFor(() =>
      expect(kasLoginBeginLoopback).toHaveBeenCalledWith('external_idp', {
        external_idp_start_url: 'https://kiro.dev/start/K-ABC',
        region: 'eu-central-1',
      }),
    )
  })

  it.each(['kiro.dev/start/K-ABC', 'KIRO.DEV/start/K-ABC'])(
    'organization sign-in sends a start URL pasted without https (%s) as a start URL, not a domain',
    async value => {
      loopbackShape()
      renderWithProviders(<KasLoginGate />)
      fireEvent.click(
        await screen.findByRole('button', { name: 'Work account — sign in with my work email' }),
      )
      const form = await screen.findByTestId('kas-login-org-form', {}, { timeout: CHUNK_SETTLE_TIMEOUT_MS })
      fireEvent.change(
        screen.getByLabelText('Work email domain or Kiro start URL (optional)'),
        { target: { value } },
      )
      fireEvent.submit(form)
      await waitFor(() =>
        expect(kasLoginBeginLoopback).toHaveBeenCalledWith('external_idp', { external_idp_start_url: value }),
      )
    },
  )

  it('organization sign-in keeps an address that starts with kiro.dev/ on the domain path', async () => {
    loopbackShape()
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(
      await screen.findByRole('button', { name: 'Work account — sign in with my work email' }),
    )
    const form = await screen.findByTestId('kas-login-org-form', {}, { timeout: CHUNK_SETTLE_TIMEOUT_MS })
    fireEvent.change(
      screen.getByLabelText('Work email domain or Kiro start URL (optional)'),
      { target: { value: 'kiro.dev/team@example.com' } },
    )
    fireEvent.submit(form)
    await waitFor(() =>
      expect(kasLoginBeginLoopback).toHaveBeenCalledWith('external_idp', {
        external_idp_domain: 'kiro.dev/team@example.com',
      }),
    )
  })

  it('organization sign-in with no lookup asks for it when no port is free', async () => {
    loopbackShape()
    kasLoginBeginLoopback.mockRejectedValueOnce(
      new ApiError(409, 'Loopback sign-in is not available here.', JSON.stringify({ error: 'x', code: 'loopback_unavailable' })),
    )
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(
      await screen.findByRole('button', { name: 'Work account — sign in with my work email' }),
    )
    fireEvent.submit(await screen.findByTestId('kas-login-org-form', {}, { timeout: CHUNK_SETTLE_TIMEOUT_MS }))
    expect(await screen.findByTestId('kas-login-begin-error')).toHaveTextContent('Enter your work email or Kiro start URL to sign in with a code.')
    expect(kasLoginBeginDevice).not.toHaveBeenCalled()
  })

  it('organization sign-in over a tunnel asks who the person works for, then signs in with a code', async () => {
    loopbackShape()
    vi.mocked(browserReaches).mockResolvedValueOnce(false)
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(
      await screen.findByRole('button', { name: 'Work account — sign in with my work email' }),
    )
    fireEvent.submit(await screen.findByTestId('kas-login-org-form', {}, { timeout: CHUNK_SETTLE_TIMEOUT_MS }))
    const notice = await screen.findByTestId('kas-login-begin-error')
    expect(notice.textContent).toBe(
      'Enter your work email or Kiro start URL to sign in with a code.',
    )
    expect(kasLoginCancel).toHaveBeenCalledWith('lb-1')
    expect(openSpy).not.toHaveBeenCalled()
    expect(kasLoginBeginDevice).not.toHaveBeenCalled()
    // The form now asks for it; with it, the same press goes straight on to the code.
    vi.mocked(browserReaches).mockResolvedValueOnce(false)
    kasLoginBeginDevice.mockResolvedValue(COMPANY_CODE)
    kasLoginPoll.mockResolvedValue({ status: 'pending' })
    fireEvent.change(screen.getByLabelText(LOOKUP_BY_CODE), { target: { value: 'example.com' } })
    fireEvent.submit(screen.getByTestId('kas-login-org-form'))
    expect(await screen.findByText('WORK-CODE')).toBeInTheDocument()
    expect(kasLoginBeginDevice).toHaveBeenCalledWith('external_idp', { external_idp_domain: 'example.com' })
    expect(openSpy).not.toHaveBeenCalled()
  })

  it('organization sign-in timeout is a failed sign-in, not a restart on the device flow', async () => {
    loopbackShape()
    kasLoginPoll.mockResolvedValue({ status: 'expired', code: 'loopback_timeout' })
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(
      await screen.findByRole('button', { name: 'Work account — sign in with my work email' }),
    )
    fireEvent.submit(await screen.findByTestId('kas-login-org-form', {}, { timeout: CHUNK_SETTLE_TIMEOUT_MS }))
    expect(await screen.findByText('Sign-in failed')).toBeInTheDocument()
    expect(screen.queryByText('The code expired')).not.toBeInTheDocument()
    expect(kasLoginBeginDevice).not.toHaveBeenCalled()
  })
})
