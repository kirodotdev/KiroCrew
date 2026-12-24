import { useSyncExternalStore } from 'react'
import { registerModuleStateReset } from '../lib/moduleStateReset'

/**
 * One "Apply to open chats" press in flight, shared by this window.
 *
 * The flag lives here, not in the Settings row that sends the press, so a row
 * that is closed and opened again while a press is still on its way takes no
 * second press.
 */
let pressInFlight = false
const listeners = new Set<() => void>()

function publish(): void {
  for (const listener of listeners) listener()
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

const readInFlight = () => pressInFlight

/** Claims the press slot. False while another press is in flight. */
export function claimAllChatsPress(): boolean {
  if (pressInFlight) return false
  pressInFlight = true
  publish()
  return true
}

/** Frees the press slot once the press has answered. */
export function releaseAllChatsPress(): void {
  pressInFlight = false
  publish()
}

/** True while an "Apply to open chats" press is in flight. */
export function useAllChatsPressInFlight(): boolean {
  return useSyncExternalStore(subscribe, readInFlight, readInFlight)
}

export function __resetAllChatsPressForTests(): void {
  pressInFlight = false
  publish()
}
registerModuleStateReset(__resetAllChatsPressForTests)
