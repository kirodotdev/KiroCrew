import { describe, expect, it, vi } from 'vitest'

// The first test leaves its window.confirm spy in place on purpose. The second only
// passes when vite.config.ts's `restoreMocks` restored that spy between the two, so
// removing the shared restore fails this file. Shuffle is off so the leak always runs
// first.
describe('a spy one test leaves on window', { shuffle: false }, () => {
  const originalConfirm = window.confirm

  it('is left in place by the test that created it', () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true)

    window.confirm('Discard unsaved changes?')

    expect(confirmSpy).toHaveBeenCalledTimes(1)
  })

  it('is restored before the next test, with no calls carried over', () => {
    expect(window.confirm).toBe(originalConfirm)

    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false)

    expect(confirmSpy).not.toHaveBeenCalled()
  })
})

// The first test spies on the fake setTimeout, restores the spy, then turns fake timers
// off. The shared restore runs that spy's restore once more before the second test, and
// without integration/setup.ts putting the real setTimeout back, the second test's timer
// would never fire.
describe('a spy on a fake timer', { shuffle: false }, () => {
  it('is restored and the fake timers turned off by the test that created it', () => {
    vi.useFakeTimers()
    try {
      const setTimeoutSpy = vi.spyOn(window, 'setTimeout')

      window.setTimeout(() => undefined, 10)

      expect(setTimeoutSpy).toHaveBeenCalledTimes(1)
      setTimeoutSpy.mockRestore()
    } finally {
      vi.useRealTimers()
    }
  })

  it('leaves the next test a real setTimeout that fires', async () => {
    expect((window.setTimeout as { clock?: unknown }).clock).toBeUndefined()

    await expect(new Promise((resolve) => { window.setTimeout(() => resolve('fired'), 0) })).resolves.toBe('fired')
  })
})
