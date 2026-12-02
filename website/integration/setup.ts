import { fileURLToPath } from 'node:url'
import { dirname, relative, sep } from 'node:path'
import { format } from 'node:util'
import { createListenerTracker, describeLeft, isTestFrame } from './windowListenerGuard'
import { afterEach, beforeEach, vi } from 'vitest'
import '@testing-library/jest-dom'
import React from 'react'
import { server } from './mocks/server'
import { installOpenPressTracking, openPressFailure, releaseOpenPress } from './openPress'
import actWarningBaseline from './act-warning-baseline.json'
import openPressBaseline from './open-press-baseline.json'
import { initI18n, i18next } from '../src/i18n'
import { __resetStagingForTests } from '../src/components/pierreStaging'
import { clearSideChatDrafts } from '../src/chat-core/composer/sideChatDrafts'
import { __resetSharedUnreadQueueForTests } from '../src/store/dashboard/unread'
import { __setFeaturePreviewLockKnownForTests } from '../src/utils/editionLocks'
import { __resetUploadQueueForTests } from '../src/utils/uploadQueue'
import { __resetReadGateForTests } from '../src/api/readGate'

// The Pierre mount queue is MODULE state — in a browser that is per-page, but a
// vitest worker runs many test files in one process, so without this a file that
// exhausts the eager budget leaves the NEXT file's code blocks and diff rows
// queued behind an idle callback nobody flushes. They then render their plain
// stand-in forever and assertions looking for highlighted output fail in a file
// that passes perfectly on its own. Reset per test: one test is one "page".
beforeEach(() => { __resetStagingForTests() })

// Side Chat drafts are MODULE state too (chat-core/composer/sideChatDrafts): they exist
// so a draft survives the panel unmounting, which within one test file means a
// draft typed in one test would greet the next test's freshly mounted panel.
// Same rule: one test is one "page".
beforeEach(() => { clearSideChatDrafts() })
// markSlotUnread queues its shared-record write on a timer; drop a previous
// test's queue so it cannot land in this test's storage.
beforeEach(() => { __resetSharedUnreadQueueForTests() })
// The Feature Previews lock is MODULE state (utils/editionLocks): a test starts on a
// dashboard whose gateway already answered as oss, so conductor mode is on.
// A test of the not-yet-known state turns it off in its own body.
beforeEach(() => { __setFeaturePreviewLockKnownForTests(true) })
// The upload in-flight limit is MODULE state (utils/uploadQueue): a request a
// previous test left on the wire would hold one of its places, and the next
// test's files would wait behind it. One test is one "page".
beforeEach(() => { __resetUploadQueueForTests() })
// The read gate is MODULE state (api/readGate): a read a previous test left
// unanswered keeps its place, and once every place is held the next test's
// reads wait behind it and reach fetch after its own requests. One test is one
// "page".
beforeEach(() => { __resetReadGateForTests() })

// The chat page's side panel health check (hooks/useSidePanelHealth) reads the
// open panel's box SIDE_PANEL_HEALTH_DELAY_MS after it opens and closes a panel
// with no size. happy-dom lays nothing out, so every open panel reads
// `zero-size` and is closed about half a second in, and a test still waiting on
// it (a lazy tab chunk on a loaded shard) finds it gone. The check is a no-op in
// every file; its own spec unmocks it and gives each box its size by hand.
vi.mock('../src/hooks/useSidePanelHealth', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../src/hooks/useSidePanelHealth')>()),
  useSidePanelHealth: () => {},
}))

// lottie-web registers a module-scoped `setInterval(checkReady, 100)` purely by
// being IMPORTED (`readyStateCheckInterval` in the prebuilt player bundles). That
// interval belongs to no AnimationItem, so neither `anim.destroy()` nor RTL
// `cleanup()` can clear it, and it self-clears only on its first tick ~100ms
// after import. A vitest worker that tears happy-dom down inside that window
// leaves the tick to fire with no `document`; the resulting
// `ReferenceError: document is not defined` is counted as an unhandled error and
// fails the run with 0 failing tests -- a race whose exposure shifts with worker
// count and file count. Mock BOTH runtime specifiers (the light player and the
// full build are separate modules, each creating its own interval) so the real
// bundle never loads under test. Components only use `loadAnimation` and the
// returned item's destroy/addEventListener/removeEventListener; a test that
// needs richer behavior can install its own per-test mock, which overrides this.
// Declared as a hoisted `function` so the hoisted vi.mock calls can reach it.
function lottiePlayerMock() {
  return {
    default: {
      loadAnimation: vi.fn(() => ({
        destroy: () => {},
        addEventListener: () => {},
        removeEventListener: () => {},
        play: () => {},
        pause: () => {},
        stop: () => {},
      })),
      destroy: () => {},
      setQuality: () => {},
    },
  }
}
vi.mock('lottie-web', lottiePlayerMock)
vi.mock('lottie-web/build/player/lottie_light', lottiePlayerMock)

// --- Node-timer leak guard ---------------------------------------------------
// The mock above removes the known lottie instance; this guard covers the wider
// hazard: a timer registered through the global `setTimeout` / `setInterval` /
// `setImmediate` that dereferences DOM globals after environment teardown.
// (Not the full class: `node:timers/promises` and `AbortSignal.timeout()`
// schedule through Node internals the wrappers never see -- a leak through
// those still needs its own fix.)
//
// Why `happyDOM.abort()` (which vitest's own environment teardown already calls)
// cannot do it: vitest's happy-dom environment copies window properties onto
// `globalThis` from a fixed key list, and the timer functions are not in it --
// Node's raw implementations stay. So a timer registered by test-loaded code is
// a plain Node `Timeout`, invisible to happy-dom's async task manager (the CI
// trace shows `Timeout.checkReady`, Node's class). The only teardown that can
// reach such timers is one that tracked their handles at creation.
//
// Wrap the global timer functions to record live handles; `clearLeakedTimers()`
// clears whatever is still pending and flips the wrappers into teardown mode,
// where a late registration (e.g. an un-awaited promise continuation scheduling
// a timer after the last afterAll) is cancelled on the spot. One-shot callbacks
// self-evict from the ledger when they fire, so the Set tracks live timers, not
// total creations. `vi.useFakeTimers()` composes cleanly: it replaces the
// globals with fakes (fake timers never leak into teardown) and restores these
// wrappers on `useRealTimers()`.
// Each handle is stored with ITS OWN clear function: Node's clearImmediate is
// not a safe no-op on a Timeout (both types carry the internal fields it
// mutates), so cross-type clearing is never attempted.
const liveTimerHandles = new Map<unknown, (handle: never) => void>()
let timersTearingDown = false
const realSetTimeout = globalThis.setTimeout
const realSetInterval = globalThis.setInterval
const realSetImmediate = globalThis.setImmediate
const realClearTimeout = globalThis.clearTimeout
const realClearInterval = globalThis.clearInterval
const realClearImmediate = globalThis.clearImmediate

type AnyTimerFn = (...args: never[]) => unknown

function wrapTimerCreate<T extends AnyTimerFn>(
  real: T,
  clear: (handle: never) => void,
  options: { oneShot: boolean },
): T {
  const wrapped = ((...args: unknown[]) => {
    let callArgs = args
    if (options.oneShot && typeof args[0] === 'function') {
      // A fired one-shot Timeout still pins its callback closure (and whatever
      // it captured) until cleared, so keeping fired handles in the ledger
      // would grow it with TOTAL creations -- thousands in userEvent-heavy
      // files. Self-evict on fire instead, so the Set holds only live timers.
      const original = args[0] as (...cb: unknown[]) => unknown
      const selfEvicting = (...cbArgs: unknown[]) => {
        liveTimerHandles.delete(handle)
        return original(...cbArgs)
      }
      callArgs = [selfEvicting, ...args.slice(1)]
    }
    const handle = (real as (...a: unknown[]) => unknown)(...callArgs)
    if (timersTearingDown) {
      // Registration after the teardown sweep: nothing will sweep again, so
      // letting it live re-opens the fire-into-torn-down-document window.
      clear(handle as never)
      return handle
    }
    liveTimerHandles.set(handle, clear)
    return handle
  }) as unknown as T
  // Preserve the callable's extra own properties (e.g. Node's
  // `util.promisify.custom` symbol on setTimeout) so `promisify(setTimeout)`
  // keeps working through the wrapper.
  for (const key of Reflect.ownKeys(real)) {
    if (key === 'length' || key === 'name' || key === 'prototype') continue
    const desc = Object.getOwnPropertyDescriptor(real, key)
    if (desc) Object.defineProperty(wrapped, key, desc)
  }
  return wrapped
}

function wrapTimerClear<T extends AnyTimerFn>(real: T): T {
  return ((handle: unknown) => {
    if (handle !== undefined && handle !== null) liveTimerHandles.delete(handle)
    return (real as (h: unknown) => unknown)(handle)
  }) as unknown as T
}

globalThis.setTimeout = wrapTimerCreate(realSetTimeout, realClearTimeout, { oneShot: true })
globalThis.setInterval = wrapTimerCreate(realSetInterval, realClearInterval, { oneShot: false })
globalThis.setImmediate = wrapTimerCreate(realSetImmediate, realClearImmediate, { oneShot: true })
globalThis.clearTimeout = wrapTimerClear(realClearTimeout)
globalThis.clearInterval = wrapTimerClear(realClearInterval)
globalThis.clearImmediate = wrapTimerClear(realClearImmediate)

/**
 * Clear every live Node timer created through the test globals. Returns how
 * many pending handles were cleared. Safe to call mid-file (does not flip
 * teardown mode). Exported so the regression test can exercise the exact sweep
 * the teardown relies on.
 */
export function clearLeakedTimers(): number {
  const count = liveTimerHandles.size
  for (const [handle, clear] of liveTimerHandles) clear(handle as never)
  liveTimerHandles.clear()
  return count
}

/**
 * The teardown entry point: sweep pending timers AND flip the wrappers into
 * teardown mode, so a late registration (an un-awaited promise continuation
 * scheduling a timer after the last afterAll) is cancelled on the spot instead
 * of surviving into environment teardown.
 */
export function beginTimerTeardown(): number {
  timersTearingDown = true
  return clearLeakedTimers()
}

// ── A test waits for the focus moves it scheduled ──
// A menu's close, a FocusScope unmount and a composer hand-back move focus one
// animation frame or one zero-delay timer later. When a test ends first, the
// callback fires inside the NEXT test and blurs or steals whatever that test just
// focused, so the next test passes or fails by order. After each test (and after
// RTL's cleanup, which runs first), let those callbacks run, so none of them can
// reach the next test. A callback the test itself scheduled (from its body or its
// beforeEach) that calls focus() or blur() then fails the test: the test has to
// wait for its own close or hand-back. One the teardown scheduled, such as the
// focus restore of a menu RTL unmounted while it was open, belongs to no test and
// just runs here. A callback scheduled from inside another inherits its origin.
// happy-dom runs an animation frame on setImmediate, so a test with nothing
// pending pays no wait.
type CallbackOrigin = 'test' | 'teardown'
const pendingFrames = new Set<unknown>()
const pendingZeroDelayTimers = new Set<unknown>()
const MAX_SETTLE_ROUNDS = 20
let currentTest: { result?: { state: string } } | undefined
let runningOrigin: CallbackOrigin | undefined
let settlingLateCallbacks = false
let lateFocusCalls: string[] = []
beforeEach(({ task }) => { currentTest = task })

const originOfNewCallback = (): CallbackOrigin =>
  runningOrigin ?? (currentTest?.result?.state === 'run' ? 'test' : 'teardown')
const runWithOrigin = <T>(origin: CallbackOrigin, callback: () => T): T => {
  const outer = runningOrigin
  runningOrigin = origin
  try {
    return callback()
  } finally {
    runningOrigin = outer
  }
}

const realRequestAnimationFrame = globalThis.requestAnimationFrame
const realCancelAnimationFrame = globalThis.cancelAnimationFrame
globalThis.requestAnimationFrame = ((callback: FrameRequestCallback) => {
  const origin = originOfNewCallback()
  const id = realRequestAnimationFrame((time) => {
    pendingFrames.delete(id)
    runWithOrigin(origin, () => callback(time))
  })
  pendingFrames.add(id)
  return id
}) as typeof requestAnimationFrame
globalThis.cancelAnimationFrame = ((id: number) => {
  pendingFrames.delete(id)
  realCancelAnimationFrame(id)
}) as typeof cancelAnimationFrame

const trackedSetTimeout = globalThis.setTimeout as unknown as (...args: unknown[]) => unknown
const trackedClearTimeout = globalThis.clearTimeout
const zeroDelaySetTimeout = ((handler: unknown, delay?: number, ...rest: unknown[]) => {
  if (typeof handler !== 'function' || (delay ?? 0) > 0) return trackedSetTimeout(handler, delay, ...rest)
  const origin = originOfNewCallback()
  const handle = trackedSetTimeout((...args: unknown[]) => {
    pendingZeroDelayTimers.delete(handle)
    return runWithOrigin(origin, () => (handler as (...a: unknown[]) => unknown)(...args))
  }, delay, ...rest)
  pendingZeroDelayTimers.add(handle)
  return handle
}) as unknown as typeof setTimeout
for (const key of Reflect.ownKeys(trackedSetTimeout)) {
  if (key === 'length' || key === 'name' || key === 'prototype') continue
  const desc = Object.getOwnPropertyDescriptor(trackedSetTimeout, key)
  if (desc) Object.defineProperty(zeroDelaySetTimeout, key, desc)
}
globalThis.setTimeout = zeroDelaySetTimeout
globalThis.clearTimeout = ((handle?: unknown) => {
  pendingZeroDelayTimers.delete(handle)
  trackedClearTimeout(handle as never)
}) as typeof clearTimeout

const describeFocusTarget = (element: Element): string => {
  const id = element.id ? `#${element.id}` : ''
  const label = element.getAttribute('aria-label') ?? element.getAttribute('data-testid')
  return `<${element.tagName.toLowerCase()}${id}${label ? ` "${label}"` : ''}>`
}
for (const proto of [HTMLElement.prototype, SVGElement.prototype]) {
  for (const name of ['focus', 'blur'] as const) {
    if (!Object.prototype.hasOwnProperty.call(proto, name)) continue
    const real = proto[name] as (this: Element, ...args: unknown[]) => void
    Object.defineProperty(proto, name, {
      configurable: true,
      writable: true,
      value: function (this: Element, ...args: unknown[]) {
        if (settlingLateCallbacks && runningOrigin === 'test') {
          const where = (new Error().stack ?? '').split('\n').slice(2, 6).map((line) => line.trim()).join(' <- ')
          lateFocusCalls.push(`${name}() on ${describeFocusTarget(this)}, ${where}`)
        }
        return real.apply(this, args)
      },
    })
  }
}

/**
 * Let the animation frames and zero-delay timers still pending run, and return
 * every focus() or blur() call made by one the test scheduled. Exported so the
 * regression test can drive the exact settle the per-test hook relies on. A test
 * still on fake timers owns its frames; they are dropped with its fake clock, so
 * nothing runs here.
 */
export async function settleLateFocusCallbacks(): Promise<string[]> {
  lateFocusCalls = []
  if (vi.isFakeTimers()) return lateFocusCalls
  settlingLateCallbacks = true
  try {
    for (let round = 0; round < MAX_SETTLE_ROUNDS && (pendingFrames.size || pendingZeroDelayTimers.size); round++) {
      await new Promise<void>((resolve) => {
        if (pendingZeroDelayTimers.size) realSetTimeout(resolve, 0)
        else realSetImmediate(resolve)
      })
    }
  } finally {
    settlingLateCallbacks = false
  }
  return lateFocusCalls
}

afterEach(async () => {
  const calls = await settleLateFocusCallbacks()
  if (calls.length) {
    throw new Error(
      `This test ended with ${calls.length} focus move(s) it scheduled still pending on an animation ` +
        'frame or zero-delay timer; they would land in the next test. Wait for the close or focus ' +
        'hand-back (await the restored focus with waitFor, or the frame) before the test ends; see ' +
        `website/docs/testing.md § Rules every test keeps. ${calls.join(' | ')}`,
    )
  }
})

// Initialize i18n for EVERY test file, pinned to English.
//
// Load-bearing: ~4000 existing assertions match visible English text
// (`getByText('Settings')`). Because `en.json` values are byte-identical to the
// literals they replaced (asserted by `englishIdentity.test.ts`), pinning 'en'
// here keeps every one of those assertions valid with no per-test setup — so a
// test that DOES go red signals a real extraction bug, not churn.
//
// Pinned explicitly rather than auto-detected: happy-dom reports the host's
// locale, which would make the suite pass or fail depending on the developer's
// machine language.
initI18n('en')

// Reset the language after every test. i18next is a module-level SINGLETON and
// `initI18n` is a no-op once initialized, so a test that switches language (or
// mounts a LanguageProvider with a non-English stored choice) leaves i18next on
// that language for every LATER test in the same file — turning ~4000 English
// text assertions into order-dependent failures. Caught exactly that way: an
// English-expecting test rendered Chinese because a preceding test had switched.
afterEach(() => {
  if (i18next.language !== 'en') void i18next.changeLanguage('en')
})

// happy-dom (unlike jsdom) performs REAL network I/O for DOM-driven loads: a
// widget's `<script src=".../tailwindcss-browser.js">` and a live `<iframe>`'s
// blob-page navigation are fetched over Node's http/https on DOM insertion.
// Under test that dials localhost:<port> — ECONNREFUSED spam AND an unclean
// libuv socket teardown that crashes the vitest fork worker
// (ERR_IPC_CHANNEL_CLOSED). jsdom never navigated iframes or eager-loaded
// scripts, so this whole class of dials is new to happy-dom.
//
// The neutralization lives in the msw layer, NOT in happy-dom internals: msw
// (msw/node) patches the same Node http/https happy-dom's Fetch uses, so the
// catch-all fallback handler in ./mocks/server.ts answers every otherwise
// -unmatched request (the vendor script, the blob iframe page) with an empty
// 200 before any real dial. This is instance-independent and version-robust —
// it needs no reach into happy-dom's `lib/*` modules (whose identity is
// unstable under Vite's transform) and cannot break msw's own interceptor.

// jsdom polyfill: PointerEvent. Radix UI (@radix-ui/react-dropdown-menu,
// @radix-ui/react-context-menu) checks `event instanceof PointerEvent` and
// ignores events that aren't pointer events. jsdom doesn't implement
// PointerEvent, so menus never open without this stub.
if (typeof window !== 'undefined' && !window.PointerEvent) {
  class Polyfill extends MouseEvent {
    readonly pointerId: number
    readonly pointerType: string
    constructor(type: string, params: PointerEventInit = {}) {
      super(type, params)
      this.pointerId = params.pointerId ?? 0
      this.pointerType = params.pointerType ?? ''
    }
  }
  ;(window as unknown as { PointerEvent: unknown }).PointerEvent = Polyfill
  ;(globalThis as unknown as { PointerEvent: unknown }).PointerEvent = Polyfill
}

// jsdom polyfill: Element.prototype.scrollIntoView (used by Radix focus management)
if (typeof window !== 'undefined') {
  Element.prototype.scrollIntoView = Element.prototype.scrollIntoView || function () {}
}

// jsdom polyfill: HTMLElement.prototype.hasPointerCapture / setPointerCapture /
// releasePointerCapture (used by Radix DismissableLayer)
if (typeof window !== 'undefined' && !HTMLElement.prototype.hasPointerCapture) {
  HTMLElement.prototype.hasPointerCapture = function () { return false }
  HTMLElement.prototype.setPointerCapture = function () {}
  HTMLElement.prototype.releasePointerCapture = function () {}
}

// Storage polyfill: on Node 22+ the runtime ships a native `localStorage`
// (gated by --localstorage-file) that vitest exposes globally; on Node 25 it
// shadows jsdom's spec-complete Storage with an incomplete one missing
// `.clear()`/`.key()`, breaking every test that does `localStorage.clear()` in
// beforeEach. Install a deterministic in-memory Storage so tests never depend
// on the Node/jsdom version's storage quirks.
// Methods live on a shared prototype so tests can spy on
// `Storage.prototype.setItem` (e.g. to simulate quota errors) and have it
// affect the polyfilled instances, matching real DOM Storage semantics.
const _StoragePrototype = (typeof Storage !== 'undefined' && Storage.prototype) || ({} as any)
_StoragePrototype.clear = function (this: any): void { this._m.clear() }
_StoragePrototype.getItem = function (this: any, k: string): string | null {
  return this._m.has(k) ? this._m.get(k) : null
}
_StoragePrototype.key = function (this: any, i: number): string | null {
  return Array.from(this._m.keys())[i] ?? null
}
_StoragePrototype.removeItem = function (this: any, k: string): void { this._m.delete(k) }
_StoragePrototype.setItem = function (this: any, k: string, v: string): void { this._m.set(k, String(v)) }
function _makeStorage(): Storage {
  const inst: any = Object.create(_StoragePrototype)
  inst._m = new Map<string, string>()
  Object.defineProperty(inst, 'length', { get() { return this._m.size }, configurable: true })
  return inst as Storage
}
for (const prop of ['localStorage', 'sessionStorage'] as const) {
  const store = _makeStorage()
  for (const target of [globalThis, typeof window !== 'undefined' ? window : undefined]) {
    if (target) {
      try {
        Object.defineProperty(target, prop, { value: store, writable: true, configurable: true })
      } catch {
        // ignore — some targets lock the property; the global definition wins
      }
    }
  }
}

// jsdom polyfill: window.matchMedia (used by useTheme → useSessionPalette)
if (typeof window !== 'undefined' && !window.matchMedia) {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: (query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addEventListener: () => {},
      removeEventListener: () => {},
      addListener: () => {},
      removeListener: () => {},
      dispatchEvent: () => false,
    }),
  })
}

// jsdom polyfill: window.confirm / window.alert / window.prompt. happy-dom does
// not implement these dialog primitives (they are `undefined`). Tests that
// exercise a confirm-gated action spy on them
// (`vi.spyOn(window, 'confirm').mockReturnValue(true)`). Under vitest 3
// `vi.spyOn` tolerated an absent property, but vitest 4 THROWS
// ("can only spy on a function. Received undefined"), so every such test broke
// on the vitest 3→4 bump. Install spec-shaped no-op defaults (confirm/prompt
// deny by default, matching a user who dismisses the dialog) so spying works
// and un-spied calls stay deterministic instead of throwing.
if (typeof window !== 'undefined') {
  if (typeof window.confirm !== 'function') {
    ;(window as unknown as { confirm: (m?: string) => boolean }).confirm = () => false
  }
  if (typeof window.alert !== 'function') {
    ;(window as unknown as { alert: (m?: string) => void }).alert = () => {}
  }
  if (typeof window.prompt !== 'function') {
    ;(window as unknown as { prompt: (m?: string, d?: string) => string | null }).prompt = () => null
  }
}

// IntersectionObserver stub. Used by:
//   - WidgetFrame (lazy-load gate — needs to fire so `visible` flips true
//     and srcdoc/iframe gets built; otherwise theme/srcdoc tests inspect
//     an empty wrapper)
//   - usePaginatedMessages (top-of-list sentinel for load-more —
//     immediate-fire is safe because the hook guards on
//     visibleItems.length >= allItems.length and short-circuits when
//     there's nothing more to load)
// Fires synchronously on `observe()` with isIntersecting: true so both
// behaviours work in the same tests. Installed UNCONDITIONALLY (not guarded on
// absence): happy-dom SHIPS an IntersectionObserver, but its native one never
// fires in a no-layout test env, so `visible` would never flip. The
// synchronous-firing stub must REPLACE it, not defer to it.
if (typeof window !== 'undefined') {
  class StubIntersectionObserver {
    private readonly cb: IntersectionObserverCallback
    constructor(cb: IntersectionObserverCallback) { this.cb = cb }
    observe(target: Element) {
      // Fire once with isIntersecting=true. WidgetFrame disconnects after
      // the first hit; usePaginatedMessages re-arms the same target which
      // is fine — the load-more guard prevents runaway calls.
      const entry = {
        isIntersecting: true,
        target,
        intersectionRatio: 1,
        boundingClientRect: target.getBoundingClientRect(),
        intersectionRect: target.getBoundingClientRect(),
        rootBounds: null,
        time: 0,
      } as unknown as IntersectionObserverEntry
      this.cb([entry], this as unknown as IntersectionObserver)
    }
    unobserve() {}
    disconnect() {}
    takeRecords(): IntersectionObserverEntry[] { return [] }
  }
  ;(window as unknown as { IntersectionObserver: unknown }).IntersectionObserver = StubIntersectionObserver
  ;(globalThis as unknown as { IntersectionObserver: unknown }).IntersectionObserver = StubIntersectionObserver
}

// jsdom polyfill: ResizeObserver. Used by ChatPage (the sidebar collapse
// border-box morph measures the container height) and other layout-aware
// components. jsdom has no layout, so a no-op stub is sufficient — observers
// simply never fire.
if (typeof (globalThis as unknown as { ResizeObserver?: unknown }).ResizeObserver === 'undefined') {
  class StubResizeObserver {
    observe(): void {}
    unobserve(): void {}
    disconnect(): void {}
  }
  ;(globalThis as unknown as { ResizeObserver: unknown }).ResizeObserver = StubResizeObserver
  if (typeof window !== 'undefined') {
    ;(window as unknown as { ResizeObserver: unknown }).ResizeObserver = StubResizeObserver
  }
}

// jsdom polyfill: EventSource. jsdom doesn't implement the SSE Web API; the
// useFileWatch hook opens an EventSource. Provide a
// minimal no-op stub so any component that opens a stream doesn't crash under
// test. Tests that need to drive SSE events install their own richer per-test
// mock, which overrides this stub.
if (typeof (globalThis as unknown as { EventSource?: unknown }).EventSource === 'undefined') {
  class StubEventSource {
    static readonly CONNECTING = 0
    static readonly OPEN = 1
    static readonly CLOSED = 2
    url: string
    readyState = 0
    onmessage: ((ev: MessageEvent) => void) | null = null
    onerror: ((ev: Event) => void) | null = null
    onopen: ((ev: Event) => void) | null = null
    constructor(url: string) { this.url = url }
    close() {}
    addEventListener() {}
    removeEventListener() {}
    dispatchEvent() { return false }
  }
  ;(globalThis as unknown as { EventSource: unknown }).EventSource = StubEventSource
}

// WebSocket stub. useWebSocket opens `ws://<host>/api/ws` on mount. jsdom has no
// WebSocket so the connect was a silent no-op under test; happy-dom SHIPS a
// native WebSocket that opens a REAL TCP socket to localhost, producing
// ECONNREFUSED spam and — worse — an unclean libuv socket teardown that crashes
// the fork worker (ERR_IPC_CHANNEL_CLOSED) at pool shutdown. Install a no-op
// stub UNCONDITIONALLY (replacing happy-dom's native class) so no test dials a
// real socket. Tests that drive WS events install their own richer per-test mock
// via vi.stubGlobal('WebSocket', …) / vi.mock('../hooks/useWebSocket'), which
// overrides this.
if (typeof window !== 'undefined') {
  class StubWebSocket {
    static readonly CONNECTING = 0
    static readonly OPEN = 1
    static readonly CLOSING = 2
    static readonly CLOSED = 3
    readonly CONNECTING = 0
    readonly OPEN = 1
    readonly CLOSING = 2
    readonly CLOSED = 3
    url: string
    readyState = 0
    onopen: ((ev: Event) => void) | null = null
    onmessage: ((ev: MessageEvent) => void) | null = null
    onerror: ((ev: Event) => void) | null = null
    onclose: ((ev: CloseEvent) => void) | null = null
    constructor(url: string) { this.url = url }
    send() {}
    close() { this.readyState = 3 }
    addEventListener() {}
    removeEventListener() {}
    dispatchEvent() { return false }
  }
  ;(window as unknown as { WebSocket: unknown }).WebSocket = StubWebSocket
  ;(globalThis as unknown as { WebSocket: unknown }).WebSocket = StubWebSocket
}

// jsdom polyfill: HTMLCanvasElement.getContext (used by scene canvases)
// jsdom doesn't implement canvas — mock getContext to return a no-op 2d context
const _origGetContext = HTMLCanvasElement.prototype.getContext
HTMLCanvasElement.prototype.getContext = function (type: string) {
  if (type === '2d') {
    const noop = () => {}
    const store: Record<string, any> = {}
    // `measureText` must answer a TextMetrics-shaped object, not undefined:
    // Pierre's editor measures its monospace cell on mount
    // (`Metrics.canvasMeasureTextWidth` -> `.width`) and a no-op return throws an
    // UNHANDLED error after the test that mounted it has already passed, which
    // fails the run without failing any test. Width is a plausible monospace
    // approximation -- no assertion depends on the value, only on it existing.
    const measureText = (text: string) => ({ width: String(text ?? '').length * 7 })
    return new Proxy(store, {
      get: (_t, p) => (p === 'measureText' ? measureText : p in store ? store[p] : noop),
      set: (_t, p, v) => { store[p as string] = v; return true },
    }) as any
  }
  return _origGetContext.call(this, type) as any
}

// jsdom polyfill: WebGL2RenderingContext / WebGLRenderingContext. sigma (used by
// MemoryGraphTab) references `WebGL2RenderingContext` at module top-level, so any
// test that transitively imports sigma (App, routes, etc.) throws
// "WebGL2RenderingContext is not defined" at import time under jsdom, which has
// no WebGL. A bare stub class is enough — sigma is itself mocked in the
// MemoryGraphTab test, so the stub only needs to exist for the import to resolve.
if (typeof (globalThis as unknown as { WebGL2RenderingContext?: unknown }).WebGL2RenderingContext === 'undefined') {
  class StubWebGL2RenderingContext {}
  ;(globalThis as unknown as { WebGL2RenderingContext: unknown }).WebGL2RenderingContext = StubWebGL2RenderingContext
  if (typeof (globalThis as unknown as { WebGLRenderingContext?: unknown }).WebGLRenderingContext === 'undefined') {
    ;(globalThis as unknown as { WebGLRenderingContext: unknown }).WebGLRenderingContext = class {}
  }
}

// jsdom polyfill: URL.createObjectURL / revokeObjectURL. jsdom doesn't
// implement object URLs, but ArtifactBodyIframe builds a Blob URL on mount and
// revokes it on unmount. Without these stubs the iframe body throws
// "URL.createObjectURL is not a function" — an uncaught commit-phase error that
// only surfaces under some orderings (e.g. --coverage sharding on the fleet).
//
// Override UNCONDITIONALLY, not just when the function is absent: happy-dom
// (unlike jsdom) DOES implement createObjectURL and returns a real
// `blob:nodedata:<uuid>` URL backed by its internal Blob store. When that URL is
// set as an `<iframe src>`, happy-dom schedules an async fetch task to load the
// blob page. That task is still in-flight when a fork worker tears the window
// down between files: vitest's teardownWindow calls AsyncTaskManager.abortAll(),
// which rejects the pending Fetch with `DOMException [AbortError]`. Nothing
// awaits that rejection (the test that mounted the iframe already finished), so
// it lands as a run-level unhandled rejection and fails the whole shard with
// zero failing tests — a teardown-timing race whose exposure shifts with worker
// and file count. Returning a static, non-blob string means happy-dom never
// creates a loadable blob page, so no iframe fetch task is ever scheduled.
URL.createObjectURL = (() => 'blob:mock') as typeof URL.createObjectURL
URL.revokeObjectURL = (() => undefined) as typeof URL.revokeObjectURL

// The running test's file, relative to website/ with `/` separators.
const WEBSITE_ROOT = dirname(dirname(fileURLToPath(import.meta.url)))
let testFile = ''
beforeEach(() => {
  const testPath = expect.getState().testPath
  if (testPath) testFile = relative(WEBSITE_ROOT, testPath).split(sep).join('/')
})

// ── Each test undoes the fake timers and storage writes it leaves ──
// A test that installs fake timers or writes to storage and does not undo it hands
// that state to every later test in the file, which then passes or fails by order.
// Restore what the test INHERITED, not a blank slate: fake timers a beforeAll
// installed stay installed and storage a beforeAll seeded stays seeded, so only the
// test's own change is undone. One direction is not restored: a test that turns OFF
// fake timers it inherited leaves them off, because the stand-in it removed (its
// clock, its faked APIs) cannot be rebuilt faithfully. The restore runs from onTestFinished, after the
// test's own afterEach, onTestFinished and fixture teardown and in its own
// try/catch, so a hook that throws cannot skip it. The storage Map is restored
// directly, past any spy a test left on Storage.prototype.
// Two neighbours work differently. vite.config.ts's `unstubEnvs` resets every
// vi.stubEnv before each test, a beforeAll or module-level stub included, so a test
// stubs env in beforeEach or in its own body. Globals are not restored at all:
// unstubbing cannot tell a file-wide stub from a test's own (pipelineBoardCard.test.ts
// stubs CSSStyleSheet once at module level), so a test undoes its own vi.stubGlobal.
//
// The files below read storage an EARLIER test wrote, so they fail run alone or
// shuffled; they keep the carry-over until fixed. SHRINK-ONLY:
// setup.refactor.determinism.test.ts fails if the list grows.
export const STORAGE_CARRYOVER_FILES: ReadonlySet<string> = new Set([
  // Only the 'PR chip' describe seeds mc-session-stale-collapse-ms; the other three
  // describes read its leftover. Owner: the ChatSidebar test scope's follow-up to
  // #17195 (de-flake W2-08).
  'src/test/ChatSidebar.sourceLinkChip.test.tsx',
])
type PolyfilledStorage = Storage & { _m: Map<string, string> }

// vite.config.ts's `restoreMocks` restores every vi.spyOn spy before each test, and a
// spy's restore stays registered after its own mockRestore(). A spy put on a FAKE
// setTimeout is therefore restored again after the test's vi.useRealTimers(), and that
// puts the uninstalled fake back on window, where it never fires. A fake-timer
// function carries its clock, and the clock keeps the real function as `_<name>`.
const FAKEABLE_TIMERS = [
  'setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'setImmediate', 'clearImmediate',
  'requestAnimationFrame', 'cancelAnimationFrame', 'requestIdleCallback', 'cancelIdleCallback',
  'queueMicrotask',
] as const
beforeEach(() => {
  if (vi.isFakeTimers()) return
  const timers = globalThis as unknown as Record<string, { clock?: Record<string, unknown> } | undefined>
  for (const name of FAKEABLE_TIMERS) {
    const clock = timers[name]?.clock
    if (clock && `_${name}` in clock) timers[name] = clock[`_${name}`] as never
  }
})

let fakeTimersAtTestStart = false
beforeEach(({ onTestFinished }) => {
  const fakeAtStart = vi.isFakeTimers()
  fakeTimersAtTestStart = fakeAtStart
  const stores: [PolyfilledStorage, Map<string, string>][] = STORAGE_CARRYOVER_FILES.has(testFile)
    ? []
    : [localStorage, sessionStorage]
        .filter((store): store is PolyfilledStorage => (store as PolyfilledStorage)._m instanceof Map)
        .map((store) => [store, new Map(store._m)])
  onTestFinished(() => {
    if (!fakeAtStart && vi.isFakeTimers()) vi.useRealTimers()
    for (const [store, entries] of stores) store._m = new Map(entries)
  })
})

// ── act() warnings ──
// "not wrapped in act(...)" means a state update landed after the test's last
// barrier (website/docs/testing.md § Rules every test keeps). The files in
// act-warning-baseline.json still emit one: there the warning is counted and kept
// out of the log. Any other file is expected to emit none; its warning is printed
// as usual and reported again at the end of the file. Repeated full local runs list
// the same files bar one or two, each seen in one run only, so whether a file warns
// can depend on timing: that report does not fail the run. KIROCREW_ACT_STRICT=1 fails
// the test that emitted the warning instead (or the file, for a warning outside any
// test). A listed file that emitted none in a run of every one of its tests is
// reported too, so the list shrinks. SHRINK-ONLY: remove a file once its barriers
// are fixed; never add one to quiet a new warning.
const ACT_WARNING_FILES: ReadonlySet<string> = new Set(actWarningBaseline)
const ACT_STRICT = process.env.KIROCREW_ACT_STRICT === '1'
let actInTest = 0
let actInFile = 0
let actInTests = 0
let firstInTest = ''
let firstInFile = ''
const consoleError = console.error
// Only a string argument is inspected: String() on any argument can throw (a
// null-prototype object, a revoked Proxy, a throwing toString), and the wrapper must
// never fail the console.error call it stands in for.
export const isActWarning = (args: readonly unknown[]): boolean =>
  args.some((arg) => typeof arg === 'string' && arg.includes('not wrapped in act('))
const describeWarning = (args: unknown[]): string => {
  try {
    return format(...args).replace(/\s+/g, ' ').slice(0, 300)
  } catch {
    return String(args[0]).slice(0, 300)
  }
}
console.error = (...args: unknown[]) => {
  if (isActWarning(args)) {
    actInTest += 1
    actInFile += 1
    const text = describeWarning(args)
    if (!firstInTest) firstInTest = text
    if (!firstInFile) firstInFile = text
    if (ACT_WARNING_FILES.has(testFile)) return
  }
  consoleError(...args)
}
const actFailure = (count: number, where: string, first: string) =>
  new Error(
    `${count} act() warning(s) ${where}: a state update landed after the last barrier. ` +
      'Wait for the state it produces (findBy*, waitFor, an awaited mock call); see ' +
      `website/docs/testing.md § Rules every test keeps. First: ${first}`,
  )
// Checked from onTestFinished, so the warnings every afterEach caused are counted
// and a strict failure cannot skip another hook.
beforeEach(({ onTestFinished }) => {
  actInTest = 0
  firstInTest = ''
  onTestFinished(() => {
    const found = actInTest
    actInTest = 0
    actInTests += found
    if (ACT_STRICT && found && !ACT_WARNING_FILES.has(testFile)) {
      throw actFailure(found, 'in this test', firstInTest)
    }
  })
})
const everyTestRan = (suite: { tasks?: unknown[] }): boolean =>
  (suite.tasks ?? []).every((task) => {
    const t = task as { type?: string; mode?: string; tasks?: unknown[] }
    return t.type === 'suite' ? everyTestRan(t) : t.mode === 'run'
  })
// Written to stderr directly: console output from a file-level afterAll can be
// dropped by the reporter once the file's last test has been reported. Registered
// before the MSW teardown below, so it runs after it (after-hooks run in reverse)
// and a strict failure here cannot skip that teardown.
afterAll(({}, suite) => {
  if (!testFile) return
  const listed = ACT_WARNING_FILES.has(testFile)
  if (actInFile && !listed) {
    process.stderr.write(
      `[act-warnings] ${testFile}: ${actInFile} act() warning(s) in a file outside ` +
        `integration/act-warning-baseline.json. First: ${firstInFile}\n`,
    )
    if (ACT_STRICT && actInFile > actInTests) {
      throw actFailure(actInFile - actInTests, 'outside any test', firstInFile)
    }
  } else if (!actInFile && listed && everyTestRan(suite)) {
    process.stderr.write(
      `[act-warnings] ${testFile} emitted none in this run: once it stays clean, remove it from integration/act-warning-baseline.json.\n`,
    )
  }
})

// ── Each test removes the window and document listeners it added ──
// Both outlive every test in the file, so a listener a test leaves keeps answering the
// next test's events: a page script mounted again redraws once per earlier mount. A
// listener whose add came from the test file itself (its body, its helpers, or a script
// it ran with `new Function`) and is still registered when the test ends fails the
// test, and is removed so it cannot reach the next one. Listeners product code or a
// library added are not judged here: a module that installs one listener for the
// page's lifetime is correct, and removing it would break the next test.
// shortcut: a listener a test gets product code to add (a helper returning a disposer
// it never calls) is not caught; extend `isTestFrame` once such leaks are measured.
// A file listed below is not judged. The list is empty and SHRINK-ONLY:
// setup.refactor.determinism.test.ts fails if a file is added.
export const LISTENER_CARRYOVER_FILES: ReadonlySet<string> = new Set<string>([])
export const listenerTracker = createListenerTracker({ window, document })
beforeEach(({ onTestFinished }) => {
  listenerTracker.start()
  onTestFinished(() => {
    const left = listenerTracker.finish().filter((l) => isTestFrame(l.addedAt))
    if (!left.length || LISTENER_CARRYOVER_FILES.has(testFile)) return
    for (const l of left) listenerTracker.remove(l)
    throw new Error(
      `${left.length} window/document listener(s) this test added are still registered: ` +
        `${describeLeft(left)}. Remove each in the test or its afterEach (removeEventListener, ` +
        'or an AbortSignal the test aborts).',
    )
  })
})

// ── Each test ends the mouse presses it starts ──
// A mousedown with no mouseup leaves React DOM's onSelect plugin believing the
// mouse is still down, for every later test in the file (integration/openPress.ts).
// The press is released before the next test, and the test that left it fails, so
// the release never hides the leak. Checked from onTestFinished, after the test's
// own afterEach, like the act() count above.
// The files in open-press-baseline.json still leave a press open: there it is
// released without failing the test. SHRINK-ONLY: remove a file once its presses
// end; integration/openPress.test.tsx fails if the list grows.
export const OPEN_PRESS_FILES: ReadonlySet<string> = new Set(openPressBaseline)
installOpenPressTracking(window)
beforeEach(({ onTestFinished }) => {
  onTestFinished(() => {
    const press = releaseOpenPress()
    if (press && !OPEN_PRESS_FILES.has(testFile)) throw openPressFailure(press)
  })
})

// Start MSW server before all tests
beforeAll(() => server.listen({ onUnhandledRequest: 'bypass' }))

// Reset handlers after each test to prevent test pollution
afterEach(() => server.resetHandlers())

// Remove the session-expired banner api/client.ts appends to document.body on a
// 403 — RTL doesn't clean up body-appended nodes, so it lingers and steals focus
// from later tests. Don't click its dismiss button: that resets the module guard
// and the banner resurfaces mid-userEvent.type elsewhere (broke a cron table test).
afterEach(() => {
  document.getElementById('mc-session-expired')?.remove()
})

// A test that runs out of time is failed, not stopped: vitest stops waiting for its
// body, and the body keeps running. One suspended on a module that is still loading
// resumes after Testing Library's cleanup and renders into the next test, which then
// fails on a tree it never mounted. So after a timeout, wait until no module is still
// loading (the body's render runs on that import's continuation, before the wait
// returns) and unmount what it rendered. The hook gets its own ceiling because one
// cold import of the whole dashboard graph can outlast the default hook timeout on a
// loaded host. The ceiling is fixed, not the test's own timeout, because vitest keeps
// that timeout out of the test's context, so an import that never settles holds a
// timed-out test for up to this long before the next test starts.
// A body that timed out inside act() still holds React's act scope, and a next test
// that opens its own act() before that scope closes interleaves the two: React then
// never flushes again in this file, and every later render reads null. So the hook
// also waits for the open act scope to close, and unmounts only once it has.
// shortcut: a body suspended on a timer or a network answer is not waited for; give
// that case its own wait if a test ever leaks through one.
const TIMED_OUT_BODY_SETTLE_CEILING_MS = 120_000
// The hook's own deadline, inside its ceiling, so a wait the ceiling cut off never
// resumes and unmounts during a later test.
const TIMED_OUT_BODY_SETTLE_BUDGET_MS = 110_000
// The deadline reads the clock fake timers cannot replace (vitest fakes `performance`
// by default), and the wait's timer is the Node one captured before any test ran.
const realNow = performance.now.bind(performance)
type ReactActQueue = { current: unknown[] | null }
const reactActQueue = (React as unknown as {
  __SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED?: { ReactCurrentActQueue?: ReactActQueue }
}).__SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED?.ReactCurrentActQueue
/** Whether an act() scope is open: React keeps an act queue only while one is. */
export function actScopeOpen(): boolean {
  if (!reactActQueue) throw new Error("integration/setup.ts cannot read React's act queue: update actScopeOpen for this React version")
  return reactActQueue.current !== null
}
// vitest aborts the test's signal with its timeout error when the test or one of its
// hooks runs out of time, and with a TestRunAbortError when the run is cancelled. A
// cancelled run must stop at once, so only a timeout waits.
const TIMEOUT_ABORT_MESSAGE = /timed out (in|after) \d+ms/
export function abortedByTimeout(signal: AbortSignal): boolean {
  return signal.aborted && signal.reason instanceof Error && TIMEOUT_ABORT_MESSAGE.test(signal.reason.message)
}
export async function unmountWhatATimedOutTestRenders(signal: AbortSignal): Promise<void> {
  if (!abortedByTimeout(signal)) return
  // Fake timers the test turned on would freeze this wait's clock and every timer the
  // body still needs, so they go off first, as they would when the test finishes.
  // Fake timers the test started with stay on.
  if (!fakeTimersAtTestStart && vi.isFakeTimers()) vi.useRealTimers()
  // Loaded here, not at the top of this file: Testing Library loads react-dom, which
  // reads the DevTools hook once, and renderProbe.test.ts installs its hook before its
  // own import of react-dom. `pure` is the same module instance the test files render
  // through, without the automatic afterEach the main entry registers on first import.
  const { cleanup } = await import('@testing-library/react/pure')
  const deadline = realNow() + TIMED_OUT_BODY_SETTLE_BUDGET_MS
  await vi.dynamicImportSettled()
  // Yield one task at a time: the scope closes on React's own task queue.
  while (actScopeOpen() && realNow() < deadline) await new Promise((resolve) => realSetTimeout(resolve, 0))
  // Unmounting inside a scope that is still open would interleave the two, so past the
  // deadline the tree is left in place.
  if (actScopeOpen() || realNow() >= deadline) return
  cleanup()
}
afterEach(({ signal }) => unmountWhatATimedOutTestRenders(signal), TIMED_OUT_BODY_SETTLE_CEILING_MS)

// Clean up after all tests are done
afterAll(() => server.close())

/**
 * Stop late Node-timer registrations, then let happy-dom finish every task it
 * already owns while MSW is still listening.  This fixes the lifecycle rather
 * than hiding AbortError/ECONNREFUSED after the responsible test has finished.
 *
 * The API is passed in so the ordering contract has a deterministic unit test;
 * production passes `window.happyDOM` below.
 */
export async function settleDOMTasksBeforeMockShutdown(
  happyDOM: { waitUntilComplete: () => Promise<void> } | undefined,
): Promise<void> {
  beginTimerTeardown()
  // A handful of suites opt into jsdom and still load this shared setup. They
  // have no happy-dom task queue to drain, but timer teardown remains required.
  if (happyDOM) await happyDOM.waitUntilComplete()
}

// Vitest runs after-hooks in reverse registration order. Register this AFTER
// server.close() so the task drain completes first and no deferred iframe or
// resource fetch can escape interception and dial localhost during teardown.
afterAll(async () => {
  await settleDOMTasksBeforeMockShutdown(window.happyDOM)
})
