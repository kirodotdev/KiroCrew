/**
 * Finds the `window` and `document` listeners a test adds and leaves behind.
 *
 * Both objects outlive every test in a file, so a listener left on them keeps running
 * in the next test: a page script mounted twice redraws twice, and a handler holding an
 * earlier test's closure answers a later test's events. The tracker records each add
 * made while a test runs, drops it again on a matching remove, a fired `once` or an
 * aborted `signal`, and hands back whatever is still registered when the test ends.
 */

export interface LeftListener {
  readonly target: string
  readonly type: string
  /** The first stack frame outside this file: where the test or the code it ran added it. */
  readonly addedAt: string
}

interface Entry extends LeftListener {
  readonly on: EventTarget
  readonly listener: EventListenerOrEventListenerObject
  readonly capture: boolean
  /** The tracker's own `once` listener that forgets a fired `once` entry. */
  onFired?: () => void
}

type Add = EventTarget['addEventListener']
type Remove = EventTarget['removeEventListener']

const THIS_FILE = 'windowListenerGuard'

function callerFrame(): string {
  const frames = (new Error().stack ?? '').split('\n').slice(1)
  const frame = frames.find((line) => !line.includes(THIS_FILE)) ?? ''
  return frame.trim().replace(/^at /, '')
}

const captureOf = (options?: boolean | AddEventListenerOptions | EventListenerOptions): boolean =>
  typeof options === 'boolean' ? options : Boolean(options?.capture)

/**
 * Wraps `addEventListener` and `removeEventListener` on each named target. Nothing is
 * recorded outside `start()` .. `finish()`, so listeners a module adds at import or a
 * `beforeAll` adds for the whole file are not the test's.
 */
export function createListenerTracker(targets: Readonly<Record<string, EventTarget>>) {
  const live: Entry[] = []
  const removers = new Map<EventTarget, Remove>()
  let recording = false

  const indexOf = (on: EventTarget, type: string, listener: unknown, capture: boolean) =>
    live.findIndex((e) => e.on === on && e.type === type && e.listener === listener && e.capture === capture)
  const drop = (entry: Entry) => {
    if (entry.onFired) removers.get(entry.on)?.(entry.type, entry.onFired, entry.capture)
  }
  const forget = (on: EventTarget, type: string, listener: unknown, capture: boolean) => {
    const at = indexOf(on, type, listener, capture)
    if (at >= 0) drop(live.splice(at, 1)[0])
  }

  for (const [name, on] of Object.entries(targets)) {
    const add: Add = on.addEventListener.bind(on)
    const remove: Remove = on.removeEventListener.bind(on)
    removers.set(on, remove)
    on.addEventListener = function (type, listener, options) {
      add(type, listener, options)
      if (!recording || !listener) return
      const capture = captureOf(options)
      const opts = typeof options === 'object' ? options : undefined
      if (opts?.signal?.aborted || indexOf(on, type, listener, capture) >= 0) return
      const entry: Entry = { on, target: name, type, listener, capture, addedAt: callerFrame() }
      live.push(entry)
      // The DOM drops these itself, without a removeEventListener call to see.
      if (opts?.once) {
        entry.onFired = () => forget(on, type, listener, capture)
        add(type, entry.onFired, { capture, once: true })
      }
      opts?.signal?.addEventListener('abort', () => forget(on, type, listener, capture), { once: true })
    } as Add
    on.removeEventListener = function (type, listener, options) {
      remove(type, listener, options)
      forget(on, type, listener, captureOf(options))
    } as Remove
  }

  return {
    start() {
      live.length = 0
      recording = true
    },
    /** What is still registered from this test so far, without ending it. */
    pending(): LeftListener[] {
      return [...live]
    },
    /** Stops recording and returns what is still registered from this test. */
    finish(): LeftListener[] {
      recording = false
      return live.splice(0)
    },
    /** Takes a left listener off its target, so it cannot reach the next test. */
    remove(left: LeftListener) {
      const entry = left as Entry
      removers.get(entry.on)?.(entry.type, entry.listener, entry.capture)
      drop(entry)
    },
  }
}

/**
 * Whether a stack frame is the test's own code: a test file, a shared test helper, or
 * a script a test ran with `new Function` (V8 names that frame `eval at <the test>`).
 * The shared setup and dependencies are not.
 */
export function isTestFrame(frame: string): boolean {
  if (frame.includes('/node_modules/') || frame.includes('/integration/setup.ts')) return false
  return /\.test\.[cm]?[jt]sx?\b/.test(frame) || /\/website\/(src\/test|integration)\//.test(frame)
}

export const describeLeft = (left: readonly LeftListener[]): string =>
  left.map((l) => `${l.target} '${l.type}' added at ${l.addedAt}`).join('; ')
