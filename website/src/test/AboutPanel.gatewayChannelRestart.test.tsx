//
// Contract under test — the gateway (non-Electron) channel switcher and the
// standalone Restart control in Settings > About.
//
// Why these exist: a wheel install cannot replace its own code, so the panel
// hands the user an installer command. Two things were missing afterwards.
//
// - There was no way to change WHICH channel is followed. The switcher offers
//   the same two lanes as the desktop, stable ⇄ insider. Nightly is a
//   deliberate pinned install (`cli.sh --channel nightly`), not a destination
//   one click away from Stable, so its segment appears only for an install
//   already on that lane — as an exit, never an entrance.
// - There was no way to RELOAD after running the command. The installer
//   replaced the code on disk while this process kept executing the old
//   version, and killing it by hand was the only route.
//
// The switcher must only appear where the backend can honour it: a git checkout
// follows a remote and a desktop bundle / container is updated by something
// else, so both report no channel and get no control.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor, cleanup, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { store } from '../store'
import { setUpdateProgress, sseConnected, sseDisconnected, sseStatus } from '../store/dashboardSlice'
import { MemoryRouter } from 'react-router-dom'
import { AboutPanel } from '../pages/settings/AboutPanel'
import { i18nT } from '../i18n/t'

/** A minimal-but-valid status payload; `sseStatus` dereferences it, so never null. */
const BLANK_STATUS = {
  uptime: '1m', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0,
} as const

/**
 * Route every request the panel makes. `posts` records POST urls + bodies so a
 * test can assert what the control actually sent, not merely that it rendered.
 */
function stubFetch(opts: {
  check?: Record<string, unknown>
  channelResponse?: Record<string, unknown>
  channelStatus?: number
} = {}) {
  const posts: { url: string; body: unknown }[] = []
  const json = (body: unknown, status = 200) => ({
    ok: status < 400,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body),
    headers: new Headers({ 'content-type': 'application/json' }),
  })
  const spy = vi.fn(async (input: unknown, init?: RequestInit) => {
    const url = String(input)
    if (init?.method === 'POST') {
      posts.push({ url, body: init.body ? JSON.parse(String(init.body)) : null })
      if (url.includes('/api/update/channel')) {
        return json(opts.channelResponse ?? { ok: true, channel: 'nightly' }, opts.channelStatus ?? 200)
      }
      return json({ ok: true })
    }
    if (url.includes('/api/update/check')) return json(opts.check ?? {})
    if (url.includes('/api/changelog')) return json({ content: '' })
    return json({})
  })
  vi.stubGlobal('fetch', spy)
  return posts
}

function mountWeb() {
  // No window.updateAPI => isDesktop false => the gateway branch renders.
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <AboutPanel />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

/** Seed the background check's answer, which is what the switcher reads on mount. */
function seedStatus(extra: Record<string, unknown>) {
  store.dispatch(sseStatus({ ...BLANK_STATUS, ...extra } as never))
}

describe('AboutPanel gateway channel switcher', () => {
  beforeEach(() => {
    delete (window as unknown as { updateAPI?: unknown }).updateAPI
  })
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
    store.dispatch(sseStatus({ ...BLANK_STATUS } as never))
  })

  it('offers stable and insider only, marking the followed one selected', async () => {
    stubFetch()
    seedStatus({ update_channel: 'insider' })
    mountWeb()

    const switcher = await screen.findByTestId('gateway-channel-switcher')
    for (const lane of ['Stable', 'Insider']) {
      expect(within(switcher).getByTitle(lane)).toBeTruthy()
    }
    // Nightly ships untested `main` HEAD. Following it is a deliberate install,
    // so it must not sit beside Stable as a third equal option one click away.
    expect(within(switcher).queryByTitle('Nightly')).toBeNull()
  })

  it('shows the LTS lane read-only, with no switcher', async () => {
    // RFC LTS edition D11: the backend holds an LTS build on lts
    // and refuses every switch, so a control offering stable or insider would
    // only fail.
    stubFetch()
    seedStatus({ update_channel: 'lts' })
    mountWeb()

    const row = await screen.findByTestId('gateway-channel-locked')
    // A translated label, not the raw id.
    expect(row.textContent).toContain('LTS (long-term support)')
    expect(screen.queryByTestId('gateway-channel-switcher')).toBeNull()
  })

  it('keeps nightly on screen for an install already following it, as an exit', async () => {
    // A two-segment control whose value is `nightly` matches nothing and shows
    // no indicator at all -- the user could not tell which lane they are on.
    // Rendering the segment keeps the answer truthful and leaves one click back
    // to Stable.
    const posts = stubFetch({ channelResponse: { ok: true, channel: 'stable', checked: true, available: false } })
    seedStatus({ update_channel: 'nightly', release_channel: 'nightly' })
    mountWeb()

    const switcher = await screen.findByTestId('gateway-channel-switcher')
    expect(within(switcher).getByTitle('Nightly')).toBeTruthy()

    fireEvent.click(within(switcher).getByTitle('Stable'))
    await waitFor(() => {
      const call = posts.find(p => p.url.includes('/api/update/channel'))
      expect(call!.body).toEqual({ channel: 'stable' })
    })
  })

  it('keeps the nightly segment while the running build is still nightly', async () => {
    // The window right after the exit click: the followed lane is stable, the
    // bytes are still nightly. Dropping the segment here would strand an
    // accidental click with no way back until the install actually moved.
    stubFetch()
    seedStatus({ update_channel: 'stable', release_channel: 'nightly' })
    mountWeb()

    const switcher = await screen.findByTestId('gateway-channel-switcher')
    expect(within(switcher).getByTitle('Nightly')).toBeTruthy()
  })

  it('sends the picked channel to the backend', async () => {
    const posts = stubFetch({ channelResponse: {
      ok: true,
      channel: 'insider',
      check_status: 'succeeded',
      update_available: false,
    } })
    seedStatus({ update_channel: 'stable' })
    mountWeb()

    const switcher = await screen.findByTestId('gateway-channel-switcher')
    fireEvent.click(within(switcher).getByTitle('Insider'))

    await waitFor(() => {
      const call = posts.find(p => p.url.includes('/api/update/channel'))
      expect(call).toBeTruthy()
      expect(call!.body).toEqual({ channel: 'insider' })
    })
  })

  // A switch re-runs the check, so its answer joins the newest-answer ordering
  // the hero and the card share (#34868).
  it('a switch whose re-check succeeds clears an older background failure', async () => {
    stubFetch({ channelResponse: {
      ok: true, channel: 'insider', check_status: 'succeeded', update_available: false, last_checked_at: 200,
    } })
    seedStatus({ update_channel: 'stable', update_check_status: 'failed', update_last_checked_at: 100 })
    mountWeb()
    expect(await screen.findByTestId('check-failed')).toBeTruthy()

    fireEvent.click(within(await screen.findByTestId('gateway-channel-switcher')).getByTitle('Insider'))

    await waitFor(() => expect(screen.getByTestId('hero-up-to-date')).toBeTruthy())
    expect(screen.queryByTestId('check-failed')).toBeNull()
  })

  it('a switch whose re-check fails shows the failure and its reason, not a stale green', async () => {
    stubFetch({ channelResponse: {
      ok: true, channel: 'insider', check_status: 'failed', update_available: null,
      error_code: 'feed_unreachable', last_checked_at: 200,
    } })
    seedStatus({ update_channel: 'stable', update_check_status: 'succeeded', update_available: false, update_last_checked_at: 100 })
    mountWeb()
    expect(await screen.findByTestId('hero-up-to-date')).toBeTruthy()

    fireEvent.click(within(await screen.findByTestId('gateway-channel-switcher')).getByTitle('Insider'))

    expect((await screen.findByTestId('check-failed')).textContent).toContain('release feed')
    expect(screen.queryByTestId('hero-up-to-date')).toBeNull()
  })

  it('keeps the verdict a successful switch just found instead of discarding it', async () => {
    // The switch response IS the re-run check against the new lane. This handler
    // was left reading the pre-rename keys (`available` / `checked` /
    // `remote_version` / `self_updatable`), so a switch that FOUND an update
    // wrote false into both flags and blanked the target — throwing away the very
    // answer the switch was made to get.
    // The switcher offers stable ⇄ insider only: a nightly build reports
    // channelSwitchable=false because it is a separate pinned install.
    stubFetch({ channelResponse: {
      ok: true,
      channel: 'insider',
      check_status: 'succeeded',
      update_available: true,
      latest_version: '0.9.9',
      can_apply: false,
      update_command: 'curl -fsSL https://example.invalid/cli.sh | sh',
    } })
    seedStatus({ update_channel: 'stable' })
    mountWeb()

    const switcher = await screen.findByTestId('gateway-channel-switcher')
    fireEvent.click(within(switcher).getByTitle('Insider'))

    // The found version reaches the panel...
    expect(await screen.findByText(/0\.9\.9/)).toBeTruthy()
    // ...and the install that cannot self-apply is given the command instead of
    // a button the gateway would refuse.
    expect(await screen.findByTestId('manual-update-command')).toBeTruthy()
  })

  it('does not re-send the channel already followed', async () => {
    const posts = stubFetch()
    seedStatus({ update_channel: 'stable' })
    mountWeb()

    const switcher = await screen.findByTestId('gateway-channel-switcher')
    await act(async () => { fireEvent.click(within(switcher).getByTitle('Stable')) })

    // A no-op POST would drop the cached verdict for nothing and re-hit the feed.
    await new Promise(r => setTimeout(r, 20))
    expect(posts.some(p => p.url.includes('/api/update/channel'))).toBe(false)
  })

  it('surfaces a rejected switch instead of showing the new lane as selected', async () => {
    stubFetch({ channelResponse: { error: 'not applicable', code: 'channel_not_applicable_git' }, channelStatus: 409 })
    seedStatus({ update_channel: 'stable' })
    mountWeb()

    const switcher = await screen.findByTestId('gateway-channel-switcher')
    fireEvent.click(within(switcher).getByTitle('Insider'))

    await waitFor(() => expect(screen.getByTestId('gateway-channel-error')).toBeTruthy())
  })

  it('includes the backend reason so a refused switch is recoverable', async () => {
    // The 409s carry the only actionable detail there is. A bare "Couldn't switch
    // channel" leaves the user with no next step.
    const reason = 'A git checkout follows its git remote, not a release channel.'
    stubFetch({ channelResponse: { error: reason, code: 'channel_not_applicable_git' }, channelStatus: 409 })
    seedStatus({ update_channel: 'stable' })
    mountWeb()

    const switcher = await screen.findByTestId('gateway-channel-switcher')
    fireEvent.click(within(switcher).getByTitle('Insider'))

    await waitFor(() => {
      expect(screen.getByTestId('gateway-channel-error').textContent).toContain('git remote')
    })
  })

  it('is absent when the layout has no channel to switch', async () => {
    // A git checkout / desktop bundle / container reports update_channel "" —
    // the backend answers 409, so offering the control would be a lie.
    stubFetch()
    seedStatus({ update_channel: '' })
    mountWeb()

    await screen.findByRole('button', { name: /check for updates/i })
    expect(screen.queryByTestId('gateway-channel-switcher')).toBeNull()
  })

  it('says out loud that a switch installs nothing, without needing the disclosure', async () => {
    // The segmented control highlights the new lane as soon as the switch
    // succeeds, so a user reasonably concludes they are ON that lane. Nothing has
    // moved until they run the command. That caveat cannot live only behind the
    // collapsed "What's the difference" toggle, because the misreading happens
    // precisely to the user who never opened it.
    stubFetch()
    // The backend reports the move: the running build is ahead of everything the
    // followed lane publishes, so that lane has never shipped these bytes.
    seedStatus({
      update_channel: 'insider',
      update_channel_move_pending: true,
      release_channel: 'stable',
      update_command: 'curl -fsSL https://example.test/cli.sh | sh -s -- --channel insider',
    })
    mountWeb()

    await screen.findByTestId('gateway-channel-switcher')
    // Visible with the disclosure still collapsed.
    expect(screen.queryByTestId('gateway-channel-help')).toBeNull()
    expect(screen.getByTestId('gateway-channel-pending-note')).toBeTruthy()
  })

  it('calls a lane move a SWITCH, not an update, on an arm-capable install', async () => {
    // `channel_move_pending` is only true when the running build is NEWER, so the
    // arm's target is older by construction. Labelling that primary action
    // "Update to v0.4.1" while running v0.5.0rc3 is the same direction-blind copy
    // this change removes from the badge and the note.
    stubFetch()
    seedStatus({
      update_available: false,
      update_check_status: 'succeeded',
      update_can_apply: false,
      update_can_arm: true,
      update_channel: 'stable',
      update_channel_move_pending: true,
      update_latest_version: '0.4.1rc1',
      update_latest_version_display: '0.4.1',
      update_command: 'curl -fsSL https://example.test/cli.sh | sh -s -- --channel stable',
    })
    mountWeb()

    const flow = await screen.findByTestId('in-app-update')
    expect(flow.textContent).toContain('0.4.1')
    expect(flow.textContent?.toLowerCase()).toContain('switch')
    expect(flow.textContent?.toLowerCase()).not.toContain('update to')
  })

  it('names the version the chosen lane publishes, because the move can be a downgrade', async () => {
    // Switching back to Stable from a newer Insider build INSTALLS AN OLDER
    // version. "Run the command below" without the target left the user unable to
    // tell what they were about to install -- and the panel used to compound it by
    // folding the running 0.5.0rc3 to a clean "v0.5.0" beside a green "Up to date".
    stubFetch()
    seedStatus({
      update_available: false,
      update_check_status: 'succeeded',
      update_channel: 'stable',
      update_channel_move_pending: true,
      update_latest_version: '0.4.1rc1',
      update_latest_version_display: '0.4.1',
      release_channel: 'insider',
      update_command: 'curl -fsSL https://example.test/cli.sh | sh -s -- --channel stable',
    })
    mountWeb()

    const note = await screen.findByTestId('gateway-channel-pending-note')
    expect(note.textContent).toContain('0.4.1')
    // The hero badge must not read "Up to date" while a move is outstanding: the
    // feed comparison genuinely found nothing newer, which made the old green
    // pill true about the version and false about the state.
    expect(screen.queryByTestId('hero-up-to-date')).toBeNull()
    expect(screen.getByTestId('hero-channel-move-pending')).toBeTruthy()
  })

  it('does not tell a promoted-stable install it is mid-switch', async () => {
    // The regression that made this predicate backend-derived. Promotion
    // re-points the soaked candidate's bytes without re-stamping them, so a
    // stable install's `release_channel` (derived from the version string) reads
    // `insider` forever. Comparing that against the followed channel showed the
    // switch note -- and the installer command under it -- to every stable user,
    // permanently, with nothing to switch.
    stubFetch()
    seedStatus({
      update_available: false,
      update_check_status: 'succeeded',
      update_channel: 'stable',
      update_channel_move_pending: false,
      release_channel: 'insider',
      update_command: 'curl -fsSL https://example.test/cli.sh | sh -s -- --channel stable',
    })
    mountWeb()

    await screen.findByTestId('gateway-channel-switcher')
    expect(screen.queryByTestId('gateway-channel-pending-note')).toBeNull()
    expect(screen.queryByTestId('manual-update-instructions')).toBeNull()
    expect(screen.getByTestId('hero-up-to-date')).toBeTruthy()
  })

  it('withholds the switch note when there is no command for it to point at', async () => {
    // The sentence says "run the command below". With no command resolved (failed
    // check, offline host) it would dangle, the same way it did when it was gated
    // on `update_available` alone.
    stubFetch()
    seedStatus({
      update_channel: 'insider',
      update_channel_move_pending: true,
      release_channel: 'stable',
      update_command: '',
    })
    mountWeb()

    await screen.findByTestId('gateway-channel-switcher')
    expect(screen.queryByTestId('gateway-channel-pending-note')).toBeNull()
  })

  it('retires the switch note once the followed lane has published the running build', async () => {
    stubFetch()
    seedStatus({ update_channel: 'stable', update_channel_move_pending: false })
    mountWeb()

    await screen.findByTestId('gateway-channel-switcher')
    expect(screen.queryByTestId('gateway-channel-pending-note')).toBeNull()
  })

  it('explains the lanes it offers behind the disclosure', async () => {
    stubFetch()
    seedStatus({ update_channel: 'stable' })
    mountWeb()

    const toggle = await screen.findByTestId('gateway-channel-help-toggle')
    expect(toggle.getAttribute('aria-expanded')).toBe('false')
    expect(screen.queryByTestId('gateway-channel-help')).toBeNull()

    fireEvent.click(toggle)
    const help = screen.getByTestId('gateway-channel-help')
    expect(toggle.getAttribute('aria-expanded')).toBe('true')
    // Every lane the switcher offers must be explained, or the control asks for
    // a choice it never described.
    for (const label of [/stable/i, /insider/i]) {
      expect(help.textContent).toMatch(label)
    }
    // And no definition for a lane it does not offer: that reads as an
    // invitation to hunt for a missing segment. The collapsed prompt names the
    // same two lanes for the same reason.
    expect(help.textContent).not.toMatch(/nightly/i)
    expect(toggle.textContent).not.toMatch(/nightly/i)
  })

  it('explains nightly for the install that is on it', async () => {
    stubFetch()
    seedStatus({ update_channel: 'nightly', release_channel: 'nightly' })
    mountWeb()

    fireEvent.click(await screen.findByTestId('gateway-channel-help-toggle'))
    expect(screen.getByTestId('gateway-channel-help').textContent).toMatch(/nightly/i)
  })
})

describe('AboutPanel gateway restart', () => {
  beforeEach(() => {
    delete (window as unknown as { updateAPI?: unknown }).updateAPI
  })
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
    store.dispatch(sseStatus({ ...BLANK_STATUS } as never))
  })

  it('offers Restart beside the installer command a wheel install must run', async () => {
    const posts = stubFetch()
    // update_available + !can_apply is the manual-update path: the command is the
    // only way forward, and restarting is the step that used to be missing.
    seedStatus({
      update_available: true,
      update_check_status: 'succeeded',
      update_can_apply: false,
      update_command: 'curl -fsSL https://example.test/cli.sh | sh -s -- --channel stable',
      update_channel: 'stable',
    })
    mountWeb()

    await screen.findByTestId('manual-update-command')
    const restart = screen.getByTestId('gateway-restart')
    // Two-step: the first click only arms it.
    fireEvent.click(restart)
    // The first click only arms: the button turns to the warn colour and no restart is posted.
    await waitFor(() => expect(screen.getByTestId('gateway-restart').className).toContain('warn'))
    expect(posts.some(p => p.url.includes('/api/restart'))).toBe(false)

    fireEvent.click(screen.getByTestId('gateway-restart'))
    await waitFor(() => expect(posts.some(p => p.url.includes('/api/restart'))).toBe(true))
  })

  it('offers Restart even when no update is available', async () => {
    // The reason this is a STANDING control: a restart is how the install picks
    // up code that already changed on disk (a re-run installer, a local
    // `pip install -e .`, a config change). None of those imply a pending
    // release, so gating the button on update_available hides it exactly when a
    // developer needs it.
    const posts = stubFetch()
    seedStatus({ update_available: false, update_check_status: 'succeeded', update_channel: 'stable' })
    mountWeb()

    const row = await screen.findByTestId('gateway-restart-row')
    // The restart execs in place, so a person who checks the PID afterwards
    // must not read the unchanged number as a restart that never happened.
    // Only POSIX keeps the PID: Windows' execv starts a new process. That
    // detail sits in the row's info button; the cost of a restart (sessions
    // disconnect) stays visible body text under the button.
    expect(row.textContent).not.toContain(i18nT('pages.settings.aboutPanel.restart_row_note'))
    expect(within(screen.getByTestId('gateway-restart-row-tip')).getByRole('button').getAttribute('title'))
      .toContain('On macOS and Linux the process ID stays the same')
    const consequence = within(row).getByTestId('gateway-restart-row-consequence')
    expect(consequence.textContent).toBe(i18nT('pages.settings.aboutPanel.restart_row_consequence'))
    expect(consequence.textContent).toContain('Sessions briefly disconnect')
    expect(consequence.closest('.sr-only')).toBeNull()
    expect(consequence.closest('[data-settings-hint]')).toBeNull()
    // No update card at all in this state.
    expect(screen.queryByTestId('manual-update-command')).toBeNull()

    const btn = screen.getByTestId('gateway-restart-standing')
    fireEvent.click(btn)
    fireEvent.click(screen.getByTestId('gateway-restart-standing'))
    await waitFor(() => expect(posts.some(p => p.url.includes('/api/restart'))).toBe(true))
  })

  it('a single click never restarts, and the arm expires on its own', async () => {
    vi.useFakeTimers()
    try {
      const posts = stubFetch()
      seedStatus({ update_available: false, update_check_status: 'succeeded', update_channel: 'stable' })
      mountWeb()
      await act(async () => { await vi.advanceTimersByTimeAsync(500) })

      const btn = screen.getByTestId('gateway-restart-standing')
      fireEvent.click(btn)
      // Armed but not fired.
      expect(posts.some(p => p.url.includes('/api/restart'))).toBe(false)

      // An armed control left on screen must not stay a trap for a later click.
      await act(async () => { await vi.advanceTimersByTimeAsync(6000) })
      fireEvent.click(screen.getByTestId('gateway-restart-standing'))
      await act(async () => { await vi.advanceTimersByTimeAsync(50) })
      expect(posts.some(p => p.url.includes('/api/restart'))).toBe(false)
    } finally {
      vi.useRealTimers()
    }
  })

  it('shows the installer command for a lane move even with no newer version', async () => {
    // Switching from nightly back to stable is a DOWNGRADE: `update_available` is false,
    // yet the command is still the only thing that performs the move. Gating the
    // command on `update_available` alone left the switcher's own note ("run the command
    // below") pointing at nothing in exactly that case.
    stubFetch()
    seedStatus({
      update_available: false,
      update_check_status: 'succeeded',
      update_can_apply: false,
      update_command: 'curl -fsSL https://example.test/cli.sh | sh -s -- --channel stable',
      update_channel: 'stable',
      update_channel_move_pending: true,
      release_channel: 'nightly',
    })
    mountWeb()

    await screen.findByTestId('manual-update-command')
    // And it does not claim a new version exists, because none does.
    expect(screen.queryByText(/a new version/i)).toBeNull()
  })

  it('does not render two Restart buttons at once', async () => {
    // The manual-update card already carries a Restart wired to the same
    // mutation. Two identical buttons a few rows apart read as two different
    // actions, so the standing row stands down while that card is on screen.
    stubFetch()
    seedStatus({
      update_available: true,
      update_check_status: 'succeeded',
      update_can_apply: false,
      update_command: 'curl -fsSL https://example.test/cli.sh | sh',
      update_channel: 'stable',
    })
    mountWeb()

    await screen.findByTestId('gateway-restart')
    expect(screen.queryByTestId('gateway-restart-row')).toBeNull()
  })

  /** Every Restart control the Updates card body can draw, to count them. */
  const restartButtons = () => ['gateway-restart', 'gateway-restart-installed', 'gateway-restart-armed',
    'gateway-restart-standing'].filter(id => screen.queryByTestId(id))

  /** An update to 9.9.9 offered to an install that cannot apply it itself. */
  const OFFER = {
    update_available: true,
    update_check_status: 'succeeded',
    update_can_apply: false,
    update_latest_version: '9.9.9',
    update_channel: 'stable',
  }

  // An update card that draws no Restart of its own leaves the standing row as
  // the only way to restart from the panel, and restarting is the next step.
  it.each([
    {
      name: 'the in-app update flow, even with an installer command in status',
      status: {
        update_can_arm: true,
        update_managed_by: 'kirocrew',
        update_command: 'curl -fsSL https://example.test/cli.sh | sh',
      },
      card: 'in-app-update',
    },
    { name: 'an installer card with no command', status: { update_can_arm: false }, card: 'manual-update-instructions' },
    {
      name: 'a policy-managed update',
      status: { update_can_arm: false, update_managed_by: 'command' },
      card: 'policy-managed-update-note',
    },
  ])('keeps the standing Restart beside $name', async ({ status, card }) => {
    const posts = stubFetch()
    seedStatus({ ...OFFER, ...status })
    mountWeb()

    await screen.findByTestId(card)
    expect(restartButtons()).toEqual(['gateway-restart-standing'])
    // Nothing is armed or staged, so this restart does not update: the row
    // draws no update line, keeps the short cost line visible, and puts the
    // rest of what a plain restart does in its info button.
    expect(screen.queryByTestId('gateway-restart-row-note')).toBeNull()
    expect(screen.getByTestId('gateway-restart-row-consequence').textContent)
      .toBe(i18nT('pages.settings.aboutPanel.restart_row_consequence'))
    expect(within(screen.getByTestId('gateway-restart-row-tip')).getByRole('button').getAttribute('title'))
      .toBe(i18nT('pages.settings.aboutPanel.restart_row_note'))
    expect(screen.getByTestId('gateway-restart-standing').textContent)
      .toContain(i18nT('pages.settings.aboutPanel.restart_gateway'))
    fireEvent.click(screen.getByTestId('gateway-restart-standing'))
    fireEvent.click(screen.getByTestId('gateway-restart-standing'))
    await waitFor(() => expect(posts.some(p => p.url.includes('/api/restart'))).toBe(true))
  })

  // The installed and armed steps draw their own Restart, so the standing row
  // stands down there, as it does beside the installer command.
  it.each([
    {
      step: 'installed',
      status: { update_restart_ready: true, update_restart_ready_version: '9.9.9', update_restart_ready_reason: 'staged' },
      button: 'gateway-restart-installed',
    },
    { step: 'armed', status: { update_armed_version: '9.9.9' }, button: 'gateway-restart-armed' },
  ])('shows one Restart at the $step step', async ({ status, button }) => {
    stubFetch()
    seedStatus({ ...OFFER, update_can_arm: true, update_managed_by: 'kirocrew', ...status })
    mountWeb()

    await screen.findByTestId(button)
    expect(restartButtons()).toEqual([button])
  })

  // A restart that starts an update must not be called one "without updating".
  it.each([
    {
      // 9.9.8 was armed for the next start before the offer moved on to 9.9.9.
      name: 'an update armed before the offer moved on',
      status: { update_can_arm: true, update_managed_by: 'kirocrew', update_armed_version: '9.9.8' },
      card: 'in-app-update',
    },
    {
      name: 'the offered update installed beside a policy-managed install',
      status: {
        update_can_arm: false,
        update_managed_by: 'command',
        update_restart_ready: true,
        update_restart_ready_version: '9.9.9',
        update_restart_ready_reason: 'staged',
      },
      card: 'policy-managed-update-note',
    },
    {
      // A restart starts the staged 9.9.8, so the card still offers 9.9.9.
      name: 'an older build staged while a newer one is offered',
      status: {
        update_can_arm: true,
        update_managed_by: 'kirocrew',
        update_restart_ready: true,
        update_restart_ready_version: '9.9.8',
        update_restart_ready_reason: 'staged',
      },
      card: 'in-app-update',
    },
    {
      // A restart picks up the new build that replaced the served bundle.
      name: 'a served bundle gone from under the running process',
      status: {
        update_can_arm: true,
        update_managed_by: 'kirocrew',
        update_restart_ready: true,
        update_restart_ready_version: '',
        update_restart_ready_reason: 'assets_gone',
      },
      card: 'in-app-update',
    },
  ])('says what the standing Restart loads beside $name', async ({ status, card }) => {
    stubFetch()
    seedStatus({ ...OFFER, ...status })
    mountWeb()

    await screen.findByTestId(card)
    expect(screen.getByTestId('gateway-restart-standing').textContent)
      .toContain(i18nT('pages.settings.aboutPanel.restart_gateway'))
    expect(screen.getByTestId('gateway-restart-row-note').textContent)
      .toBe(i18nT('pages.settings.aboutPanel.restart_loads_waiting_update'))
    // The update line names the same cost, so the plain-restart line and tip go.
    expect(screen.queryByTestId('gateway-restart-row-tip')).toBeNull()
    expect(screen.queryByTestId('gateway-restart-row-consequence')).toBeNull()
  })

  it('treats the connection drop after a restart as success, not failure', async () => {
    // os.execv replaces the process image, so the POST's connection is reset by
    // the very thing it asked for, and the socket drops with it (the store
    // starts disconnected). Reporting that as an error would tell the user the
    // restart failed at the exact moment it worked.
    vi.stubGlobal('fetch', vi.fn(async (input: unknown, init?: RequestInit) => {
      const url = String(input)
      if (init?.method === 'POST' && url.includes('/api/restart')) throw new TypeError('Failed to fetch')
      return {
        ok: true, status: 200,
        json: async () => (url.includes('/api/update/check') ? {} : {}),
        text: async () => '{}',
        headers: new Headers({ 'content-type': 'application/json' }),
      }
    }))
    seedStatus({
      update_available: true,
      update_check_status: 'succeeded',
      update_can_apply: false,
      update_command: 'curl -fsSL https://example.test/cli.sh | sh',
      update_channel: 'stable',
    })
    mountWeb()

    await screen.findByTestId('manual-update-command')
    fireEvent.click(screen.getByTestId('gateway-restart'))
    fireEvent.click(screen.getByTestId('gateway-restart'))

    // The button reports the restart in progress rather than an error.
    await waitFor(() => {
      const btn = screen.getByTestId('gateway-restart')
      expect(btn.getAttribute('disabled')).not.toBeNull()
    })
  })

  it('a restart the gateway refuses after its 200 clears the busy button and shows why (#35351)', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: unknown, init?: RequestInit) => {
      const url = String(input)
      const restart = init?.method === 'POST' && url.includes('/api/restart')
      return {
        ok: true, status: 200,
        json: async () => (restart ? { ok: true, status: 'restarting' } : {}),
        text: async () => (restart ? '{"ok":true,"status":"restarting"}' : '{}'),
        headers: new Headers({ 'content-type': 'application/json' }),
      }
    }))
    seedStatus({
      update_available: true,
      update_check_status: 'succeeded',
      update_can_apply: false,
      update_command: 'curl -fsSL https://example.test/cli.sh | sh',
      update_channel: 'stable',
    })
    mountWeb()

    await screen.findByTestId('manual-update-command')
    fireEvent.click(screen.getByTestId('gateway-restart'))
    fireEvent.click(screen.getByTestId('gateway-restart'))
    await waitFor(() => expect(screen.getByTestId('gateway-restart').getAttribute('disabled')).not.toBeNull())

    act(() => { store.dispatch(setUpdateProgress({ step: 'restarting', detail: 'Restarting server…' })) })
    act(() => { store.dispatch(setUpdateProgress({ step: 'error', detail: 'Sessions did not drain in time.' })) })
    expect(await screen.findByTestId('manual-update-restart-error')).toHaveTextContent('Sessions did not drain in time.')
    expect(screen.getByTestId('gateway-restart').getAttribute('disabled')).toBeNull()
    act(() => { store.dispatch(setUpdateProgress(null)) })
  })

  it('a restart request lost while the socket is still connected shows the failure and frees the button', async () => {
    // The gateway answers a restart before it restarts, so a failed request
    // with this tab still connected means no restart is coming.
    vi.stubGlobal('fetch', vi.fn(async (input: unknown, init?: RequestInit) => {
      const url = String(input)
      if (init?.method === 'POST' && url.includes('/api/restart')) throw new TypeError('Failed to fetch')
      return {
        ok: true, status: 200,
        json: async () => ({}),
        text: async () => '{}',
        headers: new Headers({ 'content-type': 'application/json' }),
      }
    }))
    seedStatus({
      update_available: true,
      update_check_status: 'succeeded',
      update_can_apply: false,
      update_command: 'curl -fsSL https://example.test/cli.sh | sh',
      update_channel: 'stable',
    })
    store.dispatch(sseConnected())
    try {
      mountWeb()

      await screen.findByTestId('manual-update-command')
      fireEvent.click(screen.getByTestId('gateway-restart'))
      fireEvent.click(screen.getByTestId('gateway-restart'))
      expect(await screen.findByTestId('manual-update-restart-error')).toHaveTextContent('Restart failed')
      await waitFor(() => expect(screen.getByTestId('gateway-restart').getAttribute('disabled')).toBeNull())
    } finally {
      store.dispatch(sseDisconnected(null))
    }
  })
})
