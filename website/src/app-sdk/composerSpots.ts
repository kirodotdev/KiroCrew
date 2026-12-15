/**
 * `useComposerSpots` (`@kirocrew/app-sdk`, seam level 99): a startup app's own box just
 * right of the docked composer's send button, with the session that composer shows,
 * whether its draft is empty and whether its send slot offers a send.
 *
 * The contract is `docs/request-for-change/rfc-app-composer-spot.md`. This module is
 * the tab's one record of it: the startup components that call the hook (callers),
 * the docked composers on screen (docks, today zero or one, drawn by
 * `components/chat-input/AppComposerSpots`) and which callers hold a box.
 *
 * Which callers hold a box is decided across the whole tab, never per dock, so an app
 * never moves between composers. A caller that holds a box keeps it until its startup
 * component unmounts; a box left over goes to the other callers in the order they first
 * called. Callers that first call in the same commit are ordered by name, so the result
 * does not depend on the order React runs their effects in. A caller left out is told
 * so (`dropped: 'cap'`).
 *
 * The hook grants nothing: it cannot send, change the draft or read its text. The box is
 * display-only. While a startup component that calls the hook is mounted, its scoped
 * client may read anything it declares but may write only to its own `/api/apps/<name>/`
 * routes (`spotWriteAllowed`), and `useHostSessions()` `send`, `decide` and `create`,
 * `useChatLauncher().createChat` and an `openChat` that would send refuse it
 * (`refuseSendBesideSend`, in `scopedApi`). A
 * draft-only `openChat` still works. This is an SDK guardrail, not a server boundary.
 */
import { createContext, useContext, useEffect, useMemo, useSyncExternalStore } from 'react'
import { registerModuleStateReset } from '../lib/moduleStateReset'

/** At most this many apps hold a box at once, the cap session controls have
 *  (`MAX_INLINE_SESSION_CONTROLS`): the blocking `max-two-buttons-per-row` rule. */
export const MAX_COMPOSER_SPOTS = 2

/** One docked composer on screen, as one calling app sees it. */
export interface ComposerSpot {
  /** The app's own box, or null when the cap dropped the app (or for the moment
   *  before the host has drawn the box). Render into it with `createPortal`. */
  readonly box: HTMLElement | null
  /** `'cap'` when two other apps hold the boxes; absent otherwise. */
  readonly dropped?: 'cap'
  /** The session that composer shows: the key `useHostSessions` lists it under. */
  readonly sessionKey: string
  /** No text, files, session references or quote in the draft, and no IME
   *  composition open. */
  readonly empty: boolean
  /** The send slot offers send, Resume, Stop or steer. False while a terminal
   *  command runs, another tab holds the typing lock or a compaction holds the
   *  session; hide the box's content then. */
  readonly canSend: boolean
}

/** The startup component a hook call belongs to. Only `StartupModules` publishes
 *  one, so the hook answers `[]` everywhere else. */
export interface ComposerSpotCaller {
  readonly name: string
  readonly displayName: string
}

export const ComposerSpotCallerContext = createContext<ComposerSpotCaller | null>(null)

/** What a dock reports: the docked composer's session and draft state. */
export interface ComposerDockState {
  readonly sessionKey: string
  readonly empty: boolean
  readonly canSend: boolean
}

interface Caller extends ComposerSpotCaller {
  refs: number
}

interface Dock extends ComposerDockState {
  readonly boxes: Map<string, HTMLElement>
}

const NO_SPOTS: readonly ComposerSpot[] = Object.freeze([])

let callers = new Map<string, Caller>()
let arrival: string[] = []
let pendingArrivals = new Set<string>()
let holders: readonly string[] = Object.freeze([])
let docks = new Map<string, Dock>()
let flushQueued = false
let version = 0
const listeners = new Set<() => void>()

/**
 * Which callers hold a box, in box order: the callers that held one before (in their
 * old order), then the other callers in `arrivalOrder`, capped at `MAX_COMPOSER_SPOTS`.
 */
export function allocateComposerSpots(
  arrivalOrder: readonly string[],
  previous: readonly string[],
): string[] {
  const calling = new Set(arrivalOrder)
  const chosen: string[] = []
  for (const name of [...previous.filter(name => calling.has(name)), ...arrivalOrder]) {
    if (chosen.length >= MAX_COMPOSER_SPOTS) break
    if (!chosen.includes(name)) chosen.push(name)
  }
  return chosen
}

function notify(): void {
  version += 1
  for (const listener of [...listeners]) listener()
}

function flush(): void {
  flushQueued = false
  for (const [name, caller] of callers) {
    if (caller.refs > 0) continue
    callers.delete(name)
    pendingArrivals.delete(name)
  }
  arrival = arrival.filter(name => callers.has(name))
  const joined = [...pendingArrivals].filter(name => callers.has(name) && !arrival.includes(name))
  joined.sort((a, b) => (a < b ? -1 : a > b ? 1 : 0))
  arrival.push(...joined)
  pendingArrivals = new Set()
  holders = Object.freeze(allocateComposerSpots(arrival, holders))
  notify()
}

/** Changes made in one commit (several effects) are decided together, once. */
function scheduleFlush(): void {
  if (flushQueued) return
  flushQueued = true
  queueMicrotask(flush)
}

function retainCaller(caller: ComposerSpotCaller): void {
  const known = callers.get(caller.name)
  if (known) {
    known.refs += 1
    Object.assign(known, { displayName: caller.displayName })
    return
  }
  callers.set(caller.name, { ...caller, refs: 1 })
  pendingArrivals.add(caller.name)
  scheduleFlush()
}

function releaseCaller(name: string): void {
  const known = callers.get(name)
  if (!known) return
  known.refs -= 1
  // Decided at the flush: a StrictMode remount (cleanup, then the effect again)
  // keeps the caller's place instead of queueing it behind the others.
  if (known.refs <= 0) scheduleFlush()
}

/** The host's docked composer: its box per holder and its draft state. */
export function openComposerDock(id: string, state: ComposerDockState): void {
  docks.set(id, { ...state, boxes: new Map() })
  notify()
}

export function updateComposerDock(id: string, state: ComposerDockState): void {
  const dock = docks.get(id)
  if (!dock) return
  if (dock.sessionKey === state.sessionKey && dock.empty === state.empty && dock.canSend === state.canSend) return
  docks.set(id, { ...state, boxes: dock.boxes })
  notify()
}

export function setComposerDockBox(id: string, app: string, box: HTMLElement | null): void {
  const dock = docks.get(id)
  if (!dock) return
  if (box) {
    if (dock.boxes.get(app) === box) return
    dock.boxes.set(app, box)
  } else if (!dock.boxes.delete(app)) {
    return
  }
  notify()
}

export function closeComposerDock(id: string): void {
  if (docks.delete(id)) notify()
}

export function subscribeComposerSpots(listener: () => void): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

function getVersion(): number {
  return version
}

/** Re-render on every change to callers, holders or docks. */
export function useComposerSpotsVersion(): number {
  return useSyncExternalStore(subscribeComposerSpots, getVersion, getVersion)
}

/** Whether the startup component `name` calls `useComposerSpots`, box or not. */
export function callsComposerSpots(name: string): boolean {
  return callers.has(name)
}

const READ_METHODS = new Set(['GET', 'HEAD', 'OPTIONS'])

/** Whether a startup component that calls the hook may send `method` to `pathname`
 *  (`URL.pathname`, still percent-encoded): any read, and a write only under the app's
 *  own `/api/apps/<name>/`, the segment the SDK writes as `encodeURIComponent(name)`.
 *  Decided on the decoded segments; a segment that does not decode, or decodes to `.`,
 *  `..` or one holding `/` or `\`, refuses the write. */
export function spotWriteAllowed(method: string, pathname: string, appName: string): boolean {
  if (READ_METHODS.has(method.toUpperCase())) return true
  if (!appName) return false
  const own = ['', 'api', 'apps', appName]
  const segments: string[] = []
  for (const part of pathname.split('/')) {
    let decoded: string
    try {
      decoded = decodeURIComponent(part)
    } catch {
      return false
    }
    if (decoded === '.' || decoded === '..' || /[/\\]/.test(decoded)) return false
    segments.push(decoded)
  }
  return segments.length > own.length && own.every((segment, i) => segments[i] === segment)
}

export function composerSpotHolders(): readonly ComposerSpotCaller[] {
  return holders.map(name => callers.get(name)).filter((c): c is Caller => !!c)
}

function spotsFor(name: string): readonly ComposerSpot[] {
  if (!docks.size) return NO_SPOTS
  const decided = arrival.includes(name)
  const holds = holders.includes(name)
  return Object.freeze([...docks.values()].map(dock => Object.freeze({
    box: holds ? dock.boxes.get(name) ?? null : null,
    ...(decided && !holds ? { dropped: 'cap' as const } : {}),
    sessionKey: dock.sessionKey,
    empty: dock.empty,
    canSend: dock.canSend,
  })))
}

/**
 * One entry per docked composer on screen (today zero or one). `[]` outside a startup
 * component, and wherever the main chat page draws no dock: an embedded or pop-out
 * chat page, Split View, a new chat with no session, and the phone layout.
 */
export function useComposerSpots(): readonly ComposerSpot[] {
  const caller = useContext(ComposerSpotCallerContext)
  const name = caller?.name
  const displayName = caller?.displayName ?? ''
  useEffect(() => {
    if (!name) return
    retainCaller({ name, displayName })
    return () => releaseCaller(name)
  }, [name, displayName])
  const current = useComposerSpotsVersion()
  return useMemo(() => {
    void current
    return name ? spotsFor(name) : NO_SPOTS
  }, [name, current])
}

/** Test seam: a fresh tab. */
export function __resetComposerSpotsForTests(): void {
  callers = new Map()
  arrival = []
  pendingArrivals = new Set()
  holders = Object.freeze([])
  docks = new Map()
  flushQueued = false
  version = 0
  listeners.clear()
}
registerModuleStateReset(__resetComposerSpotsForTests)
