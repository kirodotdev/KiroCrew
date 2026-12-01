/** Which crew session the chat pane shows as a window, if any.
 *
 *  A crew session is owned by the peer: the hub keeps no slot for it, so the
 *  open window is not a Redux slot key but a `(instanceId, key)` pair naming
 *  the PEER's slot. Kept in sessionStorage so a reload of this tab reopens the
 *  same window and re-reads the peer's own state (a turn still running on the
 *  peer shows as running, not interrupted). */
import { useSyncExternalStore } from 'react'
import { safeGetSessionItem, safeSetSessionItem } from '../../../utils/safeStorage'
import { createSlotDraftStore } from '../../../utils/slotDraftStore'
import { i18nT } from '../../../i18n/t'
import { registerModuleStateReset } from '../../../lib/moduleStateReset'
import type { RemoteCrewCapabilities } from '../../../types'

export interface CrewWindowTarget {
  instanceId: string
  /** The peer's slot key. Meaningful only through that instance's proxy. */
  key: string
}

const STORAGE_KEY = 'kirocrew.crewWindow'
const listeners = new Set<() => void>()

function read(): CrewWindowTarget | null {
  const raw = safeGetSessionItem(STORAGE_KEY)
  if (!raw) return null
  try {
    const v = JSON.parse(raw) as Partial<CrewWindowTarget>
    return typeof v.instanceId === 'string' && v.instanceId && typeof v.key === 'string' && v.key
      ? { instanceId: v.instanceId, key: v.key }
      : null
  } catch {
    return null
  }
}

// Cached so `useSyncExternalStore` sees a stable snapshot between writes.
let current = read()

function write(next: CrewWindowTarget | null) {
  current = next
  safeSetSessionItem(STORAGE_KEY, next ? JSON.stringify(next) : '')
  listeners.forEach(l => l())
}

// Counts every open and close call, a no-op one too: a sidebar pick closes
// whether or not a window is open, and a pending address link yields to it.
let calls = 0

export function openCrewWindow(target: CrewWindowTarget) {
  calls++
  if (current?.instanceId === target.instanceId && current.key === target.key) return
  write({ instanceId: target.instanceId, key: target.key })
}

export function closeCrewWindow() {
  calls++
  if (current) write(null)
}

/** How many open and close calls this document has made. */
export function crewWindowCalls(): number {
  return calls
}

function subscribe(listener: () => void) {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

// The crew window on screen in THIS document, as its own close (an embedded
// host closes by navigating, not by clearing the store). The stored target can
// be set where no window renders (a popout copies sessionStorage), so a guard
// about what the user sees reads this, not the target.
let shownClose: (() => void) | null = null

/** Called by the mounted window with its close; returns its unmount. */
export function markCrewWindowShown(close: () => void): () => void {
  shownClose = close
  return () => { if (shownClose === close) shownClose = null }
}

/** Whether a crew window is on screen in this document. */
export function crewWindowShown(): boolean {
  return shownClose !== null
}

/** Close the crew window on screen, the way its own Close button does. */
export function closeShownCrewWindow() {
  shownClose?.()
}

/** The open window right now, for a guard read outside React. */
export function currentCrewWindow(): CrewWindowTarget | null {
  return current
}

export function useCrewWindow(): CrewWindowTarget | null {
  return useSyncExternalStore(subscribe, () => current, () => null)
}

// Unsent composer text per crew session, on the shared slot-draft store so
// switching sessions, or reloading this tab, keeps it. Keyed by machine and
// peer slot: a peer key can equal a local one.
const draftStore = createSlotDraftStore<string>({
  key: 'kirocrew.crewDrafts',
  storage: 'session',
  maxEntries: 50,
  sanitize: (v: unknown) => (typeof v === 'string' && v ? v : null),
})
const drafts = draftStore.load()
const draftKey = (t: CrewWindowTarget) => JSON.stringify([t.instanceId, t.key])

export function readCrewDraft(target: CrewWindowTarget): string {
  return drafts[draftKey(target)] ?? ''
}

const draftListeners = new Set<(key: string, text: string) => void>()

export function writeCrewDraft(target: CrewWindowTarget, text: string) {
  const key = draftKey(target)
  if ((drafts[key] ?? '') === text) return
  draftStore.set(drafts, key, text)
  draftStore.save(drafts)
  draftListeners.forEach(l => l(key, text))
}

/** A batch transcript for a crew window voice key (`crewWindowSlot`, with an
 *  optional `:rewind` suffix) that settles while no composer owns that key: the
 *  window was closed, or switched between draft and rewind, mid-transcription.
 *  The text lands in that session's own crew draft, where the window reads it
 *  on reopen (or at once, through `subscribeCrewDraft`, while open). Returns
 *  the voice key of the draft box that received the text (the key without
 *  `:rewind`), or null for any other key, so the caller's own routing still
 *  applies. */
export function deliverCrewWindowTranscript(slot: string, append: (base: string) => string): string | null {
  if (!slot.startsWith('crew-window:')) return null
  const body = slot.slice('crew-window:'.length).replace(/:rewind$/, '')
  let parsed: unknown
  try { parsed = JSON.parse(body) } catch { return null }
  if (!Array.isArray(parsed) || parsed.length !== 2 || typeof parsed[0] !== 'string' || typeof parsed[1] !== 'string') return null
  const target = { instanceId: parsed[0], key: parsed[1] }
  writeCrewDraft(target, append(readCrewDraft(target)))
  return 'crew-window:' + body
}

/** Follow one session's draft, so a recovery landing after a reopen shows. */
export function subscribeCrewDraft(target: CrewWindowTarget, onChange: (text: string) => void) {
  const want = draftKey(target)
  const l = (key: string, text: string) => { if (key === want) onChange(text) }
  draftListeners.add(l)
  return () => { draftListeners.delete(l) }
}

/** Test seam: re-read storage, as a page reload would. */
export function reloadCrewWindowForTest() {
  current = read()
  listeners.forEach(l => l())
}
registerModuleStateReset(reloadCrewWindowForTest)

/** The per-field capability failures that can clear on their own. */
const TRANSIENT_CAPS = new Set(['capability_unreachable', 'capability_peer_revalidating'])

/** How long until a crew's capabilities are asked again: until the versions
 *  match, and after that only while some read failed for a passing reason, so a
 *  missing agent list comes back on its own and a lasting failure is not polled. */
export function capsRetryInterval(caps: { version_match?: boolean; unavailable?: Record<string, string> } | undefined, retryMs: number): number | false {
  if (caps?.version_match !== true) return retryMs
  return Object.values(caps.unavailable ?? {}).some(c => TRANSIENT_CAPS.has(c)) ? retryMs : false
}

/** The notice for a crew whose version does not match this machine's: why the
 *  version is unknown when it could not be read, and which side is newer when
 *  the gateway could order the two. */
export function crewVersionMismatchText(caps: Pick<RemoteCrewCapabilities, 'version' | 'local_version' | 'behind' | 'ahead' | 'unavailable'>): string {
  const local = caps.local_version
  if (!caps.version) return i18nT('pages.chat.crewWindow.version_unknown', { local, code: caps.unavailable?.version ?? '' })
  const vars = { peer: caps.version, local }
  if (caps.behind) return i18nT('pages.chat.crewWindow.version_mismatch_older', vars)
  if (caps.ahead) return i18nT('pages.chat.crewWindow.version_mismatch_newer', vars)
  return i18nT('pages.chat.crewWindow.version_mismatch', vars)
}
