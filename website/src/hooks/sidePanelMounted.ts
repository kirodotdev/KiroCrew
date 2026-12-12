/**
 * Whether the chat page's side panel is mounted. The one writer is
 * `ChatSidePanels` (pages/chat/page/ChatSidePanels.tsx), which publishes its
 * kept host's mounted state from a layout effect, cleared on unmount.
 */
let mounted = false

/** Called by ChatSidePanels only. */
export function setSidePanelMounted(next: boolean) {
  mounted = next
}

export function isSidePanelMounted(): boolean {
  return mounted
}

/** Test seam: restore the module default between cases. */
export function __resetSidePanelMounted() {
  mounted = false
}
