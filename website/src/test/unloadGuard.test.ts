/**
 * A page-close guard the desktop app can see before it quits (#59548).
 *
 * In a browser it is a plain `beforeunload` listener and nothing more. With the
 * desktop bridge it also tells the shell one yes/no for the whole window.
 */
import { describe, it, expect, vi, afterEach, onTestFinished } from 'vitest'
import { setUnloadGuard } from '../lib/unloadGuard'

const asks = () => { const e = new Event('beforeunload', { cancelable: true }); window.dispatchEvent(e); return e.defaultPrevented }
const guard = () => (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = '' }

function bridge(set: (unsaved: boolean) => void = () => {}) {
  const spy = vi.fn(set)
  ;(window as unknown as { unsavedEditAPI?: unknown }).unsavedEditAPI = { set: spy }
  onTestFinished(() => { delete (window as unknown as { unsavedEditAPI?: unknown }).unsavedEditAPI })
  return spy
}

const live: Array<(e: BeforeUnloadEvent) => void> = []
function track(fn: (e: BeforeUnloadEvent) => void) { live.push(fn); return fn }
afterEach(() => { for (const fn of live.splice(0)) setUnloadGuard(fn, false) })

describe('setUnloadGuard', () => {
  it('adds and removes the listener exactly as addEventListener would', () => {
    const add = vi.spyOn(window, 'addEventListener')
    const remove = vi.spyOn(window, 'removeEventListener')
    onTestFinished(() => { add.mockRestore(); remove.mockRestore() })
    const g = track(guard())
    setUnloadGuard(g, true)
    setUnloadGuard(g, true)
    expect(asks()).toBe(true)
    setUnloadGuard(g, false)
    setUnloadGuard(g, false)
    expect(asks()).toBe(false)
    expect(add.mock.calls.filter(([t]) => t === 'beforeunload')).toEqual([['beforeunload', g]])
    expect(remove.mock.calls.filter(([t]) => t === 'beforeunload')).toEqual([['beforeunload', g]])
  })

  it('with no bridge (a browser tab) it only guards, and never throws', () => {
    const g = track(guard())
    expect(() => setUnloadGuard(g, true)).not.toThrow()
    expect(asks()).toBe(true)
  })

  it('tells the shell one yes/no per window, on each change only', () => {
    const set = bridge()
    const a = track(guard())
    const b = track(guard())
    setUnloadGuard(a, true)
    setUnloadGuard(b, true)
    setUnloadGuard(a, false)
    expect(set.mock.calls).toEqual([[true]])
    setUnloadGuard(b, false)
    expect(set.mock.calls).toEqual([[true], [false]])
  })

  it('a guard that stays added tells only its own yes/no', () => {
    const set = bridge()
    const g = track(guard())
    setUnloadGuard(g, true, false)
    expect(asks()).toBe(true)
    expect(set).not.toHaveBeenCalled()
    setUnloadGuard(g, true, true)
    setUnloadGuard(g, true, false)
    expect(set.mock.calls).toEqual([[true], [false]])
    setUnloadGuard(g, false)
    expect(asks()).toBe(false)
  })

  it('a bridge that throws leaves the guard in place', () => {
    bridge(() => { throw new Error('refused') })
    const g = track(guard())
    expect(() => setUnloadGuard(g, true)).not.toThrow()
    expect(asks()).toBe(true)
  })
})
