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
    vi.mocked(api.acpBackendRecheck).mockReset()
    vi.mocked(api.kasLoginStatus).mockResolvedValue(signedOut as never)
    backends(kiroMissing, strands)
  })

  it('shows the sign-in choices on the first screen; a sign-in there saves the built-in harness', async () => {
    const { onDone } = renderStep()
    fireEvent.click(await screen.findByRole('button', { name: 'stub sign-in' }, WAIT))
    expect(screen.queryByRole('radio', { name: /Built-in harness/ })).not.toBeInTheDocument()
    expect(await screen.findByTestId('harness-setup-ready', {}, WAIT)).toHaveTextContent("You're all set")
    expect(api.patchConfig).toHaveBeenCalledWith('agent.acp_backend', 'kas')
    // KAS always runs Kiro Crew's own engine: no `agent.kas_bundle` is written.
    expect(api.patchConfig).toHaveBeenCalledTimes(1)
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
    expect(api.patchConfig).toHaveBeenCalledWith('agent.acp_backend', 'kas')
    expect(api.patchConfig).not.toHaveBeenCalledWith('agent.kas_bundle', expect.anything())
  })

  it('already signed in to Kiro: one Continue with Kiro instead of the choices', async () => {
    vi.mocked(api.kasLoginStatus).mockResolvedValue({ ...signedOut, authenticated: true, provider: 'Github' } as never)
    renderStep()
    fireEvent.click(await screen.findByTestId('harness-setup-continue-with-kiro', {}, WAIT))
    expect(screen.getByTestId('harness-setup-signed-in-as')).toHaveTextContent('Signed in with GitHub')
    expect(screen.queryByRole('button', { name: 'stub sign-in' })).not.toBeInTheDocument()
    expect(await screen.findByTestId('harness-setup-ready', {}, WAIT)).toBeInTheDocument()
    expect(api.patchConfig).toHaveBeenCalledWith('agent.acp_backend', 'kas')
    expect(api.patchConfig).not.toHaveBeenCalledWith('agent.kas_bundle', expect.anything())
  })

  it('with a KIRO_API_KEY in use, Continue with Kiro saves the built-in harness with no sign-in', async () => {
    // A fresh Docker install: the key signs the engine in and the vault is empty.
    vi.mocked(api.kasBundleStatus).mockResolvedValue({ enabled: true, engine_choice: 'engine', api_key_in_use: true } as never)
    const { onDone } = renderStep()
    fireEvent.click(await screen.findByTestId('harness-setup-continue-with-kiro', {}, WAIT))
    expect(screen.getByTestId('harness-setup-signs-in-with-key')).toHaveTextContent('KIRO_API_KEY')
    // No sign-in is offered: one made here would replace the key with a stored account.
    expect(screen.queryByRole('button', { name: 'stub sign-in' })).not.toBeInTheDocument()
    expect(await screen.findByTestId('harness-setup-ready', {}, WAIT)).toHaveTextContent("You're all set")
    expect(api.patchConfig).toHaveBeenCalledWith('agent.acp_backend', 'kas')
    expect(api.patchConfig).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByTestId('harness-setup-start'))
    expect(onDone).toHaveBeenCalled()
  })

  it('never offers Kiro CLI on the first screen, even with a signed-in kiro-cli installed', async () => {
    backends(kiroInstalled, strands)
    renderStep({ installed: true, authenticated: true })
    await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT)
    expect(screen.queryByTestId('harness-setup-continue-with-kiro-cli')).not.toBeInTheDocument()
  })

  it('Bring your harness says what the Kiro sign-in gives, lists the harnesses and goes back', async () => {
    renderStep()
    fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
    expect(screen.getByTestId('harness-setup-without-sign-in')).toHaveTextContent(/built-in harness or Kiro models/)
    // Strands comes from the backends read, not the status prop: wait for it.
    expect(await screen.findByRole('radio', { name: /Strands/ }, WAIT)).toBeInTheDocument()
    // Kiro Crew no longer ships the Kiro CLI harness, so it has no row.
    expect(screen.queryByRole('radio', { name: /Kiro CLI/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('radio', { name: /Built-in harness/ })).not.toBeInTheDocument()
    expect(screen.getByTestId('harness-setup-back')).toHaveClass('mc-touch-hit')
    fireEvent.click(screen.getByTestId('harness-setup-back'))
    expect(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT)).toBeInTheDocument()
  })

  it('shows a failed Check again', async () => {
    backends(probe({ ...strands, installed: 'missing' }))
    vi.mocked(api.acpBackendRecheck).mockRejectedValue(new Error('probe failed'))
    renderStep({ installed: false })
    fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
    fireEvent.click(await screen.findByRole('radio', { name: /Strands/ }, WAIT))
    fireEvent.click(await screen.findByTestId('harness-setup-check-again', {}, WAIT))
    expect(await screen.findByTestId('harness-setup-recheck-error', {}, WAIT)).toBeInTheDocument()
  })

  it('says the check ran when Check again still finds the harness missing', async () => {
    const missing = probe({ ...strands, installed: 'missing' })
    backends(missing)
    vi.mocked(api.acpBackendRecheck).mockResolvedValue({ backend: missing })
    renderStep({ installed: false })
    fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
    fireEvent.click(await screen.findByRole('radio', { name: /Strands/ }, WAIT))
    fireEvent.click(await screen.findByTestId('harness-setup-check-again', {}, WAIT))
    expect(await screen.findByTestId('agent-recheck-still-missing', {}, WAIT)).toHaveTextContent(/^Checked: Strands.* is not ready to use on the gateway host\.$/)
    expect(screen.queryByTestId('harness-setup-recheck-error')).toBeNull()
  })

  it('names the release a harness must be when its own cannot be read, with no green badge, and still takes it', async () => {
    backends(strands, probe({ id: 'opencode', policy_id: 'opencode', required_version: '1.x' }))
    renderStep()
    fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
    const pick = await screen.findByRole('radio', { name: 'OpenCode' }, WAIT)
    fireEvent.click(pick)
    const says = "OpenCode is installed, but Kiro Crew can't read its version. If it isn't version 1.x, Kiro Crew refuses every message to OpenCode."
    expect(await screen.findByTestId('first-run-harness-detail-other', {}, WAIT)).toHaveTextContent(says)
    expect(pick).toHaveAccessibleDescription(says)
    const badge = (radio: HTMLElement) => within(radio.closest('label')!).getByText('Installed')
    expect(badge(pick)).toHaveClass('text-warn-text')
    expect(badge(screen.getByRole('radio', { name: /Strands/ }))).not.toHaveClass('text-warn-text')
    await waitFor(() => expect(screen.getByTestId('harness-setup-continue')).toBeEnabled(), WAIT)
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

  it('names the host profile, not service install, when the harness runs in a container', async () => {
    renderStep({
      installed: true,
      authenticated: true,
      sandbox_backend_available: false,
      sandbox_blocked_backends: ['strands'],
      sandbox_remedy: 'container_apparmor_userns',
    })
    fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
    fireEvent.click(await screen.findByRole('radio', { name: /Strands/ }, WAIT))
    const fix = await screen.findByTestId('sandbox-blocked-container-fix', {}, WAIT)
    // The profile, then one way to start the container for Compose and one for docker run.
    expect(within(fix).getAllByRole('button', { name: /copy/i })).toHaveLength(3)
    expect(within(fix).getByText(/--security-opt apparmor=kirocrew-docker/).tagName).toBe('CODE')
    expect(screen.queryByText('kirocrew service install')).not.toBeInTheDocument()
  })

  it('names the WSL 2 switch on a harness the WSL user-namespace block refuses', async () => {
    renderStep({
      installed: true,
      authenticated: true,
      sandbox_backend_available: false,
      sandbox_blocked_backends: ['strands'],
      sandbox_remedy: 'wsl_no_user_ns',
    })
    fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
    fireEvent.click(await screen.findByRole('radio', { name: /Strands/ }, WAIT))
    const fix = await screen.findByTestId('sandbox-blocked-wsl-fix', {}, WAIT)
    expect(fix).toHaveTextContent('wsl --set-version <distribution name> 2')
    // The command sits in its own copy block, not in the sentence as backticks.
    expect(within(fix).getByText('wsl --set-version <distribution name> 2').tagName).toBe('CODE')
    expect(within(fix).getByRole('button', { name: /copy/i })).toBeInTheDocument()
    expect(fix.textContent).not.toContain('`')
  })

  it('fills the WSL 2 switch in with the distribution name the gateway sends', async () => {
    renderStep({
      installed: true,
      authenticated: true,
      sandbox_backend_available: false,
      sandbox_blocked_backends: ['strands'],
      sandbox_remedy: 'wsl_no_user_ns',
      wsl_distro_name: 'Debian',
    })
    fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
    fireEvent.click(await screen.findByRole('radio', { name: /Strands/ }, WAIT))
    const fix = await screen.findByTestId('sandbox-blocked-wsl-fix', {}, WAIT)
    expect(within(fix).getByText('wsl --set-version Debian 2').tagName).toBe('CODE')
    expect(fix.textContent).not.toContain('distribution name')
  })

  it('starts Bring your harness on a harness saved before the first chat, and Continue keeps it', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { acp_backend: 'claude' } } as never)
    backends(kiroInstalled, probe(), strands)
    renderStep({ installed: true, authenticated: true })
    fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
    // The row comes from the backends read, its pick from the config read: wait for both.
    await waitFor(() => expect(screen.getByRole('radio', { name: /Claude/ })).toBeChecked(), WAIT)
    expect(screen.queryByRole('radio', { name: /Kiro CLI/ })).not.toBeInTheDocument()
    await waitFor(() => expect(screen.getByTestId('harness-setup-continue')).toBeEnabled(), WAIT)
    fireEvent.click(screen.getByTestId('harness-setup-continue'))
    // Claude Code may run tools unasked: Cancel saves nothing, and Accept goes on.
    const dialog = await screen.findByRole('dialog', { name: 'Confirm Claude Code tool use' }, WAIT)
    expect(dialog).toHaveTextContent('you make Claude Code the default harness and allow it to run those tools')
    expect(dialog).toHaveTextContent('This applies to chats and bots that use the default harness.')
    // Above the setup screen, whose own layer is z-[120].
    expect(dialog.closest('.fixed.inset-0')).toHaveClass('z-[10001]')
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull(), WAIT)
    expect(api.patchConfig).not.toHaveBeenCalled()
    fireEvent.click(screen.getByTestId('harness-setup-continue'))
    fireEvent.click(await screen.findByRole('button', { name: 'Accept' }))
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

  it('a saved "kiro" (it runs on KAS) picks no row and lists no Kiro CLI install', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { acp_backend: 'kiro' } } as never)
    renderStep({ installed: false })
    fireEvent.click(await screen.findByTestId('harness-setup-bring-your-harness', {}, WAIT))
    expect(await screen.findByRole('radio', { name: /Strands/ }, WAIT)).not.toBeChecked()
    expect(screen.queryByRole('radio', { name: /Kiro CLI/ })).not.toBeInTheDocument()
    expect(screen.queryByText(/cli\.kiro\.dev\/install/)).not.toBeInTheDocument()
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
    fireEvent.click(await screen.findByRole('radio', { name: /Strands/ }, WAIT))
    await waitFor(() => expect(screen.getByTestId('harness-setup-continue')).toBeEnabled(), WAIT)
    fireEvent.click(screen.getByTestId('harness-setup-continue'))
    const notice = await screen.findByTestId('harness-setup-save-error', {}, WAIT)
    expect(notice).toHaveTextContent(sentence)
    expect(notice).not.toHaveTextContent("Couldn't save Strands")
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
      fireEvent.click(await screen.findByRole('radio', { name: /Strands/ }, WAIT))
      await waitFor(() => expect(screen.getByTestId('harness-setup-continue')).toBeEnabled(), WAIT)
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
    fireEvent.click(await screen.findByRole('radio', { name: /Strands/ }, WAIT))
    await waitFor(() => expect(screen.getByTestId('harness-setup-continue')).toBeEnabled(), WAIT)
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

  it('opens on the harness list with no Back and no Kiro CLI row where policy denies KAS', async () => {
    schemaQuery.value = { schema: new Map([['agent.acp_backend', { enum: ['kiro', 'strands'] }]]), error: null }
    backends(kiroInstalled, strands)
    renderStep({ installed: true, authenticated: true })
    fireEvent.click(await screen.findByRole('radio', { name: /Strands/ }, WAIT))
    await waitFor(() => expect(screen.getByTestId('harness-setup-continue')).toBeEnabled(), WAIT)
    expect(screen.queryByRole('radio', { name: /Kiro CLI/ })).not.toBeInTheDocument()
    expect(screen.queryByTestId('harness-setup-bring-your-harness')).not.toBeInTheDocument()
    expect(screen.queryByTestId('harness-setup-back')).not.toBeInTheDocument()
    fireEvent.click(screen.getByTestId('harness-setup-continue'))
    await screen.findByTestId('harness-setup-own-sign-in', {}, WAIT)
    expect(api.patchConfig).toHaveBeenCalledWith('agent.acp_backend', 'strands')
    expect(api.patchConfig).not.toHaveBeenCalledWith('agent.kas_bundle', expect.anything())
  })

  it.each([
    ['the status', { policy_denies_every_harness: true }, {}],
    ['the KAS row', {}, { policy_denied: true, policy_refusal: 'policy_denies_every_harness: ask the administrator.' }],
  ])('where a policy denies every harness (named by %s) it shows the refusal, never "all set"', async (_by, over, row) => {
    // The gateway keeps KAS listed (the schema enum) only as the policy's placeholder.
    schemaQuery.value = { schema: new Map([['agent.acp_backend', { enum: ['kas'] }]]), error: null }
    backends(probe({ id: 'kas', policy_id: 'kas', installed: 'installed', independent_setup: false, ...row }))
    vi.mocked(api.kasLoginStatus).mockResolvedValue({ ...signedOut, authenticated: true, provider: 'Github' } as never)
    renderStep(over)
    const refusal = await screen.findByTestId('harness-setup-policy-denied', {}, WAIT)
    expect(refusal).toHaveTextContent('policy_denied' in row
      ? 'policy_denies_every_harness: ask the administrator.'
      : 'Blocked by policy')
    expect(screen.queryByTestId('harness-setup-continue-with-kiro')).not.toBeInTheDocument()
    expect(screen.queryByTestId('harness-setup-ready')).not.toBeInTheDocument()
    expect(screen.getByTestId('harness-setup-continue')).toBeDisabled()
    expect(api.patchConfig).not.toHaveBeenCalled()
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

  it('tells its host how the person got past it: the Kiro sign-in and another harness are their own answers', async () => {
    backends(kiroInstalled, strands)
    vi.mocked(api.kasLoginStatus).mockResolvedValue({ ...signedOut, authenticated: true } as never)
    const onAnswer = vi.fn()
    const view = renderWithProviders(
      <FirstRunHarnessSetup status={status({ installed: true, authenticated: true })} onDone={vi.fn()} onAnswer={onAnswer} />,
    )
    fireEvent.click(await screen.findByTestId('harness-setup-continue-with-kiro', {}, WAIT))
    await screen.findByTestId('harness-setup-ready', {}, WAIT)
    expect(onAnswer.mock.calls).toEqual([['sign_in']])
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
