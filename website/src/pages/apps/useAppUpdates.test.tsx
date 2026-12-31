/**
 * useAppUpdates — the shared update contract (PR2 App Store split).
 *
 * LibraryPage and the Discover Updates sub-page both drive updates through
 * this one hook, so its behavior is pinned HERE, once, rather than through
 * each page's render surface:
 *
 * - recorded-source routing: a registry-sourced app navigates to the detail
 *   page (`updateApp` callback); a path-installed app syncs in place via
 *   `api.updateApp`, unless a registry row offers it a newer version (it is in
 *   `updatables`), when it navigates like the detail page's Update; an unknown
 *   name navigates (the detail page re-dispatches on the record it loads).
 * - Update All sends a path install `source: registry:<name>`, so the batch
 *   installs the version it lists instead of re-copying the folder.
 * - per-app pending state (`updatePending`) around the in-place call.
 * - Update All: SEQUENTIAL loop with `{done,total}` progress, failure
 *   aggregation into one message (a `failed_to_update` line per app, with the
 *   gateway's reason), and a per-success
 *   `announceAppsChanged` once per settled batch (and per single update).
 * - notice routing: with `setNotice` given, Update All's consent lines reach
 *   it, and failures, refused updates and refused backends stay on `setError`;
 *   every new update or batch clears both. Without it every line goes to
 *   `setError`. `trustHandoff` lists, per notice, the apps it sends to their
 *   details.
 * - re-entrance guards: `runUpdate` and a second `updateAll` are both no-ops
 *   while a batch is running.
 *
 * `i18nT` is mocked to `key {params}` so message assertions pin the KEY and
 * interpolated names, not any locale's copy.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act, waitFor } from '@testing-library/react'

const { apiUpdateApp } = vi.hoisted(() => ({ apiUpdateApp: vi.fn() }))

vi.mock('../../api/client', () => ({
  api: { updateApp: (...a: unknown[]) => apiUpdateApp(...a) },
}))

vi.mock('../../i18n/t', async importOriginal => {
  const orig = await importOriginal<typeof import('../../i18n/t')>()
  return {
    ...orig,
    i18nT: (key: string, params?: Record<string, unknown>) =>
      params ? `${key} ${JSON.stringify(params)}` : key,
  }
})

import { useAppUpdates } from './useAppUpdates'
import { announceAppsChanged as realAnnounceAppsChanged } from './useAppsData'
import type { AppsData } from './useAppsData'

/** A deferred api.updateApp call the test resolves/rejects by hand. */
type Deferred = { resolve: (value?: unknown) => void; reject: (e: Error) => void }

/** Queue every api.updateApp call as a deferred the test settles explicitly. */
function deferUpdates(): Deferred[] {
  const deferred: Deferred[] = []
  apiUpdateApp.mockImplementation(
    () => new Promise<unknown>((resolve, reject) => { deferred.push({ resolve, reject }) }),
  )
  return deferred
}

// Minimal rows: the hook reads only name/displayName plus what
// `isRegistrySourced` reads (source/origin), and `updatables` is consumed as
// a name list. Casts keep the fixtures at exactly those fields.
const pathApp = {
  name: 'notes', displayName: 'Notes', source: '/home/u/apps/notes',
  origin: 'local', enabled: true, lifecycle: 'gateway',
} as unknown as AppsData['apps'][number]
const docsApp = {
  name: 'docs', displayName: 'Docs', source: '/home/u/apps/docs',
  origin: 'local', enabled: true, lifecycle: 'gateway',
} as unknown as AppsData['apps'][number]
const registryApp = {
  name: 'radar', displayName: 'Radar',
  origin: 'registry', enabled: true, lifecycle: 'gateway',
} as unknown as AppsData['apps'][number]

function setup(over: Partial<Parameters<typeof useAppUpdates>[0]> = {}) {
  const updateAppNav = vi.fn()
  const setError = vi.fn()
  const setSuccess = vi.fn()
  const announce = vi.fn()
  const utils = renderHook(() => useAppUpdates({
    apps: [pathApp, docsApp, registryApp],
    updatables: [pathApp, docsApp] as unknown as AppsData['updatables'],
    announceAppsChanged: announce,
    updateApp: updateAppNav,
    setError,
    setSuccess,
    ...over,
  }))
  return { ...utils, updateAppNav, setError, setSuccess, announce }
}

describe('useAppUpdates — recorded-source routing (runUpdate)', () => {
  beforeEach(() => { apiUpdateApp.mockReset() })

  it('updates a path-installed app in place, with per-app pending state', async () => {
    const deferred = deferUpdates()
    const { result, announce, setSuccess, setError } = setup({ updatables: [] })

    expect(result.current.updatePending).toBeNull()
    act(() => { void result.current.runUpdate('notes') })

    // Pending is set for THIS app while the call is in flight.
    expect(result.current.updatePending).toBe('notes')
    expect(apiUpdateApp).toHaveBeenCalledExactlyOnceWith('notes')

    await act(async () => { deferred[0].resolve() })
    await waitFor(() => expect(result.current.updatePending).toBeNull())

    expect(announce).toHaveBeenCalledTimes(1)
    expect(setSuccess).toHaveBeenCalledWith(
      expect.stringContaining('pages.appsPage.synced_from_its_source_directory'),
    )
    expect(setSuccess).toHaveBeenCalledWith(expect.stringContaining('Notes'))
    // setError('') clears the notice on start; no failure message follows.
    expect(setError).toHaveBeenCalledExactlyOnceWith('')
  })

  it('opens detail instead of reporting success when an update needs consent', async () => {
    apiUpdateApp.mockResolvedValueOnce({ notice: 'session_approval_reconsent' })
    const { result, updateAppNav, setSuccess, announce } = setup({ updatables: [] })

    await act(async () => { await result.current.runUpdate('notes') })

    expect(announce).toHaveBeenCalledTimes(1)
    expect(updateAppNav).toHaveBeenCalledExactlyOnceWith('notes')
    expect(setSuccess).not.toHaveBeenCalled()
  })

  it('routes a registry-sourced app to the detail page instead of updating in place', () => {
    const { result, updateAppNav } = setup()
    act(() => { void result.current.runUpdate('radar') })
    expect(updateAppNav).toHaveBeenCalledExactlyOnceWith('radar')
    expect(apiUpdateApp).not.toHaveBeenCalled()
    expect(result.current.updatePending).toBeNull()
  })

  it('routes a path install with a pending registry update to the detail page (Update, not Sync)', () => {
    // `notes` is in `updatables`: a same-named registry row offers a newer
    // version, so the tile says Update. Update installs that version, which the
    // detail page runs (and where a local-only grant can be moved to the
    // repository); syncing the folder in place would report success while the
    // listed version never lands.
    const { result, updateAppNav } = setup()
    act(() => { void result.current.runUpdate('notes') })
    expect(updateAppNav).toHaveBeenCalledExactlyOnceWith('notes')
    expect(apiUpdateApp).not.toHaveBeenCalled()
    expect(result.current.updatePending).toBeNull()
  })

  it('rowUpdatesInPlace updates a path install from the registry where it stands', async () => {
    apiUpdateApp.mockResolvedValueOnce(undefined)
    const { result, updateAppNav, setSuccess } = setup({ rowUpdatesInPlace: true })
    await act(async () => { await result.current.runUpdate('notes') })
    expect(apiUpdateApp).toHaveBeenCalledExactlyOnceWith('notes', 'registry:notes')
    expect(updateAppNav).not.toHaveBeenCalled()
    // A registry update, so the batch wording, not the folder-sync message.
    expect(setSuccess).toHaveBeenCalledWith(expect.stringContaining('pages.appsPage.updated_app'))
  })

  it('hands a local-only trust refusal to the detail page, which can ask to trust the repository', async () => {
    const onTrustDenied = vi.fn()
    apiUpdateApp.mockRejectedValueOnce(Object.assign(new Error('trusted for its local source only'), {
      body: JSON.stringify({ code: 'app_trust_local_only', trustRepository: 'https://github.com/acme/notes' }),
    }))
    const { result, updateAppNav, setError } = setup({ rowUpdatesInPlace: true, onTrustDenied })

    await act(async () => { await result.current.runUpdate('notes') })

    expect(updateAppNav).toHaveBeenCalledExactlyOnceWith('notes')
    expect(onTrustDenied).not.toHaveBeenCalled()
    expect(setError).not.toHaveBeenCalledWith(expect.stringContaining('local source only'))
  })

  it('rowUpdatesInPlace updates a registry-sourced app where it stands (the worklist contract)', async () => {
    const deferred = deferUpdates()
    const { result, updateAppNav, setSuccess, announce } = setup({ rowUpdatesInPlace: true })

    act(() => { void result.current.runUpdate('radar') })
    // No navigation: the Updates worklist promises in-place updating next to
    // Update All, so the row's button must not hand off to the detail page.
    expect(updateAppNav).not.toHaveBeenCalled()
    expect(result.current.updatePending).toBe('radar')
    expect(apiUpdateApp).toHaveBeenCalledExactlyOnceWith('radar')

    await act(async () => { deferred[0].resolve() })
    await waitFor(() => expect(result.current.updatePending).toBeNull())
    expect(announce).toHaveBeenCalledTimes(1)
    // The batch path's own success wording, not the path-sync message.
    expect(setSuccess).toHaveBeenCalledWith(expect.stringContaining('pages.appsPage.updated_app'))
  })

  it('rowUpdatesInPlace still routes an unknown name to the detail page (no record to update)', () => {
    const { result, updateAppNav } = setup({ rowUpdatesInPlace: true })
    act(() => { void result.current.runUpdate('ghost') })
    expect(updateAppNav).toHaveBeenCalledExactlyOnceWith('ghost')
    expect(apiUpdateApp).not.toHaveBeenCalled()
  })

  it('a trust-denied in-place update hands the surface an UPDATE retry, not an error', async () => {
    const onTrustDenied = vi.fn()
    // Shape per TrustAppModal's errorCode reader: top-level string `code`.
    const trustError = Object.assign(new Error('app execution denied'), {
      code: 'app_execution_denied',
    })
    apiUpdateApp.mockRejectedValueOnce(trustError)
    const { result, setError, setSuccess, announce } = setup({
      rowUpdatesInPlace: true,
      onTrustDenied,
    })

    await act(async () => { await result.current.runUpdate('radar') })
    // Consent prompt, not an error banner.
    expect(setError).not.toHaveBeenCalledWith(expect.stringContaining('denied'))
    expect(onTrustDenied).toHaveBeenCalledTimes(1)
    const [name, retryUpdate] = onTrustDenied.mock.calls[0]
    expect(name).toBe('radar')

    // The handed retry re-runs THE UPDATE (the gate's default retry is the
    // enable action — resuming that after consent would start the app
    // instead of updating it) and rejects on failure, the shape
    // `useTrustGate` requires to report a failed post-grant retry.
    apiUpdateApp.mockResolvedValueOnce(undefined)
    await act(async () => { await retryUpdate('radar') })
    expect(apiUpdateApp).toHaveBeenLastCalledWith('radar')
    expect(announce).toHaveBeenCalled()
    expect(setSuccess).toHaveBeenCalledWith(expect.stringContaining('pages.appsPage.updated_app'))

    apiUpdateApp.mockRejectedValueOnce(new Error('boom'))
    await expect(retryUpdate('radar')).rejects.toThrow('boom')
  })

  it('the trust retry hands a local-only refusal to the detail page instead of failing', async () => {
    const onTrustDenied = vi.fn()
    apiUpdateApp.mockRejectedValueOnce(Object.assign(new Error('app execution denied'), {
      code: 'app_execution_denied',
    }))
    const { result, updateAppNav, setError, announce } = setup({ rowUpdatesInPlace: true, onTrustDenied })
    await act(async () => { await result.current.runUpdate('notes') })
    const [, retryUpdate] = onTrustDenied.mock.calls[0]

    // The grant the dialog just saved covers the folder copy only, so the
    // registry update it retries is refused as local-only. That is the next
    // consent step, offered on the detail page, not a failed retry.
    apiUpdateApp.mockRejectedValueOnce(Object.assign(new Error('trusted for its local source only'), {
      body: JSON.stringify({ code: 'app_trust_local_only', trustRepository: 'https://github.com/acme/notes' }),
    }))
    // It answers false: handed off, not completed, so nothing chosen with it is saved.
    await act(async () => { await expect(retryUpdate('notes')).resolves.toBe(false) })
    expect(apiUpdateApp).toHaveBeenLastCalledWith('notes', 'registry:notes')
    expect(updateAppNav).toHaveBeenCalledWith('notes')
    expect(announce).toHaveBeenCalled()
    expect(setError).not.toHaveBeenCalledWith(expect.stringContaining('local source'))
  })

  it('the trust retry opens detail when the update needs new consent', async () => {
    const onTrustDenied = vi.fn()
    apiUpdateApp.mockRejectedValueOnce(Object.assign(new Error('denied'), {
      code: 'app_execution_denied',
    }))
    const { result, updateAppNav, setSuccess } = setup({
      rowUpdatesInPlace: true,
      onTrustDenied,
    })

    await act(async () => { await result.current.runUpdate('radar') })
    const retryUpdate = onTrustDenied.mock.calls[0][1]
    apiUpdateApp.mockResolvedValueOnce({ notice: 'session_approval_reconsent' })
    await act(async () => { await retryUpdate('radar') })

    expect(updateAppNav).toHaveBeenCalledExactlyOnceWith('radar')
    expect(setSuccess).not.toHaveBeenCalled()
  })

  it('routes an unknown name to the detail page (no recorded source to read)', () => {
    const { result, updateAppNav } = setup()
    act(() => { void result.current.runUpdate('ghost') })
    expect(updateAppNav).toHaveBeenCalledExactlyOnceWith('ghost')
    expect(apiUpdateApp).not.toHaveBeenCalled()
  })

  it('a row update clears the consent notice too, as it clears the error notice', async () => {
    apiUpdateApp.mockResolvedValueOnce(undefined)
    const setNotice = vi.fn()
    const { result, setError, setSuccess } = setup({ updatables: [], setNotice })

    await act(async () => { await result.current.runUpdate('notes') })

    expect(setNotice.mock.calls).toEqual([['']])
    expect(setError.mock.calls).toEqual([['']])
    expect(setSuccess).toHaveBeenCalledWith(expect.stringContaining('pages.appsPage.synced_from_its_source_directory'))
  })

  it('reports a failed in-place update through setError and clears pending', async () => {
    const deferred = deferUpdates()
    const { result, setError, setSuccess, announce } = setup({ updatables: [] })

    act(() => { void result.current.runUpdate('notes') })
    await act(async () => { deferred[0].reject(new Error('boom')) })
    await waitFor(() => expect(result.current.updatePending).toBeNull())

    expect(setError).toHaveBeenLastCalledWith('boom')
    expect(setSuccess).not.toHaveBeenCalled()
    expect(announce).not.toHaveBeenCalled()
  })

  it('names the app and the way forward when its new version fails validation', async () => {
    apiUpdateApp.mockRejectedValueOnce(Object.assign(new Error('contributes.x: bad'), {
      code: 'app_update_invalid',
    }))
    const { result, setError } = setup({ updatables: [] })

    await act(async () => { await result.current.runUpdate('notes') })

    expect(setError).toHaveBeenLastCalledWith(
      'pages.appsPage.update_invalid_version {"name":"Notes"}\ncontributes.x: bad',
    )
  })
})

describe('useAppUpdates — Update All', () => {
  beforeEach(() => { apiUpdateApp.mockReset() })
  afterEach(() => { vi.restoreAllMocks() })

  it('runs sequentially with {done,total} progress and ONE trailing announce', async () => {
    const deferred = deferUpdates()
    const { result, announce, setSuccess } = setup()

    act(() => { void result.current.updateAll() })
    expect(result.current.updatingAll).toEqual({ done: 0, total: 2 })

    // SEQUENTIAL: only the first call has been made while it is unresolved.
    expect(apiUpdateApp).toHaveBeenCalledTimes(1)
    expect(apiUpdateApp).toHaveBeenNthCalledWith(1, 'notes', 'registry:notes')

    await act(async () => { deferred[0].resolve() })
    await waitFor(() => expect(result.current.updatingAll).toEqual({ done: 1, total: 2 }))
    // NO mid-batch announce: each announce invalidates ['registry'], and the
    // app shell holds an always-active observer on that key — a per-success
    // announce would turn an N-app batch into ~N catalog refetches.
    expect(announce).not.toHaveBeenCalled()
    await waitFor(() => expect(apiUpdateApp).toHaveBeenCalledTimes(2))
    expect(apiUpdateApp).toHaveBeenNthCalledWith(2, 'docs', 'registry:docs')

    await act(async () => { deferred[1].resolve() })
    await waitFor(() => expect(result.current.updatingAll).toBeNull())
    expect(announce).toHaveBeenCalledTimes(1)
    expect(setSuccess).toHaveBeenCalledWith(
      expect.stringContaining('pages.appsPage.updated_app'),
    )
  })

  it('sends the registry source for a path install only, never for a registry-sourced app', async () => {
    apiUpdateApp.mockResolvedValue(undefined)
    const { result } = setup({
      updatables: [registryApp, pathApp] as unknown as AppsData['updatables'],
    })

    await act(async () => { await result.current.updateAll() })

    // Exactly the recorded-source call for the registry app (its source already
    // is the registry), and the registry override for the path install.
    expect(apiUpdateApp.mock.calls).toEqual([['radar'], ['notes', 'registry:notes']])
  })

  it('names every app needing consent instead of navigating to the first', async () => {
    apiUpdateApp
      .mockResolvedValueOnce({ notice: 'session_approval_reconsent' })
      .mockResolvedValueOnce({ notice: 'session_approval_reconsent' })
    const { result, updateAppNav, setError, setSuccess, announce } = setup()

    await act(async () => { await result.current.updateAll() })

    expect(announce).toHaveBeenCalledTimes(1)
    const notice = setError.mock.lastCall?.[0] as string
    expect(notice).toContain('pages.appsPage.updated_needs_session_approval_consent')
    expect(notice).toContain('"name":"Notes"')
    expect(notice).toContain('"name":"Docs"')
    expect(updateAppNav).not.toHaveBeenCalled()
    expect(setSuccess).not.toHaveBeenCalled()
  })

  it('aggregates failures into one message; successes still announce', async () => {
    const deferred = deferUpdates()
    const { result, announce, setError, setSuccess } = setup()

    act(() => { void result.current.updateAll() })
    await act(async () => { deferred[0].reject(new Error('nope')) })
    await waitFor(() => expect(apiUpdateApp).toHaveBeenCalledTimes(2))
    await act(async () => { deferred[1].resolve() })
    await waitFor(() => expect(result.current.updatingAll).toBeNull())

    expect(setError).toHaveBeenLastCalledWith(
      expect.stringContaining('pages.appsPage.failed_to_update'),
    )
    expect(setError).toHaveBeenLastCalledWith(expect.stringContaining('Notes'))
    expect(setSuccess).not.toHaveBeenCalled()
    // Only the surviving app announced.
    expect(announce).toHaveBeenCalledTimes(1)
  })

  it('shows the gateway reason for each failed app, as a single update does', async () => {
    apiUpdateApp
      .mockRejectedValueOnce(new Error('clone failed'))
      .mockResolvedValueOnce(undefined)
    const { result, setError, announce } = setup()

    await act(async () => { await result.current.updateAll() })

    expect(setError).toHaveBeenLastCalledWith('pages.appsPage.failed_to_update {"names":"Notes"}\nclone failed')
    expect(announce).toHaveBeenCalledTimes(1)
  })

  it('gives each failed app its own line, and a bare line to an error with no message', async () => {
    apiUpdateApp
      .mockRejectedValueOnce(new Error('clone failed'))
      .mockRejectedValueOnce({})
    const { result, setError } = setup()

    await act(async () => { await result.current.updateAll() })

    expect(setError).toHaveBeenLastCalledWith(
      'pages.appsPage.failed_to_update {"names":"Notes"}\nclone failed\n'
      + 'pages.appsPage.failed_to_update {"names":"Docs"}',
    )
  })

  it('names an app that needs trust with its reason instead of a bare failure', async () => {
    // Shape per TrustAppModal's errorCode reader: top-level string `code`.
    const trustError = Object.assign(new Error('app execution denied'), {
      code: 'app_execution_denied',
    })
    apiUpdateApp
      .mockRejectedValueOnce(trustError)
      .mockResolvedValueOnce(undefined)
    const { result, setError, setSuccess, announce } = setup()

    await act(async () => { await result.current.updateAll() })

    const notice = setError.mock.lastCall?.[0] as string
    // The trust-blocked app must be surfaced as needing trust, NOT silently
    // dropped into the generic "failed to update" list with no reason.
    expect(notice).toContain('pages.appsPage.update_needs_trust')
    expect(notice).toContain('"name":"Notes"')
    expect(notice).not.toContain('pages.appsPage.failed_to_update')
    // The app that updated cleanly still announced.
    expect(announce).toHaveBeenCalledTimes(1)
    expect(setSuccess).not.toHaveBeenCalled()
  })

  it('names an app whose new version fails validation instead of a bare failure', async () => {
    apiUpdateApp
      .mockRejectedValueOnce(Object.assign(new Error('contributes.x: bad'), { code: 'app_update_invalid' }))
      .mockResolvedValueOnce(undefined)
    const { result, setError } = setup()

    await act(async () => { await result.current.updateAll() })

    const notice = setError.mock.lastCall?.[0] as string
    expect(notice).toContain('pages.appsPage.update_invalid_version {"name":"Notes"}\ncontributes.x: bad')
    expect(notice).not.toContain('pages.appsPage.failed_to_update')
  })

  it('separates a trust block from a real failure in the same batch', async () => {
    const trustError = Object.assign(new Error('app execution denied'), {
      code: 'app_execution_denied',
    })
    apiUpdateApp
      .mockRejectedValueOnce(trustError)
      .mockRejectedValueOnce(new Error('disk full'))
    const { result, setError } = setup()

    await act(async () => { await result.current.updateAll() })

    const notice = setError.mock.lastCall?.[0] as string
    // Notes needs trust; Docs is a genuine failure — each gets its own line.
    expect(notice).toContain('pages.appsPage.update_needs_trust')
    expect(notice).toContain('"name":"Notes"')
    expect(notice).toContain('pages.appsPage.failed_to_update')
    expect(notice).toContain('"names":"Docs"')
  })

  it('reports failures and consent together after a mixed result', async () => {
    apiUpdateApp
      .mockRejectedValueOnce(new Error('nope'))
      .mockResolvedValueOnce({ notice: 'session_approval_reconsent' })
    const { result, updateAppNav, setError, setSuccess } = setup()

    await act(async () => { await result.current.updateAll() })

    const notice = setError.mock.lastCall?.[0] as string
    expect(notice).toBe(
      'pages.appsPage.failed_to_update {"names":"Notes"}\nnope\n'
      + 'pages.appsPage.updated_needs_session_approval_consent {"name":"Docs"}',
    )
    expect(updateAppNav).not.toHaveBeenCalled()
    expect(setSuccess).not.toHaveBeenCalled()
  })

  it('names a local-only trust refusal with the trust step instead of counting it failed', async () => {
    apiUpdateApp
      .mockRejectedValueOnce(Object.assign(new Error('trusted for its local source only'), {
        body: JSON.stringify({ code: 'app_trust_local_only', trustRepository: 'https://github.com/acme/notes' }),
      }))
      .mockResolvedValueOnce(undefined)
    const { result, updateAppNav, setError, setSuccess, announce } = setup()

    await act(async () => { await result.current.updateAll() })

    // The path install was sent to the registry and met the refusal; the
    // batch kept going and updated the other app.
    expect(apiUpdateApp.mock.calls).toEqual([['notes', 'registry:notes'], ['docs', 'registry:docs']])
    expect(announce).toHaveBeenCalledTimes(1)
    const notice = setError.mock.lastCall?.[0] as string
    expect(notice).toBe('pages.appsPage.update_needs_repository_trust {"name":"Notes"}')
    expect(notice).not.toContain('pages.appsPage.failed_to_update')
    // No mid-batch hand-off to the detail page, and no success toast.
    expect(updateAppNav).not.toHaveBeenCalled()
    expect(setSuccess).not.toHaveBeenCalled()
    // The page gets the apps that notice names, keyed on its exact text, so it
    // can offer each app's details from the notice itself.
    expect(result.current.trustHandoff).toEqual([{ message: notice, apps: [{ name: 'notes', label: 'Notes', rerunUpdate: true }] }])
  })

  it('skips an app whose new version adds permissions, names it and links its update', async () => {
    apiUpdateApp
      .mockRejectedValueOnce(Object.assign(new Error('asks for more'), {
        body: JSON.stringify({ code: 'app_update_adds_permissions', version: '2.0.0', added: { permissions: { cron: true } }, consent: 'abc' }),
      }))
      .mockResolvedValueOnce(undefined)
    const { result, updateAppNav, setError } = setup()
    await act(async () => { await result.current.updateAll() })
    const notice = setError.mock.lastCall?.[0] as string
    expect(notice).toBe('components.appstore.updateAsk.skipped_in_batch {"name":"Notes"}')
    expect(updateAppNav).not.toHaveBeenCalled()
    expect(result.current.trustHandoff).toEqual([{ message: notice, apps: [{ name: 'notes', label: 'Notes', rerunUpdate: true }] }])
  })

  it.each(['app_update_adds_permissions', 'app_execution_denied'])('hands a row whose new version adds permissions to the detail page (%s)', async code => {
    apiUpdateApp.mockRejectedValueOnce(Object.assign(new Error('asks for more'), {
      body: JSON.stringify({ code, version: '2.0.0', added: { permissions: { cron: true } }, consent: 'abc' }),
    }))
    const onTrustDenied = vi.fn()
    const { result, updateAppNav, setError } = setup({ rowUpdatesInPlace: true, onTrustDenied })
    await act(async () => { await result.current.runUpdate('notes') })
    expect(updateAppNav).toHaveBeenCalledExactlyOnceWith('notes')
    expect(onTrustDenied).not.toHaveBeenCalled()
    expect(setError.mock.calls.filter(([message]) => message)).toEqual([])
  })

  it('links a chat-control consent app from its own notice without rerunning its update', async () => {
    apiUpdateApp
      .mockRejectedValueOnce(Object.assign(new Error('trusted for its local source only'), {
        body: JSON.stringify({ code: 'app_trust_local_only', trustRepository: 'https://github.com/acme/notes' }),
      }))
      .mockResolvedValueOnce({ notice: 'session_approval_reconsent' })
    const setNotice = vi.fn()
    const { result, setError } = setup({ setNotice })

    await act(async () => { await result.current.updateAll() })

    // Both lines tell the reader to open the app's details, so both apps get a
    // link, each from the notice that names it. Docs is already updated: its
    // link opens the page, not another update.
    const trustLine = 'pages.appsPage.update_needs_repository_trust {"name":"Notes"}'
    const consentLine = 'pages.appsPage.updated_needs_session_approval_consent {"name":"Docs"}'
    expect(setError).toHaveBeenLastCalledWith(trustLine)
    expect(setNotice).toHaveBeenLastCalledWith(consentLine)
    expect(result.current.trustHandoff).toEqual([
      { message: trustLine, apps: [{ name: 'notes', label: 'Notes', rerunUpdate: true }] },
      { message: consentLine, apps: [{ name: 'docs', label: 'Docs', rerunUpdate: false }] },
    ])
  })

  it('names no trust hand-off for a batch that met no local-only refusal', async () => {
    apiUpdateApp
      .mockRejectedValueOnce(Object.assign(new Error('trusted for its local source only'), {
        body: JSON.stringify({ code: 'app_trust_local_only', trustRepository: 'https://github.com/acme/notes' }),
      }))
      .mockResolvedValueOnce(undefined)
    const { result } = setup()
    await act(async () => { await result.current.updateAll() })
    expect(result.current.trustHandoff).not.toEqual([])

    // A later batch starts clean: its notice names no app needing repository trust.
    apiUpdateApp.mockRejectedValueOnce(new Error('boom')).mockResolvedValueOnce(undefined)
    await act(async () => { await result.current.updateAll() })
    expect(result.current.trustHandoff).toEqual([])
  })

  it('a failed app and a consent request land on separate notices', async () => {
    apiUpdateApp
      .mockRejectedValueOnce(new Error('disk full'))
      .mockResolvedValueOnce({ notice: 'session_approval_reconsent' })
    const setNotice = vi.fn()
    const { result, setError, setSuccess } = setup({ setNotice })

    await act(async () => { await result.current.updateAll() })

    // The red error notice carries the failure and nothing else; the consent
    // request reports an update that landed, so it goes to the other notice.
    expect(setError.mock.calls.filter(([m]) => m)).toEqual([
      ['pages.appsPage.failed_to_update {"names":"Notes"}\ndisk full'],
    ])
    expect(setNotice.mock.calls.filter(([m]) => m)).toEqual([
      ['pages.appsPage.updated_needs_session_approval_consent {"name":"Docs"}'],
    ])
    expect(setSuccess).not.toHaveBeenCalled()
  })

  it('a batch whose only outcome is a consent request raises no error at all', async () => {
    apiUpdateApp
      .mockResolvedValueOnce({ notice: 'session_approval_reconsent' })
      .mockResolvedValueOnce(undefined)
    const setNotice = vi.fn()
    const { result, setError, setSuccess } = setup({ setNotice })

    await act(async () => { await result.current.updateAll() })

    // Only the batch-start clear reaches setError; no message ever does.
    expect(setError.mock.calls).toEqual([['']])
    expect(setNotice).toHaveBeenLastCalledWith(
      'pages.appsPage.updated_needs_session_approval_consent {"name":"Notes"}',
    )
    expect(setSuccess).not.toHaveBeenCalled()
  })

  it('keeps refused updates and a refused backend on the error notice, one line each', async () => {
    apiUpdateApp
      .mockRejectedValueOnce(Object.assign(new Error('app execution denied'), { code: 'app_execution_denied' }))
      .mockRejectedValueOnce(Object.assign(new Error('trusted for its local source only'), {
        body: JSON.stringify({ code: 'app_trust_local_only', trustRepository: 'https://github.com/acme/docs' }),
      }))
      .mockResolvedValueOnce({ backend_refused: 'shell launcher on Windows' })
    const setNotice = vi.fn()
    const { result, setError, setSuccess } = setup({
      setNotice,
      updatables: [pathApp, docsApp, registryApp] as unknown as AppsData['updatables'],
    })

    await act(async () => { await result.current.updateAll() })

    // Each comes from a refused request or a backend that did not start, so
    // each is an error by where it comes from, worded as its next step.
    expect(setError).toHaveBeenLastCalledWith(
      'pages.appsPage.update_needs_trust {"name":"Notes"}\n'
      + 'pages.appsPage.update_needs_repository_trust {"name":"Docs"}\n'
      + 'pages.appsPage.backend_refused_notice {"name":"Radar","reason":"shell launcher on Windows"}',
    )
    expect(setNotice.mock.calls).toEqual([['']])
    expect(setSuccess).not.toHaveBeenCalled()
  })

  it('a clean batch clears the consent notice and shows success', async () => {
    apiUpdateApp.mockResolvedValue(undefined)
    const setNotice = vi.fn()
    const { result, setError, setSuccess } = setup({ setNotice })

    await act(async () => { await result.current.updateAll() })

    expect(setNotice.mock.calls).toEqual([['']])
    expect(setError.mock.calls).toEqual([['']])
    expect(setSuccess).toHaveBeenCalledWith(expect.stringContaining('pages.appsPage.updated_app'))
  })

  it('blocks runUpdate and a second updateAll while a batch is running', async () => {
    const deferred = deferUpdates()
    const { result, updateAppNav } = setup()

    act(() => { void result.current.updateAll() })
    expect(apiUpdateApp).toHaveBeenCalledTimes(1)

    // Neither path may start work mid-batch: no new api call, no navigation.
    act(() => { void result.current.runUpdate('notes') })
    act(() => { void result.current.runUpdate('radar') })
    act(() => { void result.current.updateAll() })
    expect(apiUpdateApp).toHaveBeenCalledTimes(1)
    expect(updateAppNav).not.toHaveBeenCalled()
    expect(result.current.updatePending).toBeNull()

    // Drain the batch so no dangling promise outlives the test.
    await act(async () => { deferred[0].resolve() })
    await waitFor(() => expect(apiUpdateApp).toHaveBeenCalledTimes(2))
    await act(async () => { deferred[1].resolve() })
    await waitFor(() => expect(result.current.updatingAll).toBeNull())
  })
})

describe('useAppUpdates — mc:apps-changed wiring', () => {
  beforeEach(() => { apiUpdateApp.mockReset() })

  it('a success dispatched through the real announceAppsChanged fires mc:apps-changed', async () => {
    const deferred = deferUpdates()
    const listener = vi.fn()
    window.addEventListener('mc:apps-changed', listener)
    try {
      const { result } = setup({ announceAppsChanged: realAnnounceAppsChanged, updatables: [] })
      act(() => { void result.current.runUpdate('notes') })
      await act(async () => { deferred[0].resolve() })
      await waitFor(() => expect(result.current.updatePending).toBeNull())
      expect(listener).toHaveBeenCalledTimes(1)
    } finally {
      window.removeEventListener('mc:apps-changed', listener)
    }
  })
})
