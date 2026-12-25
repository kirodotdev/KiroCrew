import { useQuery } from '@tanstack/react-query'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from '../test/helpers'
import KiroSignInPrompt from './KiroSignInPrompt'
import { api } from '../api/client'
import { ApiError } from '../api/apiError'

vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      kirocrewConfig: vi.fn(),
      kasBundleStatus: vi.fn(),
      kasLoginStatus: vi.fn(),
      kasLoginKiroCli: vi.fn(),
    },
  }
})

const kirocrewConfig = vi.mocked(api.kirocrewConfig)
const kasBundleStatus = vi.mocked(api.kasBundleStatus)
const kasLoginStatus = vi.mocked(api.kasLoginStatus)
const kasLoginKiroCli = vi.mocked(api.kasLoginKiroCli)

/**
 * Ceiling for a wait behind the prompt's chained reads: config, then (enabled
 * by its answer) the engine status, then (enabled by that) the sign-in status
 * the embedded flow reads. Three resolved mocks on a fresh query cache; the
 * ceiling only bounds a loaded worker.
 */
const CHAIN_TIMEOUT_MS = 5_000

const SIGNED_OUT = { authenticated: false, provider: null, identity: null, transport: 'device' }

function setup({ backend = 'kas', needs = true, moves = false, signedIn = false, keyIgnored = false, kiroCli = false, company = 'company.awsapps.com' } = {}) {
  kirocrewConfig.mockResolvedValue({ agent: { acp_backend: backend } } as never)
  kasBundleStatus.mockResolvedValue(
    {
      chat_needs_sign_in: needs,
      sign_in_moves_to_engine: moves,
      api_key_ignored: keyIgnored,
      kiro_cli_sign_in_offered: kiroCli,
      kiro_cli_sign_in_company: company,
      kiro_cli_sign_in_offer: 'offer-key-1',
    } as never,
  )
  kasLoginStatus.mockResolvedValue(
    (signedIn ? { ...SIGNED_OUT, authenticated: true, provider: 'Google', identity: 'social' } : SIGNED_OUT) as never,
  )
}

/** Renders once the engine status the prompt reads has answered, so a test can assert the prompt stayed away. */
function EngineStatusRead() {
  const { data } = useQuery({ queryKey: ['kas-bundle'], queryFn: () => api.kasBundleStatus(), enabled: false })
  return data ? <span data-testid="engine-status-read" /> : null
}

describe('KiroSignInPrompt', () => {
  beforeEach(() => {
    kirocrewConfig.mockReset()
    kasBundleStatus.mockReset()
    kasLoginStatus.mockReset()
    kasLoginKiroCli.mockReset()
  })

  it('kiro-cli keeps a sign-in it can copy: offers Use my Kiro CLI sign-in beside Sign in', async () => {
    // #59304: a phone whose browser cannot open the sign-in page still signs the
    // Crew in, with one press and no browser.
    setup({ kiroCli: true })
    kasLoginKiroCli.mockResolvedValue({ status: 'authorized' })
    renderWithProviders(<KiroSignInPrompt />)
    const use = await screen.findByTestId('kiro-cli-sign-in-use', {}, { timeout: CHAIN_TIMEOUT_MS })
    expect(use).toHaveTextContent('Use my Kiro CLI sign-in')
    expect(screen.getByTestId('kiro-cli-sign-in')).toHaveTextContent(
      'Uses your company sign-in, company.awsapps.com, from Kiro CLI (Kiro’s command-line tool) on this computer.',
    )
    expect(screen.getByTestId('kiro-sign-in-open')).toBeInTheDocument()
    fireEvent.click(use)
    await waitFor(() => expect(kasLoginKiroCli).toHaveBeenCalledTimes(1), { timeout: CHAIN_TIMEOUT_MS })
    // The press names the sign-in the strip showed, so no other one is copied.
    expect(kasLoginKiroCli).toHaveBeenCalledWith('offer-key-1')
  })

  it('an AWS Builder ID sign-in is named as one', async () => {
    setup({ kiroCli: true, company: '' })
    renderWithProviders(<KiroSignInPrompt />)
    await screen.findByTestId('kiro-cli-sign-in-use', {}, { timeout: CHAIN_TIMEOUT_MS })
    expect(screen.getByTestId('kiro-cli-sign-in')).toHaveTextContent('Uses your AWS Builder ID from Kiro CLI (Kiro’s command-line tool) on this computer.')
  })

  it('a refused copy says to use Sign in instead', async () => {
    setup({ kiroCli: true })
    kasLoginKiroCli.mockRejectedValue(
      new ApiError(409, 'not offered', JSON.stringify({ error: 'not offered', code: 'not_offered' })),
    )
    renderWithProviders(<KiroSignInPrompt />)
    fireEvent.click(await screen.findByTestId('kiro-cli-sign-in-use', {}, { timeout: CHAIN_TIMEOUT_MS }))
    expect(await screen.findByTestId('kiro-cli-sign-in-failed', {}, { timeout: CHAIN_TIMEOUT_MS })).toHaveTextContent(
      'Couldn’t use the Kiro CLI sign-in. Use Sign in instead.',
    )
  })

  it('a refused copy keeps its line when the offer goes away', async () => {
    setup({ kiroCli: true })
    kasLoginKiroCli.mockImplementation(async () => {
      // kiro-cli signed out since the offer: the re-read answers no offer.
      setup({ kiroCli: false })
      throw new ApiError(409, 'not offered', JSON.stringify({ error: 'not offered', code: 'not_offered' }))
    })
    renderWithProviders(<KiroSignInPrompt />)
    fireEvent.click(await screen.findByTestId('kiro-cli-sign-in-use', {}, { timeout: CHAIN_TIMEOUT_MS }))
    await waitFor(() => expect(screen.queryByTestId('kiro-cli-sign-in')).toBeNull(), { timeout: CHAIN_TIMEOUT_MS })
    expect(screen.getByTestId('kiro-cli-sign-in-failed')).toHaveTextContent(
      'Couldn’t use the Kiro CLI sign-in. Use Sign in instead.',
    )
  })

  it('another sign-in landed first: no failure line, the sign-in status is read again', async () => {
    setup({ kiroCli: true })
    kasLoginKiroCli.mockRejectedValue(
      new ApiError(409, 'signed in', JSON.stringify({ error: 'signed in', code: 'already_signed_in' })),
    )
    renderWithProviders(<KiroSignInPrompt />)
    const reads = kasLoginStatus.mock.calls.length
    fireEvent.click(await screen.findByTestId('kiro-cli-sign-in-use', {}, { timeout: CHAIN_TIMEOUT_MS }))
    await waitFor(() => expect(kasLoginKiroCli).toHaveBeenCalledTimes(1), { timeout: CHAIN_TIMEOUT_MS })
    await waitFor(() => expect(kasLoginStatus.mock.calls.length).toBeGreaterThan(reads), { timeout: CHAIN_TIMEOUT_MS })
    expect(screen.queryByTestId('kiro-cli-sign-in-failed')).toBeNull()
  })

  it('nothing to copy: no Kiro CLI button', async () => {
    setup()
    renderWithProviders(<KiroSignInPrompt />)
    expect(await screen.findByTestId('kiro-sign-in-prompt', {}, { timeout: CHAIN_TIMEOUT_MS })).toBeInTheDocument()
    expect(screen.queryByTestId('kiro-cli-sign-in')).toBeNull()
  })

  it('still needed: offers one Sign in button that opens the sign-in dialog', async () => {
    // The next chat runs on the built-in engine and Kiro Crew has no usable
    // sign-in: the chat would fail, so the card shows.
    setup()
    renderWithProviders(<KiroSignInPrompt />)
    // Config -> engine status: the prompt's frame.
    expect(await screen.findByTestId('kiro-sign-in-prompt', {}, { timeout: CHAIN_TIMEOUT_MS })).toBeInTheDocument()
    expect(screen.getByTestId('kiro-sign-in-prompt')).toHaveTextContent('Sign in to Kiro Crew once')
    // No KIRO_API_KEY set: nothing about a key.
    expect(screen.queryByTestId('kiro-sign-in-prompt-api-key-ignored')).toBeNull()
    // One button; the four choices live in the shared dialog it opens.
    expect(screen.queryByText('Continue with Google')).toBeNull()
    fireEvent.click(screen.getByTestId('kiro-sign-in-open'))
    // Sign-in status (the dialog's flow) answers signed out: the choices show.
    expect(await screen.findByText('Continue with Google', {}, { timeout: CHAIN_TIMEOUT_MS })).toBeInTheDocument()
    expect(screen.getByTestId('kiro-sign-in-dialog')).toBeInTheDocument()
  })

  it('a KIRO_API_KEY the engine is started without: names the setting that signs in with it', async () => {
    // The next chat runs on the built-in engine, nothing is stored here and
    // agent.kas_api_key_sign_in is off: the dialog has no way to enter a key, so
    // the strip says how to use the one that is set.
    setup({ keyIgnored: true })
    renderWithProviders(<KiroSignInPrompt />)
    const hint = await screen.findByTestId('kiro-sign-in-prompt-api-key-ignored', {}, { timeout: CHAIN_TIMEOUT_MS })
    expect(hint).toHaveTextContent(
      'KIRO_API_KEY is set, but Kiro Agent is not using it. To sign in with the key, set agent.kas_api_key_sign_in to true and restart Kiro Crew.',
    )
    // The sign-in stays offered beside it.
    expect(screen.getByTestId('kiro-sign-in-prompt')).toHaveTextContent('Sign in to Kiro Crew once')
    expect(screen.getByTestId('kiro-sign-in-open')).toBeInTheDocument()
  })

  it("reporters' setup: shows nothing when a sign-in would only move chats to the built-in engine", async () => {
    // Kiro Agent on a packaged build, no saved Engine choice, kiro-cli signed in,
    // Kiro Crew not: the chat works on kiro-cli, so nothing here needs a sign-in.
    // Settings offers the move to the built-in engine.
    setup({ needs: false, moves: true })
    renderWithProviders(
      <>
        <KiroSignInPrompt />
        <EngineStatusRead />
      </>,
    )
    // The probe and the prompt read one cache entry, so they render its answer together.
    await screen.findByTestId('engine-status-read', {}, { timeout: CHAIN_TIMEOUT_MS })
    expect(screen.queryByTestId('kiro-sign-in-prompt')).toBeNull()
  })

  it.each([
    ['the gateway says no', { needs: false }],
    ['another harness is selected', { backend: 'claude' }],
  ])('shows nothing when %s', async (_label, opts) => {
    setup(opts)
    renderWithProviders(<KiroSignInPrompt />)
    // The last read each case makes: the engine status on KAS, the config otherwise.
    const last = opts.backend === undefined ? kasBundleStatus : kirocrewConfig
    await waitFor(() => expect(last).toHaveBeenCalled(), { timeout: CHAIN_TIMEOUT_MS })
    expect(screen.queryByTestId('kiro-sign-in-prompt')).toBeNull()
  })

  it('goes away once the stored sign-in reads as signed in', async () => {
    setup({ signedIn: true })
    renderWithProviders(<KiroSignInPrompt />)
    // Config -> engine status -> sign-in status, which answers signed in.
    await waitFor(() => expect(kasLoginStatus).toHaveBeenCalled(), { timeout: CHAIN_TIMEOUT_MS })
    await waitFor(() => expect(screen.queryByTestId('kiro-sign-in-prompt')).toBeNull(), { timeout: CHAIN_TIMEOUT_MS })
  })
})
