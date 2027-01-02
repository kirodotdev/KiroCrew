// An agent's request that this packaged install be updated (issue #503).
//
// The card is context around the click Settings › About ALREADY has: it names
// the version and the requester, and its Install drives the same
// download→install bridge the ordinary update card drives. There is no new IPC
// and no gateway approve — the human click is the approval.
//
// Pinned here:
// - the card names version and requester, and says when the feed's version
//   differs from the one requested
// - Install with nothing staged calls download; with a stage present it calls
//   install; a download the card started finishes with install, once, even
//   after the user leaves About
// - Decline reaches the gateway and never touches the desktop bridge
// - a managed-venv arm does NOT summon the card (that lane prints a command)
// - a shell with no desktop bridge renders nothing
import { describe, it, expect, vi, afterEach, beforeEach, onTestFinished } from 'vitest'
import { render, screen, fireEvent, waitFor, cleanup, act, within } from '@testing-library/react'
import { defaultScheduler, notifyManager, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { store } from '../store'
import { sseStatus } from '../store/dashboardSlice'
import { AboutPanel, AgentUpdateRequestCard, AGENT_REQUEST_POLL_MS } from '../pages/settings/AboutPanel'
import { api } from '../api/client'
import { ApiError } from '../api/apiError'
import { newQueryClient } from '../api/queryClient'
import { agentInstallDispatchQuery, useAgentInstallLatch } from '../hooks/useAgentInstallLatch'
import { __resetErrorJournalForTests, consumeChatHandoff } from '../utils/errorReport'

const BLANK_STATUS = {
  uptime: '1m', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0,
  update_managed_by: 'electron', update_can_apply: false, update_can_arm: false,
} as const

const REQUEST = {
  armed: true, managed_by: 'electron', request_id: 'r1', version: '0.6.0', requested_by: 'chat-42',
  armed_at: Date.now() / 1000 - 30, expires_in: 305,
}

/** A gateway refusal as the transport receives it: `text` carries the JSON body. */
function jsonAnswer(status: number, body: unknown) {
  const text = JSON.stringify(body)
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => JSON.parse(text),
    text: async () => text,
    headers: new Headers({ 'content-type': 'application/json' }),
  }
}

function desktopBridge(info: object = {}) {
  return {
    onState: vi.fn(() => () => {}),
    check: vi.fn(async () => ({ ok: true })),
    download: vi.fn(async () => ({ ok: true })),
    armsOnQuit: true,
    install: vi.fn(async () => ({ ok: true })),
    getInfo: vi.fn(async () => ({ version: '0.5.0', channel: 'stable', packaged: true, platform: 'darwin-arm64', ...info })),
  }
}

/** The panel inside the app-wide host that finishes its armed click (shell/appShell.tsx). */
function Shell({ onAbout }: { onAbout: boolean }) {
  useAgentInstallLatch()
  return onAbout ? <AboutPanel /> : null
}

function tree(client: QueryClient, onAbout = true) {
  return (
    <Provider store={store}>
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/settings/about']}>
          <Shell onAbout={onAbout} />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>
  )
}

function renderPanel(client: QueryClient) {
  return render(tree(client))
}

describe('AgentUpdateRequestCard', () => {
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  function renderCard(props: Partial<React.ComponentProps<typeof AgentUpdateRequestCard>> = {}) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const onInstall = vi.fn()
    const onDeclined = vi.fn()
    render(
      <QueryClientProvider client={client}>
        <AgentUpdateRequestCard request={REQUEST} busy={false} onInstall={onInstall} onDeclined={onDeclined} {...props} />
      </QueryClientProvider>,
    )
    return { onInstall, onDeclined }
  }

  it('names the version and who asked', () => {
    renderCard()
    const body = screen.getByTestId('agent-update-request-body').textContent || ''
    expect(body).toContain('0.6.0')
    expect(body).toContain('chat-42')
    // Humanized, never minutes:seconds — the TTL is a day.
    const when = screen.getByTestId('agent-update-request-countdown').textContent || ''
    expect(when).toMatch(/minute/)
    expect(when).not.toMatch(/\d+:\d\d/)
  })

  it('the Install button names the version it will deliver', () => {
    renderCard({ foundVersion: '0.7.0' })
    expect(screen.getByTestId('agent-update-request-install').textContent).toContain('0.7.0')
    cleanup()
    // No check has run: the plain label, which promises no version.
    renderCard()
    expect(screen.getByTestId('agent-update-request-install').textContent).not.toMatch(/0\.\d/)
  })

  it('a panel-owned failure renders through ErrorNotice', () => {
    renderCard({ panelError: { message: 'the request poll keeps failing' } })
    expect(screen.getByTestId('agent-update-request-panel-error').textContent).toContain('keeps failing')
    // And the controls stay live: an error must not strand the user.
    expect(screen.getByTestId('agent-update-request-install')).not.toBeDisabled()
    expect(screen.getByTestId('agent-update-request-decline')).not.toBeDisabled()
  })

  it('says so when the feed offers a different version than was requested', () => {
    renderCard({ foundVersion: '0.7.0' })
    const note = screen.getByTestId('agent-update-request-differs').textContent || ''
    expect(note).toContain('0.6.0')
    expect(note).toContain('0.7.0')
  })

  it('does not warn when the feed matches, or when nothing was named', () => {
    renderCard({ foundVersion: '0.6.0' })
    expect(screen.queryByTestId('agent-update-request-differs')).toBeNull()
    cleanup()
    renderCard({ request: { ...REQUEST, version: '' }, foundVersion: '0.7.0' })
    expect(screen.queryByTestId('agent-update-request-differs')).toBeNull()
  })

  it('Install is the caller\'s click; Decline goes to the gateway', async () => {
    const spy = vi.spyOn(api, 'dismissUpdateArm').mockResolvedValue({ ok: true, armed: false, dismissed: true })
    const { onInstall, onDeclined } = renderCard()
    fireEvent.click(screen.getByTestId('agent-update-request-install'))
    expect(onInstall).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByTestId('agent-update-request-decline'))
    await waitFor(() => expect(spy).toHaveBeenCalledTimes(1))
    // Bound to the request the card rendered, so a stale click cannot remove a
    // newer request the user has not seen.
    expect(spy).toHaveBeenCalledWith('r1')
    await waitFor(() => expect(onDeclined).toHaveBeenCalledTimes(1))
    spy.mockRestore()
  })

  it('a failed decline is reported and leaves both controls live', async () => {
    const spy = vi.spyOn(api, 'dismissUpdateArm').mockRejectedValue(new Error('gone'))
    renderCard()
    fireEvent.click(screen.getByTestId('agent-update-request-decline'))
    await screen.findByTestId('agent-update-request-error')
    expect(screen.getByTestId('agent-update-request-install')).not.toBeDisabled()
    spy.mockRestore()
  })

  it('a failed decline hands the agent the request\'s report', async () => {
    // The notice words the failure from the catalog, while the transport files
    // the report under the gateway's message, so the notice carries the report.
    __resetErrorJournalForTests()
    vi.stubGlobal('fetch', vi.fn(async () => jsonAnswer(400, { error: 'request_id is required', code: 'invalid_request_id' })))
    renderCard()
    fireEvent.click(screen.getByTestId('agent-update-request-decline'))
    const err = await screen.findByTestId('agent-update-request-error')
    fireEvent.click(within(err).getByRole('button', { name: 'Ask the agent' }))
    const prompt = consumeChatHandoff() ?? ''
    expect(prompt).toContain('HTTP 400')
    expect(prompt).toContain('invalid_request_id')
  })
})

describe('AboutPanel with a pending agent request', () => {
  // React Query hands a cache change to React on a zero-delay timer, which an act()
  // does not wait for. As microtasks, a push wrapped in act() renders, and every
  // effect it sets off (a latch reset, an install dispatch) runs, before act()
  // resolves: what makes "install did NOT fire" a reading of a settled render.
  beforeEach(() => { notifyManager.setScheduler(queueMicrotask) })
  afterEach(() => {
    cleanup()
    delete (window as { updateAPI?: unknown }).updateAPI
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
    notifyManager.setScheduler(defaultScheduler)
  })

  /** Push an updater state the way useUpdateSubscription does, and settle it. */
  async function pushUpdateState(client: QueryClient, next: object) {
    await act(async () => { client.setQueryData(['update-state'], next) })
  }

  function setup(status: object, updateState: object | null = null, info: object = {}) {
    const bridge = desktopBridge(info)
    ;(window as { updateAPI?: unknown }).updateAPI = bridge
    store.dispatch(sseStatus(BLANK_STATUS as never))
    vi.spyOn(api, 'armStatus').mockResolvedValue(status as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    if (updateState) client.setQueryData(['update-state'], updateState)
    const view = renderPanel(client)
    return { bridge, client, view }
  }

  it('shows the card for a packaged-lane request', async () => {
    setup(REQUEST)
    await screen.findByTestId('agent-update-request')
  })

  it('does not show the card for a managed-venv arm', async () => {
    // That lane is approved with a host command; an in-app Install here would
    // drive the wrong updater.
    setup({ ...REQUEST, managed_by: 'kirocrew', approve_command: 'kirocrew update approve' })
    await waitFor(() => expect(api.armStatus).toHaveBeenCalled())
    expect(screen.queryByTestId('agent-update-request')).toBeNull()
  })

  it('does not show the card when nothing is armed', async () => {
    setup({ armed: false })
    await waitFor(() => expect(api.armStatus).toHaveBeenCalled())
    expect(screen.queryByTestId('agent-update-request')).toBeNull()
  })

  it('Install with nothing staged starts the download through the existing bridge', async () => {
    const { bridge } = setup(REQUEST)
    fireEvent.click(await screen.findByTestId('agent-update-request-install'))
    await waitFor(() => expect(bridge.download).toHaveBeenCalledTimes(1))
    expect(bridge.install).not.toHaveBeenCalled()
  })

  it('Install with a stage present installs through the existing bridge', async () => {
    const { bridge } = setup(REQUEST, { state: 'downloaded', version: '0.6.0' })
    fireEvent.click(await screen.findByTestId('agent-update-request-install'))
    await waitFor(() => expect(bridge.install).toHaveBeenCalledTimes(1))
    expect(bridge.download).not.toHaveBeenCalled()
  })

  it('Install retires the request before dispatching the install', async () => {
    // The install quits the app. A request left on disk would put the card
    // straight back up on relaunch, asking for a version already running.
    const spy = vi.spyOn(api, 'dismissUpdateArm').mockResolvedValue({ ok: true, armed: false, dismissed: true })
    const { bridge } = setup(REQUEST, { state: 'downloaded', version: '0.6.0' })
    fireEvent.click(await screen.findByTestId('agent-update-request-install'))
    await waitFor(() => expect(bridge.install).toHaveBeenCalledTimes(1))
    expect(spy).toHaveBeenCalledWith('r1')
  })

  it('an install the main process refused does not re-fire on a later download', async () => {
    // The freshness gate refuses a superseded stage and fetches the newer build.
    // The dispatch latch resets for that refusal, so the request card's click
    // must not still be armed when the newer build lands: that would install and
    // quit the app with no click.
    vi.spyOn(api, 'dismissUpdateArm').mockResolvedValue({ ok: true, armed: false, dismissed: true })
    const { bridge, client } = setup(REQUEST, { state: 'downloaded', version: '0.6.0' })
    fireEvent.click(await screen.findByTestId('agent-update-request-install'))
    await waitFor(() => expect(bridge.install).toHaveBeenCalledTimes(1))
    await pushUpdateState(client, { state: 'downloaded', version: '0.7.0' })
    // The newer build rendered, and its Install is the user's to click: a click
    // still armed would hold it disabled, then dispatch and keep it so.
    const install = screen.getByTestId('agent-update-request-install')
    expect(install.textContent).toContain('0.7.0')
    expect(install).not.toBeDisabled()
    expect(bridge.install).toHaveBeenCalledTimes(1)
  })

  it('a refused download releases the click and shows the failure', async () => {
    const bridgeApi = desktopBridge()
    bridgeApi.download = vi.fn(async () => { throw new Error('ipc gone') })
    ;(window as { updateAPI?: unknown }).updateAPI = bridgeApi
    store.dispatch(sseStatus(BLANK_STATUS as never))
    vi.spyOn(api, 'armStatus').mockResolvedValue(REQUEST as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
    renderPanel(client)
    fireEvent.click(await screen.findByTestId('agent-update-request-install'))
    await screen.findByTestId('agent-update-request-panel-error')
    // Released: both actions are usable again, not disabled forever.
    await waitFor(() => expect(screen.getByTestId('agent-update-request-install')).not.toBeDisabled())
    expect(screen.getByTestId('agent-update-request-decline')).not.toBeDisabled()
  })

  for (const [label, dropped] of [
    ['a retraction', { state: 'not-available' }],
    ['a channel switch', { state: 'checking' }],
  ] as const) {
    it(`a download the main process dropped for ${label} releases the click`, async () => {
      // The download re-checks the feed before it starts and ends without an
      // error when the offer is gone. A click left armed keeps both actions
      // disabled and installs the next build that downloads with nobody clicking.
      vi.spyOn(api, 'dismissUpdateArm').mockResolvedValue({ ok: true, armed: false, dismissed: true })
      const { bridge, client } = setup(REQUEST, { state: 'found', version: '0.6.0' })
      fireEvent.click(await screen.findByTestId('agent-update-request-install'))
      await waitFor(() => expect(bridge.download).toHaveBeenCalledTimes(1))
      await pushUpdateState(client, { state: 'downloading', version: '0.6.0' })
      expect(screen.getByTestId('agent-update-request-install')).toBeDisabled()
      await pushUpdateState(client, dropped)
      expect(screen.getByTestId('agent-update-request-install')).not.toBeDisabled()
      expect(screen.getByTestId('agent-update-request-decline')).not.toBeDisabled()
      // A later download is not this click's to install: it renders with its
      // own Install live, and nothing was dispatched.
      await pushUpdateState(client, { state: 'downloaded', version: '0.7.0' })
      const install = screen.getByTestId('agent-update-request-install')
      expect(install.textContent).toContain('0.7.0')
      expect(install).not.toBeDisabled()
      expect(bridge.install).not.toHaveBeenCalled()
    })
  }

  it('releases the click when download start and retraction share one render', async () => {
    vi.spyOn(api, 'dismissUpdateArm').mockResolvedValue({ ok: true, armed: false, dismissed: true })
    const { bridge, client } = setup(REQUEST, { state: 'found', version: '0.6.0' })
    fireEvent.click(await screen.findByTestId('agent-update-request-install'))
    await waitFor(() => expect(bridge.download).toHaveBeenCalledTimes(1))

    // Both cache writes happen before React renders. The event boundary must
    // retain the start so the retraction releases this click.
    await act(async () => {
      client.setQueryData(['update-state'], { state: 'downloading', version: '0.6.0' })
      client.setQueryData(['update-state'], { state: 'not-available' })
    })
    expect(screen.getByTestId('agent-update-request-install')).not.toBeDisabled()
    expect(screen.getByTestId('agent-update-request-decline')).not.toBeDisabled()

    await pushUpdateState(client, { state: 'downloaded', version: '0.7.0' })
    expect(screen.getByTestId('agent-update-request-install')).not.toBeDisabled()
    expect(bridge.install).not.toHaveBeenCalled()
  })

  for (const start of [{ state: 'not-available' }, { state: 'checking' }] as const) {
    it(`a click made while the state is ${start.state} still installs the download it starts`, async () => {
      // The card stays enabled through both states, and from either the main
      // process discovers (or joins the running check) and then, with
      // auto-download on (this bridge reports no preference, so the default),
      // downloads. The state the click was made FROM is not a dropped download.
      vi.spyOn(api, 'dismissUpdateArm').mockResolvedValue({ ok: true, armed: false, dismissed: true })
      const { bridge, client } = setup(REQUEST, start)
      fireEvent.click(await screen.findByTestId('agent-update-request-install'))
      await waitFor(() => expect(bridge.download).toHaveBeenCalledTimes(1))
      // The download IPC has answered and its render settled, still on the
      // state the click was made from: the click is still armed.
      await act(async () => { await bridge.download.mock.results[0].value })
      expect(screen.getByTestId('agent-update-request-install')).toBeDisabled()
      for (const next of [
        { state: 'checking' },
        { state: 'found', version: '0.6.0' },
        { state: 'downloading', version: '0.6.0' },
      ]) {
        // Each state renders on its own, and none of them releases the click.
        await pushUpdateState(client, next)
        expect(screen.getByTestId('agent-update-request-install')).toBeDisabled()
      }
      await pushUpdateState(client, { state: 'downloaded', version: '0.6.0' })
      expect(bridge.install).toHaveBeenCalledTimes(1)
    })
  }

  const DOWNLOAD_FAILED = { state: 'error', phase: 'download', code: 'network', message: 'connection reset', version: '0.6.0' }

  it('a Retry click made from a failed download still installs the download it starts', async () => {
    // A failed download keeps the card, and while a request is live its Install
    // is the only Retry: the failure the click was made FROM does not end it.
    vi.spyOn(api, 'dismissUpdateArm').mockResolvedValue({ ok: true, armed: false, dismissed: true })
    const { bridge, client } = setup(REQUEST, DOWNLOAD_FAILED)
    fireEvent.click(await screen.findByTestId('agent-update-request-install'))
    await waitFor(() => expect(bridge.download).toHaveBeenCalledTimes(1))
    await act(async () => { await bridge.download.mock.results[0].value })
    expect(screen.getByTestId('agent-update-request-install')).toBeDisabled()
    await pushUpdateState(client, { state: 'downloading', version: '0.6.0' })
    await pushUpdateState(client, { state: 'downloaded', version: '0.6.0' })
    expect(bridge.install).toHaveBeenCalledTimes(1)
  })

  it('a download the click started that then fails releases the click', async () => {
    vi.spyOn(api, 'dismissUpdateArm').mockResolvedValue({ ok: true, armed: false, dismissed: true })
    const { bridge, client } = setup(REQUEST, { state: 'found', version: '0.6.0' })
    fireEvent.click(await screen.findByTestId('agent-update-request-install'))
    await waitFor(() => expect(bridge.download).toHaveBeenCalledTimes(1))
    await pushUpdateState(client, { state: 'downloading', version: '0.6.0' })
    await pushUpdateState(client, DOWNLOAD_FAILED)
    expect(screen.getByTestId('agent-update-request-install')).not.toBeDisabled()
    expect(screen.getByTestId('agent-update-request-decline')).not.toBeDisabled()
    await pushUpdateState(client, { state: 'downloaded', version: '0.6.0' })
    expect(bridge.install).not.toHaveBeenCalled()
  })

  it('a full disk is told as what to do, on the request card and the update card', async () => {
    vi.spyOn(api, 'dismissUpdateArm').mockResolvedValue({ ok: true, armed: false, dismissed: true })
    const { bridge, client } = setup(REQUEST, { state: 'found', version: '0.6.0' })
    fireEvent.click(await screen.findByTestId('agent-update-request-install'))
    await waitFor(() => expect(bridge.download).toHaveBeenCalledTimes(1))
    await pushUpdateState(client, { state: 'downloading', version: '0.6.0', stage: 'preparing' })
    expect(screen.getByTestId('agent-update-request-install')).toBeDisabled()
    await pushUpdateState(client, { state: 'error', phase: 'download', code: 'disk-space', message: 'full', version: '0.6.0' })
    expect(screen.getByTestId('update-download-error').textContent).toMatch(/^An update needs about 2 GB of free disk space\. Make room, then retry\./)
    expect(document.body.textContent).not.toMatch(/Download failed/)
  })

  /**
   * Click Install with nothing found, let the click's IPC answer, and push the
   * check the main process runs for it first.
   */
  async function clickWithNothingFound(info: object = {}) {
    const ctx = setup(REQUEST, { state: 'not-available' }, info)
    await waitFor(() => expect(ctx.client.getQueryData(['update-info'])).toMatchObject(info))
    fireEvent.click(await screen.findByTestId('agent-update-request-install'))
    await waitFor(() => expect(ctx.bridge.download).toHaveBeenCalledTimes(1))
    await act(async () => { await ctx.bridge.download.mock.results[0].value })
    await pushUpdateState(ctx.client, { state: 'checking' })
    expect(screen.getByTestId('agent-update-request-install')).toBeDisabled()
    return ctx
  }

  for (const [label, info, end] of [
    ['finds nothing', {}, { state: 'not-available' }],
    ['fails', {}, { state: 'error', phase: 'check', code: 'network', message: 'feed unreachable' }],
    // With auto-download off the feed lane stops at `found` and waits for a
    // Download click, so no `downloading` follows.
    ['stops at found with auto-download off', { autoDownload: false }, { state: 'found', version: '0.6.0' }],
  ] as const) {
    it(`a click made with nothing found is released when its check ${label}`, async () => {
      const { bridge, client } = await clickWithNothingFound(info)
      await pushUpdateState(client, end)
      expect(screen.getByTestId('agent-update-request-install')).not.toBeDisabled()
      expect(screen.getByTestId('agent-update-request-decline')).not.toBeDisabled()
      // Not still armed: a download started later is not this click's to install.
      await pushUpdateState(client, { state: 'downloading', version: '0.6.0' })
      await pushUpdateState(client, { state: 'downloaded', version: '0.6.0' })
      expect(bridge.install).not.toHaveBeenCalled()
    })
  }

  it('the updater\'s own auto-download answer on found outranks a stale cached preference', async () => {
    // Another window turned auto-download off after this one cached it on: the
    // feed lane stops at `found`, and says so on it.
    const { bridge, client } = await clickWithNothingFound({ autoDownload: true })
    await pushUpdateState(client, { state: 'found', version: '0.6.0', autoDownload: false })
    expect(screen.getByTestId('agent-update-request-install')).not.toBeDisabled()
    await pushUpdateState(client, { state: 'downloading', version: '0.6.0' })
    await pushUpdateState(client, { state: 'downloaded', version: '0.6.0' })
    expect(bridge.install).not.toHaveBeenCalled()
  })

  it('a found that says a download follows keeps the click armed, whatever the cache says', async () => {
    vi.spyOn(api, 'dismissUpdateArm').mockResolvedValue({ ok: true, armed: false, dismissed: true })
    const { bridge, client } = await clickWithNothingFound({ autoDownload: false })
    await pushUpdateState(client, { state: 'found', version: '0.6.0', autoDownload: true })
    expect(screen.getByTestId('agent-update-request-install')).toBeDisabled()
    await pushUpdateState(client, { state: 'downloading', version: '0.6.0' })
    await pushUpdateState(client, { state: 'downloaded', version: '0.6.0' })
    expect(bridge.install).toHaveBeenCalledTimes(1)
  })

  it('on the managed lane, a click that passes found installs the download that follows', async () => {
    // The managed lane reports `downloaded` straight after `found`, with no
    // `downloading` between, whatever the auto-download preference says.
    vi.spyOn(api, 'dismissUpdateArm').mockResolvedValue({ ok: true, armed: false, dismissed: true })
    const { bridge, client } = await clickWithNothingFound({ autoDownload: false, updateCommand: 'pkg upgrade kiro-crew' })
    await pushUpdateState(client, { state: 'found', version: '0.6.0' })
    expect(screen.getByTestId('agent-update-request-install')).toBeDisabled()
    await pushUpdateState(client, { state: 'downloaded', version: '0.6.0' })
    expect(bridge.install).toHaveBeenCalledTimes(1)
  })

  it('a poll that keeps failing is surfaced, and the card stays up', async () => {
    const bridgeApi = desktopBridge()
    ;(window as { updateAPI?: unknown }).updateAPI = bridgeApi
    store.dispatch(sseStatus(BLANK_STATUS as never))
    let calls = 0
    vi.spyOn(api, 'armStatus').mockImplementation(async () => {
      calls += 1
      if (calls === 1) return REQUEST as never
      throw new ApiError(503, 'update state unavailable')
    })
    // A tiny poll interval stands in for the 5 s one so three consecutive
    // failures land inside the test's budget; the threshold under test is the
    // same one production uses.
    const saved = AGENT_REQUEST_POLL_MS.value
    AGENT_REQUEST_POLL_MS.value = 20
    try {
      // The app's own client, so the poll runs production's retry policy (one
      // retry for a 503); only the retry delay is shortened.
      const client = newQueryClient()
      client.setDefaultOptions({ queries: { ...client.getDefaultOptions().queries, retryDelay: 1 } })
      renderPanel(client)
      await screen.findByTestId('agent-update-request')
      await screen.findByTestId('agent-update-request-panel-error', {}, { timeout: 4000 })
      // React Query keeps the last good data through errors, so the card is
      // still up with its error line — not blanked.
      expect(screen.queryByTestId('agent-update-request')).not.toBeNull()
      expect(calls).toBeGreaterThanOrEqual(4)
    } finally {
      AGENT_REQUEST_POLL_MS.value = saved
    }
  })

  it('a poll that keeps failing hands the agent the failed request\'s report, also while the next poll is out', async () => {
    __resetErrorJournalForTests()
    ;(window as { updateAPI?: unknown }).updateAPI = desktopBridge()
    store.dispatch(sseStatus(BLANK_STATUS as never))
    // Three polls of one read plus one retry are refused; the fourth poll's read
    // never answers, and React Query clears `failureReason` when a poll starts.
    let reads = 0
    vi.stubGlobal('fetch', vi.fn(async (input: unknown, init?: { method?: string }) => {
      if (!String(input).includes('/api/update/arm') || (init?.method ?? 'GET') !== 'GET') return jsonAnswer(200, {})
      reads += 1
      if (reads > 6) return new Promise(() => {})
      return jsonAnswer(503, { error: 'update state unavailable', code: 'update_state_unavailable' })
    }))
    const saved = AGENT_REQUEST_POLL_MS.value
    AGENT_REQUEST_POLL_MS.value = 20
    try {
      const client = newQueryClient()
      client.setDefaultOptions({ queries: { ...client.getDefaultOptions().queries, retryDelay: 1 } })
      client.setQueryData(['update-arm-status'], REQUEST)
      renderPanel(client)
      await waitFor(() => expect(reads).toBe(7), { timeout: 4000 })
      expect(client.getQueryState(['update-arm-status'])?.fetchFailureReason).toBeNull()
      const err = await screen.findByTestId('agent-update-request-panel-error')
      fireEvent.click(within(err).getByRole('button', { name: 'Ask the agent' }))
      const prompt = consumeChatHandoff() ?? ''
      expect(prompt).toContain('HTTP 503')
      expect(prompt).toContain('update_state_unavailable')
    } finally {
      AGENT_REQUEST_POLL_MS.value = saved
    }
  })

  it('the ordinary card yields its Install control while a request is live', async () => {
    setup(REQUEST, { state: 'found', version: '0.7.0' })
    await screen.findByTestId('agent-update-request')
    const ordinary = screen.getByTestId('update-card')
    // One CTA for one update: the request card's, which names the version.
    expect(ordinary.querySelector('button')).toBeNull()
    expect(screen.getByTestId('agent-update-request-install').textContent).toContain('0.7.0')
  })

  it('with a stage present, the ordinary card does not name the Install control it yields', async () => {
    setup(REQUEST, { state: 'downloaded', version: '0.6.0' })
    await screen.findByTestId('agent-update-request')
    expect(screen.getByTestId('update-card').querySelector('button')).toBeNull()
    // Its pre-arm note tells the reader to choose Install when I quit, a button not on screen here.
    expect(screen.queryByTestId('update-ready-note')).toBeNull()
  })

  it('a download the card started finishes with install, once', async () => {
    vi.spyOn(api, 'dismissUpdateArm').mockResolvedValue({ ok: true, armed: false, dismissed: true })
    const { bridge, client } = setup(REQUEST)
    fireEvent.click(await screen.findByTestId('agent-update-request-install'))
    await waitFor(() => expect(bridge.download).toHaveBeenCalledTimes(1))
    // The updater pushes `downloaded`; the card's click completes.
    await pushUpdateState(client, { state: 'downloaded', version: '0.6.0' })
    expect(bridge.install).toHaveBeenCalledTimes(1)
    // A second `downloaded` push (a later, unrelated download) must not ride
    // the same click: it renders with its own Install live, and nothing more
    // was dispatched.
    await pushUpdateState(client, { state: 'downloaded', version: '0.7.0' })
    const install = screen.getByTestId('agent-update-request-install')
    expect(install.textContent).toContain('0.7.0')
    expect(install).not.toBeDisabled()
    expect(bridge.install).toHaveBeenCalledTimes(1)
  })

  it('a download the card started still installs, once, after the user leaves About', async () => {
    // The panel mounts only on the About tab; the click it armed is the app's,
    // so switching tabs mid-download must not drop the install or leave the
    // request armed on the gateway.
    const spy = vi.spyOn(api, 'dismissUpdateArm').mockResolvedValue({ ok: true, armed: false, dismissed: true })
    const { bridge, client, view } = setup(REQUEST)
    fireEvent.click(await screen.findByTestId('agent-update-request-install'))
    await waitFor(() => expect(bridge.download).toHaveBeenCalledTimes(1))
    await pushUpdateState(client, { state: 'downloading', version: '0.6.0' })
    view.rerender(tree(client, false))
    expect(screen.queryByTestId('agent-update-request')).toBeNull()
    await pushUpdateState(client, { state: 'downloaded', version: '0.6.0' })
    expect(bridge.install).toHaveBeenCalledTimes(1)
    expect(spy).toHaveBeenCalledTimes(1)
    expect(spy).toHaveBeenCalledWith('r1')
  })

  it('the install a landed download dispatches shows on the panel: in flight, then refused', async () => {
    // The app-wide latch dispatches through its own install mutation; the panel
    // shows it as its own, so the request's actions wait on it and a refusal is said.
    vi.spyOn(api, 'dismissUpdateArm').mockResolvedValue({ ok: true, armed: false, dismissed: true })
    const { bridge, client } = setup(REQUEST)
    let refuse: (e: Error) => void = () => {}
    bridge.install.mockImplementation(() => new Promise((_, reject) => { refuse = reject }))
    fireEvent.click(await screen.findByTestId('agent-update-request-install'))
    await waitFor(() => expect(bridge.download).toHaveBeenCalledTimes(1))
    await pushUpdateState(client, { state: 'downloaded', version: '0.6.0' })
    expect(bridge.install).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(screen.getByTestId('agent-update-request-install')).toBeDisabled())
    await act(async () => { refuse(new Error('arm record unwritable')) })
    expect(await screen.findByTestId('update-install-request-error')).toBeTruthy()
  })

  it('an install refused while About is closed still shows on return, however long away', async () => {
    // Only the panel observes the dispatch entry, and the shell writes it once per
    // change: collected while the tab is closed, the refusal would be lost.
    vi.spyOn(api, 'dismissUpdateArm').mockResolvedValue({ ok: true, armed: false, dismissed: true })
    const { bridge, client, view } = setup(REQUEST)
    let refuse: (e: Error) => void = () => {}
    bridge.install.mockImplementation(() => new Promise((_, reject) => { refuse = reject }))
    fireEvent.click(await screen.findByTestId('agent-update-request-install'))
    await waitFor(() => expect(bridge.download).toHaveBeenCalledTimes(1))
    await pushUpdateState(client, { state: 'downloading', version: '0.6.0' })
    // Faked before leaving, so the collection timer the unmount schedules runs on it.
    onTestFinished(() => { vi.useRealTimers() })
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    view.rerender(tree(client, false))
    await pushUpdateState(client, { state: 'downloaded', version: '0.6.0' })
    expect(bridge.install).toHaveBeenCalledTimes(1)
    await act(async () => { refuse(new Error('arm record unwritable')) })
    expect(client.getQueryData(agentInstallDispatchQuery.queryKey)).toMatchObject({ failed: true })
    // Past React Query's default 5-minute gcTime.
    await act(async () => { vi.advanceTimersByTime(5 * 60_000 + 1) })
    vi.useRealTimers()
    view.rerender(tree(client, true))
    expect(await screen.findByTestId('update-install-request-error')).toBeTruthy()
  })
})
