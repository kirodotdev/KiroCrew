/**
 * The model's restart watcher and in-flight sync registry are reset before every test.
 *
 * `devFleetPageModel.ts` keeps two pieces of state at module scope on purpose, so they
 * outlive the page: the restart watcher's abort controller, and the run ids whose sync
 * poll is in flight (a page that finds its run id there skips starting a second poll).
 * The model registers its reset with `lib/moduleStateReset` and `integration/setup.ts`
 * runs it before each test. The two tests run in order: the first leaves a sync run marked
 * in flight and a restart watcher waiting, the second must see neither. Neither calls
 * `__resetDevFleetModelForTests`.
 */
import { describe, it, expect, beforeAll, afterAll, vi } from 'vitest'

import { _activeSyncPolls, awaitGatewayBackGlobal } from './devFleetPageModel'

// A gateway that is up and never reports a new start id, so a watcher left running
// keeps polling its health instead of reloading the page. Each test gets its own spy,
// so a poll seen in a test came from a watcher still alive in that test.
function installHealthyGateway() {
  return vi.spyOn(globalThis, 'fetch').mockImplementation(() =>
    Promise.resolve(new Response(JSON.stringify({}), { status: 200 })))
}

describe('devFleetPageModel module state between tests', () => {
  // One fake clock for both tests, so the first test's watcher timer is still pending
  // when the second test advances the clock.
  beforeAll(() => { vi.useFakeTimers() }) // flake-ok: one fake clock spans both tests by design, restored in afterAll
  afterAll(() => {
    vi.clearAllTimers()
    vi.useRealTimers()
  })

  it('leaves a sync run marked in flight and a restart watcher waiting', () => {
    installHealthyGateway()
    _activeSyncPolls.add('run-left-behind')
    void awaitGatewayBackGlobal('start-before')
    expect(_activeSyncPolls.has('run-left-behind')).toBe(true)
  })

  it('starts the next test with no sync run in flight and the old watcher stopped', async () => {
    const health = installHealthyGateway()
    expect(_activeSyncPolls.size).toBe(0)
    // A watcher still alive reads the gateway's health after its 3 s settle delay.
    await vi.advanceTimersByTimeAsync(3000)
    expect(health).not.toHaveBeenCalled()
  })
})
