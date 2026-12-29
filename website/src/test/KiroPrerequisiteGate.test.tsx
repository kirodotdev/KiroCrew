/**
 * KiroPrerequisiteGate: the Kiro CLI checks -- the refetch cadence, sign-in and
 * owner handling, the first-run lifecycle and its diagnostics, agent-spec repair,
 * and the sandbox verdicts and their remedies. Choosing another agent is in
 * KiroPrerequisiteGate.agentChoice.test.tsx, and the agent picker's copy and Use
 * eligibility in KiroPrerequisiteGate.agentPicker.test.tsx; the status and probe
 * fixtures they share live in KiroPrerequisiteGateTestUtils.tsx.
 */
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import type { KiroPrerequisiteStatus } from '../api/client'
import KiroPrerequisiteGate, {
  acpBackendsRefetchInterval,
  asSentence,
  kiroPrerequisiteIsBlocking,
  kiroPrerequisiteRefetchInterval,
} from '../components/KiroPrerequisiteGate'
import { renderWithProviders } from './helpers'

vi.mock('../utils/clipboard', () => ({
  copyToClipboard: vi.fn().mockResolvedValue(true),
  copyCode: vi.fn(),
}))

vi.mock('../api/client', async () => ({
  // The REAL ApiError, not a stand-in: the shared `setupMarkerError*` /
  // `agentChoiceSaved` helpers in `api/acpBackend` narrow with `instanceof`
  // against `api/apiError`, so an error the test builds has to be that same
  // class or every marker-write assertion silently reads `null`. `apiError` is
  // the side-effect-free split, so importing it here pulls in none of client's
  // transport graph.
  ApiError: (await import('../api/apiError')).ApiError,
  api: {
    kiroPrerequisite: vi.fn(),
    repairKiroPrerequisiteSpecs: vi.fn(),
    kirocrewConfig: vi.fn(),
    acpBackends: vi.fn(),
    acpBackendRecheck: vi.fn(),
    patchConfig: vi.fn(),
  },
}))

vi.mock('../providers/adapters/acp', () => ({ clearCachedModels: vi.fn(), rereadModelsAfterSwitch: vi.fn() }))

import { api, ApiError } from '../api/client'
import { probe, status } from './KiroPrerequisiteGateTestUtils'
import { noteSignInCommand } from '../api/signInCommand'

// The Pod remedy block is real nested YAML. Matched on the code element's exact
// text: RTL's default matcher collapses whitespace, which would hide a lost
// newline or indentation — exactly the defect that makes a paste invalid.
const POD_YAML = 'securityContext:\n  appArmorProfile:\n    type: Unconfined'
const podBlock = () =>
  screen.getByText((_, el) => el?.tagName === 'CODE' && el.textContent === POD_YAML)

describe('KiroPrerequisiteGate', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    // The gate remembers first-run completion in localStorage, so each case
    // must start from a clean slate or a prior test's completion would leak in
    // and silently bypass the setup assertions.
    localStorage.clear()
    // Default: Kiro CLI is the configured agent and no other harness is listed,
    // so every pre-existing case exercises the Kiro checks exactly as before.
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { acp_backend: 'kiro' } })
    vi.mocked(api.acpBackends).mockResolvedValue({ backends: [] })
  })

  it('keeps a slow readiness poll after setup so later sign-out is detected', () => {
    expect(kiroPrerequisiteRefetchInterval(status({ ready: true }))).toBe(30_000)
    expect(kiroPrerequisiteRefetchInterval(status({ initial_setup_complete: true }))).toBe(30_000)
  })

  it('polls the host faster while the first-run gate blocks the dashboard', () => {
    // The gate is what the user stares at while they install Kiro CLI from
    // kiro.dev and sign in. Neither step touches the gateway, so the gate has to
    // keep asking or it can never lift on its own.
    expect(kiroPrerequisiteIsBlocking(status())).toBe(true)
    expect(kiroPrerequisiteRefetchInterval(status())).toBe(5_000)

    // Not blocking: ready, a returning user, and a non-owner each have their own
    // screen and must not drive a host probe every 5s.
    expect(kiroPrerequisiteIsBlocking(status({ ready: true }))).toBe(false)
    expect(kiroPrerequisiteIsBlocking(status({ initial_setup_complete: true }))).toBe(false)
    expect(kiroPrerequisiteIsBlocking(status({ setup_allowed: false }))).toBe(false)
    expect(kiroPrerequisiteIsBlocking(undefined)).toBe(false)
  })

  it('keeps probing while the out-of-date card blocks an established install', () => {
    // A terminal `kiro-cli update` touches no gateway, so a latch-reading poll
    // would hold the card until Check again.
    const tooOld = status({ installed: true, initial_setup_complete: true, acp_supported: false })
    expect(kiroPrerequisiteIsBlocking(tooOld, true)).toBe(true)
    expect(kiroPrerequisiteRefetchInterval(tooOld, true)).toBe(5_000)
    // A non-owner sees the owner screen and must not drive host probes.
    expect(kiroPrerequisiteIsBlocking({ ...tooOld, setup_allowed: false }, true)).toBe(false)
    // Another harness's user sees the dashboard, not the card: no forced probes.
    expect(kiroPrerequisiteIsBlocking(tooOld, false)).toBe(false)
    expect(kiroPrerequisiteRefetchInterval(tooOld, false)).toBe(30_000)
  })

  it('polls the harness probe at the server\'s cache rate, and only behind a setup screen', () => {
    const missing = probe({ installed: 'missing' })
    // The endpoint serves a 30s cache (backend_install.CACHE_TTL_SECONDS), the
    // same one Settings → Agent Backend polls at 30s; asking faster returns the
    // same bytes. The per-agent Check again is the route for someone who cannot wait.
    expect(acpBackendsRefetchInterval(status(), false, undefined)).toBe(30_000)
    expect(acpBackendsRefetchInterval(status(), true, missing)).toBe(30_000)
    // A configured agent that is usable opens the dashboard: nothing left to poll.
    expect(acpBackendsRefetchInterval(status(), true, probe())).toBe(false)
    // An ESTABLISHED install renders the dashboard whatever the probe says about
    // a configured agent, so a missing one must not be re-probed forever behind
    // a screen nobody is looking at — the first turn reports it, in context.
    expect(acpBackendsRefetchInterval(status({ initial_setup_complete: true }), true, missing)).toBe(false)
    expect(acpBackendsRefetchInterval(status({ ready: true }), false, undefined)).toBe(false)
    expect(acpBackendsRefetchInterval(status({ setup_allowed: false }), false, undefined)).toBe(false)
    expect(acpBackendsRefetchInterval(undefined, false, undefined)).toBe(false)
  })

  it('admits a KAS first run on kiro-cli ACP support, matching the marker', () => {
    // KAS is kiro-cli's relay: it completes on kiro-cli ACP support, the SAME
    // rule record_independent_backend_setup enforces before writing the marker.
    // A gateway that reports acp_supported opens the dashboard (nothing left to poll).
    const kas = probe({ id: 'kas', policy_id: 'kas', independent_setup: false })
    expect(acpBackendsRefetchInterval(status(), true, kas)).toBe(false)
    // A too-old kiro-cli (acp_supported false) refuses KAS — keep polling. This
    // is the case the marker also refuses, so the two cannot drift.
    expect(acpBackendsRefetchInterval(status({ acp_supported: false }), true, kas)).toBe(30_000)
    // KAS loads Kiro Crew's agent specs: a missing or rejected spec keeps the
    // gate on its repair card instead of opening the dashboard.
    expect(acpBackendsRefetchInterval(status({ missing_agent_specs: ['kirocrew-lite'] }), true, kas)).toBe(30_000)
    expect(acpBackendsRefetchInterval(status({ rejected_agent_specs: ['kirocrew'] }), true, kas)).toBe(30_000)
    // Only KAS takes the acp_supported rule: any other backend without
    // independent_setup keeps polling, exactly as the marker refuses it.
    const other = probe({ id: 'goose', policy_id: 'goose', independent_setup: false })
    expect(acpBackendsRefetchInterval(status(), true, other)).toBe(30_000)
  })

  it('forces a real host probe on the blocking gate, not a latched read', async () => {
    // The status endpoint serves the boot-time LATCH unless refresh is set, so a
    // poll that omits it can never observe a CLI the user just installed. Driven
    // by an explicit refetch rather than by waiting out the interval, so the
    // assertion is about the force decision and not about elapsed time.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status())

    const rendered = renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    await screen.findByText(/Get a coding agent running on the/)
    // Cold mount has no cached status, so it reads the latch.
    expect(vi.mocked(api.kiroPrerequisite).mock.calls[0][0]).toBe(false)

    await rendered.queryClient.invalidateQueries({ queryKey: ['kiro-prerequisite'] })

    // Every later fetch sees a cached status that reports the gate as blocking, so
    // it probes the host — as 'auto', the coalesced mode, NOT the human 'explicit'.
    await waitFor(() => expect(
      vi.mocked(api.kiroPrerequisite).mock.calls.some(([refresh]) => refresh === 'auto'),
    ).toBe(true))
    expect(vi.mocked(api.kiroPrerequisite).mock.calls.some(([r]) => r === 'explicit'))
      .toBe(false)
  })

  it('sends the human Check again as the uncoalesced explicit mode', async () => {
    // A button that can be answered from a cache looks broken, so the click must
    // be distinguishable from the automatic poll at the API boundary.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({ installed: true }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    fireEvent.click(await screen.findByRole('button', { name: 'Check sign-in again' }))

    await waitFor(() => expect(
      vi.mocked(api.kiroPrerequisite).mock.calls.some(([refresh]) => refresh === 'explicit'),
    ).toBe(true))
  })

  it('lifts the gate as soon as detection reports a signed-in CLI', async () => {
    // "Guard until sign-in succeeds" in one assertion: the same mounted gate goes
    // from blocking to rendering the app on a later poll, with no reload.
    vi.mocked(api.kiroPrerequisite)
      .mockResolvedValueOnce(status())
      .mockResolvedValue(status({
        installed: true,
        authenticated: true,
        ready: true,
        initial_setup_complete: true,
      }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText(/Get a coding agent running on the/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Check again for Kiro CLI' }))
    expect(await screen.findByText('Dashboard loaded')).toBeInTheDocument()
  })

  it('renders the application immediately when Kiro is ready', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      authenticated: true,
      ready: true,
    }))

    renderWithProviders(
      <KiroPrerequisiteGate>
        <div>Dashboard loaded</div>
      </KiroPrerequisiteGate>,
    )

    expect(await screen.findByText('Dashboard loaded')).toBeInTheDocument()
    expect(screen.queryByText('Set up Kiro')).not.toBeInTheDocument()
  })

  it('sends the user to Kiro CLI setup instead of installing anything', async () => {
    // Kiro Crew does not install Kiro CLI. A missing CLI must offer a link to
    // Kiro's own setup page and NO install action of any kind, so there is
    // nothing for the user to press that would download and run a script.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({ platform: 'Windows' }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText(/Get a coding agent running on the/)).toBeInTheDocument()
    expect((await screen.findAllByText(/Windows gateway host/)).length).toBeGreaterThan(0)

    const setupLink = screen.getByRole('link', { name: /Open Kiro CLI setup/ })
    expect(setupLink).toHaveAttribute('href', 'https://kiro.dev/cli/')
    expect(setupLink).toHaveAttribute('target', '_blank')
    expect(setupLink).toHaveAttribute('rel', expect.stringContaining('noopener'))
    expect(screen.queryByRole('button', { name: /Install Kiro CLI/ })).not.toBeInTheDocument()
    // No sign-in action exists at all — the user signs in with Kiro CLI.
    expect(screen.queryByRole('button', { name: 'Sign in to Kiro' })).not.toBeInTheDocument()
  })

  it('pins its footer actions to the bottom of the scrolling scrim on a phone', async () => {
    // Same stacked layout as the onboarding chapters: without the pinned
    // footer the actions sit below the fold under the browser toolbar. The
    // Kiro-missing screen carries its Check again inside the Kiro CLI card and
    // has no footer, so this uses a screen that still has one: the sandbox
    // verdict, whose only action is the footer's retry.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      sandbox_unavailable: true,
      sandbox_failure_kind: 'no_backend',
    }))
    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )
    const footer = await screen.findByTestId('gate-footer')
    const cls = footer.className.split(/\s+/)
    expect(cls).toEqual(expect.arrayContaining(['sticky', 'bottom-0', 'bg-card', 'sm:static']))
    expect(footer.className).toContain('var(--safe-area-bottom)')
  })

  it.each([
    { label: 'a workload pod', workload: true, kind: 'no_backend', backend: 'kiro', shown: true },
    { label: 'a host that is not a workload pod', workload: false, kind: 'no_backend', backend: 'kiro', shown: false },
    { label: 'a workload pod with a transient failure', workload: true, kind: 'transient', backend: 'kiro', shown: false },
    // An enforced harness stays blocked with no backend whatever the opt-in.
    { label: 'a workload pod whose configured agent the opt-in cannot unblock', workload: true, kind: 'no_backend', backend: 'codex', shown: false },
  ])('the sandbox screen names the unsandboxed setting only for $label with no backend', async ({ workload, kind, backend, shown }) => {
    // A container image with kiro-cli reaches this screen before any agent picker.
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { acp_backend: backend } })
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      sandbox_unavailable: true,
      sandbox_failure_kind: kind,
      sandbox_backend_available: false,
      unsandboxed_exec_permitted: false,
      container_boundary_hint: workload,
      sandbox_blocked_backends: ['codex'],
    }))
    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )
    await screen.findByRole('heading', { name: 'The agent sandbox could not be started' })
    await waitFor(() => expect(api.kirocrewConfig).toHaveBeenCalled())
    if (!shown) {
      await waitFor(() => expect(screen.queryByTestId('workload-pod-no-sandbox')).toBeNull())
      return
    }
    expect(await screen.findByTestId('workload-pod-no-sandbox')).toHaveTextContent('Kubernetes Restricted pod')
    expect(screen.getByText('kirocrew config set agent.sandbox_allow_unsandboxed_exec true', { selector: 'code' })).toBeInTheDocument()
  })

  it('tells an installed-but-signed-out CLI to sign in via Kiro CLI', async () => {
    // Any Kiro CLI that runs is usable regardless of install source, so this
    // state must show the sign-in instruction and the exact command — and no
    // action that would sign the user in on their behalf.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      authenticated: false,
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText(/Kiro CLI is installed.*Finish signing in/))
      .toBeInTheDocument()
    // The command is rendered verbatim so it can be copied and typed.
    expect(screen.getByText('kiro-cli login').tagName).toBe('CODE')
    // Both tiers are offered, each under a label naming which account it signs
    // into. The sign-in page presents a free Builder ID as a peer of
    // organization SSO, so a gate that showed only the bare command would let an
    // SSO user authenticate into the wrong tier and discover it later as
    // missing models.
    expect(screen.getByText('kiro-cli login --use-device-flow --license pro').tagName)
      .toBe('CODE')
    expect(screen.getByText(/Personal account/)).toBeInTheDocument()
    expect(screen.getByText(/Organization SSO/)).toBeInTheDocument()
    // The only action is a re-check.
    expect(screen.getByRole('button', { name: 'Check sign-in again' })).toBeEnabled()
    expect(screen.queryByRole('button', { name: 'Sign in to Kiro' })).not.toBeInTheDocument()
    expect(screen.queryByText(/unverified executable/)).not.toBeInTheDocument()
    // A PATH install: bare commands, nothing muted, no bundled-copy hint.
    expect(screen.queryByText(/desktop app.s own copy of Kiro CLI/)).not.toBeInTheDocument()
  })

  it('explains then mutes the shared bundled path', async () => {
    // A desktop install resolves the app's own kiro-cli, which is not on the
    // user's PATH, so both commands open with the same quoted absolute path and
    // differ only after `login`. Two full lines read as one command shown twice,
    // so the shared run is muted and the tail carries the weight; the copied
    // text is still the whole command. The hint saying what the path is applies
    // to both commands equally, so it appears ONCE before either path is read.
    const bin =
      "'/Applications/Kiro Crew.app/Contents/Resources/backend-dist/kiro-cli/kiro-cli-chat'"
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      authenticated: false,
      bundled_cli: true,
      login_command: `${bin} login`,
      sso_login_command: `${bin} login --use-device-flow --license pro`,
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    await screen.findByText(/Kiro CLI is installed.*Finish signing in/)
    const codes = screen.getAllByText(
      (_, el) => el?.tagName === 'CODE' && (el.textContent ?? '').startsWith(bin),
    )
    expect(codes.map((c) => c.textContent)).toEqual([
      `${bin} login`,
      `${bin} login --use-device-flow --license pro`,
    ])
    for (const code of codes) {
      expect(code.querySelector('span.text-muted')?.textContent).toBe(`${bin} `)
    }
    const hints = screen.getAllByText(/desktop app.s own copy of Kiro CLI.*exactly as shown/)
    expect(hints).toHaveLength(1)
    expect(
      hints[0].compareDocumentPosition(codes[0]) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy()
    // The commands put a third name on a page that otherwise says "Kiro CLI";
    // the hint names that binary so the reader can match it to the path.
    expect(hints[0].textContent).toContain('Kiro CLI (kiro-cli-chat)')
    expect(screen.queryByText(/starts PowerShell/)).not.toBeInTheDocument()
  })

  it('on Windows the bundled hint names the PowerShell wrapper and kiro-cli.exe', async () => {
    // On Windows the shared muted run is a powershell.exe call that switches off
    // the CLI's self-update before running the bundled exe, not a bare path, so
    // the hint says what that run does and names the executable it ends in.
    const prefix =
      'powershell.exe -NoProfile -Command "Set-Item Env:KIRO_NO_AUTO_UPDATE 1; '
      + "& 'C:\\Program Files\\Kiro Crew\\resources\\kiro-cli\\kiro-cli.exe'"
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      authenticated: false,
      bundled_cli: true,
      platform: 'Windows',
      login_command: `${prefix} login"`,
      sso_login_command: `${prefix} login --use-device-flow --license pro"`,
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    await screen.findByText(/Kiro CLI is installed.*Finish signing in/)
    const hints = screen.getAllByText(/starts PowerShell/)
    expect(hints).toHaveLength(1)
    expect(hints[0].textContent).toContain('Kiro CLI (kiro-cli.exe)')
    expect(hints[0].textContent).toMatch(/PowerShell or Command Prompt/)
    expect(screen.queryByText(/The long path is/)).not.toBeInTheDocument()
  })

  it('a copy that fails says so under the box instead of painting Copied', async () => {
    // Both clipboard paths can be denied (no API, execCommand refused). The
    // command is the only instruction on this screen, so a silent miss strands
    // the user; the failure renders through ErrorNotice and clears on success.
    const { copyToClipboard } = await import('../utils/clipboard')
    vi.mocked(copyToClipboard).mockResolvedValueOnce(false).mockResolvedValueOnce(true)
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({ installed: true }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    await screen.findByText(/Kiro CLI is installed.*Finish signing in/)
    const [button] = screen.getAllByRole('button', { name: /Copy command/ })
    fireEvent.click(button)
    const notice = await screen.findByTestId('kiro-gate-copy-failed')
    expect(notice.textContent).toMatch(/Copy failed/)
    expect(screen.queryByRole('button', { name: /Copied/ })).toBeNull()

    fireEvent.click(button)
    await waitFor(() => expect(screen.queryByTestId('kiro-gate-copy-failed')).toBeNull())
    expect(screen.getAllByRole('button', { name: /Copied/ }).length).toBeGreaterThan(0)
  })

  it('exposes no way to start a sign-in from the dashboard', async () => {
    // Kiro Crew does not authenticate for the user: there is no device-flow
    // trigger, no sign-in URL, and no device code surfaced anywhere.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({ installed: true }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    await screen.findByText(/Kiro CLI is installed.*Finish signing in/)
    expect(api).not.toHaveProperty('loginKiroPrerequisite')
    expect(screen.queryByRole('link', { name: /Open Kiro sign-in page/ })).not.toBeInTheDocument()
    // The setup link is gone once the CLI is found. The Kiro card owns its
    // re-check, without a second page-level control.
    const buttons = screen.getAllByRole('button').map(b => b.textContent || '')
    expect(buttons.filter(t => /Check sign-in again/.test(t))).toHaveLength(1)
  })

  it('shows non-owners a redacted owner-setup state', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      platform: 'gateway',
      setup_allowed: false,
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText(/gateway owner needs to finish setup/)).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /Open Kiro CLI setup/ })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Check again' })).toBeEnabled()
  })

  it('swaps the ask-the-owner body for the re-auth remedy while the auth banner is up', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      platform: 'gateway',
      setup_allowed: false,
    }))
    // The stale-owner banner element is the signal source: present at mount.
    const banner = document.createElement('div')
    banner.id = 'mc-session-expired'
    document.body.prepend(banner)
    try {
      renderWithProviders(
        <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
      )
      // One instruction, not two: eyebrow, headline, and body all name the
      // sign-in remedy instead of telling the viewer to ask someone else.
      expect(await screen.findByText(/Sign in again to continue/)).toBeInTheDocument()
      expect(screen.getByText(/Sign in required/)).toBeInTheDocument()
      expect(screen.getByText(/predates the configured owner/)).toBeInTheDocument()
      expect(screen.queryByText(/gateway owner needs to finish setup/)).not.toBeInTheDocument()
      expect(screen.queryByText(/Ask the .* owner to install/)).not.toBeInTheDocument()
      // "Check again" cannot succeed until sign-in, so the state carries no
      // retry affordance — the banner is the single action.
      expect(screen.queryByRole('button', { name: 'Check again' })).not.toBeInTheDocument()
      // Clearing the banner flips the whole surface back to the setup copy.
      act(() => { window.dispatchEvent(new CustomEvent('mc-auth-cleared')) })
      expect(await screen.findByText(/Ask the .* owner to install/)).toBeInTheDocument()
      expect(screen.getByText(/gateway owner needs to finish setup/)).toBeInTheDocument()
      expect(screen.getByRole('button', { name: 'Check again' })).toBeEnabled()
    } finally {
      banner.remove()
    }
  })

  it("names a container gateway's own sign-in command in the re-auth body", async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      platform: 'gateway',
      setup_allowed: false,
    }))
    const banner = document.createElement('div')
    banner.id = 'mc-session-expired'
    document.body.prepend(banner)
    // What the banner names too, so the two surfaces still give one instruction.
    noteSignInCommand('docker exec kirocrew kirocrew token')
    try {
      renderWithProviders(
        <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
      )
      expect(await screen.findByText(/predates the configured owner/))
        .toHaveTextContent('Run docker exec kirocrew kirocrew token in a terminal')
    } finally {
      noteSignInCommand(undefined)
      banner.remove()
    }
  })

  it('lets a non-owner observe owner completion without reloading', async () => {
    vi.mocked(api.kiroPrerequisite)
      .mockResolvedValueOnce(status({
        platform: 'gateway',
        setup_allowed: false,
      }))
      .mockResolvedValueOnce(status({
        platform: 'gateway',
        installed: true,
        authenticated: true,
        ready: true,
        initial_setup_complete: true,
        setup_allowed: false,
      }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    fireEvent.click(await screen.findByRole('button', { name: 'Check again' }))
    expect(await screen.findByText('Dashboard loaded')).toBeInTheDocument()
  })

  it('keeps cached readiness mounted after a transient refetch failure', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      authenticated: true,
      ready: true,
    }))
    const rendered = renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )
    expect(await screen.findByText('Dashboard loaded')).toBeInTheDocument()

    vi.mocked(api.kiroPrerequisite).mockRejectedValue(new ApiError(500, 'Probe failed'))
    await rendered.queryClient.invalidateQueries({ queryKey: ['kiro-prerequisite'] })

    expect(screen.getByText('Dashboard loaded')).toBeInTheDocument()
    expect(screen.queryByText('We could not check Kiro CLI.')).not.toBeInTheDocument()
  })

  it('blocks an ESTABLISHED install when the agent specs are missing', async () => {
    // The one condition that hijacks an established install, and deliberately
    // so: `initial_setup_complete` normally short-circuits to the app because
    // readiness is a latch that can be stale. A missing spec is not a latch —
    // it is two stat calls made while answering this request — and it means
    // kiro-cli fails EVERY session/set_mode, so without this screen the install
    // has no affordance anywhere to repair itself.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      authenticated: true,
      ready: false,
      initial_setup_complete: true,
      repair_required: true,
      missing_agent_specs: ['kirocrew.json', 'kirocrew-lite.json'],
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText("Kiro Crew's agent specs are not installed")).toBeInTheDocument()
    expect(screen.queryByText('Dashboard loaded')).not.toBeInTheDocument()
    // Names the actual files, so the user can see what to look for on disk.
    expect(screen.getByText(/kirocrew\.json/)).toBeInTheDocument()
    expect(screen.getByText(/kirocrew-lite\.json/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Check again' })).toBeEnabled()
  })

  it('gates on a spec that is PRESENT but which kiro-cli refuses', async () => {
    // The gap the missing-specs card cannot cover: statting the file says it is
    // there, while kiro-cli drops it from its agent table, so Kiro Crew's agent
    // silently becomes kiro-cli's default one with none of its MCP servers.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      authenticated: true,
      ready: false,
      initial_setup_complete: true,
      repair_required: true,
      missing_agent_specs: [],
      rejected_agent_specs: ['kirocrew.json'],
      agent_spec_rejection_detail:
        'Error: Json supplied at /home/u/.kiro/agents/kirocrew.json is invalid: '
        + 'data did not match any variant of untagged enum Repr',
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(
      await screen.findByText("Kiro CLI will not load Kiro Crew's agent specs"),
    ).toBeInTheDocument()
    expect(screen.queryByText('Dashboard loaded')).not.toBeInTheDocument()
    // Exact match on the list entry: the reason below also contains the filename
    // as part of a full path, so a loose regex matches both nodes.
    expect(screen.getByText('kirocrew.json')).toBeInTheDocument()
    // kiro-cli's own words are what make the report actionable, so they are
    // surfaced verbatim rather than replaced with our own paraphrase.
    expect(screen.getByText(/data did not match any variant/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Check again' })).toBeEnabled()
  })

  it('does not promise that checking again rewrites a rejected spec', async () => {
    // The button deliberately does NOT rewrite a rejected spec: the file is on
    // disk, and regenerating it would discard a concurrent MCP toggle's
    // tools/allowedTools grant. So the copy must not imply a rewrite, must name
    // the control the user can actually see, and must point at the two real
    // remedies (update, or an explicit setup --clean).
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      authenticated: true,
      initial_setup_complete: true,
      rejected_agent_specs: ['kirocrew.json'],
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    const note = await screen.findByText(/Check again asks Kiro CLI to load the specs again/)
    expect(note).toHaveTextContent('does not rewrite them')
    // The leading cause is a kiro-cli upgrade, which re-checking cannot fix, so
    // both remedies must be present as their own lines rather than buried.
    expect(screen.getByText(/Update Kiro Crew\./)).toBeInTheDocument()
    expect(screen.getByText(/Rewrite the specs from scratch/)).toBeInTheDocument()
    // The command must NOT come from a catalog value: a translator must not be
    // able to alter a string the user pastes into a shell.
    const command = screen.getByText('kirocrew setup --agent-only --clean')
    expect(command.tagName).toBe('CODE')
    // The label the copy names must be the label actually rendered.
    expect(screen.getByRole('button', { name: 'Check again' })).toBeInTheDocument()
  })

  it('shows the missing-specs card, not the rejected one, when a spec is absent', async () => {
    // One fault, one card. A spec that is absent cannot also be rejected, and
    // the absent case has a repair that definitely works.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      authenticated: true,
      initial_setup_complete: true,
      missing_agent_specs: ['kirocrew.json'],
      rejected_agent_specs: ['kirocrew-lite.json'],
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(
      await screen.findByText("Kiro Crew's agent specs are not installed"),
    ).toBeInTheDocument()
    expect(
      screen.queryByText("Kiro CLI will not load Kiro Crew's agent specs"),
    ).not.toBeInTheDocument()
  })

  it('points a terminal diagnoser past the app-not-running dead end', async () => {
    // `kiro-cli diagnostic` is the first command anyone reaches for and it
    // refuses with "Kiro CLI app is not running" until the app is launched,
    // which reads as the cause and is not.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      authenticated: true,
      initial_setup_complete: true,
      missing_agent_specs: ['kirocrew.json'],
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    const hint = await screen.findByText(/kiro-cli diagnostic reports nothing/)
    expect(hint).toHaveTextContent('kiro-cli launch')
    expect(hint).toHaveTextContent('not the cause')
  })

  it('surfaces a failed repair verbatim instead of a generic failure', async () => {
    // The swallowed boot exception is what made the original report
    // undiagnosable; this text names the failing install step.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      authenticated: true,
      initial_setup_complete: true,
      missing_agent_specs: ['kirocrew.json'],
      agent_spec_repair_error: 'FileNotFoundError: no shipped defaults.json',
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText('The repair attempt failed')).toBeInTheDocument()
    expect(
      screen.getByText('FileNotFoundError: no shipped defaults.json'),
    ).toBeInTheDocument()
  })

  it('repairs via POST, never by re-reading the status GET', async () => {
    // The gateway's CSRF check and SEL audit are both method-scoped, so the
    // write cannot hang off the status GET: a SameSite=Lax cookie rides a
    // top-level cross-site GET, and a GET leaves no audit record.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      authenticated: true,
      initial_setup_complete: true,
      missing_agent_specs: ['kirocrew.json'],
    }))
    vi.mocked(api.repairKiroPrerequisiteSpecs).mockResolvedValue(status({
      installed: true,
      authenticated: true,
      ready: true,
      initial_setup_complete: true,
      missing_agent_specs: [],
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    const repair = await screen.findByRole('button', { name: 'Check again' })
    // Every status read stays a free, side-effect-free poll.
    expect(vi.mocked(api.kiroPrerequisite)).toHaveBeenCalledWith(false)
    expect(vi.mocked(api.kiroPrerequisite)).not.toHaveBeenCalledWith(true)
    fireEvent.click(repair)

    await waitFor(() => {
      expect(vi.mocked(api.repairKiroPrerequisiteSpecs)).toHaveBeenCalledTimes(1)
    })
    // The POST response IS the post-repair snapshot, so the app unblocks without
    // waiting for the next poll.
    expect(await screen.findByText('Dashboard loaded')).toBeInTheDocument()
  })

  it('shows a failed repair returned by the POST', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      authenticated: true,
      initial_setup_complete: true,
      missing_agent_specs: ['kirocrew.json'],
    }))
    vi.mocked(api.repairKiroPrerequisiteSpecs).mockResolvedValue(status({
      installed: true,
      authenticated: true,
      initial_setup_complete: true,
      missing_agent_specs: ['kirocrew.json'],
      agent_spec_repair_error: 'FileNotFoundError: no shipped defaults.json',
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    fireEvent.click(await screen.findByRole('button', { name: 'Check again' }))

    // role="alert" so a screen reader hears it: this appears in place, with no
    // route change to announce.
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('The repair attempt failed')
    expect(alert).toHaveTextContent('FileNotFoundError: no shipped defaults.json')
  })

  it('surfaces a rejected repair POST rather than failing silently', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      authenticated: true,
      initial_setup_complete: true,
      missing_agent_specs: ['kirocrew.json'],
    }))
    vi.mocked(api.repairKiroPrerequisiteSpecs).mockRejectedValue(
      new ApiError(403, 'dashboard owner required'),
    )

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    fireEvent.click(await screen.findByRole('button', { name: 'Check again' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('dashboard owner required')
  })

  it('leaves a healthy install untouched by the spec check', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      authenticated: true,
      ready: true,
      initial_setup_complete: true,
      missing_agent_specs: [],
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText('Dashboard loaded')).toBeInTheDocument()
    expect(screen.queryByText('Agent specs missing')).not.toBeInTheDocument()
  })

  it('tolerates a gateway older than the agent-spec fields', async () => {
    // A partial payload (older gateway, or a fixture built before the field)
    // must not crash the gate on `.length` of undefined.
    const legacy = status({ installed: true, authenticated: true, initial_setup_complete: true })
    delete (legacy as { missing_agent_specs?: unknown }).missing_agent_specs
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(legacy)

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText('Dashboard loaded')).toBeInTheDocument()
  })

  it('shows NO sign-in chrome when an established install is signed out', async () => {
    // The dashboard does not guide the user to sign in. A signed-out CLI is
    // reported by the turn itself (an actionable `kiro-cli login` error card in
    // the transcript), so a persistent banner would nag every surface for a
    // state the dashboard cannot even keep current.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      authenticated: false,
      ready: false,
      initial_setup_complete: true,
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText('Dashboard loaded')).toBeInTheDocument()
    expect(screen.queryByText('Kiro Crew needs Kiro sign-in.')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Sign in to Kiro' })).not.toBeInTheDocument()
    expect(screen.queryByText('kiro-cli login')).not.toBeInTheDocument()
    // Nothing is paused: no gate chrome of any kind renders over the app.
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    expect(screen.queryByText('Set up Kiro')).not.toBeInTheDocument()
  })

  it('leaves an established non-owner dashboard completely unblocked', async () => {
    // `initial_setup_complete` short-circuits before the non-owner branch: a
    // signed-out established install shows no chrome to ANY user. The
    // owner-restore screen is reserved for a genuine first run (below).
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      platform: 'gateway',
      initial_setup_complete: true,
      setup_allowed: false,
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText('Dashboard loaded')).toBeInTheDocument()
    expect(screen.queryByText('The gateway owner needs to finish setup.'))
      .not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Sign in to Kiro' })).not.toBeInTheDocument()
  })

  it('still shows the owner-restore screen to a non-owner on a genuine first run', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      platform: 'gateway',
      initial_setup_complete: false,
      setup_allowed: false,
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText('The gateway owner needs to finish setup.'))
      .toBeInTheDocument()
    expect(screen.queryByText('Dashboard loaded')).not.toBeInTheDocument()
  })

  it('fails open when connected to a gateway without the new endpoint', async () => {
    vi.mocked(api.kiroPrerequisite).mockRejectedValue(new ApiError(404, 'HTTP 404'))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText('Dashboard loaded')).toBeInTheDocument()
  })

  it('mounts the dashboard immediately while the first check is pending', async () => {
    // The pending state must not render the full-screen SETUP shell ("Your
    // crew is almost ready.") for the whole first round trip — that round trip
    // is slow because the gateway probe shells out to kiro-cli twice, so a
    // returning user would see the first-run setup screen flash and vanish.
    //
    // Kiro readiness gates nothing in the dashboard, so an unresolved check must
    // not withhold OR degrade the app: mount it fully usable and let only a
    // confirmed first-run status show setup.
    let resolveStatus: (value: KiroPrerequisiteStatus) => void = () => {}
    vi.mocked(api.kiroPrerequisite).mockReturnValue(
      new Promise<KiroPrerequisiteStatus>(resolve => { resolveStatus = resolve }),
    )

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    // No waiting screen and no setup chrome — the app itself is already up.
    expect(screen.getByText('Dashboard loaded')).toBeInTheDocument()
    expect(screen.queryByText('Your crew is almost ready.')).not.toBeInTheDocument()
    expect(screen.queryByText('One quick setup')).not.toBeInTheDocument()

    resolveStatus(status({ installed: true, authenticated: true, ready: true }))
    await waitFor(() => expect(screen.getByText('Dashboard loaded')).toBeInTheDocument())
  })

  it('adds NO chrome when a pending check resolves to signed-out', async () => {
    let resolveStatus: (value: KiroPrerequisiteStatus) => void = () => {}
    vi.mocked(api.kiroPrerequisite).mockReturnValue(
      new Promise<KiroPrerequisiteStatus>(resolve => { resolveStatus = resolve }),
    )

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )
    expect(screen.getByText('Dashboard loaded')).toBeInTheDocument()

    resolveStatus(status({ installed: true, initial_setup_complete: true }))

    await waitFor(() => expect(api.kiroPrerequisite).toHaveBeenCalled())
    expect(screen.getByText('Dashboard loaded')).toBeInTheDocument()
    expect(screen.queryByText('Kiro Crew needs Kiro sign-in.')).not.toBeInTheDocument()
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    expect(screen.queryByText('Your crew is almost ready.')).not.toBeInTheDocument()
  })

  it('never shows setup chrome to a genuine-first-run user until confirmed', async () => {
    // The setup gate is reachable ONLY from a resolved status that actually says
    // first-run. While unresolved, even a true first-time user sees the app
    // rather than a setup screen that might turn out to be wrong.
    let resolveStatus: (value: KiroPrerequisiteStatus) => void = () => {}
    vi.mocked(api.kiroPrerequisite).mockReturnValue(
      new Promise<KiroPrerequisiteStatus>(resolve => { resolveStatus = resolve }),
    )

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(screen.queryByText('Set up Kiro')).not.toBeInTheDocument()

    resolveStatus(status())

    expect(await screen.findByText('Set up Kiro')).toBeInTheDocument()
    expect(screen.queryByText('Dashboard loaded')).not.toBeInTheDocument()
  })

  it('keeps setup visible and offers retry for a live gateway error', async () => {
    vi.mocked(api.kiroPrerequisite).mockRejectedValue(new ApiError(500, 'Probe failed'))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText('We could not check Kiro CLI.')).toBeInTheDocument()
    expect(screen.getByText(/Probe failed/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Try again' })).toBeEnabled()
    expect(screen.queryByText('Dashboard loaded')).not.toBeInTheDocument()
  })

  it('asks a signed-out browser to sign in instead of reporting a Kiro CLI check failure', async () => {
    // A 403 X-Auth-Required refusal: the gateway never ran the check, so the
    // banner's sign-in is the one remedy and no retry can succeed before it.
    vi.mocked(api.kiroPrerequisite).mockRejectedValue(new ApiError(403, 'session expired', '', true))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByRole('heading', { name: 'Sign in to continue.' })).toBeInTheDocument()
    // The refusal is announced as an error, not dropped into a plain paragraph.
    // It renders before the refresh answers, so it gives only the sign-in step:
    // that fits a browser that never signed in as well as one whose sign-in
    // lapsed, and it does not repeat the banner's lead.
    const alert = screen.getByRole('alert')
    expect(alert).toHaveTextContent(/To sign in, run kirocrew token/)
    expect(alert.textContent).not.toMatch(/expired|no longer valid|again|not signed in/i)
    expect(screen.queryByText('We could not check Kiro CLI.')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Try again' })).not.toBeInTheDocument()
    expect(screen.queryByText('Dashboard loaded')).not.toBeInTheDocument()
  })

  it('does not mount the app on a first run while the refused status read waits for its retry', async () => {
    // The dashboard's own retry ladder: a session-expiry 403 gets one more try.
    // While it waits the query is still pending, and the app's own reads (the
    // import scan, the sidebar's settings) would be refused the same way.
    vi.mocked(api.kiroPrerequisite).mockRejectedValue(new ApiError(403, 'session expired', '', true))
    const { queryClient } = renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
      { queryDefaults: { retry: 1, retryDelay: 60_000 } },
    )
    onTestFinished(() => queryClient.cancelQueries())

    expect(await screen.findByRole('heading', { name: 'Sign in to continue.' })).toBeInTheDocument()
    expect(queryClient.getQueryState(['kiro-prerequisite'])?.status).toBe('pending')
    expect(screen.queryByText('Dashboard loaded')).not.toBeInTheDocument()
  })

  it('keeps a returning browser on its app while the refused status read waits for its retry', async () => {
    localStorage.setItem('kirocrew:kiro-setup-complete', '1')
    vi.mocked(api.kiroPrerequisite).mockRejectedValue(new ApiError(403, 'session expired', '', true))
    const { queryClient } = renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
      { queryDefaults: { retry: 1, retryDelay: 60_000 } },
    )
    onTestFinished(() => queryClient.cancelQueries())

    await waitFor(() => expect(queryClient.getQueryState(['kiro-prerequisite'])?.fetchFailureCount).toBe(1))
    expect(queryClient.getQueryState(['kiro-prerequisite'])?.status).toBe('pending')
    expect(screen.getByText('Dashboard loaded')).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Sign in to continue.' })).not.toBeInTheDocument()
  })

  it('shows the probe diagnostic when the backend backstop degrades a probe exception to 200', async () => {
    // The backend's last-resort backstop reports an exception as a retryable
    // not-ready 200 body (never a 500), so `prerequisite` resolves and the
    // ApiError branch above never fires — this is the "Setup Check Unavailable
    // with no reason" symptom the diagnostic exists to fix.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      probe_error: 'OSError: probe wedged',
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText('We could not check Kiro CLI.')).toBeInTheDocument()
    expect(screen.getByText(/OSError: probe wedged/)).toBeInTheDocument()
    expect(screen.queryByText('Dashboard loaded')).not.toBeInTheDocument()
  })

  it('names the probe exit status alongside the message when both are present', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      probe_error: 'toolbox: kiro-cli is not registered',
      probe_status: 127,
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(
      await screen.findByText(/toolbox: kiro-cli is not registered \(exit 127\)/),
    ).toBeInTheDocument()
  })

  it('does not show a diagnostic screen when there is nothing to report', async () => {
    // No probe_error at all: the ordinary first-run screen renders as before.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status())

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText('Set up Kiro')).toBeInTheDocument()
    expect(screen.queryByTestId('kiro-gate-status-error')).not.toBeInTheDocument()
  })

  it('terminates an unpunctuated gateway error before the next sentence', async () => {
    vi.mocked(api.kiroPrerequisite).mockRejectedValue(new ApiError(401, 'Token required'))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    // The gateway's message is the ErrorNotice (terminated as a sentence, since
    // it is read as one), and the retry hint is its own line beneath it.
    const alert = await screen.findByTestId('kiro-gate-status-error')
    expect(alert).toHaveAttribute('role', 'alert')
    expect(alert).toHaveTextContent('Token required.')
    // The agent runtime is what could not be checked, so the notice states
    // `noHandoffReason` and offers no hand-off.
    expect(within(alert).queryByRole('button', { name: /Ask the agent/ })).not.toBeInTheDocument()
    expect(
      screen.getByText('Retry the gateway check before starting a session.'),
    ).toBeInTheDocument()
  })

  it('keeps a space between the retry icon and its label', async () => {
    vi.mocked(api.kiroPrerequisite).mockRejectedValue(new ApiError(500, 'Probe failed'))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    const retry = await screen.findByRole('button', { name: 'Try again' })
    expect(retry.textContent).toBe(' Try again')
  })

  it('punctuates only when the message needs it', () => {
    expect(asSentence('Token required')).toBe('Token required.')
    expect(asSentence('The gateway returned an unexpected error.'))
      .toBe('The gateway returned an unexpected error.')
    expect(asSentence('Is the gateway running?')).toBe('Is the gateway running?')
    expect(asSentence('  Token required  ')).toBe('Token required.')
    expect(asSentence('')).toBe('')
  })

  it('remembers a returning user across a cold start with an erroring gateway', async () => {
    // Second flash path, independent of the pending one: on a cold load (empty
    // React Query cache) a gateway error has no `prerequisite` to fall back on,
    // so the gate would render full-screen setup-branded chrome at a user who has
    // completed setup. The client remembers first-run completion locally, so a
    // returning user gets the dashboard plus a reauth banner instead.
    localStorage.setItem('kirocrew:kiro-setup-complete', '1')
    vi.mocked(api.kiroPrerequisite).mockRejectedValue(new ApiError(500, 'Probe failed'))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText('Dashboard loaded')).toBeInTheDocument()
    expect(screen.queryByText('Your crew is almost ready.')).not.toBeInTheDocument()
    expect(screen.queryByText('We could not check Kiro CLI.')).not.toBeInTheDocument()
  })

  it('leaves a returning user fully unblocked when the status is unusable', async () => {
    // An unreachable status check is not evidence the CLI is broken, and the
    // turn reports the truth either way — so a returning user keeps a clean,
    // fully usable dashboard rather than a "could not check" banner.
    localStorage.setItem('kirocrew:kiro-setup-complete', '1')
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(
      null as unknown as KiroPrerequisiteStatus,
    )

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText('Dashboard loaded')).toBeInTheDocument()
    expect(screen.queryByText('Could not check Kiro CLI.')).not.toBeInTheDocument()
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    expect(screen.queryByText('Your crew is almost ready.')).not.toBeInTheDocument()
  })

  it('still surfaces an unusable status body to a first-run user', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(
      null as unknown as KiroPrerequisiteStatus,
    )

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText('We could not check Kiro CLI.')).toBeInTheDocument()
    expect(screen.getByText(/returned no prerequisite status/)).toBeInTheDocument()
    expect(screen.queryByText('Dashboard loaded')).not.toBeInTheDocument()
  })

  it('records first-run completion so later cold starts skip setup chrome', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      authenticated: true,
      ready: true,
      initial_setup_complete: true,
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText('Dashboard loaded')).toBeInTheDocument()
    await waitFor(() =>
      expect(localStorage.getItem('kirocrew:kiro-setup-complete')).toBe('1'),
    )
  })

  it('forgets remembered completion when the gateway says setup is not done', async () => {
    // A reset data home: a later failed read must show the setup error, not the app.
    localStorage.setItem('kirocrew:kiro-setup-complete', '1')
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status())

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    await waitFor(() =>
      expect(localStorage.getItem('kirocrew:kiro-setup-complete')).toBeNull(),
    )
  })

  it('keeps remembered completion through an LTS lock', async () => {
    localStorage.setItem('kirocrew:kiro-setup-complete', '1')
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({ lts_login_required: true }))

    const view = renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    await waitFor(() => expect(view.queryClient.getQueryState(['kiro-prerequisite'])?.status).toBe('success'))
    expect(localStorage.getItem('kirocrew:kiro-setup-complete')).toBe('1')
  })

  it('still gates a genuine first run when no prior completion is remembered', async () => {
    // The remembered bit must not become a blanket bypass: a true first-run
    // user (nothing in storage) still gets the full setup gate.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status())

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText('Set up Kiro')).toBeInTheDocument()
    expect(screen.queryByText('Dashboard loaded')).not.toBeInTheDocument()
  })

  it('reports an unbuildable sandbox as its own state, not a missing CLI', async () => {
    // Verification runs the CLI INSIDE the sandbox, so a host that cannot build
    // one fails verification with the binary present and signed in. Rendering
    // "Install Kiro CLI" here would be false and its button could not help, so
    // this names the real cause and offers only a retry.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      sandbox_unavailable: true,
      sandbox_failure_kind: 'no_backend',
      sandbox_detail: 'unshare(CLONE_NEWNS) failed with errno 1 (EPERM)',
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(
      await screen.findByRole('heading', { name: 'The agent sandbox could not be started' }),
    ).toBeInTheDocument()
    expect(screen.getByText(/provides no OS-level sandbox/)).toBeInTheDocument()
    // The technical reason names the failing step, so it is shown verbatim.
    expect(
      screen.getByText('unshare(CLONE_NEWNS) failed with errno 1 (EPERM)'),
    ).toBeInTheDocument()
    // No install/sign-in dead ends, and the dashboard stays withheld.
    expect(screen.queryByRole('button', { name: 'Install Kiro CLI' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Sign in to Kiro' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Check again' })).toBeEnabled()
    expect(screen.queryByText('Dashboard loaded')).not.toBeInTheDocument()
  })

  it('tells a transient sandbox failure apart from a host verdict', async () => {
    // The remedies diverge: retry versus change the host. Advising someone to
    // disable their own isolation over a momentary EAGAIN is the outcome this
    // wording exists to prevent.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      sandbox_unavailable: true,
      sandbox_failure_kind: 'transient',
      sandbox_detail: 'fork failed with errno 11 (EAGAIN)',
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText(/temporary resource limit/)).toBeInTheDocument()
    expect(screen.getByText(/do not disable the sandbox/)).toBeInTheDocument()
    // The aside must not contradict the headline by still saying "Install Kiro CLI".
    expect(screen.queryByText(/Install Kiro CLI, sign in once/)).not.toBeInTheDocument()
    expect(screen.queryByText(/provides no OS-level sandbox/)).not.toBeInTheDocument()
    // A momentary failure identifies nothing to reconfigure, so the host
    // remedies must stay hidden — they would be advice to break a working setup.
    expect(screen.queryByText('How to fix')).not.toBeInTheDocument()
    expect(screen.queryByText('kirocrew service install')).not.toBeInTheDocument()
  })

  it('offers the cap remedy on a transient verdict without telling the user to act now', async () => {
    // `user.max_user_namespaces` exhaustion surfaces as ENOSPC, which is
    // indistinguishable from momentary pressure, so a host with the cap set to 0
    // is reported transient forever and is never cached. Suppressing the remedy
    // here left exactly that host with a retry button and no way out.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      sandbox_unavailable: true,
      sandbox_failure_kind: 'transient',
      sandbox_detail: 'unshare(CLONE_NEWUSER) failed with errno 28 (ENOSPC)',
      sandbox_remedy: 'max_user_namespaces',
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    // Conditional framing, so it never reads as "reconfigure a host that is fine".
    expect(await screen.findByText('If this keeps happening')).toBeInTheDocument()
    expect(screen.queryByText('How to fix')).not.toBeInTheDocument()
    expect(screen.getByText(/per-user cap/)).toBeInTheDocument()
    // Both the explanation and the copyable command name the sysctl.
    expect(screen.getAllByText(/user\.max_user_namespaces/).length).toBeGreaterThan(1)
    // The transient body still leads, and still must not push a disable.
    expect(screen.getByText(/temporary resource limit/)).toBeInTheDocument()
    expect(screen.getByText(/do not disable the sandbox/)).toBeInTheDocument()
  })

  it.each([
    ['transient', 'unshare(CLONE_NEWUSER) failed with errno 28 (ENOSPC)'],
    ['no_backend', 'unshare(CLONE_NEWUSER) failed with errno 87 (EUSERS)'],
  ])('names a cap read as 0 as disabled user namespaces on a %s verdict', async (kind, detail) => {
    // The probe read user.max_user_namespaces as 0, so the cause is certain for
    // either kind: not a temporary limit and not a host with no sandbox at all,
    // and the fix is shown as a fix rather than as "if this keeps happening".
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      sandbox_unavailable: true,
      sandbox_failure_kind: kind,
      sandbox_detail: detail,
      sandbox_remedy: 'userns_cap_zero',
    }))

    const { container } = renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText('How to fix')).toBeInTheDocument()
    expect(screen.queryByText('If this keeps happening')).not.toBeInTheDocument()
    expect(screen.queryByText(/temporary resource limit/)).not.toBeInTheDocument()
    expect(screen.queryByText(/provides no OS-level sandbox/)).not.toBeInTheDocument()
    expect(screen.getByText(/User namespaces are disabled on this host/)).toBeInTheDocument()
    // The failure is an alert, so assistive tech hears it on either kind.
    const notice = screen.getByTestId('kiro-gate-sandbox-body')
    expect(notice).toHaveAttribute('role', 'alert')
    expect(notice).toHaveTextContent(/User namespaces are disabled on this host/)
    // Both commands are copyable literals: raise the cap, then persist it.
    expect(screen.getByText('sudo sysctl -w user.max_user_namespaces=15000')).toBeInTheDocument()
    expect(
      screen.getByText("echo 'user.max_user_namespaces=15000' | sudo tee /etc/sysctl.d/99-userns.conf"),
    ).toBeInTheDocument()
    // A host-level verdict, so the alarm tone, not the calm one a busy host gets.
    const icon = container.querySelector('.h-11.w-11')
    expect(icon).toHaveClass('bg-danger/10')
    expect(icon).not.toHaveClass('bg-accent-subtle')
    expect(screen.queryByText('Dashboard loaded')).not.toBeInTheDocument()
  })

  it('gives the WSL 2 switch as a copyable command on a WSL host', async () => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      sandbox_unavailable: true,
      sandbox_failure_kind: 'no_backend',
      sandbox_detail: 'unshare(CLONE_NEWUSER) failed with errno 22 (EINVAL)',
      sandbox_remedy: 'wsl_no_user_ns',
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText(/WSL 1 has no user namespaces/)).toBeInTheDocument()
    const command = screen.getByText('wsl --set-version <distribution name> 2')
    expect(command.tagName).toBe('CODE')
    // The command is the copy button's own content, not a code span beside it.
    expect(command.closest('button')).toHaveAccessibleName(/copy/i)
    // The placeholder must be filled in, so the sentence names the list command.
    expect(screen.getByText(/wsl -l -v/)).toBeInTheDocument()
    expect(screen.getByTestId('kiro-gate-sandbox-body').textContent).not.toContain('`')
  })

  it('fills the WSL switch in with the distribution the gateway runs in', async () => {
    // PowerShell reserves `<`: a placeholder in the copied line would not run.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      sandbox_unavailable: true,
      sandbox_failure_kind: 'no_backend',
      sandbox_detail: 'unshare(CLONE_NEWUSER) failed with errno 22 (EINVAL)',
      sandbox_remedy: 'wsl_no_user_ns',
      wsl_distro_name: 'Ubuntu',
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    const command = await screen.findByText('wsl --set-version Ubuntu 2')
    expect(command.closest('button')).toHaveAccessibleName(/copy/i)
    expect(screen.getByText(/to switch Ubuntu to WSL 2/)).toBeInTheDocument()
    expect(screen.queryByText(/distribution name/)).not.toBeInTheDocument()
    expect(screen.queryByText(/wsl -l -v/)).not.toBeInTheDocument()
  })

  it('names the AppArmor mechanism and the command that fixes it', async () => {
    // Issue #1660: the screen used to show `errno 1 (EPERM)` and a retry button.
    // The probe already knew this was Ubuntu's restricted-profile restriction —
    // NEWUSER succeeded and NEWNS was denied — and that the fix is the narrow
    // AppArmor profile `service install` writes.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      sandbox_unavailable: true,
      sandbox_failure_kind: 'no_backend',
      sandbox_detail: 'unshare(CLONE_NEWNS) failed with errno 1 (EPERM)',
      sandbox_remedy: 'apparmor_userns',
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText('How to fix')).toBeInTheDocument()
    expect(screen.getByText('kirocrew service install')).toBeInTheDocument()
    // The fix needs sudo from the gateway's own account, so a user without it
    // asks for sudo rather than for someone else to run it as themselves.
    expect(screen.getByText(/it must run from the gateway's own account/)).toBeInTheDocument()
    // `aa-exec -p` must NOT be offered: entering a named profile is not
    // permitted for an unconfined user and aa-exec execs unconfined instead of
    // failing, so the command looks applied and changes nothing.
    expect(screen.queryByText(/aa-exec/)).not.toBeInTheDocument()
    // The generic "this host provides no OS-level sandbox" line is FALSE here:
    // user namespaces work, the kernel denied the second step.
    expect(screen.queryByText(/provides no OS-level sandbox/)).not.toBeInTheDocument()
    expect(screen.getByText(/allows user namespaces/)).toBeInTheDocument()
    // The reporter's explicit ask: tell me to run doctor.
    expect(screen.getByText('kirocrew doctor')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Linux sandbox guide/ })).toHaveAttribute(
      'href',
      expect.stringContaining('docs/guides/install.md'),
    )
  })

  it('copies a command to the clipboard when its block is clicked', async () => {
    // The command has to be retyped on the gateway host and one typo restarts
    // the loop, so the whole block is the copy target rather than a small glyph.
    const { copyToClipboard } = await import('../utils/clipboard')
    vi.mocked(copyToClipboard).mockClear()
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      sandbox_unavailable: true,
      sandbox_failure_kind: 'no_backend',
      sandbox_detail: 'unshare(CLONE_NEWNS) failed with errno 1 (EPERM)',
      sandbox_remedy: 'apparmor_userns',
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    const command = await screen.findByText('kirocrew service install')
    const button = command.closest('button')
    expect(button).not.toBeNull()
    fireEvent.click(button!)

    // Read out of the DOM, so what is copied is exactly what is shown — not a
    // duplicated prop that could drift from the rendered text.
    await waitFor(() =>
      expect(copyToClipboard).toHaveBeenCalledWith('kirocrew service install'),
    )
  })

  it('offers exactly one AppArmor command, and never aa-exec', async () => {
    // systemd is what attaches the profile, so the service is the only path that
    // applies it. An `aa-exec -p` alternative is worse than none: entering a
    // named profile needs privilege, and aa-exec execs unconfined rather than
    // failing, so it reads as applied while changing nothing.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      sandbox_unavailable: true,
      sandbox_failure_kind: 'no_backend',
      sandbox_detail: 'unshare(CLONE_NEWNS) failed with errno 1 (EPERM)',
      sandbox_remedy: 'apparmor_userns',
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    const command = await screen.findByText('kirocrew service install')
    const list = command.closest('ul, ol')
    expect(list).not.toBeNull()
    expect(list!.querySelectorAll('li')).toHaveLength(1)
    expect(screen.queryByText(/aa-exec/)).not.toBeInTheDocument()
    // No numerals: a single item must not read as step one of several.
    expect(screen.queryByText('1.')).not.toBeInTheDocument()
  })

  it('names the container policy and both spellings of the AppArmor switch for a refused mount', async () => {
    // Issue #10765: a non-root Kubernetes pod granted both namespaces and its
    // runtime's default AppArmor profile then refused the launcher's first
    // mount. The probe now names that step, so the gate can say the fix is the
    // container's policy — not root, not CAP_SYS_ADMIN, not a sysctl — and
    // spell it for Docker and for a Pod.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      sandbox_unavailable: true,
      sandbox_failure_kind: 'no_backend',
      sandbox_detail: 'mount(MS_REC|MS_PRIVATE) on / failed with errno 13 (EACCES)',
      sandbox_remedy: 'mount_denied',
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText('How to fix')).toBeInTheDocument()
    expect(
      screen.getByText(/--security-opt apparmor=unconfined/),
    ).toBeInTheDocument()
    // Real nested YAML, so it drops into a Pod manifest as-is.
    expect(podBlock()).toBeInTheDocument()
    // Each block is captioned, so the reader knows which of the two is theirs.
    expect(screen.getByText('Docker')).toBeInTheDocument()
    expect(screen.getByText('Kubernetes Pod')).toBeInTheDocument()
    // Namespaces work here, so the generic "no OS-level sandbox" body would be
    // false; the container body names what actually refused.
    expect(screen.queryByText(/provides no OS-level sandbox/)).not.toBeInTheDocument()
    expect(screen.getByText(/grants the user and mount namespaces/)).toBeInTheDocument()
    // A host userns remedy would be the wrong fix for a pod that already grants them.
    expect(screen.queryByText('kirocrew service install')).not.toBeInTheDocument()
    expect(screen.queryByText(/sysctl/)).not.toBeInTheDocument()
    expect(screen.getByText('kirocrew doctor')).toBeInTheDocument()
  })

  it('copies each container spelling on its own', async () => {
    // Two blocks for one switch, because Docker and a Pod spell it differently;
    // each must paste as something usable by itself — the Pod block as the
    // whole nested YAML, newlines included.
    const { copyToClipboard } = await import('../utils/clipboard')
    vi.mocked(copyToClipboard).mockClear()
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      sandbox_unavailable: true,
      sandbox_failure_kind: 'no_backend',
      sandbox_detail: 'mount(MS_REC|MS_PRIVATE) on / failed with errno 13 (EACCES)',
      sandbox_remedy: 'mount_denied',
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    await screen.findByText('How to fix')
    fireEvent.click(podBlock().closest('button')!)
    await waitFor(() =>
      expect(copyToClipboard).toHaveBeenCalledWith(POD_YAML),
    )
    const docker = screen.getByText(/--security-opt apparmor=unconfined/)
    fireEvent.click(docker.closest('button')!)
    await waitFor(() =>
      expect(copyToClipboard).toHaveBeenLastCalledWith(
        '--security-opt apparmor=unconfined --security-opt seccomp=kirocrew-seccomp.json',
      ),
    )
  })

  it('still points at doctor when the mechanism is unknown', async () => {
    // An unclassified failure has no command to offer, but a dead end with a
    // retry button was the original complaint. The diagnostic pointer is the
    // floor, not the bonus — and the "How to fix" heading must NOT appear over a
    // section holding only a diagnostic, or it promises a fix it cannot deliver.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      sandbox_unavailable: true,
      sandbox_failure_kind: 'no_backend',
      sandbox_detail: 'unshare(CLONE_NEWNS) failed with errno 5 (EIO)',
      sandbox_remedy: '',
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText('kirocrew doctor')).toBeInTheDocument()
    expect(screen.queryByText('How to fix')).not.toBeInTheDocument()
    expect(screen.queryByText('kirocrew service install')).not.toBeInTheDocument()
    // Unclassified means the generic body is the honest one.
    expect(screen.getByText(/provides no OS-level sandbox/)).toBeInTheDocument()
  })

  it('keeps the retry button out of the scrolling region', async () => {
    // The remedy content overflows the panel's fixed height, and a primary
    // action bisected by the panel edge reads as a rendering defect rather than
    // a scroll cue. Pinning it below the scroll region keeps it whole at any
    // content length or locale.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      sandbox_unavailable: true,
      sandbox_failure_kind: 'no_backend',
      sandbox_detail: 'unshare(CLONE_NEWNS) failed with errno 1 (EPERM)',
      sandbox_remedy: 'apparmor_userns',
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    const button = await screen.findByRole('button', { name: 'Check again' })
    // The scrim also scrolls, so target the inner content column specifically —
    // that is the one whose overflow was clipping the button.
    const column = document.querySelector('div.flex-1.overflow-y-auto')
    expect(column).not.toBeNull()
    expect(column!.contains(button)).toBe(false)
  })

  it('cues the reader that the tall remedy column scrolls', async () => {
    // The mount_denied remedy overflows the panel's fixed height, so the footer
    // divider below reads as the end of the content unless the fold is marked.
    // jsdom does no layout, so the scroll geometry is stubbed on the region.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      sandbox_unavailable: true,
      sandbox_failure_kind: 'no_backend',
      sandbox_detail: 'mount(MS_REC|MS_PRIVATE) on / failed with errno 13 (EACCES)',
      sandbox_remedy: 'mount_denied',
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    await screen.findByText('How to fix')
    const region = screen.getByTestId('gate-scroll-region')
    // Overflowing, scrolled to the top: only the bottom cue should show.
    Object.defineProperty(region, 'clientHeight', { configurable: true, get: () => 300 })
    Object.defineProperty(region, 'scrollHeight', { configurable: true, get: () => 640 })
    Object.defineProperty(region, 'scrollTop', { configurable: true, get: () => 0 })
    fireEvent.scroll(region)
    await waitFor(() => expect(screen.getByTestId('gate-scroll-cue-bottom')).toBeInTheDocument())
    expect(screen.queryByTestId('gate-scroll-cue-top')).not.toBeInTheDocument()

    // Scrolled to the very end: nothing is hidden below, so the bottom cue goes.
    Object.defineProperty(region, 'scrollTop', { configurable: true, get: () => 340 })
    fireEvent.scroll(region)
    await waitFor(() => expect(screen.queryByTestId('gate-scroll-cue-bottom')).not.toBeInTheDocument())
    expect(screen.getByTestId('gate-scroll-cue-top')).toBeInTheDocument()
  })

  it('offers no host remedy when a foreign sandbox is the cause', async () => {
    // This host's sandbox is fine — it just cannot nest. Sending the user to
    // change a sysctl would be a fix for a problem they do not have.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      sandbox_unavailable: true,
      sandbox_failure_kind: 'foreign_sandbox',
      sandbox_detail: 'sandbox-exec probe failed',
      sandbox_remedy: '',
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText(/Another sandbox already confines/)).toBeInTheDocument()
    expect(screen.queryByText('How to fix')).not.toBeInTheDocument()
  })

  it('never withholds the dashboard from a ready install over a sandbox flag', async () => {
    // Precedence guard: `ready` wins. A working install must never be hijacked
    // by this screen.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      authenticated: true,
      ready: true,
      sandbox_unavailable: true,
      sandbox_failure_kind: 'no_backend',
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText('Dashboard loaded')).toBeInTheDocument()
    expect(
      screen.queryByText('The agent sandbox could not be started'),
    ).not.toBeInTheDocument()
  })

  it('leaves an established install alone rather than hijacking it', async () => {
    // Deliberate scope: this screen replaces the first-run screen that would
    // otherwise lie. A returning user keeps their dashboard, and the per-turn
    // error card carries the sandbox failure in context — which is specific now
    // that the probe names the failing step.
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({
      installed: true,
      initial_setup_complete: true,
      sandbox_unavailable: true,
      sandbox_failure_kind: 'no_backend',
    }))

    renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
    )

    expect(await screen.findByText('Dashboard loaded')).toBeInTheDocument()
  })
})
