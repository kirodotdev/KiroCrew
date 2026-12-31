/**
 * Safe stand-ins for the Web APIs that THROW in an opaque-origin document.
 *
 * A remote crew's pane opened through the hub's relay (RFC
 * rfc-remote-crew-pane-relay) is served under a CSP `sandbox` with no
 * `allow-same-origin`, so its origin is opaque (`self.origin === 'null'`). Each
 * API below throws `SecurityError` there (probed in Chromium, top level and
 * framed): the storage getters, IndexedDB `open`, Cache Storage,
 * `navigator.serviceWorker`, an http(s) `Worker`, `document.cookie`, the Locks
 * API and `navigator.storage.estimate`. One unguarded read anywhere in the SPA
 * aborts its module or crashes its component, so they are replaced here, once,
 * before any other module runs, rather than guarded at each caller.
 *
 * Imported first by `main.tsx` and active only in an opaque origin, so a direct
 * dashboard (and every jsdom test) is untouched. Each stand-in behaves like the
 * "nothing stored, nothing shared" answer the feature already handles:
 *  - storage: an in-memory `Storage`, per document (lost on reload, which an
 *    opaque document cannot persist past anyway);
 *  - IndexedDB `open`/`deleteDatabase`: a request that fails asynchronously, the
 *    way an unavailable database reports, instead of throwing synchronously;
 *  - Cache Storage: empty, and `open` rejects;
 *  - `navigator.serviceWorker`: no controller and no registrations, and
 *    `register` rejects;
 *  - an http(s) `Worker`: started through an opaque loader (a `data:` module or
 *    a `blob:` classic worker) that loads the real script by absolute URL;
 *  - `document.cookie`: empty, and writes are ignored;
 *  - Locks: granted at once (a single document has nothing to coordinate);
 *  - `navigator.storage`: an estimate of zero, and never persisted;
 *  - `BroadcastChannel`: kept, but a construction that throws gets a channel
 *    that delivers nothing (there are no sibling tabs to reach).
 */

/** Whether this document runs in an opaque origin. */
export function isOpaqueOrigin(scope: { origin?: string } = globalThis as { origin?: string }): boolean {
  return scope.origin === 'null'
}

function securityError(what: string): DOMException {
  return new DOMException(`${what} is not available in this relayed pane`, 'SecurityError')
}

/** A `Storage` held in memory. */
export class MemoryStorage implements Storage {
  private items = new Map<string, string>()
  get length(): number { return this.items.size }
  clear(): void { this.items.clear() }
  getItem(key: string): string | null { return this.items.has(String(key)) ? (this.items.get(String(key)) as string) : null }
  key(index: number): string | null { return [...this.items.keys()][index] ?? null }
  removeItem(key: string): void { this.items.delete(String(key)) }
  setItem(key: string, value: string): void { this.items.set(String(key), String(value)) }
  [name: string]: unknown
}

function throws(read: () => unknown): boolean {
  try {
    read()
    return false
  } catch {
    return true
  }
}

function define(target: object, name: string, value: unknown): void {
  Object.defineProperty(target, name, { value, configurable: true, writable: true })
}

/** An IDBRequest-shaped object that fails on the next task. */
function failedRequest(): IDBOpenDBRequest {
  const req = new EventTarget() as IDBOpenDBRequest & { error: DOMException | null }
  ;(req as { error: DOMException | null }).error = securityError('IndexedDB')
  ;(req as { readyState: string }).readyState = 'pending'
  setTimeout(() => {
    ;(req as { readyState: string }).readyState = 'done'
    const event = new Event('error')
    req.dispatchEvent(event)
    const handler = (req as { onerror?: ((e: Event) => void) | null }).onerror
    if (typeof handler === 'function') handler.call(req, event)
  }, 0)
  return req
}

/**
 * A Worker constructor that still starts an http(s) script in an opaque origin.
 *
 * The browser refuses `new Worker(httpUrl)` from an opaque document, but it runs
 * a worker whose own URL is opaque and which LOADS the real script by absolute
 * URL (probed in Chromium): a `data:` module that imports it, or a `blob:`
 * classic worker that calls `importScripts` on it. A blob MODULE worker does not
 * start, so modules take the data URL. The real script then runs with its own
 * http URL as its base, so its relative imports resolve as in a direct pane, and
 * the relay's open CORS admits the cross-origin load.
 *
 * The build emits worker URLs root-absolute (`/assets/x.worker.js`). In a
 * relayed pane that path is the HUB's, outside the capability prefix, so a
 * same-host URL not already under the prefix is rebased under it first.
 */
export function makeRelayWorker(NativeWorker: typeof Worker, baseUrl: string): typeof Worker {
  return new Proxy(NativeWorker, {
    construct(target, args: [string | URL, WorkerOptions | undefined]) {
      try {
        return Reflect.construct(target, args)
      } catch {
        const href = relayWorkerHref(String(args[0]), baseUrl)
        const options = args[1]
        const loader = options?.type === 'module'
          ? 'data:text/javascript,' + encodeURIComponent(`import ${JSON.stringify(href)}`)
          : URL.createObjectURL(new Blob([`importScripts(${JSON.stringify(href)})`], { type: 'text/javascript' }))
        return Reflect.construct(target, [loader, options])
      }
    },
  })
}

/** `<mount>/instance-pane/<capability>/`, the mount being the hub's proxy sub-path. */
const PANE_PREFIX = /^(?:\/[A-Za-z0-9._~-]+)*?\/instance-pane\/[^/]+\//

/** *raw* resolved against *baseUrl*, kept under the pane's capability prefix. */
export function relayWorkerHref(raw: string, baseUrl: string): string {
  const base = new URL(baseUrl)
  const url = new URL(raw, base)
  const prefix = PANE_PREFIX.exec(base.pathname)?.[0]
  if (prefix && url.host === base.host && !url.pathname.startsWith(prefix)) {
    url.pathname = prefix + url.pathname.replace(/^\/+/, '')
  }
  return url.href
}

/** A BroadcastChannel whose construction never throws. */
function makeSafeBroadcastChannel(Native: typeof BroadcastChannel): typeof BroadcastChannel {
  return new Proxy(Native, {
    construct(target, args: [string]) {
      try {
        return Reflect.construct(target, args)
      } catch {
        const quiet = new EventTarget() as BroadcastChannel
        define(quiet, 'name', String(args[0]))
        define(quiet, 'onmessage', null)
        define(quiet, 'onmessageerror', null)
        define(quiet, 'postMessage', () => {})
        define(quiet, 'close', () => {})
        return quiet
      }
    },
  })
}

/** Install every stand-in that this document needs. Returns their names. */
export function installOpaqueOriginShim(win: Window & typeof globalThis = window): string[] {
  const installed: string[] = []
  for (const name of ['localStorage', 'sessionStorage'] as const) {
    if (throws(() => win[name])) {
      define(win, name, new MemoryStorage())
      installed.push(name)
    }
  }
  const idb = (() => { try { return win.indexedDB } catch { return undefined } })()
  if (idb) {
    define(idb, 'open', () => failedRequest())
    define(idb, 'deleteDatabase', () => failedRequest())
    installed.push('indexedDB')
  }
  if (throws(() => win.caches)) {
    define(win, 'caches', {
      open: () => Promise.reject(securityError('Cache storage')),
      has: () => Promise.resolve(false),
      delete: () => Promise.resolve(false),
      keys: () => Promise.resolve([]),
      match: () => Promise.resolve(undefined),
    })
    installed.push('caches')
  }
  if (throws(() => win.navigator.serviceWorker)) {
    const container = new EventTarget()
    define(container, 'controller', null)
    define(container, 'ready', new Promise(() => {}))
    define(container, 'oncontrollerchange', null)
    define(container, 'onmessage', null)
    define(container, 'register', () => Promise.reject(securityError('Service workers')))
    define(container, 'getRegistration', () => Promise.resolve(undefined))
    define(container, 'getRegistrations', () => Promise.resolve([]))
    define(container, 'startMessages', () => {})
    Object.defineProperty(win.navigator, 'serviceWorker', { get: () => container, configurable: true })
    installed.push('serviceWorker')
  }
  if (typeof win.Worker === 'function') {
    define(win, 'Worker', makeRelayWorker(win.Worker, win.document.baseURI))
    installed.push('Worker')
  }
  if (throws(() => win.document.cookie)) {
    Object.defineProperty(win.document, 'cookie', { get: () => '', set: () => {}, configurable: true })
    installed.push('cookie')
  }
  const locks = (() => { try { return win.navigator.locks } catch { return undefined } })()
  if (locks) {
    define(locks, 'request', (name: string, a: unknown, b?: unknown) => {
      const callback = (typeof a === 'function' ? a : b) as ((lock: unknown) => unknown) | undefined
      return Promise.resolve().then(() => callback?.({ name, mode: 'exclusive' }))
    })
    define(locks, 'query', () => Promise.resolve({ held: [], pending: [] }))
    installed.push('locks')
  }
  const storage = (() => { try { return win.navigator.storage } catch { return undefined } })()
  if (storage) {
    define(storage, 'estimate', () => Promise.resolve({ usage: 0, quota: 0 }))
    define(storage, 'persisted', () => Promise.resolve(false))
    define(storage, 'persist', () => Promise.resolve(false))
    installed.push('storage')
  }
  if (typeof win.BroadcastChannel === 'function') {
    define(win, 'BroadcastChannel', makeSafeBroadcastChannel(win.BroadcastChannel))
    installed.push('BroadcastChannel')
  }
  return installed
}

if (typeof window !== 'undefined' && isOpaqueOrigin(window)) installOpaqueOriginShim(window)
