/**
 * The desktop relay Crew window (electron/relay-crew-window.js) against the
 * Crew page's real retry pace during a relay outage (api/transportHealth.ts):
 * while the relay answers `crew_not_connected`, the page holds its reads and
 * lets one out per shared retry round (2 s, 4 s ... 60 s apart, never under
 * `Retry-After`), and that read is whichever GET goes out first after the
 * retry time: the /api/status probe, or the shell's 30 s approvals poll
 * (shell/nav/railBadges.ts). Every request the page sends is handed to the
 * window's network hook with the relay's answer, and the test counts the
 * window's unreachable reports (each one puts up the "currently unavailable"
 * notice, electron/relay-crew-open.js).
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createRequire } from 'node:module'
import { act, renderHook } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClientProvider } from '@tanstack/react-query'
import type { RootState } from '../store'
import { createTestStore } from './helpers'
import { useDashboardHealthProbe } from '../hooks/useDashboardHealthProbe'
import { useGlobalApprovalCount } from '../shell/nav/railBadges'
import { newQueryClient } from '../api/queryClient'

const requireCjs = createRequire(import.meta.url)
const { openRelayCrewWindow } = requireCjs('../../electron/relay-crew-window.js')
const { HOST_GONE_AFTER_MS } = requireCjs('../../electron/relay-crew-reachability.js')
const { ENDPOINT, DOMAIN, CREW_URL, ORIGIN, TOKEN, fakeDeps } = requireCjs('../../electron/test/relay-crew-window-test-helpers.js')

type Answer = { status: number; body: string; headers: Record<string, string> }
const OK: Answer = { status: 200, body: '[]', headers: { 'content-type': 'application/json' } }
// The relay's answer for a Crew it holds no host connection for, with and
// without a `Retry-After`.
const HOST_GONE: Answer = {
  status: 503,
  body: '{"reason":"crew_not_connected"}',
  headers: { 'content-type': 'application/json', 'x-kiro-relay-error': 'crew_not_connected' },
}
const HOST_GONE_RETRY_AFTER: Answer = { ...HOST_GONE, headers: { ...HOST_GONE.headers, 'retry-after': '5' } }

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

/** Open the window and run the page with the host up, then gone for `goneMs`,
 *  then (with `upAgainMs`) answering again for that long. `jitter` is the
 *  page's retry jitter (`Math.random`). */
async function hostGoesAway({ phaseMs = 0, goneMs, upAgainMs = 0, answer = HOST_GONE, withShellPoll = true, jitter = 0 }: {
  phaseMs?: number; goneMs: number; upAgainMs?: number; answer?: Answer; withShellPoll?: boolean; jitter?: number
}) {
  vi.spyOn(Math, 'random').mockReturnValue(jitter)
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-12-15T12:00:00Z'))
  const f = fakeDeps()
  f.deps.now = () => Date.now()
  const win = openRelayCrewWindow({ endpointId: ENDPOINT, crewUrl: CREW_URL, relayDomain: DOMAIN, title: 'Team Crew', getToken: () => TOKEN }, f.deps)
  const unreachable: number[] = []
  let goneAt = 0
  win.onUnreachable(() => unreachable.push(Date.now() - goneAt))
  let current = OK
  const paths: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    const a = current
    if (a !== OK) paths.push(url)
    // What main's network hook sees for this request (Electron's header shape).
    const responseHeaders = Object.fromEntries(Object.entries(a.headers).map(([k, v]) => [k, [v]]))
    f.ses.completedRule.listener({ url: `${ORIGIN}${url}`, resourceType: 'xhr', statusCode: a.status, responseHeaders, fromCache: false })
    return new Response(a.body, { status: a.status, headers: a.headers })
  }))
  const store = createTestStore({ dashboard: { status: { platform: 'linux' }, connected: true, slots: [], slotsLoaded: true } as unknown as RootState['dashboard'] })
  const qc = newQueryClient()
  const useProbeOnly = () => { useDashboardHealthProbe(() => {}) }
  const useProbeAndShellPoll = () => { useDashboardHealthProbe(() => {}); useGlobalApprovalCount() }
  const { rerender, unmount } = renderHook(withShellPoll ? useProbeAndShellPoll : useProbeOnly, {
    wrapper: ({ children }) => <QueryClientProvider client={qc}><Provider store={store}>{children}</Provider></QueryClientProvider>,
  })
  await act(async () => { await vi.advanceTimersByTimeAsync(30_000 + phaseMs) })
  // The host's gateway stops: the relay closes the socket 4404 and answers every request itself.
  current = answer
  goneAt = Date.now()
  act(() => { store.dispatch({ type: 'dashboard/sseDisconnected' }) })
  rerender()
  await act(async () => { await vi.advanceTimersByTimeAsync(goneMs) })
  if (upAgainMs > 0) {
    current = OK
    await act(async () => { await vi.advanceTimersByTimeAsync(upAgainMs) })
  }
  unmount()
  qc.clear()
  win.close()
  return { unreachable, paths }
}

// Where in the shell poll's 30 s cycle the host goes away, the relay's two
// answers, and both ends of the page's retry jitter.
const PHASES_MS = [0, 1_000, 2_000, 4_000, 7_000, 10_000, 13_000, 17_000, 21_000, 25_000]
const ANSWERS = [['without', HOST_GONE], ['with', HOST_GONE_RETRY_AFTER]] as const
const CASES = PHASES_MS.flatMap((phaseMs) => ANSWERS.flatMap(([name, answer]) => [0, 0.999].map((jitter) => [phaseMs, name, jitter, answer] as const)))

describe('relay Crew window: a gone host behind the page\'s shared retry wait', () => {
  it.each(CASES)('is reported once, after the short bound, when it goes %i ms into the shell poll\'s cycle (%s Retry-After, jitter %s)', async (phaseMs, _name, jitter, answer) => {
    const { unreachable, paths } = await hostGoesAway({ phaseMs, goneMs: 5 * 60_000, answer, jitter })
    expect(paths).toContain('/api/approvals')
    expect(unreachable.length).toBe(1)
    expect(unreachable[0]).toBeGreaterThanOrEqual(HOST_GONE_AFTER_MS)
    expect(unreachable[0]).toBeLessThan(HOST_GONE_AFTER_MS + 10_000)
  })

  it('stays reported once over 15 minutes, never twice', async () => {
    const { unreachable } = await hostGoesAway({ goneMs: 15 * 60_000 })
    expect(unreachable.length).toBe(1)
  })

  it.each(ANSWERS)('with the status probe alone (no other read), is reported as before (%s Retry-After)', async (_name, answer) => {
    const { unreachable, paths } = await hostGoesAway({ goneMs: 5 * 60_000, answer, withShellPoll: false })
    expect(new Set(paths)).toEqual(new Set(['/api/status']))
    expect(unreachable.length).toBe(1)
    expect(unreachable[0]).toBeLessThan(HOST_GONE_AFTER_MS + 10_000)
  })

  it.each([2_000, 20_000, 29_000])('is not reported when the host answers again %i ms after it went', async (goneMs) => {
    const { unreachable, paths } = await hostGoesAway({ goneMs, upAgainMs: 5 * 60_000 })
    expect(paths.length).toBeGreaterThan(0)
    expect(unreachable).toEqual([])
  })
})
