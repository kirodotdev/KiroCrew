import { useEffect } from 'react'
import { useQueryClient } from '@tanstack/react-query'

/**
 * Re-read a slot's selection capabilities once its session names the model it
 * serves while the cached answer still predates that session. The startup probes
 * back off to every 30 seconds while no session exists, so a chat whose first
 * message came later would otherwise miss for up to that long what its new
 * session reports, such as the level its Default runs. An answer still on its
 * way when the model is named is the slot's first, and the startup probe asks
 * again 2 seconds after a first answer lands.
 */
export function useRereadCapabilitiesWhenServed(slot: string | null, servedModel: string | undefined): void {
  const queryClient = useQueryClient()
  useEffect(() => {
    if (!slot || !servedModel) return
    const queryKey = ['slot-selection-capabilities', slot]
    const cached = queryClient.getQueryData<{ known?: boolean }>(queryKey)
    if (cached && !cached.known) void queryClient.invalidateQueries({ queryKey })
  }, [queryClient, slot, servedModel])
}
