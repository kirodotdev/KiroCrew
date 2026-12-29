/**
 * The scoped-API layer of the app SDK: a permission-fenced HTTP client, the host
 * bridges, and the context every SDK hook reads.
 *
 * Deliberately NOT re-exported from `./index`. That barrel is the surface
 * third-party apps resolve -- `chatProtocolBoundary.test.ts` holds every value
 * export of it in exact agreement with `public/vendor/kirocrew-app-sdk.mjs` -- so
 * a name placed there is PUBLISHED, and publishing later is additive while
 * un-publishing is a break. `AppScopedApiProvider`'s consumers are two
 * host-internal builtin pages that can import this path directly, so there is
 * nothing an external app needs here yet. Same reasoning as `./identity`.
 *
 * `AppApiProvider` stays on the barrel: it is already published, and `AppHost`
 * mounts it for installed apps.
 */
import { createContext, useContext, type ReactNode } from 'react'
import React from 'react'
import { noteStaleOwnerResponse } from '../api/staleOwnerSignal'
import { noteSessionExpiredResponse } from '../api/sessionExpirySignal'
import { AcceptedBodyUnreadable, ApiError } from '../api/apiError'
import { AppApiPermissionError } from './apiError'
import { ComposerSpotCallerContext, callsComposerSpots, spotWriteAllowed } from './composerSpots'
import { useAppIdentity } from './identity'
import type { SlotPush } from './slotPush'

export interface AppApi {
  /** Unparsed successful response for downloads or streaming; HTTP failures still throw AppApiError.
   * The caller owns reading/cancelling the body and should supply an AbortSignal for streams.
   */
  raw(path: string, init?: RequestInit): Promise<Response>
  /** Request with a JSON response, scoped to declared permissions. Body is passed through unchanged. */
  request<T = unknown>(path: string, init?: RequestInit): Promise<T>
  /** GET request scoped to declared permissions. */
  get<T = unknown>(path: string, init?: RequestInit): Promise<T>
  /** POST JSON request scoped to declared permissions. */
  post<T = unknown>(path: string, body?: unknown, init?: RequestInit): Promise<T>
  /** PUT JSON request scoped to declared permissions. */
  put<T = unknown>(path: string, body?: unknown, init?: RequestInit): Promise<T>
  /** PATCH JSON request scoped to declared permissions. */
  patch<T = unknown>(path: string, body?: unknown, init?: RequestInit): Promise<T>
  /** DELETE request scoped to declared permissions. */
  del<T = unknown>(path: string, init?: RequestInit): Promise<T>
}

/** HTTP failures from AppApi. Network, abort and JSON parsing errors retain their original types. */
export interface AppApiError extends Error {
  readonly status: number
  readonly body: string
}

/** A scoped non-2xx. Extends the dashboard's own typed error so the chat-core
 *  send wire (`err instanceof ApiError`) reads it as a refusal carrying the
 *  status, while keeping the `AppApiError` name and `API <status>: <body>`
 *  message apps have always seen. One spelling for "scoped non-2xx". */
class ScopedApiError extends ApiError implements AppApiError {
  constructor(status: number, body: string, authRequired = false) {
    super(status, `API ${status}: ${body}`, body, authRequired)
    this.name = 'AppApiError'
  }
}

export interface AppPermissions {
  api: string[]
  events: string[]
  /** The `permissions.browser` verbs the owner approved (`view`, `read`, `act`);
   *  absent on a host that predates it or for an app that declares none. */
  browser?: string[]
}

/**
 * Whether a newer version of this app is already published.
 *
 * The host reads this from the caches it already keeps, so it costs no network
 * call and may be older than the registry. `checkedAt` is when that cache was
 * last written, which is what lets an app say "last checked an hour ago"
 * instead of implying the answer is current; it is `null` when the host knows
 * the version but could not read the cache's timestamp.
 *
 * Advisory. It is what a surface SHOWS, never a licence to act: applying an
 * update re-resolves the app's source server-side.
 */
export interface AppUpdate {
  /** Whether `latestVersion` is strictly newer than the installed one. False
   *  whenever the comparison cannot be made, so an update nobody can confirm is
   *  never announced. */
  available: boolean
  /** The newest version the host has seen published for this app. */
  latestVersion: string
  /** ISO-8601 instant the host's cache was written, or null if unreadable. */
  checkedAt: string | null
}

export interface AppInfo {
  name: string
  version: string
  permissions: AppPermissions
  /** Whether the app is turned on, as the host last read it; absent when the host
   *  does not say (treat as on). The SDK's `BrowserView` stops once it is false. */
  enabled?: boolean
  /** Whether the app's host surface is currently visible. A routed page is
   *  visible (`true`) unless the shell keeps it running after the person left
   *  (`useKeepAlive`); that page and a body-owning side-panel tab stay mounted
   *  while hidden and read this to pause polling or release global keys. While
   *  it is false the SDK's own paths to shared dashboard state wait: `navigate`,
   *  `openChat` and `ChatPanel`'s session switch. Absent on hosts that predate the
   *  flag — treat `undefined` as `true`. */
  active?: boolean
  /**
   * Update state for this app, when the host has an answer.
   *
   * ABSENT means the host has not consulted anything yet — not that the app is
   * current. Those are different claims, and rendering the first as the second
   * tells the user "up to date" on no evidence. Treat `undefined` as unknown
   * and show nothing; only `update.available === false` means "nothing newer".
   * Also absent on hosts that predate this field.
   */
  update?: AppUpdate
  /**
   * The chat session this host surface is bound to: the same key the scoped
   * client sends as `X-Session-Key`. Present when the host binds a session (a
   * `contributes.panelTabs` side-panel tab, a session control); ABSENT on a
   * routed `ui.pages` page, which is not session-scoped. A side-panel tab uses
   * it to show the data that belongs to its own chat.
   */
  session?: AppSession
}

/** A hidden host surface (a kept app page the person left, a side-panel tab out of
 *  view) does not move the dashboard the person is using. True when *active* is
 *  false, after saying so on the console, the only signal an app has. */
export function navigationHeldWhileHidden(active: boolean, app: string, path: string): boolean {
  if (active) return false
  // eslint-disable-next-line no-console -- the app asked to navigate and nothing happened; say why
  console.warn(`[app-sdk] ${app}: navigation to ${path} ignored while the app's page is hidden`)
  return true
}

/** The session key a routed `ui.pages` page sends (InstalledAppSurface); not a chat. */
const ROUTED_PAGE_SESSION_KEY = 'dashboard:ui'

export interface AppSession {
  /** Session key, e.g. `dashboard:chat-2-1787502679`. */
  sessionKey: string
}

export interface AppSdkContextValue {
  api: AppApi
  info: AppInfo
  subscribe: (event: string, cb: (data: unknown) => void) => () => void
  /** Moves the dashboard; does nothing while the host surface is hidden. */
  navigate: (path: string) => void
  /** Whether the host surface is on screen right now; absent on hosts that do not say. */
  isActive?: () => boolean
  /** `isActive`, and false for good once the app's page has left the document: a page can
   *  be unmounted without a render as inactive first. */
  isOnScreen?: () => boolean
  notify: (message: string, opts?: { type?: 'info' | 'success' | 'error' }) => void
  /** The host's per-slot change signal; absent when the host has none (see slotPush.ts). */
  slotPush?: SlotPush
  /** Create or reopen the person's chat the app's manifest `permissions.chatLaunch`
   *  declares; resolves to its slot key. Behind `useChatLauncher().createChat`. */
  launchChat?: (opts: ChatLaunchCreate) => Promise<string>
}

/** One app-launched chat, as `useChatLauncher().createChat` passes it on. */
export interface ChatLaunchCreate {
  slotKey: string
  agent: string
  title?: string
  folderId?: string
  memoryMode?: string
  resume?: string
}

export const AppSdkContext = createContext<AppSdkContextValue | null>(null)

export function useCtx(): AppSdkContextValue {
  const ctx = useContext(AppSdkContext)
  if (!ctx) throw new Error('useAppApi() must be used inside <AppApiProvider>')
  return ctx
}


/** The leading mark of an entry that names one path and no child (`=/api/apps`),
 *  as `token_auth_app_scope.EXACT_API_ENTRY_MARK`. Seam level 7. */
const EXACT_API_ENTRY_MARK = '='

/** Whether a NORMALIZED pathname matches one of the declared API patterns.
 *  Mirrors token_auth._api_pattern_matches: trailing wildcards are interpreted,
 *  a `*` part before the last one stands for exactly one non-empty segment
 *  (seam level 23), an entry marked exact matches only itself, and there are
 *  no implicit feature grants. */
function matchesDeclared(allowedPaths: readonly string[], normalized: string): boolean {
  return allowedPaths.some(entry => {
    let pattern = entry.trim()
    if (!pattern) return false
    if (pattern.startsWith(EXACT_API_ENTRY_MARK)) {
      const exact = pattern.slice(EXACT_API_ENTRY_MARK.length)
      return exact !== '' && normalized === exact
    }
    const parts = pattern.split('/')
    if (parts.slice(0, -1).includes('*')) {
      const segments = normalized.split('/')
      for (let i = 0; i < parts.length - 1; i++) {
        if (parts[i] !== '*') continue
        if (!segments[i]) return false
        parts[i] = segments[i]
      }
      pattern = parts.join('/')
    }
    if (pattern.endsWith('/*')) {
      const base = pattern.slice(0, -2)
      return normalized === base || normalized.startsWith(base + '/')
    }
    if (pattern.endsWith('*')) return normalized.startsWith(pattern.slice(0, -1))
    return normalized === pattern || normalized.startsWith(pattern + '/')
  })
}

/** Whether the scoped client would let `path` through for these declared
 *  patterns -- the same answer its request check gives, without throwing. A
 *  component uses it to hide a control whose request would be refused (the
 *  ChatEmbed attach control reads it for `/api/upload/file`). */
export function apiPathAllowed(allowedPaths: readonly string[], path: string): boolean {
  // Backslashes are inspected only before `?`/`#`: the URL parser treats `\`
  // like `/` in the authority/path portion, while a `\` inside a query or
  // fragment value is inert data (e.g. a regex parameter).
  if (/^(?:https?:)?[/\\]{2}/i.test(path) || path.split(/[?#]/, 1)[0].includes('\\')) return false
  return matchesDeclared(allowedPaths, new URL(path, 'http://localhost').pathname)
}

/** The refusal for a path the app's `permissions.api` does not admit: the
 *  developer diagnostic names the path to declare and what is declared. One
 *  spelling for every SDK surface that checks a path before it sends. */
export function permissionDenied(appName: string, path: string, allowedPaths: readonly string[], appLabel: string): AppApiPermissionError {
  return new AppApiPermissionError(`[app-sdk] App "${appName}" not permitted to access ${path}. Declared: [${allowedPaths.join(', ')}]`, appLabel)
}

/** Throws for a startup component that calls `useComposerSpots`: its box beside send is
 *  display-only, so it never sends for the person (#27715) and writes only to its own
 *  app routes (`spotWriteAllowed`). */
export function refuseSendBesideSend(caller: string | undefined, appLabel: string): void {
  if (caller && callsComposerSpots(caller)) {
    throw new AppApiPermissionError(`[app-sdk] App "${appLabel}" draws beside send, so it may not send for the person or write outside its own app routes`, appLabel)
  }
}

/** The one wire under the scoped client and the chat launcher: send a request
 *  whose path is already scoped (the client's declared paths, or the launcher's
 *  create the gateway holds to `chatLaunch`), and throw a scoped non-2xx. */
async function sendScoped(path: string, init: RequestInit): Promise<Response> {
  const res = await fetch(path, init)
  noteSessionExpiredResponse(res)
  if (!res.ok) {
    const text = await res.text().catch(() => res.statusText)
    // A stale pre-owner session denial raises the dashboard's re-auth prompt
    // (installed by api/client); in a document without it — the vendored
    // iframe copy of this SDK — detection is a no-op and the throw below is
    // unchanged either way.
    noteStaleOwnerResponse(res.status, text)
    // The gateway's own signed-out 403, read the way api/client reads it, so
    // a caller can tell "sign in again" from any other refusal (#20398).
    throw new ScopedApiError(res.status, text, res.status === 403 && res.headers.get('X-Auth-Required') === 'true')
  }
  return res
}

function createScopedApi(
  allowedPaths: string[], appName: string, sessionKey: string | undefined, appLabel: string, spotCaller: string | undefined,
): AppApi {
  const check = (path: string): string => {
    // Reject absolute and protocol-relative URLs to prevent SSRF. Backslashes
    // are rejected too: the URL parser treats `\` like `/`, so `/\evil.com` or
    // `\\evil.com` would otherwise be parsed as a protocol-relative authority.
    // Only the portion before `?`/`#` is inspected: a `\` in a query value is data.
    if (/^(?:https?:)?[/\\]{2}/i.test(path) || path.split(/[?#]/, 1)[0].includes('\\')) {
      throw new Error(`[app-sdk] Absolute URLs are not allowed: ${path}`)
    }
    // Normalize BEFORE the allowlist check so `..` traversal cannot escape the
    // declared scope (e.g. `/api/apps/x/../../secret` → `/api/secret`).
    const parsed = new URL(path, 'http://localhost')
    const normalized = parsed.pathname
    if (!matchesDeclared(allowedPaths, normalized)) {
      throw permissionDenied(appName, normalized, allowedPaths, appLabel)
    }
    return normalized + parsed.search
  }

  const rawFetch = async (path: string, init?: RequestInit): Promise<Response> => {
    const safePath = check(path)
    if (!spotWriteAllowed(init?.method ?? 'GET', safePath.split('?', 1)[0], appName)) refuseSendBesideSend(spotCaller, appLabel)
    // Restricted-session checks read this header. Only the host may select it:
    // accepting an app's override could attribute a restricted write to another
    // session. A host without a binding cannot validate a caller-selected key.
    const headers = new Headers(init?.headers)
    if (sessionKey) {
      headers.set('X-Session-Key', sessionKey)
    } else if (headers.has('X-Session-Key')) {
      throw new Error('[app-sdk] X-Session-Key requires a host session binding')
    }
    return sendScoped(safePath, { ...init, headers })
  }

  const jsonFetch = async <T,>(path: string, init?: RequestInit): Promise<T> => {
    const res = await rawFetch(path, init)
    // An empty-body response is not JSON — res.json() would throw a SyntaxError
    // (e.g. a 204 No Content on DELETE, or a 200 with an empty body and no
    // Content-Length header). Read the body as text and only parse when it is
    // non-empty, so any empty body returns undefined regardless of status or
    // whether a Content-Length: 0 header was sent.
    if (res.status === 204 || res.status === 205) {
      return undefined as T
    }
    // Past this point the server has ACCEPTED the request; a body that cannot
    // be read (stream cut) or parsed is a lost receipt, not a failed request.
    // Tag it so a send path can tell it from a request that never left (which
    // `fetch` also reports as a `TypeError`) and not offer a duplicate retry.
    let text: string
    try {
      text = await res.text()
    } catch (e) {
      throw new AcceptedBodyUnreadable(e, res)
    }
    if (text.trim() === '') {
      return undefined as T
    }
    try {
      return JSON.parse(text) as T
    } catch (e) {
      throw new AcceptedBodyUnreadable(e, res)
    }
  }

  const jsonRequest = <T,>(path: string, method: string, body: unknown, init?: RequestInit): Promise<T> => {
    const headers = new Headers(init?.headers)
    if (!headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
    return jsonFetch<T>(path, {
      ...init, method, headers,
      body: body != null ? JSON.stringify(body) : undefined,
    })
  }

  // A session this app's page creates names the app (`embed_app`), the way the
  // embed's own send does: the request carries the person's session, so only
  // this client knows which app asks. The gateway records it on a conversation
  // the create begins, so uninstalling the app resets that conversation.
  const namingApp = (path: string, body: unknown): unknown => {
    const plain = body == null || (typeof body === 'object' && !Array.isArray(body))
    const creates = new URL(path, 'http://localhost').pathname === '/api/chat/slots'
    return plain && creates ? { ...((body ?? {}) as Record<string, unknown>), embed_app: appName } : body
  }

  return {
    raw: rawFetch,
    request: (path, init) => jsonFetch(path, init),
    get: (path, init) => jsonFetch(path, { ...init, method: 'GET' }),
    post: (path, body, init) => jsonRequest(path, 'POST', namingApp(path, body), init),
    put: (path, body, init) => jsonRequest(path, 'PUT', body, init),
    patch: (path, body, init) => jsonRequest(path, 'PATCH', body, init),
    del: (path, init) => jsonFetch(path, { ...init, method: 'DELETE' }),
  }
}

/**
 * The host-mediated create behind `useChatLauncher().createChat`.
 *
 * Not through the scoped client: the page declares no `/api/chat/slots`. The
 * create names the app (`app_launch`, and `embed_app` as the scoped client's own
 * create does), and the gateway holds it to that app's `permissions.chatLaunch`:
 * the declared key prefix, agents, folder and memory modes, nothing else, never a
 * slot another app or the person owns (`dashboard/app_chat_launch.py`).
 */
function createChatLauncher(
  appName: string, sessionKey: string | undefined, appLabel: string, spotCaller: string | undefined,
): (opts: ChatLaunchCreate) => Promise<string> {
  return async opts => {
    refuseSendBesideSend(spotCaller, appLabel)
    // The host's binding, as the scoped client sends it, so a restricted-session
    // check sees the surface the launch came from.
    const headers = new Headers({ 'Content-Type': 'application/json' })
    if (sessionKey) headers.set('X-Session-Key', sessionKey)
    const res = await sendScoped('/api/chat/slots', {
      method: 'POST',
      headers,
      body: JSON.stringify({
        name: opts.slotKey,
        agent: opts.agent,
        memory_mode: opts.memoryMode ?? 'persistent',
        ...(opts.title ? { title: opts.title } : {}),
        ...(opts.folderId ? { folder_id: opts.folderId } : {}),
        ...(opts.resume ? { resume: opts.resume } : {}),
        app_launch: appName,
        embed_app: appName,
      }),
    })
    const slot = await res.json().catch(() => null) as { key?: unknown } | null
    return typeof slot?.key === 'string' && slot.key ? slot.key : opts.slotKey
  }
}

/**
 * Stable defaults for the three props every caller was hand-writing identically.
 *
 * Module-scope constants, not inline literals: the provider memoizes its context
 * value on these by identity, so a fresh array or arrow per render would rebuild
 * the scoped API client on every repaint.
 */
const NO_EVENTS: string[] = []
/** An app that subscribes to nothing. Returns an unsubscribe because `useAppEvents`
 *  hands its result straight to React as the effect cleanup, and a cleanup that is a
 *  real function keeps that contract honest — React tolerates `undefined` there, so
 *  this is about the contract, not about avoiding a crash. */
const noopSubscribe = () => () => {}
/** The host's own toast bus, which AppHost and spec-builder each hand-wrote. */
const hostNotify = (message: string, opts?: { type?: 'info' | 'success' | 'error' }) => {
  window.dispatchEvent(new CustomEvent('mc:notify', { detail: { message, ...opts } }))
}

/**
 * The scoped-API layer: a permission-fenced API client plus the host bridges,
 * published to every SDK hook.
 *
 * Mount this alone when the page already HAS identity — a builtin page does,
 * from `BuiltinAppRoute` — and mount `AppApiProvider` (which composes identity
 * with this) when it does not, which is the installed-app case.
 *
 * `navigateFn` stays a required injected prop and gets no default on purpose.
 * A default would mean this module importing a router, and the SDK does not own
 * routing: it is resolved to the host's real navigator by whoever mounts the
 * provider. `window.location.assign` would not do as a default either — it
 * reloads the whole dashboard.
 *
 * `appName` is optional and resolves explicit prop → identity context. Pass it
 * for a component that must render in isolation (its own unit test mounts it
 * with no route above); omit it on a page under `BuiltinAppRoute`, which
 * publishes the id the host minted.
 */
export function AppScopedApiProvider({
  allowedApiPaths,
  navigateFn,
  appName,
  appDisplayName,
  appVersion = '0.0.0',
  appUpdate,
  allowedEvents = NO_EVENTS,
  active = true,
  subscribeFn = noopSubscribe,
  notifyFn = hostNotify,
  sessionKey,
  slotPush,
  approvedBrowserVerbs,
  appEnabled,
  children,
}: {
  allowedApiPaths: string[]
  navigateFn: (path: string) => void
  appName?: string
  /**
   * What the user calls this app (the manifest's display name). `appName` is
   * the app's ID and stays the key for permissions, event scoping and the
   * developer-facing warnings; this is only for copy shown to the USER -- the
   * permission-denied refusal row names the app by it. Omitted, the id is used.
   */
  appDisplayName?: string
  appVersion?: string
  /** Published as `info.update`. Omitted when the host has no cached answer,
   *  which an app must read as unknown rather than as "nothing newer". */
  appUpdate?: AppUpdate
  allowedEvents?: string[]
  /** Whether the app's host surface is currently visible; published as
   *  `info.active`. A routed page is always visible, so `true` is the default. */
  active?: boolean
  subscribeFn?: (event: string, cb: (data: unknown) => void) => () => void
  notifyFn?: (message: string, opts?: { type?: 'info' | 'success' | 'error' }) => void
  /**
   * Session the hosted surface is scoped to, sent as `X-Session-Key` on every
   * scoped request. Omitted by a full-page surface, which is not session-scoped;
   * where the host knows the session, passing it is what lets the backend's
   * restricted-session guard fire, since that guard fails open on absence.
   */
  sessionKey?: string
  /** The host's per-slot change signal (slotPush.ts). Omitted, embeds poll. */
  slotPush?: SlotPush
  /** Published as `info.permissions.browser`: the owner-approved browser verbs. */
  approvedBrowserVerbs?: string[]
  /** Published as `info.enabled`: whether the app is turned on. */
  appEnabled?: boolean
  children: ReactNode
}) {
  const identity = useAppIdentity()
  const spotCaller = useContext(ComposerSpotCallerContext)?.name
  const resolvedName = appName ?? identity?.appId
  if (!resolvedName) {
    // Loud rather than an empty name: `info.name` labels every permission
    // refusal the scoped client throws, and a nameless one is unattributable.
    throw new Error(
      '[app-sdk] <AppScopedApiProvider> could not resolve an app name. Render it under ' +
        'an <AppIdentityProvider> (a builtin page gets one from BuiltinAppRoute), or pass appName.',
    )
  }
  const apiKey = JSON.stringify(allowedApiPaths)
  const eventsKey = JSON.stringify(allowedEvents)
  // Serialized for the same reason the two lists above are: the host rebuilds
  // this object from a fetch, so a fresh identity every render would rebuild
  // the context — and with it the scoped API client — on every render.
  const updateKey = JSON.stringify(appUpdate ?? null)
  const browserKey = JSON.stringify(approvedBrowserVerbs ?? null)
  // Read at call time, so a navigate an app kept from an earlier render is fenced too.
  const activeRef = React.useRef(active)
  activeRef.current = active
  const mountedRef = React.useRef(false)
  React.useEffect(() => { mountedRef.current = true; return () => { mountedRef.current = false } }, [])
  const navigate = React.useCallback((path: string) => {
    if (navigationHeldWhileHidden(activeRef.current, resolvedName, path)) return
    navigateFn(path)
  }, [navigateFn, resolvedName])
  const value = React.useMemo<AppSdkContextValue>(() => ({
    api: createScopedApi(allowedApiPaths, resolvedName, sessionKey, appDisplayName || resolvedName, spotCaller),
    info: {
      name: resolvedName,
      version: appVersion,
      permissions: { api: allowedApiPaths, events: allowedEvents, ...(approvedBrowserVerbs ? { browser: approvedBrowserVerbs } : {}) },
      active,
      ...(appEnabled === undefined ? {} : { enabled: appEnabled }),
      // Spread, so the key is ABSENT rather than explicitly undefined when the
      // host has no answer: `'update' in info` then separates "not consulted"
      // from "consulted, nothing newer", which is the distinction the field
      // exists to carry.
      ...(appUpdate ? { update: appUpdate } : {}),
      // Absent, not undefined, on a surface with no session binding, for the
      // same `'session' in info` reading as `update`. A routed page passes the
      // dashboard's own request identity (InstalledAppSurface), which is not a
      // chat: it still goes out as X-Session-Key but is not published here.
      ...(sessionKey && sessionKey !== ROUTED_PAGE_SESSION_KEY ? { session: { sessionKey } } : {}),
    },
    subscribe: subscribeFn,
    navigate,
    isActive: () => activeRef.current,
    isOnScreen: () => mountedRef.current && activeRef.current,
    notify: notifyFn,
    slotPush,
    launchChat: createChatLauncher(resolvedName, sessionKey, appDisplayName || resolvedName, spotCaller),
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }), [resolvedName, appDisplayName, appVersion, updateKey, apiKey, eventsKey, browserKey, appEnabled, sessionKey, spotCaller, active, subscribeFn, navigate, notifyFn, slotPush])

  return React.createElement(AppSdkContext.Provider, { value }, children)
}

