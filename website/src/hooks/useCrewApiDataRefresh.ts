import { useEffect, useRef } from 'react'
import { useQueryClient } from '@tanstack/react-query'

import { useAppDispatch, useAppStore } from '../store'
import { fetchSlots } from '../store/dashboardSlice'
import { refreshSlot, warmSlotCache } from '../store/chatSlice'
import { observedPaneSlots } from '../api/slotMessagesQuery'
import { PREVIEW_CREW_API_DATA } from '../utils/previewFlags'
import { usePreviewFlag } from './usePreviewFlag'

/**
 * Read the chat list and the open transcripts again when the
 * "Load data through the Crew API" preview flips, so they come from the side the
 * switch now names. No cache key names the side (both sides answer the same
 * body), so nothing would re-read on its own until the next socket event.
 *
 * Uses the reconnect's own re-reads (`reconnectCatchUp`): the list, the active
 * slot, and every other slot a mounted pane shows. The first render reads
 * nothing: the boot reads already went to the side the switch names.
 */
export function useCrewApiDataRefresh(): void {
  const on = usePreviewFlag(PREVIEW_CREW_API_DATA)
  const dispatch = useAppDispatch()
  const store = useAppStore()
  const queryClient = useQueryClient()
  const seen = useRef(on)
  useEffect(() => {
    if (seen.current === on) return
    seen.current = on
    void dispatch(fetchSlots())
    const active = store.getState().chat.activeSlot
    if (active) void dispatch(refreshSlot(active))
    for (const slot of observedPaneSlots(queryClient)) {
      if (slot !== active) void dispatch(warmSlotCache(slot))
    }
  }, [on, dispatch, store, queryClient])
}
