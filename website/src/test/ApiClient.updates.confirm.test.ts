/**
 * One confirmation for a restart that would cut running work.
 *
 * `restartGateway` is the only call that can restart the gateway: Update only
 * ARMS the update for the next start. The gateway answers a restart under running
 * work with `409 work_in_flight`; the client wrapper shows the counts once and
 * sends `force: true` only after the person says yes. These tests drive the real
 * client against a fetch double, so a surface that calls it gets the dialog
 * without carrying any of it.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { api, ApiError, __resetAuthRecoveryStateForTests } from '../api/client'
import { WorkConfirmDeclined } from '../utils/workInFlight'
import { i18nT } from '../i18n/t'
import { __resetErrorJournalForTests } from '../utils/errorReport'
import { UPDATE_RESTART_LATCH_TTL_MS, clearGatewayRestart, takeRestartKeepsTab } from '../lib/gatewayRestart'
import { confirmText, stubAppConfirm } from './appConfirmStub'

function res(status: number, body: unknown): Response {
  const text = JSON.stringify(body)
  return {
    ok: status >= 200 && status < 300,
    status,
    url: 'http://localhost:6776/api/probe',
    headers: { get: () => null },
    json: async () => JSON.parse(text),
    text: async () => text,
    clone: () => res(status, body),
  } as unknown as Response
}

const fetchMock = vi.fn()

beforeEach(() => {
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
  __resetAuthRecoveryStateForTests()
  __resetErrorJournalForTests()
  clearGatewayRestart()
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
  __resetAuthRecoveryStateForTests()
})

const posted = () => fetchMock.mock.calls.map(([url, init]) => ({
  url: url as string,
  body: (init as RequestInit | undefined)?.body ? JSON.parse(String((init as RequestInit).body)) : undefined,
}))

const WORK = { code: 'work_in_flight', busy: 3, turns: 2, quiet_remaining_secs: 0, force_available: true }

describe('restartGateway', () => {
  it('asks without force first and never confirms when nothing is running', async () => {
    const ask = stubAppConfirm(true)
    fetchMock.mockResolvedValue(res(200, { ok: true }))

    await expect(api.restartGateway()).resolves.toEqual({ ok: true })

    expect(posted()).toEqual([{ url: '/api/restart', body: { force: false } }])
    expect(ask).not.toHaveBeenCalled()
  })

  it('shows what is running once, and sends force only after the person confirms', async () => {
    const ask = stubAppConfirm(true)
    fetchMock
      .mockResolvedValueOnce(res(409, { ...WORK, error: 'busy' }))
      .mockResolvedValueOnce(res(200, { ok: true }))

    await expect(api.restartGateway()).resolves.toEqual({ ok: true })

    expect(posted()).toEqual([
      { url: '/api/restart', body: { force: false } },
      { url: '/api/restart', body: { force: true } },
    ])
    expect(ask).toHaveBeenCalledTimes(1)
    const text = confirmText(ask.mock.calls[0][0])
    expect(text).toContain(i18nT('components.updateFoundModal.work_running_title'))
    expect(text).toContain(i18nT('components.updateFoundModal.work_running_busy', { active: 3 }))
    expect(ask.mock.calls[0][0].confirmLabel).toBe(i18nT('components.updateFoundModal.restart_anyway'))
  })

  it('names the work the gateway says a restart would cut', async () => {
    const ask = stubAppConfirm(false)
    fetchMock.mockResolvedValue(res(409, {
      ...WORK,
      holders: [{ kind: 'script', name: 'nightly-sync', since_secs: 21, count: 1 }],
      holders_more: 0,
    }))

    await api.restartGateway().catch(() => undefined)

    const text = confirmText(ask.mock.calls[0][0])
    expect(text).toContain(i18nT('components.updateFoundModal.work_running_busy', { active: 3 }))
    expect(text).toContain('nightly-sync')
  })

  it('keeps the tab once across a keepTab restart, through the confirm, and never for a plain one', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-01-01T00:00:00Z'))
    stubAppConfirm(true)
    fetchMock
      .mockResolvedValueOnce(res(409, { ...WORK, error: 'busy' }))
      .mockResolvedValue(res(200, { ok: true }))

    await api.restartGateway({ keepTab: true })
    expect(takeRestartKeepsTab()).toBe(true)
    expect(takeRestartKeepsTab()).toBe(false)

    await api.restartGateway()
    expect(takeRestartKeepsTab()).toBe(false)
  })

  it('still keeps the tab when a reconnect or a long wait drops the note while the confirm is open', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-01-01T00:00:00Z'))
    stubAppConfirm(true).mockImplementation(async () => {
      vi.setSystemTime(Date.now() + UPDATE_RESTART_LATCH_TTL_MS + 1)
      clearGatewayRestart()
      return true
    })
    fetchMock
      .mockResolvedValueOnce(res(409, { ...WORK, error: 'busy' }))
      .mockResolvedValueOnce(res(200, { ok: true }))

    await api.restartGateway({ keepTab: true })

    expect(posted().map(p => p.body)).toEqual([{ force: false }, { force: true }])
    expect(takeRestartKeepsTab()).toBe(true)
  })

  it('sends nothing more when the person declines, and says it was cancelled', async () => {
    stubAppConfirm(false)
    fetchMock.mockResolvedValue(res(409, WORK))

    const err = await api.restartGateway().catch((e: unknown) => e)

    expect(err).toBeInstanceOf(WorkConfirmDeclined)
    expect(err).toBeInstanceOf(ApiError)
    expect((err as Error).message).toBe(i18nT('components.updateFoundModal.restart_cancelled'))
    expect(posted()).toEqual([{ url: '/api/restart', body: { force: false } }])
  })

  it('declines when no dialog host is mounted: the restart is not taken', async () => {
    fetchMock.mockResolvedValue(res(409, WORK))

    const err = await api.restartGateway().catch((e: unknown) => e)

    expect(err).toBeInstanceOf(WorkConfirmDeclined)
    expect(posted()).toHaveLength(1)
  })

  it('leaves every other 409 an ordinary refusal, with no dialog', async () => {
    const ask = stubAppConfirm(true)
    fetchMock.mockResolvedValue(res(409, { error: 'restart pending', code: 'restart_pending' }))

    const err = await api.restartGateway().catch((e: unknown) => e)

    expect(err).toBeInstanceOf(ApiError)
    expect(err).not.toBeInstanceOf(WorkConfirmDeclined)
    expect(ask).not.toHaveBeenCalled()
  })

  it('names the minutes owed when only a recent chat holds the restart', async () => {
    const ask = stubAppConfirm(false)
    fetchMock.mockResolvedValue(res(409, { code: 'work_in_flight', busy: 0, quiet_remaining_secs: 600 }))

    await api.restartGateway().catch(() => undefined)

    expect(confirmText(ask.mock.calls[0][0])).toContain(
      i18nT('components.updateFoundModal.work_running_quiet', { minutes: 10 }),
    )
  })
})

describe('restartGateway in the desktop app', () => {
  // The app's own stop and respawn gives the gateway a new process. The POST
  // execs it in place, which keeps the pid and which the app cannot follow.
  type Bridge = { available: () => Promise<unknown>; restart: () => Promise<unknown> }
  type Win = { gatewayRestartAPI?: Bridge }
  const win = window as unknown as Win
  const withBridge = (available: unknown, restart: unknown = 'restarting') => {
    const bridge = { available: vi.fn(async () => available), restart: vi.fn(async () => restart) }
    win.gatewayRestartAPI = bridge
    return bridge
  }
  const CLAIMED = { ok: true, status: 'claimed', claim: 'claim-1' }
  afterEach(() => { delete win.gatewayRestartAPI })

  it('claims the restart, then restarts through the app, and posts no in-place restart', async () => {
    const ask = stubAppConfirm(true)
    const bridge = withBridge(true)
    fetchMock.mockResolvedValue(res(200, CLAIMED))

    await expect(api.restartGateway()).resolves.toEqual({ ok: true, status: 'restarting' })

    // The app sends the claim with its stop, so an expired one stops nothing.
    expect(bridge.restart.mock.calls).toEqual([['claim-1']])
    expect(posted()).toEqual([{ url: '/api/restart', body: { force: false, desktop_stop: true } }])
    expect(ask).not.toHaveBeenCalled()
  })

  it('asks about running work first, and a no stops the app restart too', async () => {
    const ask = stubAppConfirm(false)
    const bridge = withBridge(true)
    fetchMock.mockResolvedValue(res(409, WORK))

    const err = await api.restartGateway().catch((e: unknown) => e)

    expect(err).toBeInstanceOf(WorkConfirmDeclined)
    expect(ask).toHaveBeenCalledTimes(1)
    expect(bridge.restart).not.toHaveBeenCalled()
    expect(posted()).toHaveLength(1)
  })

  it('claims again after Restart anyway, so a removal that began while the dialog was open refuses', async () => {
    const ask = stubAppConfirm(true)
    const bridge = withBridge(true)
    fetchMock
      .mockResolvedValueOnce(res(409, WORK))
      .mockResolvedValueOnce(res(409, { ok: false, error: 'a removal is in progress', code: 'removal_in_progress' }))

    const err = await api.restartGateway().catch((e: unknown) => e)

    expect(ask).toHaveBeenCalledTimes(1)
    expect((err as ApiError).body).toContain('removal_in_progress')
    expect(bridge.restart).not.toHaveBeenCalled()
    expect(posted().map(p => p.body)).toEqual([
      { force: false, desktop_stop: true },
      { force: true, desktop_stop: true },
    ])
  })

  it('answers an app that cannot restart now as a refusal, and gives the claim back', async () => {
    stubAppConfirm(true)
    const bridge = withBridge(true, 'unavailable')
    fetchMock.mockResolvedValueOnce(res(200, CLAIMED)).mockRejectedValueOnce(new Error('offline'))

    const err = await api.restartGateway().catch((e: unknown) => e)

    expect(err).toBeInstanceOf(ApiError)
    expect((err as ApiError).message).toBe(i18nT('pages.settings.aboutPanel.desktop_restart_unavailable'))
    expect((err as ApiError).body).toContain('desktop_restart_unavailable')
    expect(bridge.restart).toHaveBeenCalledTimes(1)
    expect(posted().map(p => p.body)).toEqual([{ force: false, desktop_stop: true }, { release: 'claim-1' }])
  })

  it.each(['removal_in_progress', 'cutover_in_progress'])(
    'passes on the gateway refusal while %s runs, and the app never stops the gateway',
    async (code) => {
      const ask = stubAppConfirm(true)
      const bridge = withBridge(true)
      const error = 'Cannot restart: that work is in progress.'
      fetchMock.mockResolvedValue(res(409, { ok: false, error, code }))

      const err = await api.restartGateway().catch((e: unknown) => e)

      expect(err).toBeInstanceOf(ApiError)
      expect(err).not.toBeInstanceOf(WorkConfirmDeclined)
      expect((err as ApiError).status).toBe(409)
      expect((err as ApiError).body).toContain(code)
      expect(bridge.restart).not.toHaveBeenCalled()
      expect(ask).not.toHaveBeenCalled()
      expect(posted()).toHaveLength(1)
    },
  )

  it('stops nothing when the claim fails: without it a removal could be cut', async () => {
    stubAppConfirm(true)
    const bridge = withBridge(true)
    fetchMock.mockResolvedValue(res(500, { error: 'boom' }))

    await expect(api.restartGateway()).rejects.toBeInstanceOf(ApiError)

    expect(bridge.restart).not.toHaveBeenCalled()
  })

  it.each([
    ['answers false', () => withBridge(false)],
    ['fails to answer', () => { win.gatewayRestartAPI = { available: async () => { throw new Error('ipc') }, restart: vi.fn() } }],
  ])('keeps the gateway restart where the app %s', async (_name, setup) => {
    stubAppConfirm(true)
    setup()
    fetchMock.mockResolvedValue(res(200, { ok: true }))

    await expect(api.restartGateway()).resolves.toEqual({ ok: true })

    expect(posted()).toEqual([{ url: '/api/restart', body: { force: false } }])
  })

  it('keeps the gateway restart for a caller that waits in this tab', async () => {
    stubAppConfirm(true)
    const bridge = withBridge(true)
    fetchMock.mockResolvedValue(res(200, { ok: true }))

    await api.restartGateway({ keepTab: true })

    expect(bridge.available).not.toHaveBeenCalled()
    expect(bridge.restart).not.toHaveBeenCalled()
    expect(posted()).toEqual([{ url: '/api/restart', body: { force: false } }])
  })
})

describe('applyUpdate', () => {
  it('arms the update for the next start and never confirms, whatever is running', async () => {
    const ask = stubAppConfirm(true)
    fetchMock.mockResolvedValue(res(202, { armed: true, version: '9.9.9' }))

    await expect(api.applyUpdate()).resolves.toEqual({ armed: true, version: '9.9.9' })

    expect(posted()).toEqual([{ url: '/api/update', body: { when: 'next-start' } }])
    expect(ask).not.toHaveBeenCalled()
  })

  it('never sends force, and never restarts on its own', async () => {
    fetchMock.mockResolvedValue(res(202, { armed: true, version: '9.9.9' }))

    await api.applyUpdate()

    expect(posted().every(p => p.url === '/api/update' && !('force' in (p.body ?? {})))).toBe(true)
  })

  it('disarms with when: cancel', async () => {
    fetchMock.mockResolvedValue(res(200, { ok: true, armed: false }))

    await expect(api.disarmUpdate()).resolves.toEqual({ ok: true, armed: false })

    expect(posted()).toEqual([{ url: '/api/update', body: { when: 'cancel' } }])
  })
})
