import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import { useLocation } from 'react-router-dom'
import type { ComputerUseConfigData } from '../../api/client'

/* ── api client mock ───────────────────────────────────────────────────────
 * The panel reads and writes only through these two methods, so mocking them
 * keeps every case network-free (MSW is reserved for `integration/*`). Each
 * save resolves with the snapshot the panel then re-renders from. */
vi.mock('../../api/client', () => ({
  api: {
    getComputerUseConfig: vi.fn(),
    saveComputerUseConfig: vi.fn(),
    getComputerUseSetup: vi.fn(),
    runComputerUseSetupAction: vi.fn(),
    getDesktopAgentState: vi.fn(),
    patchConfig: vi.fn(),
  },
}))

import { api } from '../../api/client'
import { ComputerUsePanel, commitNumericDraft, permissionPollInterval } from './ComputerUsePanel'
import { setupDoc } from '../../test/computerUseSetupFixtures'
import { i18nT } from '../../i18n/t'
import { cachePreviewFlag, PREVIEW_ASK_KIRO_CREW } from '../../utils/previewFlags'

const ENABLE_LABEL = /enable computer use/i

function snapshot(overrides: Partial<ComputerUseConfigData> = {}): ComputerUseConfigData {
  return {
    enabled: false,
    supported: true,
    platform: 'macos',
    reason: '',
    max_tree_nodes: 1200,
    max_tree_depth: 64,
    text_limit: 500,
    attach_screenshot: true,
    screenshot_max_px: 1280,
    screenshot_jpeg_quality: 55,
    allowed_apps: [],
    extra_denied_apps: [],
    permissions: { accessibility: 'granted', screen_recording: 'granted', responsible: { kind: 'unknown', name: '' } },
    limits: { max_tree_nodes: [1, 5000], screenshot_max_px: [320, 4096] },
    ...overrides,
  }
}

/** Render with the config query pre-resolved and hydrated. */
async function renderPanel(data: ComputerUseConfigData = snapshot(), route = '/settings/computer-use') {
  ;(api.getComputerUseConfig as ReturnType<typeof vi.fn>).mockResolvedValue(data)
  ;(api.saveComputerUseConfig as ReturnType<typeof vi.fn>).mockResolvedValue(data)
  ;(api.getComputerUseSetup as ReturnType<typeof vi.fn>).mockResolvedValue(setupDoc('disabled'))
  const utils = renderWithProviders(<ComputerUsePanel />, { route })
  await screen.findAllByText('Computer Use')
  return utils
}

async function openMore() {
  fireEvent.click(await screen.findByRole('button', { name: 'More' }))
}

// The setup dialog sits behind ComputerUsePanel's React.lazy import, then waits for the
// setup query: that chain can outlast the default 1 s find on a loaded coverage worker.
const LAZY_DIALOG = { timeout: 5000 }

describe('ComputerUsePanel', () => {
  beforeEach(() => vi.clearAllMocks())

  it('explains the session restart when the server reports one', async () => {
    // The server restarts sessions on an enable flip because kiro-cli caches its
    // tool list per session. An unexplained reset reads as a crash, so the panel
    // has to say why — and must NOT claim one when the server did not do one.
    await renderPanel()
    ;(api.saveComputerUseConfig as ReturnType<typeof vi.fn>).mockResolvedValue(
      snapshot({ enabled: true, sessions_reset: 2 }),
    )
    expect(screen.queryByText(/chat sessions were restarted/i)).not.toBeInTheDocument()
    fireEvent.click(await screen.findByRole('switch', { name: ENABLE_LABEL }))
    expect(await screen.findByText(/chat sessions were restarted/i)).toBeInTheDocument()
  })

  it('greys out the enable and says why when policy locks it', async () => {
    await renderPanel(snapshot({ locked_by_policy: true }))
    const toggle = await screen.findByRole('switch', { name: ENABLE_LABEL })
    expect(toggle).toHaveAttribute('aria-disabled', 'true')
    const note = screen.getByTestId('computer-use-locked-note')
    expect(within(note).getByTestId('locked-by-policy-badge')).toBeInTheDocument()
    expect(toggle).toHaveAttribute('aria-describedby', expect.stringContaining(note.id))
  })

  it('keeps the policy wording for a lock a policy can lift', async () => {
    await renderPanel(snapshot({ locked_by_policy: true, locked_by_edition: false }))
    const note = await screen.findByTestId('computer-use-locked-note')
    expect(note).toHaveTextContent('Locked by policy')
    expect(note).toHaveTextContent(/organization's policy controls this setting/i)
  })

  it('names the edition when no policy can lift the lock', async () => {
    await renderPanel(snapshot({ locked_by_policy: true, locked_by_edition: true }))
    const note = await screen.findByTestId('computer-use-locked-note')
    expect(note).toHaveTextContent('Not available in this edition')
    expect(note).toHaveTextContent(/an admin cannot turn it on/i)
    expect(note).not.toHaveTextContent(/organization's policy/i)
  })

  it('offers no setup button when the edition locks the page', async () => {
    // Every setup step is refused under the lock, so a Set up button would only
    // open an intro whose Turn on Computer Use is disabled.
    await renderPanel(snapshot({ locked_by_policy: true, locked_by_edition: true }))
    const card = await screen.findByTestId('cu-setup-status')
    expect(card).toHaveAttribute('data-state', 'disabled')
    expect(screen.queryByTestId('cu-open-setup')).not.toBeInTheDocument()
  })

  it('reads the macOS grant rows from the config payload', async () => {
    // The setup document carries no grants: the rows, the shortcut and the holder line
    // come from the config route's out-of-process probe.
    ;(api.getComputerUseConfig as ReturnType<typeof vi.fn>).mockResolvedValue(
      snapshot({
        enabled: true,
        permissions: { accessibility: 'missing', screen_recording: 'granted', responsible: { kind: 'terminal', name: 'Terminal' } },
      }),
    )
    ;(api.getComputerUseSetup as ReturnType<typeof vi.fn>).mockResolvedValue(
      setupDoc('not_configured', {
        platform: 'macos',
        session: { kind: 'aqua' },
        driver: { kind: 'native', version: '' },
        steps: [{ id: 'verify', status: 'current' }, { id: 'ready', status: 'pending' }],
      }),
    )
    renderWithProviders(<ComputerUsePanel />, { route: '/settings/computer-use' })
    expect(await screen.findByText('Needs permission')).toBeInTheDocument()
    await openMore()
    expect(await screen.findByTestId('cu-status-accessibility')).toHaveTextContent('Not allowed')
    expect(screen.getByTestId('cu-status-screen-recording')).toHaveTextContent('Allowed')
    expect(screen.getByTestId('cu-status-open-accessibility')).toBeInTheDocument()
    expect(screen.queryByTestId('cu-status-open-screen_recording')).not.toBeInTheDocument()
    expect(screen.getByTestId('cu-status-responsible').textContent).toBe('Turn on Accessibility for Terminal')
  })

  it('shows Ready alone after a passed check, with no grant reading', async () => {
    // A passed check wins over the reading: the badge reads Ready, the card shows no
    // grant row, and nothing asks for a grant the check did not need.
    ;(api.getComputerUseConfig as ReturnType<typeof vi.fn>).mockResolvedValue(
      snapshot({
        enabled: true,
        permissions: { accessibility: 'missing', screen_recording: 'granted', responsible: { kind: 'terminal', name: 'Terminal' } },
      }),
    )
    ;(api.getComputerUseSetup as ReturnType<typeof vi.fn>).mockResolvedValue(
      setupDoc('ready', { platform: 'macos', session: { kind: 'aqua' }, driver: { kind: 'native', version: '' } }),
    )
    renderWithProviders(<ComputerUsePanel />, { route: '/settings/computer-use' })
    expect(await screen.findByText('Ready')).toBeInTheDocument()
    await openMore()
    expect(await screen.findByTestId('cu-status-diagnostics')).toBeInTheDocument()
    expect(screen.queryByTestId('cu-status-accessibility')).not.toBeInTheDocument()
    expect(screen.queryByTestId('cu-status-screen-recording')).not.toBeInTheDocument()
    expect(screen.queryByText('Not allowed')).not.toBeInTheDocument()
    expect(screen.queryByTestId('cu-status-open-accessibility')).not.toBeInTheDocument()
    expect(screen.queryByTestId('cu-status-responsible')).not.toBeInTheDocument()
  })


  it('opens the dialog on the permission step the card reads', async () => {
    // One derivation: the badge says Needs permission exactly where the dialog shows the step.
    ;(api.getComputerUseConfig as ReturnType<typeof vi.fn>).mockResolvedValue(
      snapshot({
        enabled: true,
        permissions: { accessibility: 'granted', screen_recording: 'missing', responsible: { kind: 'this_app', name: 'Kiro Crew' } },
      }),
    )
    ;(api.getComputerUseSetup as ReturnType<typeof vi.fn>).mockResolvedValue(
      setupDoc('not_configured', {
        platform: 'macos',
        session: { kind: 'aqua' },
        driver: { kind: 'native', version: '' },
        steps: [{ id: 'verify', status: 'current' }, { id: 'ready', status: 'pending' }],
      }),
    )
    renderWithProviders(<ComputerUsePanel />, { route: '/settings/computer-use' })
    expect(await screen.findByText('Needs permission')).toBeInTheDocument()
    fireEvent.click(await screen.findByTestId('cu-open-setup'))
    const dialog = await screen.findByTestId('cu-setup-dialog', {}, LAZY_DIALOG)
    await waitFor(() => expect(dialog).toHaveAttribute('data-view', 'permission'), LAZY_DIALOG)
    // The heading names the app to turn on, so no holder line repeats it.
    expect(within(dialog).getByRole('heading', { level: 3 })).toHaveTextContent('Turn on Screen Recording for Kiro Crew')
    expect(within(dialog).queryByTestId('cu-status-responsible')).not.toBeInTheDocument()
  })

  // One answer, one table: the card's line is the dialog's heading for the same step,
  // with the same hint and the same restart line, and the card offers a grant button
  // only where the dialog's step turns a grant on.
  it.each([
    { kind: 'terminal', name: 'Terminal' },
    { kind: 'this_app', name: 'Kiro Crew' },
    { kind: 'unknown', name: '' },
    { kind: 'self', name: 'Kiro Crew' },
    { kind: 'self', name: '' },
  ])('says the same words on the card and in the dialog for %j', async responsible => {
    ;(api.getComputerUseConfig as ReturnType<typeof vi.fn>).mockResolvedValue(
      snapshot({ enabled: true, permissions: { accessibility: 'missing', screen_recording: 'missing', responsible } }),
    )
    ;(api.getComputerUseSetup as ReturnType<typeof vi.fn>).mockResolvedValue(
      setupDoc('not_configured', {
        platform: 'macos',
        session: { kind: 'aqua' },
        driver: { kind: 'native', version: '' },
        steps: [{ id: 'verify', status: 'current' }, { id: 'ready', status: 'pending' }],
      }),
    )
    renderWithProviders(<ComputerUsePanel />, { route: '/settings/computer-use' })
    expect(await screen.findByText('Needs permission')).toBeInTheDocument()
    await openMore()
    const cardLine = (await screen.findByTestId('cu-status-responsible')).textContent
    const tip = (root: HTMLElement, id: string) => within(root).queryByTestId(id)?.querySelector('button')?.getAttribute('title') ?? null
    const cardHint = tip(document.body, 'cu-status-hint')
    const cardCost = screen.queryByTestId('cu-status-restart-cost')?.textContent ?? null
    const cardButtons = screen.queryByTestId('cu-status-grant-actions') !== null
    fireEvent.click(await screen.findByTestId('cu-open-setup'))
    const dialog = await screen.findByTestId('cu-setup-dialog', {}, LAZY_DIALOG)
    await waitFor(() => expect(dialog).toHaveAttribute('data-view', 'permission'), LAZY_DIALOG)
    expect(within(dialog).getByRole('heading', { level: 3 }).textContent).toBe(cardLine)
    // Opened on a step with a hint, focus lands on the heading, so the tip stays closed.
    if (cardHint) expect(document.activeElement?.id).toBe('cu-setup-view-title')
    expect(tip(dialog, 'cu-setup-hint')).toBe(cardHint)
    expect(within(dialog).queryByTestId('cu-permission-restart-cost')?.textContent ?? null).toBe(cardCost)
    // A heading that asks for a restart offers Close alone, and the card no grant button.
    const restart = within(dialog).queryByTestId('cu-permission-close') !== null
    expect(cardButtons).toBe(!restart)
    expect(cardCost).toBe(restart ? 'Your open chats restart. Your messages stay.' : null)
    expect(restart).toBe(responsible.kind === 'self')
  })

  it('shows no lock note when nothing is locked', async () => {
    await renderPanel()
    expect(await screen.findByRole('switch', { name: ENABLE_LABEL })).not.toHaveAttribute('aria-disabled', 'true')
    expect(screen.queryByTestId('computer-use-locked-note')).not.toBeInTheDocument()
  })

  it('says the enable is not live when the agent spec was not rewritten', async () => {
    await renderPanel()
    ;(api.saveComputerUseConfig as ReturnType<typeof vi.fn>).mockResolvedValue(
      snapshot({ enabled: true, sessions_reset: 0, agent_spec_rewritten: false }),
    )
    fireEvent.click(await screen.findByRole('switch', { name: ENABLE_LABEL }))
    const notice = await screen.findByTestId('agent-spec-not-rewritten')
    // No hand-off here: it would navigate away from the panel's unsaved drafts.
    expect(within(notice).queryByRole('button')).not.toBeInTheDocument()
  })

  it('shows a setup problem on the card without a hand-off beside the limit drafts', async () => {
    ;(api.getComputerUseConfig as ReturnType<typeof vi.fn>).mockResolvedValue(snapshot({ enabled: true, platform: 'windows' }))
    ;(api.getComputerUseSetup as ReturnType<typeof vi.fn>).mockResolvedValue(
      setupDoc('error', { problem: { code: 'verify_failed', message: 'no on-screen window was found to read', recoverable: true } }),
    )
    renderWithProviders(<ComputerUsePanel />, { route: '/settings/computer-use' })
    const notice = await screen.findByTestId('cu-status-problem')
    expect(notice).toHaveTextContent('no on-screen window was found to read')
    // No hand-off here: it would navigate away from the panel's unsaved drafts.
    expect(within(notice).queryByRole('button')).not.toBeInTheDocument()
  })

  it('still says the sessions were restarted beside the not-rewritten notice', async () => {
    await renderPanel()
    ;(api.saveComputerUseConfig as ReturnType<typeof vi.fn>).mockResolvedValue(
      snapshot({ enabled: true, sessions_reset: 2, agent_spec_rewritten: false }),
    )
    fireEvent.click(await screen.findByRole('switch', { name: ENABLE_LABEL }))
    await screen.findByTestId('agent-spec-not-rewritten')
    // The restart happened, so the user must be told why their chats were torn down,
    // without the claim that it made the change take effect.
    expect(screen.getByText(/chat sessions were restarted/i)).toBeInTheDocument()
    expect(screen.queryByText(/takes effect/i)).not.toBeInTheDocument()
  })

  it('keeps the notice through a later save that did not touch the enable', async () => {
    await renderPanel()
    const save = api.saveComputerUseConfig as ReturnType<typeof vi.fn>
    save.mockResolvedValueOnce(snapshot({ enabled: true, sessions_reset: 0, agent_spec_rewritten: false }))
    fireEvent.click(await screen.findByRole('switch', { name: ENABLE_LABEL }))
    await screen.findByTestId('agent-spec-not-rewritten')
    // A save of another field carries no verdict, so the spec is still stale.
    save.mockResolvedValueOnce(snapshot({ enabled: true, attach_screenshot: false }))
    fireEvent.click(await screen.findByRole('switch', { name: /screenshot/i }))
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
    expect(screen.getByTestId('agent-spec-not-rewritten')).toBeInTheDocument()
  })

  it('stays silent when the save restarted nothing', async () => {
    await renderPanel()
    ;(api.saveComputerUseConfig as ReturnType<typeof vi.fn>).mockResolvedValue(
      snapshot({ enabled: true, sessions_reset: 0 }),
    )
    fireEvent.click(await screen.findByRole('switch', { name: ENABLE_LABEL }))
    await waitFor(() => expect(api.saveComputerUseConfig).toHaveBeenCalled())
    expect(screen.queryByText(/chat sessions were restarted/i)).not.toBeInTheDocument()
  })

  it('renders the primary toggle off by default', async () => {
    await renderPanel()
    const toggle = await screen.findByRole('switch', { name: ENABLE_LABEL })
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    expect(toggle).not.toBeDisabled()
  })

  it('saves { enabled: true } when the primary toggle is turned on', async () => {
    await renderPanel()
    fireEvent.click(await screen.findByRole('switch', { name: ENABLE_LABEL }))
    await waitFor(() =>
      expect(api.saveComputerUseConfig).toHaveBeenCalledWith({ enabled: true }),
    )
  })

  it('shows Keep the screen awake off by default', async () => {
    await renderPanel(snapshot({ keep_screen_awake: false }))
    await openMore()
    const toggle = await screen.findByRole('switch', { name: /keep the screen awake/i })
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    // The screen-lock trade-off is visible text, not only a hover tip.
    expect(screen.getByText(/also stops the screen saver and screen lock/i)).toBeInTheDocument()
  })

  it('saves { keep_screen_awake: true } when Keep the screen awake is turned on', async () => {
    await renderPanel(snapshot({ keep_screen_awake: false }))
    await openMore()
    fireEvent.click(await screen.findByRole('switch', { name: /keep the screen awake/i }))
    await waitFor(() =>
      expect(api.saveComputerUseConfig).toHaveBeenCalledWith({ keep_screen_awake: true }),
    )
  })

  it('locks Keep the screen awake when a policy forbids it', async () => {
    await renderPanel(snapshot({ keep_screen_awake: false, keep_screen_awake_locked_by_policy: true }))
    await openMore()
    const toggle = await screen.findByRole('switch', { name: /keep the screen awake/i })
    expect(toggle).toHaveAttribute('aria-disabled', 'true')
    const note = screen.getByTestId('keep-screen-awake-locked-note')
    expect(within(note).getByTestId('locked-by-policy-badge')).toBeInTheDocument()
    expect(toggle).toHaveAttribute('aria-describedby', expect.stringContaining('keep-screen-awake-locked-note'))
    fireEvent.click(toggle)
    expect(api.saveComputerUseConfig).not.toHaveBeenCalled()
  })

  it('reads the setup card again after the enable switch changes', async () => {
    await renderPanel()
    const card = await screen.findByTestId('cu-setup-status')
    expect(card).toHaveAttribute('data-state', 'disabled')
    ;(api.getComputerUseSetup as ReturnType<typeof vi.fn>).mockResolvedValue(setupDoc('not_configured'))
    fireEvent.click(await screen.findByRole('switch', { name: ENABLE_LABEL }))
    await waitFor(() => expect(screen.getByTestId('cu-setup-status')).toHaveAttribute('data-state', 'not_configured'))
  })

  it('shows the setup status card from the setup document', async () => {
    await renderPanel()
    const card = await screen.findByTestId('cu-setup-status')
    expect(card).toHaveAttribute('data-state', 'disabled')
    expect(within(card).getByText('Off')).toBeInTheDocument()
    // The old advisory permission rows are gone; the setup card owns them now.
    expect(screen.queryByRole('button', { name: /open system settings for/i })).not.toBeInTheDocument()
  })

  it('opens the setup dialog from the status card', async () => {
    await renderPanel()
    fireEvent.click(await screen.findByTestId('cu-open-setup'))
    expect(await screen.findByTestId('cu-setup-dialog', {}, LAZY_DIALOG)).toHaveAttribute('data-view', 'intro')
  })

  it('opens the setup dialog once when arriving with ?setup=1', async () => {
    ;(api.getComputerUseConfig as ReturnType<typeof vi.fn>).mockResolvedValue(snapshot())
    ;(api.getComputerUseSetup as ReturnType<typeof vi.fn>).mockResolvedValue(setupDoc('disabled'))
    function Search() {
      return <span data-testid="route-search">{useLocation().search}</span>
    }
    const tree = (
      <>
        <ComputerUsePanel />
        <Search />
      </>
    )
    const { rerender } = renderWithProviders(tree, { route: '/settings/computer-use?setup=1' })
    expect(await screen.findByTestId('cu-setup-dialog', {}, LAZY_DIALOG)).toBeInTheDocument()
    // The parameter is consumed as the dialog opens.
    await waitFor(() => expect(screen.getByTestId('route-search')).toHaveTextContent(''))
    fireEvent.click(await screen.findByRole('button', { name: /not now/i }, LAZY_DIALOG))
    await waitFor(() => expect(screen.queryByTestId('cu-setup-dialog')).not.toBeInTheDocument())
    // An explicit re-render with the parameter gone does not pop it open again.
    rerender(tree)
    expect(screen.queryByTestId('cu-setup-dialog')).not.toBeInTheDocument()
  })

  it('tags the section macOS only on a macOS host', async () => {
    // The badge states the platform reality up front rather than only in the
    // unsupported reason text. macOS drives the full tool set, so the badge names
    // the capability that does not follow the operator to another OS.
    //
    // findByText, not getByText: no badge renders until `cfg` resolves, because the
    // platform is unknown before then and there is no wording that is true for all
    // three (see the panel's `platformBadge`).
    await renderPanel()
    expect(await screen.findByText('macOS only')).toBeInTheDocument()
  })

  it('warns that a Windows host gives up focus and the cursor', async () => {
    // Windows drives the full tool set, so the badge must NOT say "macOS only"
    // beneath a working enable toggle — that either scares the operator off a
    // working feature or implies the toggle is inert.
    //
    // What it says instead is the operator-visible divergence: Windows has no
    // per-process input, so a keystroke takes their keyboard focus and a click the
    // agent names as a real-cursor click moves their real cursor. Nothing else on this
    // panel would tell them, and it is their own machine.
    await renderPanel(snapshot({ supported: true, platform: 'windows' }))
    // findByText, not getByText: the badge shows the macOS-only FALLBACK until the
    // config query resolves, then flips. A synchronous read would latch the pre-load
    // fallback. This is also why the macOS test can use a synchronous read — there
    // the loaded value equals the fallback.
    expect(await screen.findByText('Focus + cursor')).toBeInTheDocument()
    expect(screen.queryByText('macOS only')).not.toBeInTheDocument()
    // The enable toggle is live, not decorative.
    expect(screen.getByRole('switch', { name: ENABLE_LABEL })).toBeInTheDocument()
  })

  it('spells out the Windows takeover in words once enabled', async () => {
    // The badge names two NOUNS ("Focus + cursor"); a cold reader cannot derive the
    // consequence from that, and this is the one fact an operator needs BEFORE
    // enabling, on their own machine. The shared paragraph says the opposite for
    // Windows — "leave your pointer alone" is the per-process case macOS has and
    // Windows does not — so the sentence is platform-gated rather than reworded.
    await renderPanel(snapshot({ supported: true, enabled: true, platform: 'windows' }))
    await openMore()
    expect(await screen.findByText(/keystrokes take your keyboard focus/i)).toBeInTheDocument()
    // A coordinate click presses the control under the point or is refused, and only a
    // click the agent names as a real-cursor click moves the cursor.
    expect(screen.getByText(/presses the control under the point or is refused/i)).toBeInTheDocument()
    expect(screen.getByText(/real cursor moves only when the agent asks/i)).toBeInTheDocument()
  })

  it('does NOT show the Windows takeover sentence on macOS', async () => {
    // macOS delivers per-process, so the sentence would be false there — and the
    // shared paragraph above already describes that case correctly.
    await renderPanel(snapshot({ supported: true, enabled: true, platform: 'macos' }))
    expect(await screen.findByText('macOS only')).toBeInTheDocument()
    expect(screen.queryByText(/keystrokes take your keyboard focus/i)).not.toBeInTheDocument()
  })

  it('names the one Linux risk in a short line', async () => {
    // Linux runs the built-in driver by default, whose key presses take keyboard
    // focus. One line names that; the guide explains the rest.
    await renderPanel(snapshot({ supported: true, enabled: true, platform: 'linux' }))
    await openMore()
    const line = await screen.findByText("On Linux, the agent's keystrokes take your keyboard focus.")
    expect(line.textContent?.split(/\s+/).length).toBeLessThanOrEqual(12)
    expect(screen.queryByText(/presses the control under the point or is refused/i)).not.toBeInTheDocument()
  })

  it.each(['windows', 'macos'])('does NOT show the Linux sentence on %s', async platform => {
    await renderPanel(snapshot({ supported: true, enabled: true, platform }))
    await openMore()
    expect(await screen.findByTestId('cu-more')).toBeInTheDocument()
    expect(screen.queryByText(/^On Linux, /)).not.toBeInTheDocument()
  })

  it('keeps the way back to the built-in driver on a Mac where the open-source driver was chosen', async () => {
    ;(api.getComputerUseConfig as ReturnType<typeof vi.fn>).mockResolvedValue(
      snapshot({ supported: false, platform: 'macos', reason: 'the open-source desktop driver is not offered on macOS' }),
    )
    const macUpstream = setupDoc('unsupported', {
      platform: 'macos',
      session: { kind: 'aqua' },
      driver: { kind: 'upstream', version: '', installed: false, healthy: false },
      problem: { code: 'unsupported_platform', message: 'not offered on macOS', recoverable: false },
      steps: [{ id: 'verify', status: 'failed' }, { id: 'ready', status: 'pending' }],
    })
    ;(api.getComputerUseSetup as ReturnType<typeof vi.fn>).mockResolvedValue(macUpstream)
    ;(api.runComputerUseSetupAction as ReturnType<typeof vi.fn>).mockResolvedValue(macUpstream)
    renderWithProviders(<ComputerUsePanel />, { route: '/settings/computer-use' })
    expect(await screen.findByText('the open-source desktop driver is not offered on macOS')).toBeInTheDocument()
    fireEvent.click(await screen.findByTestId('cu-open-setup'))
    await screen.findByTestId('cu-setup-dialog', {}, LAZY_DIALOG)
    fireEvent.click(await screen.findByTestId('cu-use-builtin', {}, LAZY_DIALOG))
    await waitFor(() => expect(api.runComputerUseSetupAction).toHaveBeenCalledWith('use_builtin_driver'))
  })

  it('shows a failed setup read on an unsupported Mac with Check again', async () => {
    ;(api.getComputerUseConfig as ReturnType<typeof vi.fn>).mockResolvedValue(
      snapshot({ supported: false, platform: 'macos', reason: 'the open-source desktop driver is not offered on macOS' }),
    )
    ;(api.getComputerUseSetup as ReturnType<typeof vi.fn>).mockRejectedValue(new Error('connection reset'))
    renderWithProviders(<ComputerUsePanel />, { route: '/settings/computer-use' })
    await screen.findByText('the open-source desktop driver is not offered on macOS')
    await waitFor(() => expect(api.getComputerUseSetup).toHaveBeenCalled())
    expect(await screen.findByTestId('cu-mac-recovery-error')).toBeInTheDocument()
    // One read, not a refetch loop.
    expect(api.getComputerUseSetup).toHaveBeenCalledTimes(1)
    ;(api.getComputerUseSetup as ReturnType<typeof vi.fn>).mockResolvedValue(
      setupDoc('unsupported', {
        platform: 'macos',
        session: { kind: 'aqua' },
        driver: { kind: 'upstream', version: '', installed: false, healthy: false },
        problem: { code: 'unsupported_platform', message: 'not offered on macOS', recoverable: false },
      }),
    )
    fireEvent.click(screen.getByRole('button', { name: /check again/i }))
    expect(await screen.findByTestId('cu-open-setup')).toBeInTheDocument()
  })

  it('offers no setup entry on an unsupported Mac whose cause is not the driver choice', async () => {
    ;(api.getComputerUseConfig as ReturnType<typeof vi.fn>).mockResolvedValue(
      snapshot({ supported: false, platform: 'macos', reason: 'ApplicationServices could not be loaded' }),
    )
    ;(api.getComputerUseSetup as ReturnType<typeof vi.fn>).mockResolvedValue(
      setupDoc('ready', { platform: 'macos', session: { kind: 'aqua' }, driver: { kind: 'native' } }),
    )
    renderWithProviders(<ComputerUsePanel />, { route: '/settings/computer-use' })
    expect(await screen.findByText('ApplicationServices could not be loaded')).toBeInTheDocument()
    await waitFor(() => expect(api.getComputerUseSetup).toHaveBeenCalled())
    expect(screen.queryByTestId('cu-open-setup')).not.toBeInTheDocument()
  })

  it('renders only the reason and no toggle when the platform is unsupported', async () => {
    await renderPanel(
      snapshot({
        supported: false,
        platform: 'linux',
        reason: 'the Linux AT-SPI driver is not implemented yet',
      }),
    )
    expect(
      await screen.findByText('the Linux AT-SPI driver is not implemented yet'),
    ).toBeInTheDocument()
    expect(screen.queryByRole('switch', { name: ENABLE_LABEL })).not.toBeInTheDocument()
    // **No badge on an unsupported host**, and specifically not "macOS only": on
    // Linux that is a claim about a different platform sitting beside a reason that
    // says otherwise, and a Windows operator who reaches the error branch would read
    // it as "this feature is not for me" and stop. The reason text is the honest
    // channel here. An absent badge withholds a fact; a wrong one ends the attempt.
    expect(screen.queryByText('macOS only')).not.toBeInTheDocument()
    expect(screen.queryByText('Focus + cursor')).not.toBeInTheDocument()
  })



  it('keeps the driver reason on another unsupported platform', async () => {
    await renderPanel(snapshot({ supported: false, platform: 'windows', reason: 'the Windows UI Automation driver could not be loaded on this host' }))
    expect(await screen.findByText('the Windows UI Automation driver could not be loaded on this host')).toBeInTheDocument()
  })

  /* ── the real-pointer opt-in ────────────────────────────────────────────── */


  /* ── numeric limits ─────────────────────────────────────────────────────── */

  describe('commitNumericDraft', () => {
    const NODE_BOUNDS: [number, number] = [1, 5000]

    it('discards an empty field instead of resolving to the floor', () => {
      // `Number('')` is 0, and clamping 0 to the published range yields the FLOOR
      // (1 node / 320px). A user who selects-all-and-retypes passes through the
      // empty state, so saving there would transiently persist a 1-node
      // accessibility tree. `null` means "discard", which keeps the persisted value.
      expect(commitNumericDraft('', 1200, NODE_BOUNDS)).toBeNull()
      expect(commitNumericDraft('   ', 1200, NODE_BOUNDS)).toBeNull()
      expect(commitNumericDraft('', 1280, [320, 4096])).toBeNull()
    })

    it('discards an untouched draft and an unparseable one', () => {
      expect(commitNumericDraft(null, 1200, NODE_BOUNDS)).toBeNull()
      expect(commitNumericDraft('abc', 1200, NODE_BOUNDS)).toBeNull()
      expect(commitNumericDraft('12.5', 1200, NODE_BOUNDS)).toBeNull()
    })

    it('commits a real edit, clamped to the published bound', () => {
      expect(commitNumericDraft('900', 1200, NODE_BOUNDS)).toBe(900)
      expect(commitNumericDraft('99999', 1200, NODE_BOUNDS)).toBe(5000)
      expect(commitNumericDraft('0', 1200, NODE_BOUNDS)).toBe(1)
    })

    it('discards a draft that equals the persisted value (no pointless PUT)', () => {
      expect(commitNumericDraft('1200', 1200, NODE_BOUNDS)).toBeNull()
    })
  })

  /* ── permission poll bound ──────────────────────────────────────────────── */

  describe('permissionPollInterval', () => {
    const t0 = 1_000_000
    const perms = (accessibility: string, screen_recording: string) => ({ accessibility, screen_recording, responsible: { kind: 'unknown', name: '' } })
    const payload = (platform: string, accessibility: string, screen_recording: string, supported = true) => ({
      platform,
      supported,
      permissions: perms(accessibility, screen_recording),
    })
    const mac = (accessibility: string, screen_recording: string) => payload('macos', accessibility, screen_recording)

    it('stops once each grant is granted or unsupported', () => {
      // Each tick spawns a permission-probe child process, so the poll ends as
      // soon as a re-probe cannot change either row.
      expect(permissionPollInterval(mac('granted', 'granted'), t0, t0)).toBe(false)
      expect(permissionPollInterval(mac('granted', 'unsupported'), t0, t0)).toBe(false)
      expect(permissionPollInterval(mac('unsupported', 'unsupported'), t0, t0)).toBe(false)
      // No data yet: the initial fetch is in flight, nothing to schedule against.
      expect(permissionPollInterval(undefined, t0, t0)).toBe(false)
    })

    it('polls while either grant is missing', () => {
      // Granting either one in System Settings flips its row without a reload.
      expect(permissionPollInterval(mac('missing', 'granted'), t0, t0)).toBe(5000)
      expect(permissionPollInterval(mac('granted', 'missing'), t0, t0 + 60_000)).toBe(5000)
    })

    it('retries unknown inside the bound', () => {
      // A probe that timed out reads unknown on a host that may hold both grants.
      expect(permissionPollInterval(mac('unknown', 'granted'), t0, t0)).toBe(5000)
      expect(permissionPollInterval(mac('granted', 'unknown'), t0, t0)).toBe(5000)
      expect(permissionPollInterval(mac('unknown', 'unknown'), t0, t0 + 180_000)).toBe(false)
    })

    it('never polls off macOS, whatever the probe answered', () => {
      for (const platform of ['windows', 'linux']) {
        expect(permissionPollInterval(payload(platform, 'unknown', 'unknown'), t0, t0)).toBe(false)
        expect(permissionPollInterval(payload(platform, 'missing', 'missing'), t0, t0)).toBe(false)
      }
    })

    it('never polls a Mac whose driver is unsupported', () => {
      // That view shows no grant row, and a Mac whose frameworks did not load reads
      // unknown on every probe.
      expect(permissionPollInterval(payload('macos', 'unknown', 'unknown', false), t0, t0)).toBe(false)
      expect(permissionPollInterval(payload('macos', 'missing', 'missing', false), t0, t0)).toBe(false)
    })

    it('stops once the bound elapses, even while still missing', () => {
      expect(permissionPollInterval(mac('missing', 'missing'), t0, t0 + 180_000)).toBe(false)
      expect(permissionPollInterval(mac('missing', 'missing'), t0, t0 + 600_000)).toBe(false)
    })

    it('treats a zero start time as "no deadline yet" rather than expired', () => {
      // `now - 0` is an enormous elapsed time, so without the guard an unset start
      // would read as already past the bound and kill the poll the row needs.
      expect(permissionPollInterval(mac('missing', 'granted'), 0, t0)).toBe(5000)
    })
  })

  it('does not save when a numeric field is emptied and blurred', async () => {
    // The end-to-end shape of the same rule. Asserted after a real edit has been
    // committed, so the absence of a SECOND call is a settled fact rather than a
    // race with a mutation that may not have fired yet.
    await renderPanel()
    await openMore()
    const input = await screen.findByLabelText('Max tree nodes')
    fireEvent.change(input, { target: { value: '' } })
    fireEvent.blur(input)
    // Now make an edit that MUST save; once it lands, any empty-field save would
    // already have been recorded before it.
    fireEvent.change(input, { target: { value: '900' } })
    fireEvent.blur(input)
    await waitFor(() => expect(api.saveComputerUseConfig).toHaveBeenCalled())
    expect(api.saveComputerUseConfig).toHaveBeenCalledTimes(1)
    expect(api.saveComputerUseConfig).toHaveBeenCalledWith({ max_tree_nodes: 900 })
  })

  it('warns when the keystone app lists could not be read', async () => {
    // The backend deliberately still returns 200 for a hand-edited keystone: a 500
    // here would make the only UI that can repair the file unreachable. But the
    // lists come back EMPTY in that state, and an empty allow-list otherwise reads
    // as "no restriction configured" — the opposite of what the operator wrote.
    await renderPanel(snapshot({ policy_error: 'allowed_apps must be a JSON list of strings' }))
    expect(await screen.findByText(/could not be read/i)).toBeInTheDocument()
    // And it names the file, so the fix is actionable rather than a bare warning.
    expect(screen.getByText(/computer_use\.json/i)).toBeInTheDocument()
  })

  it('shows no warning when the policy parsed cleanly', async () => {
    // Inverse guard: every healthy install would otherwise carry a scary banner.
    await renderPanel()
    expect(screen.queryByText(/could not be read/i)).not.toBeInTheDocument()
  })
})

describe('ComputerUsePanel when the config read fails', () => {
  beforeEach(() => vi.clearAllMocks())

  const LOAD_ERROR = /could not load computer-use settings/i
  // The re-read notice says the values on screen are the last ones read; the
  // first-load string would say nothing loaded while the form is up.
  const REREAD_FAILED = /showing the last values we read/i

  it('keeps the form and the restart note when only the re-read after a save fails, and says so beside it', async () => {
    // A save that flips the switch restarts sessions, so the read that follows it
    // can fail while the gateway is busy. The panel keeps the answer it showed a
    // moment ago, says the re-read failed, and offers Retry beside the form.
    const { queryClient } = await renderPanel()
    const get = api.getComputerUseConfig as ReturnType<typeof vi.fn>
    get.mockRejectedValue(new Error('gateway restarting'))
    ;(api.saveComputerUseConfig as ReturnType<typeof vi.fn>).mockResolvedValue(
      snapshot({ enabled: true, sessions_reset: 2 }),
    )
    fireEvent.click(await screen.findByRole('switch', { name: ENABLE_LABEL }))
    await waitFor(() => expect(api.saveComputerUseConfig).toHaveBeenCalled())
    await waitFor(() => expect(get.mock.calls.length).toBeGreaterThan(1))
    await waitFor(() => expect(queryClient.getQueryState(['computer-use-config'])?.status).toBe('error'))
    expect(screen.getByRole('switch', { name: ENABLE_LABEL })).toBeInTheDocument()
    expect(await screen.findByText(/chat sessions were restarted/i)).toBeInTheDocument()
    expect(screen.getByText(REREAD_FAILED)).toBeInTheDocument()
    expect(screen.queryByText(LOAD_ERROR)).not.toBeInTheDocument()
    // No hand-off beside the form's numeric drafts.
    expect(within(screen.getByTestId('cu-reread-error')).queryByRole('button', { name: /ask the agent/i })).toBeNull()
    get.mockResolvedValue(snapshot({ enabled: true }))
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(screen.queryByText(REREAD_FAILED)).not.toBeInTheDocument())
    expect(screen.getByRole('switch', { name: ENABLE_LABEL })).toBeInTheDocument()
  })

  it('keeps an unsupported answer on screen when a later read fails, and says so with Retry', async () => {
    const unsupported = snapshot({ supported: false, platform: 'windows', reason: 'the Windows UI Automation driver could not be loaded on this host' })
    const { queryClient } = await renderPanel(unsupported)
    expect(await screen.findByText(/could not be loaded on this host/i)).toBeInTheDocument()
    const get = api.getComputerUseConfig as ReturnType<typeof vi.fn>
    get.mockRejectedValue(new Error('gateway restarting'))
    void queryClient.invalidateQueries({ queryKey: ['computer-use-config'] })
    await waitFor(() => expect(queryClient.getQueryState(['computer-use-config'])?.status).toBe('error'))
    expect(screen.getByText(/could not be loaded on this host/i)).toBeInTheDocument()
    expect(await screen.findByText(REREAD_FAILED)).toBeInTheDocument()
    expect(screen.queryByText(LOAD_ERROR)).not.toBeInTheDocument()
    // Nothing to type in this view, so the notice offers the hand-off.
    expect(within(screen.getByTestId('cu-reread-error')).getByRole('button', { name: /ask the agent/i })).toBeInTheDocument()
    get.mockResolvedValue(unsupported)
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(screen.queryByText(REREAD_FAILED)).not.toBeInTheDocument())
    expect(screen.getByText(/could not be loaded on this host/i)).toBeInTheDocument()
  })

  it('still shows the error card and Retry when the first read fails', async () => {
    const get = api.getComputerUseConfig as ReturnType<typeof vi.fn>
    get.mockRejectedValue(new Error('gateway down'))
    ;(api.getComputerUseSetup as ReturnType<typeof vi.fn>).mockResolvedValue(setupDoc('disabled'))
    renderWithProviders(<ComputerUsePanel />, { route: '/settings/computer-use' })
    expect(await screen.findByText(LOAD_ERROR)).toBeInTheDocument()
    expect(screen.queryByRole('switch', { name: ENABLE_LABEL })).not.toBeInTheDocument()
    get.mockResolvedValue(snapshot())
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByRole('switch', { name: ENABLE_LABEL })).toBeInTheDocument()
    expect(screen.queryByText(LOAD_ERROR)).not.toBeInTheDocument()
  })
})

describe('ComputerUsePanel layout (one card, like Settings > Browser)', () => {
  beforeEach(() => vi.clearAllMocks())

  it('shows one card and one main control; everything else is under a collapsed More', async () => {
    await renderPanel(snapshot({ supported: true, enabled: true, platform: 'macos', cursor_motion_supported: true }))
    const card = await screen.findByTestId('cu-main-card')
    expect(within(card).getByRole('switch', { name: ENABLE_LABEL })).toBeInTheDocument()
    expect(await within(card).findByTestId('cu-setup-status')).toHaveAttribute('data-part', 'summary')
    expect(screen.getByRole('switch', { name: /attach screenshots/i })).toBeInTheDocument()
    expect(screen.getByTestId('cu-privacy-footer')).toBeInTheDocument()
    // Collapsed by default: no limit field, cursor toggle or driver rows yet.
    expect(screen.queryByLabelText('Max tree nodes')).not.toBeInTheDocument()
    expect(screen.queryByRole('switch', { name: /cursor motion/i })).not.toBeInTheDocument()
    expect(screen.queryByTestId('cu-status-driver')).not.toBeInTheDocument()
    expect(screen.getAllByRole('switch')).toHaveLength(2)
    await openMore()
    expect(await screen.findByLabelText('Max tree nodes')).toBeInTheDocument()
    expect(screen.getByRole('switch', { name: /cursor motion/i })).toBeInTheDocument()
    expect(await screen.findByTestId('cu-status-driver')).toBeInTheDocument()
  })
})

/* ── the desktop agent's setup card ────────────────────────────────────── */

describe('ComputerUsePanel: the desktop agent card', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.setItem(PREVIEW_ASK_KIRO_CREW, '1')
    ;(api.getDesktopAgentState as ReturnType<typeof vi.fn>).mockResolvedValue({
      available: true, reason: '', screenshots: false, speak_replies: false, preview: true, slot: '', session_key: '',
      run: { state: 'idle', reason: '', target_app: '' },
    })
    window.desktopAgentAPI = {
      getConfig: vi.fn(async () => ({ enabled: false, hotkey: '', suggested: 'Alt+Space', offered: true })),
      setConfig: vi.fn(async () => ({ ok: true, error: '' })),
      onShortcut: vi.fn(() => () => {}),
      reportState: vi.fn(async () => true),
      hidePanel: vi.fn(),
      getMicStatus: vi.fn(async () => 'granted' as const),
      askMic: vi.fn(async () => ({ granted: true, error: '' as const })),
      onShellStop: vi.fn(() => () => {}),
      onStopOtherVoice: vi.fn(() => () => {}),
      claimMic: vi.fn(),
    }
  })
  afterEach(() => {
    delete window.desktopAgentAPI
    localStorage.removeItem(PREVIEW_ASK_KIRO_CREW)
  })

  it('draws no Ask Kiro Crew section while its feature preview is off, and the rest of the page stays', async () => {
    localStorage.removeItem(PREVIEW_ASK_KIRO_CREW)
    await renderPanel()
    expect(await screen.findByTestId('cu-main-card')).toBeInTheDocument()
    await waitFor(() => expect(window.desktopAgentAPI!.getConfig).toHaveBeenCalled())
    expect(screen.queryByRole('heading', { name: i18nT('desktopAgent.ask') })).toBeNull()
    expect(screen.queryByTestId('desktop-agent-turn-on-computer-use')).toBeNull()
    expect(api.getDesktopAgentState).not.toHaveBeenCalled()
    act(() => { cachePreviewFlag(PREVIEW_ASK_KIRO_CREW, true) })
    expect(await screen.findByRole('heading', { name: i18nT('desktopAgent.ask') }, LAZY_DIALOG)).toBeInTheDocument()
  })

  it('Turn on Computer Use makes the enable switch\'s own save', async () => {
    await renderPanel()
    const turnOn = await screen.findByTestId('desktop-agent-turn-on-computer-use', {}, LAZY_DIALOG)
    fireEvent.click(turnOn)
    await waitFor(() => expect(api.saveComputerUseConfig).toHaveBeenCalledExactlyOnceWith({ enabled: true }))
  })

  it('a policy lock that greys out the switch leaves Turn on unclickable too', async () => {
    await renderPanel(snapshot({ locked_by_policy: true }))
    const turnOn = await screen.findByTestId('desktop-agent-turn-on-computer-use', {}, LAZY_DIALOG)
    expect(turnOn).toBeDisabled()
    fireEvent.click(turnOn)
    expect(api.saveComputerUseConfig).not.toHaveBeenCalled()
  })
})
