/**
 * The teardown entry point of integration/setup.ts's timer wrappers (see
 * lottieTeardownGuard.test.ts for why they exist).
 *
 * `settleDOMTasksBeforeMockShutdown` arms teardown mode, after which the
 * wrappers cancel every timer registered in this file. That is the behaviour
 * under test, and it would break any case that ran after it, so this file holds
 * this one case and nothing else.
 */
import { describe, it, expect, vi } from 'vitest'
import { setTimeout as nextTimer } from 'node:timers/promises'
import { settleDOMTasksBeforeMockShutdown } from '../../integration/setup'

describe('lottie-web teardown mode', () => {
  it('drains owned DOM tasks before teardown and cancels late timers', async () => {
    const order: string[] = []
    await settleDOMTasksBeforeMockShutdown({
      waitUntilComplete: async () => { order.push('dom-drained') },
    })
    expect(order).toEqual(['dom-drained'])
    // Shared setup also runs in explicit jsdom suites, where window.happyDOM is
    // absent. That environment still arms timer teardown and must not fail.
    await expect(settleDOMTasksBeforeMockShutdown(undefined)).resolves.toBeUndefined()

    const straggler = vi.fn(() => document.readyState)
    setTimeout(straggler, 0)
    setInterval(straggler, 0)
    await nextTimer(0)
    expect(straggler).not.toHaveBeenCalled()
    // The file's own afterAll calls the drain again -- both operations are
    // idempotent, and the real happy-dom queue is already empty here.
  })
})
