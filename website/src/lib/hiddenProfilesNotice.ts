import { useSyncExternalStore } from 'react'
import { registerModuleStateReset } from './moduleStateReset'

type HiddenProfilesNotice = { hidden: number; provider: string }

// One landed sign-in, shared by every flow and forgotten on reload.
let notice: HiddenProfilesNotice | null = null
const listeners = new Set<() => void>()

export function setHiddenProfilesNotice(value: HiddenProfilesNotice): void {
  notice = value
  listeners.forEach(listener => listener())
}

export function clearHiddenProfilesNotice(): void {
  if (notice === null) return
  notice = null
  listeners.forEach(listener => listener())
}
registerModuleStateReset(clearHiddenProfilesNotice)

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

export function useHiddenProfilesNotice(): HiddenProfilesNotice | null {
  return useSyncExternalStore(subscribe, () => notice)
}
