/**
 * Native (OS) notification posting that works from an embedded instance pane.
 *
 * An instance pane is the full dashboard SPA inside a cross-origin <iframe>
 * (`InstancesViewport.srcFor`). In that frame `Notification.permission` reads
 * `'denied'`: the desktop's permission handler grants `notifications` to the
 * main frame only (`website/electron/permission-handler.js`,
 * MAIN_FRAME_ONLY_PERMISSIONS), and a browser tab denies it to a cross-origin
 * iframe on its own. So a page-context `new Notification(...)` in a pane is a
 * silent no-op, and a remote crew's approvals and finished turns never reach
 * the OS banner.
 *
 * The frame that DOES hold the grant is the parent. This module relays the note
 * there instead of widening the permission: an embedded pane posts an
 * `mc-native-notify` envelope to `window.parent`, and the parent
 * (`InstancesViewport` onMessage) validates the sender's origin against its
 * currently-warm tunnel ports (`resolveTunnelOrigin`) before constructing the
 * `Notification` itself. The pane keeps every one of its own guards (mute rule,
 * `document.hidden`, `silent`) -- only a note the pane would have shown is
 * relayed, so no policy is duplicated here. The parent is the gate.
 *
 * Two call sites: `hooks/useNativeNotification.ts` (bell notes, which is also
 * how an approval reaches the OS) and `hooks/websocket/turnCompletion.ts`
 * (chat finished).
 */
import { sliceCodePoints } from '../utils/codePoints'
import { isEmbeddedPane } from './embedded'
import { parseLoopbackOriginPort } from './tunnelOrigin'
import { appPathname, isRelayedPane } from './basePath'
import { isElectron } from './electron'
import { relayedHostOrigin } from './relayHubOrigin'

export const NATIVE_NOTIFY_TYPE = 'mc-native-notify'
export const NATIVE_NOTIFY_VERSION = 1

/** Bounds on the relayed strings; a banner never needs more. */
export const NATIVE_NOTIFY_MAX_TITLE = 200
export const NATIVE_NOTIFY_MAX_BODY = 1000
export const NATIVE_NOTIFY_MAX_TAG = 200

export interface NativeNotifyOptions {
  body?: string
  tag?: string
  /** OS sound. Defaults to true: WebAudio is the single source of sound. */
  silent?: boolean
  /** Pane-local URL; not relayed (the parent shows its own app icon). */
  icon?: string
  /**
   * Click payload. `url` is the note's deep link, read by the service worker's
   * `notificationclick`, so a banner that replaces a same-tag push banner keeps
   * the push banner's destination. Not relayed.
   */
  data?: { url?: string }
  /**
   * Names the banner for `closeNativeNotifications`, so it can be taken down
   * once what it announces is settled (a decided approval). Only a banner made
   * with the constructor (the desktop app, a browser without a service worker)
   * can be. Not relayed.
   */
  closeKey?: string
  /**
   * Which post under `closeKey` this banner is (a permission row's `mid`), for
   * a subject that a later post can take over. Not relayed.
   */
  closeVersion?: string
}

/** Wire shape a pane posts to its parent. */
export interface NativeNotifyEnvelope {
  type: typeof NATIVE_NOTIFY_TYPE
  v: typeof NATIVE_NOTIFY_VERSION
  title: string
  body: string
  tag: string
  silent: boolean
}

/**
 * The exact origin to relay to, or null when this frame must not relay.
 *
 * A note body is user content (an approval's tool name, a bell note's text),
 * so the relay is narrower than "any iframe": the embedding page must be a
 * loopback http origin -- the only shape an Instances hub parent can have
 * (`InstancesViewport.srcFor` loads panes from the hub's own loopback host, and
 * `tunnelOrigin.ts` is the parent-side mirror of this rule) -- and this frame
 * must be the full dashboard, not a `/embed/*` document, which the operator may
 * have authorised a different host to DISPLAY (`frame-ancestors`) but not to
 * receive notifications from. An iframe's `document.referrer` is its embedding
 * page's origin under the dashboard's `strict-origin-when-cross-origin` policy;
 * when the browser withholds it there is no target and nothing is sent. Never
 * `'*'`.
 */
export function relayTargetOrigin(): string | null {
  if (!isEmbeddedPane()) return null
  // A relayed pane has no referrer (the relay sends no-referrer) and a hub that
  // is not on loopback: it posts back to the origin the hub's own model came from.
  if (isRelayedPane()) return relayedHostOrigin()
  try {
    if (appPathname().startsWith('/embed/')) return null
    if (!document.referrer) return null
    const origin = new URL(document.referrer).origin
    return parseLoopbackOriginPort(origin) === null ? null : origin
  } catch {
    return null
  }
}

/**
 * Whether a call site may proceed to post a native notification.
 *
 * Embedded: true only when there is a relay target -- the pane's own permission
 * is irrelevant (it is denied by design) and the parent applies its own
 * `Notification.permission` check before posting. An embedded frame with no
 * relay target posts nothing (it could not anyway). Top-level: the usual
 * granted check.
 */
export function nativeNotificationPermitted(): boolean {
  if (isEmbeddedPane()) return relayTargetOrigin() !== null
  return typeof Notification !== 'undefined' && Notification.permission === 'granted'
}

/**
 * Post a native notification, or relay it to the parent when embedded.
 *
 * Never throws: Android Chrome throws "Illegal constructor" for page-context
 * Notification even with permission granted, and an uncaught throw on the
 * WebSocket message path kills the rest of the handler.
 */
export function postNativeNotification(title: string, options: NativeNotifyOptions = {}): void {
  const silent = options.silent ?? true
  if (isEmbeddedPane()) {
    const target = relayTargetOrigin()
    if (target === null) return
    try {
      const envelope: NativeNotifyEnvelope = {
        type: NATIVE_NOTIFY_TYPE,
        v: NATIVE_NOTIFY_VERSION,
        title: sliceCodePoints(String(title), 0, NATIVE_NOTIFY_MAX_TITLE),
        body: sliceCodePoints(String(options.body ?? ''), 0, NATIVE_NOTIFY_MAX_BODY),
        tag: sliceCodePoints(String(options.tag ?? ''), 0, NATIVE_NOTIFY_MAX_TAG),
        silent,
      }
      window.parent?.postMessage(envelope, target)
    } catch {
      /* never let the relay break the caller */
    }
    return
  }
  if (typeof Notification === 'undefined') return
  const { closeKey, closeVersion, ...shown } = options
  deliverNativeNotification(title, { ...shown, silent }, closeKey, closeVersion)
}

// Constructor-made banners by `closeKey`, each with its `closeVersion`. A
// banner leaves when it closes, by `closeNativeNotifications`, a click or the OS.
const openBanners = new Map<string, Map<Notification, string | undefined>>()

/** Stop tracking banners a new one with the same *tag* replaced: the OS already
 *  took them down without a `close` event, and closing one could take down
 *  the banner that replaced it. */
function forgetReplacedBanners(tag: string): void {
  for (const [closeKey, banners] of openBanners) {
    for (const banner of banners.keys()) if (banner.tag === tag) banners.delete(banner)
    if (banners.size === 0) openBanners.delete(closeKey)
  }
}

function keepBanner(banner: Notification, closeKey: string, closeVersion: string | undefined): void {
  const banners = openBanners.get(closeKey) ?? new Map<Notification, string | undefined>()
  openBanners.set(closeKey, banners.set(banner, closeVersion))
  banner.addEventListener('close', () => {
    banners.delete(banner)
    if (banners.size === 0 && openBanners.get(closeKey) === banners) openBanners.delete(closeKey)
  })
}

/**
 * Close the banners posted under *closeKey*, so a settled subject (a decided
 * approval) does not stay in the OS notification list. Given a *closeVersion*,
 * a banner posted with a different one stays: a later post took the subject
 * over (a new request under a retired card's id). Never throws.
 */
export function closeNativeNotifications(closeKey: string, closeVersion?: string): void {
  const banners = openBanners.get(closeKey)
  if (!banners) return
  for (const [banner, bannerVersion] of banners) {
    if (closeVersion && bannerVersion && closeVersion !== bannerVersion) continue
    banners.delete(banner)
    try {
      banner.close()
    } catch {
      /* already gone */
    }
  }
  if (banners.size === 0 && openBanners.get(closeKey) === banners) openBanners.delete(closeKey)
}

/**
 * Show an OS notification, preferring the service worker registration over the
 * page-context `new Notification(...)` constructor.
 *
 * The constructor throws "Illegal constructor" in an installed iOS PWA (and on
 * Android Chrome, #1828), where the OS only permits notifications through
 * `ServiceWorkerRegistration.showNotification()`. When a service worker is
 * registered we deliver through it; otherwise (a desktop browser with no active
 * registration) we fall back to the constructor. The desktop app always uses
 * the constructor: that is the call Electron renders as an OS banner
 * (electron/permission-handler.js `notifications`), while a service-worker
 * notification there can resolve without showing anything. Both paths swallow their
 * errors: an uncaught throw on the WebSocket message path kills the rest of the
 * handler, and an unsupported platform is not the caller's problem.
 */
function deliverNativeNotification(title: string, options: NotificationOptions, closeKey?: string, closeVersion?: string): void {
  const withConstructor = () => {
    try {
      const banner = new Notification(title, options)
      if (options.tag) forgetReplacedBanners(options.tag)
      if (closeKey) keepBanner(banner, closeKey, closeVersion)
    } catch {
      /* unsupported platform */
    }
  }
  if (!isElectron && typeof navigator !== 'undefined' && 'serviceWorker' in navigator) {
    // navigator.serviceWorker.ready never settles when registration failed or
    // was unregistered (stale-shell heal). Race against a timeout so the
    // constructor fallback fires instead of hanging silently.
    const SW_READY_TIMEOUT_MS = 2_000
    const timeout = new Promise<null>((resolve) => setTimeout(() => resolve(null), SW_READY_TIMEOUT_MS))
    Promise.race([navigator.serviceWorker.ready, timeout])
      .then((reg) => {
        if (reg) return reg.showNotification(title, options)
        withConstructor()
      })
      .catch(withConstructor)
    return
  }
  withConstructor()
}

/**
 * Parse an untrusted `postMessage` payload as a native-notify envelope.
 * Returns null unless every field has exactly the expected type. Origin is NOT
 * checked here -- the caller (`InstancesViewport` onMessage) has already
 * resolved `event.origin` to a warm tunnel before it reaches this.
 */
export function parseNativeNotifyEnvelope(data: unknown): NativeNotifyEnvelope | null {
  if (!data || typeof data !== 'object') return null
  const d = data as Record<string, unknown>
  if (d.type !== NATIVE_NOTIFY_TYPE || d.v !== NATIVE_NOTIFY_VERSION) return null
  if (typeof d.title !== 'string' || typeof d.body !== 'string' || typeof d.tag !== 'string') return null
  if (typeof d.silent !== 'boolean') return null
  return {
    type: NATIVE_NOTIFY_TYPE,
    v: NATIVE_NOTIFY_VERSION,
    title: sliceCodePoints(d.title, 0, NATIVE_NOTIFY_MAX_TITLE),
    body: sliceCodePoints(d.body, 0, NATIVE_NOTIFY_MAX_BODY),
    tag: sliceCodePoints(d.tag, 0, NATIVE_NOTIFY_MAX_TAG),
    silent: d.silent,
  }
}

/**
 * Parent side: post the banner for a note relayed by a warm instance pane.
 * The title carries the instance's name so a user with several crews can tell
 * them apart, and the tag is namespaced per instance so two crews' notes never
 * collapse onto one. Only posts when this (main) frame holds the grant; it
 * never prompts -- prompting belongs to a user gesture in Settings. `onClick`
 * runs when the user clicks the banner, so the caller can bring that
 * instance's tab forward: a banner that names a crew and then lands on
 * whichever tab was last active would not keep its own promise.
 */
export function postRelayedNativeNotification(
  instanceName: string,
  instanceId: string,
  note: NativeNotifyEnvelope,
  onClick?: () => void,
): boolean {
  if (typeof Notification === 'undefined' || Notification.permission !== 'granted') return false
  try {
    const n = new Notification(`${instanceName}: ${note.title}`, {
      body: note.body,
      tag: `${instanceId}:${note.tag}`,
      silent: note.silent,
    })
    if (onClick) n.onclick = onClick
    return true
  } catch {
    return false
  }
}
