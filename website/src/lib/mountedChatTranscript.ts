/** Whether a ChatPage is rendering the active slot's transcript in this window.
 *
 * `chat.activeSlot` keeps its value after the user leaves the chat routes, so
 * on an app page it names a session nobody sees. An app's ChatPanel and the
 * artifact companion mount ChatPage on a non-chat route, and there the active
 * slot IS on screen. Each mounted transcript holds
 * one entry, so the unread gate can tell the two cases apart.
 *
 * A transcript counts only while its root element can be seen: an app that
 * mounts a ChatPanel inside a `display: none` container (to load it ahead of
 * time) does not put its session on screen. Visibility is read when the gate
 * asks, so a panel the app reveals or hides later is counted as it is then.
 */

import { registerModuleStateReset } from './moduleStateReset'

const holds = new Set<{ el: Element | null }>()

/** Whether *el* can be seen. Before the root element exists the transcript
 *  counts as shown; so it does in a browser without `checkVisibility`. */
const isRendered = (el: Element | null): boolean => {
  if (!el) return true
  return typeof el.checkVisibility === 'function'
    ? el.checkVisibility({ visibilityProperty: true, opacityProperty: true })
    : true
}

/** Count one mounted transcript, rooted at *el* when known; the returned
 *  release uncounts it once. */
export function holdChatTranscriptMount(el: Element | null = null): () => void {
  const hold = { el }
  holds.add(hold)
  return () => { holds.delete(hold) }
}

export function isChatTranscriptMounted(): boolean {
  for (const hold of holds) if (isRendered(hold.el)) return true
  return false
}

/** Test seam: no transcript holds the mount, as at load. */
export function __resetMountedChatTranscriptForTests(): void {
  holds.clear()
}
registerModuleStateReset(__resetMountedChatTranscriptForTests)
