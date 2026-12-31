// Download progress + download-failure rendering in Settings > About.
//
// Contract under test:
// - a `downloading` state with `percent` renders a DETERMINATE progress bar
// - without `percent` it falls back to the indeterminate label (the field is
//   optional in the emit and absent on the first downloading transition)
// - a DOWNLOAD-phase error keeps the update card mounted and offers a retry,
//   instead of unmounting it and reporting "Couldn't check for updates"
// - a CHECK-phase error still renders as the check status line
// - user-facing copy comes from the failure `code`, not from the raw library
//   `message`
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, cleanup, act, fireEvent, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'

import { store } from '../store'
import { MemoryRouter } from 'react-router-dom'
import { AboutPanel } from '../pages/settings/AboutPanel'
import { fmtSpeed } from '../api/helpers'
import { i18next } from '../i18n/all'
import { i18nT } from '../i18n/t'
import { fmtPercent } from '../i18n/format'

type UpdateState = Record<string, unknown>

/**
 * Mount the panel and return a setter that publishes an update state.
 *
 * AboutPanel does NOT subscribe to the bridge itself: useUpdateSubscription is
 * mounted in shell/appShell.tsx and writes every payload into the shared ['update-state']
 * React Query cache, which the panel reads with a disabled query. So the test
 * seeds that cache directly -- pushing through a locally-captured onState
 * callback would never reach the component.
 */
function mountWithStates(info: Record<string, unknown> = {}) {
  const download = vi.fn().mockResolvedValue({ ok: true })
  const install = vi.fn().mockResolvedValue({ ok: true })
  const relaunch = vi.fn().mockResolvedValue({ ok: true })
  const check = vi.fn().mockResolvedValue({ ok: true })
  ;(window as unknown as { updateAPI?: unknown }).updateAPI = {
    onState: () => () => {},
    check,
    download,
    armsOnQuit: true,
    install,
    relaunch,
    getInfo: vi.fn().mockResolvedValue({
      version: '0.1.2',
      channel: 'nightly',
      packaged: true,
      stampedChannel: 'nightly',
      channelSwitchable: false,
      ...info,
    }),
  }
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const utils = render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <AboutPanel />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
  return {
    ...utils,
    check,
    download,
    armsOnQuit: true,
    install,
    relaunch,
    setState: (s: UpdateState) => act(() => { qc.setQueryData(['update-state'], s) }),
  }
}

describe('AboutPanel download states', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: true, status: 200,
      json: async () => ({}),
      text: async () => '',
      headers: new Headers({ 'content-type': 'application/json' }),
    }))
  })
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
    delete (window as unknown as { updateAPI?: unknown }).updateAPI
  })

  it('takes the lane pair from the live push over the mount-time getInfo answer', async () => {
    // `info` is a one-shot getInfo() read from mount; every later check pushes its
    // own answer on the lifecycle payload. A check that runs while this panel is
    // open therefore has to win, or the chip keeps folding on a stale not-ahead
    // and renames insider bytes to a stable release that does not exist.
    const { setState } = mountWithStates({
      version: '0.5.0-insider.2',
      channel: 'stable',
      stampedChannel: 'insider',
      channelSwitchable: true,
      // The mount-time answer: stable publishes exactly these bytes.
      laneVersion: '0.5.0-insider.2',
      runningAheadOfLane: false,
    })
    // With only that, the chip folds -- the promoted-stable case.
    const chip = await screen.findByTestId('about-version')
    await waitFor(() => expect(chip.textContent).toContain('0.5.0'))
    expect(chip.textContent).not.toContain('insider')

    // A later check finds stable at an OLDER release: these bytes are ahead of it.
    setState({ state: 'not-available', laneVersion: '0.4.1-insider.1', runningAheadOfLane: true })
    await waitFor(() => expect(chip.textContent).toContain('0.5.0-insider.2'))
  })

  it('names a version the overnight restart did not bring in, only while it is newer than the app', async () => {
    const first = mountWithStates({ overnightFailed: '0.2.0' })
    const note = await screen.findByTestId('overnight-update-failed')
    expect(note.textContent).toContain(i18nT('pages.settings.aboutPanel.overnight_update_did_not_come_in', { version: '0.2.0' }))
    first.unmount()
    mountWithStates({ overnightFailed: '0.1.0' })
    // The app's own version is drawn from the same getInfo answer.
    await screen.findAllByText(/0\.1\.2/)
    expect(screen.queryByTestId('overnight-update-failed')).toBeNull()
  })

  it('keeps the card through the quit-time install and names each stage', async () => {
    // The card used to vanish on `installing`, leaving a dead dashboard for the
    // ~40s Squirrel stages the update with nothing saying an install was running.
    const { setState } = mountWithStates()
    setState({ state: 'installing', version: '0.1.3', stage: 'checking', reopens: true })
    const line = await screen.findByTestId('update-install-stage')
    expect(screen.getByTestId('update-card')).toBeTruthy()
    expect(line.textContent).toContain(i18nT('pages.settings.aboutPanel.install_stage_checking', { version: '0.1.3' }))
    // One line per step: what happens next is in the info button, not the body.
    expect(line.textContent).not.toContain(i18nT('pages.settings.aboutPanel.install_reopens'))
    expect(line.querySelector(`[title="${i18nT('pages.settings.aboutPanel.install_reopens')}"]`)).toBeTruthy()
    // No action while it installs: the quit is already under way.
    // The info button is the only control: nothing to click that installs or restarts.
    const buttons = within(screen.getByTestId('update-card')).queryAllByRole('button')
    expect(buttons.every(b => !b.textContent?.trim())).toBe(true)
    for (const stage of ['stopping', 'preparing', 'closing'] as const) {
      setState({ state: 'installing', version: '0.1.3', stage, reopens: true })
      await waitFor(() => expect(screen.getByTestId('update-install-stage').textContent)
        .toContain(i18nT(`pages.settings.aboutPanel.install_stage_${stage}`)))
    }
  })

  it('says that the downloaded update is prepared, not that it downloads again', async () => {
    const { setState } = mountWithStates()
    setState({ state: 'downloading', version: '0.1.3', percent: 100 })
    expect((await screen.findByTestId('update-progress-label')).textContent).toContain('100')
    setState({ state: 'downloading', version: '0.1.3', stage: 'preparing' })
    expect((await screen.findByTestId('update-install-stage')).textContent).toBe('Preparing the update.')
    const card = screen.getByTestId('update-card')
    expect(card.textContent).not.toMatch(/downloading/i)
    expect(within(card).queryByTestId('update-progress')).toBeNull()
    // Nothing to press until it is ready.
    expect(within(card).queryAllByRole('button')).toEqual([])
    setState({ state: 'downloading', version: '0.1.3' })
    await waitFor(() => expect(screen.getByTestId('update-progress-label').textContent).toMatch(/downloading/i))
  })

  it('disables every control that would reset the update state while an install runs', async () => {
    // A check clears the shared update state, which dropped the install card
    // until the next stage event; a channel move re-checks the feed.
    const { setState } = mountWithStates({ channelSwitchable: true, channel: 'stable', stampedChannel: 'stable' })
    ;(window as unknown as { updateAPI: Record<string, unknown> }).updateAPI.setChannel = vi.fn().mockResolvedValue({ ok: true })
    const checkBtn = await screen.findByTestId('about-check-for-updates')
    expect(checkBtn).not.toBeDisabled()
    setState({ state: 'installing', version: '0.1.3', stage: 'preparing', reopens: true })
    await screen.findByTestId('update-install-stage')
    expect(screen.getByTestId('about-check-for-updates')).toBeDisabled()
    // The label stays: the stage line beside it says why.
    expect(screen.getByTestId('about-check-for-updates').textContent).toContain(i18nT('pages.settings.aboutPanel.check_for_updates'))
    setState({ state: 'downloaded', version: '0.1.3' })
    await waitFor(() => expect(screen.getByTestId('about-check-for-updates')).not.toBeDisabled())
  })

  it('claims no stage for an install that sends none (the managed lane, an older shell)', async () => {
    const { setState } = mountWithStates()
    setState({ state: 'installing', version: '0.1.3' })
    const line = await screen.findByTestId('update-install-stage')
    expect(line.textContent).toContain(i18nT('pages.settings.aboutPanel.installing_version', { version: '0.1.3' }))
    expect(line.textContent).not.toContain(i18nT('pages.settings.aboutPanel.install_stage_checking', { version: '0.1.3' }))
  })

  it('leaves out the reopen line when the app does not come back by itself', async () => {
    const { setState } = mountWithStates()
    setState({ state: 'installing', version: '0.1.3', stage: 'preparing', reopens: false })
    const line = await screen.findByTestId('update-install-stage')
    expect(line.querySelector(`[title="${i18nT('pages.settings.aboutPanel.install_reopens')}"]`)).toBeNull()
  })

  it('says the update did not install and offers Install again, which runs the check', async () => {
    const { check } = mountWithStates({ installRetryFailed: '0.1.3' })
    const note = await screen.findByTestId('update-install-retry-failed')
    expect(note.textContent).toContain(i18nT('pages.settings.aboutPanel.install_retry_failed', { version: '0.1.3' }))
    // The notice's one control: no sentence sends the person to another button.
    const again = within(note).getByTestId('update-install-again')
    expect(again.textContent).toBe(i18nT('pages.settings.aboutPanel.install_again'))
    fireEvent.click(again)
    await waitFor(() => expect(check).toHaveBeenCalledTimes(1))
    // The failure keeps its agent hand-off (errors-use-error-notice).
    expect(within(note).getByRole('button', { name: /ask the agent/i })).toBeTruthy()
  })

  it('keeps the notice but offers no Install again where the updater cannot check', async () => {
    mountWithStates({ installRetryFailed: '0.1.3', disabled: 'volume' })
    const note = await screen.findByTestId('update-install-retry-failed')
    expect(note.textContent).toContain(i18nT('pages.settings.aboutPanel.install_retry_failed', { version: '0.1.3' }))
    expect(within(note).queryByTestId('update-install-again')).toBeNull()
    expect(screen.queryByTestId('about-check-for-updates')).toBeNull()
  })

  it('renders a determinate progress bar when percent is present', async () => {
    const { setState } = mountWithStates()
    setState({ state: 'downloading', version: '0.1.3', percent: 47, bytesPerSecond: 3.2 * 1024 * 1024 })

    const bar = await screen.findByTestId('update-progress')
    expect(bar.getAttribute('aria-valuenow')).toBe('47')
    // The label carries the percentage and the transfer rate.
    expect(screen.getByTestId('update-progress-label').textContent).toContain('47%')
    expect(screen.getByTestId('update-progress-label').textContent).toContain('MB/s')
  })

  it('writes the percent and the rate in the active locale', async () => {
    // A hand-built `${n}%` and `${mb.toFixed(1)} MB/s` read "47%" and "3.4 MB/s"
    // in every language; German puts a space before % and a comma in the rate.
    await i18next.changeLanguage('de')
    try {
      const { setState } = mountWithStates()
      setState({ state: 'downloading', version: '0.1.3', percent: 47, bytesPerSecond: 3.2 * 1024 * 1024 })
      const label = await screen.findByTestId('update-progress-label')
      expect(label.textContent).toContain(fmtPercent(0.47))
      expect(label.textContent).toContain(fmtSpeed(3.2 * 1024))
      expect(label.textContent).toContain('3,4')
      expect(label.textContent).not.toContain('47%')
    } finally {
      await i18next.changeLanguage('en')
    }
  })

  it('falls back to an indeterminate label before the first progress event', async () => {
    const { setState } = mountWithStates()
    setState({ state: 'downloading', version: '0.1.3' })

    const bar = await screen.findByTestId('update-progress')
    // No aria-valuenow: the bar is explicitly indeterminate, not "0%".
    expect(bar.hasAttribute('aria-valuenow')).toBe(false)
    expect(screen.getByTestId('update-progress-label').textContent).not.toContain('%')
  })

  it('clamps an out-of-range percent instead of overflowing the bar', async () => {
    const { setState } = mountWithStates()
    setState({ state: 'downloading', version: '0.1.3', percent: 140 })
    const bar = await screen.findByTestId('update-progress')
    expect(bar.getAttribute('aria-valuenow')).toBe('100')
  })

  it('keeps the update card and offers a retry when the DOWNLOAD phase fails', async () => {
    const { setState } = mountWithStates()
    setState({ state: 'found', version: '0.1.3' })
    expect(await screen.findByTestId('update-card')).toBeTruthy()

    setState({ state: 'error', phase: 'download', code: 'offline', version: '0.1.3', message: 'net::ERR' })

    // The card MUST survive: the user consented to this version, and losing it
    // on a transient error strands them with no way back.
    expect(await screen.findByTestId('update-download-error')).toBeTruthy()
    expect(screen.getByTestId('update-card')).toBeTruthy()
    expect(screen.getByText(/Retry/)).toBeTruthy()
    // NOT the check-failure wording.
    expect(screen.queryByText(/couldn.t check for updates/i)).toBeNull()
  })

  it('renders a CHECK phase failure as the status line, not inside the card', async () => {
    const { setState } = mountWithStates()
    setState({ state: 'error', phase: 'check', code: 'offline' })

    // Apostrophe-agnostic: the catalog string may use a typographic quote.
    expect(await screen.findByText(/couldn.t check for updates/i)).toBeTruthy()
    expect(screen.queryByTestId('update-card')).toBeNull()
  })

  it('uses curated copy from the code, not the raw library message', async () => {
    const { setState } = mountWithStates()
    setState({ state: 'found', version: '0.1.3' })
    setState({
      state: 'error',
      phase: 'download',
      code: 'integrity',
      version: '0.1.3',
      // What electron-updater actually produces -- unactionable for a user.
      message: 'sha512 checksum mismatch, expected AbC…, got XyZ…',
    })

    const row = await screen.findByTestId('update-download-error')
    expect(row.textContent).toContain('integrity check')
    expect(row.textContent).not.toContain('sha512')
  })

  it('prefers localized copy over raw library text for an unclassified failure', async () => {
    // st.message is electron-updater's developer-facing English. The localized
    // generic must win.
    const { setState } = mountWithStates()
    setState({ state: 'error', phase: 'check', code: 'unknown', message: 'ShipIt could not replace the application bundle.' })
    const row = await screen.findByText(/couldn.t check for updates/i)
    expect(row.textContent).not.toMatch(/ShipIt/)
    expect(row.textContent).toMatch(/something went wrong/i)
  })

  it('holds the install button disabled while the arm is in flight, with copy that promises no restart', async () => {
    // `update:install` only ARMS: the app does not restart or quit, so the card
    // must never say it will reopen automatically or sit on "Restarting...".
    const { setState } = mountWithStates()
    setState({ state: 'downloaded', version: '0.1.3' })

    const btn = await screen.findByRole('button', { name: /install when i quit/i })
    expect(btn.hasAttribute('disabled')).toBe(false)
    expect(screen.queryByRole('button', { name: /restart/i })).toBeNull()
    const cardText = (await screen.findByTestId('update-card')).textContent
    expect(cardText).toMatch(/installs the next time you quit/i)
    expect(cardText).not.toMatch(/reopen automatically|several minutes/i)
    fireEvent.click(btn)
    await waitFor(() => expect(btn.hasAttribute('disabled')).toBe(true))
  })

  it('shows an armed update as finished: installs when you quit, with a Restart and install now that relaunches', async () => {
    const { setState, relaunch, install } = mountWithStates()
    setState({ state: 'downloaded', version: '0.1.3' })
    fireEvent.click(await screen.findByRole('button', { name: /install when i quit/i }))
    await waitFor(() => expect(install).toHaveBeenCalledTimes(1))
    // The lane re-emits the same version, now armed.
    setState({ state: 'downloaded', version: '0.1.3', armed: true })

    const restartNow = await screen.findByTestId('update-restart-now')
    expect(restartNow.hasAttribute('disabled')).toBe(false)
    expect(restartNow.textContent).toMatch(/restart and install now/i)
    expect(screen.queryByRole('button', { name: /install when i quit/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /^restarting/i })).toBeNull()
    expect((await screen.findByTestId('update-ready-note')).textContent).toMatch(/installs when you quit/i)

    fireEvent.click(restartNow)
    await waitFor(() => expect(relaunch).toHaveBeenCalledTimes(1))
    expect(install).toHaveBeenCalledTimes(1)
  })

  it('offers the agent hand-off when Restart now is refused', async () => {
    const { setState, relaunch } = mountWithStates()
    relaunch.mockResolvedValue({ ok: false, error: 'relaunch is only available from the local dashboard' })
    setState({ state: 'downloaded', version: '0.1.3', armed: true })
    fireEvent.click(await screen.findByTestId('update-restart-now'))
    const notice = await screen.findByTestId('update-restart-error')
    expect(within(notice).getByText(i18nT('components.askAgent.ask_the_agent'))).toBeInTheDocument()
  })

  it('warns before dispatch when Windows will take over in a separate installer window', async () => {
    const { setState } = mountWithStates()
    setState({ state: 'downloaded', version: '0.1.3', installHandoff: 'windows-installer' })

    const cardText = (await screen.findByTestId('update-card')).textContent
    expect(cardText).toMatch(/Windows installation window/i)
    expect(cardText).toMatch(/progress/i)
  })

  it('announces no installer window for an update that is already unpacked', async () => {
    const { setState } = mountWithStates()
    setState({ state: 'downloaded', version: '0.1.3', installHandoff: 'automatic-relaunch' })
    expect((await screen.findByTestId('update-card')).textContent).not.toMatch(/installation window/i)
  })

  it('says how much disk space an update needs, and keeps Retry', async () => {
    const { setState } = mountWithStates()
    setState({ state: 'error', phase: 'download', code: 'disk-space', version: '9.9.9', message: 'not enough free disk space for the update' })
    const card = await screen.findByTestId('update-card')
    // The download came in: the line says what to do and names no failed download.
    const line = within(card).getByTestId('update-download-error').textContent
    expect(line).toMatch(/^an update needs about 2 GB of free disk space\. make room, then retry/i)
    expect(line).not.toMatch(/failed/i)
    expect(within(card).getByRole('button', { name: /^retry$/i })).toBeEnabled()
  })

  // When an update downloads but never applies, the card just re-offers the
  // same update after relaunch, leaving users with no next step. These pin the
  // escape hatch and its reassurance, so neither can be dropped silently.
  it('offers a platform-correct manual download once the update is staged', async () => {
    const { setState } = mountWithStates({ downloadUrl: 'https://download.crew.kiro.dev/desktop/nightly/latest/KiroCrew.dmg' })
    setState({ state: 'downloaded', version: '9.9.9' })
    const fallback = await screen.findByTestId('update-manual-fallback')
    const link = fallback.querySelector('a') as HTMLAnchorElement
    expect(link.getAttribute('href')).toBe(
      'https://download.crew.kiro.dev/desktop/nightly/latest/KiroCrew.dmg',
    )
    expect(link.target).toBe('_blank')
    // Reinstalling over the top must not read as destructive.
    expect(fallback.textContent).toMatch(/kept/i)
  })

  it('renders whatever lane the main process resolved (Linux AppImage)', async () => {
    const { setState } = mountWithStates({ downloadUrl: 'https://download.crew.kiro.dev/desktop/stable/latest/KiroCrew-x86_64.AppImage' })
    setState({ state: 'downloaded', version: '9.9.9' })
    const link = (await screen.findByTestId('update-manual-fallback')).querySelector('a')
    expect(link?.getAttribute('href')).toBe(
      'https://download.crew.kiro.dev/desktop/stable/latest/KiroCrew-x86_64.AppImage',
    )
  })

  it('offers the manual download when the download itself failed', async () => {
    const { setState } = mountWithStates({ downloadUrl: 'https://download.crew.kiro.dev/desktop/nightly/latest/KiroCrew.dmg' })
    setState({ state: 'error', phase: 'download', code: 'integrity', version: '9.9.9' })
    expect(await screen.findByTestId('update-manual-fallback')).toBeTruthy()
  })

  it('does not preempt the primary action while the update is only discovered', async () => {
    const { setState } = mountWithStates({ downloadUrl: 'https://download.crew.kiro.dev/desktop/nightly/latest/KiroCrew.dmg' })
    setState({ state: 'found', version: '9.9.9' })
    await screen.findByTestId('update-card')
    expect(screen.queryByTestId('update-manual-fallback')).toBeNull()
  })

  it('omits the link when the main process reports no publish lane', async () => {
    const { setState } = mountWithStates({ downloadUrl: null })
    setState({ state: 'downloaded', version: '9.9.9' })
    await screen.findByTestId('update-card')
    expect(screen.queryByTestId('update-manual-fallback')).toBeNull()
  })

  // The update lanes under electron/runtime/update/ (feed-lane.js,
  // managed-lane.js) emit phase:'install'; the panel must branch on it, or an
  // install failure is labelled "couldn't check for updates", unmounts the card,
  // and hides the manual-reinstall link at the exact moment it exists for.
  it('keeps an INSTALL failure in the card, labelled honestly, with the escape hatch', async () => {
    const { setState } = mountWithStates({
      downloadUrl: 'https://download.crew.kiro.dev/desktop/nightly/latest/KiroCrew.dmg',
    })
    setState({ state: 'error', phase: 'install', code: 'unknown', message: 'ShipIt failed', version: '9.9.9' })
    const row = await screen.findByTestId('update-download-error')
    expect(row.textContent).toMatch(/couldn.t install the update/i)
    expect(row.textContent).not.toMatch(/check for updates/i)
    // The card survives and still offers the manual route.
    expect(screen.getByTestId('update-card')).toBeTruthy()
    expect(screen.getByTestId('update-manual-fallback')).toBeTruthy()
  })

  it('says to open the app anew when it cannot ask for the password', async () => {
    const { setState } = mountWithStates()
    setState({ state: 'error', phase: 'install', code: 'reopen-first', version: '9.9.9' })
    const card = await screen.findByTestId('update-card')
    expect(within(card).getByTestId('update-download-error').textContent)
      .toMatch(/couldn.t install the update: .*quit the app, open it from the applications menu, then install again/i)
    expect(within(card).queryByRole('button', { name: /^retry$/i })).toBeNull()
  })

  it('names the stop command when an install was refused because the gateway kept running', async () => {
    const { setState } = mountWithStates()
    setState({
      state: 'error',
      phase: 'install',
      code: 'gateway-still-running',
      stopCommand: 'kirocrew stop',
      message: "a gateway from this app's bundle still holds port 5476",
      version: '9.9.9',
    })
    const row = await screen.findByTestId('update-download-error')
    expect(row.textContent).toMatch(/couldn.t install the update/i)
    expect(row.textContent).toMatch(/still using the files this update replaces/i)
    expect(row.textContent).toMatch(/your chats and settings are kept/i)
    expect(row.textContent).toMatch(/the command below/i)
    // The raw main-process message is a log line, not copy.
    expect(row.textContent).not.toMatch(/still holds port/i)
    expect(screen.getByTestId('update-gateway-stop-command').textContent).toBe('kirocrew stop')
  })

  it('keeps the install generic for a gateway-still-running refusal that carries no command', async () => {
    const { setState } = mountWithStates()
    setState({ state: 'error', phase: 'install', code: 'gateway-still-running', version: '9.9.9' })
    const row = await screen.findByTestId('update-download-error')
    expect(row.textContent).toMatch(/something went wrong while installing/i)
    expect(screen.queryByTestId('update-gateway-stop-command')).toBeNull()
  })

  it('renders the fallback sentence from ONE template so clause order is translatable', async () => {
    const { setState } = mountWithStates({
      downloadUrl: 'https://download.crew.kiro.dev/desktop/nightly/latest/KiroCrew.dmg',
    })
    setState({ state: 'downloaded', version: '9.9.9' })
    const fallback = await screen.findByTestId('update-manual-fallback')
    // The placeholder must be consumed, not rendered.
    expect(fallback.textContent).not.toContain('{{link}}')
    expect(fallback.querySelector('a')).toBeTruthy()
    expect(fallback.textContent).toMatch(/kept/i)
  })
})
