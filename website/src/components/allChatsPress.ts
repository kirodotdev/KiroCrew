import { useEffect, useRef, useSyncExternalStore } from 'react'
import { useAppSelector } from '../store'
import { queryClient as dashboardQueryClient } from '../api/queryClient'
import { registerModuleStateReset } from '../lib/moduleStateReset'

/** The query key of the All chats mode read (`dashboard.default_approval_mode`). */
export const ALL_CHATS_READ_KEY = ['dashboardConfig'] as const

/**
 * One All chats press in flight, shared by every mounted picker in this window.
 *
 * The composer draws a desktop picker or a compact one by the viewport width, so
 * a resize across the breakpoint mounts a new picker while a press is still on
 * its way. The flag lives here, not in a picker, so the new picker takes no
 * second press either.
 */
let pressInFlight = false
/** The mode the last press sent when its answer said the disk did not keep it, for the retry. */
let notSaved = ''
const listeners = new Set<() => void>()

function publish(): void {
  for (const listener of listeners) listener()
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

const readInFlight = () => pressInFlight
const readNotSaved = () => notSaved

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

/** True while any picker's All chats press is in flight. */
export function useAllChatsPressInFlight(): boolean {
  return useSyncExternalStore(subscribe, readInFlight, readInFlight)
}

/** Sets (or, with '', clears) the mode the not-saved retry sends, for every picker. */
export function setAllChatsNotSaved(sent: string): void {
  notSaved = sent
  publish()
}

/** The mode the not-saved retry sends, '' when nothing is owed; kept across picker remounts. */
export function useAllChatsNotSaved(): string {
  return useSyncExternalStore(subscribe, readNotSaved, readNotSaved)
}

export function __resetAllChatsPressForTests(): void {
  pressInFlight = false
  notSaved = ''
  publish()
}
registerModuleStateReset(__resetAllChatsPressForTests)

/**
 * Drops this window's cached All chats read when a chat's mode changes in the
 * slots push.
 *
 * An All chats press in another window puts the open chats on its mode, and the
 * slots push carries that change to every window. Marking the read stale there
 * makes a mounted picker read the All chats mode again, so its pills do not show
 * the mode from before that press. Only a change of a chat's mode fields does
 * this, not every slots push, and an invalidation never starts a second fetch
 * while one is running.
 */
export function useAllChatsReadFollowsSlots(enabled: boolean): void {
  const modes = useAppSelector(s => (enabled
    ? (s.dashboard.slots ?? []).map(x => `${x.key}:${x.trust ? 1 : 0}${x.trust_reads ? 1 : 0}${x.mode_own_pick ? 1 : 0}`).join('|')
    : ''))
  const last = useRef(modes)
  useEffect(() => {
    if (modes === last.current) return
    last.current = modes
    if (!enabled) return
    void dashboardQueryClient.invalidateQueries({ queryKey: ALL_CHATS_READ_KEY }, { cancelRefetch: false })
  }, [modes, enabled])
}
