/**
 * KiroPrerequisiteGate with KAS on Crew's own engine (an LTS build's bundle
 * route, `kas_bundle_route`): no first-run screen offers Kiro CLI. Each names the
 * real reason KAS cannot start -- sandbox, agent specs, the engine download --
 * and the same status without `kas_bundle_route` keeps today's Kiro CLI screens.
 */
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import KiroPrerequisiteGate, { kiroPrerequisiteIsBlocking } from '../components/KiroPrerequisiteGate'
import { renderWithProviders } from './helpers'

vi.mock('../utils/clipboard', () => ({
  copyToClipboard: vi.fn().mockResolvedValue(true),
  copyCode: vi.fn(),
}))

vi.mock('../api/client', async () => ({
  ApiError: (await import('../api/apiError')).ApiError,
  api: {
    kiroPrerequisite: vi.fn(),
    repairKiroPrerequisiteSpecs: vi.fn(),
    updateKiroPrerequisiteCli: vi.fn(),
    kirocrewConfig: vi.fn(),
    acpBackends: vi.fn(),
    acpBackendRecheck: vi.fn(),
    patchConfig: vi.fn(),
    kasBundleStatus: vi.fn(),
    kasBundleInstall: vi.fn(),
  },
}))

vi.mock('../providers/adapters/acp', () => ({ clearCachedModels: vi.fn(), rereadModelsAfterSwitch: vi.fn() }))

import { api, ApiError, type KasBundleStatus } from '../api/client'
import { probe, status } from './KiroPrerequisiteGateTestUtils'

const WAIT = { timeout: 5_000 }

function engine(over: Partial<KasBundleStatus> = {}): KasBundleStatus {
  return {
    enabled: false,
    pinned_version: '0.66.33',
    runs_version: '0.66.33',
    installed: null,
    installing: false,
    progress: { done: 0, total: 0 },
    error: '',
    route: null,
    ...over,
  }
}

const kasRow = (over = {}) => probe({ id: 'kas', policy_id: 'kas', independent_setup: false, ...over })

/** An LTS build with KAS on Crew's own engine, as the gateway reports it. */
const LTS_BUNDLE = { kas_bundle_route: true, kiro_cli_offered: false } as const

/** A first-run LTS host with no OS sandbox: the case that showed "Get Kiro CLI". */
const noSandbox = {
  installed: false,
  sandbox_backend_available: false,
  unsandboxed_exec_permitted: false,
}

const render = () => renderWithProviders(
  <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
)

describe('KiroPrerequisiteGate: KAS on Crew\'s own engine', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    localStorage.clear()
    vi.mocked(api.repairKiroPrerequisiteSpecs).mockResolvedValue(status({ ...LTS_BUNDLE }))
    vi.mocked(api.kasBundleInstall).mockResolvedValue(engine({ installing: true }))
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: {} })
    vi.mocked(api.acpBackends).mockResolvedValue({ backends: [kasRow()] })
    vi.mocked(api.kasBundleStatus).mockResolvedValue(engine())
    vi.mocked(api.acpBackendRecheck).mockResolvedValue({ backend: kasRow() })
  })

  it('names the sandbox and offers no Kiro CLI when the host cannot sandbox', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({ ...noSandbox, ...LTS_BUNDLE }))
    render()

    const reason = await screen.findByTestId('kas-setup-reason', {}, WAIT)
    expect(reason).toHaveTextContent('This host cannot provide that sandbox right now')
    expect(screen.getByRole('heading', { name: 'Set up Kiro Agent' })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Get Kiro CLI' })).not.toBeInTheDocument()
    expect(document.body).not.toHaveTextContent(/Kiro CLI/)
  })

  it('keeps the Get Kiro CLI card for the same status off the bundle route', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status(noSandbox))
    render()

    expect(await screen.findByRole('heading', { name: 'Get Kiro CLI' }, WAIT)).toBeInTheDocument()
    expect(screen.queryByTestId('kas-setup')).not.toBeInTheDocument()
  })

  it('names missing agent specs on a first run and Check again repairs them', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: false,
      missing_agent_specs: ['kirocrew.json'],
      initial_setup_complete: false,
      ...LTS_BUNDLE,
    }))
    vi.mocked(api.repairKiroPrerequisiteSpecs).mockResolvedValue(status({ ...LTS_BUNDLE }))
    render()

    const reason = await screen.findByTestId('kas-setup-reason', {}, WAIT)
    expect(reason).toHaveTextContent('kirocrew setup --agent-only')
    expect(document.body).not.toHaveTextContent(/Kiro CLI|kiro-cli/)
    fireEvent.click(screen.getByTestId('kas-setup-check-again'))
    await waitFor(() => expect(api.repairKiroPrerequisiteSpecs).toHaveBeenCalledTimes(1))
  })

  it('says the check ran when Check again still finds the engine missing', async () => {
    const missing = kasRow({ installed: 'missing', missing_components: ['kas'] })
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({ ...LTS_BUNDLE }))
    vi.mocked(api.acpBackends).mockResolvedValue({ backends: [missing] })
    vi.mocked(api.acpBackendRecheck).mockResolvedValue({ backend: missing })
    render()

    fireEvent.click(await screen.findByRole('button', { name: 'Check again' }, WAIT))
    expect(await screen.findByTestId('agent-recheck-still-missing', {}, WAIT)).toHaveTextContent(
      'Checked: Kiro Agent is not ready to use on the gateway host.',
    )
  })

  it('names rejected agent specs on an established install without the Kiro CLI card', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: false,
      rejected_agent_specs: ['kirocrew.json'],
      agent_spec_rejection_detail: 'unknown field: toolAliases',
      initial_setup_complete: true,
      ...LTS_BUNDLE,
    }))
    render()

    expect(await screen.findByTestId('kas-setup-reason', {}, WAIT)).toHaveTextContent('kirocrew setup --agent-only --clean')
    expect(screen.getByTestId('kas-setup-rejected-specs')).toHaveTextContent('kirocrew.json')
    expect(screen.getByTestId('kas-setup-rejection-detail')).toHaveTextContent('unknown field: toolAliases')
    expect(document.body).not.toHaveTextContent(/Kiro CLI|kiro-cli/)
  })

  it('still names the reason when the config read fails', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({ ...noSandbox, ...LTS_BUNDLE }))
    vi.mocked(api.kirocrewConfig).mockRejectedValue(new ApiError(500, 'config unreadable'))
    render()

    expect(await screen.findByTestId('kas-setup-reason', {}, WAIT)).toHaveTextContent('This host cannot provide that sandbox right now')
  })

  it('shows the Kiro Agent card, not the Kiro CLI check error, when a leftover kiro-cli fails its probe', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      probe_error: 'kiro-cli --version exited 1',
      missing_agent_specs: ['kirocrew.json'],
      ...LTS_BUNDLE,
    }))
    render()

    expect(await screen.findByTestId('kas-setup-reason', {}, WAIT)).toHaveTextContent('kirocrew setup --agent-only')
    expect(document.body).not.toHaveTextContent(/kiro-cli --version/)
  })

  it('retries a failed config read from Check again', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({ ...noSandbox, ...LTS_BUNDLE }))
    vi.mocked(api.kirocrewConfig).mockRejectedValue(new ApiError(500, 'config unreadable'))
    render()

    fireEvent.click(await screen.findByTestId('kas-setup-check-again', {}, WAIT))
    await waitFor(() => expect(api.kirocrewConfig).toHaveBeenCalledTimes(2))
  })

  it('shows a failed spec repair beside its button while the engine download failed', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      missing_agent_specs: ['kirocrew.json'],
      ...LTS_BUNDLE,
    }))
    // The host can install the engine, so its row reads installed while the download failed.
    vi.mocked(api.kasBundleStatus).mockResolvedValue(engine({ error: 'Kiro Crew could not install its KAS engine: offline.' }))
    vi.mocked(api.repairKiroPrerequisiteSpecs).mockRejectedValue(new ApiError(500, 'agents dir not writable'))
    render()

    await screen.findByTestId('kas-setup-engine-failed', {}, WAIT)
    fireEvent.click(screen.getByTestId('kas-setup-check-again'))
    expect(await screen.findByTestId('kas-setup-repair-error', {}, WAIT)).toHaveTextContent('agents dir not writable')
  })

  it('keeps the spec repair on Check again when the sandbox reason is shown first', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      ...noSandbox,
      missing_agent_specs: ['kirocrew.json'],
      initial_setup_complete: true,
      ...LTS_BUNDLE,
    }))
    render()

    const reason = await screen.findByTestId('kas-setup-reason', {}, WAIT)
    expect(reason).toHaveTextContent('This host cannot provide that sandbox right now')
    expect(reason).toHaveTextContent('kirocrew setup --agent-only')
    fireEvent.click(screen.getByTestId('kas-setup-check-again'))
    await waitFor(() => expect(api.repairKiroPrerequisiteSpecs).toHaveBeenCalledTimes(1))
  })

  it('keeps the other-agents picker, with no Kiro CLI fallback, beside the Kiro Agent card', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({ ...noSandbox, ...LTS_BUNDLE }))
    render()

    await screen.findByTestId('kas-setup-reason', {}, WAIT)
    fireEvent.click(screen.getByRole('button', { name: 'Use other coding agents' }))
    expect(await screen.findByTestId('other-coding-agents', {}, WAIT)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Use Kiro CLI instead' })).not.toBeInTheDocument()
  })

  it('shows the host sandbox diagnosis, with no Kiro CLI step, when a leftover kiro-cli reports the sandbox unavailable', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      sandbox_unavailable: true,
      sandbox_failure_kind: 'no_backend',
      sandbox_remedy: 'userns_cap_zero',
      missing_agent_specs: ['kirocrew.json'],
      ...LTS_BUNDLE,
    }))
    render()

    expect(await screen.findByText(/user.max_user_namespaces is 0/, {}, WAIT)).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Get Kiro CLI' })).not.toBeInTheDocument()
  })

  it('shows another LTS harness its own reason, never the Get Kiro CLI card', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({ kiro_cli_offered: false }))
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { acp_backend: 'claude' } })
    vi.mocked(api.acpBackends).mockResolvedValue({
      backends: [probe({ installed: 'missing', install_command: 'npm install -g @zed-industries/claude-code-acp' })],
    })
    render()

    expect(await screen.findByRole('heading', { name: 'Set up Claude Code' }, WAIT)).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Get Kiro CLI' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Use Kiro CLI instead' })).not.toBeInTheDocument()
  })

  it('does not stop another LTS harness on a leftover kiro-cli that is too old or fails its probe', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      kiro_cli_offered: false, installed: true, acp_supported: false, probe_error: 'kiro-cli acp --help exited 2',
    }))
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { acp_backend: 'claude' } })
    vi.mocked(api.acpBackends).mockResolvedValue({
      backends: [probe({ installed: 'missing', install_command: 'npm install -g @zed-industries/claude-code-acp' })],
    })
    render()

    expect(await screen.findByRole('heading', { name: 'Set up Claude Code' }, WAIT)).toBeInTheDocument()
    expect(screen.queryByText(/Update Kiro CLI/)).not.toBeInTheDocument()
    expect(screen.queryByTestId('kiro-gate-status-error')).not.toBeInTheDocument()
  })

  it('shows a failed LTS status read before reading its sandbox facts', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      ...LTS_BUNDLE, ...noSandbox, status_check_failed: true, probe_error: 'OSError: audit write failed',
    }))
    render()

    expect(await screen.findByTestId('kiro-gate-status-error', {}, WAIT)).toHaveTextContent('audit write failed')
    expect(screen.queryByTestId('kas-setup-reason')).not.toBeInTheDocument()
    expect(document.body).not.toHaveTextContent(/Kiro CLI/)
  })

  it('names a failed config read on the Kiro Agent card', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({ ...noSandbox, ...LTS_BUNDLE }))
    vi.mocked(api.kirocrewConfig).mockRejectedValue(new ApiError(500, 'config unreadable'))
    render()

    expect(await screen.findByTestId('kiro-gate-config-error', {}, WAIT)).toBeInTheDocument()
  })

  it('says the engine state is unknown when its status read fails', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({ ...noSandbox, ...LTS_BUNDLE }))
    vi.mocked(api.kasBundleStatus).mockRejectedValue(new ApiError(500, 'boom'))
    render()

    expect(await screen.findByTestId('kas-setup-engine-status-error', {}, WAIT)).toBeInTheDocument()
    expect(screen.queryByTestId('kas-setup-engine-downloading')).not.toBeInTheDocument()
  })

  it('keeps the first-run missing-spec case on the Kiro CLI card off the bundle route', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: false,
      missing_agent_specs: ['kirocrew.json'],
      initial_setup_complete: false,
    }))
    render()

    expect(await screen.findByRole('heading', { name: 'Get Kiro CLI' }, WAIT)).toBeInTheDocument()
  })

  it('asks a non-owner to have setup finished, naming no Kiro CLI install', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({ setup_allowed: false, ...LTS_BUNDLE }))
    // A non-owner's harness probe is refused, as the gateway does.
    vi.mocked(api.acpBackends).mockRejectedValue(new ApiError(403, 'forbidden'))
    render()

    expect(await screen.findByText(/owner to finish setup on this gateway/, {}, WAIT)).toBeInTheDocument()
    expect(document.body).not.toHaveTextContent(/Kiro CLI/)
  })

  it('keeps the non-owner Kiro CLI text off the bundle route', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({ setup_allowed: false }))
    // A non-owner's harness probe is refused, as the gateway does.
    vi.mocked(api.acpBackends).mockRejectedValue(new ApiError(403, 'forbidden'))
    render()

    expect(await screen.findByText(/owner to install Kiro CLI/, {}, WAIT)).toBeInTheDocument()
  })

  it('shows the engine download and waits while it runs', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({ ...noSandbox, ...LTS_BUNDLE }))
    vi.mocked(api.acpBackends).mockResolvedValue({ backends: [kasRow({ installed: 'unknown' })] })
    vi.mocked(api.kasBundleStatus).mockResolvedValue(engine({ installing: true, progress: { done: 25, total: 100 } }))
    render()

    const notice = await screen.findByTestId('kas-setup-engine-downloading', {}, WAIT)
    expect(notice.textContent).toMatch(/Downloading .*Kiro Agent engine/)
    expect(screen.queryByRole('button', { name: 'Check again' })).not.toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Get Kiro CLI' })).not.toBeInTheDocument()
    expect(screen.queryByText('Dashboard loaded')).not.toBeInTheDocument()
  })

  it('shows a failed engine download with Retry', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({ ...noSandbox, ...LTS_BUNDLE }))
    vi.mocked(api.acpBackends).mockResolvedValue({ backends: [kasRow({ installed: 'missing' })] })
    vi.mocked(api.kasBundleStatus).mockResolvedValue(engine({
      error: 'Kiro Crew could not install its KAS engine: offline. Then retry: run `kirocrew kas install` in a terminal, or press Retry in the dashboard.',
    }))
    vi.mocked(api.kasBundleInstall).mockResolvedValue(engine({ installing: true }))
    render()

    const failed = await screen.findByTestId('kas-setup-engine-failed', {}, WAIT)
    expect(failed).toHaveTextContent('kirocrew kas install')
    expect(screen.queryByRole('heading', { name: 'Get Kiro CLI' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByTestId('kas-setup-engine-retry'))
    await waitFor(() => expect(api.kasBundleInstall).toHaveBeenCalledTimes(1))
    expect(await screen.findByTestId('kas-setup-engine-downloading', {}, WAIT)).toBeInTheDocument()
  })

  it('offers no Retry on a host that cannot run the engine', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({ ...noSandbox, ...LTS_BUNDLE }))
    vi.mocked(api.acpBackends).mockResolvedValue({ backends: [kasRow({ installed: 'missing' })] })
    vi.mocked(api.kasBundleStatus).mockResolvedValue(engine({
      error: 'Kiro Crew cannot install its KAS engine: glibc 2.17 is too old.',
      host_unsupported: 'glibc 2.17 is too old',
    }))
    render()

    expect(await screen.findByTestId('kas-setup-engine-failed', {}, WAIT)).toBeInTheDocument()
    expect(screen.queryByTestId('kas-setup-engine-retry')).not.toBeInTheDocument()
  })

  it('names a host that cannot run the engine before any install was tried', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({ ...LTS_BUNDLE }))
    vi.mocked(api.acpBackends).mockResolvedValue({ backends: [kasRow({ installed: 'missing', install_command: 'kirocrew kas install' })] })
    vi.mocked(api.kasBundleStatus).mockResolvedValue(engine({ host_unsupported: 'glibc 2.17 is below the engine floor' }))
    render()

    expect(await screen.findByTestId('kas-setup-engine-failed', {}, WAIT)).toHaveTextContent('glibc 2.17 is below the engine floor')
    expect(screen.queryByTestId('kas-setup-engine-retry')).not.toBeInTheDocument()
    expect(document.body).not.toHaveTextContent('kirocrew kas install')
  })

  it('does not hold an established install on an old kiro-cli it does not run', () => {
    const old = { initial_setup_complete: true, acp_supported: false }
    expect(kiroPrerequisiteIsBlocking(status({ ...old, ...LTS_BUNDLE }), true)).toBe(false)
    expect(kiroPrerequisiteIsBlocking(status(old), true)).toBe(true)
    // An LTS build on kiro-cli's relay runs that kiro-cli, so its update card still holds.
    expect(kiroPrerequisiteIsBlocking(status({ ...old, kiro_cli_offered: false }), true)).toBe(true)
  })

  it('keeps the Update Kiro CLI card for an LTS build on kiro-cli\'s relay', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true, acp_supported: false, kiro_cli_offered: false,
    }))
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { acp_backend: 'kas' } })
    render()

    expect(await screen.findByText(/Update Kiro CLI/, {}, WAIT)).toBeInTheDocument()
  })

  it('names no Kiro CLI when a later load of an LTS build cannot read its status', async () => {
    localStorage.setItem('kirocrew:lts-edition', '1')
    vi.mocked(api.kiroPrerequisite).mockRejectedValue(new ApiError(502, 'bad gateway'))
    render()

    expect(await screen.findByTestId('kiro-gate-status-error', {}, WAIT)).toBeInTheDocument()
    expect(document.body).not.toHaveTextContent(/Kiro CLI/)
  })

  it('does not stop on an old kiro-cli it does not run', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({ acp_supported: false, ...LTS_BUNDLE }))
    render()

    expect(await screen.findByText('Dashboard loaded', {}, WAIT)).toBeInTheDocument()
    expect(screen.queryByText(/Update Kiro CLI/)).not.toBeInTheDocument()
  })
})

/** An `oss` build where nothing runs kiro-cli: no `kiro_cli_offered`, unlike LTS. */
const OSS_ENGINE_ONLY = { kas_bundle_route: true, kiro_cli_unused: true } as const

describe('KiroPrerequisiteGate: an oss first run where nothing runs kiro-cli', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    localStorage.clear()
    vi.mocked(api.kasBundleInstall).mockResolvedValue(engine({ installing: true }))
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { acp_backend: 'kas' } })
    vi.mocked(api.acpBackends).mockResolvedValue({ backends: [kasRow()] })
    vi.mocked(api.kasBundleStatus).mockResolvedValue(engine())
    vi.mocked(api.acpBackendRecheck).mockResolvedValue({ backend: kasRow() })
  })

  it('shows the KAS setup, not the Update Kiro CLI card, beside an old kiro-cli', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      ...noSandbox, installed: true, acp_supported: false, initial_setup_complete: false,
      ...OSS_ENGINE_ONLY,
    }))
    render()

    expect(await screen.findByTestId('kas-setup', {}, WAIT)).toBeInTheDocument()
    expect(screen.queryByText(/Update Kiro CLI/)).not.toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Get Kiro CLI' })).not.toBeInTheDocument()
    expect(api.updateKiroPrerequisiteCli).not.toHaveBeenCalled()
    // Not an LTS build: nothing records one.
    expect(localStorage.getItem('kirocrew:lts-edition')).toBeNull()
  })

  const PROFILE = '/mnt/kc/kirocrew sandbox install-profile --path /opt/KiroCrew.AppImage'

  it.each([
    { label: 'an AppArmor denial', over: { sandbox_remedy: 'apparmor_userns' }, commands: ['kirocrew service install', 'kirocrew doctor'] },
    { label: 'an AppArmor denial on an AppImage', over: { sandbox_remedy: 'apparmor_userns', sandbox_fix_command: PROFILE }, commands: [PROFILE] },
    { label: 'another sandbox failure on an AppImage', over: { sandbox_remedy: 'userns_cap_zero', sandbox_fix_command: '/mnt/kc/kirocrew doctor' }, commands: ['/mnt/kc/kirocrew doctor'] },
  ])('leads the first run with the sandbox and runnable commands on $label', async ({ over, commands }) => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      ...noSandbox, initial_setup_complete: false, ...OSS_ENGINE_ONLY, ...over,
    }))
    render()

    await screen.findByTestId('kas-setup-reason', {}, WAIT)
    const card = screen.getByTestId('kas-setup')
    expect(within(card).getByRole('heading', { name: 'Sandbox unavailable' })).toBeInTheDocument()
    expect(screen.getByText(/isolates the agent in an OS-level sandbox/)).toBeInTheDocument()
    expect(screen.queryByText('Your crew is almost ready')).not.toBeInTheDocument()
    expect(within(card).getAllByText(/kirocrew /, { selector: 'code' }).map(c => c.textContent)).toEqual(commands)
    expect(document.body).not.toHaveTextContent(/Kiro CLI/)
  })

  it('keeps the Kiro Agent heading on a team pod, whose hint names the setting', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      ...noSandbox, initial_setup_complete: false, ...OSS_ENGINE_ONLY, container_boundary_hint: true,
    }))
    render()

    await screen.findByTestId('workload-pod-no-sandbox', {}, WAIT)
    expect(within(screen.getByTestId('kas-setup')).getByRole('heading', { name: 'Kiro Agent' })).toBeInTheDocument()
  })

  it('shows another harness its own setup, never a Kiro CLI card', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { acp_backend: 'claude' } })
    vi.mocked(api.acpBackends).mockResolvedValue({
      backends: [kasRow(), probe({ id: 'claude', name: 'Claude Code', policy_id: 'claude' })],
    })
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      ...noSandbox, acp_supported: false, initial_setup_complete: false,
      kas_bundle_route: false, kiro_cli_unused: true,
    }))
    render()

    expect(await screen.findByRole('heading', { name: 'Set up Claude Code' }, WAIT)).toBeInTheDocument()
    expect(screen.queryByText(/Update Kiro CLI/)).not.toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Get Kiro CLI' })).not.toBeInTheDocument()
  })

  it('does not block an established install on an old kiro-cli it does not run', () => {
    const old = { initial_setup_complete: true, acp_supported: false }
    expect(kiroPrerequisiteIsBlocking(status({ ...old, kiro_cli_unused: true }), true)).toBe(false)
  })

  it('names the policy refusal on the Kiro Agent card, never the dashboard, where a policy denies every harness', async () => {
    // A ready, sandboxed host whose KAS row would otherwise finish setup.
    vi.mocked(api.acpBackends).mockResolvedValue({ backends: [kasRow({ installed: 'installed' })] })
    vi.mocked(api.kasBundleStatus).mockResolvedValue(engine({ installed: { version: '0.66.33' } as never }))
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      initial_setup_complete: false, sandbox_backend_available: true,
      ...OSS_ENGINE_ONLY, policy_denies_every_harness: true,
    }))
    render()

    expect(await screen.findByTestId('kiro-gate-policy-denied', {}, WAIT)).toHaveTextContent('Blocked by policy')
    expect(screen.queryByText('Dashboard loaded')).not.toBeInTheDocument()
  })

  const REFUSAL = 'policy_denies_every_harness: ask the administrator.'

  it('tells a non-owner the policy refusal, not that the owner must finish setup', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      initial_setup_complete: false, setup_allowed: false,
      ...OSS_ENGINE_ONLY, policy_denies_every_harness: true, policy_refusal: REFUSAL,
    }))
    render()

    expect(await screen.findByTestId('kiro-gate-policy-denied', {}, WAIT)).toHaveTextContent(REFUSAL)
    expect(screen.queryByText(/owner needs to finish setup/)).not.toBeInTheDocument()
  })

  it('keeps the policy refusal for the owner when the harness rows cannot be read', async () => {
    vi.mocked(api.acpBackends).mockRejectedValue(new Error('backends read failed'))
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      initial_setup_complete: false, sandbox_backend_available: true,
      ...OSS_ENGINE_ONLY, policy_denies_every_harness: true, policy_refusal: REFUSAL,
    }))
    render()

    expect(await screen.findByTestId('kiro-gate-policy-denied', {}, WAIT)).toHaveTextContent(REFUSAL)
    expect(screen.queryByTestId('kas-setup')).not.toBeInTheDocument()
  })

  it('reads the policy before a probe error and a Kiro CLI update', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { acp_backend: 'claude' } })
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      initial_setup_complete: false, acp_supported: false, probe_error: 'kiro-cli exited 2',
      policy_denies_every_harness: true, policy_refusal: REFUSAL,
    }))
    render()

    expect(await screen.findByTestId('kiro-gate-policy-denied', {}, WAIT)).toHaveTextContent(REFUSAL)
    expect(screen.queryByText(/Update Kiro CLI/)).not.toBeInTheDocument()
    expect(screen.queryByTestId('kiro-gate-status-error')).not.toBeInTheDocument()
  })

  it('keeps an established install on its dashboard, as every first-run screen does', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      initial_setup_complete: true, ...OSS_ENGINE_ONLY, policy_denies_every_harness: true,
    }))
    render()

    expect(await screen.findByText('Dashboard loaded', {}, WAIT)).toBeInTheDocument()
  })
})
