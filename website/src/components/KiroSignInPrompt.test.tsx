import { fireEvent, screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from '../test/helpers'
import KiroSignInPrompt from './KiroSignInPrompt'
import { api } from '../api/client'

vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      kirocrewConfig: vi.fn(),
      kasBundleStatus: vi.fn(),
      kasLoginStatus: vi.fn(),
    },
  }
})

const kirocrewConfig = vi.mocked(api.kirocrewConfig)
const kasBundleStatus = vi.mocked(api.kasBundleStatus)
const kasLoginStatus = vi.mocked(api.kasLoginStatus)

/**
 * Ceiling for a wait behind the prompt's chained reads: config, then (enabled
 * by its answer) the engine status, then (enabled by that) the sign-in status
 * the embedded flow reads. Three resolved mocks on a fresh query cache; the
 * ceiling only bounds a loaded worker.
 */
const CHAIN_TIMEOUT_MS = 5_000

const SIGNED_OUT = { authenticated: false, provider: null, identity: null, transport: 'device' }

function setup({ backend = 'kas', needs = true, moves = false, signedIn = false, keyIgnored = false } = {}) {
  kirocrewConfig.mockResolvedValue({ agent: { acp_backend: backend } } as never)
  kasBundleStatus.mockResolvedValue(
    { chat_needs_sign_in: needs, sign_in_moves_to_engine: moves, api_key_ignored: keyIgnored } as never,
  )
  kasLoginStatus.mockResolvedValue(
    (signedIn ? { ...SIGNED_OUT, authenticated: true, provider: 'Google', identity: 'social' } : SIGNED_OUT) as never,
  )
}

describe('KiroSignInPrompt', () => {
  beforeEach(() => {
    kirocrewConfig.mockReset()
    kasBundleStatus.mockReset()
    kasLoginStatus.mockReset()
  })

  it('offers one Sign in button that opens the sign-in dialog', async () => {
    setup()
    renderWithProviders(<KiroSignInPrompt />)
    // Config -> engine status: the prompt's frame.
    expect(await screen.findByTestId('kiro-sign-in-prompt', {}, { timeout: CHAIN_TIMEOUT_MS })).toBeInTheDocument()
    expect(screen.getByTestId('kiro-sign-in-prompt')).toHaveTextContent('Sign in to Kiro Crew once')
    // One button; the four choices live in the shared dialog it opens.
    expect(screen.queryByText('Continue with Google')).toBeNull()
    fireEvent.click(screen.getByTestId('kiro-sign-in-open'))
    // Sign-in status (the dialog's flow) answers signed out: the choices show.
    expect(await screen.findByText('Continue with Google', {}, { timeout: CHAIN_TIMEOUT_MS })).toBeInTheDocument()
    expect(screen.getByTestId('kiro-sign-in-dialog')).toBeInTheDocument()
  })

  it('names the setting that signs in with a KIRO_API_KEY the engine is started without', async () => {
    // A key user on the built-in engine with agent.kas_api_key_sign_in off: the
    // dialog offers no key, so the strip says how to use it.
    setup({ keyIgnored: true })
    renderWithProviders(<KiroSignInPrompt />)
    const hint = await screen.findByTestId('kiro-sign-in-prompt-api-key-ignored', {}, { timeout: CHAIN_TIMEOUT_MS })
    expect(hint).toHaveTextContent('To sign in with the key, set agent.kas_api_key_sign_in to true and restart Kiro Crew.')
    expect(screen.getByTestId('kiro-sign-in-open')).toBeInTheDocument()
  })

  it('names no key setting when no key is set', async () => {
    setup()
    renderWithProviders(<KiroSignInPrompt />)
    expect(await screen.findByTestId('kiro-sign-in-prompt', {}, { timeout: CHAIN_TIMEOUT_MS })).toBeInTheDocument()
    expect(screen.queryByTestId('kiro-sign-in-prompt-api-key-ignored')).toBeNull()
  })

  it('asks for one sign-in when kiro-cli runs the chat until Kiro Crew is signed in', async () => {
    // kiro-cli is signed in and Kiro Crew is not: the chat works on kiro-cli, and
    // one sign-in moves new chats to the built-in engine. Nothing is copied.
    setup({ needs: false, moves: true })
    renderWithProviders(<KiroSignInPrompt />)
    const prompt = await screen.findByTestId('kiro-sign-in-prompt', {}, { timeout: CHAIN_TIMEOUT_MS })
    expect(prompt).toHaveTextContent('Sign in to Kiro Crew once')
    expect(screen.getByTestId('kiro-sign-in-open')).toBeInTheDocument()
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
