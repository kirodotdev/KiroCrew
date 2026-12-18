/** A frame whose document answers the alive ping just past the deadline (a
 *  widget still computing on load, a slow phone) is re-minted, and the replaced
 *  document answers while that re-mint is in flight. That late answer must not
 *  reset the count, or the cap never binds and the frame reloads forever.
 *
 *  The fake frame answers each ping `answerAfter` ms later if the same document
 *  is still in it; `recover` re-mints after `mintMs`, then the frame loads the
 *  new url. The clock runs outside `act`, so each re-render commits before the
 *  load that follows it, as a browser navigates the frame only after the commit. */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { FRAME_ALIVE_MAX_RECOVERIES, useFrameAliveRecovery } from '../hooks/useFrameAliveRecovery'
import { FRAME_ALIVE_MESSAGE_TYPE } from '../lib/widgetSrcdoc'

function lateFrame(answerAfter: () => number | null) {
  const el = document.createElement('iframe')
  let doc = 0
  const win = {
    postMessage: () => {
      const mine = doc
      const after = answerAfter()
      if (after === null) return
      setTimeout(() => {
        if (mine !== doc) return
        window.dispatchEvent(new MessageEvent('message', { data: { type: FRAME_ALIVE_MESSAGE_TYPE }, source: win as unknown as Window }))
      }, after)
    },
  }
  Object.defineProperty(el, 'contentWindow', { configurable: true, value: win })
  const load = () => { doc += 1; el.dispatchEvent(new Event('load')) }
  return { ref: { current: el }, load }
}

/** `fails(n)`: the n-th re-mint is refused, so no new url arrives and the
 *  replaced document stays in the frame, as `useSandboxDoc` keeps it. */
function mount(answerAfter: () => number | null, mintMs: number, fails: (n: number) => boolean = () => false) {
  const f = lateFrame(answerAfter)
  let url = 1
  const recover = vi.fn(() => {
    if (fails(recover.mock.calls.length)) return
    setTimeout(() => { url += 1; hook.rerender(); f.load() }, mintMs)
  })
  const hook = renderHook(() => useFrameAliveRecovery(f.ref, `https://localhost/sandbox-doc/${url}`, true, recover))
  act(() => { f.load() })
  return { f, recover }
}

afterEach(() => { vi.useRealTimers() })

describe('useFrameAliveRecovery with answers that land after the deadline', () => {
  it.each([
    // [ms from ping to answer, ms a re-mint takes]
    [4500, 1000],
    [5000, 1500],
    [6000, 2500],
  ])('re-mints at most the cap in ten minutes for a frame answering %i ms after its load, re-mint %i ms', (after, mintMs) => {
    vi.useFakeTimers()
    const { recover } = mount(() => after, mintMs)
    vi.advanceTimersByTime(10 * 60_000)
    expect(recover).toHaveBeenCalledTimes(FRAME_ALIVE_MAX_RECOVERIES)
  })

  it('still re-mints a frame that later reloads onto a spent url, once its own document answered', () => {
    vi.useFakeTimers()
    // Late answers from every document, until a reload onto a spent url (a
    // 404 cannot answer) and every re-mint after it fails to answer too.
    let spent = false
    const { f, recover } = mount(() => (spent ? null : 5000), 1500)
    vi.advanceTimersByTime(60_000)
    expect(recover).toHaveBeenCalledTimes(FRAME_ALIVE_MAX_RECOVERIES)
    // The browser reloads the frame by itself; the spent url's 404 never answers.
    spent = true
    act(() => { f.load() })
    vi.advanceTimersByTime(60_000)
    // The landed document's answer reset the count, so the spent frame gets its
    // full set of re-mints, and no more.
    expect(recover).toHaveBeenCalledTimes(2 * FRAME_ALIVE_MAX_RECOVERIES)
  })

  it('still re-mints a frame that reloads onto a spent url after its last re-mint failed', () => {
    vi.useFakeTimers()
    let spent = false
    const { f, recover } = mount(() => (spent ? null : 5000), 1500, n => n === FRAME_ALIVE_MAX_RECOVERIES)
    vi.advanceTimersByTime(60_000)
    expect(recover).toHaveBeenCalledTimes(FRAME_ALIVE_MAX_RECOVERIES)
    // The document the failed re-mint left in place answered; the browser then
    // reloads the frame onto its spent url, whose 404 never answers.
    spent = true
    act(() => { f.load() })
    vi.advanceTimersByTime(60_000)
    expect(recover).toHaveBeenCalledTimes(2 * FRAME_ALIVE_MAX_RECOVERIES)
  })
})
