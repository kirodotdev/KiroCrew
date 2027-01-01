import { afterEach, describe, expect, it, vi } from 'vitest'
import { renderHook } from '@testing-library/react'
import { rehearse, useRehearsal } from './rehearse'
import { RowMotion } from './rowMotion'

afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks() })

describe('the motion run ahead of the first press', () => {
  it('opens a card and closes it, on no page, and leaves no frame asked for', () => {
    const go = vi.spyOn(RowMotion.prototype, 'go'), asked = new Set<number>()
    let n = 0
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation(() => { asked.add(++n); return n })
    vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(h => { asked.delete(h) })
    const before = document.documentElement.outerHTML
    rehearse()
    expect(go.mock.calls.map(c => c[1]?.id ?? null)).toEqual(['a', null])
    expect(asked.size).toBe(0)
    expect(document.documentElement.outerHTML).toBe(before)
    for (const [host] of go.mock.calls) expect(host.tray.isConnected).toBe(false)
    // The close ran to its end: the card is back in its row.
    expect(go.mock.calls[0][0].order[0].parts.card.style.position).toBe('')
  })

  it('waits for an idle moment, and runs again for another card', () => {
    vi.useFakeTimers()
    const run = vi.fn(), { rerender, unmount } = renderHook(({ on, what }) => useRehearsal(on, what, run), { initialProps: { on: false, what: 'a' } })
    vi.advanceTimersByTime(3000)
    expect(run).not.toHaveBeenCalled()
    rerender({ on: true, what: 'a' })
    expect(run).not.toHaveBeenCalled()
    vi.advanceTimersByTime(3000)
    expect(run).toHaveBeenCalledTimes(1)
    rerender({ on: true, what: 'b' })
    vi.advanceTimersByTime(3000)
    expect(run).toHaveBeenCalledTimes(2)
    rerender({ on: true, what: 'c' })
    unmount()
    vi.advanceTimersByTime(3000)
    expect(run).toHaveBeenCalledTimes(2)
  })
})
