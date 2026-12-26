/**
 * The one system notification of a request nobody watched: what it is told of, when it is
 * held back, that it is one, and that it says nothing of the request.
 */
import { act, renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { NOTIFICATION_DND_KEY } from '../../hooks/useNotificationDnd'
import { i18nT } from '../../i18n/t'
import { RUN_NOTICE_MS, RUN_NOTICE_TAG, useRunNotice, type RunNoticeInputs } from './useRunNotice'

const RUNS: RunNoticeInputs = { live: true, waits: false, unread: null }
const over = (unread: RunNoticeInputs['unread']): RunNoticeInputs => ({ live: false, waits: false, unread })
const posted: { title: string; options: NotificationOptions; onclick: (() => void) | null }[] = []
const api = { appInFront: vi.fn(async () => false), showPanel: vi.fn() }
const requestPermission = vi.fn()

function install(permission: NotificationPermission = 'granted') {
  class Shown {
    static permission = permission
    static requestPermission = requestPermission
    onclick: (() => void) | null = null
    constructor(public title: string, public options: NotificationOptions) { posted.push(this) }
  }
  vi.stubGlobal('Notification', Shown)
}

beforeEach(() => {
  posted.length = 0
  api.appInFront.mockReset().mockResolvedValue(false)
  api.showPanel.mockReset()
  requestPermission.mockReset()
  window.desktopAgentAPI = api as unknown as DesktopAgentAPI
  vi.useFakeTimers()
  install()
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  delete window.desktopAgentAPI
})

function notices(client = new QueryClient()) {
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
  const { rerender } = renderHook((props: RunNoticeInputs) => useRunNotice(props), { wrapper, initialProps: RUNS })
  const pass = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
  return { pass, to: async (next: RunNoticeInputs) => { rerender(next); await pass(0) } }
}
const bodies = () => posted.map(note => note.options.body)

describe('useRunNotice', () => {
  it.each([
    ['done', 'desktopAgent.panel.notice_done'],
    ['not-done', 'desktopAgent.panel.notice_not_done'],
    ['needs-you', 'desktopAgent.panel.notice_needs_you'],
  ] as const)('tells once of a long request that ended %s, and a click brings the panel up', async (ending, key) => {
    const run = notices()
    await run.pass(RUN_NOTICE_MS)
    await run.to(over(ending))
    await run.to(over(ending))
    await run.pass(60_000)
    expect(posted).toHaveLength(1)
    expect(posted[0].title).toBe(i18nT('desktopAgent.ask'))
    expect(posted[0].options).toEqual({ body: i18nT(key), tag: RUN_NOTICE_TAG, silent: true })
    posted[0].onclick?.()
    expect(api.showPanel).toHaveBeenCalledTimes(1)
  })

  it('says nothing of a short request, the person\'s own Stop, or one they saw end', async () => {
    const run = notices()
    await run.pass(RUN_NOTICE_MS - 1)
    await run.to(over('done'))
    await run.pass(60_000)
    await run.to(RUNS)
    await run.pass(60_000)
    await run.to(over('stopped'))
    await run.to(RUNS)
    await run.pass(60_000)
    await run.to(over(null))
    expect(posted).toHaveLength(0)
  })

  it('says nothing while a window of the app is in front, or without the permission, and never asks for it', async () => {
    api.appInFront.mockResolvedValue(true)
    const run = notices()
    await run.pass(RUN_NOTICE_MS)
    await run.to(over('done'))
    install('default')
    api.appInFront.mockResolvedValue(false)
    await run.to(RUNS)
    await run.pass(RUN_NOTICE_MS)
    await run.to(over('done'))
    expect(posted).toHaveLength(0)
    expect(requestPermission).not.toHaveBeenCalled()
  })

  it('a card is told of once the request has gone on long enough, and not one answered before', async () => {
    const run = notices()
    await run.pass(5_000)
    await run.to({ ...RUNS, waits: true })
    await run.pass(10_000)
    await run.to(RUNS)
    await run.pass(60_000)
    expect(posted).toHaveLength(0)
    await run.to({ ...RUNS, waits: true })
    await run.pass(1)
    await run.pass(60_000)
    // Nobody answered, and the run ended: its later word takes the place of the first.
    await run.to(over('not-done'))
    expect(bodies()).toEqual([i18nT('desktopAgent.panel.notice_needs_you'), i18nT('desktopAgent.panel.notice_not_done')])
    expect(new Set(posted.map(note => note.options.tag))).toEqual(new Set([RUN_NOTICE_TAG]))
  })

  it('a question that ended the turn needs the person: it is not done', async () => {
    const run = notices()
    await run.pass(RUN_NOTICE_MS)
    await run.to({ live: false, waits: true, unread: 'done' })
    expect(bodies()).toEqual([i18nT('desktopAgent.panel.notice_needs_you')])
  })

  it('Do Not Disturb holds back only done', async () => {
    const client = new QueryClient()
    client.setQueryData(NOTIFICATION_DND_KEY, { until: null, manual: true })
    const run = notices(client)
    await run.pass(RUN_NOTICE_MS)
    await run.to(over('done'))
    await run.to(RUNS)
    await run.pass(RUN_NOTICE_MS)
    await run.to({ ...RUNS, waits: true })
    expect(bodies()).toEqual([i18nT('desktopAgent.panel.notice_needs_you')])
  })

  it('an app from before the two calls tells by this window alone', async () => {
    window.desktopAgentAPI = {} as DesktopAgentAPI
    const keys = vi.spyOn(document, 'hasFocus').mockReturnValue(true)
    const run = notices()
    await run.pass(RUN_NOTICE_MS)
    await run.to(over('done'))
    expect(posted).toHaveLength(0)
    keys.mockReturnValue(false)
    await run.to(RUNS)
    await run.pass(RUN_NOTICE_MS)
    await run.to(over('done'))
    posted[0].onclick?.()
    expect(posted).toHaveLength(1)
    keys.mockRestore()
  })
})
