/**
 * The last reader of a slot's transcript to leave drops its cached first page
 * and its `slotHydrated` mark, so `boundSlotWindow` trims the slot again. Shared
 * by every surface that reads the page (`ChatPane`, the Bot home stream's
 * `useBotChatRows`). Deferred one microtask, so a reader mounting the same slot
 * in this commit (a face switch, StrictMode's re-run) still holds it.
 */
import type { QueryClient } from '@tanstack/react-query'
import type { AppDispatch } from '../store'
import { clearSlotHydrated } from '../store/chatSlice'
import { releaseUnobservedPaneSlot } from '../api/slotMessagesQuery'

export function releasePaneSlotLater(queryClient: QueryClient, dispatch: AppDispatch, slot: string): void {
  queueMicrotask(() => {
    if (releaseUnobservedPaneSlot(queryClient, slot)) dispatch(clearSlotHydrated(slot))
  })
}
