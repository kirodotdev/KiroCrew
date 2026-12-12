/**
 * The dashboard's URL base, fixed when the bundle was built.
 *
 * A build with `KIROCREW_BASE_PATH=/proxy/kirocrew` (see
 * website/scripts/lib/basePath.mjs) sets Vite's `base`, which Vite exposes here
 * as `import.meta.env.BASE_URL`. The stock build has `BASE_URL === '/'`, so
 * `BASE_PATH` is `''` and every helper below is the identity.
 *
 * The app calls the gateway with root-relative URLs (`fetch('/api/...')`,
 * `new WebSocket(`${proto}//${host}/api/ws`)`). Under a sub-path those escape
 * the mount, so {@link installBasePathShims} prefixes them once, at the
 * transport, and {@link installBasePathDomShims} does the same for URLs written
 * into the DOM, instead of at every call site. A dynamic `import()` and a
 * `location` navigation reach neither hook, so those call sites use
 * {@link withBase}; basePath.test.ts guards that.
 */

/** `import.meta.env.BASE_URL` without its trailing slash; `''` at the root. */
export const BUILD_BASE_PATH: string = toBasePath(import.meta.env.BASE_URL)

/** A relayed pane's runtime base in a document path: the hub's public mount (a
 *  proxy sub-path such as `/proxy/kirocrew`, unreserved characters only, as the
 *  gateway accepts in `dashboard.url`), then `/instance-pane/<capability>`. The
 *  first such prefix wins. */
const RELAYED_BASE = /^((?:\/[A-Za-z0-9._~-]+)*?\/instance-pane\/[^/]+)(?:\/|$)/

/**
 * The base path to use at RUNTIME, which differs from the build-time base only
 * for a relayed pane. The dashboard SPA is built once with a fixed base
 * ({@link BUILD_BASE_PATH}, usually `''`), but the SAME bundle is also served
 * through the pane relay at `/instance-pane/<capability>/` on the hub's own
 * origin. There its root-relative calls (`/api`, `/assets`, the WebSocket) would
 * escape the capability prefix and hit the hub instead of being relayed, so the
 * base must be read from the URL the bundle was actually loaded at, not baked in.
 *
 * When this document's path is under the relay prefix, the runtime base is
 * `<mount>/instance-pane/<capability>` ({@link RELAYED_BASE}); otherwise it is the
 * build-time base. Computed once at module load from `window.location`.
 */
export function resolveRuntimeBasePath(
  pathname: string = typeof window === 'undefined' ? '/' : window.location.pathname,
  buildBase: string = BUILD_BASE_PATH,
): string {
  const relayed = RELAYED_BASE.exec(pathname)?.[1]
  return relayed ?? buildBase
}

/**
 * The effective base path: the runtime base for a relayed pane, else the
 * build-time base. Every base-path helper and the boot shims read this, so the
 * relayed pane and the stock dashboard share one value.
 */
export const BASE_PATH: string = resolveRuntimeBasePath()

/**
 * Whether THIS document is a relayed pane: it was loaded under the pane relay's
 * `/instance-pane/<capability>/` prefix, on the hub's origin and inside the relay's
 * opaque sandbox. Read from {@link BASE_PATH}, which is the same signal the
 * request shims use, so there is one definition of "relayed".
 */
export function isRelayedPane(base: string = BASE_PATH): boolean {
  return RELAYED_BASE.exec(base)?.[1] === base
}

/**
 * The base a FRAME DOCUMENT (a widget, an artifact, an MCP App page) may name.
 * In a relayed pane the runtime base is `<mount>/instance-pane/<capability>`, a
 * live bearer credential, and a document written from model content must never
 * carry it (its script could read and send it). There the hub's public mount is
 * used: a frame document resolves its URLs against the hub's address, so the
 * hub's own static path under that mount serves them, without the capability.
 * Everywhere else it is the runtime base.
 */
export function frameDocumentBase(base: string = BASE_PATH): string {
  return isRelayedPane(base) ? hubMount(base) : base
}

/** The hub's public mount in a relayed pane's base: what precedes the first
 *  `/instance-pane/` segment ({@link RELAYED_BASE}), `''` at the hub's root. */
function hubMount(base: string): string {
  return /^((?:\/[A-Za-z0-9._~-]+)*?)\/instance-pane\//.exec(base)?.[1] ?? ''
}

/**
 * *html* with every occurrence of the relayed pane's base replaced by the
 * hub's mount ({@link frameDocumentBase}): the last line before a frame document
 * leaves the pane, so no builder that used the runtime base can leak it.
 */
export function withoutPaneBase(html: string, base: string = BASE_PATH): string {
  return isRelayedPane(base) ? html.split(base).join(hubMount(base)) : html
}

/** Turn Vite's `BASE_URL` (`/` or `/a/b/`) into the `/a/b` form, `''` for root. */
export function toBasePath(baseUrl: string | undefined): string {
  const trimmed = (baseUrl ?? '/').replace(/\/+$/, '')
  return trimmed.startsWith('/') ? trimmed : ''
}

function hasBase(pathname: string, base: string): boolean {
  return pathname === base || pathname.startsWith(`${base}/`)
}

/**
 * `window.location.pathname` with the base removed, so a check like
 * `startsWith('/embed/')` reads the app route in a sub-path build too. Code
 * inside the router should use its `location`, which already has no base.
 */
export function appPathname(pathname: string = window.location.pathname, base: string = BASE_PATH): string {
  if (base === '' || !hasBase(pathname, base)) return pathname
  return pathname.slice(base.length) || '/'
}

/** The `basename` for the router: `undefined` at the root (the router default). */
export function routerBasename(base: string = BASE_PATH): string | undefined {
  return base === '' ? undefined : base
}

/**
 * Prefix a root-relative path (`/chat`, `/api/x?y`) with the base. Anything
 * else (relative, protocol-relative, absolute URL) and a path already under the
 * base is returned unchanged.
 */
export function withBase(path: string, base: string = BASE_PATH): string {
  if (base === '' || !path.startsWith('/') || path.startsWith('//')) return path
  const end = path.search(/[?#]/)
  const pathname = end === -1 ? path : path.slice(0, end)
  return hasBase(pathname, base) ? path : `${base}${path}`
}

/**
 * {@link withBase} for anything a transport accepts: a root-relative path, or
 * an absolute http(s)/ws(s) URL on this page's own host. Other hosts are left
 * alone, so a call to a third-party origin is never rewritten.
 */
export function rebaseUrl(url: string, host: string, base: string = BASE_PATH): string {
  if (base === '') return url
  if (url.startsWith('/')) return withBase(url, base)
  let parsed: URL
  try {
    parsed = new URL(url)
  } catch {
    return url
  }
  if (!/^(https?|wss?):$/.test(parsed.protocol) || parsed.host !== host) return url
  if (hasBase(parsed.pathname, base)) return url
  parsed.pathname = `${base}${parsed.pathname}`
  return parsed.toString()
}

type ShimWindow = Pick<typeof globalThis, 'fetch' | 'WebSocket' | 'EventSource' | 'Request'> & {
  XMLHttpRequest?: { prototype: Pick<XMLHttpRequest, 'open'> }
  location: { host: string }
}

function wrapConstructor<T extends abstract new (...args: never[]) => unknown>(
  ctor: T,
  rebase: (url: string) => string,
): T {
  return new Proxy(ctor, {
    construct(target, args: unknown[], newTarget) {
      const [first, ...rest] = args
      const url = typeof first === 'string' || first instanceof URL ? rebase(String(first)) : first
      return Reflect.construct(target, [url, ...rest], newTarget) as object
    },
  })
}

/**
 * Route `fetch`, `XMLHttpRequest`, `WebSocket` and `EventSource` through the base. A no-op that
 * returns `false` when the bundle was built for the root, so the stock build
 * keeps the browser's own transports untouched.
 */
export function installBasePathShims(win: ShimWindow = window, base: string = BASE_PATH): boolean {
  if (base === '') return false
  const rebase = (url: string) => rebaseUrl(url, win.location.host, base)
  const nativeFetch = win.fetch.bind(win)
  const NativeRequest = win.Request
  win.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
    if (typeof input === 'string' || input instanceof URL) return nativeFetch(rebase(String(input)), init)
    if (input instanceof NativeRequest) {
      const next = rebase(input.url)
      return nativeFetch(next === input.url ? input : new NativeRequest(next, input), init)
    }
    return nativeFetch(input, init)
  }) as typeof fetch
  if (win.XMLHttpRequest) {
    const open = win.XMLHttpRequest.prototype.open as (this: XMLHttpRequest, method: string, url: string | URL, ...rest: unknown[]) => void
    win.XMLHttpRequest.prototype.open = function (this: XMLHttpRequest, method: string, url: string | URL, ...rest: unknown[]) {
      open.call(this, method, rebase(String(url)), ...rest)
    } as XMLHttpRequest['open']
  }
  if (win.WebSocket) win.WebSocket = wrapConstructor(win.WebSocket, rebase)
  if (win.EventSource) win.EventSource = wrapConstructor(win.EventSource, rebase)
  return true
}

/** URL-valued attributes the app writes with root-relative paths. */
const urlAttributes = new Set(['src', 'href', 'poster', 'action'])

/** Element interface -> its URL-valued property, for code that sets `el.src = ...`. */
type Ctor = { prototype: object } | undefined
function urlProperties(w: Record<string, unknown>): ReadonlyArray<readonly [Ctor, string]> {
  const c = (x: unknown) => x as Ctor
  return [
    [c(w.HTMLImageElement), 'src'],
    [c(w.HTMLScriptElement), 'src'],
    [c(w.HTMLIFrameElement), 'src'],
    [c(w.HTMLSourceElement), 'src'],
    [c(w.HTMLMediaElement), 'src'],
    [c(w.HTMLVideoElement), 'poster'],
    [c(w.HTMLAnchorElement), 'href'],
    [c(w.HTMLLinkElement), 'href'],
  ]
}

type DomShimWindow = {
  location: { host: string }
  open?: (url?: string | URL, ...rest: string[]) => unknown
  Element: { prototype: Element }
} & Record<string, unknown>

/**
 * Route URLs the app writes into the DOM (`<img src="/api/...">`,
 * `<a href="/chat">`, `el.src = ...`, `window.open('/x')`) through the base, the
 * same way {@link installBasePathShims} does for transports. React writes these
 * attributes through `setAttribute`, so one hook covers every rendered element.
 * A no-op that returns `false` in the stock build.
 */
export function installBasePathDomShims(win: DomShimWindow = window as unknown as DomShimWindow, base: string = BASE_PATH): boolean {
  if (base === '') return false
  const rebase = (url: string) => rebaseUrl(url, win.location.host, base)
  const proto = win.Element.prototype
  const nativeSetAttribute = proto.setAttribute
  proto.setAttribute = function setAttribute(this: Element, name: string, value: string) {
    const next = urlAttributes.has(name.toLowerCase()) ? rebase(String(value)) : value
    return nativeSetAttribute.call(this, name, next)
  }
  for (const [ctor, prop] of urlProperties(win)) {
    const desc = ctor && Object.getOwnPropertyDescriptor(ctor.prototype, prop)
    if (!ctor || !desc?.set || !desc.configurable) continue
    const nativeSet = desc.set
    Object.defineProperty(ctor.prototype, prop, {
      ...desc,
      set(this: Element, value: string) { nativeSet.call(this, rebase(String(value))) },
    })
  }
  // `new Audio(url)` sets `src` inside the constructor, past the setter hook.
  const NativeAudio = win.Audio as (abstract new (...args: never[]) => unknown) | undefined
  if (typeof NativeAudio === 'function') win.Audio = wrapConstructor(NativeAudio, rebase)
  if (typeof win.open === 'function') {
    const nativeOpen = win.open.bind(win)
    win.open = (url?: string | URL, ...rest: string[]) =>
      nativeOpen(url == null ? url : rebase(String(url)), ...rest)
  }
  return true
}
