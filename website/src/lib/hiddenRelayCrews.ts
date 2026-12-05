/**
 * Remote Crews rows the person hid from the Crew switcher on this device.
 *
 * Only an offline row that isn't open can be hidden (`relayCrewHidden`): the
 * Kiro account still lists the Crew, and nothing here reaches the control plane,
 * a lease or the gateway. A hidden Crew shows again while it is online or open,
 * and the group's "Show hidden" item brings every hidden row back.
 *
 * Kept in this browser's localStorage, so each device and browser hides its own.
 * A module store, like the switcher's pin set, so the top bar's group and the rows
 * this window relays to an SSH Crew's own switcher change together.
 */
import { useSyncExternalStore } from 'react'
import type { RelayCrewEntry } from '../api/client'
import { isRelayCrewOnline } from '../hooks/useRelayViewerCrews'
import { safeGetItem, safeSetItem } from '../utils/safeStorage'

const HIDDEN_KEY = 'mc-relay-crews-hidden'

function readHidden(raw = safeGetItem(HIDDEN_KEY)): ReadonlySet<string> {
  try {
    const parsed: unknown = JSON.parse(raw ?? '[]')
    return new Set(Array.isArray(parsed) ? parsed.filter((id): id is string => typeof id === 'string') : [])
  } catch {
    // A hand-corrupted value hides nothing, never a crash.
    return new Set()
  }
}

let hiddenState: ReadonlySet<string> = readHidden()
let persisted = true
const listeners = new Set<() => void>()

/** Replace the hidden set. A fresh Set each write, so `useSyncExternalStore` re-renders. */
export function setHiddenRelayCrews(ids: Iterable<string>) {
  hiddenState = new Set(ids)
  persisted = safeSetItem(HIDDEN_KEY, JSON.stringify([...hiddenState]))
  listeners.forEach(l => l())
}

// Merge other windows' choices when storage works, but keep local changes
// when reads are unavailable or the last write did not reach storage.
function mutationBase(): ReadonlySet<string> {
  const raw = safeGetItem(HIDDEN_KEY)
  return raw === null || !persisted ? hiddenState : readHidden(raw)
}
export function hideRelayCrew(endpointId: string) {
  setHiddenRelayCrews([...mutationBase(), endpointId])
}

/** Show these Crews again, and only these. */
export function unhideRelayCrews(endpointIds: Iterable<string>) {
  const drop = new Set(endpointIds)
  setHiddenRelayCrews([...mutationBase()].filter(id => !drop.has(id)))
}

function subscribe(cb: () => void) {
  listeners.add(cb)
  // A write in another tab fires `storage` here, never in the tab that wrote it.
  const onStorage = (e: StorageEvent) => {
    if (e.key !== HIDDEN_KEY && e.key !== null) return
    hiddenState = readHidden()
    cb()
  }
  window.addEventListener('storage', onStorage)
  return () => {
    listeners.delete(cb)
    window.removeEventListener('storage', onStorage)
  }
}

export function useHiddenRelayCrews(): ReadonlySet<string> {
  return useSyncExternalStore(subscribe, () => hiddenState, () => hiddenState)
}

/** Whether a row is left out: hidden, offline and not open. An online or open Crew always shows. */
export function relayCrewHidden(crew: Pick<RelayCrewEntry, 'endpointId' | 'relayConnectionStatus'>, hidden: ReadonlySet<string>, open: boolean): boolean {
  return hidden.has(crew.endpointId) && !open && !isRelayCrewOnline(crew)
}
