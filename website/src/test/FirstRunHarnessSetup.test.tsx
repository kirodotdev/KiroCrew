/**
 * The first-run harness step (`FirstRunHarnessSetup`) on its own: the two
 * choices, what each pick saves, which screen follows, and how failed reads
 * and saves show.
 */
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { AcpBackendProbe } from '../api/client'
import FirstRunHarnessSetup from '../components/FirstRunHarnessSetup'
import { renderWithProviders } from './helpers'
import { probe, status } from './KiroPrerequisiteGateTestUtils'

vi.mock('../api/client', async () => ({
  ApiError: (await import('../api/apiError')).ApiError,
  api: {
    kasBundleStatus: vi.fn(),
    acpBackends: vi.fn(),
    acpBackendRecheck: vi.fn(),
    kirocrewConfig: vi.fn(),
    patchConfig: vi.fn(),
    kiroPrerequisite: vi.fn(),
    kasLoginStatus: vi.fn(),
  },
}))

// The shared sign-in flow has its own tests; here it only has to report a sign-in.
vi.mock('../components/KiroSignInDialog', () => ({
  KiroSignInFlow: ({ onSignedIn }: { onSignedIn: () => void }) => (
    <button type="button" onClick={onSignedIn}>stub sign-in</button>
  ),
  KiroSignInStrip: () => null,
}))

const schemaQuery = vi.hoisted(() => ({ value: { schema: undefined as unknown, error: null as Error | null } }))
vi.mock('../components/settingRef/useConfigSchema', () => ({
  useConfigSchemaQuery: () => schemaQuery.value,
  useConfigSchema: () => schemaQuery.value.schema,
}))

vi.mock('../providers/adapters/acp', () => ({ clearCachedModels: vi.fn(), rereadModelsAfterSwitch: vi.fn() }))

import { api, ApiError } from '../api/client'
import { CONFIG_UNREADABLE_URL, FILE_PENDING_REVIEW_URL } from '../api/apiError'
const unreadable = () => new ApiError(500, 'failed to read config file', JSON.stringify({ error: 'failed to read config file', code: 'config_unreadable' }))
const CONFIG = '/data/kirocrew/config.json'
const unreadableAt = () => new ApiError(500, 'failed to read config file', JSON.stringify({
  error: 'failed to read config file', code: 'config_unreadable', path: CONFIG, line: 4, column: 3, reason: 'Expecting property name enclosed in double quotes',
}))
const unreadablePath = () => new ApiError(500, 'failed to read config file', JSON.stringify({ error: 'failed to read config file', code: 'config_unreadable', path: CONFIG }))
const pendingReview = () => new ApiError(409, 'settings file changed', JSON.stringify({ error: 'settings file changed', code: 'file_pending_review' }))

const WAIT = { timeout: 10_000 }
const signedOut = { authenticated: false, provider: null, identity: null, transport: 'loopback' as const }

function backends(...rows: AcpBackendProbe[]) {
  vi.mocked(api.acpBackends).mockResolvedValue({ backends: rows })
}

const kiroMissing = probe({ id: 'kiro', policy_id: 'kiro', installed: 'missing', independent_setup: false, install_command: '' })
const kiroInstalled = probe({ id: 'kiro', policy_id: 'kiro', installed: 'installed', independent_setup: false })
const strands = probe({
  id: 'strands',
  policy_id: 'strands',
  installed: 'installed',
  independent_setup: true,
  auth: { signs_in_separately: true, sign_in_remedy: 'Save a model provider key.' },
})

function renderStep(overrides: Parameters<typeof status>[0] = {}) {
  const onDone = vi.fn()
  const view = renderWithProviders(<FirstRunHarnessSetup status={status(overrides)} onDone={onDone} />)
  return { onDone, ...view }
}

describe('FirstRunHarnessSetup', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    schemaQuery.value = { schema: undefined, error: null }
    vi.mocked(api.kasBundleStatus).mockResolvedValue({ enabled: true, engine_choice: 'engine' } as never)
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { acp_backend: 'kas' } } as never)
    vi.mocked(api.patchConfig).mockResolvedValue({} as never)
    vi.mocked(api.kasLoginStatus).mockResolvedValue(signedOut as never)
    backends(kiroMissing, strands)
  })

  it('shows the sign-in choices on the first screen; a sign-in there saves the built-in harness', async () => {
    const { onDone } = renderStep()
    fireEvent.click(await screen.findByRole('button', { name: 'stub sign-in' }, WAIT))
    expect(screen.queryByRole('radio', { name: /Built-in harness/ })).not.toBeInTheDocument()
    expect(await screen.findByTestId('harness-setup-ready', {}, WAIT)).toHaveTextContent("You're all set")
    expect(api.patchConfig).toHaveBeenCalledWith('agent.acp_backend', 'kas')
    expect(api.patchConfig).toHaveBeenCalledWith('agent.kas_bundle', true)
    expect(api.patchConfig).toHaveBeenCalledTimes(2)
    fireEvent.click(screen.getByTestId('harness-setup-start'))
    expect(onDone).toHaveBeenCalled()
  })

  it('a sign-in here whose save fails keeps Continue with Kiro, also after Bring your harness and Back', async () => {
    vi.mocked(api.patchConfig).mockRejectedValueOnce(new Error('write failed'))
    renderStep()
    fireEvent.click(await screen.findByRole('button', { name: 'stub sign-in' }, WAIT))
    expect(await screen.findByTestId('harness-setup-save-error', {}, WAIT)).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('harness-setup-bring-your-harness'))
    fireEvent.click(await screen.findByTestId('harness-setup-back', {}, WAIT))
    fireEvent.click(await screen.findByTestId('harness-setup-continue-with-kiro', {}, WAIT))
    expect(await screen.findByTestId('harness-setup-ready', {}, WAIT)).toBeInTheDocument()
    expect(api.patchConfig).toHaveBeenCalledWith('agent.kas_bundle', true)
  })

  it('a sign-in landing while Continue with Kiro CLI saves starts no second save', async () => {
    backends(kiroInstalled, strands)
    vi.mocked(api.patchConfig).mockReturnValue(new Promise(() => {}) as never)
    renderStep({ installed: true, authenticated: true })
    fireEvent.click(await screen.findByTestId('harness-setup-continue-with-kiro-cli', {}, WAIT))
    await waitFor(() => expect(api.patchConfig).toHaveBeenCalledTimes(1), WAIT)
    fireEvent.click(screen.getByRole('button', { name: 'stub sign-in' }))
    expect(api.patchConfig).toHaveBeenCalledTimes(1)
    expect(api.patchConfig).not.toHaveBeenCalledWith('agent.kas_bundle', true)
  })

  it('already signed in to Kiro: one Continue with Kiro instead of the choices', async () => {
    vi.mocked(api.kasLoginStatus).mockResolvedValue({ ...signedOut, authenticated: true, provider: 'Github' } as never)
    renderStep()
    fireEvent.click(await screen.findByTestId('harness-setup-continue-with-kiro', {}, WAIT))
    expect(screen.getByTestId('harness-setup-signed-in-as')).toHaveTextContent('Signed in with GitHub')
    expect(screen.queryByRole('button', { name: 'stub sign-in' })).not.toBeInTheDocument()
    expect(await screen.findByTestId('harness-setup-ready', {}, WAIT)).toBeInTheDocument()
    expect(api.patchConfig).toHaveBeenCalledWith('agent.kas_bundle', true)
  })

  it('offers Continue with Kiro CLI on the first screen only when Kiro CLI is signed in', async () => {
    backends(kiroInstalled, strands)
    const view = renderStep({ installed: true, authenticated: false })
    await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT)
    expect(screen.queryByTestId('harness-setup-continue-with-kiro-cli')).not.toBeInTheDocument()
    view.unmount()
    renderStep({ installed: true, authenticated: true })
    fireEvent.click(await screen.findByTestId('harness-setup-continue-with-kiro-cli', {}, WAIT))
    expect(await screen.findByTestId('harness-setup-ready', {}, WAIT)).toHaveTextContent('Kiro CLI')
    expect(api.patchConfig).toHaveBeenCalledWith('agent.kas_bundle', false)
  })

  it('Bring your harness says what the Kiro sign-in gives, lists the harnesses and goes back', async () => {
    renderStep()
    fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
    expect(screen.getByTestId('harness-setup-without-sign-in')).toHaveTextContent(/built-in harness or Kiro models/)
    expect(await screen.findByRole('radio', { name: /Kiro CLI/ }, WAIT)).toBeInTheDocument()
    // Strands comes from the backends read, not the status prop: wait for it.
    expect(await screen.findByRole('radio', { name: /Strands/ }, WAIT)).toBeInTheDocument()
    expect(screen.queryByRole('radio', { name: /Built-in harness/ })).not.toBeInTheDocument()
    expect(screen.getByTestId('harness-setup-back')).toHaveClass('mc-touch-hit')
    fireEvent.click(screen.getByTestId('harness-setup-back'))
    expect(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT)).toBeInTheDocument()
  })

  it('lists a missing Kiro CLI with its install command, Continue off and Check again', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status() as never)
    renderStep({ installed: false })
    fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
    fireEvent.click(await screen.findByRole('radio', { name: /Kiro CLI/ }, WAIT))
    expect((await screen.findAllByText(/cli\.kiro\.dev\/install/, {}, WAIT)).length).toBeGreaterThan(0)
    expect(screen.getByTestId('harness-setup-continue')).toBeDisabled()
    fireEvent.click(screen.getByTestId('harness-setup-check-again'))
    await waitFor(() => expect(api.kiroPrerequisite).toHaveBeenCalledWith('explicit'), WAIT)
  })

  it('shows a failed Check again', async () => {
    vi.mocked(api.kiroPrerequisite).mockRejectedValue(new Error('probe failed'))
    renderStep({ installed: false })
    fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
    fireEvent.click(await screen.findByRole('radio', { name: /Kiro CLI/ }, WAIT))
    fireEvent.click(await screen.findByTestId('harness-setup-check-again', {}, WAIT))
    expect(await screen.findByTestId('harness-setup-recheck-error', {}, WAIT)).toBeInTheDocument()
  })

  it('saves Kiro CLI on KAS and asks for its own sign-in when it is signed out', async () => {
    backends(kiroInstalled, strands)
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({ installed: true, authenticated: true }) as never)
    renderStep({ installed: true, authenticated: false })
    fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
    expect(await screen.findByRole('radio', { name: /Kiro CLI/ }, WAIT)).toBeChecked()
    fireEvent.click(screen.getByTestId('harness-setup-continue'))
    expect(await screen.findByRole('heading', { name: 'Sign in to Kiro CLI' }, WAIT)).toBeInTheDocument()
    expect(screen.getByTestId('harness-setup-back')).toHaveClass('mc-touch-hit')
    expect(api.patchConfig).toHaveBeenCalledWith('agent.kas_bundle', false)
    fireEvent.click(screen.getByRole('button', { name: /Check sign-in again/ }))
    await waitFor(() => expect(api.kiroPrerequisite).toHaveBeenCalledWith('explicit'), WAIT)
  })

  it('goes straight to ready, with no extra sign-in, for a signed-in Kiro CLI', async () => {
    backends(kiroInstalled, strands)
    renderStep({ installed: true, authenticated: true })
    fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
    fireEvent.click(await screen.findByRole('radio', { name: /Kiro CLI/ }, WAIT))
    fireEvent.click(screen.getByTestId('harness-setup-continue'))
    expect(await screen.findByTestId('harness-setup-ready', {}, WAIT)).toHaveTextContent('Kiro CLI')
  })

  it('saves another harness as itself and says what sign-in is left', async () => {
    const { onDone } = renderStep({ installed: true, authenticated: true })
    fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
    fireEvent.click(await screen.findByRole('radio', { name: /Strands/ }, WAIT))
    await waitFor(() => expect(screen.getByTestId('harness-setup-continue')).toBeEnabled(), WAIT)
    fireEvent.click(screen.getByTestId('harness-setup-continue'))
    expect(await screen.findByTestId('harness-setup-own-sign-in', {}, WAIT)).toBeInTheDocument()
    expect(api.patchConfig).toHaveBeenCalledWith('agent.acp_backend', 'strands')
    fireEvent.click(screen.getByTestId('harness-setup-open-settings'))
    expect(onDone).toHaveBeenCalled()
  })

  it('names the administrator-only sandbox fix on a harness the AppArmor userns block refuses', async () => {
    renderStep({
      installed: true,
      authenticated: true,
      sandbox_backend_available: false,
      sandbox_blocked_backends: ['strands'],
      sandbox_remedy: 'apparmor_userns',
    })
    fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
    fireEvent.click(await screen.findByRole('radio', { name: /Strands/ }, WAIT))
    const fix = await screen.findByTestId('sandbox-blocked-admin-fix', {}, WAIT)
    expect(fix).toHaveTextContent(/it must run from the gateway's own account/)
    expect(fix).toHaveTextContent(/ask an administrator of this machine to give this account sudo rights/)
    expect(fix).toHaveTextContent('kirocrew service install')
  })

  it('starts Bring your harness on a harness saved before the first chat, and Continue keeps it', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { acp_backend: 'claude' } } as never)
    backends(kiroInstalled, probe(), strands)
    renderStep({ installed: true, authenticated: true })
    fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
    // The row comes from the backends read, its pick from the config read: wait for both.
    await waitFor(() => expect(screen.getByRole('radio', { name: /Claude/ })).toBeChecked(), WAIT)
    expect(screen.getByRole('radio', { name: /Kiro CLI/ })).not.toBeChecked()
    await waitFor(() => expect(screen.getByTestId('harness-setup-continue')).toBeEnabled(), WAIT)
    fireEvent.click(screen.getByTestId('harness-setup-continue'))
    await screen.findByTestId('harness-setup-ready', {}, WAIT)
    expect(api.patchConfig).toHaveBeenCalledTimes(1)
    expect(api.patchConfig).toHaveBeenCalledWith('agent.acp_backend', 'claude')
  })

  it('says a harness was saved when only recording first-run setup failed, and re-reads the harness list', async () => {
    vi.mocked(api.patchConfig).mockRejectedValueOnce(new ApiError(
      503,
      'Agent selection was saved, but setup completion could not be recorded. Try again.',
      JSON.stringify({ code: 'setup_marker_write_failed', config_saved: true }),
    ))
    renderStep({ installed: true, authenticated: true })
    fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
    fireEvent.click(await screen.findByRole('radio', { name: /Strands/ }, WAIT))
    await waitFor(() => expect(screen.getByTestId('harness-setup-continue')).toBeEnabled(), WAIT)
    const reads = vi.mocked(api.acpBackends).mock.calls.length
    fireEvent.click(screen.getByTestId('harness-setup-continue'))
    const error = await screen.findByTestId('harness-setup-save-error', {}, WAIT)
    expect(error).toHaveTextContent('Agent selection was saved, but setup completion could not be recorded.')
    expect(error).not.toHaveTextContent("Couldn't save")
    expect(screen.queryByTestId('harness-setup-ready')).not.toBeInTheDocument()
    await waitFor(() => expect(vi.mocked(api.acpBackends).mock.calls.length).toBeGreaterThan(reads), WAIT)
  })

  it('starts on a saved Kiro CLI even while it is missing, with its install command', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { acp_backend: 'kiro' } } as never)
    renderStep({ installed: false })
    fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
    await waitFor(() => expect(screen.getByRole('radio', { name: /Kiro CLI/ })).toBeChecked(), WAIT)
    expect((await screen.findAllByText(/cli\.kiro\.dev\/install/, {}, WAIT)).length).toBeGreaterThan(0)
    expect(screen.getByTestId('harness-setup-continue')).toBeDisabled()
  })

  // Harness setup is drawn before the app (FirstRunSignInHold hides the app
  // while it shows), so a new tab would open this step again: no in-app link.
  it.each([
    ['config_unreadable', unreadable, "Failed to save. config.json can't be read."],
    // The gateway names the file and where it stops parsing: the bell note that
    // says so can't be opened from this screen, so the sentence carries it.
    ['config_unreadable (at a position)', unreadableAt, `Failed to save. ${CONFIG} has a JSON error at line 4, column 3 (Expecting property name enclosed in double quotes). Fix it, then try again.`],
    ['config_unreadable (path only)', unreadablePath, `Failed to save. Kiro Crew can't read ${CONFIG}. Fix it, then try again.`],
    // "Set up later" is on this screen and opens the app without the save, so the
    // way to the review names it.
    ['file_pending_review', pendingReview, 'Failed to save. This settings file was changed outside Kiro Crew. Press Set up later, review the change in Settings → Security, then try again.'],
  ] as const)('a %s refusal of Continue says why, with no link the setup step would cover', async (_code, refusal, sentence) => {
    backends(kiroInstalled, strands)
    vi.mocked(api.patchConfig).mockRejectedValueOnce(refusal())
    renderWithProviders(
      <FirstRunHarnessSetup status={status({ installed: true, authenticated: true })} onDone={vi.fn()} />,
      { outsideApp: true },
    )
    fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
    expect(await screen.findByRole('radio', { name: /Kiro CLI/ }, WAIT)).toBeChecked()
    fireEvent.click(screen.getByTestId('harness-setup-continue'))
    const notice = await screen.findByTestId('harness-setup-save-error', {}, WAIT)
    expect(notice).toHaveTextContent(sentence)
    expect(notice).not.toHaveTextContent("Couldn't save Kiro CLI")
    expect(notice.querySelector(`a[href="${CONFIG_UNREADABLE_URL}"], a[href="${FILE_PENDING_REVIEW_URL}"]`)).toBeNull()
    // Continue stays the retry, and the control the sentence names is on the screen.
    expect(screen.getByTestId('harness-setup-continue')).toBeEnabled()
    expect(screen.getByTestId('harness-setup-later')).toHaveTextContent('Set up later')
  })

  // The notice renders at the end of the panel's scroll region: on a short
  // window it lands under the footer's fold, so it is brought into view once per
  // failure. The person can close it; Continue stays the retry.
  it('brings a refused save\u2019s notice into view, and closing it keeps Continue', async () => {
    const scrolled: Element[] = []
    const original = Element.prototype.scrollIntoView
    Element.prototype.scrollIntoView = function (this: Element) { scrolled.push(this) }
    try {
      backends(kiroInstalled, strands)
      vi.mocked(api.patchConfig).mockRejectedValueOnce(unreadableAt())
      renderWithProviders(
        <FirstRunHarnessSetup status={status({ installed: true, authenticated: true })} onDone={vi.fn()} />,
        { outsideApp: true },
      )
      fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
      expect(await screen.findByRole('radio', { name: /Kiro CLI/ }, WAIT)).toBeChecked()
      fireEvent.click(screen.getByTestId('harness-setup-continue'))
      const notice = await screen.findByTestId('harness-setup-save-error', {}, WAIT)
      await waitFor(() => expect(scrolled.some(el => el.contains(notice))).toBe(true), WAIT)
      expect(scrolled).toHaveLength(1)
      // Clear space below it: the scroll stops 48px short of the region's lower
      // edge, past the 32px fade, instead of with the notice under the fade.
      expect(scrolled[0]).toHaveClass('scroll-mb-12')

      fireEvent.click(within(notice).getByRole('button', { name: /dismiss|close/i }))
      await waitFor(() => expect(screen.queryByTestId('harness-setup-save-error')).toBeNull(), WAIT)
      expect(screen.getByTestId('harness-setup-continue')).toBeEnabled()
    } finally {
      Element.prototype.scrollIntoView = original
    }
  })

  it('says Couldn\'t save for a Kiro CLI pick whose second key a first-run setup 503 never wrote', async () => {
    backends(kiroInstalled, strands)
    vi.mocked(api.patchConfig).mockRejectedValueOnce(new ApiError(
      503,
      'Agent selection was saved, but setup completion could not be recorded. Try again.',
      JSON.stringify({ code: 'setup_marker_write_failed', config_saved: true }),
    ))
    renderStep({ installed: true, authenticated: true })
    fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
    expect(await screen.findByRole('radio', { name: /Kiro CLI/ }, WAIT)).toBeChecked()
    fireEvent.click(screen.getByTestId('harness-setup-continue'))
    expect(await screen.findByTestId('harness-setup-save-error', {}, WAIT)).toHaveTextContent("Couldn't save Kiro CLI")
    expect(api.patchConfig).not.toHaveBeenCalledWith('agent.kas_bundle', expect.anything())
  })

  it('turns Set up later off while a pick is being saved', async () => {
    vi.mocked(api.patchConfig).mockReturnValue(new Promise(() => {}) as never)
    vi.mocked(api.kasLoginStatus).mockResolvedValue({ ...signedOut, authenticated: true } as never)
    const { onDone } = renderStep()
    fireEvent.click(await screen.findByTestId('harness-setup-continue-with-kiro', {}, WAIT))
    await waitFor(() => expect(screen.getByTestId('harness-setup-later')).toBeDisabled(), WAIT)
    fireEvent.click(screen.getByTestId('harness-setup-later'))
    expect(onDone).not.toHaveBeenCalled()
  })

  it('keeps Back off while a save is in flight, so a later save cannot be overwritten', async () => {
    backends(kiroInstalled, strands)
    vi.mocked(api.patchConfig).mockReturnValue(new Promise(() => {}) as never)
    renderStep({ installed: true, authenticated: true })
    fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
    expect(await screen.findByRole('radio', { name: /Kiro CLI/ }, WAIT)).toBeChecked()
    fireEvent.click(screen.getByTestId('harness-setup-continue'))
    await waitFor(() => expect(screen.getByTestId('harness-setup-back')).toBeDisabled(), WAIT)
    fireEvent.click(screen.getByTestId('harness-setup-back'))
    expect(screen.queryByTestId('harness-setup-bring-your-harness')).not.toBeInTheDocument()
  })

  it('stays on the first screen when the save fails, with Continue with Kiro to retry', async () => {
    vi.mocked(api.patchConfig).mockRejectedValue(new Error('write failed'))
    vi.mocked(api.kasLoginStatus).mockResolvedValue({ ...signedOut, authenticated: true } as never)
    renderStep()
    fireEvent.click(await screen.findByTestId('harness-setup-continue-with-kiro', {}, WAIT))
    expect(await screen.findByTestId('harness-setup-save-error', {}, WAIT)).toHaveTextContent('Press Continue with Kiro')
    expect(screen.queryByTestId('harness-setup-ready')).not.toBeInTheDocument()
    expect(screen.getByTestId('harness-setup-continue-with-kiro')).toBeInTheDocument()
  })

  it('says when the harness list or the current setup cannot be read', async () => {
    vi.mocked(api.acpBackends).mockRejectedValue(new Error('list failed'))
    vi.mocked(api.kirocrewConfig).mockRejectedValue(new Error('config failed'))
    renderStep()
    expect(await screen.findByTestId('harness-setup-read-error', {}, WAIT)).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('harness-setup-bring-your-harness'))
    expect(await screen.findByTestId('harness-setup-backends-error', {}, WAIT)).toBeInTheDocument()
  })

  it('opens on the harness list with no Back where policy denies KAS, and saves Kiro CLI as itself', async () => {
    schemaQuery.value = { schema: new Map([['agent.acp_backend', { enum: ['kiro', 'strands'] }]]), error: null }
    backends(kiroInstalled, strands)
    renderStep({ installed: true, authenticated: true })
    expect(await screen.findByRole('radio', { name: /Kiro CLI/ }, WAIT)).toBeChecked()
    expect(screen.queryByTestId('harness-setup-bring-your-harness')).not.toBeInTheDocument()
    expect(screen.queryByTestId('harness-setup-back')).not.toBeInTheDocument()
    fireEvent.click(screen.getByTestId('harness-setup-continue'))
    await screen.findByTestId('harness-setup-ready', {}, WAIT)
    expect(api.patchConfig).toHaveBeenCalledWith('agent.acp_backend', 'kiro')
    expect(api.patchConfig).not.toHaveBeenCalledWith('agent.kas_bundle', expect.anything())
  })

  it('opens on the harness list with the reason where the built-in harness cannot run', async () => {
    vi.mocked(api.kasBundleStatus).mockResolvedValue({ enabled: true, engine_choice: 'engine', host_unsupported: 'Needs glibc 2.28.' } as never)
    renderStep({ installed: false })
    expect(await screen.findByTestId('harness-setup-without-sign-in', {}, WAIT)).toHaveTextContent('Needs glibc 2.28.')
    expect(screen.queryByTestId('harness-setup-bring-your-harness')).not.toBeInTheDocument()
  })

  it('Set up later admits without saving', async () => {
    const { onDone } = renderStep()
    fireEvent.click(await screen.findByTestId('harness-setup-later', {}, WAIT))
    expect(onDone).toHaveBeenCalled()
    expect(api.patchConfig).not.toHaveBeenCalled()
  })

  it('tells its host how the person got past it: Kiro CLI and another harness are their own answers', async () => {
    backends(kiroInstalled, strands)
    const onAnswer = vi.fn()
    const view = renderWithProviders(
      <FirstRunHarnessSetup status={status({ installed: true, authenticated: true })} onDone={vi.fn()} onAnswer={onAnswer} />,
    )
    fireEvent.click(await screen.findByTestId('harness-setup-continue-with-kiro-cli', {}, WAIT))
    await screen.findByTestId('harness-setup-ready', {}, WAIT)
    expect(onAnswer.mock.calls).toEqual([['kiro_cli']])
    view.unmount()

    onAnswer.mockClear()
    renderWithProviders(
      <FirstRunHarnessSetup status={status({ installed: true, authenticated: true })} onDone={vi.fn()} onAnswer={onAnswer} />,
    )
    fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
    fireEvent.click(await screen.findByRole('radio', { name: /Strands/ }, WAIT))
    await waitFor(() => expect(screen.getByTestId('harness-setup-continue')).toBeEnabled(), WAIT)
    fireEvent.click(screen.getByTestId('harness-setup-continue'))
    await screen.findByTestId('harness-setup-own-sign-in', {}, WAIT)
    expect(onAnswer.mock.calls).toEqual([['own_harness']])
  })
})
