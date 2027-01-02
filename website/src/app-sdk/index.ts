/**
 * @kirocrew/app-sdk — lightweight SDK for KiroCrew apps.
 *
 * Provides React hooks backed by a context that AppHost sets up.
 * Apps import these hooks to access the KiroCrew API, real-time events,
 * theme, and navigation — all permission-scoped.
 *
 * This module lives inside the KiroCrew frontend for now. When we publish
 * it as a standalone package, apps will `import { useAppApi } from '@kirocrew/app-sdk'`
 * and the import map will resolve it to the host's vendored copy.
 */
import {
  useContext,
  useEffect,
  useMemo,
  useRef,
  useCallback,
  type ReactNode,
  type RefCallback,
} from 'react'
import { appTargetRef } from '../guide/appTargets'
import { useQuery, useQueryClient } from '@tanstack/react-query'
// The identity layer this module composes with its own scoped-API layer. Kept in
// a separate file so a surface that needs identity WITHOUT a sandbox — every
// builtin page — can mount it on its own, and so it stays off this barrel (see
// the note at the bottom of this file on what the barrel publishes).
import { AppIdentityProvider, useAppIdentity, type AppOrigin } from './identity'
// The cache boundary, kept in its own module for the same reason as the two
// layers above: an app's own query client is decided by origin, and that rule is
// worth reading and testing on its own. Off this barrel — publishing a way to
// name a cache client is the opposite of what it does.
import { AppQueryClientProvider } from './appQueryClient'
// The scoped-API layer, kept in its own module so it is NOT published on this
// barrel -- see the header of ./scopedApi for why.
import { useCtx, AppScopedApiProvider, refuseSendBesideSend, type AppApi, type AppApiError, type AppInfo, type AppUpdate } from './scopedApi'
import type { SlotPush } from './slotPush'
import { requestChatDelete, type ChatDeleteOutcome } from './chatDelete'
import { chatLaunchMemoryMode, chatLaunchOpensDraft, type ChatLaunchMemoryMode } from './chatLaunch'
import { ComposerSpotCallerContext } from './composerSpots'
import { registerModuleStateReset } from '../lib/moduleStateReset'
// Re-exported as TYPES: the barrel<->vendor-stub parity gate counts value
// exports, and a type vanishes at runtime, so an app author keeps these names
// without the stub needing an entry it could not provide.
export type { AppApi, AppApiError, AppInfo, AppPermissions, AppSession, AppUpdate } from './scopedApi'

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------




export interface AppTheme {
  mode: 'dark' | 'light'
  accent: string
  colorTheme: string
}

// ---------------------------------------------------------------------------
// Context
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// Hooks (public API for app authors)
// ---------------------------------------------------------------------------

/** Permission-scoped API client. */
export function useAppApi(): AppApi {
  return useCtx().api
}

/** Subscribe to a real-time WebSocket event. Unsubscribes on unmount. */
// ---------------------------------------------------------------------------
// WebSocket event scope map — MIRRORS kiro_crew/dashboard/ws_event_scope.py.
// The gateway is authoritative; this table exists only so the SDK can tell an
// app author accurately whether a subscription will be delivered. Keep the
// three sets in sync with the Python tables (a completeness test on the Python
// side fails the build when a new event is unclassified there).
// ---------------------------------------------------------------------------

/** Tier 0 — always delivered to every connected client. */
const WS_TIER0_EVENTS = new Set(['dashboard', 'refresh', 'update_progress', 'models_changed'])

/**
 * Slot-scoped events — they carry a `slot` field. An app token receives these
 * for slots it OWNS with no declaration at all; broader visibility (user
 * slots, another app's slots, all slots) needs a `slots:*` / `subagent:*`
 * scope.
 */
const WS_SLOT_SCOPED_EVENTS = new Set([
  // Chat content
  'chat_chunk', 'chat_thinking', 'chat_status', 'chat_message', 'chat_done',
  'chat.turn.completed',
  'chat_segment', 'chat_append', 'chat_message_update', 'chat_variant_switch',
  'chat.side_result', 'chat.thread_reply', 'heartbeat', 'context_usage',
  // Tool / queue
  'tool_call', 'tool_result',
  'queue_push', 'queue_cancel', 'queue_edit', 'queue_pop', 'queue_reorder',
  'steer_push',
  // Slot metadata / lifecycle
  'slot_title', 'slot_clear', 'slot_agent_switch', 'todo_update', 'mcp_report_update',
  'activity_event', 'session_summary',
  // Voice
  'voice_chunk', 'voice_complete', 'voice_error',
  // Approvals and question cards
  'approval', 'approval_resolved', 'question_card', 'elicitation_resolved',
  // Subagent lifecycle
  'subagent_spawn', 'subagent_done', 'subagent_tool', 'subagent_chunk',
  'subagent_thinking', 'subagent_tool_result',
  'subagent_snapshot', 'subagent_status', 'subagent_queued',
  'subagent_stalled', 'subagent_retrying', 'subagent_recovering',
  'subagent_waiting', 'subagent_resumed',
  'subagent_injection_failed', 'subagent_computer_use',
  // Slack-gateway driven, slot-scoped
  'autonudge_state', 'batch_finished', 'spawn_batch_started',
  // Workflows / misc
  'workflow_result_injected', 'refine',
  // A chat's background tasks
  'background_task_update', 'background_tasks_reset', 'background_wake_state',
  'background_wake_turn', 'background_wake_turn_end',
])

/**
 * Subagent lifecycle events — the subset of slot-scoped events that
 * `subagent:*` scopes widen. Mirrors `_SUBAGENT_EVENTS` in the Python gate.
 */
const WS_SUBAGENT_EVENTS = new Set([
  'subagent_spawn', 'subagent_done', 'subagent_tool', 'subagent_chunk',
  'subagent_thinking', 'subagent_tool_result',
  'subagent_snapshot', 'subagent_status', 'subagent_queued',
  'subagent_stalled', 'subagent_retrying', 'subagent_recovering',
  'subagent_waiting', 'subagent_resumed',
  'subagent_injection_failed', 'subagent_computer_use',
])

/** Global events — no `slot` field; each needs an explicit scope declaration. */
const WS_GLOBAL_EVENT_TO_SCOPE: Record<string, string> = {
  notification: 'notification',
  notification_ack: 'notification',
  notification_unack: 'notification',
  notification_dismiss: 'notification',
  notification_repeat: 'notification',
  notifications_clear: 'notification',
  notification_channel_settings: 'notification',
  notification_dnd: 'notification',
  sessions_restarting: 'sessions',
  // Bare {ts} refresh signal: the session-health verdict moved. Carries no slot,
  // session key or counts, so it rides the same `sessions` declaration.
  session_health_changed: 'sessions',
  yolo_expired: 'yolo',
  artifact_update: 'artifacts',
  'skills.pending_changed': 'skills',
  'skills.drafting_changed': 'skills',
  // The global lesson store changed: {action, source, count}, never the text.
  // Re-read GET /api/lessons (a separate `permissions.api` grant) for the rows.
  'lessons.changed': 'lessons',
  // Declared by its own literal name (already the correct per-event shape).
  workflow_run_event: 'workflow_run_event',
  // Same scope name the gateway declares in ws_event_scope.py, so an app author
  // gets the real permission to ask for instead of an "unknown event" hint.
  panel_published: 'panels',
  // A crewmate's dashboard value moved. Metadata only ({slug}), and it rides
  // `panels` for the same reason `panel_published` does.
  dashboard_value_written: 'panels',
  // A crewmate's dashboard PAGE changed -- a template applied, or a version
  // rolled back. Metadata only ({slug}) like its sibling above, on `panels` for
  // the same reason: a client that acts on it re-reads through the dashboard
  // route, which is owner-gated and re-applies that check.
  dashboard_instance_changed: 'panels',
  log: 'log',
  // NOTE: `slots` is deliberately absent — the list re-push is always
  // delivered and filtered per app in the payload on the server
  // (state.py::_serialize_for_client), so it needs no declaration.
}

/** Result of the SDK subscription pre-check. */
type SubscribeCheckResult =
  | { level: 'ok' }
  | { level: 'own-only'; hint: string }
  /** A known event whose required scope is NOT declared — will not arrive. */
  | { level: 'denied'; hint: string }
  /** Not in the gate's tables at all — most likely a typo, possibly custom. */
  | { level: 'unknown'; hint: string }

/**
 * Predict whether the gateway will deliver `event` given the app's declared
 * `permissions.events`. Advisory only — the gateway decides.
 */
export function checkSubscribeAllowed(event: string, allowed: string[]): SubscribeCheckResult {
  if (WS_TIER0_EVENTS.has(event)) return { level: 'ok' }
  if (allowed.includes('*')) return { level: 'ok' }
  // Declared by this very name, so the app's own backend may publish it, also when the
  // dashboard has an event of that name. A slot-scoped one still gets its hint below.
  if (allowed.includes(event) && !WS_SLOT_SCOPED_EVENTS.has(event)) return { level: 'ok' }

  // Slot-scoped: own slots are always visible, so only hint when the author
  // likely wants wider visibility.
  if (WS_SLOT_SCOPED_EVENTS.has(event)) {
    // Match the scope FAMILY to the event family. `subagent:*` is an
    // independent dimension in the gate (`_subagent_visible`), so declaring
    // `subagent:user` widens subagent events only — it does not widen chat.
    // Treating them interchangeably would predict `ok` for a chat
    // subscription that the gateway delivers for own slots only, which is the
    // exact silent-loss trap this check exists to prevent.
    const isSubagentEvent = WS_SUBAGENT_EVENTS.has(event)
    const hasWideningScope = allowed.some((a) =>
      isSubagentEvent ? a.startsWith('subagent') || a.startsWith('slots:') : a.startsWith('slots:'),
    )
    if (hasWideningScope) return { level: 'ok' }
    return {
      level: 'own-only',
      hint:
        `Event "${event}" is slot-scoped: you will receive it for slots your app OWNS. ` +
        `To see other slots, add a scope to permissions.events — ` +
        (isSubagentEvent
          ? `e.g. "subagent:user", "subagent:all", or a "slots:*" scope.`
          : `e.g. "slots:user" or "slots:all" ("subagent:*" widens subagent events only).`),
    }
  }

  // The slots list re-push needs no declaration (payload-filtered server-side).
  if (event === 'slots') return { level: 'ok' }

  const requiredScope = WS_GLOBAL_EVENT_TO_SCOPE[event]
  if (requiredScope) {
    // A `<scope>:*` variant also satisfies the base scope. For notifications
    // the gateway picks between `notification` (own-app) and
    // `notification:system` (gateway-internal) from the payload's source_app,
    // which is not knowable at subscribe time — so any variant counts as ok
    // here and the runtime gate makes the per-event decision.
    const satisfied = allowed.some(
      (a) => a === requiredScope || a.startsWith(`${requiredScope}:`),
    )
    if (satisfied) return { level: 'ok' }
    return {
      level: 'denied',
      hint:
        `Event "${event}" requires permissions.events to include "${requiredScope}"` +
        (requiredScope === 'notification'
          ? `, "notification:system" for gateway-internal pushes (cron, send_message), ` +
            `or "notification:all" for every source.`
          : ` (or "${requiredScope}:all" for the broader variant).`),
    }
  }

  return {
    level: 'unknown',
    hint:
      `Event "${event}" is not recognized by the gateway's scope gate. If it is a ` +
      `custom event your app handles, ignore this warning; otherwise check for ` +
      `typos or update the SDK.`,
  }
}

/** app+event pairs already reported as own-slot-only, to keep the console useful. */
const ownOnlyLogged = new Set<string>()

/** Test seam: no own-slot-only notice logged yet, as at load. */
function __resetOwnOnlyLogForTests(): void {
  ownOnlyLogged.clear()
}
registerModuleStateReset(__resetOwnOnlyLogForTests)

export function useAppEvents(event: string, callback: (data: unknown) => void): void {
  const { subscribe, info } = useCtx()
  const cbRef = useRef(callback)
  cbRef.current = callback
  const appName = info.name
  const allowedEvents = info.permissions.events

  useEffect(() => {
    const check = checkSubscribeAllowed(event, allowedEvents)
    if (check.level === 'own-only') {
      // Own-slot-only is the DEFAULT, correctly-working configuration, so this
      // is informational. Log once per app+event for the process lifetime:
      // remounts would otherwise repeat a call-to-action hint about a setup
      // that is not broken, drowning out real signal.
      const seenKey = `${appName}::${event}`
      if (!ownOnlyLogged.has(seenKey)) {
        ownOnlyLogged.add(seenKey)
        // eslint-disable-next-line no-console -- intentional permission diagnostic
        console.info(
          `[app-sdk] App "${appName}" subscribing to "${event}" (own-slot only). ${check.hint}`,
        )
      }
    } else if (check.level === 'denied') {
      // eslint-disable-next-line no-console -- intentional permission diagnostic
      console.warn(
        `[app-sdk] App "${appName}" subscribed to "${event}" but the manifest denies it. ` +
          check.hint,
      )
    } else if (check.level === 'unknown') {
      // Separate prefix from the denied case: asserting denial for a custom
      // event and then retracting it in the hint leaves the author unable to
      // tell whether anything is actually wrong.
      // eslint-disable-next-line no-console -- intentional permission diagnostic
      console.warn(`[app-sdk] App "${appName}" subscribed to "${event}": ` + check.hint)
    }
    // Always register: the gateway is authoritative and silently drops what
    // this app may not receive. Not returning early means a manifest fix takes
    // effect on the next event without needing a component re-render.
    return subscribe(event, (data: unknown) => cbRef.current(data))
  }, [event, subscribe, appName, allowedEvents])
}

/** Reactive theme from the host. */
export function useTheme(): AppTheme {
  // Read directly from DOM — apps are in the same tree so CSS vars are live.
  // This avoids needing to thread theme through context.
  const getTheme = useCallback((): AppTheme => {
    const root = document.documentElement
    return {
      mode: (root.dataset.theme as 'dark' | 'light') || 'dark',
      accent: getComputedStyle(root).getPropertyValue('--accent').trim(),
      colorTheme: root.dataset.colorTheme || 'default',
    }
  }, [])

  // Re-render on theme change via MutationObserver
  const [theme, setTheme] = React.useState(getTheme)
  useEffect(() => {
    const observer = new MutationObserver(() => setTheme(getTheme()))
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['data-theme', 'data-color-theme', 'style'],
    })
    return () => observer.disconnect()
  }, [getTheme])

  return theme
}

/** App metadata. */
export function useAppInfo(): AppInfo {
  return useCtx().info
}

/**
 * Mark a control on this app's page that a guide may point at: put the ref it
 * returns on the control. For an agent's `app.show`, *id* is one your manifest
 * declares in `contributes.guideTargets`; the page's own `AppGuide` steps need
 * no declaration. The app name comes from the host, so a page can mark only its
 * own app's controls. An id that is not one of the grammar's
 * returns `undefined` and marks nothing (level 80).
 */
export function useGuideTarget(id: string): RefCallback<HTMLElement> | undefined {
  const name = useCtx().info.name
  return useMemo(() => appTargetRef(name, id), [name, id])
}

/** Navigate to a KiroCrew route (host-controlled). */
export function useNavigate(): (path: string) => void {
  return useCtx().navigate
}

/** Show a toast notification in the host. */
export function useNotify(): (message: string, opts?: { type?: 'info' | 'success' | 'error' }) => void {
  return useCtx().notify
}

/**
 * Set a badge count on this app's sidebar nav item.
 *
 * The host listens for `mc:app:badge` CustomEvents and updates the
 * nav item accordingly.  Pass 0 or undefined to clear the badge.
 */
export function useNavBadge(): (count: number) => void {
  const { info } = useCtx()
  return useCallback((count: number) => {
    window.dispatchEvent(new CustomEvent('mc:app:badge', {
      detail: { appName: info.name, count },
    }))
  }, [info.name])
}

/** One of this app's own bell notifications, as the host stored it. */
export interface AppNotification {
  /** The note's id: what `ack` takes. */
  ts: string
  channel: string
  title: string
  body: string
  url?: string
  priority?: string
  acked?: boolean
}

/** What `useAppNotifications()` returns. */
export interface AppNotifications {
  /** This app's notes, read and unread, in the bell's order. */
  items: AppNotification[]
  /** How many of them the sidebar badge counts. */
  unread: number
  /** `ready` once the host has answered. `items` is empty until then; a failed re-read keeps the last list. */
  status: 'loading' | 'error' | 'ready'
  /** Mark one note read; resolves once the host has stored it. */
  ack: (ts: string) => Promise<void>
  /** Mark every unread note this hook holds in `items` read, one `ack` at a time. */
  ackAll: () => Promise<void>
}

const OWN_NOTIFICATIONS_PATH = '/api/notifications/own'
const NO_NOTIFICATIONS: AppNotification[] = []

/**
 * This app's own bell notifications, the notes behind its sidebar badge, and a way
 * to clear them. The host returns only the notes it stamped with this app's name.
 * Needs `/api/notifications/own` in `permissions.api`. Read on mount, on window
 * focus and after each ack; it does not follow the bell live.
 */
export function useAppNotifications(): AppNotifications {
  const { api, info } = useCtx()
  const queryClient = useQueryClient()
  const app = info.name
  const { data, status } = useQuery({
    queryKey: ['app-sdk-notifications', app],
    queryFn: () => api.get<{ notifications: AppNotification[]; unread: number }>(
      `${OWN_NOTIFICATIONS_PATH}?app=${encodeURIComponent(app)}`,
    ),
    // The bell can ack these notes while the page is open, so never trust a cached read.
    staleTime: 0,
  })
  const mark = useCallback(async (action: string, body: object) => {
    try {
      await api.post(`${OWN_NOTIFICATIONS_PATH}/${action}`, { app, ...body })
    } finally {
      // Re-read on a refusal too: a 404 means the note is already gone from the bell.
      await queryClient.invalidateQueries({ queryKey: ['app-sdk-notifications', app] })
    }
  }, [api, app, queryClient])
  const ack = useCallback((ts: string) => mark('ack', { ts }), [mark])
  const ackAll = useCallback(async () => {
    try {
      for (const note of data?.notifications ?? NO_NOTIFICATIONS) {
        if (note.acked) continue
        // A 404 means the note is already gone from the bell: skip it, ack the rest.
        await api.post(`${OWN_NOTIFICATIONS_PATH}/ack`, { app, ts: note.ts }).catch((err: unknown) => {
          if ((err as Partial<AppApiError> | null)?.status !== 404) throw err
        })
      }
    } finally {
      await queryClient.invalidateQueries({ queryKey: ['app-sdk-notifications', app] })
    }
  }, [api, app, data, queryClient])
  return {
    items: data?.notifications ?? NO_NOTIFICATIONS,
    unread: data?.unread ?? 0,
    status: status === 'pending' ? 'loading' : status === 'error' ? 'error' : 'ready',
    ack,
    ackAll,
  }
}

// ---------------------------------------------------------------------------
// Chat Launcher
// ---------------------------------------------------------------------------

export interface ChatLaunchOptions {
  /** Agent name to use for the session. */
  agent?: string
  /** Initial message, sent automatically unless autoSend is false. */
  message?: string
  /** Existing dashboard slot key. Omit to start a new session. */
  slotKey?: string
  /** False seeds a draft only; the user must press Send. Defaults to true. */
  autoSend?: boolean
  /**
   * Memory mode of the NEW session, overriding the owner's default. Honoured
   * only without `slotKey` (an existing session keeps its mode). Setting it
   * opens a new draft session: `message` is staged in the composer and never
   * sent automatically. An unknown value is ignored.
   */
  memoryMode?: ChatLaunchMemoryMode
  /**
   * `false` keeps the new session out of a per-chat session folder even when the
   * owner turned that on, for a purpose-built chat. Honoured only without
   * `slotKey`; like `memoryMode`, it opens a new draft session.
   */
  sessionFolder?: false
}

export type { ChatLaunchMemoryMode, ChatDeleteOutcome }

/**
 * The person's chat an app creates or reopens with `createChat`, inside its
 * manifest's `permissions.chatLaunch`. The gateway refuses anything else.
 */
export interface ChatCreateOptions {
  /** `chatLaunch.keyPrefix` followed by 1-128 of `[A-Za-z0-9._-]`, or your app's own name
   *  when the manifest declares `chatLaunch.ownKey` (App Kit seam level 120). The same key
   *  reopens the same chat; a key holding another app's or a core slot is refused. */
  slotKey: string
  /** One of `chatLaunch.agents`. */
  agent: string
  /** Sidebar title for a NEW chat. Sent again on a reopen, it renames the chat. */
  title?: string
  /** Id of a folder named `chatLaunch.folder`, to file the chat in. */
  folderId?: string
  /** One of `chatLaunch.memoryModes`; `'persistent'` when omitted. */
  memoryMode?: ChatLaunchMemoryMode
  /** The id `ctx.chat_launch.prepare(key, resume=...)` answered (`PreparedLaunch.resume`,
   *  App Kit seam level 40): the NEW chat starts from that pooled turn of your app's. A
   *  key that holds anything is refused, and so is the field on a host before level 40. */
  resume?: string
}

/** Launch intent written to a global slot for the routed chat to claim. */
interface ChatLaunchIntent extends ChatLaunchOptions {
  ts: number
}

/**
 * Launch a chat session in the host dashboard.
 *
 * Writes launch intent to a lightweight global slot, then navigates to
 * /chat. The routed chat claims it on cold entry or hot navigation and owns
 * session activation, draft creation and sending; apps need no Redux coupling.
 */
export function useChatLauncher(): {
  openChat: (opts?: ChatLaunchOptions) => void
  /**
   * Create, or reopen, the person's chat `opts` names and resolve to its slot
   * key (App Kit seam level 10; feature-detect `createChat`, not the level). It
   * does not navigate: pass the key to `openChat({ slotKey })`. Rejects with the
   * gateway's refusal (`status` 403, `app_chat_launch_refused`) outside the
   * manifest's `permissions.chatLaunch`.
   */
  createChat: (opts: ChatCreateOptions) => Promise<string>
  /**
   * Ask the person to delete a chat your `permissions.chatLaunch` admits, with its whole
   * history (App Kit seam level 121; feature-detect `requestDelete`). The dashboard shows
   * the question and deletes only on the person's click. Resolves to `'deleted'` (or there
   * was no such chat) or `'kept'` (the person said no, or was not asked: another question
   * is open, or your page left the screen), and rejects with the gateway's refusal when the chat was not deleted.
   */
  requestDelete: (opts: { slotKey: string }) => Promise<ChatDeleteOutcome>
} {
  const { navigate, launchChat, isActive, isOnScreen, info } = useCtx()
  const spotCaller = useContext(ComposerSpotCallerContext)?.name

  const openChat = useCallback((opts: ChatLaunchOptions = {}) => {
    // Session-shaping options describe a NEW session, so they are dropped for a
    // targeted launch rather than applied to a session the user already has.
    const memoryMode = opts.slotKey ? undefined : chatLaunchMemoryMode(opts.memoryMode)
    const sessionFolder = !opts.slotKey && opts.sessionFolder === false ? false : undefined
    const opensDraft = opts.slotKey
      ? opts.autoSend === false
      : chatLaunchOpensDraft({ autoSend: opts.autoSend, memoryMode, sessionFolder })
    // A launch with a message that does not only open a draft sends it for the person.
    if (opts.message && !opensDraft) refuseSendBesideSend(spotCaller, info.name)
    const target = opts.slotKey
      ? `/chat?sid=${encodeURIComponent(opts.slotKey)}`
      : opensDraft ? '/chat?new=1' : '/chat'
    // A hidden page leaves no launch intent behind, since the next /chat entry would
    // claim it; `navigate` then refuses the move itself.
    if (!isActive || isActive()) {
      ;(window as Window & { __mc_chat_launch?: ChatLaunchIntent }).__mc_chat_launch = {
        agent: opts.agent,
        message: opts.message,
        slotKey: opts.slotKey,
        autoSend: opts.autoSend,
        ...(memoryMode ? { memoryMode } : {}),
        ...(sessionFolder === false ? { sessionFolder } : {}),
        ts: Date.now(),
      }
    }
    navigate(target)
  }, [navigate, isActive, spotCaller, info.name])

  const createChat = useCallback((opts: ChatCreateOptions) => (
    launchChat
      ? launchChat(opts)
      : Promise.reject(new Error('[app-sdk] this host cannot create an app chat'))
  ), [launchChat])

  const requestDelete = useCallback(async (opts: { slotKey: string }) => {
    refuseSendBesideSend(spotCaller, info.name)
    return requestChatDelete(info.name, opts.slotKey, () => !isOnScreen || isOnScreen())
  }, [isOnScreen, spotCaller, info.name])

  return { openChat, createChat, requestDelete }
}

// ---------------------------------------------------------------------------
// Provider (used by AppHost, not by apps directly)
// ---------------------------------------------------------------------------

// Need React for useState in useTheme — import it here to avoid
// adding it to the top-level imports (apps get React from import map)
import React from 'react'

/**
 * Identity + scoped API in one, for a surface that has neither: an installed app
 * mounted by `AppHost`.
 *
 * Prop contract unchanged, so every existing caller keeps working; `origin` is
 * new and defaults to `'external'` because that is what an installed app is.
 *
 * It publishes identity only when there is NONE in context. A builtin page's
 * identity is minted by the host and carries `origin: 'builtin'`; shadowing it
 * with this provider's `'external'` default would silently revoke that page's
 * host namespace — a capability disappearing with no error, which is the exact
 * failure the identity layer exists to prevent.
 */
export function AppApiProvider({
  appName,
  appDisplayName,
  appVersion = '0.0.0',
  appUpdate,
  allowedApiPaths,
  allowedEvents,
  active = true,
  subscribeFn,
  navigateFn,
  notifyFn,
  sessionKey,
  slotPush,
  origin = 'external',
  approvedBrowserVerbs,
  appEnabled,
  children,
}: {
  appName: string
  /**
   * What the user calls this app (the manifest's display name). `appName` is
   * the app's ID and stays the key for permissions, event scoping and the
   * developer-facing warnings; this is only for copy shown to the USER -- the
   * permission-denied refusal row names the app by it. Omitted, the id is used.
   */
  appDisplayName?: string
  appVersion?: string
  /** Cached update state for this app, forwarded to the scoped layer, which
   *  publishes it as `info.update`. Omitted when the host has no answer. */
  appUpdate?: AppUpdate
  allowedApiPaths: string[]
  navigateFn: (path: string) => void
  /** Optional since the scoped layer defaults them; see AppScopedApiProvider. */
  allowedEvents?: string[]
  subscribeFn?: (event: string, cb: (data: unknown) => void) => () => void
  notifyFn?: (message: string, opts?: { type?: 'info' | 'success' | 'error' }) => void
  /** Whether the app's host surface is currently visible; forwarded to the
   *  scoped layer, which publishes it as `info.active`. */
  active?: boolean
  /**
   * Session the hosted surface is scoped to, sent as `X-Session-Key` on every
   * scoped request.
   *
   * Chat surfaces pass their actual session; routed dashboard app pages pass
   * `dashboard:ui`, matching the core API client. The host value overrides any
   * caller-supplied header. Other hosts may omit the binding, but then callers
   * cannot supply their own X-Session-Key. Hosts of restricted sessions must
   * provide the real key so the backend's restricted-session guard can run.
   */
  sessionKey?: string
  /** The host's per-slot change signal; forwarded to the scoped layer. */
  slotPush?: SlotPush
  origin?: AppOrigin
  /** The `permissions.browser` verbs the owner approved; forwarded to the scoped
   *  layer, which publishes them as `info.permissions.browser`. */
  approvedBrowserVerbs?: string[]
  /** Whether the app is turned on; forwarded to the scoped layer (`info.enabled`). */
  appEnabled?: boolean
  children: ReactNode
}) {
  const existing = useAppIdentity()
  const scoped = React.createElement(AppScopedApiProvider, {
    appName,
    appDisplayName,
    appVersion,
    appUpdate,
    allowedApiPaths,
    allowedEvents,
    active,
    subscribeFn,
    navigateFn,
    notifyFn,
    sessionKey,
    slotPush,
    approvedBrowserVerbs,
    appEnabled,
    children,
  })
  if (existing) return scoped
  // Identity outside, cache client inside: the client to hand over is decided by
  // the origin this provider is publishing, and an app's subtree must sit below
  // both. An app that already carries a host-published identity took the branch
  // above and is therefore already inside the client that identity chose.
  return React.createElement(AppIdentityProvider, {
    appId: appName,
    origin,
    children: React.createElement(AppQueryClientProvider, {
      appId: appName,
      origin,
      sessionKey,
      children: scoped,
    }),
  })
}

export { useChatSession } from './useChatSession'
export { default as ChatPanel } from './ChatPanel'
// What `ChatPanel`'s `onStatus` reports.
export type { ChatPanelStatus } from './ChatPanel'
// The marker protocol, so an embedding app can interpret `[OPTIONS:]` /
// `[STEERING …]` without rendering our transcript components.
export * from './protocol'
export { default as ChatEmbed } from './ChatEmbed'
// The keys `ChatEmbed`'s `hide` prop accepts; any other string is a type error.
export type { ChatEmbedHideKey } from './chatEmbedHide'
// The keys `ChatPanel`'s `hide` prop accepts. The list is a runtime value too, so an
// app reads it to tell a host that honors a key from an older one.
export type { ChatPanelHideKey } from './chatEmbedHide'
export type { ChatEmbedRead } from './ChatEmbed'
export { default as ChatMessageList } from './ChatMessageList'
// The dashboard's pull-request panel. An external app's panel reaches only the
// source endpoints its `permissions.api` declares (see ./PullRequestPanel).
export { default as PullRequestPanel } from './PullRequestPanel'
export type { AppPullRequestPanelProps } from './PullRequestPanel'
export type { PullRequestLink } from '../utils/pullRequestLinks'
// The dashboard's diff viewer, which takes two texts and sends nothing, and the
// chat's list of the files a session changed with each change's diff, behind the
// app's declared session-file paths (level 12, see ./SessionChanges).
export { default as DiffView } from './DiffView'
export type { AppDiffViewProps } from './DiffView'
export { default as SessionChanges } from './SessionChanges'
export type { AppSessionChangesProps } from './SessionChanges'
// The dashboard's project file tree. An external app's tree reaches only the
// project reads its `permissions.api` declares (see ./FileTree).
export { default as FileTree } from './FileTree'
export type { AppFileTreeProps } from './FileTree'
// Issue lists from GitHub, GitLab, Jira and Linear behind the app's declared
// `/api/source/issues` (see ./issues/useIssues).
export { useIssues, IssueList, IssueCard } from './issues'
export type { UseIssuesOptions, UseIssuesResult, IssueCardProps, IssueListProps, IssueView } from './issues'
export type { IssueSearchRequest, IssueSearchResponse, IssueSummary, IssuePerson, IssueLabel, IssueLinkedChange } from '../types'
// The dashboard's project picker behind the app's declared listing paths (see
// ./ProjectPicker).
export { default as ProjectPicker } from './ProjectPicker'
export type { AppProjectPickerProps } from './ProjectPicker'
// The dashboard's live session list and the acts a person takes on a session
// from it, behind the app's declared chat paths (see ./hostSessions).
export { useHostSessions } from './hostSessions'
export type { HostSession, HostSessionApproval, HostSessions, HostSessionDecision, HostSessionSendResult } from './hostSessions'
// Play, pause, seek and volume on the tab the app's own agent browses, behind the
// app's declared `/api/browser/media` (level 10, see ./browserMedia).
export { useBrowserMedia, BROWSER_MEDIA_PATH } from './browserMedia'
export type { BrowserMedia, BrowserMediaState, BrowserRecipeResult } from './browserMedia'
// The app's browsing list, and the owner's dialog before a site is added (level 13).
export { useBrowserSites } from './browserSites'
export type { BrowserSite, BrowserSiteResult, BrowserSites } from './browserSites'
// The live view of an app's own slot, with take over and hand back, behind the
// `app_browser_sdk` preview (RFC app-sdk-browser, section 5).
export { default as BrowserView } from './BrowserView'
export type { BrowserViewProps, BrowserViewMark } from './BrowserView'
export { useBrowserView, useBrowserCoords } from './browserViewHooks'
export type { BrowserViewAccess, BrowserViewState, BrowserViewInfo, BrowserCoords } from './browserViewHooks'
// The transcript's row registry, so an app can add a row type or replace one
// instead of forking the message list.
export {
  defaultMessageRenderers,
  GROUPED_ROLES,
  mergeRenderers,
  resolveRenderer,
  ToolCallPill,
} from './messageRenderers'
export type { MessageRenderer, MessageRenderContext } from './messageRenderers'
// `useComposerDraft` is deliberately NOT exported here yet. It is owned by this
// directory and consumed from `./useComposerDraft` by name, which serves every
// in-tree surface; adding it to this barrel would publish it through the vendor
// stub to third-party apps and freeze the contract before its richest consumer —
// the main composer, with configurable send keys and per-slot persisted drafts —
// has exercised it. Publishing later is additive; un-publishing is a break.

// Shared interaction and locale contracts; apps reuse the host implementations.
export { useImeGuard } from '../hooks/useImeGuard'
export { useLanguageGeneration } from '../i18n/useLanguageGeneration'
export { activeLocale, fmtNumber, fmtCurrency, fmtDate, fmtTime, fmtDateTime, fmtRelative, compareText } from '../i18n/format'
export type { NumberOptions, DateStyleOptions, RelativeStyle } from '../i18n/format'
// An app's own origin on the dashboard's port, for a backend that frames its own pages (level 8).
export { appWebOrigin, appWebOriginStatus } from './webOrigin'
export type { AppWebOriginReason, AppWebOriginStatus } from './webOrigin'
// The App Kit seam level; an app feature-detects the seams above by it.
export { APP_SDK_LEVEL } from './sdkLevel'
// Keep the routed page running, hidden, while the app is busy (level 16).
export { useKeepAlive } from './keepAlive'
export { useDraftReport } from './draftReport'
export type { KeepAliveStatus } from './keepAlive'

// What a chat the app's declaration covers is doing (level 125).
export { useChatActivity } from './chatActivity'
export type { ChatActivity } from './chatActivity'

export { useClaimChatLinks } from './chatLinkClaims'
export type { ChatLinkClaim } from './chatLinkClaims'

// A startup app's own box beside the docked composer's send button (level 99).
export { useComposerSpots } from './composerSpots'
export type { ComposerSpot } from './composerSpots'
// The page's own guide steps, and the app's own drawing of a guide (level 128).
export { AppGuide, useGuideUi } from './appGuide'
export type { AppGuideProps, AppGuideStep, GuideStepProps, GuideUi } from './appGuide'
