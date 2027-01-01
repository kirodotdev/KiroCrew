import { useSyncExternalStore } from 'react'
import { registerModuleStateReset } from './moduleStateReset'

// How many Kiro profiles the last landed sign-in left out, 0 for none. One place for
// every sign-in flow, outside the screens its completion unmounts. A reload forgets it.
let hidden = 0
const listeners = new Set<() => void>()

/** Every landed sign-in writes its count, 0 included; a dismiss and a sign-out write 0. */
export function setHiddenProfiles(count: number): void {
  if (count === hidden) return
  hidden = count
  listeners.forEach(listener => listener())
}
registerModuleStateReset(() => setHiddenProfiles(0))

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

export function useHiddenProfiles(): number {
  return useSyncExternalStore(subscribe, () => hidden)
}
