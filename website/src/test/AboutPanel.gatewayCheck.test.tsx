//
// Contract under test — the gateway (non-Electron) "Check for updates" flow.
//
// The bug: the success line was rendered on `gwCheck.isSuccess && !showUpdate`,
// i.e. on any HTTP 200. For a wheel install the backend check never actually ran,
// so a check that did nothing told the user they were up to date while two
// releases behind. `checked` is now the verdict and a 200 is only transport.
//
// - check_status:'failed' + an error code -> failure line, NEVER the success line
// - an UNRECOGNISED error code     -> generic reason, still not the success line
// - check_status:'succeeded' + update_available:false -> the success line (the only
//   case that earns it)
// - succeeded + no update + commits_ahead>0 AND commits_behind>0 -> the DIVERGED
//   line (counts + rebase/merge instruction), never the success line and never
//   an Update button: `update_available:false` there is the no-auto-apply
//   safety property, not currency
// - available + !self_updatable    -> the installer command, and NO Update button
// - available + self_updatable     -> the Update button, unchanged
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, cleanup, act, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider, focusManager } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { store } from '../store'
import { sseStatus } from '../store/dashboardSlice'
import { MemoryRouter } from 'react-router-dom'
import { AboutPanel } from '../pages/settings/AboutPanel'
import { SETTINGS_REGISTRY } from '../components/commandPalette/settingsRegistry.gen'
import { i18nT } from '../i18n/t'
import { __resetErrorJournalForTests, consumeChatHandoff } from '../utils/errorReport'

type Answer = { status: number; body: unknown }

/** Route the component's requests; /api/update/check answers with `check`. */
function stubFetch(
  check: Record<string, unknown>,
  { config = () => Promise.resolve({ status: 200, body: { overnight_update: true } }), autoUpdateSave, autoUpdatePin }: {
    config?: () => Promise<Answer>
    autoUpdateSave?: (body: Record<string, unknown>) => Answer
    /** GET /api/update/auto; unpinned when absent. */
    autoUpdatePin?: () => Answer
  } = {},
) {
  const json = ({ status, body }: Answer) => ({
    ok: status < 400,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body),
    headers: new Headers({ 'content-type': 'application/json' }),
  })
  const spy = vi.fn(async (input: unknown, init?: RequestInit) => {
    const url = String(input)
    if (url.includes('/api/update/check')) return json({ status: 200, body: check })
    if (url.includes('/api/config/kirocrew')) return json(await config())
    if (url.includes('/api/update/auto') && (init?.method ?? 'GET').toUpperCase() === 'GET') {
      return json(autoUpdatePin ? autoUpdatePin() : { status: 200, body: { overlay_override: false } })
    }
    if (url.includes('/api/update/auto')) {
      const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>
      return json(autoUpdateSave ? autoUpdateSave(body) : { status: 200, body: { ok: true, overnight_update: body.enabled } })
    }
    if (url.includes('/api/changelog')) return json({ status: 200, body: { content: '' } })
    return json({ status: 200, body: {} })
  })
  vi.stubGlobal('fetch', spy)
  return spy
}

function mountWeb({ staleTime }: { staleTime?: number } = {}) {
  // No window.updateAPI => isDesktop false => the gateway branch renders.
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, ...(staleTime === undefined ? {} : { staleTime }) } } })
  return { qc, ...render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <AboutPanel />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  ) }
}

async function pressCheck() {
  const btn = await screen.findByRole('button', { name: /check for updates/i })
  fireEvent.click(btn)
}

/** A minimal-but-valid status payload; `sseStatus` dereferences it, so never null. */
const BLANK_STATUS = {
  uptime: '1m', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0,
} as const

describe('AboutPanel gateway update check', () => {
  beforeEach(() => {
    delete (window as unknown as { updateAPI?: unknown }).updateAPI
  })
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
    // Reset the status the background-path tests push, so it cannot leak forward.
    store.dispatch(sseStatus({ ...BLANK_STATUS } as never))
  })

  it('the version chip shows the folded running version, raw fallback for an older gateway', async () => {
    // A promoted stable build's bytes keep the RC stamp; the gateway folds it
    // into `version_display` and the chip must render THAT, never the raw
    // `version` (which stays raw for the SPA's reload-on-upgrade comparison).
    stubFetch({ check_status: 'succeeded', update_available: false, error_code: null })
    store.dispatch(sseStatus({
      ...BLANK_STATUS, version: '0.4.0rc14', version_display: '0.4.0',
    } as never))
    mountWeb()
    expect(await screen.findByText('v0.4.0')).toBeTruthy()
    expect(screen.queryByText('v0.4.0rc14')).toBeNull()
    cleanup()

    // An older gateway sends no `version_display`: the chip falls back to the
    // raw version rather than rendering an empty chip.
    store.dispatch(sseStatus({ ...BLANK_STATUS, version: '0.4.0rc14' } as never))
    mountWeb()
    expect(await screen.findByText('v0.4.0rc14')).toBeTruthy()
  })

  it('the Check button POSTs, so the gateway runs the manual check', async () => {
    // GET is the isolated check every other caller shares; only the click's POST
    // may sign in with the owner's own git config (their credential helper).
    const spy = stubFetch({ check_status: 'succeeded', update_available: false, error_code: null })
    mountWeb()
    await pressCheck()
    await waitFor(() => {
      const posts = spy.mock.calls.filter(([input, init]) =>
        String(input).includes('/api/update/check') && init?.method === 'POST')
      expect(posts.length).toBe(1)
    })
  })

  it('a check that could not run reports the failure, not "up to date"', async () => {
    stubFetch({ check_status: 'failed', update_available: null, error_code: 'feed_unreachable', managed_by: 'kirocrew' })
    mountWeb()
    await pressCheck()

    const failed = await screen.findByTestId('check-failed')
    expect(failed.textContent).toContain("Couldn't check for updates")
    expect(failed.textContent).toContain('release feed')
    expect(screen.queryByTestId('up-to-date')).toBeNull()
  })

  it('says so when taking the armed update back fails', async () => {
    __resetErrorJournalForTests()
    const spy = stubFetch({ check_status: 'succeeded', update_available: false, error_code: null })
    const base = spy.getMockImplementation()!
    spy.mockImplementation(async (input: unknown, init?: RequestInit) => {
      if (new URL(String(input), 'http://x').pathname === '/api/update' && init?.method === 'POST') {
        return {
          ok: false, status: 500,
          json: async () => ({ error: 'disk full', code: 'disarm_failed' }),
          text: async () => JSON.stringify({ error: 'disk full', code: 'disarm_failed' }),
          headers: new Headers({ 'content-type': 'application/json' }),
        } as Response
      }
      return base(input, init)
    })
    store.dispatch(sseStatus({ ...BLANK_STATUS, update_armed_version: '9.9.9' } as never))
    mountWeb()

    fireEvent.click(await screen.findByTestId('about-update-cancel-armed'))

    const note = await screen.findByTestId('about-update-cancel-armed-error')
    expect(note.textContent).toContain(i18nT('components.updateFoundModal.cancel_update_failed'))
    // The notice is worded from the catalog, so it carries the failed request's
    // report itself: the transport filed it under the gateway's message.
    fireEvent.click(within(note).getByRole('button', { name: 'Ask the agent' }))
    const prompt = consumeChatHandoff() ?? ''
    expect(prompt).toContain('HTTP 500')
    expect(prompt).toContain('disarm_failed')
    expect(prompt).toContain('disk full')
  })

  it('hands the agent the report of a check request that failed', async () => {
    __resetErrorJournalForTests()
    const spy = stubFetch({ check_status: 'succeeded', update_available: false, error_code: null })
    const base = spy.getMockImplementation()!
    spy.mockImplementation(async (input: unknown, init?: RequestInit) => {
      if (String(input).includes('/api/update/check')) {
        const body = { error: 'feed timed out', code: 'check_crashed' }
        return {
          ok: false, status: 500,
          json: async () => body,
          text: async () => JSON.stringify(body),
          headers: new Headers({ 'content-type': 'application/json' }),
        } as Response
      }
      return base(input, init)
    })
    mountWeb()
    await pressCheck()

    const failed = await screen.findByTestId('check-failed')
    expect(failed.textContent).toContain("Couldn't check for updates")
    fireEvent.click(within(failed).getByRole('button', { name: 'Ask the agent' }))
    const prompt = consumeChatHandoff() ?? ''
    expect(prompt).toContain('HTTP 500')
    expect(prompt).toContain('check_crashed')
  })

  it('hands over no older check report once a channel switch has answered', async () => {
    // The switch's re-check is now the answer on screen; the earlier failed
    // request's report must not stand in for it.
    __resetErrorJournalForTests()
    const spy = stubFetch({ check_status: 'succeeded', update_available: false, error_code: null })
    const base = spy.getMockImplementation()!
    const reply = (status: number, body: unknown) => ({
      ok: status < 400, status,
      json: async () => body,
      text: async () => JSON.stringify(body),
      headers: new Headers({ 'content-type': 'application/json' }),
    } as Response)
    spy.mockImplementation(async (input: unknown, init?: RequestInit) => {
      const url = String(input)
      if (url.includes('/api/update/check')) return reply(500, { error: 'feed timed out', code: 'check_crashed' })
      if (url.includes('/api/update/channel')) {
        return reply(200, {
          ok: true, channel: 'insider', check_status: 'failed', update_available: null,
          error_code: 'feed_unreachable', last_checked_at: 200,
        })
      }
      return base(input, init)
    })
    store.dispatch(sseStatus({ ...BLANK_STATUS, update_channel: 'stable' } as never))
    mountWeb()
    await pressCheck()
    await screen.findByTestId('check-failed')

    fireEvent.click(within(await screen.findByTestId('gateway-channel-switcher')).getByTitle('Insider'))
    await waitFor(() => expect(screen.getByTestId('check-failed').textContent).toContain('release feed'))
    fireEvent.click(within(screen.getByTestId('check-failed')).getByRole('button', { name: 'Ask the agent' }))
    const prompt = consumeChatHandoff() ?? ''
    expect(prompt).not.toContain('check_crashed')
  })

  it('an unrecognised error code falls back to the generic reason', async () => {
    // A newer gateway paired with this bundle must still say the check failed.
    stubFetch({ check_status: 'failed', update_available: null, error_code: 'some_future_code' })
    mountWeb()
    await pressCheck()

    const failed = await screen.findByTestId('check-failed')
    expect(failed.textContent).toContain("The check didn't complete")
    expect(screen.queryByTestId('up-to-date')).toBeNull()
  })

  it('reports up to date only when a comparison actually completed', async () => {
    stubFetch({ check_status: 'succeeded', update_available: false, error_code: null, managed_by: 'kirocrew' })
    mountWeb()
    await pressCheck()

    const ok = await screen.findByTestId('up-to-date')
    expect(ok.textContent).toContain('latest version')
    expect(screen.queryByTestId('check-failed')).toBeNull()
  })

  it('a diverged checkout renders the counts and a rebase/merge instruction, not "up to date"', async () => {
    // update_available:false is the no-auto-apply property doing its job (the
    // apply path is a hard reset), so this state must read as diverged, never
    // as current — and it must not grow an Update button either.
    stubFetch({
      check_status: 'succeeded',
      update_available: false,
      error_code: null,
      managed_by: 'git',
      can_apply: true,
      commits_ahead: 3,
      commits_behind: 219,
    })
    mountWeb()
    await pressCheck()

    const diverged = await screen.findByTestId('diverged')
    expect(diverged.textContent).toContain('diverged')
    expect(diverged.textContent).toContain('3')
    expect(diverged.textContent).toContain('219')
    expect(diverged.textContent?.toLowerCase()).toContain('rebase')
    expect(screen.queryByTestId('up-to-date')).toBeNull()
    expect(screen.queryByRole('button', { name: /^Update(?! the gateway)/ })).toBeNull()
    // The hero badge must not contradict the warning on the same screen: the
    // green "Up to date" pill yields to a warn "Diverged" pill.
    expect(screen.getByTestId('hero-diverged')).toBeTruthy()
    expect(screen.queryByTestId('hero-up-to-date')).toBeNull()
  })

  it('a checkout merely ahead (or behind) is not diverged: the success line stays', async () => {
    // Only the BOTH-non-zero pair means diverged. Ahead-only is the user's own
    // unpushed work and must keep reading as up to date, exactly as before the
    // counts existed on the wire.
    stubFetch({
      check_status: 'succeeded',
      update_available: false,
      error_code: null,
      managed_by: 'git',
      commits_ahead: 2,
      commits_behind: 0,
    })
    mountWeb()
    await pressCheck()

    const ok = await screen.findByTestId('up-to-date')
    expect(ok.textContent).toContain('latest version')
    expect(screen.queryByTestId('diverged')).toBeNull()
    // Ahead-only must not flip the hero badge either.
    expect(screen.queryByTestId('hero-diverged')).toBeNull()
    expect(screen.getByTestId('hero-up-to-date')).toBeTruthy()
  })

  it('a fresh diverged verdict outranks a stale redux update_available flag', async () => {
    // The redux flag refreshes on the slower WS status push, so a push carrying
    // `true` from a background check that ran before the checkout gained local
    // commits can land around a fresh manual check that says diverged. Letting
    // the flag win would render an Update button whose backend path is a bare
    // `git pull` — a silent merge into the user's branch — for up to one push
    // interval. The fresh check's diverged verdict must win: warning line, no
    // Update button, no update card.
    stubFetch({
      check_status: 'succeeded',
      update_available: false,
      error_code: null,
      managed_by: 'git',
      can_apply: true,
      commits_ahead: 3,
      commits_behind: 219,
    })
    mountWeb()
    await pressCheck()
    await screen.findByTestId('diverged')

    // The stale status push lands AFTER the fresh check's verdict.
    act(() => {
      store.dispatch(sseStatus({ ...BLANK_STATUS, update_available: true, update_can_apply: true } as never))
    })

    expect(await screen.findByTestId('diverged')).toBeTruthy()
    expect(screen.queryByTestId('up-to-date')).toBeNull()
    expect(screen.queryByRole('button', { name: /^Update(?! the gateway)/ })).toBeNull()
    // The hero badge must show diverged too, not the stale "Update available".
    expect(screen.getByTestId('hero-diverged')).toBeTruthy()
  })

  it('the status push alone flips the hero badge to diverged on first visit', async () => {
    // Before any manual check the local counts are 0, so the badge reads the
    // background check's counts from the status push. Without them a fresh
    // visit to a diverged install painted the green "Up to date" pill — the
    // exact symptom the fix exists to kill, surviving one element over.
    stubFetch({})
    mountWeb()
    act(() => {
      store.dispatch(sseStatus({
        ...BLANK_STATUS,
        update_available: false,
        update_check_status: 'succeeded',
        update_commits_ahead: 3,
        update_commits_behind: 219,
      } as never))
    })

    expect(await screen.findByTestId('hero-diverged')).toBeTruthy()
    expect(screen.queryByTestId('hero-up-to-date')).toBeNull()
  })

  it('the confirm modal never offers apply while its pre-apply check is pending', async () => {
    // The check's answer may be "diverged"; an enabled apply during the wait
    // is a race the user can win against their own safety check.
    const never = new Promise<never>(() => {})
    const json = (body: unknown) => ({
      ok: true, status: 200, json: async () => body,
      text: async () => JSON.stringify(body),
      headers: new Headers({ 'content-type': 'application/json' }),
    })
    vi.stubGlobal('fetch', vi.fn(async (input: unknown) => {
      const url = String(input)
      if (url.includes('/api/update/check')) return never
      if (url.includes('/api/changelog')) return json({ content: '' })
      return json({})
    }))
    store.dispatch(sseStatus({ ...BLANK_STATUS, update_available: true, update_can_apply: true } as never))
    mountWeb()

    const trigger = await screen.findByRole('button', { name: /^Update(?! the gateway)/ })
    fireEvent.click(trigger)

    const dialog = await screen.findByRole('dialog')
    // Scoped to the dialog: the page's own trigger button behind the backdrop
    // legitimately still exists in the DOM.
    expect(within(dialog).queryByRole('button', { name: /^Update when I restart$/i })).toBeNull()
  })

  it('the confirm modal opened from a stale flag disarms once the check says diverged', async () => {
    // The other half of the same race: the stale flag renders the "Update to
    // vX" trigger, the user clicks it, and the modal's own pre-apply check
    // comes back diverged. The modal must explain and offer only Close — its
    // apply button POSTs /api/update, whose git path is a bare `git pull`.
    store.dispatch(sseStatus({ ...BLANK_STATUS, update_available: true, update_can_apply: true } as never))
    stubFetch({
      check_status: 'succeeded',
      update_available: false,
      error_code: null,
      managed_by: 'git',
      can_apply: true,
      commits_ahead: 3,
      commits_behind: 219,
    })
    mountWeb()

    const trigger = await screen.findByRole('button', { name: /^Update(?! the gateway)/ })
    fireEvent.click(trigger)

    const note = await screen.findByTestId('diverged-modal')
    expect(note.textContent?.toLowerCase()).toContain('rebase')
    expect(screen.queryByRole('button', { name: /^Update when I restart$/i })).toBeNull()
    const dialog = screen.getByRole('dialog')
    expect(dialog).toBeTruthy()
    fireEvent.click(screen.getByTestId('diverged-modal-close'))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })

  it('offers the installer command instead of a broken Update button on a wheel install', async () => {
    const command = "curl -fsSL --proto '=https' https://download.crew.kiro.dev/cli.sh | sh -s -- --channel insider"
    stubFetch({
      check_status: 'succeeded',
      update_available: true,
      error_code: null,
      managed_by: 'kirocrew',
      can_apply: false,
      channel: 'insider',
      latest_version: '0.1.3rc2',
      remediation: { kind: 'command', message: '', command },
    })
    mountWeb()
    await pressCheck()

    const block = await screen.findByTestId('manual-update-command')
    // Verbatim, including the --channel the installer would otherwise default away
    // from. Rendered as text: nothing here is a link or interpolated markup.
    expect(block.textContent).toBe(command)
    expect(screen.getByTestId('manual-update-instructions').textContent).toContain('insider')
    // The Update button would 409 on this layout, so it must not be offered.
    expect(screen.queryByRole('button', { name: /^Update(?! the gateway)/ })).toBeNull()
    expect(screen.getByRole('button', { name: /copy command/i })).toBeTruthy()
  })

  it('uses fresh check arm capability before the status frame catches up', async () => {
    const command = "curl -fsSL https://download.crew.kiro.dev/cli.sh | sh"
    store.dispatch(sseStatus({
      ...BLANK_STATUS,
      update_can_arm: false,
      update_managed_by: 'kirocrew',
    } as never))
    stubFetch({
      check_status: 'succeeded',
      update_available: true,
      error_code: null,
      managed_by: 'kirocrew',
      can_apply: false,
      can_arm: true,
      channel: 'stable',
      latest_version: '0.7.0',
      remediation: { kind: 'command', message: '', command },
    })
    mountWeb()
    await pressCheck()

    expect(await screen.findByTestId('in-app-update')).toBeTruthy()
    expect(screen.getByRole('button', { name: /update to v0\.7\.0/i })).toBeTruthy()
    expect(screen.queryByTestId('manual-update-instructions')).toBeNull()
  })

  it('uses fresh ineligible check capability over stale armable status', async () => {
    const command = "curl -fsSL https://download.crew.kiro.dev/cli.sh | sh"
    store.dispatch(sseStatus({
      ...BLANK_STATUS,
      update_can_arm: true,
      update_managed_by: 'kirocrew',
    } as never))
    stubFetch({
      check_status: 'succeeded',
      update_available: true,
      error_code: null,
      managed_by: 'kirocrew',
      can_apply: false,
      can_arm: false,
      channel: 'stable',
      latest_version: '0.7.0',
      remediation: { kind: 'command', message: '', command },
    })
    mountWeb()
    await pressCheck()

    expect(await screen.findByTestId('manual-update-instructions')).toBeTruthy()
    expect(screen.queryByTestId('in-app-update')).toBeNull()
  })

  it('the available-version line shows the folded display value, keeping the raw stamp off screen', async () => {
    // A promoted stable candidate keeps its rc stamp in latest_version (that is
    // what arm/apply key on); the check response carries the folded sibling
    // latest_version_display for the human-facing line. The manual-check
    // handler must adopt it -- this is the path the About panel's "Kiro Crew X
    // is available." line renders from.
    stubFetch({
      check_status: 'succeeded',
      update_available: true,
      error_code: null,
      managed_by: 'kirocrew',
      can_apply: false,
      channel: 'stable',
      latest_version: '0.4.0rc14',
      latest_version_display: '0.4.0',
      remediation: { kind: 'command', message: '', command: 'kirocrew update' },
    })
    mountWeb()
    await pressCheck()

    await waitFor(() => {
      const body = document.body.textContent || ''
      expect(body).toContain('Kiro Crew 0.4.0 is available.')
      expect(body).not.toContain('0.4.0rc14')
    })
  })

  it('falls back to the raw version when an older gateway omits the display sibling', async () => {
    stubFetch({
      check_status: 'succeeded',
      update_available: true,
      error_code: null,
      managed_by: 'kirocrew',
      can_apply: false,
      channel: 'stable',
      latest_version: '0.4.0rc14',
      remediation: { kind: 'command', message: '', command: 'kirocrew update' },
    })
    mountWeb()
    await pressCheck()

    await waitFor(() => {
      expect(document.body.textContent || '').toContain('Kiro Crew 0.4.0rc14 is available.')
    })
  })

  it('a command-managed gateway shows the policy note, never installer copy', async () => {
    // A check-only policy pin: an update is available but there is no in-app
    // apply. The self-managed installer instructions would tell the user to
    // run the exact mechanism the policy excluded (UX review finding).
    store.dispatch(sseStatus({ ...BLANK_STATUS, update_managed_by: 'command' } as never))
    stubFetch({
      check_status: 'succeeded',
      update_available: true,
      managed_by: 'command',
      can_apply: false,
      channel: '',
      latest_version: '2.0.0',
    })
    mountWeb()
    await pressCheck()
    await waitFor(() => expect(screen.getByTestId('policy-managed-update-note')).toBeTruthy())
    expect(screen.queryByTestId('manual-update-instructions')).toBeNull()
    expect(screen.queryByText(/re-running the installer/i)).toBeNull()
    expect(screen.queryByRole('button', { name: /^Update(?! the gateway)/ })).toBeNull()
  })

  it('copying the command flips the button label', async () => {
    const command = "curl -fsSL --proto '=https' https://download.crew.kiro.dev/cli.sh | sh -s -- --channel stable"
    const writeText = vi.fn().mockResolvedValue(undefined)
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } })
    stubFetch({
      check_status: 'succeeded',
      update_available: true,
      managed_by: 'kirocrew',
      can_apply: false,
      channel: 'stable',
      remediation: { kind: 'command', message: '', command },
    })
    mountWeb()
    await pressCheck()

    fireEvent.click(await screen.findByRole('button', { name: /copy command/i }))
    expect(writeText).toHaveBeenCalledWith(command)
    await waitFor(() => expect(screen.getByRole('button', { name: /copied/i })).toBeTruthy())
  })

  it.each([
    ['managed_by_app', 'through the app', 'electron'],
    ['managed_by_image', 'newer image', 'electron'],
    // A security policy's update commands on Windows, which runs none of them.
    ['commands_unsupported', 'do not run on Windows', 'command'],
  ])('%s renders a neutral note, not a failure and not "up to date"', async (code, phrase, managedBy) => {
    // The desktop bundles embed this backend, so they reach the gateway check and
    // defer to the Electron updater. Nothing failed, so "Couldn't check for
    // updates" would be a lie — but "up to date" would be worse.
    stubFetch({
      check_status: 'deferred',
      update_available: null,
      error_code: null,
      unavailable_reason: code,
      managed_by: managedBy,
    })
    mountWeb()
    await pressCheck()

    const note = await screen.findByTestId('check-not-applicable')
    expect(note.textContent).toContain(phrase)
    expect(screen.queryByTestId('up-to-date')).toBeNull()
    expect(screen.queryByTestId('check-failed')).toBeNull()
  })

  it('a container names the newer pullable image and links its notes, with no Update button', async () => {
    stubFetch({
      check_status: 'deferred',
      update_available: null,
      error_code: null,
      unavailable_reason: 'managed_by_image',
      managed_by: 'container',
      can_apply: false,
      image_available_version: '0.12.2',
      image_release_notes_url: 'https://github.com/kirodotdev/KiroCrew/releases/tag/v0.12.2',
    })
    mountWeb()
    await pressCheck()

    const note = await screen.findByTestId('container-image-available')
    expect(note.textContent).toContain('0.12.2')
    const link = within(note).getByRole('link', { name: /release notes/i })
    expect(link.getAttribute('href')).toBe('https://github.com/kirodotdev/KiroCrew/releases/tag/v0.12.2')
    // The action stays "pull a newer image"; nothing offers to apply.
    expect((await screen.findByTestId('check-not-applicable')).textContent).toContain('newer image')
    expect(screen.queryByRole('button', { name: /^Update(?! the gateway)/ })).toBeNull()
  })

  it('a container below its minimum version shows the image and its pull command with no check', async () => {
    stubFetch({ check_status: 'deferred', update_available: null, error_code: null, unavailable_reason: 'managed_by_image' })
    store.dispatch(sseStatus({
      ...BLANK_STATUS, update_required: true, update_image_version: '0.12.2',
      update_image_command: 'docker pull example/kirocrew:0.12.2', update_min_version: '0.12.0',
    } as never))
    mountWeb()
    const note = await screen.findByTestId('container-image-required')
    expect(note.textContent).toContain('0.12.2')
    expect(note.textContent).toContain('docker pull example/kirocrew:0.12.2')
  })

  it('a container with no confirmed image keeps only today\'s line, and an off-site notes link is dropped', async () => {
    stubFetch({
      check_status: 'deferred',
      update_available: null,
      unavailable_reason: 'managed_by_image',
      managed_by: 'container',
      image_release_notes_url: 'https://evil.example/notes',
    })
    mountWeb()
    await pressCheck()

    await screen.findByTestId('check-not-applicable')
    expect(screen.queryByTestId('container-image-available')).toBeNull()
    expect(screen.queryByRole('link', { name: /release notes/i })).toBeNull()
  })

  it('a git checkout still gets the Update button', async () => {
    stubFetch({
      check_status: 'succeeded',
      update_available: true,
      error_code: null,
      managed_by: 'git',
      can_apply: true,
      latest_version: '0.1.3',
      changes: '### 0.1.3\n- thing',
    })
    mountWeb()
    await pressCheck()

    await waitFor(() => expect(screen.getByRole('button', { name: /^Update(?! the gateway)/ })).toBeTruthy())
    expect(screen.queryByTestId('manual-update-instructions')).toBeNull()
  })

  it('names the target version from latest_version', async () => {
    // The panel used to read `d.version`, which the gateway never emits — so the
    // "(vX)" suffix silently never appeared for a gateway install.
    stubFetch({
      check_status: 'succeeded',
      update_available: true,
      managed_by: 'git',
      can_apply: true,
      latest_version: '0.1.3rc2',
    })
    mountWeb()
    await pressCheck()

    await waitFor(() =>
      expect(screen.getByRole('button', { name: /Update to v0\.1\.3rc2/ })).toBeTruthy(),
    )
  })

  it('names no version when a behind-only checkout reports the running one', async () => {
    // Behind its upstream at the same version string: "Update to v0.13.0"
    // would name the build already running.
    stubFetch({
      check_status: 'succeeded',
      update_available: true,
      version_newer: false,
      commits_behind: 3,
      managed_by: 'git',
      can_apply: true,
      latest_version: '0.13.0',
      latest_version_display: '0.13.0',
    })
    store.dispatch(sseStatus({ ...BLANK_STATUS, version: '0.13.0' } as never))
    mountWeb()
    await pressCheck()

    await waitFor(() =>
      expect(screen.getByRole('button', { name: i18nT('pages.settings.aboutPanel.update_when_i_restart') })).toBeTruthy(),
    )
    expect(screen.queryByRole('button', { name: /Update to v0\.13\.0/ })).toBeNull()
    expect(screen.queryByText(/\(v0\.13\.0\)/)).toBeNull()

    // The confirm dialog it opens names no version either.
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.settings.aboutPanel.update_when_i_restart') }))
    const confirm = await screen.findByRole('dialog', { name: i18nT('pages.settings.aboutPanel.update') })
    expect(within(confirm).queryByText(/v0\.13\.0/)).toBeNull()
  })

  // ---- the BACKGROUND-check path (no manual check run) ----------------------
  //
  // The 12-hourly gateway check lights the Settings nav dot. Following that badge
  // used to land on the primary "Update to vX" button even on a wheel install,
  // because the command only arrived from a manual check — a confirm dialog
  // ending in a raw 409, on every visit until the user happened to press Check.

  const pushStatus = (extra: Record<string, unknown>) =>
    store.dispatch(sseStatus({ ...BLANK_STATUS, ...extra } as never))

  it('a background-discovered wheel update offers the command, never the Update button', async () => {
    const command = "curl -fsSL --proto '=https' https://download.crew.kiro.dev/cli.sh | sh -s -- --channel insider"
    stubFetch({})
    pushStatus({
      update_available: true,
      update_can_apply: false,
      update_check_status: 'succeeded',
      update_command: command,
    })
    mountWeb()

    const block = await screen.findByTestId('manual-update-command')
    expect(block.textContent).toBe(command)
    expect(screen.queryByRole('button', { name: /^Update(?! the gateway)/ })).toBeNull()
  })

  it('suppresses the Update button even when no command is known', async () => {
    // Fail safe: a false `can_apply` alone must disarm the button, with or
    // without a command to offer in its place.
    stubFetch({})
    pushStatus({ update_available: true, update_can_apply: false, update_check_status: 'succeeded' })
    mountWeb()

    await screen.findByTestId('manual-update-instructions')
    expect(screen.queryByRole('button', { name: /^Update(?! the gateway)/ })).toBeNull()
    expect(screen.queryByTestId('manual-update-command')).toBeNull()
  })

  it('the hero pill stays neutral until a check has a verdict', async () => {
    stubFetch({})
    mountWeb()
    // Nothing checked yet: a green "Up to date" here would sit beside the very
    // "Couldn't check for updates" line this PR adds.
    expect(await screen.findByTestId('hero-not-checked')).toBeTruthy()
    expect(screen.queryByTestId('hero-up-to-date')).toBeNull()
    // No check time is known, so no "Last checked" line either.
    expect(screen.getByTestId('about-check-for-updates')).toBeTruthy()
    expect(screen.queryByTestId('about-last-checked')).toBeNull()
  })

  it('a background check that ran without a verdict is not "Not checked yet"', async () => {
    // The backend stamps `update_last_checked_at` on failure too, so the line
    // beside Check for updates reads "Last checked ..." and the hero must not
    // deny the check ran.
    stubFetch({})
    pushStatus({ update_check_status: 'failed', update_last_checked_at: 1_700_000_000 })
    mountWeb()
    const lastChecked = await screen.findByTestId('about-last-checked')
    expect(lastChecked.textContent).toMatch(/^Last checked /)
    expect(lastChecked.textContent).not.toMatch(/next automatic check/)
    // The failure itself is shown once, in the card's notice.
    expect(screen.getByTestId('check-failed')).toBeTruthy()
    expect(screen.queryByTestId('hero-not-checked')).toBeNull()
    expect(screen.queryByTestId('hero-up-to-date')).toBeNull()
  })

  it('the hero pill goes green once a check reports current', async () => {
    stubFetch({ check_status: 'succeeded', update_available: false, error_code: null })
    mountWeb()
    await pressCheck()
    await waitFor(() => expect(screen.getByTestId('hero-up-to-date')).toBeTruthy())
    expect(screen.queryByTestId('hero-not-checked')).toBeNull()
  })

  it('a failed check does NOT turn the hero pill green', async () => {
    stubFetch({ check_status: 'failed', update_available: null, error_code: 'feed_unreachable' })
    mountWeb()
    await pressCheck()
    await screen.findByTestId('check-failed')
    expect(screen.queryByTestId('hero-up-to-date')).toBeNull()
    expect(screen.getByTestId('hero-not-checked')).toBeTruthy()
  })

  // The panel has two answers to "did the update check work": the background
  // check on the status frame and this tab's own check. The newest one, by the
  // backend's check stamp, drives the hero and the card together (#34868).
  it('a failed background check gets the failure notice with its hand-off', async () => {
    stubFetch({})
    pushStatus({ update_check_status: 'failed', update_last_checked_at: 100 })
    mountWeb()
    const failed = await screen.findByTestId('check-failed')
    expect(within(failed).getByRole('button', { name: /ask the agent/i })).toBeTruthy()
    expect(screen.queryByTestId('hero-up-to-date')).toBeNull()
  })

  it('a newer background failure supersedes an older manual success', async () => {
    stubFetch({ check_status: 'succeeded', update_available: false, error_code: null, last_checked_at: 100 })
    pushStatus({ update_check_status: 'succeeded', update_last_checked_at: 100 })
    mountWeb()
    await pressCheck()
    await screen.findByTestId('up-to-date')
    act(() => { pushStatus({ update_check_status: 'failed', update_last_checked_at: 200 }) })
    expect(await screen.findByTestId('check-failed')).toBeTruthy()
    expect(screen.queryByTestId('hero-up-to-date')).toBeNull()
    expect(screen.queryByTestId('up-to-date')).toBeNull()
  })

  it('a newer background success supersedes an older manual failure', async () => {
    stubFetch({ check_status: 'failed', update_available: null, error_code: 'feed_unreachable', last_checked_at: 100 })
    pushStatus({ update_check_status: 'failed', update_last_checked_at: 100 })
    mountWeb()
    await pressCheck()
    expect((await screen.findByTestId('check-failed')).textContent).toContain('release feed')
    act(() => { pushStatus({ update_check_status: 'succeeded', update_available: false, update_last_checked_at: 200 }) })
    await waitFor(() => expect(screen.getByTestId('hero-up-to-date')).toBeTruthy())
    expect(screen.queryByTestId('check-failed')).toBeNull()
  })

  it('a newer background "no update" withdraws an update an older manual check found', async () => {
    stubFetch({ check_status: 'succeeded', update_available: true, latest_version: '9.9.9', error_code: null, last_checked_at: 100 })
    pushStatus({ update_check_status: 'succeeded', update_last_checked_at: 100 })
    mountWeb()
    await pressCheck()
    await screen.findByText('Update available')
    act(() => { pushStatus({ update_check_status: 'succeeded', update_available: false, update_last_checked_at: 200 }) })
    await waitFor(() => expect(screen.getByTestId('hero-up-to-date')).toBeTruthy())
    expect(screen.queryByText('Update available')).toBeNull()
    expect(screen.queryByRole('button', { name: /^Update(?! the gateway)/ })).toBeNull()
  })

  it('a request that fails outright after a found update shows the failure, not the update', async () => {
    stubFetch({ check_status: 'succeeded', update_available: true, latest_version: '9.9.9', error_code: null, last_checked_at: 100 })
    pushStatus({ update_check_status: 'succeeded', update_last_checked_at: 100 })
    mountWeb()
    await pressCheck()
    await screen.findByText('Update available')
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch') }))
    // With an update on offer, the Update button is what re-runs the check.
    fireEvent.click(screen.getByRole('button', { name: /^Update to v9\.9\.9/ }))
    expect(await screen.findByTestId('check-failed')).toBeTruthy()
    expect(screen.queryByText('Update available')).toBeNull()
  })

  it('a late status push of the earlier success does not hide a newer outright failure', async () => {
    // Check succeeds at 200 while the status frame still says 100, then the
    // next request fails outright; the push carrying the 200 success arrives
    // after that failure and must not outrank it.
    stubFetch({ check_status: 'succeeded', update_available: false, error_code: null, last_checked_at: 200 })
    pushStatus({ update_check_status: 'succeeded', update_last_checked_at: 100 })
    mountWeb()
    await pressCheck()
    await screen.findByTestId('up-to-date')
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch') }))
    await pressCheck()
    await screen.findByTestId('check-failed')
    act(() => { pushStatus({ update_check_status: 'succeeded', update_available: false, update_last_checked_at: 200 }) })
    expect(screen.getByTestId('check-failed')).toBeTruthy()
    expect(screen.queryByTestId('hero-up-to-date')).toBeNull()
  })

  it('a check request that fails outright replaces an earlier success', async () => {
    stubFetch({ check_status: 'succeeded', update_available: false, error_code: null, last_checked_at: 100 })
    pushStatus({ update_check_status: 'succeeded', update_last_checked_at: 100 })
    mountWeb()
    await pressCheck()
    await screen.findByTestId('up-to-date')
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch') }))
    await pressCheck()
    expect(await screen.findByTestId('check-failed')).toBeTruthy()
    expect(screen.queryByTestId('hero-up-to-date')).toBeNull()
  })

  // The gateway's `overnight_update` row is one SettingsToggle in every state. The
  // gateway's `update_auto_effect` decides whether it can be flipped and the
  // note under it (`gatewayAutoUpdateCopy`, unit-tested on its own).
  const LABEL = i18nT('pages.settings.aboutPanel.overnight_update')
  const NOTIFY_ONLY = i18nT('pages.settings.aboutPanel.auto_update_notify_only_on_this_install')
  const autoUpdateRow = () => document.querySelector<HTMLElement>('[data-setting-key="overnight_update"]')
  const note = () => screen.queryByTestId('auto-update-note')
  // A lock stays on the page: the held line is body text under the row, not
  // screen-reader-only copy and not inside the info tip.
  const heldLine = () => screen.queryByTestId('auto-update-held-line')
  const onPage = (el: HTMLElement | null) => {
    expect(el).not.toBeNull()
    expect(el!.closest('.sr-only')).toBeNull()
    expect(el!.closest('[data-settings-hint]')).toBeNull()
    expect(heldLine()).toContainElement(el)
  }
  // The Toggle is a role="switch" div, so its held state is `aria-disabled`.
  const live = () => expect(screen.getByRole('switch', { name: LABEL })).not.toHaveAttribute('aria-disabled')
  const held = () => expect(screen.getByRole('switch', { name: LABEL })).toHaveAttribute('aria-disabled', 'true')

  it('offers a live switch where the gateway installs, with no note', async () => {
    stubFetch({})
    pushStatus({ update_auto_effect: 'install' })
    mountWeb()

    await waitFor(live)
    expect(screen.getByRole('switch', { name: LABEL })).toHaveAttribute('aria-checked', 'true')
    expect(note()).toBeNull()
    expect(heldLine()).toBeNull()
  })

  it('keeps the same row, held off with its reason, when the effect turns to notify', async () => {
    // A verdict can land while the row is on screen; the row changes state in
    // place rather than being swapped for another element.
    stubFetch({})
    pushStatus({ update_auto_effect: 'install' })
    mountWeb()
    await waitFor(live)
    const row = autoUpdateRow()

    act(() => { pushStatus({ update_auto_effect: 'notify' }) })
    await waitFor(held)
    expect(note()).toHaveTextContent(NOTIFY_ONLY)
    onPage(note())
    expect(autoUpdateRow()).toBe(row)
  })

  it('reads off, not on, where the gateway cannot install (GH #34684)', async () => {
    // The saved value is still `true` (the schema default), but a notify-only
    // install never installs on its own: a held switch drawn on says it does.
    stubFetch({})
    pushStatus({ update_auto_effect: 'notify', update_can_apply: false })
    mountWeb()

    await waitFor(held)
    expect(screen.getByRole('switch', { name: LABEL })).toHaveAttribute('aria-checked', 'false')
    expect(note()).toHaveTextContent(NOTIFY_ONLY)
  })

  it.each([
    ['mandatory', 'pages.settings.aboutPanel.gateway_auto_update_mandatory_note'],
    // A gateway without the field has not said what the switch does.
    [undefined, 'pages.settings.aboutPanel.gateway_auto_update_unknown_hint'],
  ])('notes the %s effect beside a live switch', async (effect, key) => {
    stubFetch({})
    pushStatus({ update_auto_effect: effect })
    mountWeb()

    await waitFor(live)
    expect(note()).toHaveTextContent(i18nT(key))
  })

  it('says Update still installs where the policy turns unattended installs off', async () => {
    // A managed venv's Update is the arm and approve flow, so its
    // `update_can_apply` is false; `update_auto_manual_only` is what says a
    // person's Update still installs here.
    stubFetch({})
    pushStatus({
      update_auto_effect: 'notify',
      update_auto_manual_only: true,
      update_can_apply: false,
      update_can_arm: true,
    })
    mountWeb()

    await waitFor(held)
    expect(screen.getByRole('switch', { name: LABEL })).toHaveAttribute('aria-checked', 'false')
    expect(note()).toHaveTextContent(i18nT('pages.settings.aboutPanel.auto_update_notify_manual_apply'))
    expect(note()).not.toHaveTextContent(NOTIFY_ONLY)
  })

  it('carries both deep-link anchors from the first paint, before the saved value is read', async () => {
    // `key:overnight_update` (the agent's route) and the palette's id form both resolve
    // on the key; the registry label is the row's other anchor. Both are on the
    // row before the saved value is read.
    stubFetch({}, { config: () => new Promise(() => {}) })
    pushStatus({ update_auto_effect: 'install' })
    mountWeb()

    await waitFor(() => expect(autoUpdateRow()).not.toBeNull())
    held()
    const entry = SETTINGS_REGISTRY.find(e => e.configKey === 'overnight_update')
    expect(autoUpdateRow()?.dataset.settingLabel).toBe(i18nT(entry!.labelKey!))
  })

  it("takes the saved value from a check's answer, so a change made elsewhere appears", async () => {
    stubFetch({ check_status: 'succeeded', update_available: false, overnight_update: false })
    pushStatus({ update_auto_effect: 'install' })
    mountWeb()
    await waitFor(() => expect(screen.getByRole('switch', { name: LABEL })).toHaveAttribute('aria-checked', 'true'))

    await pressCheck()
    await waitFor(() => expect(screen.getByRole('switch', { name: LABEL })).toHaveAttribute('aria-checked', 'false'))
  })

  it("does not take a check's value when the switch was saved while it ran", async () => {
    // The check read the config before the save landed, so its copy is older.
    let answerCheck: () => void = () => {}
    let saved = true
    const spy = stubFetch({}, {
      config: () => Promise.resolve({ status: 200, body: { overnight_update: saved } }),
      autoUpdateSave: body => { saved = body.enabled as boolean; return { status: 200, body: { ok: true, overnight_update: saved } } },
    })
    const route = spy.getMockImplementation()!
    spy.mockImplementation(async (input: unknown, init?: RequestInit) => {
      if (!String(input).includes('/api/update/check')) return route(input, init)
      await new Promise<void>(resolve => { answerCheck = resolve })
      return route(input, init).then(r => ({ ...r, json: async () => ({ check_status: 'succeeded', overnight_update: true }) }))
    })
    pushStatus({ update_auto_effect: 'install' })
    mountWeb()
    await waitFor(live)

    await pressCheck()
    fireEvent.click(screen.getByRole('switch', { name: LABEL }))
    await waitFor(() => expect(screen.getByRole('switch', { name: LABEL })).toHaveAttribute('aria-checked', 'false'))
    await act(async () => { answerCheck() })
    await waitFor(() => expect(screen.queryByRole('button', { name: /check for updates/i })).not.toBeDisabled())
    expect(screen.getByRole('switch', { name: LABEL })).toHaveAttribute('aria-checked', 'false')
  })

  it('keeps the switch usable at its default after a failed read', async () => {
    stubFetch({}, { config: () => Promise.resolve({ status: 500, body: { error: 'zzq' } }) })
    pushStatus({ update_auto_effect: 'install' })
    mountWeb()

    expect(await screen.findByTestId('auto-update-read-error')).toBeTruthy()
    live()
    expect(screen.getByRole('switch', { name: LABEL })).toHaveAttribute('aria-checked', 'true')
  })

  it('moves on a click after a failed read, and keeps what the save answered', async () => {
    // Nothing was read, so there is no cached config to write into; the
    // switch shows the click while it saves and the answer after.
    stubFetch({}, { config: () => Promise.resolve({ status: 500, body: { error: 'zzq' } }) })
    pushStatus({ update_auto_effect: 'install' })
    mountWeb()
    expect(await screen.findByTestId('auto-update-read-error')).toBeTruthy()

    fireEvent.click(screen.getByRole('switch', { name: LABEL }))
    await waitFor(() => expect(screen.getByRole('switch', { name: LABEL })).toHaveAttribute('aria-checked', 'false'))
    await waitFor(() => expect(screen.queryByTestId('auto-update-save-error')).toBeNull())
    // Settled, and still where the gateway said it is.
    await act(async () => { await new Promise(r => setTimeout(r, 20)) })
    expect(screen.getByRole('switch', { name: LABEL })).toHaveAttribute('aria-checked', 'false')
  })

  it('after a failed read, a failed save falls back to the last value a save confirmed', async () => {
    // The gateway is off after the first save; the second never landed, so
    // the switch must not drop to the default, on, beside its save error.
    let saves = 0
    stubFetch({}, {
      config: () => Promise.resolve({ status: 500, body: { error: 'zzq' } }),
      autoUpdateSave: body => (++saves === 1
        ? { status: 200, body: { ok: true, overnight_update: body.enabled } }
        : { status: 500, body: { error: 'boom' } }),
    })
    pushStatus({ update_auto_effect: 'install' })
    mountWeb()
    expect(await screen.findByTestId('auto-update-read-error')).toBeTruthy()

    fireEvent.click(screen.getByRole('switch', { name: LABEL }))
    await waitFor(() => expect(saves).toBe(1))
    await waitFor(() => expect(screen.getByRole('switch', { name: LABEL })).toHaveAttribute('aria-checked', 'false'))
    fireEvent.click(screen.getByRole('switch', { name: LABEL }))
    expect(await screen.findByTestId('auto-update-save-error')).toHaveTextContent('boom')
    await waitFor(() => expect(screen.getByRole('switch', { name: LABEL })).toHaveAttribute('aria-checked', 'false'))
  })

  it("after a failed read, a save's answer replaces the default notice, and a click in flight shows neither", async () => {
    let answerSave: () => void = () => {}
    const spy = stubFetch({}, { config: () => Promise.resolve({ status: 500, body: { error: 'zzq' } }) })
    const route = spy.getMockImplementation()!
    spy.mockImplementation(async (input: unknown, init?: RequestInit) => {
      if (String(input).includes('/api/update/auto')) await new Promise<void>(resolve => { answerSave = resolve })
      return route(input, init)
    })
    pushStatus({ update_auto_effect: 'install' })
    mountWeb()
    expect(await screen.findByTestId('auto-update-read-error')).toHaveTextContent(
      i18nT('pages.settings.aboutPanel.auto_update_setting_unavailable'))

    fireEvent.click(screen.getByRole('switch', { name: LABEL }))
    // In flight: the switch shows the click, so "shows the default: on" is false.
    await waitFor(() => expect(screen.getByRole('switch', { name: LABEL })).toHaveAttribute('aria-checked', 'false'))
    expect(screen.queryByTestId('auto-update-read-error')).toBeNull()
    expect(screen.queryByTestId('auto-update-refresh-error')).toBeNull()

    await act(async () => { answerSave() })
    // The re-read fails again: the switch shows the save's answer, and says so.
    expect(await screen.findByTestId('auto-update-refresh-error')).toHaveTextContent(
      i18nT('pages.settings.aboutPanel.auto_update_save_answer_shown'))
    expect(screen.queryByTestId('auto-update-read-error')).toBeNull()
    expect(screen.getByRole('switch', { name: LABEL })).toHaveAttribute('aria-checked', 'false')
  })

  it('says a refresh failed, and keeps the last value read', async () => {
    let fail = false
    stubFetch({}, {
      config: () => Promise.resolve(fail ? { status: 500, body: { error: 'zzq' } } : { status: 200, body: { overnight_update: false } }),
    })
    pushStatus({ update_auto_effect: 'install' })
    const { qc } = mountWeb()
    await waitFor(() => expect(screen.getByRole('switch', { name: LABEL })).toHaveAttribute('aria-checked', 'false'))

    fail = true
    await act(async () => { await qc.invalidateQueries({ queryKey: ['kirocrewConfig'] }) })
    expect(await screen.findByTestId('auto-update-refresh-error')).toBeTruthy()
    live()
    expect(screen.getByRole('switch', { name: LABEL })).toHaveAttribute('aria-checked', 'false')
  })

  it("hands the agent the failed config read's report from the read and refresh notices", async () => {
    // Both notices are worded from the catalog, so the transport's report,
    // filed under the gateway's own message, must ride along explicitly.
    __resetErrorJournalForTests()
    let fail = true
    const failed = { status: 500, body: { error: 'config store locked', code: 'config_read_failed' } }
    stubFetch({}, {
      config: () => Promise.resolve(fail ? failed : { status: 200, body: { overnight_update: false } }),
    })
    pushStatus({ update_auto_effect: 'install' })
    const { qc } = mountWeb()

    const read = await screen.findByTestId('auto-update-read-error')
    fireEvent.click(within(read).getByRole('button', { name: 'Ask the agent' }))
    let prompt = consumeChatHandoff() ?? ''
    expect(prompt).toContain('HTTP 500')
    expect(prompt).toContain('config_read_failed')
    expect(prompt).toContain('config store locked')

    fail = false
    await act(async () => { await qc.invalidateQueries({ queryKey: ['kirocrewConfig'] }) })
    await waitFor(() => expect(screen.queryByTestId('auto-update-read-error')).toBeNull())
    fail = true
    await act(async () => { await qc.invalidateQueries({ queryKey: ['kirocrewConfig'] }) })
    const refresh = await screen.findByTestId('auto-update-refresh-error')
    fireEvent.click(within(refresh).getByRole('button', { name: 'Ask the agent' }))
    prompt = consumeChatHandoff() ?? ''
    expect(prompt).toContain('HTTP 500')
    expect(prompt).toContain('config_read_failed')
    expect(prompt).toContain('config store locked')
  })

  it('reports a write config.local.json refused, holds the switch, and frees it once a read says the pin is gone', async () => {
    // The pin landed after the page read it: only the refusal can say so.
    let pinned = false
    stubFetch({}, {
      autoUpdatePin: () => ({ status: 200, body: { overlay_override: pinned } }),
      autoUpdateSave: () => ({ status: 409, body: { error: 'overnight_update is set in config.local.json', code: 'auto_update_overlay_owned', overlay_override: true } }),
    })
    pushStatus({ update_auto_effect: 'install' })
    // The dashboard client's default: nothing goes stale on its own.
    mountWeb({ staleTime: Infinity })
    await waitFor(live)
    const pinText = i18nT('pages.settings.aboutPanel.auto_update_pinned_user')

    pinned = true
    fireEvent.click(screen.getByRole('switch', { name: LABEL }))
    expect(await screen.findByTestId('auto-update-save-error')).toHaveTextContent(pinText)
    await waitFor(() => expect(screen.getByRole('switch', { name: LABEL })).toHaveAttribute('aria-checked', 'true'))
    // Held: another click would only be refused again.
    held()

    // The entry is removed by hand in an editor; coming back to the tab frees it.
    pinned = false
    act(() => { focusManager.setFocused(false) })
    act(() => { focusManager.setFocused(true) })
    await waitFor(live)
    act(() => { focusManager.setFocused(undefined) })
    expect(screen.queryByTestId('auto-update-pin-note')).toBeNull()
  })

  it('holds the switch with its note from the first read when config.local.json pins it, before any click', async () => {
    const fetchSpy = stubFetch({}, {
      autoUpdatePin: () => ({ status: 200, body: { overlay_override: true } }),
    })
    pushStatus({ update_auto_effect: 'install' })
    mountWeb()

    const pin = await screen.findByTestId('auto-update-pin-note')
    expect(pin).toHaveTextContent(i18nT('pages.settings.aboutPanel.auto_update_pinned_user'))
    onPage(pin)
    await waitFor(held)
    expect(screen.getByRole('switch', { name: LABEL }).closest('[aria-describedby]')?.getAttribute('aria-describedby') ?? '')
      .toContain(pin.id)
    // Read on its own: no update check ran to learn it, and nothing was saved.
    const calls = fetchSpy.mock.calls.map(([u, init]) => `${(init as RequestInit | undefined)?.method ?? 'GET'} ${String(u)}`)
    expect(calls.some(c => c.includes('/api/update/check'))).toBe(false)
    expect(calls.some(c => c.startsWith('POST') && c.includes('/api/update/auto'))).toBe(false)
  })

  // An edition that writes the entry back on every boot owns it: the note names
  // its policy, and never tells the person to remove what the next boot restores.
  const POLICY = { label: 'Example update policy', detail: 'Example installs updates; see its doctor.' }
  const policyPin = { overlay_override: true, overlay_source: 'policy', overlay_policy: POLICY }
  const policyText = () => i18nT('pages.settings.aboutPanel.auto_update_pinned_policy', POLICY).trim()

  it("names an edition's policy pin from the first read, holds the switch, and gives no removal advice", async () => {
    stubFetch({}, { autoUpdatePin: () => ({ status: 200, body: policyPin }) })
    pushStatus({ update_auto_effect: 'install' })
    mountWeb()

    const pin = await screen.findByTestId('auto-update-pin-note')
    await waitFor(() => expect(pin).toHaveTextContent(policyText()))
    expect(pin.textContent).toContain(POLICY.label)
    expect(pin.textContent).toContain(POLICY.detail)
    expect(pin.textContent).not.toContain(i18nT('pages.settings.aboutPanel.auto_update_pinned_user'))
    expect(pin.textContent ?? '').not.toMatch(/config\.local\.json/)
    await waitFor(held)
    expect(screen.getByRole('switch', { name: LABEL }).closest('[aria-describedby]')?.getAttribute('aria-describedby') ?? '')
      .toContain(pin.id)
  })

  it("names the edition's policy when a refused save is the first word of the pin", async () => {
    stubFetch({}, {
      autoUpdateSave: () => ({ status: 409, body: { error: 'held', code: 'auto_update_overlay_owned', ...policyPin } }),
    })
    pushStatus({ update_auto_effect: 'install' })
    mountWeb({ staleTime: Infinity })
    await waitFor(live)

    fireEvent.click(screen.getByRole('switch', { name: LABEL }))
    expect(await screen.findByTestId('auto-update-save-error')).toHaveTextContent(policyText())
    held()
  })

  it('names the policy a check reports, and goes back to the removal advice once the entry is the person\'s', async () => {
    let answer: Record<string, unknown> = policyPin
    stubFetch({ check_status: 'succeeded', ...policyPin }, { autoUpdatePin: () => ({ status: 200, body: answer }) })
    pushStatus({ update_auto_effect: 'install' })
    mountWeb()
    await pressCheck()
    await waitFor(() => expect(screen.getByTestId('auto-update-pin-note')).toHaveTextContent(policyText()))

    answer = { overlay_override: true, overlay_source: 'user', overlay_policy: null }
    act(() => { focusManager.setFocused(false) })
    act(() => { focusManager.setFocused(true) })
    await waitFor(() => expect(screen.getByTestId('auto-update-pin-note'))
      .toHaveTextContent(i18nT('pages.settings.aboutPanel.auto_update_pinned_user')))
    act(() => { focusManager.setFocused(undefined) })
  })

  it('leaves the switch usable when the pin cannot be read', async () => {
    const fetchSpy = stubFetch({}, { autoUpdatePin: () => ({ status: 500, body: { error: 'zzq' } }) })
    pushStatus({ update_auto_effect: 'install' })
    const { qc } = mountWeb()
    await waitFor(() => expect(fetchSpy.mock.calls.some(([u, init]) => String(u).includes('/api/update/auto') && ((init as RequestInit | undefined)?.method ?? 'GET').toUpperCase() === 'GET')).toBe(true))
    await waitFor(() => expect(qc.getQueryState(['update.overnight_update.overlay'])?.status).toBe('error'))
    live()
    expect(screen.queryByTestId('auto-update-pin-note')).toBeNull()
  })

  it('notes a config.local.json pin a check reports, before any click, and ties it to the switch', async () => {
    stubFetch({ check_status: 'succeeded', overlay_override: true })
    pushStatus({ update_auto_effect: 'install' })
    mountWeb()
    await waitFor(live)
    expect(screen.queryByTestId('auto-update-pin-note')).toBeNull()

    await pressCheck()
    const pin = await screen.findByTestId('auto-update-pin-note')
    expect(screen.getByRole('switch', { name: LABEL }).closest('[aria-describedby]')?.getAttribute('aria-describedby') ?? '')
      .toContain(pin.id)
  })

  it('notes the pin when a save is accepted but config.local.json still decides', async () => {
    stubFetch({}, {
      autoUpdateSave: () => ({ status: 200, body: { ok: true, overnight_update: true, overlay_override: true } }),
    })
    pushStatus({ update_auto_effect: 'install' })
    mountWeb()
    await waitFor(live)

    fireEvent.click(screen.getByRole('switch', { name: LABEL }))
    expect(await screen.findByTestId('auto-update-pin-note')).toBeTruthy()
    await waitFor(() => expect(screen.getByRole('switch', { name: LABEL })).toHaveAttribute('aria-checked', 'true'))
  })

  it('reports a failed save until a read made after it shows the write landed, and not again later', async () => {
    // The POST persisted but its answer was lost.
    let saved = true
    let answerRead: (() => void) | null = null
    stubFetch({}, {
      config: () => answerRead === null && saved === false
        ? new Promise(resolve => { answerRead = () => resolve({ status: 200, body: { overnight_update: saved } }) })
        : Promise.resolve({ status: 200, body: { overnight_update: saved } }),
      autoUpdateSave: body => { saved = body.enabled as boolean; return { status: 502, body: { error: 'zzq lost' } } },
    })
    pushStatus({ update_auto_effect: 'install' })
    const { qc } = mountWeb()
    await waitFor(live)

    fireEvent.click(screen.getByRole('switch', { name: LABEL }))
    expect(await screen.findByTestId('auto-update-save-error')).toBeTruthy()
    await waitFor(() => expect(answerRead).not.toBeNull())
    await act(async () => { answerRead!() })
    await waitFor(() => expect(screen.queryByTestId('auto-update-save-error')).toBeNull())
    expect(screen.getByRole('switch', { name: LABEL })).toHaveAttribute('aria-checked', 'false')

    // Another tab or the CLI turns it back on: the cleared failure stays cleared.
    saved = true
    await act(async () => { await qc.invalidateQueries({ queryKey: ['kirocrewConfig'] }) })
    await waitFor(() => expect(screen.getByRole('switch', { name: LABEL })).toHaveAttribute('aria-checked', 'true'))
    expect(screen.queryByTestId('auto-update-save-error')).toBeNull()
  })

  it('keeps a failed re-toggle reported while the cache still holds its value from before', async () => {
    // On, then off (saved), then on again (fails), and the re-reads fail. The
    // cache still reads "on" from before both saves; that read proves nothing
    // about the failed one.
    let reads = 0
    let calls = 0
    stubFetch({}, {
      config: () => Promise.resolve(++reads === 1 ? { status: 200, body: { overnight_update: true } } : { status: 500, body: { error: 'zzq down' } }),
      autoUpdateSave: body => (++calls === 1
        ? { status: 200, body: { ok: true, overnight_update: body.enabled } }
        : { status: 500, body: { error: 'zzq refused' } }),
    })
    pushStatus({ update_auto_effect: 'install' })
    mountWeb()
    await waitFor(live)

    fireEvent.click(screen.getByRole('switch', { name: LABEL }))
    fireEvent.click(screen.getByRole('switch', { name: LABEL }))
    expect(await screen.findByTestId('auto-update-save-error')).toHaveTextContent('zzq refused')
    await waitFor(() => expect(calls).toBe(2))
    await act(async () => { await new Promise(r => setTimeout(r, 20)) })
    expect(screen.getByTestId('auto-update-save-error')).toHaveTextContent('zzq refused')
  })

  it('keeps reporting a failed read while a retry is in flight', async () => {
    let fail = true
    let release: () => void = () => {}
    stubFetch({}, {
      config: () => fail
        ? Promise.resolve({ status: 500, body: { error: 'zzq' } })
        : new Promise(resolve => { release = () => resolve({ status: 200, body: { overnight_update: true } }) }),
    })
    pushStatus({ update_auto_effect: 'install' })
    const { qc } = mountWeb()
    expect(await screen.findByTestId('auto-update-read-error')).toBeTruthy()

    fail = false
    act(() => { void qc.invalidateQueries({ queryKey: ['kirocrewConfig'] }) })
    await waitFor(() => expect(qc.getQueryState(['kirocrewConfig'])?.fetchStatus).toBe('fetching'))
    expect(screen.getByTestId('auto-update-read-error')).toBeTruthy()
    act(() => release())
    await waitFor(() => expect(screen.queryByTestId('auto-update-read-error')).toBeNull())
  })

  it('reports a refused save that did not land', async () => {
    stubFetch({}, { autoUpdateSave: () => ({ status: 500, body: { error: 'zzq refused' } }) })
    pushStatus({ update_auto_effect: 'install' })
    mountWeb()
    await waitFor(live)

    fireEvent.click(screen.getByRole('switch', { name: LABEL }))
    expect(await screen.findByTestId('auto-update-save-error')).toBeTruthy()
    await waitFor(() => expect(screen.getByRole('switch', { name: LABEL })).toHaveAttribute('aria-checked', 'true'))
  })

  it('copying awaits the clipboard helper before confirming', async () => {
    // navigator.clipboard is absent on a plain-HTTP remote gateway — exactly the
    // deployment this command targets — so the label must follow the helper's
    // fallback, not fire regardless.
    const command = "curl -fsSL --proto '=https' https://download.crew.kiro.dev/cli.sh | sh -s -- --channel stable"
    stubFetch({})
    pushStatus({
      update_available: true,
      update_can_apply: false,
      update_check_status: 'succeeded',
      update_command: command,
    })
    mountWeb()

    fireEvent.click(await screen.findByRole('button', { name: /copy command/i }))
    await waitFor(() => expect(screen.getByRole('button', { name: /copied/i })).toBeTruthy())
  })
})
