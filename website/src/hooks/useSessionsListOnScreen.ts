import { useSyncExternalStore } from 'react'

/**
 * Whether the chat page's sessions list is on screen, published for the shell
 * (shell/appShell.tsx), which holds the rail compact beside a fold only while a
 * list sits there. The one source is `sidebarOnScreen` in
 * pages/chat/page/sessionsDrawer.ts; it publishes from a layout effect, so the
 * shell reads the current value before paint, and resets to false when it
 * unmounts, so leaving the chat page never leaves a stale hold.
 */
let onScreen = false
const listeners = new Set<() => void>()

/** Called by the sessions drawer. No-op when the value is unchanged. */
export function setSessionsListOnScreen(next: boolean) {
  if (next === onScreen) return
  onScreen = next
  listeners.forEach(l => l())
}

function subscribe(cb: () => void) {
  listeners.add(cb)
  return () => { listeners.delete(cb) }
}

const getSnapshot = () => onScreen

export function useSessionsListOnScreen() {
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot)
}

// How the shell asks the chat page to close the list (the locked rail toggle:
// closing the list frees the rail). The same one writer registers it.
let closeList: (() => boolean) | null = null

/** Called by the sessions drawer while it can close the list; `close` answers
 *  whether it took the list off screen. The returned function unregisters it. */
export function registerSessionsListClose(close: () => boolean): () => void {
  closeList = close
  listeners.forEach(l => l())
  return () => { if (closeList === close) { closeList = null; listeners.forEach(l => l()) } }
}

const getClosable = () => closeList !== null

/** Whether a press can close the list now (the locked rail toggle's description). */
export function useSessionsListClosable() {
  return useSyncExternalStore(subscribe, getClosable, getClosable)
}

/** Asks the chat page to close its sessions list. False when no chat page is
 *  mounted or the page cannot close it (the no-sessions force-open). */
export function requestSessionsListClose(): boolean {
  return closeList?.() ?? false
}

/** Test seam: restore the module default between cases. */
export function __resetSessionsListOnScreen() {
  onScreen = false
  closeList = null
  listeners.clear()
}
