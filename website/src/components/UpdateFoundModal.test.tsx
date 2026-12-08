import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { useState, type ReactElement } from 'react'
import { screen, fireEvent, waitFor, act, within } from '@testing-library/react'

import { renderWithProviders, createTestStore } from '../test/helpers'
import { sseConnected, sseDisconnected, sseStatus, setUpdateProgress } from '../store/dashboardSlice'
import { i18nT } from '../i18n/t'
import { api, ApiError } from '../api/client'
import { copyToClipboard } from '../utils/clipboard'
import { SNOOZE_SECS } from '../utils/updateNudge'
import UpdateFoundModal from './UpdateFoundModal'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { MORE_BELOW_MASK } from './ModelEffortDropdown'
import { updateInfoQuery } from '../api/updateInfoQuery'
import type { UpdateState } from '../hooks/useUpdateSubscription'
import type { StatusData } from '../types'

vi.mock('../utils/clipboard', () => ({ copyToClipboard: vi.fn() }))

vi.mock('../api/client', () => {
  class MockApiError extends Error {}
  return {
    ApiError: MockApiError,
    api: {
      kirocrewConfig: vi.fn(),
      patchConfig: vi.fn(),
      checkUpdate: vi.fn(),
      applyUpdate: vi.fn(),
      disarmUpdate: vi.fn(),
      restartGateway: vi.fn(),
      armUpdate: vi.fn(),
      armStatus: vi.fn(),
      status: vi.fn(),
    },
  }
})

const mockedApi = vi.mocked(api)
const mockedCopyToClipboard = vi.mocked(copyToClipboard)

const found: UpdateState = { state: 'found', version: '9.9.9', notes: 'zzq release notes' }

function withNudgeConfig(record: Record<string, unknown> | undefined) {
  mockedApi.kirocrewConfig.mockResolvedValue({ dashboard: { update_nudge: record } } as never)
}

async function mount(initial?: UpdateState, store = createTestStore(), ui: ReactElement = <UpdateFoundModal />, route = '/') {
  const rendered = renderWithProviders(ui, { store, route })
  const push = async (next: UpdateState) => {
    await act(async () => { rendered.queryClient.setQueryData(['update-state'], next) })
  }
  if (initial) await push(initial)
  // Settle across several event-loop turns: the open path spans two chained
  // async hops (cache notification, then the config fetch the candidate
  // enables), each landing on its own tick. A single-tick flush samples
  // between them and lets a "stays closed" assertion pass vacuously.
  for (let i = 0; i < 8; i++) {
    await act(async () => { await new Promise(r => setTimeout(r, 10)) })
  }
  return { ...rendered, push }
}

const dialog = () => screen.queryByRole('dialog')
const byName = (key: string) => screen.getByRole('button', { name: i18nT(key) })

function gatewayStore(status: Partial<StatusData>) {
  const store = createTestStore()
  store.dispatch(sseStatus(status as StatusData))
  return store
}

const downloadBridge = vi.fn<() => Promise<unknown>>()

beforeEach(() => {
  mockedApi.kirocrewConfig.mockReset()
  mockedApi.patchConfig.mockReset()
  mockedApi.checkUpdate.mockReset()
  mockedApi.applyUpdate.mockReset()
  mockedApi.disarmUpdate.mockReset()
  mockedApi.restartGateway.mockReset()
  mockedApi.armUpdate.mockReset()
  mockedApi.armStatus.mockReset()
  mockedApi.status.mockReset()
  // The status read after an arm: pending by default, so a test that does not
  // set it sees only the status frames it dispatches itself.
  mockedApi.status.mockReturnValue(new Promise(() => {}) as never)
  mockedApi.patchConfig.mockResolvedValue({} as never)
  mockedApi.checkUpdate.mockResolvedValue({ changes: '' } as never)
  mockedApi.armUpdate.mockResolvedValue({
    ok: true, armed: true, expires_in: 600, approve_command: 'kirocrew update approve',
  } as never)
  mockedApi.armStatus.mockResolvedValue({
    armed: true, expires_in: 590, approve_command: 'kirocrew update approve',
  } as never)
  mockedCopyToClipboard.mockReset()
  mockedCopyToClipboard.mockResolvedValue(true)
  withNudgeConfig({})
  // Desktop candidacy requires a preload that can actually download.
  downloadBridge.mockReset()
  downloadBridge.mockResolvedValue(undefined)
  ;(window as unknown as { updateAPI?: object }).updateAPI = { download: downloadBridge }
})

afterEach(() => {
  delete (window as unknown as { updateAPI?: unknown }).updateAPI
})

describe('UpdateFoundModal — desktop source', () => {
  it('renders nothing without an update state', async () => {
    const { container } = await mount()
    expect(container.firstChild).toBeNull()
    expect(mockedApi.kirocrewConfig).not.toHaveBeenCalled()
  })

  it('opens on a live found payload with version and notes', async () => {
    await mount(found)
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    expect(screen.getByText('9.9.9')).toBeInTheDocument()
    expect(screen.getByText('zzq release notes')).toBeInTheDocument()
    expect(byName('components.updateFoundModal.download')).toBeInTheDocument()
  })

  it('is sized like the post-update changelog dialog: wide, viewport-capped, tall notes', async () => {
    await mount(found)
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    expect(dialog()).toHaveClass('w-full', 'max-w-3xl', 'max-h-[85vh]')
    expect(screen.getByTestId('update-found-body')).toHaveClass('overflow-y-auto', 'min-h-0')
    expect(screen.getByTestId('update-found-notes')).toHaveClass('max-h-[60vh]')
  })

  it('stays closed on Settings > About, which already shows the update', async () => {
    await mount(found, createTestStore(), <UpdateFoundModal />, '/settings/about')
    expect(dialog()).toBeNull()
  })

  it('opens a mandatory update on Settings > About despite a persisted skip', async () => {
    withNudgeConfig({ version: '8.8.8', skipped: true })
    await mount(undefined, gatewayStore({
      update_available: true, update_latest_version: '8.8.8', update_can_apply: true,
      update_required: true, update_min_version: '8.0.0',
    }), <UpdateFoundModal />, '/settings/about')
    expect(dialog()).toBeInTheDocument()
    expect(screen.getByTestId('update-required-note')).toHaveTextContent('8.0.0')
    expect(screen.queryByRole('button', { name: i18nT('components.updateFoundModal.dismiss') })).toBeNull()
    expect(byName('components.updateFoundModal.update_when_i_restart')).toBeInTheDocument()
  })

  it('never opens for a replayed payload', async () => {
    const { container } = await mount({ ...found, replayed: true })
    expect(container.firstChild).toBeNull()
    // The deterministic detector: a replayed payload is not a candidate, so
    // the nudge record must never even be consulted — a paint-timing race
    // cannot fake this the way an empty container can.
    expect(mockedApi.kirocrewConfig).not.toHaveBeenCalled()
  })

  it('never opens when the edition update widget owns the prompts', async () => {
    // The edition's own top-bar widget offers the found build itself; a
    // second offer here would contradict it. Not a candidate at all, so the
    // nudge record is never consulted, the same detector as the replay case.
    const { container } = await mount({ ...found, updatePrompts: 'edition' })
    expect(container.firstChild).toBeNull()
    expect(mockedApi.kirocrewConfig).not.toHaveBeenCalled()
  })

  it('never opens once the state moves past found/available', async () => {
    const { container } = await mount({ state: 'downloading', version: '9.9.9', percent: 10 })
    expect(container.firstChild).toBeNull()
    expect(mockedApi.kirocrewConfig).not.toHaveBeenCalled()
  })

  it('stays closed until the persisted record has loaded', async () => {
    let resolve!: (v: unknown) => void
    mockedApi.kirocrewConfig.mockReturnValue(new Promise(r => { resolve = r }) as never)
    await mount(found)
    expect(dialog()).not.toBeInTheDocument()
    await act(async () => { resolve({ dashboard: { update_nudge: {} } }) })
    await waitFor(() => expect(dialog()).toBeInTheDocument())
  })

  it('a persisted skip for this version keeps it closed', async () => {
    withNudgeConfig({ version: '9.9.9', skipped: true })
    const { container } = await mount(found)
    expect(container.firstChild).toBeNull()
  })

  it('a skip for a PREVIOUS version does not suppress the next release', async () => {
    withNudgeConfig({ version: '9.9.8', skipped: true })
    await mount(found)
    await waitFor(() => expect(dialog()).toBeInTheDocument())
  })

  it('an unexpired snooze keeps it closed', async () => {
    withNudgeConfig({ version: '9.9.9', snoozed_until: Date.now() / 1000 + 3600 })
    const { container } = await mount(found)
    expect(container.firstChild).toBeNull()
  })

  it('an expired snooze opens again', async () => {
    withNudgeConfig({ version: '9.9.9', snoozed_until: Date.now() / 1000 - 60 })
    await mount(found)
    await waitFor(() => expect(dialog()).toBeInTheDocument())
  })

  it('never opens when the preload cannot download (older-bridge skew)', async () => {
    ;(window as unknown as { updateAPI?: object }).updateAPI = {}
    const { container } = await mount(found)
    expect(container.firstChild).toBeNull()
    expect(mockedApi.kirocrewConfig).not.toHaveBeenCalled()
  })

  it('never interrupts a user who enabled background auto-download', async () => {
    ;(window as unknown as { updateAPI?: object }).updateAPI = {
      download: downloadBridge,
      getInfo: vi.fn().mockResolvedValue({ autoDownload: true }),
    }
    const { container } = await mount(found)
    // Their consent prompt is the staged-build modal at `downloaded`; a popup
    // here would ask about a download the main process has already started.
    expect(container.firstChild).toBeNull()
    expect(mockedApi.kirocrewConfig).not.toHaveBeenCalled()
  })

  it('reads the preference again once a build is found, so a change made in another window counts', async () => {
    // Read as "auto-download on" earlier; turned off in another window since.
    ;(window as unknown as { updateAPI?: object }).updateAPI = {
      download: downloadBridge,
      getInfo: vi.fn().mockResolvedValue({ autoDownload: false }),
    }
    const { queryClient, push } = await mount()
    queryClient.setQueryData(updateInfoQuery.queryKey, { autoDownload: true })
    await push(found)
    await waitFor(() => expect(dialog()).toBeInTheDocument())
  })

  it('a later find in the same window waits for its own read of the preference', async () => {
    // The popup stays mounted across polls. Found, dismissed, then the
    // preference is turned on in another window before the next poll finds a
    // build: the popup must not open on the earlier read while this one runs.
    const getInfo = vi.fn().mockResolvedValue({ autoDownload: false })
    ;(window as unknown as { updateAPI?: object }).updateAPI = { download: downloadBridge, getInfo }
    const { push } = await mount(found)
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    fireEvent.click(byName('components.updateFoundModal.remind_me_tomorrow'))
    await waitFor(() => expect(dialog()).not.toBeInTheDocument())

    let answer!: (info: { autoDownload: boolean }) => void
    getInfo.mockReturnValue(new Promise(resolve => { answer = resolve }))
    await push({ state: 'checking' })
    await push({ state: 'found', version: '9.9.10', notes: '' })
    for (let i = 0; i < 4; i++) {
      await act(async () => { await new Promise(r => setTimeout(r, 10)) })
    }
    expect(getInfo).toHaveBeenCalledTimes(2)
    expect(dialog()).toBeNull()

    await act(async () => { answer({ autoDownload: true }) })
    for (let i = 0; i < 4; i++) {
      await act(async () => { await new Promise(r => setTimeout(r, 10)) })
    }
    expect(dialog()).toBeNull()
  })

  it('a build found again opens once its own read says nothing downloads by itself', async () => {
    const getInfo = vi.fn().mockResolvedValue({ autoDownload: true })
    ;(window as unknown as { updateAPI?: object }).updateAPI = { download: downloadBridge, getInfo }
    const { push } = await mount(found)
    expect(dialog()).toBeNull()

    getInfo.mockResolvedValue({ autoDownload: false })
    await push({ state: 'found', version: '9.9.10', notes: '' })
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    expect(getInfo).toHaveBeenCalledTimes(2)
  })

  it('still asks, and says why, when the preference cannot be read', async () => {
    ;(window as unknown as { updateAPI?: object }).updateAPI = {
      download: downloadBridge,
      getInfo: vi.fn().mockRejectedValue(new Error('zzq')),
    }
    await mount(found)
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    expect(screen.getByTestId('update-found-preference-error')).toHaveTextContent(
      i18nT('pages.settings.aboutPanel.auto_download_unreadable'))
  })

  it('still asks when a later re-read fails, rather than trusting the older answer', async () => {
    const getInfo = vi.fn().mockResolvedValue({ autoDownload: true })
    ;(window as unknown as { updateAPI?: object }).updateAPI = { download: downloadBridge, getInfo }
    const { push } = await mount(found)
    expect(dialog()).toBeNull()

    getInfo.mockRejectedValue(new Error('zzq'))
    await push({ state: 'found', version: '9.9.10', notes: '' })
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    expect(screen.getByTestId('update-found-preference-error')).toHaveTextContent(
      i18nT('pages.settings.aboutPanel.auto_download_unreadable'))
  })

  it('a save failure for one version does not bypass persistence for the next', async () => {
    mockedApi.patchConfig.mockRejectedValueOnce(new Error('boom'))
    const { push } = await mount(found)
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    fireEvent.click(byName('components.updateFoundModal.skip_this_version'))
    await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument())
    // Next release arrives; its verdict must go through the PATCH again —
    // a sticky degraded mode would silently lose this choice on reload.
    await push({ state: 'found', version: '9.9.10', notes: '' })
    await waitFor(() => expect(screen.getByText(/9\.9\.10/)).toBeInTheDocument())
    fireEvent.click(byName('components.updateFoundModal.skip_this_version'))
    await waitFor(() => expect(mockedApi.patchConfig).toHaveBeenCalledTimes(2))
    expect(mockedApi.patchConfig).toHaveBeenLastCalledWith('dashboard.update_nudge',
      expect.objectContaining({ version: '9.9.10', skipped: true }))
  })

  it('dismissing one version does not consume the NEXT version\'s prompt', async () => {
    const { push } = await mount(found)
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    fireEvent.click(byName('components.updateFoundModal.remind_me_tomorrow'))
    await waitFor(() => expect(dialog()).not.toBeInTheDocument())
    await push({ state: 'found', version: '9.9.10', notes: '' })
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    expect(screen.getByText(/9\.9\.10/)).toBeInTheDocument()
  })

  it('Download asks the Electron bridge for consent and closes', async () => {
    await mount(found)
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    fireEvent.click(byName('components.updateFoundModal.download'))
    expect(downloadBridge).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(dialog()).not.toBeInTheDocument())
    // Download consent is not a snooze — nothing is persisted.
    expect(mockedApi.patchConfig).not.toHaveBeenCalled()
  })

  it('Skip this version persists ONE atomic record and closes', async () => {
    // The route merges in a skip another dashboard saved; this is what it stores.
    const stored = { version: '9.9.9', snoozed_until: 0, skipped: true, skipped_versions: ['9.9.8', '9.9.9'] }
    mockedApi.patchConfig.mockImplementation(async () => {
      // A config read after the write fails: the cache must not need one.
      mockedApi.kirocrewConfig.mockRejectedValue(new Error('offline'))
      return { dashboard: { update_nudge: stored } } as never
    })
    const { queryClient, push } = await mount(found)
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    fireEvent.click(byName('components.updateFoundModal.skip_this_version'))
    await waitFor(() => expect(dialog()).not.toBeInTheDocument())
    // Atomicity is load-bearing: one PATCH of the whole record, so neither a
    // crash between writes nor two concurrent dashboards can assemble a
    // verdict nobody expressed (e.g. an old skip attached to a new version).
    await waitFor(() => expect(mockedApi.patchConfig).toHaveBeenCalledTimes(1))
    expect(mockedApi.patchConfig).toHaveBeenCalledWith('dashboard.update_nudge', {
      version: '9.9.9', snoozed_until: 0, skipped: true,
    })
    // The cache holds the STORED record the PATCH answered with, so a later
    // candidate in this session reads the merged skips and still opens.
    await waitFor(() => expect(queryClient.getQueryData(['mc-config-update-nudge'])).toEqual(stored))
    await push({ state: 'found', version: '9.9.10', notes: '' })
    await waitFor(() => expect(dialog()).toBeInTheDocument())
  })

  it('Remind me tomorrow persists a ~24h snooze in one record and closes', async () => {
    const before = Date.now() / 1000
    await mount(found)
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    fireEvent.click(byName('components.updateFoundModal.remind_me_tomorrow'))
    await waitFor(() => expect(dialog()).not.toBeInTheDocument())
    await waitFor(() => expect(mockedApi.patchConfig).toHaveBeenCalledTimes(1))
    const [path, rec] = mockedApi.patchConfig.mock.calls[0] as [string, { version: string; snoozed_until: number; skipped: boolean }]
    expect(path).toBe('dashboard.update_nudge')
    expect(rec.version).toBe('9.9.9')
    expect(rec.skipped).toBe(false)
    expect(rec.snoozed_until).toBeGreaterThanOrEqual(before + SNOOZE_SECS - 5)
    expect(rec.snoozed_until).toBeLessThanOrEqual(Date.now() / 1000 + SNOOZE_SECS + 5)
  })

  it('the header close button snoozes rather than plain-closing', async () => {
    await mount(found)
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    fireEvent.click(byName('components.updateFoundModal.dismiss'))
    await waitFor(() => expect(dialog()).not.toBeInTheDocument())
    await waitFor(() => expect(mockedApi.patchConfig).toHaveBeenCalledWith(
      'dashboard.update_nudge', expect.objectContaining({ version: '9.9.9', skipped: false }),
    ))
  })

  it('a failed persist keeps the modal open and says so', async () => {
    mockedApi.patchConfig.mockRejectedValue(new Error('boom'))
    await mount(found)
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    fireEvent.click(byName('components.updateFoundModal.skip_this_version'))
    // Closing optimistically here would silently discard the failed write:
    // the reload re-nags a user who believes they answered.
    await waitFor(() => expect(screen.getByTestId('update-found-persist-error')).toHaveTextContent(
      i18nT('components.updateFoundModal.could_not_save_choice'),
    ))
    expect(screen.getByRole('button', {
      name: i18nT('components.askAgent.ask_the_agent'),
    })).toBeInTheDocument()
    expect(dialog()).toBeInTheDocument()
    // But a modal that can NEVER close over a persistently failing write
    // holds the whole dashboard hostage: once the user has seen the error,
    // the next dismissal closes session-only (informed, un-persisted).
    fireEvent.click(byName('components.updateFoundModal.remind_me_tomorrow'))
    await waitFor(() => expect(dialog()).not.toBeInTheDocument())
    expect(mockedApi.patchConfig).toHaveBeenCalledTimes(1)
  })

  it.each([
    { name: 'flyout', priority: ESCAPE_PRIORITY.flyout },
    { name: 'list menu', priority: ESCAPE_PRIORITY.menu },
  ])('one Escape snoozes it and leaves the $name open under it to the next press', async ({ priority }) => {
    // A lower layer open before the prompt, as the sidebar flyout or a list
    // menu registers one (#25202).
    const log: string[] = []
    function Below() {
      useEscapeLayer(true, () => { log.push('below'); return 'take' }, priority)
      return null
    }
    await mount(found, createTestStore(), <><Below /><UpdateFoundModal /></>)
    await waitFor(() => expect(dialog()).toBeInTheDocument())

    fireEvent.keyDown(document.body, { key: 'Escape' })
    await waitFor(() => expect(dialog()).not.toBeInTheDocument())
    expect(log).toEqual([])

    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(log).toEqual(['below'])
  })

  it('leaves a press from inside another dialog in front to that dialog', async () => {
    const foreign = vi.fn()
    await mount(found, createTestStore(), (
      <>
        <UpdateFoundModal />
        {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- test harness listener only */}
        <div role="dialog" aria-label="foreign" onKeyDown={e => { if (e.key === 'Escape') foreign() }}>
          <input aria-label="foreign field" />
        </div>
      </>
    ))
    await screen.findByRole('dialog', { name: i18nT('components.updateFoundModal.update_available') })
    fireEvent.keyDown(screen.getByRole('textbox', { name: 'foreign field' }), { key: 'Escape' })
    expect(foreign).toHaveBeenCalledTimes(1)
    expect(screen.getAllByRole('dialog')).toHaveLength(2)
    expect(mockedApi.patchConfig).not.toHaveBeenCalled()
  })

  it('Escape during a pending skip cannot overwrite it with a snooze', async () => {
    let resolvePatch!: (v: unknown) => void
    mockedApi.patchConfig.mockReturnValue(new Promise(r => { resolvePatch = r }) as never)
    await mount(found)
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    fireEvent.click(byName('components.updateFoundModal.skip_this_version'))
    // The skip PATCH is in flight; Escape must be a no-op, not a second
    // verdict — a snooze here would overwrite the user's stored skip.
    fireEvent.keyDown(document.body, { key: 'Escape' })
    await act(async () => { resolvePatch({}) })
    await waitFor(() => expect(dialog()).not.toBeInTheDocument())
    expect(mockedApi.patchConfig).toHaveBeenCalledTimes(1)
    expect(mockedApi.patchConfig).toHaveBeenCalledWith('dashboard.update_nudge',
      expect.objectContaining({ skipped: true }))
  })

  it('an Escape pressed the moment it appears still snoozes it', async () => {
    // An open from a default-priority update (here the hold lifting outside an
    // event) whose render runs past the scheduler's 5 ms slice lets React yield
    // before it runs passive effects, so a listener attached there would miss a
    // press in that gap. A render that outlasts the slice forces the yield.
    function SlowBody() {
      const end = performance.now() + 20
      while (performance.now() < end) { /* outlast the scheduler slice */ }
      return null
    }
    let release: () => void = () => {}
    function Host() {
      const [held, setHeld] = useState(true)
      release = () => setHeld(false)
      return <>{!held && <SlowBody />}<UpdateFoundModal held={held} /></>
    }
    const { queryClient } = await mount(found, undefined, <Host />)
    await waitFor(() => expect(queryClient.getQueryState(['mc-config-update-nudge'])?.status).toBe('success'))
    expect(dialog()).not.toBeInTheDocument()

    const g = globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
    const prior = g.IS_REACT_ACT_ENVIRONMENT
    let pressedEscape!: () => void
    const pressed = new Promise<void>(resolve => { pressedEscape = resolve })
    const watch = new MutationObserver(() => {
      const shown = document.querySelector('[role="dialog"]')
      if (!shown) return
      watch.disconnect()
      fireEvent.keyDown(shown, { key: 'Escape' })
      pressedEscape()
    })
    // Undone even when the test times out, so a failure cannot leak into the next test.
    const restore = () => { watch.disconnect(); g.IS_REACT_ACT_ENVIRONMENT = prior }
    onTestFinished(restore)
    // Let React schedule the open as it does in the app, not flush it in act().
    g.IS_REACT_ACT_ENVIRONMENT = false
    watch.observe(document.body, { childList: true, subtree: true })
    release()
    await pressed
    restore()
    await waitFor(() => expect(mockedApi.patchConfig).toHaveBeenCalledWith(
      'dashboard.update_nudge', expect.objectContaining({ version: '9.9.9', skipped: false }),
    ))
  })
})

describe('UpdateFoundModal — gateway source', () => {
  it('stays closed on Settings > About in a browser, where About shows the gateway update', async () => {
    delete (window as unknown as { updateAPI?: unknown }).updateAPI
    await mount(undefined, gatewayStore({
      update_available: true, update_latest_version: '0.4.0', update_command: 'x-update',
    }), <UpdateFoundModal />, '/settings/about')
    expect(dialog()).toBeNull()
  })

  it('opens on Settings > About in the desktop app for a gateway it does not bundle', async () => {
    // The desktop About page draws a gateway update only for a policy-governed
    // install, so an adopted or remote gateway's update keeps its popup there.
    await mount(undefined, gatewayStore({
      update_available: true, update_latest_version: '0.4.0', update_command: 'x-update',
    }), <UpdateFoundModal />, '/settings/about')
    await waitFor(() => expect(dialog()).toBeInTheDocument())
  })

  it('prints the folded display version but keys snooze/skip on the raw stamp', async () => {
    // A promoted stable candidate: the popup's text must show the clean
    // release, while the persisted per-version verdict keys on the raw stamp
    // (folding the key would make dismissing `0.4.0` swallow the next
    // release's rc candidate too).
    mockedApi.checkUpdate.mockResolvedValue({ changes: '' } as never)
    let resolvePatch: (v: unknown) => void = () => {}
    mockedApi.patchConfig.mockReturnValue(new Promise(r => { resolvePatch = r }) as never)
    await mount(undefined, gatewayStore({
      update_available: true, update_latest_version: '0.4.0rc14',
      update_latest_version_display: '0.4.0', update_command: 'x-update',
    }))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    expect(screen.getByText('0.4.0')).toBeInTheDocument()
    expect(screen.queryByText('0.4.0rc14')).not.toBeInTheDocument()
    fireEvent.click(byName('components.updateFoundModal.skip_this_version'))
    await waitFor(() => expect(mockedApi.patchConfig).toHaveBeenCalledTimes(1))
    expect(mockedApi.patchConfig).toHaveBeenCalledWith('dashboard.update_nudge',
      expect.objectContaining({ version: '0.4.0rc14', skipped: true }))
    await act(async () => { resolvePatch({}) })
  })

  it('falls back to the raw version when an older gateway sends no display field', async () => {
    mockedApi.checkUpdate.mockResolvedValue({ changes: '' } as never)
    await mount(undefined, gatewayStore({
      update_available: true, update_latest_version: '0.4.0rc14', update_command: 'x-update',
    }))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    expect(screen.getByText('0.4.0rc14')).toBeInTheDocument()
  })

  it('names no version when a behind-only checkout reports the running one', async () => {
    // A git checkout behind its upstream at the same version string: the
    // candidate is the build already running, so "0.13.0 is available" lies.
    await mount(undefined, gatewayStore({
      version: '0.13.0', update_available: true, update_latest_version: '0.13.0',
      update_latest_version_display: '0.13.0', update_can_apply: true, update_commits_behind: 3,
    }))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    expect(screen.getByText(i18nT('pages.settings.aboutPanel.a_newer_version_is_available'))).toBeInTheDocument()
    expect(screen.queryByText('0.13.0')).not.toBeInTheDocument()
  })

  it('opens with Update when I restart when the gateway can apply in-process', async () => {
    mockedApi.checkUpdate.mockResolvedValue({ changes: 'zzq gw notes' } as never)
    await mount(undefined, gatewayStore({
      update_available: true, update_latest_version: '8.8.8', update_can_apply: true,
    }))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    expect(screen.getByText('8.8.8')).toBeInTheDocument()
    expect(byName('components.updateFoundModal.update_when_i_restart')).toBeInTheDocument()
    await waitFor(() => expect(screen.getByText('zzq gw notes')).toBeInTheDocument())
  })

  it('Update when I restart ARMS the update and says nothing restarts now', async () => {
    mockedApi.applyUpdate.mockResolvedValue({ armed: true, version: '8.8.8' } as never)
    await mount(undefined, gatewayStore({
      update_available: true, update_latest_version: '8.8.8', update_can_apply: true,
    }))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    fireEvent.click(byName('components.updateFoundModal.update_when_i_restart'))
    await waitFor(() => expect(mockedApi.applyUpdate).toHaveBeenCalledTimes(1))
    expect(mockedApi.restartGateway).not.toHaveBeenCalled()
    expect(screen.queryByText(i18nT('components.updateFoundModal.updating_and_restarting'))).toBeNull()
  })

  it('shows the armed state once the arm is answered, before any status push', async () => {
    const status = { update_available: true, update_latest_version: '8.8.8', update_can_apply: true }
    mockedApi.applyUpdate.mockResolvedValue({ ok: true, armed: true, version: '8.8.8' } as never)
    const store = gatewayStore(status)
    await mount(undefined, store)
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    fireEvent.click(byName('components.updateFoundModal.update_when_i_restart'))
    // No status frame is dispatched here: the arm's own answer flips the popup.
    await waitFor(() => expect(byName('components.updateFoundModal.restart_to_update')).toBeInTheDocument())
    expect(screen.queryByRole('button', { name: i18nT('components.updateFoundModal.update_when_i_restart') })).toBeNull()
    expect(screen.getByText(i18nT('components.updateFoundModal.update_armed_note'))).toBeInTheDocument()
    // Recorded in the status store, the one source the popup reads.
    expect(store.getState().dashboard.status?.update_armed_version).toBe('8.8.8')
    expect(mockedApi.status).not.toHaveBeenCalled()
    expect(mockedApi.applyUpdate).toHaveBeenCalledTimes(1)
    expect(mockedApi.restartGateway).not.toHaveBeenCalled()
  })

  it('a click right after the arm turns the button into Restart does not restart; one after the guard does', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    // Runs even when the test times out inside a waitFor, unlike a finally.
    onTestFinished(() => { vi.useRealTimers() })
    const status = { update_available: true, update_latest_version: '8.8.8', update_can_apply: true }
    mockedApi.applyUpdate.mockResolvedValue({ ok: true, armed: true, version: '8.8.8' } as never)
    mockedApi.restartGateway.mockReturnValue(new Promise(() => {}) as never)
    await mount(undefined, gatewayStore(status))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    fireEvent.click(byName('components.updateFoundModal.update_when_i_restart'))
    await waitFor(() => expect(byName('components.updateFoundModal.restart_to_update')).toBeInTheDocument())
    // The second click of a double click.
    fireEvent.click(byName('components.updateFoundModal.restart_to_update'))
    expect(mockedApi.restartGateway).not.toHaveBeenCalled()
    await act(async () => { vi.advanceTimersByTime(1_001) })
    await waitFor(() => expect(byName('components.updateFoundModal.restart_to_update')).not.toBeDisabled())
    fireEvent.click(byName('components.updateFoundModal.restart_to_update'))
    await waitFor(() => expect(mockedApi.restartGateway).toHaveBeenCalledTimes(1))
    expect(mockedApi.applyUpdate).toHaveBeenCalledTimes(1)
  })

  it('an arm answer that does not say armed leaves the status store alone', async () => {
    const status = { update_available: true, update_latest_version: '8.8.8', update_can_apply: true }
    mockedApi.applyUpdate.mockResolvedValue({ ok: true } as never)
    const store = gatewayStore(status)
    const before = store.getState().dashboard.status
    await mount(undefined, store)
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    fireEvent.click(byName('components.updateFoundModal.update_when_i_restart'))
    await waitFor(() => expect(mockedApi.applyUpdate).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(byName('components.updateFoundModal.update_when_i_restart')).not.toBeDisabled())
    expect(store.getState().dashboard.status).toBe(before)
    // The next status push still brings the arm.
    act(() => { store.dispatch(sseStatus({ ...status, update_armed_version: '8.8.8' } as StatusData)) })
    await waitFor(() => expect(byName('components.updateFoundModal.restart_to_update')).toBeInTheDocument())
  })

  it('a late arm answer does not show the arm again after a newer frame showed it cancelled', async () => {
    let resolveArm: (v: unknown) => void = () => {}
    mockedApi.applyUpdate.mockReturnValue(new Promise(r => { resolveArm = r }) as never)
    mockedApi.disarmUpdate.mockResolvedValue({ armed: false } as never)
    const status = { update_available: true, update_latest_version: '8.8.8', update_can_apply: true }
    const store = gatewayStore(status)
    await mount(undefined, store)
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    fireEvent.click(byName('components.updateFoundModal.update_when_i_restart'))
    await waitFor(() => expect(mockedApi.applyUpdate).toHaveBeenCalledTimes(1))
    act(() => { store.dispatch(sseStatus({ ...status, update_armed_version: '8.8.8' } as StatusData)) })
    fireEvent.click(await screen.findByTestId('update-cancel-armed'))
    await waitFor(() => expect(mockedApi.disarmUpdate).toHaveBeenCalledTimes(1))
    act(() => { store.dispatch(sseStatus({ ...status } as StatusData)) })
    await act(async () => { resolveArm({ ok: true, armed: true, version: '8.8.8' }) })
    await waitFor(() => expect(byName('components.updateFoundModal.update_when_i_restart')).toBeInTheDocument())
    expect(store.getState().dashboard.status?.update_armed_version).toBeFalsy()
    expect(screen.queryByTestId('update-cancel-armed')).toBeNull()
    expect(screen.queryByRole('button', { name: i18nT('components.updateFoundModal.restart_to_update') })).toBeNull()
  })

  it('an arm response that lands after the status frame reports it armed leaves the modal usable', async () => {
    let resolveArm: (v: unknown) => void = () => {}
    mockedApi.applyUpdate.mockReturnValue(new Promise(r => { resolveArm = r }) as never)
    const status = { update_available: true, update_latest_version: '8.8.8', update_can_apply: true }
    const store = gatewayStore(status)
    await mount(undefined, store)
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    fireEvent.click(byName('components.updateFoundModal.update_when_i_restart'))
    await waitFor(() => expect(mockedApi.applyUpdate).toHaveBeenCalledTimes(1))
    act(() => { store.dispatch(sseStatus({ ...status, update_armed_version: '8.8.8' } as StatusData)) })
    vi.useFakeTimers({ shouldAdvanceTime: true })
    onTestFinished(() => { vi.useRealTimers() })
    await act(async () => { resolveArm({ armed: true, version: '8.8.8' }) })
    expect(mockedApi.restartGateway).not.toHaveBeenCalled()
    expect(screen.queryByText(i18nT('components.updateFoundModal.updating_and_restarting'))).toBeNull()
    // The answer landed after the push flipped the button, so the second click
    // of a double click could still reach it: the restart guard holds it first.
    const restart = byName('components.updateFoundModal.restart_to_update')
    expect(restart).toBeDisabled()
    fireEvent.click(restart)
    expect(mockedApi.restartGateway).not.toHaveBeenCalled()
    // Once the guard ends the modal is usable: Restart is enabled again.
    await act(async () => { vi.advanceTimersByTime(1_001) })
    await waitFor(() => expect(byName('components.updateFoundModal.restart_to_update')).not.toBeDisabled())
  })

  it('an armed update offers the restart and the way back, not another install', async () => {
    await mount(undefined, gatewayStore({
      update_available: true, update_latest_version: '8.8.8', update_can_apply: true,
      update_armed_version: '8.8.8',
    }))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    expect(byName('components.updateFoundModal.restart_to_update')).toBeInTheDocument()
    expect(screen.getByText(i18nT('components.updateFoundModal.update_armed_note'))).toBeInTheDocument()
    mockedApi.disarmUpdate.mockResolvedValue({ armed: false } as never)
    fireEvent.click(screen.getByTestId('update-cancel-armed'))
    await waitFor(() => expect(mockedApi.disarmUpdate).toHaveBeenCalledTimes(1))
  })

  it('says so when taking the armed update back fails', async () => {
    await mount(undefined, gatewayStore({
      update_available: true, update_latest_version: '8.8.8', update_can_apply: true,
      update_armed_version: '8.8.8',
    }))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    mockedApi.disarmUpdate.mockRejectedValue(new Error('nope'))
    fireEvent.click(screen.getByTestId('update-cancel-armed'))
    await waitFor(() => expect(screen.getByTestId('update-cancel-armed-error').textContent)
      .toContain(i18nT('components.updateFoundModal.cancel_update_failed')))
  })

  it('shows why the last boot-time apply failed', async () => {
    await mount(undefined, gatewayStore({
      update_available: true, update_latest_version: '8.8.8', update_can_apply: true,
      pending_apply_error: 'zzq installer said no',
    }))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    expect(screen.getByTestId('update-apply-error-note').textContent).toContain('zzq installer said no')
  })

  it('a command provider offers "Don\'t remind me" in place of Skip this version', async () => {
    await mount(undefined, gatewayStore({
      update_available: true, update_latest_version: '8.8.8', update_can_apply: true,
      update_managed_by: 'command',
    }))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    expect(screen.getByRole('button', {
      name: i18nT('components.updateFoundModal.dont_remind_me_about_version', { version: '8.8.8' }),
    })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: i18nT('components.updateFoundModal.skip_this_version') })).toBeNull()
  })

  it('a declined restart confirmation is a quiet cancel, with no error shown', async () => {
    const { WorkConfirmDeclined } = await import('../utils/workInFlight')
    mockedApi.restartGateway.mockRejectedValue(new WorkConfirmDeclined('Restart cancelled.'))
    await mount(undefined, gatewayStore({
      update_available: true, update_latest_version: '8.8.8', update_can_apply: true,
      update_restart_ready: true,
    }))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    fireEvent.click(byName('components.updateFoundModal.restart_to_update'))
    await waitFor(() => expect(mockedApi.restartGateway).toHaveBeenCalledTimes(1))
    expect(screen.queryByText('Restart cancelled.')).toBeNull()
    expect(byName('components.updateFoundModal.restart_to_update')).not.toBeDisabled()
  })

  it('an update already installed beside the running one offers the restart, not another install', async () => {
    mockedApi.restartGateway.mockResolvedValue({} as never)
    await mount(undefined, gatewayStore({
      update_available: true, update_latest_version: '8.8.8', update_can_apply: true,
      update_restart_ready: true, update_restart_ready_version: '8.8.8', update_restart_ready_reason: 'staged',
    }))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    expect(screen.getByTestId('update-restart-ready-note')).toHaveTextContent(
      i18nT('components.updateFoundModal.update_installed_restart_note'),
    )
    expect(screen.queryByRole('button', { name: i18nT('components.updateFoundModal.update_when_i_restart') })).toBeNull()

    // Nothing to wait for yet, so Space offers no game.
    act(() => { window.dispatchEvent(new KeyboardEvent('keydown', { key: ' ', bubbles: true, cancelable: true })) })
    expect(screen.queryByTestId('wait-game')).toBeNull()

    fireEvent.click(byName('components.updateFoundModal.restart_to_update'))

    await waitFor(() => expect(mockedApi.restartGateway).toHaveBeenCalledTimes(1))
    expect(mockedApi.applyUpdate).not.toHaveBeenCalled()
    await waitFor(() => expect(
      screen.getByText(i18nT('components.updateFoundModal.updating_and_restarting')),
    ).toBeInTheDocument())
    // The restart wait offers the laundry game below its line (after 30 s, or on Space). Space is pressed where
    // focus really is, inside the dialog, whose key isolation must not hide it.
    const focused = dialog().contains(document.activeElement) ? document.activeElement! : dialog()
    act(() => { focused.dispatchEvent(new KeyboardEvent('keydown', { key: ' ', bubbles: true, cancelable: true })) })
    expect(within(dialog()).getByTestId('wait-game')).toBeInTheDocument()
  })

  it('fades the dialog body\'s bottom edge while its content runs past the capped dialog, and not when it fits', async () => {
    const mask = MORE_BELOW_MASK.split(' ')[0]
    const stub = (hidden: number) => {
      vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(200)
      vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(function (this: HTMLElement) { return 200 + (this.dataset.testid === 'update-found-body' ? hidden : 0) })
    }
    onTestFinished(() => { vi.restoreAllMocks() })
    stub(120)
    await mount(undefined, gatewayStore({ update_available: true, update_latest_version: '8.8.8', update_can_apply: true, update_restart_ready: true }))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    fireEvent.scroll(screen.getByTestId('update-found-body')) // the scroll listener re-measures, as the observer's first delivery does
    expect(screen.getByTestId('update-found-body').className).toContain(mask)
  })

  it('leaves the dialog body unfaded when its content fits', async () => {
    onTestFinished(() => { vi.restoreAllMocks() })
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(200)
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockReturnValue(200)
    await mount(undefined, gatewayStore({ update_available: true, update_latest_version: '8.8.8', update_can_apply: true, update_restart_ready: true }))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    fireEvent.scroll(screen.getByTestId('update-found-body'))
    expect(screen.getByTestId('update-found-body').className).not.toContain(MORE_BELOW_MASK.split(' ')[0])
  })

  it('a staged older version leaves a newer offer installable', async () => {
    mockedApi.applyUpdate.mockResolvedValue({ armed: true, version: '8.8.9' } as never)
    await mount(undefined, gatewayStore({
      update_available: true, update_latest_version: '8.8.9', update_can_apply: true,
      update_restart_ready: true, update_restart_ready_version: '8.8.8', update_restart_ready_reason: 'staged',
    }))
    await waitFor(() => expect(dialog()).toBeInTheDocument())

    expect(byName('components.updateFoundModal.update_when_i_restart')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: i18nT('components.updateFoundModal.restart_to_update') })).toBeNull()
    expect(screen.queryByTestId('update-restart-ready-note')).toBeNull()

    fireEvent.click(byName('components.updateFoundModal.update_when_i_restart'))

    await waitFor(() => expect(mockedApi.applyUpdate).toHaveBeenCalledTimes(1))
    expect(mockedApi.restartGateway).not.toHaveBeenCalled()
  })

  it('a staged version newer than the offer leaves the offer installable', async () => {
    // Every writer of the note records the version that was on offer, so a staged
    // version newer than the offer was staged from another lane: insider 0.14.1rc2
    // staged, then Stable picked with its feed at 0.14.0rc5. A restart would start
    // the insider build instead of installing Stable.
    mockedApi.applyUpdate.mockResolvedValue({ armed: true, version: '0.14.0rc5' } as never)
    await mount(undefined, gatewayStore({
      update_available: true, update_latest_version: '0.14.0rc5', update_can_apply: true,
      update_channel: 'stable', update_channel_move_pending: false,
      update_restart_ready: true, update_restart_ready_version: '0.14.1rc2', update_restart_ready_reason: 'staged',
    }))
    await waitFor(() => expect(dialog()).toBeInTheDocument())

    expect(byName('components.updateFoundModal.update_when_i_restart')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: i18nT('components.updateFoundModal.restart_to_update') })).toBeNull()
    expect(screen.queryByTestId('update-restart-ready-note')).toBeNull()
  })

  it('a restart-ready note without a version still offers the restart', async () => {
    mockedApi.restartGateway.mockResolvedValue({} as never)
    await mount(undefined, gatewayStore({
      update_available: true, update_latest_version: '8.8.8', update_can_apply: false,
      update_can_arm: true, update_restart_ready: true, update_restart_ready_reason: 'assets_gone',
    }))
    await waitFor(() => expect(dialog()).toBeInTheDocument())

    expect(byName('components.updateFoundModal.restart_to_update')).toBeInTheDocument()
  })

  const restartReadyStatus: Partial<StatusData> = {
    update_available: true, update_latest_version: '8.8.8', update_can_apply: true,
    update_restart_ready: true,
  }

  it('a restart request lost in transit while the gateway is still connected ends as failed at once', async () => {
    // The gateway answers a Restart before it restarts, so a dropped request
    // with the dashboard socket still up means no restart is coming.
    mockedApi.restartGateway.mockRejectedValue(new TypeError('fetch failed'))
    const store = gatewayStore(restartReadyStatus)
    store.dispatch(sseConnected())
    await mount(undefined, store)
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    fireEvent.click(byName('components.updateFoundModal.restart_to_update'))
    expect(await screen.findByTestId('update-found-action-error'))
      .toHaveTextContent(i18nT('components.updateFoundModal.update_failed'))
    expect(screen.queryByText(i18nT('components.updateFoundModal.updating_and_restarting'))).toBeNull()
    expect(byName('components.updateFoundModal.restart_to_update')).toBeEnabled()
    expect(byName('components.updateFoundModal.dismiss')).toBeEnabled()
    expect(byName('components.updateFoundModal.skip_this_version')).toBeEnabled()
    expect(byName('components.updateFoundModal.remind_me_tomorrow')).toBeEnabled()
    fireEvent.keyDown(document.body, { key: 'Escape' })
    await waitFor(() => expect(dialog()).not.toBeInTheDocument())
  })

  it('reads the connection when the restart request fails, not when it was sent', async () => {
    // Connected at the click, dropped before the request fails: the restart
    // the person asked for, so the popup stays on restarting.
    let rejectRestart!: (e: unknown) => void
    mockedApi.restartGateway.mockReturnValue(new Promise((_, reject) => { rejectRestart = reject }) as never)
    const store = gatewayStore(restartReadyStatus)
    store.dispatch(sseConnected())
    await mount(undefined, store)
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    fireEvent.click(byName('components.updateFoundModal.restart_to_update'))
    await waitFor(() => expect(mockedApi.restartGateway).toHaveBeenCalledTimes(1))
    act(() => { store.dispatch(sseDisconnected(null)) })
    await act(async () => { rejectRestart(new TypeError('fetch failed')) })
    await waitFor(() => expect(
      screen.getByText(i18nT('components.updateFoundModal.updating_and_restarting')),
    ).toBeInTheDocument())
    expect(screen.queryByTestId('update-found-action-error')).toBeNull()
    expect(byName('components.updateFoundModal.dismiss')).toBeDisabled()
  })

  it('a restart request that fails once the socket has dropped stays on restarting', async () => {
    // The gateway went down under the request: the restart the person asked for.
    mockedApi.restartGateway.mockRejectedValue(new TypeError('fetch failed'))
    await mount(undefined, gatewayStore(restartReadyStatus))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    fireEvent.click(byName('components.updateFoundModal.restart_to_update'))
    await waitFor(() => expect(
      screen.getByText(i18nT('components.updateFoundModal.updating_and_restarting')),
    ).toBeInTheDocument())
    expect(screen.queryByTestId('update-found-action-error')).toBeNull()
  })

  it('an unrelated progress event before any apply here leaves the modal alone', async () => {
    const store = gatewayStore({
      update_available: true, update_latest_version: '8.8.8', update_can_apply: true,
    })
    await mount(undefined, store)
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    act(() => { store.dispatch(setUpdateProgress({ step: 'failed', detail: 'zzq other panel' })) })
    expect(screen.queryByText('zzq other panel')).toBeNull()
  })

  it('a real server rejection surfaces its message', async () => {
    mockedApi.applyUpdate.mockRejectedValue(new ApiError('zzq dirty tree'))
    await mount(undefined, gatewayStore({
      update_available: true, update_latest_version: '8.8.8', update_can_apply: true,
    }))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    fireEvent.click(byName('components.updateFoundModal.update_when_i_restart'))
    await waitFor(() => expect(screen.getByText('zzq dirty tree')).toBeInTheDocument())
  })

  it('a transport failure while arming ends the attempt and leaves Dismiss usable', async () => {
    mockedApi.applyUpdate.mockRejectedValue(new TypeError('fetch failed'))
    await mount(undefined, gatewayStore({
      update_available: true, update_latest_version: '8.8.8', update_can_apply: true,
    }))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    const arm = byName('components.updateFoundModal.update_when_i_restart')
    fireEvent.click(arm)
    await waitFor(() => expect(mockedApi.applyUpdate).toHaveBeenCalledTimes(1))
    expect(await screen.findByTestId('update-found-action-error'))
      .toHaveTextContent(i18nT('components.updateFoundModal.update_failed'))
    expect(byName('components.updateFoundModal.update_when_i_restart')).toBeEnabled()
    expect(byName('components.updateFoundModal.dismiss')).toBeEnabled()
  })

  it('an armable managed install prepares the host approval command, never the installer', async () => {
    await mount(undefined, gatewayStore({
      update_available: true, update_latest_version: '8.8.8',
      update_can_apply: false, update_can_arm: true,
      update_command: 'curl -fsSL zzq.sh | sh',
    }))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    const action = screen.getByTestId('in-app-update-action')
    expect(action).toHaveTextContent(/update to v8\.8\.8/i)
    expect(screen.queryByText('curl -fsSL zzq.sh | sh')).not.toBeInTheDocument()

    fireEvent.click(action)

    await waitFor(() => expect(mockedApi.armUpdate).toHaveBeenCalledTimes(1))
    expect(await screen.findByTestId('approve-command'))
      .toHaveTextContent('kirocrew update approve')
    expect(screen.getByTestId('in-app-update-action')).toBe(action)
    expect(action).toHaveTextContent(/copy command/i)
    expect(screen.getByTestId('in-app-update-armed')).toHaveTextContent(/gateway host/i)
    // One line, the command and Copy: no countdown.
    expect(screen.queryByTestId('arm-countdown')).not.toBeInTheDocument()
    expect(screen.queryByText('curl -fsSL zzq.sh | sh')).not.toBeInTheDocument()
  })

  it('an armable update is the title and one button: no body sentence, the hint in an info button', async () => {
    await mount(undefined, gatewayStore({
      update_available: true, update_latest_version: '8.8.8',
      update_can_apply: false, update_can_arm: true,
    }))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    expect(screen.getByTestId('in-app-update-action')).toHaveTextContent(/update to v8\.8\.8/i)
    expect(dialog()!).not.toHaveTextContent(/is available\./i)
    const hint = i18nT('components.updateFoundModal.you_can_update_anytime_from_settings_about')
    // Not shown in the body, but reachable from the keyboard as the info button's description.
    expect(screen.queryByText(hint)).not.toBeInTheDocument()
    const info = byName('components.infoTip.more_information')
    fireEvent.focus(info)
    expect(screen.getByRole('tooltip')).toHaveTextContent(hint)
    expect(info).toHaveAccessibleDescription(hint)
    // Skip and Remind me tomorrow stay.
    expect(screen.getByRole('button', { name: i18nT('components.updateFoundModal.skip_this_version') })).toBeInTheDocument()
    expect(byName('components.updateFoundModal.remind_me_tomorrow')).toBeInTheDocument()
  })

  it('an arm failure renders the shared error notice with agent hand-off', async () => {
    mockedApi.armUpdate.mockRejectedValue(new ApiError('zzq arm refused'))
    await mount(undefined, gatewayStore({
      update_available: true, update_latest_version: '8.8.8',
      update_can_apply: false, update_can_arm: true,
      update_command: 'curl -fsSL zzq.sh | sh',
    }))
    await waitFor(() => expect(dialog()).toBeInTheDocument())

    fireEvent.click(screen.getByTestId('in-app-update-action'))

    const notice = await screen.findByTestId('arm-error')
    expect(notice).toHaveAttribute('role', 'alert')
    expect(notice).toHaveTextContent('zzq arm refused')
    expect(within(notice).getByRole('button', {
      name: i18nT('components.askAgent.ask_the_agent'),
    })).toBeInTheDocument()
  })

  it('a failed clipboard write never reports Copied and offers agent hand-off', async () => {
    mockedCopyToClipboard.mockResolvedValue(false)
    await mount(undefined, gatewayStore({
      update_available: true, update_latest_version: '8.8.8',
      update_can_apply: false, update_can_arm: true,
      update_command: 'curl -fsSL zzq.sh | sh',
    }))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    const action = screen.getByTestId('in-app-update-action')
    fireEvent.click(action)
    await screen.findByTestId('approve-command')

    fireEvent.click(action)

    await waitFor(() => expect(mockedCopyToClipboard).toHaveBeenCalledWith(
      'kirocrew update approve',
    ))
    expect(action).not.toHaveTextContent(i18nT('pages.settings.aboutPanel.copied'))
    const notice = await screen.findByTestId('arm-copy-error')
    expect(notice).toHaveAttribute('role', 'alert')
    expect(within(notice).getByRole('button', {
      name: i18nT('components.askAgent.ask_the_agent'),
    })).toBeInTheDocument()
  })

  it('a non-armable install retains the copyable installer fallback', async () => {
    await mount(undefined, gatewayStore({
      update_available: true, update_latest_version: '8.8.8',
      update_can_apply: false, update_can_arm: false,
      update_command: 'curl -fsSL zzq.sh | sh',
    }))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    expect(screen.getByTestId('update-found-command')).toHaveTextContent('curl -fsSL zzq.sh | sh')
    expect(mockedApi.armUpdate).not.toHaveBeenCalled()
  })

  it('the desktop candidate is skipped when a policy provider governs a bundled install', async () => {
    // When the provider can apply (non-Windows), the Electron auto-updater
    // stands down; no desktop candidate is offered.
    const store = gatewayStore({
      update_bundled_by_app: true,
      update_managed_by: 'command',
      update_can_apply: true,
    } as Partial<StatusData>)
    withNudgeConfig({})
    const { container } = await mount(found, store)
    // With the desktop candidate suppressed, the modal must not open.
    expect(container.firstChild).toBeNull()
    expect(mockedApi.kirocrewConfig).not.toHaveBeenCalled()
  })

  it('an install with no affordance is never interrupted', async () => {
    const { container } = await mount(undefined, gatewayStore({
      update_available: true, update_latest_version: '8.8.8',
      update_can_apply: false, update_command: '',
    }))
    expect(container.firstChild).toBeNull()
  })

  it('a null verdict never opens it', async () => {
    const { container } = await mount(undefined, gatewayStore({
      update_available: null, update_latest_version: '8.8.8', update_can_apply: true,
    }))
    expect(container.firstChild).toBeNull()
  })
})

describe('UpdateFoundModal — mandatory update (update_required)', () => {
  const requiredStatus = {
    update_available: true as const,
    update_latest_version: '8.8.8',
    update_can_apply: true,
    update_required: true,
    update_min_version: '8.0.0',
    // The feed floor alone: only a desktop build below it may be closed, and
    // this offer is the gateway's own, so every case here stays locked.
    update_required_by_policy: false,
  }

  it('opens past a persisted skip and drops every dismissal affordance', async () => {
    // A skip verdict for this very version must not hold: no snooze/skip can
    // apply to a mandatory update.
    withNudgeConfig({ version: '8.8.8', skipped: true })
    await mount(undefined, gatewayStore(requiredStatus))
    await waitFor(() => expect(dialog()).toBeInTheDocument())

    expect(screen.getByTestId('update-required-note')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: i18nT('components.updateFoundModal.dismiss') }))
      .not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: i18nT('components.updateFoundModal.remind_me_tomorrow') }))
      .not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: i18nT('components.updateFoundModal.skip_this_version') }))
      .not.toBeInTheDocument()
    // The primary action survives — a forced prompt with no way forward would
    // just be a lock screen.
    expect(byName('components.updateFoundModal.update_when_i_restart')).toBeInTheDocument()
  })

  it('a required apply failure keeps the enforcement overlay visible', async () => {
    mockedApi.applyUpdate.mockRejectedValue(new ApiError('zzq apply refused'))
    await mount(undefined, gatewayStore(requiredStatus))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    fireEvent.click(byName('components.updateFoundModal.update_when_i_restart'))

    const notice = await screen.findByTestId('update-found-action-error')
    expect(within(notice).queryByRole('button', {
      name: i18nT('components.askAgent.ask_the_agent'),
    })).not.toBeInTheDocument()
    expect(dialog()).toBeInTheDocument()
  })

  it('neither Escape nor a backdrop click closes it', async () => {
    await mount(undefined, gatewayStore(requiredStatus))
    await waitFor(() => expect(dialog()).toBeInTheDocument())

    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(dialog()).toBeInTheDocument()
    fireEvent.click(screen.getByRole('presentation'))
    expect(dialog()).toBeInTheDocument()
    // Nothing was persisted either: a forced prompt must not write snooze
    // records the next (voluntary) prompt would then honour.
    expect(mockedApi.patchConfig).not.toHaveBeenCalled()
  })

  it('a required armable offer armed for the next start turns into its restart, never a dead end', async () => {
    // A managed venv on the stable link: the arm installs at the next start and
    // answers `armed`. The dialog cannot be dismissed, so it must offer the restart.
    mockedApi.armUpdate.mockResolvedValue({ ok: true, status: 'armed', version: '8.8.8' } as never)
    mockedApi.restartGateway.mockResolvedValue({} as never)
    const status = { ...requiredStatus, update_can_apply: false, update_can_arm: true } as StatusData
    const store = gatewayStore(status)
    await mount(undefined, store)
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    fireEvent.click(screen.getByTestId('in-app-update-action'))
    await waitFor(() => expect(mockedApi.armUpdate).toHaveBeenCalledTimes(1))
    act(() => { store.dispatch(sseStatus({ ...status, update_armed_version: '8.8.8' } as StatusData)) })

    const restart = await screen.findByRole('button', { name: i18nT('components.updateFoundModal.restart_to_update') })
    expect(screen.getByText(i18nT('components.updateFoundModal.update_armed_note'))).toBeInTheDocument()
    fireEvent.click(restart)
    await waitFor(() => expect(mockedApi.restartGateway).toHaveBeenCalledTimes(1))
  })

  it('an armable offer whose arm names another version keeps its Update', async () => {
    await mount(undefined, gatewayStore({
      ...requiredStatus, update_can_apply: false, update_can_arm: true, update_armed_version: '8.8.7',
    }))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    expect(screen.getByTestId('in-app-update-action')).toHaveTextContent(/update to v8\.8\.8/i)
    expect(screen.queryByRole('button', { name: i18nT('components.updateFoundModal.restart_to_update') }))
      .not.toBeInTheDocument()
  })

  it('names the floor that made the update mandatory', async () => {
    await mount(undefined, gatewayStore(requiredStatus))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    expect(screen.getByTestId('update-required-note').textContent).toContain('8.0.0')
  })

  it('required without a candidate version never opens (nothing to offer)', async () => {
    const { container } = await mount(undefined, gatewayStore({
      update_available: false, update_latest_version: '', update_required: true,
      update_min_version: '8.0.0',
    }))
    expect(container.firstChild).toBeNull()
  })
})

describe('UpdateFoundModal — a container below the minimum version', () => {
  // A container's gateway defers its check: the status frame carries the
  // verdict and the image it confirmed can be pulled, never an update on offer.
  const pull = 'docker pull ghcr.io/kirodotdev/kirocrew:8.1.0'
  const containerBelowFloor = {
    update_available: null, update_latest_version: '', update_managed_by: 'container',
    update_required: true, update_min_version: '8.0.0',
    update_image_version: '8.1.0', update_image_command: pull,
  }

  it('docker below the floor shows the locked prompt with the image to pull', async () => {
    await mount(undefined, gatewayStore(containerBelowFloor))
    await waitFor(() => expect(dialog()).toBeInTheDocument())

    expect(dialog()).toHaveAccessibleName(i18nT('components.updateFoundModal.update_required'))
    expect(screen.getByText('8.1.0')).toBeInTheDocument()
    expect(screen.getByTestId('update-required-note').textContent).toContain('8.0.0')
    expect(screen.getByTestId('update-found-image-note')).toHaveTextContent(
      i18nT('components.updateFoundModal.this_container_pull_then_recreate'),
    )
    expect(screen.getByTestId('update-found-command')).toHaveTextContent(pull)
    // Locked: no close, no snooze, no skip.
    expect(screen.queryByRole('button', { name: i18nT('components.updateFoundModal.dismiss') })).toBeNull()
    expect(screen.queryByRole('button', { name: i18nT('components.updateFoundModal.remind_me_tomorrow') })).toBeNull()
    expect(screen.queryByRole('button', { name: i18nT('components.updateFoundModal.skip_this_version') })).toBeNull()

    fireEvent.click(byName('components.updateFoundModal.copy_command'))
    await waitFor(() => expect(mockedCopyToClipboard).toHaveBeenCalledWith(pull))
    // The status frame names the image, and it has no notes: nothing is fetched.
    expect(mockedApi.checkUpdate).not.toHaveBeenCalled()
  })

  it('a required container image takes priority over a desktop update that reaches the floor', async () => {
    ;(window as unknown as { updateAPI?: object }).updateAPI = {
      download: downloadBridge,
      getInfo: vi.fn().mockResolvedValue({ autoDownload: false }),
    }
    await mount(found, gatewayStore(containerBelowFloor))

    expect(dialog()).toHaveAccessibleName(i18nT('components.updateFoundModal.update_required'))
    expect(screen.getByTestId('update-found-command')).toHaveTextContent(pull)
    expect(screen.getByTestId('update-found-image-note')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: i18nT('components.updateFoundModal.download') })).toBeNull()
  })

  it('docker below the floor with no image to pull stays closed', async () => {
    const { container } = await mount(undefined, gatewayStore({
      ...containerBelowFloor, update_image_version: '', update_image_command: '',
    }))
    expect(container.firstChild).toBeNull()
  })

  it('docker below a floor its newest image does not reach stays closed', async () => {
    // A policy minimum can sit above everything published: pulling 8.1.0
    // would not end the prompt, so no prompt that cannot be closed opens.
    const { container } = await mount(undefined, gatewayStore({
      ...containerBelowFloor, update_min_version: '8.2.0',
    }))
    expect(container.firstChild).toBeNull()
  })

  it('a container at or above the floor is not prompted for its newer image', async () => {
    const { container } = await mount(undefined, gatewayStore({
      ...containerBelowFloor, update_required: false, update_min_version: '',
    }))
    expect(container.firstChild).toBeNull()
  })
})

describe('UpdateFoundModal — a desktop build against the minimum version', () => {
  // The desktop app's own feed names the build; the gateway names the floor.
  const floor = { update_required: true, update_min_version: '9.0.0' }
  // The app's own bundled gateway, the one the feed-floor exemption is for.
  const feedFloor = { ...floor, update_required_by_policy: false, update_bundled_by_app: true }
  const expectLocked = async () => {
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    expect(dialog()).toHaveAccessibleName(i18nT('components.updateFoundModal.update_required'))
    expect(screen.queryByRole('button', { name: i18nT('components.updateFoundModal.dismiss') })).toBeNull()
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(dialog()).toBeInTheDocument()
  }

  it('feed floor only: a desktop build that reaches it cannot be dismissed', async () => {
    await mount({ ...found, version: '9.9.9' }, gatewayStore(feedFloor))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    expect(dialog()).toHaveAccessibleName(i18nT('components.updateFoundModal.update_required'))
    expect(screen.getByTestId('update-required-note').textContent).toContain('9.0.0')
    expect(screen.queryByRole('button', { name: i18nT('components.updateFoundModal.dismiss') })).toBeNull()
    expect(byName('components.updateFoundModal.download')).toBeInTheDocument()
  })

  it('a promoted stable build with an insider stamp reaches its own floor', async () => {
    // Promotion never re-stamps: on the stable lane 9.0.0-insider.13 IS 9.0.0.
    ;(window as unknown as { updateAPI?: object }).updateAPI = {
      download: downloadBridge,
      getInfo: vi.fn().mockResolvedValue({ autoDownload: false, channel: 'stable' }),
    }
    await mount({ ...found, version: '9.0.0-insider.13' }, gatewayStore(feedFloor))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    expect(dialog()).toHaveAccessibleName(i18nT('components.updateFoundModal.update_required'))
    expect(screen.queryByRole('button', { name: i18nT('components.updateFoundModal.dismiss') })).toBeNull()
  })

  // One frame for both cases, which is the point: it says the policy floor
  // binds, not which floor it shows. Policy only: policy 9.0.0. Both floors:
  // policy 8.5.0 and feed 9.0.0 (the one shown), with 8.9.0 between them.
  it('policy floor binds, alone or beside a higher feed floor with the offer between them: a desktop build below the shown floor stays locked', async () => {
    await mount({ ...found, version: '8.9.0' }, gatewayStore({ ...floor, update_required_by_policy: true, update_bundled_by_app: true }))
    await expectLocked()
  })

  it('feed floor only, on a gateway the app does not bundle: a desktop build below it stays locked', async () => {
    // A desktop window attached to a cli.sh or forwarded gateway: the app's
    // build cannot update that gateway, so its floor locks as on main.
    await mount({ ...found, version: '8.9.0' }, gatewayStore({
      ...feedFloor, update_bundled_by_app: false,
      update_available: true, update_latest_version: '9.1.0', update_command: 'kirocrew update',
    }))
    await expectLocked()
  })

  it('a gateway that does not say which floor binds stays locked', async () => {
    await mount({ ...found, version: '8.9.0' }, gatewayStore({ ...floor, update_bundled_by_app: true }))
    await expectLocked()
  })

  it('feed floor only: a desktop build still below it stays an ordinary prompt', async () => {
    // The app's feed lags the feed that declared the floor: installing 8.9.0
    // would leave the install below 9.0.0, so the prompt can be closed.
    await mount({ ...found, version: '8.9.0' }, gatewayStore(feedFloor))
    await waitFor(() => expect(dialog()).toBeInTheDocument())
    expect(dialog()).toHaveAccessibleName(i18nT('components.updateFoundModal.update_available'))
    expect(screen.queryByTestId('update-required-note')).toBeNull()
    expect(byName('components.updateFoundModal.dismiss')).toBeInTheDocument()
    expect(byName('components.updateFoundModal.remind_me_tomorrow')).toBeInTheDocument()
  })
})
