import { existsSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it, vi } from 'vitest'
import { act, render, renderHook } from '@testing-library/react'
import { createElement } from 'react'
import actWarningBaseline from './act-warning-baseline.json'
import {
  LISTENER_CARRYOVER_FILES,
  STORAGE_CARRYOVER_FILES,
  actScopeOpen,
  isActWarning,
  listenerTracker,
  unmountWhatATimedOutTestRenders,
} from './setup'
import { createListenerTracker, isTestFrame } from './windowListenerGuard'

// Self-tests for the determinism pieces of integration/setup.ts.

describe('the act() warning guard', () => {
  it('never throws on an argument String() cannot convert', () => {
    const revoked = Proxy.revocable({}, {})
    revoked.revoke()
    const hostile = {
      toString() {
        throw new Error('no string form')
      },
    }
    expect(() => isActWarning([Object.create(null), revoked.proxy, hostile])).not.toThrow()
    expect(() => console.error('x', Object.create(null))).not.toThrow()
  })

  it('recognises the warning by a string argument only', () => {
    const warning = 'Warning: An update to %s inside a test was not wrapped in act(...).'
    expect(isActWarning([warning, 'Probe'])).toBe(true)
    expect(isActWarning([new Error('not wrapped in act(')])).toBe(false)
  })
})

describe('the shrink-only lists', () => {
  it('keeps the act baseline sorted, unique, existing and no longer than its census', () => {
    expect([...actWarningBaseline].sort()).toEqual(actWarningBaseline)
    expect(new Set(actWarningBaseline).size).toBe(actWarningBaseline.length)
    expect(actWarningBaseline.length).toBeLessThanOrEqual(475)
    for (const file of actWarningBaseline) expect(existsSync(resolve(process.cwd(), file)), file).toBe(true)
  })

  it('keeps the storage carry-over list at its one file', () => {
    expect(STORAGE_CARRYOVER_FILES.size).toBeLessThanOrEqual(1)
  })

  it('keeps the listener carry-over list empty', () => {
    expect(LISTENER_CARRYOVER_FILES.size).toBe(0)
  })
})

describe('the window and document listener tracker', () => {
  const listener = () => {}
  const tracked = () => {
    const target = new EventTarget()
    return { target, tracker: createListenerTracker({ target }) }
  }

  it('hands back a listener added and not removed, and none for a removed one', () => {
    const { target, tracker } = tracked()
    tracker.start()
    target.addEventListener('left', listener)
    target.addEventListener('removed', listener, true)
    target.removeEventListener('removed', listener, { capture: true })
    expect(tracker.finish().map((l) => l.type)).toEqual(['left'])
  })

  it('counts a fired once and an aborted signal as removed, and a capture mismatch as not', () => {
    const { target, tracker } = tracked()
    const signal = new AbortController()
    tracker.start()
    target.addEventListener('once', listener, { once: true })
    target.addEventListener('signal', listener, { signal: signal.signal })
    target.addEventListener('capture', listener, true)
    target.removeEventListener('capture', listener)
    target.dispatchEvent(new Event('once'))
    signal.abort()
    expect(tracker.finish().map((l) => l.type)).toEqual(['capture'])
  })

  it('records nothing outside a test, and remove() takes a left listener off its target', () => {
    const { target, tracker } = tracked()
    const calls = vi.fn()
    target.addEventListener('before', calls)
    tracker.start()
    target.addEventListener('during', calls)
    const [left] = tracker.finish()
    expect(left.type).toBe('during')
    tracker.remove(left)
    target.dispatchEvent(new Event('during'))
    target.dispatchEvent(new Event('before'))
    expect(calls).toHaveBeenCalledTimes(1)
  })

  it('owns a frame in a test file or a script a test ran, not one in src, setup or a library', () => {
    expect(isTestFrame('mount (/r/website/src/test/page.test.ts:12:3)')).toBe(true)
    expect(isTestFrame('eval (eval at mount (/r/website/src/test/page.test.ts:73:3), <anonymous>:399:14)')).toBe(true)
    expect(isTestFrame('/r/website/src/pages/Chat.test.tsx:40:5')).toBe(true)
    expect(isTestFrame('render (/r/website/integration/helpers.tsx:9:1)')).toBe(true)
    expect(isTestFrame('requestRefresh (/r/website/src/lib/pollRule.ts:112:14)')).toBe(false)
    expect(isTestFrame('beforeEach (/r/website/integration/setup.ts:600:3)')).toBe(false)
    expect(isTestFrame('prepareDocument (/r/website/node_modules/x/test/prepare.test.js:1:1)')).toBe(false)
  })
})

describe('each test removes the window listeners it added', () => {
  const left = vi.fn()

  it('sees a listener this test added as the test\'s own', () => {
    const own = () => {}
    window.addEventListener('setup-determinism-own', own)
    expect(listenerTracker.pending().filter((l) => isTestFrame(l.addedAt)).map((l) => l.type)).toEqual([
      'setup-determinism-own',
    ])
    window.removeEventListener('setup-determinism-own', own)
    expect(listenerTracker.pending().filter((l) => isTestFrame(l.addedAt))).toEqual([])
  })

  // The guard's own failure is the expected outcome here: the test passes only if it fails.
  it.fails('fails a test that leaves its window listener behind', () => {
    window.addEventListener('setup-determinism-left', left)
  })

  it('removed that listener before this test', () => {
    window.dispatchEvent(new Event('setup-determinism-left'))
    expect(left).not.toHaveBeenCalled()
  })
})

describe('each test undoes the fake timers and storage writes it leaves', () => {
  it('leaves fake timers installed and a storage write behind', () => {
    vi.useFakeTimers() // flake-ok: the leak this file proves setup.ts undoes
    localStorage.setItem('setup-determinism-probe', 'left behind')
    expect(vi.isFakeTimers()).toBe(true)
  })

  it('starts with real timers and without that write', () => {
    expect(vi.isFakeTimers()).toBe(false)
    expect(localStorage.getItem('setup-determinism-probe')).toBeNull()
  })
})

// Not shuffled: each case after the timed-out one checks what that one left behind.
describe('a timed-out test renders nothing into the next one', { shuffle: false }, () => {
  it.fails('times out while a module it renders after is still loading', { timeout: 50 }, async ({ signal }) => {
    let finishLoading = () => {}
    ;(globalThis as { slowToLoadProbeGate?: Promise<void> }).slowToLoadProbeGate = new Promise<void>((resolve) => {
      finishLoading = resolve
    })
    // The module finishes loading one task after the timeout, past Testing Library's cleanup.
    signal.addEventListener('abort', () => setTimeout(finishLoading, 0))
    await import('./slowToLoad.probe')
    render(createElement('div', { 'data-testid': 'rendered-after-timeout' }))
  })

  it('starts with an empty document', async () => {
    await import('./slowToLoad.probe')
    // One macrotask, so the timed-out body's continuation after the same import has run.
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(document.body.innerHTML).toBe('')
  })

  it('stops at once when the run is cancelled', async () => {
    // The abort reason vitest's runner.cancel() sets on every running test's signal.
    const cancelled = new AbortController()
    cancelled.abort(Object.assign(new Error('The test run was aborted by the user.'), { name: 'TestRunAbortError' }))
    const settle = vi.spyOn(vi, 'dynamicImportSettled')
    render(createElement('div', { 'data-testid': 'rendered-before-cancel' }))
    await unmountWhatATimedOutTestRenders(cancelled.signal)
    expect(settle).not.toHaveBeenCalled()
    expect(document.querySelector('[data-testid="rendered-before-cancel"]')).not.toBeNull()
  })
})

// Not shuffled: each case after the timed-out one checks what that one left behind.
describe('a test that times out inside act() leaves the next one working', { shuffle: false }, () => {
  it('reads whether an act() scope is open', async () => {
    expect(actScopeOpen()).toBe(false)
    await act(async () => {
      expect(actScopeOpen()).toBe(true)
    })
    expect(actScopeOpen()).toBe(false)
  })

  it.fails('times out with its act() scope still open', { timeout: 50 }, async ({ signal }) => {
    let finishRendering = () => {}
    const stillRendering = new Promise<void>((resolve) => {
      finishRendering = resolve
    })
    // The scope stays open after the timeout, long enough for the next test to start its own act().
    signal.addEventListener('abort', () => setTimeout(finishRendering, 100))
    await act(async () => {
      render(createElement('div', { 'data-testid': 'rendered-in-timed-out-act' }))
      await stillRendering
    })
  })

  it('renders and updates on an empty document', async () => {
    const mounted = renderHook(() => 'mounted')
    expect(mounted.result.current).toBe('mounted')
    expect(document.querySelector('[data-testid="rendered-in-timed-out-act"]')).toBeNull()
  })
})

// Not shuffled: each case after the timed-out one checks what that one left behind.
describe('a fake-timer test that times out inside act() leaves the next one working', { shuffle: false }, () => {
  const realTimeout = globalThis.setTimeout

  it.fails('times out on fake timers with its act() scope still open', { timeout: 50 }, async ({ signal }) => {
    vi.useFakeTimers() // flake-ok: the fake clock the timeout cleanup must not wait on
    let finishLoading = () => {}
    const stillLoading = new Promise<void>((resolve) => {
      finishLoading = resolve
    })
    // Real time passes after the timeout; the body's last step then waits on a timer.
    signal.addEventListener('abort', () => realTimeout(finishLoading, 100))
    await act(async () => {
      render(createElement('div', { 'data-testid': 'rendered-in-fake-timer-act' }))
      await stillLoading
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
  })

  it('starts on real timers, renders and updates on an empty document', async () => {
    expect(vi.isFakeTimers()).toBe(false)
    const mounted = renderHook(() => 'mounted')
    expect(mounted.result.current).toBe('mounted')
    expect(document.querySelector('[data-testid="rendered-in-fake-timer-act"]')).toBeNull()
  })
})
