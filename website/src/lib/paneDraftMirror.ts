/**
 * Unsent drafts of a relayed pane, kept by its host so they outlive the pane's
 * document.
 *
 * A relayed pane runs in an opaque origin, where `localStorage` and
 * `sessionStorage` are the shim's in-memory stand-ins: both are empty in every
 * new document. The warm-set eviction, a Reconnect or any reload of the pane
 * therefore used to drop the text, attachments and parked drafts a person had
 * not sent. The pane now mirrors its draft stores to the host dashboard (the
 * parent window, the hub's own origin) whenever they change, and a new document
 * of the same pane asks the host for them before the app boots.
 *
 * Which keys are drafts is not a hand list: every store built on
 * `createSlotDraftStore`, and the selection composers' `composerDraftStoreFor`,
 * registers its key and storage area here when it is created, so a new draft
 * store is mirrored without anyone remembering to add it.
 *
 * The host keeps the copy in its own `sessionStorage` (so a reload of the hub
 * page keeps it, and it ends with the tab), keyed by the crew the pane belongs
 * to, bounded at `MIRROR_MAX_CHARS`, and dropped once that crew's pane is
 * closed. It hands a copy back only to that pane's own window. Only registered
 * draft keys cross, never the rest of the storage.
 */

export type DraftArea = 'local' | 'session'

/** A mirrored set: each storage area's draft keys and values. */
export type MirroredDrafts = Record<DraftArea, Record<string, string>>

/** A pane's whole mirrored set is bounded, at the relay's own body bound. A set
 *  past it is not kept at all: the host then drops its older copy rather than
 *  restore text the person has since replaced. */
export const MIRROR_MAX_CHARS = 8 * 1024 * 1024

export const DRAFTS_MESSAGE = 'mc-pane-drafts'
export const DRAFTS_REQUEST = 'mc-pane-drafts-request'
export const DRAFTS_SEED = 'mc-pane-drafts-seed'

/** How long a new pane document waits for its host's copy before it boots. */
const SEED_WAIT_MS = 500
/** Changes are coalesced: one post per burst of typing. */
const MIRROR_DEBOUNCE_MS = 100

const AREAS: readonly DraftArea[] = ['local', 'session']

/** Registered draft keys per area: exact keys and key prefixes. */
const registered: Record<DraftArea, { keys: Set<string>; prefixes: Set<string> }> = {
  local: { keys: new Set(), prefixes: new Set() },
  session: { keys: new Set(), prefixes: new Set() },
}

/** A draft store's key (and its `-ts` timestamp companion) in *area*. */
export function registerDraftKey(area: DraftArea, key: string): void {
  registered[area].keys.add(key)
  registered[area].keys.add(`${key}-ts`)
}

/** A family of draft keys that all start with *prefix* in *area*. */
export function registerDraftKeyPrefix(area: DraftArea, prefix: string): void {
  registered[area].prefixes.add(prefix)
}

export function isDraftKey(area: DraftArea, key: string): boolean {
  const r = registered[area]
  return r.keys.has(key) || [...r.prefixes].some(p => key.startsWith(p))
}

const emptySet = (): MirroredDrafts => ({ local: {}, session: {} })

/** The registered keys of both areas, or `null` past the bound. */
function snapshot(stores: Record<DraftArea, Storage>): MirroredDrafts | null {
  const out = emptySet()
  let size = 0
  for (const area of AREAS) {
    const storage = stores[area]
    for (let i = 0; i < storage.length; i++) {
      const key = storage.key(i)
      if (key === null || !isDraftKey(area, key)) continue
      const value = storage.getItem(key)
      if (value === null) continue
      size += key.length + value.length
      if (size > MIRROR_MAX_CHARS) return null
      out[area][key] = value
    }
  }
  return out
}

/** Only string values, per area, within the bound; `null` otherwise. */
function validSet(raw: unknown): MirroredDrafts | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
  const out = emptySet()
  let size = 0
  for (const area of AREAS) {
    const items = (raw as Record<string, unknown>)[area]
    if (items === undefined) continue
    if (!items || typeof items !== 'object' || Array.isArray(items)) return null
    for (const [key, value] of Object.entries(items as Record<string, unknown>)) {
      if (typeof value !== 'string') continue
      size += key.length + value.length
      if (size > MIRROR_MAX_CHARS) return null
      out[area][key] = value
    }
  }
  return out
}

// ── in the relayed pane ──────────────────────────────────────────────────

/** The host dashboard's origin: an opaque document's own origin is "null", but
 *  its URL is the hub's, which is where its parent lives. */
function hostOrigin(win: Window): string {
  return new URL(win.location.href).origin
}

function storesOf(win: Window): Record<DraftArea, Storage> {
  return { local: win.localStorage, session: win.sessionStorage }
}

/** Ask the host for this pane's drafts and write them back into the area each
 *  came from. Resolves when they arrive or after a short wait, so a host without
 *  a copy only delays the boot by that wait. */
export interface MirrorOptions {
  /** The host's origin when it is not the pane's own URL (a loopback pane on
   *  its own port, whose parent is the hub). */
  host?: string
  /** Seed only keys this document's storage does not hold: a loopback pane's
   *  storage persists, and its own copy is the newer one. */
  onlyMissing?: boolean
}

export function seedPaneDrafts(win: Window = window, stores: Record<DraftArea, Storage> = storesOf(win), opts: MirrorOptions = {}): Promise<void> {
  const parent = win.parent
  if (!parent || parent === win) return Promise.resolve()
  return new Promise(resolve => {
    const done = () => {
      win.removeEventListener('message', onMessage)
      clearTimeout(timer)
      resolve()
    }
    const onMessage = (e: MessageEvent) => {
      if (e.source !== parent || e.data?.type !== DRAFTS_SEED) return
      const set = validSet(e.data.drafts)
      // A restored key stays a draft key before its store is created again (a
      // file comment whose panel is not open), so the next snapshot keeps it.
      if (set) {
        for (const area of AREAS) {
          for (const [key, value] of Object.entries(set[area])) {
            registered[area].keys.add(key)
            if (opts.onlyMissing && stores[area].getItem(key) !== null) continue
            stores[area].setItem(key, value)
          }
        }
      }
      done()
    }
    const timer = setTimeout(done, SEED_WAIT_MS)
    win.addEventListener('message', onMessage)
    parent.postMessage({ type: DRAFTS_REQUEST, v: 1 }, opts.host ?? hostOrigin(win))
  })
}

/** Send this pane's drafts to the host after each change to a draft key in
 *  either area. A set past the bound is sent as `null`, so the host drops its
 *  older copy instead of restoring text the person has since replaced. */
export function mirrorPaneDrafts(win: Window = window, stores: Record<DraftArea, Storage> = storesOf(win), opts: MirrorOptions = {}): void {
  const parent = win.parent
  if (!parent || parent === win) return
  let timer: ReturnType<typeof setTimeout> | null = null
  // True while the document is being unloaded or torn down by its host: a
  // pending timer would die with the document, so every draft write in that
  // window is sent at once instead.
  let leaving = false
  const flush = () => {
    if (timer !== null) clearTimeout(timer)
    timer = null
    parent.postMessage({ type: DRAFTS_MESSAGE, v: 1, drafts: snapshot(stores) }, opts.host ?? hostOrigin(win))
  }
  // Capture phase, registered before the app boots: the flag is up before any
  // later unload handler (the composer's final save) writes its drafts. A
  // document that survives its beforeunload clears it on the next task.
  const onLeave = () => {
    leaving = true
    if (timer !== null) flush()
    setTimeout(() => { leaving = false }, 0)
  }
  win.addEventListener('beforeunload', onLeave, { capture: true })
  win.addEventListener('pagehide', onLeave, { capture: true })
  for (const area of AREAS) {
    const storage = stores[area]
    const schedule = (key: string) => {
      if (!isDraftKey(area, String(key))) return
      if (leaving) { flush(); return }
      if (timer !== null) return
      timer = setTimeout(flush, MIRROR_DEBOUNCE_MS)
    }
    if (typeof Storage !== 'undefined' && storage instanceof Storage) {
      // Native Web Storage (a loopback pane): assigning `setItem` on the
      // instance only stores an item named "setItem", so hook the prototype.
      hookNativeStorage(Object.getPrototypeOf(storage) as Storage)
      nativeWrites.set(storage, schedule)
      continue
    }
    const setItem = storage.setItem.bind(storage)
    const removeItem = storage.removeItem.bind(storage)
    storage.setItem = (key: string, value: string) => { setItem(key, value); schedule(key) }
    storage.removeItem = (key: string) => { removeItem(key); schedule(key) }
  }
}

// The native stores being mirrored, and what each write tells the mirror.
const nativeWrites = new Map<Storage, (key: string) => void>()
const hookedProtos = new WeakSet<object>()
function hookNativeStorage(proto: Storage): void {
  if (hookedProtos.has(proto)) return
  hookedProtos.add(proto)
  const { setItem, removeItem } = proto
  proto.setItem = function (this: Storage, key: string, value: string) { setItem.call(this, key, value); nativeWrites.get(this)?.(key) }
  proto.removeItem = function (this: Storage, key: string) { removeItem.call(this, key); nativeWrites.get(this)?.(key) }
}

// ── in the host dashboard ────────────────────────────────────────────────

/** Where the host keeps each relayed crew's copy: the hub's own `sessionStorage`
 *  (this tab, surviving a reload of the hub page), one key per crew. */
export const HOST_COPY_PREFIX = 'mc-pane-relay-drafts:'

function hostStorage(): Storage | null {
  try { return window.sessionStorage } catch { return null }
}

function readHostCopy(store: Storage, paneId: string): MirroredDrafts | null {
  try {
    const raw = store.getItem(HOST_COPY_PREFIX + paneId)
    return raw ? validSet(JSON.parse(raw)) : null
  } catch {
    return null
  }
}

function writeHostCopy(store: Storage, paneId: string, set: MirroredDrafts | null): void {
  try {
    if (set) store.setItem(HOST_COPY_PREFIX + paneId, JSON.stringify(set))
    else store.removeItem(HOST_COPY_PREFIX + paneId)
  } catch {
    // Storage full or unavailable: never leave an older copy to be restored.
    try { store.removeItem(HOST_COPY_PREFIX + paneId) } catch { /* unavailable */ }
  }
}

/** Handle a pane's draft message; `true` when *data* was one. *paneId* is the
 *  crew the SENDING window was attributed to; *reply* answers that window. */
export function handlePaneDraftMessage(
  paneId: string,
  data: { type?: unknown; drafts?: unknown },
  reply: (message: unknown) => void,
  store: Storage | null = hostStorage(),
): boolean {
  if (data.type === DRAFTS_MESSAGE) {
    // A set the pane could not send whole (past the bound) or a malformed one
    // replaces the copy with nothing: an older copy is never restored instead.
    if (store) writeHostCopy(store, paneId, validSet(data.drafts))
    return true
  }
  if (data.type === DRAFTS_REQUEST) {
    reply({ type: DRAFTS_SEED, v: 1, drafts: (store && readHostCopy(store, paneId)) ?? emptySet() })
    return true
  }
  return false
}

/** Drop the copies of crews whose pane is closed: not warm here and not
 *  connected (*isOpen* answers for a crew id). An evicted pane of a connected
 *  crew keeps its copy, which is what brings its drafts back. */
export function forgetClosedPaneDrafts(isOpen: (paneId: string) => boolean, store: Storage | null = hostStorage()): void {
  if (!store) return
  const keys: string[] = []
  for (let i = 0; i < store.length; i++) {
    const key = store.key(i)
    if (key?.startsWith(HOST_COPY_PREFIX)) keys.push(key)
  }
  for (const key of keys) if (!isOpen(key.slice(HOST_COPY_PREFIX.length))) store.removeItem(key)
}
